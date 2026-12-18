"""Structured Windows automation & vision tools with Gemini function schemas."""

from __future__ import annotations

import ctypes
import logging
import os
import subprocess
import sys
import time
import urllib.parse
import webbrowser
from ctypes import wintypes
from datetime import datetime
from pathlib import Path
from typing import Any

from app_indexer import AppIndexer
from config import enable_dpi_awareness
from safety import ConfirmationGate, evaluate_safety
from storage import CherryStorage

logger = logging.getLogger(__name__)

# Win32 Virtual-Key & Input constants
VK_CONTROL = 0x11
VK_RETURN = 0x0D
VK_ESCAPE = 0x1B
VK_V = 0x56
VK_F = 0x46
VK_MEDIA_NEXT_TRACK = 0xB0
VK_MEDIA_PREV_TRACK = 0xB1
VK_MEDIA_STOP = 0xB2
VK_MEDIA_PLAY_PAUSE = 0xB3

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
SW_MINIMIZE = 6
WM_CLOSE = 0x0010
CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002


# ----------------------------------------------------------------------
# Win32 ctypes helpers (64-bit safe argtypes / restypes)
# ----------------------------------------------------------------------
if sys.platform == "win32":
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _user32.OpenClipboard.argtypes = [wintypes.HWND]
    _user32.OpenClipboard.restype = wintypes.BOOL
    _user32.CloseClipboard.argtypes = []
    _user32.CloseClipboard.restype = wintypes.BOOL
    _user32.EmptyClipboard.argtypes = []
    _user32.EmptyClipboard.restype = wintypes.BOOL
    _user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
    _user32.IsClipboardFormatAvailable.restype = wintypes.BOOL
    _user32.GetClipboardData.argtypes = [wintypes.UINT]
    _user32.GetClipboardData.restype = wintypes.HANDLE
    _user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    _user32.SetClipboardData.restype = wintypes.HANDLE
    _user32.CreateWindowExW.argtypes = [
        wintypes.DWORD,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.HWND,
        wintypes.HMENU,
        wintypes.HINSTANCE,
        wintypes.LPVOID,
    ]
    _user32.CreateWindowExW.restype = wintypes.HWND
    _user32.DestroyWindow.argtypes = [wintypes.HWND]
    _user32.DestroyWindow.restype = wintypes.BOOL

    _kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    _kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    _kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    _kernel32.GlobalLock.restype = ctypes.c_void_p
    _kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    _kernel32.GlobalUnlock.restype = wintypes.BOOL
    _kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
    _kernel32.GlobalFree.restype = wintypes.HGLOBAL

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", wintypes.LONG),
            ("dy", wintypes.LONG),
            ("mouseData", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ctypes.c_size_t),
        ]

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", wintypes.WORD),
            ("wScan", wintypes.WORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ctypes.c_size_t),
        ]

    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = [
            ("uMsg", wintypes.DWORD),
            ("wParamL", wintypes.WORD),
            ("wParamH", wintypes.WORD),
        ]

    class _INPUT_UNION(ctypes.Union):
        _fields_ = [
            ("mi", MOUSEINPUT),
            ("ki", KEYBDINPUT),
            ("hi", HARDWAREINPUT),
        ]

    class INPUT(ctypes.Structure):
        _fields_ = [
            ("type", wintypes.DWORD),
            ("union", _INPUT_UNION),
        ]

    _user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
    _user32.SendInput.restype = wintypes.UINT


def _open_clipboard_with_retry(hwnd: int | None = None, retries: int = 5, delay: float = 0.03) -> bool:
    if sys.platform != "win32":
        return False
    for _ in range(retries):
        if _user32.OpenClipboard(hwnd):
            return True
        time.sleep(delay)
    return False


