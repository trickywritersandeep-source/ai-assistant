"""Cherry — Real-time Windows Voice & Vision AI Assistant entry point."""

from __future__ import annotations

import argparse
import asyncio
import ctypes
import io
import json
import logging
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import wave
from ctypes import wintypes
from typing import Any, Callable

import numpy as np

from app_indexer import AppIndexer
from audio_io import AudioIO
from config import CherryConfig, configure_logging, enable_dpi_awareness
from hud import CherryHUD, HUDCallbacks
from safety import ConfirmationGate, PendingConfirmation
from storage import CherryStorage
from tools import TOOL_DECLARATIONS, ToolDispatcher

logger = logging.getLogger("cherry.main")


def build_system_instruction(cfg: CherryConfig, storage: CherryStorage) -> str:
    """Build Cherry's system persona with user memory and same-day context."""
    memory = storage.load_memory()
    admin_name = memory.get("admin_name") or memory.get("user_name") or "the user"
    macros = sorted((memory.get("macros") or {}).keys())
    recent_turns = storage.get_recent_turns(n=10)

    recent_lines = []
    for turn in recent_turns:
        role = turn.get("role", "user")
        content = str(turn.get("content", "")).strip()
        if content:
            recent_lines.append(f"- [{role}] {content}")

    recent_block = "\n".join(recent_lines) if recent_lines else "None yet today."
    macro_list = ", ".join(macros) if macros else "none"

    return (
        f"You are Cherry, a concise, warm, helpful Windows 10/11 voice desktop assistant "
        f"helping your admin {admin_name}.\n"
        f"Identity & Memory:\n"
        f"- Your admin / boss name is {admin_name}. Address them respectfully and remember their name.\n"
        "Language & Understanding:\n"
        "- Understand English and Tenglish (Telugu + English code-switching, e.g., "
        "'VS Code open chey', 'volume koncham tagginchu', 'YouTube lo lo-fi beats play chey') "
        "directly from raw audio.\n"
        "- Reply concisely and naturally in the user's preferred mix (mostly warm English, "
        "or light friendly Tenglish when the user speaks Tenglish).\n"
        "Behavior & Safety:\n"
        "- Use the provided structured tools to interact with Windows. Never invent raw shell commands.\n"
        "- For YouTube: use `play_youtube(query)` whenever the user asks to play a video, song, or topic "
        "(it automatically resolves and plays the top matching video). Use `open_url` (not `open_app`) for websites like YouTube.\n"
        "- For Writing & Sending Messages: use `write_message(text, target, app, replace_existing)` to type/draft a message without sending yet, "
        "`send_message(message, recipient, app, subject, send_key)` to write and send a message in the active chat or a specific messaging app "
        "(e.g., WhatsApp, Teams, Telegram, Discord, Slack, Phone Link, Gmail/Outlook email), and `type_text(text, press_enter)` for quick inline typing. "
        "Examples: 'Write hello team and send it' -> `send_message(message='hello team')`; "
        "'Message Rahul on WhatsApp saying I am coming' -> `send_message(message='I am coming', recipient='Rahul', app='WhatsApp')`; "
        "'Rahul ki WhatsApp lo on the way ani pampu' -> `send_message(message='on the way', recipient='Rahul', app='WhatsApp')`.\n"
        "- For Calling: use `make_call(recipient, app, call_type)` to start a voice or video call "
        "(e.g., WhatsApp, Phone Link / `tel:`, Microsoft Teams, Telegram, Discord, or the active chat), "
        "and `end_call()` to hang up or leave an active call. "
        "Examples: 'Call Rahul on WhatsApp' -> `make_call(recipient='Rahul', app='WhatsApp', call_type='voice')`; "
        "'Video call Mom' -> `make_call(recipient='Mom', call_type='video')`; "
        "'Rahul ki call chey' -> `make_call(recipient='Rahul', call_type='voice')`.\n"
        "- For Screen Access & Universal Clicking: use `click_on_screen(target, click_type)` to find and click ANY button, folder, file, icon, link, or UI element in ANY application (use `click_type='double_click'` to open folders/files in File Explorer or Desktop icons, and `click_type='right_click'` for context menus). Use `scroll_screen(direction, amount)` and `press_key_action(key)` (e.g. 'enter', 'alt+up', 'alt+left', 'ctrl+l') to navigate File Explorer or apps, `open_folder(location)` to open Downloads/Documents/Desktop/Recycle Bin/This PC, and `inspect_screen(question)` / `toggle_screen_vision(enabled)` for reading the screen.\n"
        "- CRITICAL Deletion & Destructive Click Safety: NEVER click 'Delete chat', 'Clear chat', top-bar chat trash icons, or any 'Delete' confirmation dialog unless you have visually verified the EXACT option (e.g. 'Delete for everyone' vs 'Delete chat') AND received explicit user confirmation. If the user says 'No', 'Stop', or 'Cancel' at any point, abort immediately and cancel any pending action.\n"
        "- For Window & Tab Management: use `minimize_active_window()` / `maximize_active_window()` for the current tab/window, "
        "`minimize_app(name)` / `maximize_app(name)` for a named app, `minimize_all_apps()` to minimize all open windows/tabs, "
        "and `control_browser_tab(action)` for new/next/prev/reopen/close/minimize/maximize tab actions.\n"
        "- For Self Shutdown: when the user says 'shutdown yourself', 'close yourself', 'exit Cherry', 'quit Cherry', "
        "or Telugu/Tenglish equivalents ('close chesey', 'shutdown avvu', 'ఆఫ్ చేయి'), "
        "call `shutdown_cherry()` and say a brief goodbye.\n"
        "- If a tool returns status 'confirm_required', clearly explain why and ask the user "
        "to say Allow/Cancel or click the HUD confirmation button. When the user responds, call "
        "`confirm_pending_action`.\n"
        "- If the user corrects an app path, save it with `learn_app_path`.\n"
        "- If the user asks to refresh apps, call `refresh_apps`.\n"
        f"- Available saved macros: {macro_list}.\n"
        f"Recent context from today's chat log:\n{recent_block}"
    )


