"""Cherry — Real-time Windows Voice & Vision AI Assistant entry point."""

from __future__ import annotations

import argparse
import asyncio
import ctypes
import io
import json
import logging
import os
import signal
import sys
import threading
import time
import urllib.error
import urllib.request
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
    user_name = memory.get("user_name") or "the user"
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
        f"helping {user_name}.\n"
        "Language & Understanding:\n"
        "- Understand English and Tenglish (Telugu + English code-switching, e.g., "
        "'VS Code open chey', 'volume koncham tagginchu', 'YouTube lo lo-fi beats play chey') "
        "directly from raw audio.\n"
        "- Reply concisely and naturally in the user's preferred mix (mostly warm English, "
        "or light friendly Tenglish when the user speaks Tenglish).\n"
        "Behavior & Safety:\n"
        "- Use the provided structured tools to interact with Windows. Never invent raw shell commands.\n"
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

    def capture_if_changed(self) -> bytes | None:
        """Capture screen JPEG bytes if visual change exceeds threshold; otherwise return None."""
        try:
            import mss  # type: ignore
            from PIL import Image  # type: ignore
        except ImportError:
            return None

        enable_dpi_awareness()
        with mss.mss() as sct:
            monitor = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
            shot = sct.grab(monitor)
            img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")

        # Small grayscale thumbnail for fast diff comparison
        thumb = np.asarray(img.resize((160, 90)).convert("L"), dtype=np.float32)
        if self._prev_thumb is not None:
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
    """Registers a Windows global hotkey (e.g. Ctrl+Alt+S) on a dedicated Win32 message loop."""

    def __init__(self, spec: str, callback: Callable[[], None]) -> None:
        self.spec = spec
        self.callback = callback
        self._parsed = parse_hotkey(spec)
        self._thread: threading.Thread | None = None
        self._thread_id: int | None = None
        self._ready = threading.Event()
        self._hotkey_id = 1

    def start(self) -> bool:
        if sys.platform != "win32" or self._parsed is None:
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
        assert self._parsed is not None
        mods, vk = self._parsed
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
        if not user32.RegisterHotKey(None, self._hotkey_id, mods, vk):
            logger.warning("Failed to register global hotkey '%s' (err=%d).", self.spec, ctypes.get_last_error())
            self._ready.set()
            return

        self._thread_id = tid
        self._ready.set()
        logger.info("Registered global hotkey '%s'.", self.spec)

        msg = wintypes.MSG()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY and msg.wParam == self._hotkey_id:
                    try:
                        self.callback()
                    except Exception:
                        logger.exception("Global hotkey callback failed")
        finally:
            user32.UnregisterHotKey(None, self._hotkey_id)