def get_clipboard_text() -> str | None:
    """Read CF_UNICODETEXT from the Windows clipboard, or return None if unavailable."""
    if sys.platform != "win32":
        return None
    if not _user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
        return None
    if not _open_clipboard_with_retry(None):
        return None
    try:
        handle = _user32.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            return None
        ptr = _kernel32.GlobalLock(handle)
        if not ptr:
            return None
        try:
            return ctypes.wstring_at(ptr)
        finally:
            _kernel32.GlobalUnlock(handle)
    finally:
        _user32.CloseClipboard()


def set_clipboard_text(text: str | None) -> bool:
    """Write text to the Windows clipboard (or clear it if text is None)."""
    if sys.platform != "win32":
        return False
    # Microsoft Win32 requirement: EmptyClipboard() + SetClipboardData() require a valid owner HWND.
    hwnd_message = ctypes.c_void_p(-3)
    owner_hwnd = _user32.CreateWindowExW(0, "STATIC", "", 0, 0, 0, 0, 0, hwnd_message, None, None, None)
    try:
        if not _open_clipboard_with_retry(owner_hwnd):
            return False
        try:
            _user32.EmptyClipboard()
            if text is None:
                return True
            encoded = text.encode("utf-16-le") + b"\x00\x00"
            h_mem = _kernel32.GlobalAlloc(GMEM_MOVEABLE, len(encoded))
            if not h_mem:
                return False
            ptr = _kernel32.GlobalLock(h_mem)
            if not ptr:
                _kernel32.GlobalFree(h_mem)
                return False
            try:
                ctypes.memmove(ptr, encoded, len(encoded))
            finally:
                _kernel32.GlobalUnlock(h_mem)
            if not _user32.SetClipboardData(CF_UNICODETEXT, h_mem):
                _kernel32.GlobalFree(h_mem)
                return False
            return True
        finally:
            _user32.CloseClipboard()
    finally:
        if owner_hwnd:
            _user32.DestroyWindow(owner_hwnd)


def _send_key(vk: int, key_up: bool = False) -> None:
    if sys.platform != "win32":
        return
    flags = KEYEVENTF_KEYUP if key_up else 0
    inp = INPUT(
        type=INPUT_KEYBOARD,
        union=_INPUT_UNION(ki=KEYBDINPUT(wVk=vk, wScan=0, dwFlags=flags, time=0, dwExtraInfo=0)),
    )
    _user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


def _press_key(vk: int) -> None:
    _send_key(vk, key_up=False)
    time.sleep(0.02)
    _send_key(vk, key_up=True)


def _press_combo(*vks: int) -> None:
    for vk in vks:
        _send_key(vk, key_up=False)
        time.sleep(0.015)
    for vk in reversed(vks):
        _send_key(vk, key_up=True)
        time.sleep(0.015)


def _click_at_pixel(x: int, y: int) -> None:
    if sys.platform != "win32":
        return
    _user32.SetCursorPos(x, y)
    time.sleep(0.03)
    down = INPUT(
        type=INPUT_MOUSE,
        union=_INPUT_UNION(mi=MOUSEINPUT(dx=0, dy=0, mouseData=0, dwFlags=MOUSEEVENTF_LEFTDOWN, time=0, dwExtraInfo=0)),
    )
    up = INPUT(
        type=INPUT_MOUSE,
        union=_INPUT_UNION(mi=MOUSEINPUT(dx=0, dy=0, mouseData=0, dwFlags=MOUSEEVENTF_LEFTUP, time=0, dwExtraInfo=0)),
    )
    _user32.SendInput(1, ctypes.byref(down), ctypes.sizeof(INPUT))
    time.sleep(0.02)
    _user32.SendInput(1, ctypes.byref(up), ctypes.sizeof(INPUT))


def _enumerate_windows() -> list[tuple[int, str, int]]:
    """Return list of (hwnd, title, pid) for visible top-level Windows."""
    if sys.platform != "win32":
        return []
    results: list[tuple[int, str, int]] = []
    EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

    def callback(hwnd: int, _lparam: int) -> bool:
        if _user32.IsWindowVisible(hwnd):
            length = _user32.GetWindowTextLengthW(hwnd)
            if length > 0:
                buf = ctypes.create_unicode_buffer(length + 1)
                _user32.GetWindowTextW(hwnd, buf, length + 1)
                title = buf.value.strip()
                if title:
                    pid = wintypes.DWORD()
                    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                    results.append((hwnd, title, int(pid.value)))
        return True

    _user32.EnumWindows(EnumWindowsProc(callback), 0)
    return results