class ScreenDiffCapturer:
    """Captures primary display frames and detects significant visual changes."""

    def __init__(self, diff_threshold: float = 0.04, max_width: int = 1280) -> None:
        self.diff_threshold = diff_threshold
        self.max_width = max_width
        self._prev_thumb: np.ndarray | None = None

    def reset(self) -> None:
        self._prev_thumb = None

    def capture_now(self) -> bytes | None:
        """Capture current primary display JPEG bytes unconditionally."""
        return self._capture_frame(check_diff=False)

    def capture_if_changed(self) -> bytes | None:
        """Capture screen JPEG bytes if visual change exceeds threshold; otherwise return None."""
        return self._capture_frame(check_diff=True)

    def _capture_frame(self, *, check_diff: bool) -> bytes | None:
        try:
            import mss  # type: ignore
            from PIL import Image  # type: ignore
        except ImportError:
            return None

        enable_dpi_awareness()
        mss_cls = getattr(mss, "MSS", mss.mss)
        with mss_cls() as sct:
            monitor = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
            shot = sct.grab(monitor)
            img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")

        thumb = np.asarray(img.resize((160, 90)).convert("L"), dtype=np.float32)
        if check_diff and self._prev_thumb is not None:
            mean_diff = float(np.mean(np.abs(thumb - self._prev_thumb)) / 255.0)
            if mean_diff < self.diff_threshold:
                return None
        self._prev_thumb = thumb

        if img.width > self.max_width:
            ratio = self.max_width / float(img.width)
            img = img.resize((self.max_width, max(1, int(img.height * ratio))))

        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=70)
        return buf.getvalue()


class LocalWakeDetector:
    """Lightweight local speech-energy + optional Windows SAPI / SpeechRecognition wake detector."""

    def __init__(self, wake_word: str = "cherry", sample_rate: int = 16000) -> None:
        self.wake_word = wake_word.strip().lower()
        self.sample_rate = sample_rate
        self._voiced_buffer = bytearray()
        self._last_check_ts = 0.0
        self._recognizer = None
        try:
            import speech_recognition as sr  # type: ignore

            self._sr = sr
            self._recognizer = sr.Recognizer()
        except ImportError:
            self._sr = None

    def feed_pcm(self, pcm_bytes: bytes) -> bool:
        """Inspect local mic audio while sleeping; return True if wake word is detected."""
        if not pcm_bytes:
            return False
        samples = np.frombuffer(pcm_bytes, dtype=np.int16)
        if samples.size == 0:
            return False
        rms = float(np.sqrt(np.mean(np.square(samples.astype(np.float32)))))
        if rms > 550.0:
            self._voiced_buffer.extend(pcm_bytes)
            # Cap buffer at ~2.5 seconds
            max_bytes = self.sample_rate * 2 * 2 + self.sample_rate
            if len(self._voiced_buffer) > max_bytes:
                del self._voiced_buffer[: len(self._voiced_buffer) - max_bytes]
        elif len(self._voiced_buffer) > self.sample_rate:
            # Pause after speech: evaluate locally if recognizer is available
            now = time.monotonic()
            if now - self._last_check_ts < 1.0:
                self._voiced_buffer.clear()
                return False
            self._last_check_ts = now
            raw = bytes(self._voiced_buffer)
            self._voiced_buffer.clear()
            if self._recognizer is not None and self._sr is not None:
                try:
                    audio_data = self._sr.AudioData(raw, self.sample_rate, 2)
                    text = self._recognizer.recognize_sphinx(audio_data).lower()
                    if self.wake_word in text:
                        return True
                except Exception:
                    pass
        return False


MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012

_HOTKEY_MOD_MAP = {
    "alt": MOD_ALT,
    "ctrl": MOD_CONTROL,
    "control": MOD_CONTROL,
    "shift": MOD_SHIFT,
    "win": MOD_WIN,
    "windows": MOD_WIN,
    "super": MOD_WIN,
}


def parse_hotkey(spec: str) -> tuple[int, int] | None:
    """Parse a shortcut string like 'ctrl+alt+s' or 'ctrl,alt,s' into (modifiers, vk_code)."""
    raw = (spec or "").strip().lower()
    if not raw:
        return None
    parts = [p.strip() for p in raw.replace(",", "+").split("+") if p.strip()]
    if len(parts) < 2:
        return None

    mods = MOD_NOREPEAT
    key_token: str | None = None
    for part in parts:
        if part in _HOTKEY_MOD_MAP:
            mods |= _HOTKEY_MOD_MAP[part]
        elif key_token is None:
            key_token = part
        else:
            return None

    if not key_token or mods == MOD_NOREPEAT:
        return None

    if len(key_token) == 1 and ("a" <= key_token <= "z" or "0" <= key_token <= "9"):
        vk = ord(key_token.upper())
    elif key_token.startswith("f") and key_token[1:].isdigit():
        f_num = int(key_token[1:])
        if not (1 <= f_num <= 24):
            return None
        vk = 0x70 + (f_num - 1)
    elif key_token == "space":
        vk = 0x20
    else:
        return None

    return (mods, vk)


class GlobalHotkeyListener:
    """Registers one or more Windows global hotkeys on a dedicated Win32 message loop."""

    def __init__(
        self,
        spec: str = "",
        callback: Callable[[], None] | None = None,
        *,
        bindings: list[tuple[str, Callable[[], None]]] | None = None,
    ) -> None:
        raw_bindings: list[tuple[str, Callable[[], None]]] = []
        if bindings:
            raw_bindings.extend(bindings)
        elif spec and callback is not None:
            raw_bindings.append((spec, callback))

        self._bindings: list[tuple[int, str, int, int, Callable[[], None]]] = []
        for idx, (hotkey_spec, cb) in enumerate(raw_bindings, start=1):
            parsed = parse_hotkey(hotkey_spec)
            if parsed is not None:
                mods, vk = parsed
                self._bindings.append((idx, hotkey_spec, mods, vk, cb))

        self._thread: threading.Thread | None = None
        self._thread_id: int | None = None
        self._ready = threading.Event()

    def start(self) -> bool:
        if sys.platform != "win32" or not self._bindings:
            return False
        if self._thread is not None and self._thread.is_alive():
            return True
        self._ready.clear()
        self._thread = threading.Thread(target=self._run_loop, name="cherry-hotkey", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=1.5)
        return self._thread_id is not None

    def stop(self) -> None:
        if sys.platform != "win32" or self._thread_id is None:
            return
        try:
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
            user32.PostThreadMessageW.restype = wintypes.BOOL
            user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
        except Exception:
            pass
        if self._thread is not None:
            self._thread.join(timeout=1.5)
        self._thread = None
        self._thread_id = None

    def _run_loop(self) -> None:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        kernel32.GetCurrentThreadId.argtypes = []
        kernel32.GetCurrentThreadId.restype = wintypes.DWORD
        user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
        user32.RegisterHotKey.restype = wintypes.BOOL
        user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.UnregisterHotKey.restype = wintypes.BOOL
        user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
        user32.GetMessageW.restype = ctypes.c_int

        tid = int(kernel32.GetCurrentThreadId())
        registered: dict[int, Callable[[], None]] = {}
        for hotkey_id, hotkey_spec, mods, vk, cb in self._bindings:
            if user32.RegisterHotKey(None, hotkey_id, mods, vk):
                registered[hotkey_id] = cb
                logger.info("Registered global hotkey '%s'.", hotkey_spec)
            else:
                err = ctypes.get_last_error()
                if err == 1409:
                    logger.debug("Global hotkey '%s' already handled externally (err=1409).", hotkey_spec)
                else:
                    logger.warning("Failed to register global hotkey '%s' (err=%d).", hotkey_spec, err)

        if not registered:
            self._ready.set()
            return

        self._thread_id = tid
        self._ready.set()

        msg = wintypes.MSG()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY and msg.wParam in registered:
                    try:
                        registered[int(msg.wParam)]()
                    except Exception:
                        logger.exception("Global hotkey callback failed")
        finally:
            for hotkey_id in registered:
                user32.UnregisterHotKey(None, hotkey_id)