class CherryRuntime:
    """Coordinates Gemini Live WebSocket session, AudioIO, Screen Vision, Tools, and HUD."""

    def __init__(self, cfg: CherryConfig, use_hud: bool = True) -> None:
        self.cfg = cfg
        self.use_hud = use_hud
        self.storage = CherryStorage(cfg.data_dir)
        self.indexer = AppIndexer(self.storage)
        self.gate = ConfirmationGate()
        self.dispatcher = ToolDispatcher(self.storage, self.indexer, self.gate)
        self.vision = ScreenDiffCapturer(cfg.vision_diff_threshold)
        self.wake_detector = LocalWakeDetector(cfg.wake_word, cfg.mic_sample_rate)

        self.hud: CherryHUD | None = None
        self.audio: AudioIO | None = None
        self.hotkey_listener: GlobalHotkeyListener | None = None

        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop_event = threading.Event()
        self._async_stop: asyncio.Event | None = None
        self._session_queue: asyncio.Queue[tuple[str, Any]] | None = None

        self.locked = cfg.require_passcode
        self.sleeping = False
        self.vision_enabled = cfg.screen_vision
        self._status = "Locked" if self.locked else "Connecting"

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
        if not self.locked and not self.sleeping:
            self._set_status("Paused" if muted else "Listening")

    def _on_hud_echo_guard(self, enabled: bool) -> None:
        if self.audio is not None:
            self.audio.echo_guard_enabled = enabled

    def _on_hud_vision(self, enabled: bool) -> None:
        self.vision_enabled = enabled
        if not enabled:
            self.vision.reset()

    def toggle_sleep(self, sleep: bool | None = None) -> None:
        if self.locked:
            return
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

    def unlock_with_passcode(self, code: str) -> bool:
        if not self.locked:
            return True
        if code.strip() == self.cfg.passcode.strip():
            self.locked = False
            self._set_status("Listening")
            self._log_and_show("cherry", "Unlocked! How can I help?")
            return True
        self._log_and_show("cherry", "Incorrect passcode.")
        return False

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
        if self.cfg.hotkey:
            self.hotkey_listener = GlobalHotkeyListener(self.cfg.hotkey, self._on_hotkey_triggered)
            self.hotkey_listener.start()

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
        if self._stop_event.is_set() or self.locked:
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
    # Reasoning Fallback (gemini-3.8-flash / NVIDIA NIM / Groq)
    # ------------------------------------------------------------------
    def _query_nvidia_nim(self, prompt: str) -> str | None:
        """Query NVIDIA NIM OpenAI-compatible chat completions endpoint."""
        if not self.cfg.nvidia_nim_api_key:
            return None
        url = f"{self.cfg.nvidia_nim_base_url}/chat/completions"
        payload = json.dumps(
            {
                "model": self.cfg.nvidia_nim_model,
                "messages": [
                    {"role": "system", "content": build_system_instruction(self.cfg, self.storage)},
                    {"role": "user", "content": prompt},
                ],
                "temperature": 0.4,
                "max_tokens": 512,
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=payload,
            method="POST",
            headers={
                "Authorization": f"Bearer {self.cfg.nvidia_nim_api_key}",
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            choices = body.get("choices") or []
            if choices:
                content = (choices[0].get("message") or {}).get("content")
                if content:
                    return str(content).strip()
        except Exception as exc:
            logger.warning("NVIDIA NIM fallback (%s) failed: %s", self.cfg.nvidia_nim_model, exc)
        return None

    def reasoning_fallback(self, prompt: str) -> str:
        """Query Gemini reasoning fallback model or NVIDIA NIM when Live is unavailable."""
        if self.cfg.gemini_api_key:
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
                logger.warning("Gemini reasoning fallback failed: %s", exc)

        nim_reply = self._query_nvidia_nim(prompt)
        if nim_reply:
            return nim_reply

        return "Live voice session is currently unavailable. Please check your API key and network."

    # ------------------------------------------------------------------
    # Gemini Live Async Loop
    # ------------------------------------------------------------------
    async def _run_live_async(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._async_stop = asyncio.Event()
        self._session_queue = asyncio.Queue(maxsize=120)

        # Warm app index on first run without blocking UI startup
        await asyncio.to_thread(self.indexer.get_index)

        if not self.cfg.gemini_api_key:
            self._set_status("Error")
            self._log_and_show(
                "cherry",
                "GEMINI_API_KEY is missing in .env. Add your key and restart Cherry.",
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

        client = genai.Client(api_key=self.cfg.gemini_api_key, http_options={"api_version": "v1alpha"})
        live_config = types.LiveConnectConfig(
            response_modalities=["AUDIO"],
            speech_config=types.SpeechConfig(
                voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=self.cfg.voice_name)
                )
            ),
            system_instruction=build_system_instruction(self.cfg, self.storage),
            tools=[types.Tool(function_declarations=TOOL_DECLARATIONS)],
            input_audio_transcription=types.AudioTranscriptionConfig(),
            output_audio_transcription=types.AudioTranscriptionConfig(),
        )

        models_to_try = [self.cfg.gemini_live_model]
        if self.cfg.gemini_live_fallback_model and self.cfg.gemini_live_fallback_model not in models_to_try:
            models_to_try.append(self.cfg.gemini_live_fallback_model)

        try:
            while not self._async_stop.is_set():
                connected = False
                for model_name in models_to_try:
                    if self._async_stop.is_set():
                        break
                    try:
                        logger.info("Connecting to Gemini Live model: %s", model_name)
                        self._set_status("Locked" if self.locked else "Connecting")
                        async with client.aio.live.connect(model=model_name, config=live_config) as session:
                            connected = True
                            if not self.locked and not self.sleeping:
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
                if self.locked or self.sleeping:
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
                if not self.vision_enabled or self.locked or self.sleeping:
                    continue
                jpeg_bytes = await asyncio.to_thread(self.vision.capture_if_changed)
                if jpeg_bytes:
                    self._enqueue_drop_oldest(("image", jpeg_bytes))

        async def receiver_loop() -> None:
            user_buf: list[str] = []
            cherry_buf: list[str] = []

            async for response in session.receive():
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
                                if not self.sleeping and not self.locked:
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
                            if self.cfg.sleep_phrase in user_text.lower():
                                self.toggle_sleep(True)

                        cherry_text = "".join(cherry_buf).strip()
                        cherry_buf.clear()
                        if cherry_text:
                            self._log_and_show("cherry", cherry_text)

                        if not self.locked and not self.sleeping:
                            self._set_status("Listening")

                # Handle structured tool calls
                tool_call = getattr(response, "tool_call", None)
                if tool_call and getattr(tool_call, "function_calls", None):
                    fn_responses = []
                    for fc in tool_call.function_calls:
                        fn_name = getattr(fc, "name", "")
                        fn_args = dict(getattr(fc, "args", {}) or {})
                        call_id = getattr(fc, "id", None)

                        if self.locked:
                            result = {"status": "error", "message": "Cherry is locked. Enter passcode first."}
                        else:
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
                    await session.send_tool_response(function_responses=fn_responses)

        async def stop_watcher() -> None:
            await self._async_stop.wait()

        tasks = [
            asyncio.create_task(sender_loop(), name="cherry-sender"),
            asyncio.create_task(vision_loop(), name="cherry-vision"),
            asyncio.create_task(receiver_loop(), name="cherry-receiver"),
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
        if self.cfg.is_passcode_insecure():
            logger.warning(
                "SECURITY WARNING: CHERRY_REQUIRE_PASSCODE is enabled with a default/weak passcode! "
                "Update CHERRY_PASSCODE in .env immediately."
            )

        if not self.use_hud:
            if self.locked:
                try:
                    entered = input("Cherry is locked. Enter passcode: ")
                except EOFError:
                    entered = ""
                if not self.unlock_with_passcode(entered):
                    logger.error("Invalid passcode. Exiting.")
                    return 1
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
            on_unlock_passcode=self.unlock_with_passcode,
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