# ----------------------------------------------------------------------
# Gemini Function Calling JSON Schemas
# ----------------------------------------------------------------------
TOOL_DECLARATIONS: list[dict[str, Any]] = [
    {
        "name": "open_app",
        "description": "Open a Windows application by name using fuzzy matching against installed apps.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "name": {"type": "STRING", "description": "Spoken or display name of the app, e.g. 'VS Code', 'Chrome', 'Notepad'."}
            },
            "required": ["name"],
        },
    },
    {
        "name": "close_app",
        "description": "Gracefully close a running Windows application by name.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "name": {"type": "STRING", "description": "Name of the app or window to close."},
                "force": {"type": "BOOLEAN", "description": "Force terminate if graceful close fails (requires confirmation)."},
            },
            "required": ["name"],
        },
    },
    {
        "name": "run_macro",
        "description": "Execute a saved multi-step custom macro from memory.json (e.g. 'coding mode', 'study mode').",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "name": {"type": "STRING", "description": "Name of the saved macro."}
            },
            "required": ["name"],
        },
    },
    {
        "name": "open_url",
        "description": "Open a web URL in the default browser / Google Chrome.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "url": {"type": "STRING", "description": "URL or domain to open."}
            },
            "required": ["url"],
        },
    },
    {
        "name": "play_youtube",
        "description": "Search or play a video on YouTube in the browser.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "query": {"type": "STRING", "description": "YouTube search query or video URL."}
            },
            "required": ["query"],
        },
    },
    {
        "name": "play_spotify",
        "description": "Search or play music on Spotify.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "query": {"type": "STRING", "description": "Song, artist, or playlist to search on Spotify."}
            },
            "required": ["query"],
        },
    },
    {
        "name": "control_media",
        "description": "Control media playback (play, pause, play_pause, next, prev, stop).",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {
                    "type": "STRING",
                    "description": "One of: play, pause, play_pause, next, prev, stop.",
                }
            },
            "required": ["action"],
        },
    },
    {
        "name": "control_volume",
        "description": "Set system master volume (0-100) or adjust by relative delta (e.g. '+10', '-15', 'mute', 'unmute').",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "level_or_delta": {
                    "type": "STRING",
                    "description": "Target percentage (0-100), delta ('+10', '-10'), or 'mute'/'unmute'.",
                }
            },
            "required": ["level_or_delta"],
        },
    },
    {
        "name": "control_brightness",
        "description": "Set primary display brightness percentage (0 to 100).",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "level": {"type": "INTEGER", "description": "Brightness percentage between 0 and 100."}
            },
            "required": ["level"],
        },
    },
    {
        "name": "type_text",
        "description": "Type text into the focused window using clipboard-safe Ctrl+V while preserving the previous clipboard.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "text": {"type": "STRING", "description": "Text to paste/type at the current cursor position."}
            },
            "required": ["text"],
        },
    },
    {
        "name": "click_website_text",
        "description": "Activate a link or text on the active webpage using Ctrl+F, typing the text, Escape, then Enter.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "text": {"type": "STRING", "description": "Visible link or button text to find and activate."}
            },
            "required": ["text"],
        },
    },
    {
        "name": "click_ui_element",
        "description": "Perform a DPI-aware mouse click at the center of a normalized vision bounding box [ymin, xmin, ymax, xmax].",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "description": {"type": "STRING", "description": "Short label of the UI element being clicked."},
                "bbox": {
                    "type": "ARRAY",
                    "items": {"type": "NUMBER"},
                    "description": "Normalized bounding box [ymin, xmin, ymax, xmax] in 0-1000 or 0-1 scale.",
                },
            },
            "required": ["description", "bbox"],
        },
    },
    {
        "name": "minimize_app",
        "description": "Minimize a visible application window matching the given name.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "name": {"type": "STRING", "description": "Name or partial title of the window to minimize."}
            },
            "required": ["name"],
        },
    },
    {
        "name": "minimize_all_apps",
        "description": "Minimize all open application windows except Cherry's HUD.",
        "parameters": {"type": "OBJECT", "properties": {}},
    },
    {
        "name": "get_system_stats",
        "description": "Get current Windows CPU, RAM, and battery usage statistics.",
        "parameters": {"type": "OBJECT", "properties": {}},
    },
    {
        "name": "get_current_time",
        "description": "Get the current local date, time, and day of week.",
        "parameters": {"type": "OBJECT", "properties": {}},
    },
    {
        "name": "refresh_apps",
        "description": "Re-scan Windows Start Menu, Registry, and UWP apps to update the app index.",
        "parameters": {"type": "OBJECT", "properties": {}},
    },
    {
        "name": "learn_app_path",
        "description": "Save a user-corrected executable path or URI for a spoken app name into memory.json.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "spoken_name": {"type": "STRING", "description": "Name spoken by the user."},
                "actual_path": {"type": "STRING", "description": "Actual file path or launch URI."},
            },
            "required": ["spoken_name", "actual_path"],
        },
    },
    {
        "name": "confirm_pending_action",
        "description": "Approve or cancel a sensitive action that is waiting for user confirmation.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "allow": {"type": "BOOLEAN", "description": "True to allow and execute, False to cancel."},
                "confirmation_id": {"type": "STRING", "description": "Optional pending confirmation ID."},
            },
            "required": ["allow"],
        },
    },
]