def _normalize_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Convert Gemini uppercase JSON schema types to OpenAI/NIM lowercase JSON schema types."""
    out: dict[str, Any] = {}
    for key, val in schema.items():
        if key == "type" and isinstance(val, str):
            out[key] = val.lower()
        elif isinstance(val, dict):
            out[key] = _normalize_schema(val)
        elif isinstance(val, list):
            out[key] = [_normalize_schema(item) if isinstance(item, dict) else item for item in val]
        else:
            out[key] = val
    return out


def convert_tools_to_openai(declarations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert Cherry's Gemini TOOL_DECLARATIONS into OpenAI/NIM function-calling tool schemas."""
    tools_list: list[dict[str, Any]] = []
    for decl in declarations:
        tools_list.append(
            {
                "type": "function",
                "function": {
                    "name": decl["name"],
                    "description": decl.get("description", ""),
                    "parameters": _normalize_schema(decl.get("parameters", {"type": "OBJECT", "properties": {}})),
                },
            }
        )
    return tools_list


def _strip_think_tags(text: str) -> str:
    """Remove optional <think>...</think> reasoning blocks before speaking or logging."""
    cleaned = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL | re.IGNORECASE)
    return cleaned.strip()


def _synthesize_sapi_pcm(text: str) -> bytes:
    """Synthesize text to 24 kHz mono 16-bit PCM bytes via Windows SAPI SpVoice + SpMemoryStream."""
    if sys.platform != "win32" or not text.strip():
        return b""
    try:
        import comtypes  # type: ignore
        import comtypes.client  # type: ignore

        comtypes.CoInitialize()
        try:
            stream = comtypes.client.CreateObject("SAPI.SpMemoryStream")
            fmt = comtypes.client.CreateObject("SAPI.SpAudioFormat")
            fmt.Type = 26  # SAFT24kHz16BitMono
            stream.Format = fmt
            voice = comtypes.client.CreateObject("SAPI.SpVoice")
            voice.AudioOutputStream = stream
            voice.Speak(text)
            return bytes(stream.GetData())
        finally:
            comtypes.CoUninitialize()
    except Exception as exc:
        logger.debug("SAPI TTS synthesis failed: %s", exc)
        return b""


_SAPI_STT_SCRIPT = (
    "Add-Type -AssemblyName System.Speech; "
    "$eng = New-Object System.Speech.Recognition.SpeechRecognitionEngine; "
    "$hint = $env:CHERRY_STT_HINT; "
    "if ($hint -and $hint.Trim().Length -gt 0) { "
    "  $gb = New-Object System.Speech.Recognition.GrammarBuilder; "
    "  $gb.Append($hint.Trim()); "
    "  $hg = New-Object System.Speech.Recognition.Grammar($gb); "
    "  $hg.Priority = 10; "
    "  $eng.LoadGrammar($hg) "
    "}; "
    "$dg = New-Object System.Speech.Recognition.DictationGrammar; "
    "$eng.LoadGrammar($dg); "
    "$eng.SetInputToWaveFile($env:CHERRY_STT_WAV); "
    "$res = $eng.Recognize(); "
    "if ($res -and $res.Text) { [Console]::Out.Write($res.Text) }; "
    "$eng.Dispose()"
)


def _transcribe_pcm_sapi(
    pcm_bytes: bytes,
    sample_rate: int = 16000,
    hint_phrase: str = "",
) -> str:
    """Transcribe 16 kHz mono int16 PCM bytes locally via Windows System.Speech."""
    if sys.platform != "win32" or not pcm_bytes:
        return ""
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
            tmp_path = tmp.name
        with wave.open(tmp_path, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sample_rate)
            wf.writeframes(pcm_bytes)

        env = dict(os.environ)
        env["CHERRY_STT_WAV"] = tmp_path
        env["CHERRY_STT_HINT"] = hint_phrase.strip()
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", _SAPI_STT_SCRIPT],
            capture_output=True,
            text=True,
            timeout=10,
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return proc.stdout.strip() if proc.returncode == 0 else ""
    except Exception as exc:
        logger.debug("SAPI STT failed: %s", exc)
        return ""
    finally:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