class ToolDispatcher:
    """Executes structured Cherry tools with safety gating and JSON results."""

    def __init__(
        self,
        storage: CherryStorage | None = None,
        indexer: AppIndexer | None = None,
        confirmation_gate: ConfirmationGate | None = None,
    ) -> None:
        self.storage = storage or CherryStorage()
        self.indexer = indexer or AppIndexer(self.storage)
        self.gate = confirmation_gate or ConfirmationGate()

    def execute(
        self,
        tool_name: str,
        args: dict[str, Any] | None = None,
        *,
        confirmed: bool = False,
    ) -> dict[str, Any]:
        """Validate safety, dispatch a tool call, and return a structured JSON dict."""
        name = (tool_name or "").strip()
        arguments = dict(args or {})

        # Pre-populate macro steps so safety gate can inspect chained tools
        if name == "run_macro" and "steps" not in arguments:
            macro_steps = self.storage.get_macro(str(arguments.get("name", "")))
            if macro_steps is not None:
                arguments["steps"] = macro_steps

        if not confirmed:
            decision = evaluate_safety(name, arguments)
            if decision.requires_confirmation:
                req = self.gate.create_request(name, arguments, decision.reason)
                return {
                    "status": "confirm_required",
                    "confirmation_id": req.confirmation_id,
                    "tool": name,
                    "message": f"Confirmation required: {decision.reason} Please say Allow or Cancel, or click the HUD button.",
                }

        handler = getattr(self, f"_tool_{name}", None)
        if handler is None:
            return {"status": "error", "message": f"Unknown or unsupported tool '{name}'."}

        try:
            if name == "run_macro":
                result = handler(name=arguments.get("name", ""), confirmed=confirmed)
            else:
                result = handler(**{k: v for k, v in arguments.items() if k != "steps"})
        except TypeError as exc:
            return {"status": "error", "message": f"Invalid arguments for '{name}': {exc}"}
        except Exception as exc:
            logger.exception("Tool '%s' failed", name)
            return {"status": "error", "message": f"Tool '{name}' failed: {exc}"}

        return result

    # ------------------------------------------------------------------
    # Tool implementations
    # ------------------------------------------------------------------
    def _tool_confirm_pending_action(
        self, allow: bool, confirmation_id: str | None = None
    ) -> dict[str, Any]:
        req = self.gate.resolve(allow=allow, confirmation_id=confirmation_id)
        if req is None:
            return {"status": "error", "message": "There is no pending action waiting for confirmation."}
        if not allow:
            return {
                "status": "ok",
                "message": f"Cancelled '{req.tool_name}'.",
                "confirmation_id": req.confirmation_id,
            }
        exec_result = self.execute(req.tool_name, req.args, confirmed=True)
        exec_result["confirmation_id"] = req.confirmation_id
        return exec_result

    def _tool_open_app(self, name: str) -> dict[str, Any]:
        query = (name or "").strip()
        if not query:
            return {"status": "error", "message": "Please provide an application name."}

        match = self.indexer.match_app(query)
        if not match:
            self.storage.record_failed_app_query(query)
            return {
                "status": "error",
                "message": f"Could not find an installed app matching '{query}'. Try saying 'refresh apps'.",
            }

        matched_name, target, score = match
        if sys.platform != "win32":
            return {
                "status": "error",
                "message": f"Matched '{matched_name}' ({target}), but launching Windows apps requires win32.",
            }

        try:
            if target.lower().startswith("shell:"):
                subprocess.Popen(
                    ["explorer.exe", target],
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            else:
                os.startfile(target)
            return {
                "status": "ok",
                "message": f"Opened {matched_name}.",
                "matched_app": matched_name,
                "target": target,
                "score": score,
            }
        except OSError as exc:
            return {"status": "error", "message": f"Failed to launch '{matched_name}': {exc}"}

    def _tool_close_app(self, name: str, force: bool = False) -> dict[str, Any]:
        query = (name or "").strip().lower()
        if not query:
            return {"status": "error", "message": "Please specify which app to close."}

        closed_count = 0
        if sys.platform == "win32":
            for hwnd, title, _pid in _enumerate_windows():
                if "cherry" in title.lower() and "hud" in title.lower():
                    continue
                if query in title.lower():
                    _user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
                    closed_count += 1

        if closed_count > 0 and not force:
            return {"status": "ok", "message": f"Sent close signal to {closed_count} '{name}' window(s)."}

        # Process fallback via psutil
        try:
            import psutil

            terminated = 0
            for proc in psutil.process_iter(["pid", "name"]):
                pname = (proc.info.get("name") or "").lower()
                if not pname:
                    continue
                if query in pname or pname.replace(".exe", "") == query:
                    if proc.pid == os.getpid():
                        continue
                    if force:
                        proc.kill()
                    else:
                        proc.terminate()
                    terminated += 1
            if terminated > 0:
                return {"status": "ok", "message": f"Closed {terminated} process(es) matching '{name}'."}
        except Exception as exc:
            if closed_count == 0:
                return {"status": "error", "message": f"Could not close '{name}': {exc}"}

        if closed_count > 0:
            return {"status": "ok", "message": f"Sent close signal to '{name}'."}
        return {"status": "error", "message": f"No running window or process matched '{name}'."}

    def _tool_run_macro(self, name: str, confirmed: bool = False) -> dict[str, Any]:
        macro_name = (name or "").strip()
        steps = self.storage.get_macro(macro_name)
        if not steps:
            return {"status": "error", "message": f"No macro named '{macro_name}' found in memory.json."}

        step_results: list[dict[str, Any]] = []
        for step in steps:
            if not isinstance(step, dict):
                continue
            sub_tool = str(step.get("tool", "")).strip()
            sub_args = step.get("args") if isinstance(step.get("args"), dict) else {}
            res = self.execute(sub_tool, sub_args, confirmed=confirmed)
            step_results.append({"tool": sub_tool, "result": res})
            if res.get("status") == "error":
                return {
                    "status": "error",
                    "message": f"Macro '{macro_name}' stopped on step '{sub_tool}': {res.get('message')}",
                    "steps": step_results,
                }
        return {"status": "ok", "message": f"Executed macro '{macro_name}'.", "steps": step_results}

    def _tool_open_url(self, url: str) -> dict[str, Any]:
        raw = (url or "").strip()
        if not raw:
            return {"status": "error", "message": "URL cannot be empty."}
        if not raw.startswith(("http://", "https://")):
            raw = f"https://{raw}"
        try:
            webbrowser.open(raw, new=2)
            return {"status": "ok", "message": f"Opened {raw} in browser.", "url": raw}
        except Exception as exc:
            return {"status": "error", "message": f"Failed to open URL '{raw}': {exc}"}

    def _tool_play_youtube(self, query: str) -> dict[str, Any]:
        q = (query or "").strip()
        if not q:
            return {"status": "error", "message": "Please provide a YouTube query or URL."}
        if q.startswith(("http://", "https://")) and ("youtube.com" in q or "youtu.be" in q):
            url = q
        else:
            url = f"https://www.youtube.com/results?search_query={urllib.parse.quote_plus(q)}"
        return self._tool_open_url(url)

    def _tool_play_spotify(self, query: str) -> dict[str, Any]:
        q = (query or "").strip()
        if not q:
            return {"status": "error", "message": "Please provide a song or artist for Spotify."}
        spotify_uri = f"spotify:search:{urllib.parse.quote(q)}"
        if sys.platform == "win32":
            try:
                os.startfile(spotify_uri)
                return {"status": "ok", "message": f"Searching Spotify for '{q}'.", "uri": spotify_uri}
            except OSError:
                pass
        web_url = f"https://open.spotify.com/search/{urllib.parse.quote(q)}"
        return self._tool_open_url(web_url)

    def _tool_control_media(self, action: str) -> dict[str, Any]:
        act = (action or "").strip().lower()
        key_map = {
            "play": VK_MEDIA_PLAY_PAUSE,
            "pause": VK_MEDIA_PLAY_PAUSE,
            "play_pause": VK_MEDIA_PLAY_PAUSE,
            "toggle": VK_MEDIA_PLAY_PAUSE,
            "next": VK_MEDIA_NEXT_TRACK,
            "skip": VK_MEDIA_NEXT_TRACK,
            "prev": VK_MEDIA_PREV_TRACK,
            "previous": VK_MEDIA_PREV_TRACK,
            "back": VK_MEDIA_PREV_TRACK,
            "stop": VK_MEDIA_STOP,
        }
        vk = key_map.get(act)
        if vk is None:
            return {
                "status": "error",
                "message": f"Unsupported media action '{action}'. Use play, pause, next, prev, or stop.",
            }
        if sys.platform != "win32":
            return {"status": "error", "message": "Media key control requires Windows."}
        _press_key(vk)
        return {"status": "ok", "message": f"Sent media command '{act}'."}

    def _tool_control_volume(self, level_or_delta: int | str) -> dict[str, Any]:
        if sys.platform != "win32":
            return {"status": "error", "message": "System volume control requires Windows."}
        try:
            from ctypes import POINTER, cast
            from comtypes import CLSCTX_ALL  # type: ignore
            from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume  # type: ignore
        except ImportError as exc:
            return {"status": "error", "message": f"pycaw/comtypes not installed: {exc}"}

        raw = str(level_or_delta).strip().lower()
        try:
            devices = AudioUtilities.GetSpeakers()
            # pycaw 2024+ exposes EndpointVolume directly or via Activate
            volume = getattr(devices, "EndpointVolume", None)
            if volume is None:
                interface = devices.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
                volume = cast(interface, POINTER(IAudioEndpointVolume))

            if raw in {"mute", "quiet"}:
                volume.SetMute(1, None)
                return {"status": "ok", "message": "Muted system volume."}
            if raw in {"unmute", "sound on"}:
                volume.SetMute(0, None)
                return {"status": "ok", "message": "Unmuted system volume."}

            current_pct = round(volume.GetMasterVolumeLevelScalar() * 100)
            if raw in {"up", "louder"}:
                target_pct = min(100, current_pct + 10)
            elif raw in {"down", "quieter", "lower"}:
                target_pct = max(0, current_pct - 10)
            elif raw.startswith(("+", "-")):
                target_pct = max(0, min(100, current_pct + int(float(raw))))
            else:
                target_pct = max(0, min(100, int(float(raw.rstrip("%")))))

            volume.SetMute(0, None)
            volume.SetMasterVolumeLevelScalar(target_pct / 100.0, None)
            return {"status": "ok", "message": f"Volume set to {target_pct}%.", "volume": target_pct}
        except Exception as exc:
            return {"status": "error", "message": f"Failed to adjust volume: {exc}"}

    def _tool_control_brightness(self, level: int) -> dict[str, Any]:
        if sys.platform != "win32":
            return {"status": "error", "message": "Brightness control requires Windows."}
        try:
            import screen_brightness_control as sbc  # type: ignore
        except ImportError as exc:
            return {"status": "error", "message": f"screen-brightness-control not installed: {exc}"}

        clamped = max(0, min(100, int(level)))
        try:
            sbc.set_brightness(clamped)
            return {"status": "ok", "message": f"Brightness set to {clamped}%.", "brightness": clamped}
        except Exception as exc:
            return {"status": "error", "message": f"Failed to set brightness: {exc}"}

    def _tool_type_text(self, text: str) -> dict[str, Any]:
        if sys.platform != "win32":
            return {"status": "error", "message": "type_text requires Windows clipboard and SendInput."}
        if text is None:
            return {"status": "error", "message": "Text cannot be None."}

        previous_clipboard = get_clipboard_text()
        try:
            if not set_clipboard_text(str(text)):
                return {"status": "error", "message": "Failed to access Windows clipboard."}
            time.sleep(0.03)
            _press_combo(VK_CONTROL, VK_V)
            # Allow target application time to consume clipboard before restoring
            time.sleep(0.08)
            return {"status": "ok", "message": f"Typed {len(text)} character(s) via clipboard-safe Ctrl+V."}
        finally:
            set_clipboard_text(previous_clipboard)

    def _tool_click_website_text(self, text: str) -> dict[str, Any]:
        target = (text or "").strip()
        if not target:
            return {"status": "error", "message": "Search text cannot be empty."}
        if sys.platform != "win32":
            return {"status": "error", "message": "click_website_text requires Windows."}

        _press_combo(VK_CONTROL, VK_F)
        time.sleep(0.1)
        paste_res = self._tool_type_text(target)
        if paste_res.get("status") != "ok":
            return paste_res
        time.sleep(0.1)
        _press_key(VK_ESCAPE)
        time.sleep(0.06)
        _press_key(VK_RETURN)
        return {"status": "ok", "message": f"Activated webpage text '{target}'."}

    def _tool_click_ui_element(self, description: str, bbox: list[float]) -> dict[str, Any]:
        if sys.platform != "win32":
            return {"status": "error", "message": "click_ui_element requires Windows."}
        if not isinstance(bbox, (list, tuple)) or len(bbox) not in (2, 4):
            return {"status": "error", "message": "bbox must be [ymin, xmin, ymax, xmax] or [x, y]."}

        enable_dpi_awareness()
        screen_w = _user32.GetSystemMetrics(0)
        screen_h = _user32.GetSystemMetrics(1)
        if screen_w <= 0 or screen_h <= 0:
            return {"status": "error", "message": "Failed to query screen dimensions."}

        vals = [float(v) for v in bbox]
        scale = 1000.0 if max(vals) > 1.0 else 1.0

        if len(vals) == 4:
            ymin, xmin, ymax, xmax = vals
            norm_x = max(0.0, min(1.0, ((xmin + xmax) / 2.0) / scale))
            norm_y = max(0.0, min(1.0, ((ymin + ymax) / 2.0) / scale))
        else:
            norm_x = max(0.0, min(1.0, vals[0] / scale))
            norm_y = max(0.0, min(1.0, vals[1] / scale))

        px = min(screen_w - 1, max(0, int(round(norm_x * screen_w))))
        py = min(screen_h - 1, max(0, int(round(norm_y * screen_h))))
        _click_at_pixel(px, py)
        return {
            "status": "ok",
            "message": f"Clicked '{description}' at ({px}, {py}).",
            "coordinates": {"x": px, "y": py},
        }

    def _tool_minimize_app(self, name: str) -> dict[str, Any]:
        query = (name or "").strip().lower()
        if not query:
            return {"status": "error", "message": "Please specify which app to minimize."}
        if sys.platform != "win32":
            return {"status": "error", "message": "minimize_app requires Windows."}

        minimized = 0
        for hwnd, title, _pid in _enumerate_windows():
            if query in title.lower():
                _user32.ShowWindow(hwnd, SW_MINIMIZE)
                minimized += 1
        if minimized == 0:
            return {"status": "error", "message": f"No visible window matched '{name}'."}
        return {"status": "ok", "message": f"Minimized {minimized} window(s) matching '{name}'."}

    def _tool_minimize_all_apps(self) -> dict[str, Any]:
        if sys.platform != "win32":
            return {"status": "error", "message": "minimize_all_apps requires Windows."}
        minimized = 0
        for hwnd, title, _pid in _enumerate_windows():
            low = title.lower()
            if "cherry" in low and "hud" in low:
                continue
            if low in {"program manager", "windows input experience"}:
                continue
            _user32.ShowWindow(hwnd, SW_MINIMIZE)
            minimized += 1
        return {"status": "ok", "message": f"Minimized {minimized} window(s)."}

    def _tool_get_system_stats(self) -> dict[str, Any]:
        try:
            import psutil
        except ImportError as exc:
            return {"status": "error", "message": f"psutil not installed: {exc}"}

        cpu = psutil.cpu_percent(interval=0.15)
        mem = psutil.virtual_memory()
        batt = psutil.sensors_battery()
        stats: dict[str, Any] = {
            "cpu_percent": round(cpu, 1),
            "ram_percent": round(mem.percent, 1),
            "ram_used_gb": round(mem.used / (1024**3), 2),
            "ram_total_gb": round(mem.total / (1024**3), 2),
            "battery_percent": round(batt.percent, 1) if batt else None,
            "power_plugged": bool(batt.power_plugged) if batt else None,
        }
        batt_str = f", Battery {stats['battery_percent']}%" if stats["battery_percent"] is not None else ""
        return {
            "status": "ok",
            "message": f"CPU {stats['cpu_percent']}%, RAM {stats['ram_percent']}% ({stats['ram_used_gb']}/{stats['ram_total_gb']} GB){batt_str}.",
            "stats": stats,
        }

    def _tool_get_current_time(self) -> dict[str, Any]:
        now = datetime.now().astimezone()
        formatted = now.strftime("%I:%M %p, %A, %B %d, %Y")
        return {
            "status": "ok",
            "message": f"It is {formatted}.",
            "iso": now.isoformat(timespec="seconds"),
        }

    def _tool_refresh_apps(self) -> dict[str, Any]:
        apps = self.indexer.refresh_index()
        return {
            "status": "ok",
            "message": f"Refreshed Windows app index with {len(apps)} applications.",
            "count": len(apps),
        }

    def _tool_learn_app_path(self, spoken_name: str, actual_path: str) -> dict[str, Any]:
        path_obj = Path(actual_path)
        if not actual_path.lower().startswith("shell:") and not path_obj.exists():
            return {"status": "error", "message": f"Path does not exist: {actual_path}"}
        self.indexer.learn_path(spoken_name, actual_path)
        return {
            "status": "ok",
            "message": f"Learned that '{spoken_name}' opens '{actual_path}'.",
        }