class CherryRuntime:
    """Coordinates Gemini Live WebSocket session, AudioIO, Screen Vision, Tools, and HUD."""

    def __init__(self, cfg: CherryConfig, use_hud: bool = True) -> None:
        self.cfg = cfg
        self.use_hud = use_hud
        self.storage = CherryStorage(cfg.data_dir)
        self.indexer = AppIndexer(self.storage)
        self.gate = ConfirmationGate()
        self.vision = ScreenDiffCapturer(cfg.vision_diff_threshold)
        self.dispatcher = ToolDispatcher(
            self.storage,
            self.indexer,
            self.gate,
            screen_inspector=self.inspect_screen_now,
            vision_toggle_cb=self.set_vision_enabled,
            self_shutdown_cb=self.request_self_shutdown,
            screen_locator=self.locate_on_screen,
        )
        self.wake_detector = LocalWakeDetector(cfg.wake_word, cfg.mic_sample_rate)

        self.hud: CherryHUD | None = None
        self.audio: AudioIO | None = None
        self.hotkey_listener: GlobalHotkeyListener | None = None

        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop_event = threading.Event()
        self._async_stop: asyncio.Event | None = None
        self._session_queue: asyncio.Queue[tuple[str, Any]] | None = None
        self._self_shutdown_scheduled = False

        self.sleeping = False
        self.vision_enabled = cfg.screen_vision
        self._status = "Connecting"

        self.gate.set_request_callback(self._on_confirmation_requested)

    # ------------------------------------------------------------------
    # State & HUD Synchronization
    # ------------------------------------------------------------------
    def _set_status(self, status: str) -> None:
        self._status = status
        if self.hud is not None:
            self.hud.set_status(status)

    def _log_and_show(self, role: str, text: str, metadata: dict[str, Any] | None = None) -> None:
        clean = (text or "").strip()
        if not clean:
            return
        self.storage.append_chat_turn(role, clean, metadata)
        if self.hud is not None:
            self.hud.append_message(role, clean)
        logger.info("[%s] %s", role.upper(), clean)

    def _on_confirmation_requested(self, req: PendingConfirmation) -> None:
        if self.hud is not None:
            self.hud.show_confirmation(req.confirmation_id, req.reason)

    def _on_hud_confirm(self, confirmation_id: str, allow: bool) -> None:
        result = self.dispatcher.execute(
            "confirm_pending_action",
            {"allow": allow, "confirmation_id": confirmation_id},
            confirmed=True,
        )
        self._log_and_show("tool", result.get("message", "Confirmation handled"), {"confirmation_id": confirmation_id})

    def _on_hud_mute(self, muted: bool) -> None:
        if self.audio is not None:
            self.audio.muted = muted
            if muted:
                self.audio.clear_playback()
        if not self.sleeping:
            self._set_status("Paused" if muted else "Listening")

    def _on_hud_echo_guard(self, enabled: bool) -> None:
        if self.audio is not None:
            self.audio.echo_guard_enabled = enabled

    def _on_hud_vision(self, enabled: bool) -> None:
        self.vision_enabled = enabled
        if not enabled:
            self.vision.reset()

    def set_vision_enabled(self, enabled: bool) -> None:
        self._on_hud_vision(bool(enabled))
        if self.hud is not None:
            self.hud.set_vision(bool(enabled))

    def inspect_screen_now(self, question: str = "Describe what is currently on the screen.") -> dict[str, Any]:
        """Capture the current screen, stream a frame if connected, and describe it."""
        jpeg_bytes = self.vision.capture_now()
        if not jpeg_bytes:
            return {"status": "error", "message": "Unable to capture screen (check mss/Pillow installation)."}

        if self._loop is not None and self._session_queue is not None:
            try:
                self._loop.call_soon_threadsafe(self._enqueue_drop_oldest, ("image", jpeg_bytes))
            except RuntimeError:
                pass

        prompt = (question or "Describe what is currently on the screen.").strip()
        if self.cfg.gemini_api_key:
            try:
                from google import genai  # type: ignore
                from google.genai import types  # type: ignore

                client = genai.Client(
                    api_key=self.cfg.gemini_api_key,
                    http_options={"api_version": "v1alpha", "timeout": 12000},
                )
                resp = client.models.generate_content(
                    model="gemini-3.5-flash-lite",
                    contents=[
                        f"{prompt} Answer concisely based strictly on this screenshot.",
                        types.Part.from_bytes(data=jpeg_bytes, mime_type="image/jpeg"),
                    ],
                )
                summary = (getattr(resp, "text", None) or "").strip()
                if summary:
                    return {"status": "ok", "message": summary, "bytes": len(jpeg_bytes)}
            except Exception as exc:
                logger.warning("Screen inspection summary failed: %s", exc)

        return {
            "status": "ok",
            "message": f"Captured current screen frame ({len(jpeg_bytes)} bytes).",
            "bytes": len(jpeg_bytes),
        }

    def locate_on_screen(self, target: str) -> tuple[int, int] | None:
        """Visually locate a UI element on the current screen and return absolute (x, y) pixels."""
        jpeg_bytes = self.vision.capture_now()
        if not jpeg_bytes or not self.cfg.gemini_api_key:
            return None

        mon_left, mon_top, mon_w, mon_h = 0, 0, 0, 0
        try:
            import mss  # type: ignore

            enable_dpi_awareness()
            mss_cls = getattr(mss, "MSS", mss.mss)
            with mss_cls() as sct:
                mon = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
                mon_left = int(mon.get("left", 0))
                mon_top = int(mon.get("top", 0))
                mon_w = int(mon.get("width", 0))
                mon_h = int(mon.get("height", 0))
        except Exception:
            pass

        if mon_w <= 0 or mon_h <= 0:
            if sys.platform != "win32":
                return None
            mon_w = int(ctypes.windll.user32.GetSystemMetrics(0))
            mon_h = int(ctypes.windll.user32.GetSystemMetrics(1))
        if mon_w <= 0 or mon_h <= 0:
            return None

        try:
            from google import genai  # type: ignore
            from google.genai import types  # type: ignore
        except ImportError:
            return None

        client = genai.Client(
            api_key=self.cfg.gemini_api_key,
            http_options={"api_version": "v1alpha", "timeout": 12000},
        )
        prompt = (
            f"Locate the UI element '{target}' in this screenshot. "
            'Return ONLY JSON with no extra text: {"bbox": [ymin, xmin, ymax, xmax]} '
            "where coordinates are integers on a 0-1000 normalized scale. "
            'If not visible, return {"bbox": null}.'
        )
        img_part = types.Part.from_bytes(data=jpeg_bytes, mime_type="image/jpeg")

        for model_name in ("gemini-3.5-flash-lite", self.cfg.gemini_reasoning_model):
            try:
                resp = client.models.generate_content(
                    model=model_name,
                    contents=[prompt, img_part],
                )
                raw = (getattr(resp, "text", None) or "").strip()
                match = re.search(r"\{.*\}", raw, flags=re.DOTALL)
                if not match:
                    continue
                parsed = json.loads(match.group(0))
                bbox = parsed.get("bbox")
                if not isinstance(bbox, list) or len(bbox) not in (2, 4):
                    return None
                vals = [float(v) for v in bbox]
                scale = 1000.0 if max(vals) > 1.0 else 1.0
                if len(vals) == 4:
                    ymin, xmin, ymax, xmax = vals
                    nx = max(0.0, min(1.0, ((xmin + xmax) / 2.0) / scale))
                    ny = max(0.0, min(1.0, ((ymin + ymax) / 2.0) / scale))
                else:
                    ny = max(0.0, min(1.0, vals[0] / scale))
                    nx = max(0.0, min(1.0, vals[1] / scale))
                px = mon_left + min(mon_w - 1, max(0, int(round(nx * mon_w))))
                py = mon_top + min(mon_h - 1, max(0, int(round(ny * mon_h))))
                return (px, py)
            except Exception as exc:
                logger.debug("Visual screen locator (%s) failed: %s", model_name, exc)
        return None

    def toggle_sleep(self, sleep: bool | None = None) -> None:
        target = (not self.sleeping) if sleep is None else bool(sleep)
        self.sleeping = target
        if target:
            if self.audio is not None:
                self.audio.clear_playback()
            self._set_status("Sleeping")
            self._log_and_show("cherry", "Going to sleep. Say 'Cherry' or click Wake when you need me.")
        else:
            self._set_status("Listening")
            self._log_and_show("cherry", "I'm awake and listening!")

    def wake_up(self) -> None:
        """Wake Cherry from sleep/mute and bring the HUD forward."""
        was_inactive = self.sleeping or (self.audio is not None and self.audio.muted)
        self.sleeping = False
        if self.audio is not None and self.audio.muted:
            self.audio.muted = False
        if self.hud is not None:
            self.hud.set_muted(False)
            self.hud.bring_to_front()
        self._set_status("Listening")
        if was_inactive:
            self._log_and_show("cherry", "I'm awake and listening!")

    def _on_hotkey_triggered(self) -> None:
        action = self.cfg.hotkey_action
        logger.info("Global hotkey '%s' triggered (action=%s).", self.cfg.hotkey, action)
        if action == "stop":
            self.request_shutdown()
            if self.hud is not None:
                self.hud.close()
        elif action == "mute":
            new_muted = not (self.audio.muted if self.audio is not None else False)
            self._on_hud_mute(new_muted)
            if self.hud is not None:
                self.hud.set_muted(new_muted)
        else:
            self.toggle_sleep(None)

    def _start_hotkey_listener(self) -> None:
        bindings: list[tuple[str, Callable[[], None]]] = []
        if self.cfg.hotkey:
            bindings.append((self.cfg.hotkey, self._on_hotkey_triggered))
        if self.cfg.wake_hotkey and self.cfg.wake_hotkey != self.cfg.hotkey:
            bindings.append((self.cfg.wake_hotkey, self.wake_up))
        if bindings:
            self.hotkey_listener = GlobalHotkeyListener(bindings=bindings)
            self.hotkey_listener.start()

    def request_self_shutdown(self, delay_sec: float = 1.8) -> None:
        """Shut down Cherry cleanly after allowing any brief goodbye audio to play."""
        if self._self_shutdown_scheduled:
            return
        self._self_shutdown_scheduled = True
        logger.info("Self-shutdown requested; closing Cherry in %.1fs.", delay_sec)

        def _finish() -> None:
            self.request_shutdown()
            if self.hud is not None:
                self.hud.close()

        if delay_sec <= 0:
            _finish()
        else:
            timer = threading.Timer(delay_sec, _finish)
            timer.daemon = True
            timer.start()

    @staticmethod
    def is_self_shutdown_phrase(text: str) -> bool:
        return bool(
            re.search(
                r"\b(shut\s*down\s+yourself|close\s+yourself|exit\s+cherry|quit\s+cherry)\b",
                (text or "").lower(),
            )
        )

    def request_shutdown(self) -> None:
        self._stop_event.set()
        if self.hotkey_listener is not None:
            self.hotkey_listener.stop()
            self.hotkey_listener = None
        if self._loop is not None and self._async_stop is not None:
            try:
                self._loop.call_soon_threadsafe(self._async_stop.set)
            except RuntimeError:
                pass

    # ------------------------------------------------------------------
    # Audio Callbacks
    # ------------------------------------------------------------------
    def _on_mic_chunk(self, pcm_bytes: bytes) -> None:
        if self._stop_event.is_set():
            return
        if self.sleeping:
            if self.wake_detector.feed_pcm(pcm_bytes):
                self.toggle_sleep(False)
            return
        if self._loop is not None and self._session_queue is not None:
            try:
                self._loop.call_soon_threadsafe(self._enqueue_drop_oldest, ("audio", pcm_bytes))
            except RuntimeError:
                pass

    def _enqueue_drop_oldest(self, item: tuple[str, Any]) -> None:
        if self._session_queue is None:
            return
        if self._session_queue.full():
            try:
                self._session_queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            self._session_queue.put_nowait(item)
        except asyncio.QueueFull:
            pass

    def _on_rms_level(self, level: float) -> None:
        if self.hud is not None:
            self.hud.set_mic_level(level)

    # ------------------------------------------------------------------
    # Primary (NVIDIA NIM / MiniMax) & Fallback (Gemini) Reasoning
    # ------------------------------------------------------------------
    def _post_nvidia_nim_payload(
        self,
        payload_dict: dict[str, Any],
        timeout: float | None = None,
    ) -> dict[str, Any] | None:
        """Send a chat completions request to NVIDIA NIM and return parsed JSON."""
        if not self.cfg.nvidia_nim_api_key:
            return None
        url = f"{self.cfg.nvidia_nim_base_url}/chat/completions"
        data = json.dumps(payload_dict).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=data,
            method="POST",
            headers={
                "Authorization": f"Bearer {self.cfg.nvidia_nim_api_key}",
                "Content-Type": "application/json",
            },
        )
        effective_timeout = timeout if timeout is not None else self.cfg.nvidia_nim_timeout_sec
        try:
            with urllib.request.urlopen(req, timeout=effective_timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception as exc:
            logger.warning("NVIDIA NIM (%s) request failed: %s", self.cfg.nvidia_nim_model, exc)
            return None

    def _query_nvidia_nim_chat(
        self,
        messages: list[dict[str, Any]],
        *,
        use_tools: bool = True,
        timeout: float | None = None,
    ) -> str | None:
        """Query NVIDIA NIM chat completions with optional structured tool-calling loop."""
        convo = list(messages)
        openai_tools = convert_tools_to_openai(TOOL_DECLARATIONS) if use_tools else None

        for _hop in range(4):
            payload: dict[str, Any] = {
                "model": self.cfg.nvidia_nim_model,
                "messages": convo,
                "temperature": 0.4,
                "max_tokens": 512,
            }
            if openai_tools:
                payload["tools"] = openai_tools

            body = self._post_nvidia_nim_payload(payload, timeout=timeout)
            if not body:
                return None

            choices = body.get("choices") or []
            if not choices:
                return None
            msg = choices[0].get("message") or {}
            tool_calls = msg.get("tool_calls") or []

            if not tool_calls:
                content = msg.get("content") or ""
                cleaned = _strip_think_tags(str(content))
                return cleaned or None

            convo.append(
                {
                    "role": "assistant",
                    "content": msg.get("content") or "",
                    "tool_calls": tool_calls,
                }
            )
            for tc in tool_calls:
                fn = tc.get("function") or {}
                fn_name = str(fn.get("name") or "").strip()
                raw_args = fn.get("arguments") or "{}"
                try:
                    fn_args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
                except json.JSONDecodeError:
                    fn_args = {}

                result = self.dispatcher.execute(fn_name, fn_args)

                if result.get("status") != "confirm_required" and self.hud is not None:
                    self.hud.clear_confirmation(result.get("confirmation_id"))

                self._log_and_show(
                    "tool",
                    f"{fn_name} -> {result.get('message', result.get('status'))}",
                    {"tool": fn_name, "args": fn_args, "status": result.get("status")},
                )
                convo.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.get("id") or fn_name,
                        "content": json.dumps(result),
                    }
                )

        return None

    def _query_nvidia_nim(self, prompt: str) -> str | None:
        """Query NVIDIA NIM OpenAI-compatible chat completions endpoint."""
        return self._query_nvidia_nim_chat(
            [
                {"role": "system", "content": build_system_instruction(self.cfg, self.storage)},
                {"role": "user", "content": prompt},
            ],
            use_tools=False,
        )

    def _query_gemini_reasoning(self, prompt: str) -> str | None:
        """Query Gemini reasoning model as primary or fallback text model."""
        if not self.cfg.gemini_api_key:
            return None
        try:
            from google import genai  # type: ignore

            client = genai.Client(api_key=self.cfg.gemini_api_key, http_options={"api_version": "v1alpha"})
            resp = client.models.generate_content(
                model=self.cfg.gemini_reasoning_model,
                contents=prompt,
            )
            if getattr(resp, "text", None):
                return resp.text.strip()
        except Exception as exc:
            logger.warning("Gemini reasoning (%s) failed: %s", self.cfg.gemini_reasoning_model, exc)
        return None

    def reasoning_fallback(self, prompt: str) -> str:
        """Query primary reasoning provider first, then fall back to the secondary provider."""
        if self.cfg.primary_provider == "nvidia_nim":
            nim_reply = self._query_nvidia_nim(prompt)
            if nim_reply:
                return nim_reply
            gemini_reply = self._query_gemini_reasoning(prompt)
            if gemini_reply:
                return gemini_reply
        else:
            gemini_reply = self._query_gemini_reasoning(prompt)
            if gemini_reply:
                return gemini_reply
            nim_reply = self._query_nvidia_nim(prompt)
            if nim_reply:
                return nim_reply

        return "Primary and fallback model sessions are currently unavailable. Please check your API keys and network."

    def _probe_nvidia_nim(self) -> bool:
        """Verify the configured NVIDIA NIM model responds before entering NIM voice loop."""
        if not self.cfg.nvidia_nim_api_key:
            return False
        probe_timeout = min(10.0, self.cfg.nvidia_nim_timeout_sec)
        body = self._post_nvidia_nim_payload(
            {
                "model": self.cfg.nvidia_nim_model,
                "messages": [{"role": "user", "content": "ping"}],
                "max_tokens": 8,
            },
            timeout=probe_timeout,
        )
        return bool(body and body.get("choices"))

    async def _run_nim_voice_loop(self) -> bool:
        """Run voice loop backed by NVIDIA NIM (MiniMax) + Windows SAPI STT/TTS.

        Returns True if stopped cleanly, or False if NIM failed and Gemini fallback should take over.
        """
        assert self._async_stop is not None
        assert self._session_queue is not None

        logger.info("Starting primary voice session with NVIDIA NIM model: %s", self.cfg.nvidia_nim_model)
        if not self.sleeping:
            self._set_status("Listening")

        history: list[dict[str, Any]] = [
            {"role": "system", "content": build_system_instruction(self.cfg, self.storage)}
        ]
        voiced_buf = bytearray()
        silence_chunks = 0
        min_speech_bytes = int(self.cfg.mic_sample_rate * 2 * 0.45)

        while not self._async_stop.is_set():
            try:
                kind, payload = await asyncio.wait_for(self._session_queue.get(), timeout=0.2)
            except asyncio.TimeoutError:
                if voiced_buf and silence_chunks >= 4:
                    pass
                else:
                    if voiced_buf:
                        silence_chunks += 1
                    continue
                kind, payload = ("flush", b"")

            if self.sleeping:
                voiced_buf.clear()
                silence_chunks = 0
                continue

            if kind == "audio":
                samples = np.frombuffer(payload, dtype=np.int16)
                rms = float(np.sqrt(np.mean(np.square(samples.astype(np.float32))))) if samples.size else 0.0
                if rms > 550.0:
                    voiced_buf.extend(payload)
                    silence_chunks = 0
                    max_bytes = self.cfg.mic_sample_rate * 2 * 10
                    if len(voiced_buf) > max_bytes:
                        del voiced_buf[: len(voiced_buf) - max_bytes]
                    continue
                elif voiced_buf:
                    silence_chunks += 1
                    if silence_chunks < 8:
                        continue
            elif kind != "flush":
                continue

            if len(voiced_buf) < min_speech_bytes:
                voiced_buf.clear()
                silence_chunks = 0
                continue

            utterance = bytes(voiced_buf)
            voiced_buf.clear()
            silence_chunks = 0

            user_text = await asyncio.to_thread(_transcribe_pcm_sapi, utterance, self.cfg.mic_sample_rate)
            if not user_text:
                continue

            self._log_and_show("user", user_text)
            if self.is_self_shutdown_phrase(user_text):
                self._log_and_show("cherry", "Shutting down now. Goodbye!")
                self.request_self_shutdown(delay_sec=1.5)
                break
            if self.cfg.sleep_phrase in user_text.lower():
                self.toggle_sleep(True)
                continue

            history.append({"role": "user", "content": user_text})
            if len(history) > 21:
                history = [history[0]] + history[-20:]

            reply = await asyncio.to_thread(self._query_nvidia_nim_chat, history, use_tools=True)
            if reply is None:
                logger.warning("Primary NIM model '%s' failed; switching to Gemini fallback.", self.cfg.nvidia_nim_model)
                return False

            history.append({"role": "assistant", "content": reply})
            self._log_and_show("cherry", reply)
            if self.audio is not None and not self.sleeping:
                self._set_status("Speaking")
                pcm_out = await asyncio.to_thread(_synthesize_sapi_pcm, reply)
                if pcm_out:
                    self.audio.play_audio_chunk(pcm_out)
                self._set_status("Listening")

        return True

    # ------------------------------------------------------------------
    # Primary (MiniMax / NIM) + Fallback (Gemini Live) Async Loop
    # ------------------------------------------------------------------
    async def _run_live_async(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._async_stop = asyncio.Event()
        self._session_queue = asyncio.Queue(maxsize=120)

        # Warm app index on first run without blocking UI startup
        await asyncio.to_thread(self.indexer.get_index)

        if not self.cfg.nvidia_nim_api_key and not self.cfg.gemini_api_key:
            self._set_status("Error")
            self._log_and_show(
                "cherry",
                "Both NVIDIA_NIM_API_KEY and GEMINI_API_KEY are missing in .env.",
            )
            await self._async_stop.wait()
            return

        # Start AudioIO
        self.audio = AudioIO(
            mic_sample_rate=self.cfg.mic_sample_rate,
            speaker_sample_rate=self.cfg.speaker_sample_rate,
            channels=self.cfg.audio_channels,
            mic_device=self.cfg.mic_device,
            speaker_device=self.cfg.speaker_device,
            echo_guard=self.cfg.echo_guard,
            echo_duck_factor=self.cfg.echo_duck_factor,
            on_mic_chunk=self._on_mic_chunk,
            on_rms_level=self._on_rms_level,
        )
        try:
            self.audio.start()
        except Exception as exc:
            logger.warning("AudioIO failed to start (%s); running without audio hardware.", exc)

        try:
            if self.cfg.primary_provider == "nvidia_nim" and self.cfg.nvidia_nim_api_key:
                logger.info(
                    "Primary provider: nvidia_nim (%s); fallback: gemini (%s).",
                    self.cfg.nvidia_nim_model,
                    self.cfg.gemini_live_model,
                )
                self._set_status("Connecting")
                nim_ready = await asyncio.to_thread(self._probe_nvidia_nim)
                if nim_ready:
                    clean_exit = await self._run_nim_voice_loop()
                    if clean_exit or self._async_stop.is_set():
                        return
                else:
                    logger.warning(
                        "Primary model '%s' timed out or is unavailable; falling back to Gemini Live (%s).",
                        self.cfg.nvidia_nim_model,
                        self.cfg.gemini_live_model,
                    )

            if not self.cfg.gemini_api_key:
                self._set_status("Error")
                self._log_and_show(
                    "cherry",
                    f"Primary model {self.cfg.nvidia_nim_model} is unavailable and GEMINI_API_KEY fallback is missing.",
                )
                await self._async_stop.wait()
                return

            try:
                from google import genai  # type: ignore
                from google.genai import types  # type: ignore
            except ImportError as exc:
                self._set_status("Error")
                self._log_and_show("cherry", f"google-genai SDK is not installed: {exc}")
                await self._async_stop.wait()
                return

            client = genai.Client(api_key=self.cfg.gemini_api_key, http_options={"api_version": "v1alpha"})
            live_config = types.LiveConnectConfig(
                response_modalities=["AUDIO"],
                speech_config=types.SpeechConfig(
                    voice_config=types.VoiceConfig(
                        prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=self.cfg.voice_name)
                    )
                ),
                realtime_input_config=types.RealtimeInputConfig(
                    activity_handling=types.ActivityHandling.START_OF_ACTIVITY_INTERRUPTS,
                    automatic_activity_detection=types.AutomaticActivityDetection(
                        start_of_speech_sensitivity=types.StartSensitivity.START_SENSITIVITY_HIGH,
                        end_of_speech_sensitivity=types.EndSensitivity.END_SENSITIVITY_LOW,
                        prefix_padding_ms=250,
                        silence_duration_ms=700,
                    ),
                ),
                system_instruction=build_system_instruction(self.cfg, self.storage),
                tools=[types.Tool(function_declarations=TOOL_DECLARATIONS)],
                input_audio_transcription=types.AudioTranscriptionConfig(),
                output_audio_transcription=types.AudioTranscriptionConfig(),
            )

            models_to_try = [self.cfg.gemini_live_model]
            if self.cfg.gemini_live_fallback_model and self.cfg.gemini_live_fallback_model not in models_to_try:
                models_to_try.append(self.cfg.gemini_live_fallback_model)

            while not self._async_stop.is_set():
                connected = False
                for model_name in models_to_try:
                    if self._async_stop.is_set():
                        break
                    try:
                        logger.info("Connecting to Gemini Live model: %s", model_name)
                        self._set_status("Connecting")
                        async with client.aio.live.connect(model=model_name, config=live_config) as session:
                            connected = True
                            if not self.sleeping:
                                self._set_status("Listening")
                            await self._session_tasks(session, types)
                            break
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        logger.warning("Live session error on %s: %s", model_name, exc)
                if self._async_stop.is_set():
                    break
                if not connected:
                    self._set_status("Error")
                    await asyncio.sleep(3.0)
        finally:
            if self.audio is not None:
                self.audio.stop()
                self.audio = None

    async def _session_tasks(self, session: Any, types: Any) -> None:
        assert self._async_stop is not None
        assert self._session_queue is not None

        async def sender_loop() -> None:
            while not self._async_stop.is_set():
                try:
                    kind, payload = await asyncio.wait_for(self._session_queue.get(), timeout=0.25)
                except asyncio.TimeoutError:
                    continue
                if self.sleeping:
                    continue
                if kind == "audio":
                    await session.send_realtime_input(
                        audio=types.Blob(data=payload, mime_type=f"audio/pcm;rate={self.cfg.mic_sample_rate}")
                    )
                elif kind == "image":
                    await session.send_realtime_input(
                        video=types.Blob(data=payload, mime_type="image/jpeg")
                    )

        async def vision_loop() -> None:
            while not self._async_stop.is_set():
                await asyncio.sleep(self.cfg.vision_interval_sec)
                if not self.vision_enabled or self.sleeping:
                    continue
                jpeg_bytes = await asyncio.to_thread(self.vision.capture_if_changed)
                if jpeg_bytes:
                    self._enqueue_drop_oldest(("image", jpeg_bytes))

        async def receiver_loop() -> None:
            user_buf: list[str] = []
            cherry_buf: list[str] = []
            pending_tool_tasks: set[asyncio.Task[None]] = set()
            cancel_words = ("no", "cancel", "stop", "don't", "dont", "abort", "nope", "వద్దు", "క్యాన్సిల్")

            async def _dispatch_tool_calls(function_calls: list[Any]) -> None:
                fn_responses = []
                for fc in function_calls:
                    fn_name = getattr(fc, "name", "")
                    fn_args = dict(getattr(fc, "args", {}) or {})
                    call_id = getattr(fc, "id", None)

                    result = await asyncio.to_thread(self.dispatcher.execute, fn_name, fn_args)

                    if result.get("status") != "confirm_required" and self.hud is not None:
                        self.hud.clear_confirmation(result.get("confirmation_id"))

                    self._log_and_show(
                        "tool",
                        f"{fn_name} -> {result.get('message', result.get('status'))}",
                        {"tool": fn_name, "args": fn_args, "status": result.get("status")},
                    )
                    fn_responses.append(
                        types.FunctionResponse(id=call_id, name=fn_name, response=result)
                    )
                if not self._async_stop.is_set() and fn_responses:
                    await session.send_tool_response(function_responses=fn_responses)

            try:
                while not self._async_stop.is_set():
                    received_any = False
                    async for response in session.receive():
                        received_any = True
                        if self._async_stop.is_set():
                            break

                        # Handle server audio/text content
                        server_content = getattr(response, "server_content", None)
                        if server_content is not None:
                            in_tr = getattr(server_content, "input_transcription", None)
                            if in_tr and getattr(in_tr, "text", None):
                                user_buf.append(in_tr.text)

                            out_tr = getattr(server_content, "output_transcription", None)
                            if out_tr and getattr(out_tr, "text", None):
                                cherry_buf.append(out_tr.text)

                            model_turn = getattr(server_content, "model_turn", None)
                            if model_turn and getattr(model_turn, "parts", None):
                                for part in model_turn.parts:
                                    inline = getattr(part, "inline_data", None)
                                    if inline and getattr(inline, "data", None) and self.audio is not None:
                                        if not self.sleeping:
                                            self._set_status("Speaking")
                                            self.audio.play_audio_chunk(inline.data)
                                    elif getattr(part, "text", None):
                                        cherry_buf.append(part.text)

                            if getattr(server_content, "interrupted", False) and self.audio is not None:
                                self.audio.clear_playback()

                            if getattr(server_content, "turn_complete", False):
                                user_text = "".join(user_buf).strip()
                                user_buf.clear()
                                if user_text:
                                    self._log_and_show("user", user_text)
                                    low_u = user_text.lower()
                                    if self.gate.get_latest() is not None and any(w in low_u for w in cancel_words):
                                        res_cancel = self.dispatcher.execute(
                                            "confirm_pending_action",
                                            {"allow": False},
                                            confirmed=True,
                                        )
                                        if self.hud is not None:
                                            self.hud.clear_confirmation()
                                        self._log_and_show("tool", res_cancel.get("message", "Cancelled pending action."))
                                    if self.is_self_shutdown_phrase(user_text):
                                        self.request_self_shutdown(delay_sec=2.0)
                                    elif self.cfg.sleep_phrase in low_u:
                                        self.toggle_sleep(True)

                                cherry_text = "".join(cherry_buf).strip()
                                cherry_buf.clear()
                                if cherry_text:
                                    self._log_and_show("cherry", cherry_text)

                                if not self.sleeping:
                                    self._set_status("Listening")

                        # Handle structured tool calls asynchronously so audio/interruption keeps flowing
                        tool_call = getattr(response, "tool_call", None)
                        if tool_call and getattr(tool_call, "function_calls", None):
                            t = asyncio.create_task(
                                _dispatch_tool_calls(list(tool_call.function_calls)),
                                name="cherry-tool-dispatch",
                            )
                            pending_tool_tasks.add(t)
                            t.add_done_callback(pending_tool_tasks.discard)

                    if not received_any:
                        break
            finally:
                for t in list(pending_tool_tasks):
                    t.cancel()
                if pending_tool_tasks:
                    await asyncio.gather(*pending_tool_tasks, return_exceptions=True)

        async def stop_watcher() -> None:
            await self._async_stop.wait()

        async def wake_signal_watcher() -> None:
            wake_flag = self.cfg.data_dir / "wake.flag"
            while not self._async_stop.is_set():
                if wake_flag.exists():
                    try:
                        wake_flag.unlink(missing_ok=True)
                    except OSError:
                        pass
                    self.wake_up()
                await asyncio.sleep(0.25)

        tasks = [
            asyncio.create_task(sender_loop(), name="cherry-sender"),
            asyncio.create_task(vision_loop(), name="cherry-vision"),
            asyncio.create_task(receiver_loop(), name="cherry-receiver"),
            asyncio.create_task(wake_signal_watcher(), name="cherry-wake-watcher"),
            asyncio.create_task(stop_watcher(), name="cherry-stop-watcher"),
        ]
        try:
            done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            for task in done:
                exc = task.exception()
                if exc and not isinstance(exc, asyncio.CancelledError):
                    raise exc
        except asyncio.CancelledError:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise

    # ------------------------------------------------------------------
    # Entrypoints (with HUD or --no-hud)
    # ------------------------------------------------------------------
    def _run_async_worker(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self._run_live_async())
        except KeyboardInterrupt:
            pass
        finally:
            _shutdown_asyncio_loop(loop)

    def run(self) -> int:
        if not self.use_hud:
            self._start_hotkey_listener()
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            try:
                loop.run_until_complete(self._run_live_async())
            except KeyboardInterrupt:
                self.request_shutdown()
            finally:
                self.request_shutdown()
                _shutdown_asyncio_loop(loop)
            return 0

        callbacks = HUDCallbacks(
            on_toggle_mute=self._on_hud_mute,
            on_toggle_echo_guard=self._on_hud_echo_guard,
            on_toggle_vision=self._on_hud_vision,
            on_toggle_sleep=lambda: self.toggle_sleep(None),
            on_confirm_action=self._on_hud_confirm,
            on_close=self.request_shutdown,
        )
        self.hud = CherryHUD(
            callbacks=callbacks,
            initial_echo_guard=self.cfg.echo_guard,
            initial_vision=self.cfg.screen_vision,
            initial_status=self._status,
        )

        self._start_hotkey_listener()
        worker = threading.Thread(target=self._run_async_worker, name="cherry-async-worker", daemon=True)
        worker.start()
        try:
            self.hud.run()
        except KeyboardInterrupt:
            pass
        finally:
            self.request_shutdown()
            worker.join(timeout=3.0)
        return 0


def _shutdown_asyncio_loop(loop: asyncio.AbstractEventLoop) -> None:
    """Cancel pending tasks and close an asyncio event loop cleanly without warnings."""
    try:
        pending = [task for task in asyncio.all_tasks(loop) if not task.done()]
        for task in pending:
            task.cancel()
        if pending:
            loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
        loop.run_until_complete(loop.shutdown_asyncgens())
        if hasattr(loop, "shutdown_default_executor"):
            loop.run_until_complete(loop.shutdown_default_executor())
    except Exception:
        pass
    finally:
        asyncio.set_event_loop(None)
        if not loop.is_closed():
            loop.close()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Cherry — Windows Voice AI Assistant")
    parser.add_argument("--no-hud", action="store_true", help="Run in terminal-only mode without the floating HUD.")
    parser.add_argument("--write-pid", action="store_true", help="Record current process PID to data/cherry.pid.")
    return parser.parse_args(argv)


def _write_own_pid(cfg: CherryConfig) -> None:
    """Atomically record the running Cherry PID into data/cherry.pid."""
    try:
        cfg.data_dir.mkdir(parents=True, exist_ok=True)
        tmp = cfg.pid_file.with_suffix(".pid.tmp")
        tmp.write_text(str(os.getpid()), encoding="utf-8")
        os.replace(tmp, cfg.pid_file)
    except OSError:
        pass


def _cleanup_own_pid(cfg: CherryConfig) -> None:
    """Remove data/cherry.pid on exit if it belongs to the current process."""
    try:
        if cfg.pid_file.exists():
            recorded = cfg.pid_file.read_text(encoding="utf-8").strip()
            if recorded == str(os.getpid()):
                cfg.pid_file.unlink(missing_ok=True)
    except OSError:
        pass


def main(argv: list[str] | None = None) -> int:
    # Under pythonw.exe on Windows, sys.stdout/stderr may be None; guard against library writes.
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")

    enable_dpi_awareness()
    args = parse_args(argv)
    cfg = CherryConfig.from_env()
    configure_logging(cfg.log_level, cfg.log_file)
    if args.write_pid:
        _write_own_pid(cfg)

    use_hud = cfg.hud_enabled and not args.no_hud
    runtime = CherryRuntime(cfg, use_hud=use_hud)

    def _sig_handler(_signum, _frame) -> None:
        runtime.request_shutdown()
        if runtime.hud is not None:
            runtime.hud.close()

    for sig_name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, _sig_handler)
            except Exception:
                pass

    try:
        return runtime.run()
    except Exception:
        logger.exception("Unhandled error in Cherry main loop")
        return 1
    finally:
        _cleanup_own_pid(cfg)


if __name__ == "__main__":
    raise SystemExit(main())
