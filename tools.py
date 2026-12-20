"""Structured Windows automation & vision tools with Gemini function schemas."""

from __future__ import annotations

import ctypes
import logging
import os
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request
import webbrowser
from ctypes import wintypes
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from app_indexer import AppIndexer
from config import enable_dpi_awareness
from safety import ConfirmationGate, evaluate_safety
from storage import CherryStorage

logger = logging.getLogger(__name__)

# Win32 Virtual-Key & Input constants
VK_BACK = 0x08
VK_TAB = 0x09
VK_RETURN = 0x0D
VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_MENU = 0x12  # Alt
VK_ESCAPE = 0x1B
VK_SPACE = 0x20
VK_PRIOR = 0x21  # Page Up
VK_NEXT = 0x22   # Page Down
VK_END = 0x23
VK_HOME = 0x24
VK_LEFT = 0x25
VK_UP = 0x26
VK_RIGHT = 0x27
VK_DOWN = 0x28
VK_A = 0x41
VK_C = 0x43
VK_E = 0x45
VK_F = 0x46
VK_K = 0x4B
VK_L = 0x4C
VK_T = 0x54
VK_V = 0x56
VK_W = 0x57
VK_Z = 0x5A
VK_F2 = 0x71
VK_F5 = 0x74
VK_MEDIA_NEXT_TRACK = 0xB0
VK_MEDIA_PREV_TRACK = 0xB1
VK_MEDIA_STOP = 0xB2
VK_MEDIA_PLAY_PAUSE = 0xB3

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x1000
SW_MAXIMIZE = 3
SW_MINIMIZE = 6
SW_RESTORE = 9
WM_CLOSE = 0x0010
CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002

SAFE_KEY_ACTIONS: dict[str, tuple[int, ...]] = {
    "enter": (VK_RETURN,),
    "escape": (VK_ESCAPE,),
    "esc": (VK_ESCAPE,),
    "tab": (VK_TAB,),
    "space": (VK_SPACE,),
    "backspace": (VK_BACK,),
    "up": (VK_UP,),
    "down": (VK_DOWN,),
    "left": (VK_LEFT,),
    "right": (VK_RIGHT,),
    "home": (VK_HOME,),
    "end": (VK_END,),
    "page_up": (VK_PRIOR,),
    "page_down": (VK_NEXT,),
    "alt+up": (VK_MENU, VK_UP),
    "alt+left": (VK_MENU, VK_LEFT),
    "alt+right": (VK_MENU, VK_RIGHT),
    "ctrl+l": (VK_CONTROL, VK_L),
    "ctrl+f": (VK_CONTROL, VK_F),
    "ctrl+a": (VK_CONTROL, VK_A),
    "ctrl+c": (VK_CONTROL, VK_C),
    "ctrl+v": (VK_CONTROL, VK_V),
    "ctrl+z": (VK_CONTROL, VK_Z),
    "ctrl+enter": (VK_CONTROL, VK_RETURN),
    "f2": (VK_F2,),
    "f5": (VK_F5,),
}

MESSAGING_WEB_URLS: dict[str, str] = {
    "whatsapp": "https://web.whatsapp.com",
    "whatsapp web": "https://web.whatsapp.com",
    "telegram": "https://web.telegram.org",
    "telegram web": "https://web.telegram.org",
    "discord": "https://discord.com/app",
    "slack": "https://app.slack.com",
    "teams": "https://teams.microsoft.com",
    "microsoft teams": "https://teams.microsoft.com",
    "gmail": "https://mail.google.com",
    "instagram": "https://www.instagram.com/direct/inbox/",
    "chatgpt": "https://chatgpt.com",
}

APP_SEARCH_SHORTCUTS: dict[str, tuple[int, ...]] = {
    "discord": (VK_CONTROL, VK_K),
    "slack": (VK_CONTROL, VK_K),
    "teams": (VK_CONTROL, VK_E),
    "microsoft teams": (VK_CONTROL, VK_E),
    "whatsapp": (VK_CONTROL, VK_F),
    "telegram": (VK_CONTROL, VK_F),
    "phone link": (VK_CONTROL, VK_F),
}

CALLING_APP_HINTS: tuple[tuple[str, str], ...] = (
    ("whatsapp", "WhatsApp"),
    ("phone link", "Phone Link"),
    ("microsoft teams", "Microsoft Teams"),
    ("teams", "Microsoft Teams"),
    ("telegram", "Telegram"),
    ("discord", "Discord"),
    ("zoom", "Zoom"),
    ("google meet", "Google Meet"),
)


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
    _user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    _user32.ShowWindow.restype = wintypes.BOOL
    _user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    _user32.SetForegroundWindow.restype = wintypes.BOOL
    _user32.IsIconic.argtypes = [wintypes.HWND]
    _user32.IsIconic.restype = wintypes.BOOL
    _user32.GetForegroundWindow.argtypes = []
    _user32.GetForegroundWindow.restype = wintypes.HWND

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


def _click_at_pixel(x: int, y: int, click_type: str = "click") -> None:
    if sys.platform != "win32":
        return
    ctype = (click_type or "click").strip().lower()
    _user32.SetCursorPos(x, y)
    time.sleep(0.03)

    if ctype == "right_click":
        down_flag, up_flag = MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP
        repeats = 1
    elif ctype == "double_click":
        down_flag, up_flag = MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP
        repeats = 2
    else:
        down_flag, up_flag = MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP
        repeats = 1

    for idx in range(repeats):
        down = INPUT(
            type=INPUT_MOUSE,
            union=_INPUT_UNION(mi=MOUSEINPUT(dx=0, dy=0, mouseData=0, dwFlags=down_flag, time=0, dwExtraInfo=0)),
        )
        up = INPUT(
            type=INPUT_MOUSE,
            union=_INPUT_UNION(mi=MOUSEINPUT(dx=0, dy=0, mouseData=0, dwFlags=up_flag, time=0, dwExtraInfo=0)),
        )
        _user32.SendInput(1, ctypes.byref(down), ctypes.sizeof(INPUT))
        time.sleep(0.02)
        _user32.SendInput(1, ctypes.byref(up), ctypes.sizeof(INPUT))
        if idx + 1 < repeats:
            time.sleep(0.05)


def _scroll_at_screen(direction: str = "down", amount: int = 3) -> None:
    if sys.platform != "win32":
        return
    dir_low = (direction or "down").strip().lower()
    steps = max(1, min(20, int(amount)))
    delta = steps * 120
    if dir_low in {"down", "left"}:
        delta = -delta
    flag = MOUSEEVENTF_HWHEEL if dir_low in {"left", "right"} else MOUSEEVENTF_WHEEL
    inp = INPUT(
        type=INPUT_MOUSE,
        union=_INPUT_UNION(
            mi=MOUSEINPUT(
                dx=0,
                dy=0,
                mouseData=ctypes.c_ulong(delta & 0xFFFFFFFF).value,
                dwFlags=flag,
                time=0,
                dwExtraInfo=0,
            )
        ),
    )
    _user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


def _score_uia_name(target: str, candidate: str) -> float:
    t = target.strip().lower()
    c = candidate.strip().lower()
    if not t or not c:
        return 0.0
    if t == c:
        return 100.0

    t_words = re.findall(r"\w+", t)
    c_words = re.findall(r"\w+", c)

    if len(t_words) >= 2:
        if t in c:
            return 90.0 + min(8.0, len(t) / max(1.0, len(c)) * 8.0)
        # Never let a much shorter label (e.g. 'Delete') satisfy a specific phrase ('Delete for everyone')
        if len(c) < len(t) * 0.65:
            return 0.0
        overlap = len(set(t_words) & set(c_words)) / len(set(t_words))
        if overlap < 0.65:
            return 0.0
    else:
        if re.search(rf"(?<!\w){re.escape(t)}(?!\w)", c):
            if c.startswith(t) and len(c_words) <= 5:
                return 92.0
            if len(c_words) <= 3:
                return 86.0

    try:
        from rapidfuzz import fuzz  # type: ignore

        return float(fuzz.token_sort_ratio(t, c))
    except ImportError:
        import difflib

        return difflib.SequenceMatcher(None, t, c).ratio() * 100.0


def _find_uia_element_center(target: str, min_score: float = 80.0) -> tuple[int, int, str] | None:
    """Search active window (and desktop/taskbar fallback) via Windows UI Automation for a named UI element."""
    if sys.platform != "win32":
        return None
    query = (target or "").strip()
    if not query:
        return None
    try:
        import comtypes  # type: ignore
        import comtypes.client  # type: ignore

        comtypes.CoInitialize()
        try:
            uia_mod = comtypes.client.GetModule("UIAutomationCore.dll")
            uia = comtypes.client.CreateObject(
                "{ff48dba4-60ef-4201-aa87-54103eef594e}",
                interface=uia_mod.IUIAutomation,
            )
            true_cond = uia.CreateTrueCondition()

            roots: list[Any] = []
            fg = _user32.GetForegroundWindow()
            if fg:
                length = _user32.GetWindowTextLengthW(fg)
                fg_title = ""
                if length > 0:
                    buf = ctypes.create_unicode_buffer(length + 1)
                    _user32.GetWindowTextW(fg, buf, length + 1)
                    fg_title = buf.value.strip()
                if not ("cherry" in fg_title.lower() and "hud" in fg_title.lower()):
                    try:
                        roots.append(uia.ElementFromHandle(fg))
                    except Exception:
                        pass
            if not roots:
                for hwnd, title, _pid in _enumerate_windows():
                    if not ("cherry" in title.lower() and "hud" in title.lower()):
                        try:
                            roots.append(uia.ElementFromHandle(hwnd))
                            break
                        except Exception:
                            continue
            try:
                roots.append(uia.GetRootElement())
            except Exception:
                pass

            best: tuple[float, int, int, str] | None = None
            for root_idx, root in enumerate(roots):
                found = root.FindAll(uia_mod.TreeScope_Subtree, true_cond)
                count = min(found.Length, 450 if root_idx == 0 else 250)
                for idx in range(count):
                    try:
                        elem = found.GetElement(idx)
                        name = (elem.CurrentName or "").strip()
                        if not name:
                            continue
                        score = _score_uia_name(query, name)
                        if score < min_score:
                            continue
                        rect = elem.CurrentBoundingRectangle
                        if rect.right <= rect.left or rect.bottom <= rect.top:
                            continue
                        cx = int((rect.left + rect.right) // 2)
                        cy = int((rect.top + rect.bottom) // 2)
                        if best is None or score > best[0]:
                            best = (score, cx, cy, name)
                            if score >= 99.0:
                                return (cx, cy, name)
                    except Exception:
                        continue
                if best is not None:
                    return (best[1], best[2], best[3])
        finally:
            comtypes.CoUninitialize()
    except Exception as exc:
        logger.debug("UIA lookup failed for %r: %s", target, exc)
    return None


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
        "description": (
            "Open a Windows application by name (or common web app like YouTube/Gmail) "
            "using fuzzy matching against installed apps."
        ),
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
        "description": (
            "Search YouTube and automatically open and play the top matching video directly "
            "in the browser (or open a provided YouTube URL)."
        ),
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
        "description": "Type text into the focused window using clipboard-safe Ctrl+V while preserving the previous clipboard. Optionally press Enter afterward.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "text": {"type": "STRING", "description": "Text to paste/type at the current cursor position."},
                "press_enter": {
                    "type": "BOOLEAN",
                    "description": "Optional: press Enter after typing (default False).",
                },
            },
            "required": ["text"],
        },
    },
    {
        "name": "write_message",
        "description": (
            "Write or draft a message into the active chat/text box (or into a named target field / app) "
            "WITHOUT sending it. Preserves the user's previous clipboard."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "text": {"type": "STRING", "description": "Message text to write."},
                "target": {
                    "type": "STRING",
                    "description": "Optional visible input field label to click first (e.g., 'Type a message', 'Message', 'Reply').",
                },
                "app": {
                    "type": "STRING",
                    "description": "Optional app or website name to focus or open first (e.g., 'WhatsApp', 'Teams', 'Outlook', 'Gmail').",
                },
                "replace_existing": {
                    "type": "BOOLEAN",
                    "description": "Optional: clear existing draft text via Ctrl+A + Backspace before writing (default False).",
                },
            },
            "required": ["text"],
        },
    },
    {
        "name": "send_message",
        "description": (
            "Write and send a message in the active chat or to a specific contact/recipient in a messaging or email app "
            "(WhatsApp, Teams, Telegram, Discord, Slack, Phone Link, Outlook, Gmail, or the current active window)."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "message": {"type": "STRING", "description": "Message content to write and send."},
                "recipient": {
                    "type": "STRING",
                    "description": "Optional contact name, phone number, or email address to message.",
                },
                "app": {
                    "type": "STRING",
                    "description": "Optional messaging/email app or site (e.g., 'WhatsApp', 'Teams', 'Telegram', 'Discord', 'Slack', 'Phone Link', 'Outlook', 'Gmail').",
                },
                "subject": {
                    "type": "STRING",
                    "description": "Optional email subject (used for email / mailto).",
                },
                "send_key": {
                    "type": "STRING",
                    "description": "How to submit after typing: 'enter' (default), 'ctrl+enter' (for emails/multiline), or 'click_send'.",
                },
                "press_send": {
                    "type": "BOOLEAN",
                    "description": "Whether to send immediately after writing (default True; set False to only compose/draft).",
                },
            },
            "required": ["message"],
        },
    },
    {
        "name": "make_call",
        "description": (
            "Start a voice or video call to a contact or phone number in a calling app "
            "(WhatsApp, Phone Link, Microsoft Teams, Telegram, Discord, or the currently open chat), "
            "or dial a phone number via Windows tel: link."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "recipient": {
                    "type": "STRING",
                    "description": "Optional contact name or phone number to call (omit to call in the open chat).",
                },
                "app": {
                    "type": "STRING",
                    "description": "Optional app to call through (e.g., 'WhatsApp', 'Phone Link', 'Microsoft Teams', 'Telegram', 'Discord').",
                },
                "call_type": {
                    "type": "STRING",
                    "description": "Call mode: 'voice' (default) or 'video'.",
                },
            },
        },
    },
    {
        "name": "end_call",
        "description": "Hang up or leave the currently active voice or video call.",
        "parameters": {
            "type": "OBJECT",
            "properties": {},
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
        "name": "click_on_screen",
        "description": (
            "Find and click (or double_click / right_click) ANY visible UI element, folder, file, icon, button, "
            "or menu item anywhere on the screen in any application (File Explorer, Chrome, Desktop, Settings, etc.). "
            "Use 'double_click' to open folders, files, or desktop icons in File Explorer."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "target": {"type": "STRING", "description": "Visible label, folder/file name, or description of what to click."},
                "click_type": {
                    "type": "STRING",
                    "description": "One of: click (default), double_click (for opening files/folders/icons), right_click.",
                },
            },
            "required": ["target"],
        },
    },
    {
        "name": "click_ui_element",
        "description": "Perform a DPI-aware mouse click at normalized coordinates [ymin, xmin, ymax, xmax] or [y, x].",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "description": {"type": "STRING", "description": "Short label of the UI element being clicked."},
                "bbox": {
                    "type": "ARRAY",
                    "items": {"type": "NUMBER"},
                    "description": "Normalized bounding box [ymin, xmin, ymax, xmax] or [y, x] in 0-1000 or 0-1 scale.",
                },
                "click_type": {
                    "type": "STRING",
                    "description": "One of: click (default), double_click, right_click.",
                },
            },
            "required": ["description", "bbox"],
        },
    },
    {
        "name": "scroll_screen",
        "description": "Scroll the mouse wheel up, down, left, or right in the active window (File Explorer, browser, editor).",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "direction": {"type": "STRING", "description": "One of: down, up, left, right."},
                "amount": {"type": "INTEGER", "description": "Scroll wheel notches (1 to 20, default 3)."},
            },
            "required": ["direction"],
        },
    },
    {
        "name": "press_key_action",
        "description": (
            "Press a safe navigation or editing key/shortcut in the active window "
            "(e.g. 'enter', 'alt+up', 'alt+left', 'ctrl+l', 'f2', 'f5', 'up', 'down', 'escape', 'tab')."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "key": {"type": "STRING", "description": "Key or combo name from safe navigation keys."}
            },
            "required": ["key"],
        },
    },
    {
        "name": "open_folder",
        "description": "Open File Explorer or a specific folder path / special Windows folder (Downloads, Documents, Desktop, Pictures, Recycle Bin, This PC).",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "location": {"type": "STRING", "description": "Folder name (e.g. 'Downloads', 'Recycle Bin', 'This PC') or directory path."}
            },
            "required": ["location"],
        },
    },
    {
        "name": "inspect_screen",
        "description": "Capture and read what is currently visible on the user's screen to answer a question or inspect active windows/UI.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "question": {
                    "type": "STRING",
                    "description": "What to look for or read on the screen (defaults to summarizing what is visible).",
                }
            },
        },
    },
    {
        "name": "toggle_screen_vision",
        "description": "Enable or disable continuous live screen access / screen vision streaming.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "enabled": {"type": "BOOLEAN", "description": "True to turn screen access on, False to turn it off."}
            },
            "required": ["enabled"],
        },
    },
    {
        "name": "minimize_app",
        "description": "Minimize a visible application window matching the given name (or 'current' for the active window).",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "name": {"type": "STRING", "description": "Name or partial title of the window to minimize."}
            },
            "required": ["name"],
        },
    },
    {
        "name": "minimize_active_window",
        "description": "Minimize the currently focused foreground window or active browser window/tab.",
        "parameters": {"type": "OBJECT", "properties": {}},
    },
    {
        "name": "minimize_all_apps",
        "description": "Minimize all open application windows and tabs (show desktop) except Cherry's HUD.",
        "parameters": {"type": "OBJECT", "properties": {}},
    },
    {
        "name": "maximize_app",
        "description": "Maximize (or restore and maximize) a visible application window matching the given name (or 'current' for the active window).",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "name": {"type": "STRING", "description": "Name or partial title of the window to maximize."}
            },
            "required": ["name"],
        },
    },
    {
        "name": "maximize_active_window",
        "description": "Maximize the currently focused foreground window or active browser window.",
        "parameters": {"type": "OBJECT", "properties": {}},
    },
    {
        "name": "control_browser_tab",
        "description": "Control browser tabs: open a new tab, switch next/prev tab, reopen closed tab, close current tab, minimize, or maximize the window.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {
                    "type": "STRING",
                    "description": "One of: new_tab, next_tab, prev_tab, reopen_tab, close_tab, minimize, maximize.",
                }
            },
            "required": ["action"],
        },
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
    {
        "name": "shutdown_cherry",
        "description": (
            "Shut down and exit ONLY the Cherry assistant application cleanly "
            "(use when the user says 'shutdown yourself', 'close yourself', 'exit Cherry', "
            "'quit Cherry', or Tenglish/Telugu equivalents like 'close chesey', 'ఆఫ్ చేయి'). "
            "Does NOT shut down Windows."
        ),
        "parameters": {"type": "OBJECT", "properties": {}},
    },
]


class ToolDispatcher:
    """Executes structured Cherry tools with safety gating and JSON results."""

    def __init__(
        self,
        storage: CherryStorage | None = None,
        indexer: AppIndexer | None = None,
        confirmation_gate: ConfirmationGate | None = None,
        screen_inspector: Callable[[str], dict[str, Any]] | None = None,
        vision_toggle_cb: Callable[[bool], None] | None = None,
        self_shutdown_cb: Callable[[], None] | None = None,
        screen_locator: Callable[[str], tuple[int, int] | None] | None = None,
    ) -> None:
        self.storage = storage or CherryStorage()
        self.indexer = indexer or AppIndexer(self.storage)
        self.gate = confirmation_gate or ConfirmationGate()
        self.screen_inspector = screen_inspector
        self.vision_toggle_cb = vision_toggle_cb
        self.self_shutdown_cb = self_shutdown_cb
        self.screen_locator = screen_locator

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

    WEB_APP_URLS: dict[str, str] = {
        "youtube": "https://www.youtube.com",
        "yt": "https://www.youtube.com",
        "youtube music": "https://music.youtube.com",
        "gmail": "https://mail.google.com",
        "google": "https://www.google.com",
        "github": "https://github.com",
        "chatgpt": "https://chatgpt.com",
        "netflix": "https://www.netflix.com",
        "whatsapp web": "https://web.whatsapp.com",
    }

    @staticmethod
    def _resolve_special_folder(location: str) -> str | None:
        low = (location or "").strip().lower()
        if not low:
            return None
        home = Path.home()
        desktop = home / "OneDrive" / "Desktop"
        if not desktop.exists():
            desktop = home / "Desktop"
        folder_map = {
            "recycle bin": "shell:RecycleBinFolder",
            "trash": "shell:RecycleBinFolder",
            "this pc": "shell:MyComputerFolder",
            "my computer": "shell:MyComputerFolder",
            "file explorer": "explorer.exe",
            "file manager": "explorer.exe",
            "files": "explorer.exe",
            "downloads": str(home / "Downloads"),
            "documents": str(home / "Documents"),
            "desktop": str(desktop),
            "pictures": str(home / "Pictures"),
            "music": str(home / "Music"),
            "videos": str(home / "Videos"),
        }
        return folder_map.get(low)

    def _tool_open_folder(self, location: str) -> dict[str, Any]:
        raw = (location or "").strip()
        if not raw:
            return {"status": "error", "message": "Please specify a folder name or path."}
        target = self._resolve_special_folder(raw) or raw
        if sys.platform != "win32":
            return {"status": "error", "message": "open_folder requires Windows."}
        try:
            if target.lower().startswith("shell:"):
                subprocess.Popen(
                    ["explorer.exe", target],
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            elif target.lower() == "explorer.exe":
                subprocess.Popen(["explorer.exe"])
            else:
                path_obj = Path(target).expanduser()
                if not path_obj.exists():
                    return {"status": "error", "message": f"Folder does not exist: {target}"}
                os.startfile(str(path_obj))
            return {"status": "ok", "message": f"Opened '{raw}' in File Explorer.", "target": target}
        except OSError as exc:
            return {"status": "error", "message": f"Failed to open '{raw}': {exc}"}

    def _tool_open_app(self, name: str) -> dict[str, Any]:
        query = (name or "").strip()
        if not query:
            return {"status": "error", "message": "Please provide an application name."}

        special_folder = self._resolve_special_folder(query)
        if special_folder is not None:
            return self._tool_open_folder(query)

        web_url = self.WEB_APP_URLS.get(query.lower())
        if web_url:
            return self._tool_open_url(web_url)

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

    def _resolve_youtube_video_url(self, query: str) -> tuple[str, bool]:
        """Resolve a YouTube search query to the top matching watch URL for direct playback."""
        search_url = f"https://www.youtube.com/results?search_query={urllib.parse.quote_plus(query)}"
        req = urllib.request.Request(
            search_url,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
                ),
                "Accept-Language": "en-US,en;q=0.9",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=6) as resp:
                html = resp.read().decode("utf-8", errors="ignore")
            match = re.search(r'"videoRenderer":\{"videoId":"([A-Za-z0-9_-]{11})"', html)
            if not match:
                match = re.search(r'"videoId":"([A-Za-z0-9_-]{11})"', html)
            if match:
                video_id = match.group(1)
                return (f"https://www.youtube.com/watch?v={video_id}&autoplay=1", True)
        except Exception as exc:
            logger.debug("YouTube top-video resolution fell back to search results: %s", exc)
        return (search_url, False)

    def _tool_play_youtube(self, query: str) -> dict[str, Any]:
        q = (query or "").strip()
        if not q:
            return {"status": "error", "message": "Please provide a YouTube query or URL."}
        if q.startswith(("http://", "https://")) and ("youtube.com" in q or "youtu.be" in q):
            res = self._tool_open_url(q)
            if res.get("status") == "ok":
                res["message"] = f"Playing YouTube URL {q}."
            return res

        url, is_direct = self._resolve_youtube_video_url(q)
        res = self._tool_open_url(url)
        if res.get("status") == "ok" and is_direct:
            res["message"] = f"Playing '{q}' on YouTube ({url})."
        return res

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

    def _tool_type_text(self, text: str, press_enter: bool = False) -> dict[str, Any]:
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
            if press_enter:
                _press_key(VK_RETURN)
            return {"status": "ok", "message": f"Typed {len(text)} character(s) via clipboard-safe Ctrl+V."}
        finally:
            set_clipboard_text(previous_clipboard)

    def _focus_or_launch_app(self, app_name: str) -> dict[str, Any]:
        """Bring an existing matching window to the foreground, or launch the app/web chat."""
        query = (app_name or "").strip()
        if not query:
            return {"status": "ok", "message": "Using active window."}
        low = query.lower()

        if sys.platform == "win32":
            for hwnd, title, _pid in _enumerate_windows():
                if self._is_ignored_window_title(title):
                    continue
                if low in title.lower():
                    if hasattr(_user32, "IsIconic") and _user32.IsIconic(hwnd):
                        _user32.ShowWindow(hwnd, SW_RESTORE)
                    _user32.SetForegroundWindow(hwnd)
                    time.sleep(0.2)
                    return {"status": "ok", "message": f"Focused '{title}'.", "focused": True}

        if low in MESSAGING_WEB_URLS and ("web" in low or low in {"gmail", "instagram", "chatgpt"}):
            res = self._tool_open_url(MESSAGING_WEB_URLS[low])
            time.sleep(1.0)
            return res

        open_res = self._tool_open_app(query)
        if open_res.get("status") == "ok":
            time.sleep(1.0)
            return open_res

        if low in MESSAGING_WEB_URLS:
            res = self._tool_open_url(MESSAGING_WEB_URLS[low])
            time.sleep(1.2)
            return res
        return open_res

    def _focus_recipient_chat(self, recipient: str, app_hint: str = "") -> dict[str, Any]:
        """Search for and open a recipient conversation inside the focused messaging app."""
        target = (recipient or "").strip()
        if not target:
            return {"status": "ok", "message": "No recipient search needed."}

        low_app = (app_hint or "").strip().lower()
        shortcut = next((sc for key, sc in APP_SEARCH_SHORTCUTS.items() if key in low_app), None)
        if shortcut is not None:
            _press_combo(*shortcut)
        else:
            search_click = self._tool_click_on_screen("Search")
            if search_click.get("status") != "ok":
                _press_combo(VK_CONTROL, VK_F)

        time.sleep(0.15)
        _press_combo(VK_CONTROL, VK_A)
        _press_key(VK_BACK)
        paste_res = self._tool_type_text(target)
        if paste_res.get("status") != "ok":
            return paste_res

        time.sleep(0.55)
        click_res = self._tool_click_on_screen(target)
        if click_res.get("status") == "ok":
            time.sleep(0.2)
            return click_res

        _press_key(VK_RETURN)
        time.sleep(0.25)
        return {"status": "ok", "message": f"Selected top search result for '{target}'."}

    def _submit_message_input(self, send_key: str = "enter") -> dict[str, Any]:
        """Submit the currently drafted message via Enter, Ctrl+Enter, or Send button click."""
        mode = (send_key or "enter").strip().lower().replace(" ", "")
        if mode in {"ctrl+enter", "ctrl+return"}:
            _press_combo(VK_CONTROL, VK_RETURN)
            return {"status": "ok", "method": "ctrl+enter"}
        if mode in {"click_send", "button", "send_button"}:
            res = self._tool_click_on_screen("Send", click_type="click")
            if res.get("status") == "ok":
                return {"status": "ok", "method": "click_send"}
        _press_key(VK_RETURN)
        return {"status": "ok", "method": "enter"}

    def _tool_write_message(
        self,
        text: str,
        target: str | None = None,
        app: str | None = None,
        replace_existing: bool = False,
    ) -> dict[str, Any]:
        if sys.platform != "win32":
            return {"status": "error", "message": "write_message requires Windows."}
        content = "" if text is None else str(text)
        if not content.strip():
            return {"status": "error", "message": "Message text cannot be empty."}

        if app and app.strip():
            app_res = self._focus_or_launch_app(app)
            if app_res.get("status") == "error":
                return app_res

        if target and target.strip():
            click_res = self._tool_click_on_screen(target.strip(), click_type="click")
            if click_res.get("status") != "ok":
                return click_res
            time.sleep(0.1)

        if replace_existing:
            _press_combo(VK_CONTROL, VK_A)
            time.sleep(0.05)
            _press_key(VK_BACK)
            time.sleep(0.05)

        type_res = self._tool_type_text(content)
        if type_res.get("status") != "ok":
            return type_res
        return {"status": "ok", "message": f"Wrote message ({len(content)} character(s))."}

    def _tool_send_message(
        self,
        message: str,
        recipient: str | None = None,
        app: str | None = None,
        subject: str | None = None,
        send_key: str = "enter",
        press_send: bool = True,
    ) -> dict[str, Any]:
        if sys.platform != "win32":
            return {"status": "error", "message": "send_message requires Windows."}
        body = "" if message is None else str(message)
        if not body.strip():
            return {"status": "error", "message": "Message cannot be empty."}

        target_recipient = (recipient or "").strip()
        target_app = (app or "").strip()
        low_app = target_app.lower()

        # Email mailto fast path when recipient is an email address
        if target_recipient and "@" in target_recipient and (
            not low_app or any(hint in low_app for hint in ("mail", "gmail", "outlook", "email"))
        ):
            params = {"body": body}
            if subject and subject.strip():
                params["subject"] = subject.strip()
            mailto_url = f"mailto:{urllib.parse.quote(target_recipient)}?{urllib.parse.urlencode(params)}"
            if not webbrowser.open(mailto_url, new=2):
                return {"status": "error", "message": f"Failed to open email draft for '{target_recipient}'."}
            if press_send:
                time.sleep(1.0)
                if send_key.strip().lower() == "click_send":
                    self._submit_message_input("click_send")
                else:
                    self._submit_message_input("ctrl+enter")
            return {
                "status": "ok",
                "message": f"{'Prepared and sent' if press_send else 'Prepared'} email to {target_recipient}.",
                "recipient": target_recipient,
            }

        # WhatsApp phone-number deep link fast path
        _tel_val, digits_only = self._extract_phone_digits(target_recipient)
        if digits_only and "whatsapp" in low_app:
            encoded = urllib.parse.quote(body)
            wa_uri = f"whatsapp://send?phone={digits_only}&text={encoded}"
            opened = webbrowser.open(wa_uri, new=2)
            if not opened:
                opened = webbrowser.open(f"https://wa.me/{digits_only}?text={encoded}", new=2)
            if not opened:
                return {"status": "error", "message": f"Failed to open WhatsApp chat for '{target_recipient}'."}
            if press_send:
                time.sleep(1.3)
                self._submit_message_input(send_key)
            return {
                "status": "ok",
                "message": f"{'Sent' if press_send else 'Drafted'} WhatsApp message to {target_recipient}.",
                "recipient": target_recipient,
            }

        # General messaging / active chat flow
        if target_app:
            app_res = self._focus_or_launch_app(target_app)
            if app_res.get("status") == "error":
                return app_res

        if target_recipient:
            rcpt_res = self._focus_recipient_chat(target_recipient, app_hint=target_app)
            if rcpt_res.get("status") == "error":
                return rcpt_res

        type_res = self._tool_type_text(body)
        if type_res.get("status") != "ok":
            return type_res

        if not press_send:
            return {
                "status": "ok",
                "message": f"Drafted message{' for ' + target_recipient if target_recipient else ''}.",
            }

        time.sleep(0.06)
        submit_res = self._submit_message_input(send_key)
        return {
            "status": "ok",
            "message": f"Sent message{' to ' + target_recipient if target_recipient else ''}.",
            "method": submit_res.get("method", "enter"),
        }

    @staticmethod
    def _extract_phone_digits(recipient: str) -> tuple[str, str]:
        """Return (tel_uri_value, digits_only) if recipient looks like a phone number, else ('', '')."""
        raw = (recipient or "").strip()
        if not raw or any(ch.isalpha() for ch in raw):
            return ("", "")
        digits_only = re.sub(r"[^\d]", "", raw)
        if len(digits_only) < 7:
            return ("", "")
        tel_value = f"+{digits_only}" if raw.startswith("+") else digits_only
        return (tel_value, digits_only)

    def _resolve_calling_app(self, app: str | None, is_phone_number: bool) -> str:
        """Pick the requested app, or detect an already-open calling app, defaulting to WhatsApp."""
        explicit = (app or "").strip()
        if explicit:
            return explicit
        if is_phone_number:
            return "phone"
        if sys.platform == "win32":
            for _hwnd, title, _pid in _enumerate_windows():
                if self._is_ignored_window_title(title):
                    continue
                low_title = title.lower()
                for hint, canonical in CALLING_APP_HINTS:
                    if hint in low_title:
                        return canonical
        return "WhatsApp"

    def _click_first_matching_target(
        self,
        targets: tuple[str, ...],
        vision_description: str,
        click_type: str = "click",
    ) -> dict[str, Any]:
        """Try UIA lookup across all candidate labels first, then invoke visual locator once."""
        for label in targets:
            uia_hit = _find_uia_element_center(label)
            if uia_hit is not None:
                px, py, matched_name = uia_hit
                _click_at_pixel(px, py, click_type=click_type)
                return {
                    "status": "ok",
                    "message": f"Clicked '{matched_name}' at ({px}, {py}).",
                    "method": "uia",
                    "coordinates": {"x": px, "y": py},
                }

        if self.screen_locator is not None:
            coords = self.screen_locator(vision_description)
            if coords is not None:
                px, py = coords
                _click_at_pixel(px, py, click_type=click_type)
                return {
                    "status": "ok",
                    "message": f"Clicked '{vision_description}' at ({px}, {py}).",
                    "method": "vision",
                    "coordinates": {"x": px, "y": py},
                }

        return {
            "status": "error",
            "message": f"Could not find UI button ({', '.join(targets)}) on screen.",
        }

    def _tool_make_call(
        self,
        recipient: str | None = None,
        app: str | None = None,
        call_type: str = "voice",
    ) -> dict[str, Any]:
        if sys.platform != "win32":
            return {"status": "error", "message": "make_call requires Windows."}

        mode = "video" if "video" in (call_type or "voice").strip().lower() else "voice"
        target_recipient = (recipient or "").strip()
        target_app = (app or "").strip()

        if mode == "video":
            call_targets = ("Video call", "Start video call", "Start a video call", "Video")
            vision_prompt = "Video call camera icon button in the active chat or call header"
        else:
            call_targets = ("Voice call", "Audio call", "Start voice call", "Start an audio call", "Call", "Dial")
            vision_prompt = "Voice call phone receiver icon button in the active chat or call header"

        tel_value, digits_only = self._extract_phone_digits(target_recipient)
        low_app = target_app.lower()

        # Phone number via WhatsApp deep link
        if digits_only and "whatsapp" in low_app:
            opened = webbrowser.open(f"whatsapp://send?phone={digits_only}", new=2)
            if not opened:
                opened = webbrowser.open(f"https://wa.me/{digits_only}", new=2)
            if not opened:
                return {"status": "error", "message": f"Failed to open WhatsApp for '{target_recipient}'."}
            time.sleep(1.3)
            click_res = self._click_first_matching_target(call_targets, vision_prompt)
            if click_res.get("status") != "ok":
                return click_res
            return {
                "status": "ok",
                "message": f"Started WhatsApp {mode} call to {target_recipient}.",
                "recipient": target_recipient,
                "app": "WhatsApp",
                "call_type": mode,
                "method": click_res.get("method"),
            }

        # Phone number via Windows tel: / Phone Link
        if digits_only and (not low_app or low_app in {"phone", "phone link", "mobile", "dialer"}):
            if not webbrowser.open(f"tel:{tel_value}", new=2):
                return {"status": "error", "message": f"Failed to dial '{target_recipient}' via tel: handler."}
            time.sleep(1.0)
            for label in ("Call", "Dial"):
                uia_hit = _find_uia_element_center(label)
                if uia_hit is not None:
                    px, py, _matched = uia_hit
                    _click_at_pixel(px, py, click_type="click")
                    break
            return {
                "status": "ok",
                "message": f"Dialing {target_recipient} via Phone Link / tel handler.",
                "recipient": target_recipient,
                "call_type": "voice",
            }

        # General calling app / contact / active chat flow
        chosen_app = self._resolve_calling_app(target_app, False) if (target_app or target_recipient) else ""
        if chosen_app:
            app_res = self._focus_or_launch_app(chosen_app)
            if app_res.get("status") == "error":
                return app_res

        if target_recipient:
            rcpt_res = self._focus_recipient_chat(target_recipient, app_hint=chosen_app)
            if rcpt_res.get("status") == "error":
                return rcpt_res

        click_res = self._click_first_matching_target(call_targets, vision_prompt)
        if click_res.get("status") != "ok":
            return click_res

        target_desc = f" to {target_recipient}" if target_recipient else ""
        app_desc = f" in {chosen_app}" if chosen_app else ""
        return {
            "status": "ok",
            "message": f"Started {mode} call{target_desc}{app_desc}.",
            "recipient": target_recipient or None,
            "app": chosen_app or None,
            "call_type": mode,
            "method": click_res.get("method"),
        }

    def _tool_end_call(self) -> dict[str, Any]:
        if sys.platform != "win32":
            return {"status": "error", "message": "end_call requires Windows."}
        end_targets = ("End call", "Leave", "Hang up", "Disconnect", "Leave call")
        res = self._click_first_matching_target(end_targets, "Red end call or hang up phone button")
        if res.get("status") != "ok":
            return res
        return {
            "status": "ok",
            "message": "Ended the active call.",
            "method": res.get("method"),
        }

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

    def _tool_click_on_screen(self, target: str, click_type: str = "click") -> dict[str, Any]:
        if sys.platform != "win32":
            return {"status": "error", "message": "click_on_screen requires Windows."}
        label = (target or "").strip()
        if not label:
            return {"status": "error", "message": "Please specify what to click on screen."}

        # Stage 1: Windows UI Automation (exact bounding box for File Explorer, Settings, Taskbar, Dialogs)
        uia_hit = _find_uia_element_center(label)
        if uia_hit is not None:
            px, py, matched_name = uia_hit
            if (
                matched_name.strip().lower() != label.lower()
                and evaluate_safety("click_on_screen", {"target": matched_name}).requires_confirmation
            ):
                req = self.gate.create_request(
                    "click_on_screen",
                    {"target": matched_name, "click_type": click_type},
                    f"Matched UI button '{matched_name}' (while looking for '{label}') may delete or remove content.",
                )
                return {
                    "status": "confirm_required",
                    "confirmation_id": req.confirmation_id,
                    "tool": "click_on_screen",
                    "message": (
                        f"Confirmation required: Matched destructive UI element '{matched_name}'. "
                        "Please say Allow or Cancel, or click the HUD button."
                    ),
                }
            _click_at_pixel(px, py, click_type=click_type)
            return {
                "status": "ok",
                "message": f"Performed {click_type} on '{matched_name}' at ({px}, {py}).",
                "method": "uia",
                "coordinates": {"x": px, "y": py},
            }

        # Stage 2: Visual screenshot locator (works across ANY app, website, icon, or canvas)
        if self.screen_locator is not None:
            coords = self.screen_locator(label)
            if coords is not None:
                px, py = coords
                _click_at_pixel(px, py, click_type=click_type)
                return {
                    "status": "ok",
                    "message": f"Performed {click_type} on '{label}' at ({px}, {py}).",
                    "method": "vision",
                    "coordinates": {"x": px, "y": py},
                }

        return {
            "status": "error",
            "message": f"Could not locate '{label}' on the current screen.",
        }

    def _tool_click_ui_element(
        self,
        description: str,
        bbox: list[float],
        click_type: str = "click",
    ) -> dict[str, Any]:
        if sys.platform != "win32":
            return {"status": "error", "message": "click_ui_element requires Windows."}
        if not isinstance(bbox, (list, tuple)) or len(bbox) not in (2, 4):
            return {"status": "error", "message": "bbox must be [ymin, xmin, ymax, xmax] or [y, x]."}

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
            # Support normalized [y, x] point convention
            norm_y = max(0.0, min(1.0, vals[0] / scale))
            norm_x = max(0.0, min(1.0, vals[1] / scale))

        px = min(screen_w - 1, max(0, int(round(norm_x * screen_w))))
        py = min(screen_h - 1, max(0, int(round(norm_y * screen_h))))
        _click_at_pixel(px, py, click_type=click_type)
        return {
            "status": "ok",
            "message": f"Performed {click_type} on '{description}' at ({px}, {py}).",
            "coordinates": {"x": px, "y": py},
        }

    def _tool_scroll_screen(self, direction: str = "down", amount: int = 3) -> dict[str, Any]:
        if sys.platform != "win32":
            return {"status": "error", "message": "scroll_screen requires Windows."}
        dir_low = (direction or "down").strip().lower()
        if dir_low not in {"up", "down", "left", "right"}:
            return {"status": "error", "message": "direction must be one of: up, down, left, right."}
        _scroll_at_screen(dir_low, amount)
        return {"status": "ok", "message": f"Scrolled {dir_low} ({max(1, min(20, int(amount)))} steps)."}

    def _tool_press_key_action(self, key: str) -> dict[str, Any]:
        if sys.platform != "win32":
            return {"status": "error", "message": "press_key_action requires Windows."}
        normalized = (key or "").strip().lower().replace(" ", "")
        combo = SAFE_KEY_ACTIONS.get(normalized)
        if combo is None:
            return {
                "status": "error",
                "message": f"Key action '{key}' is not in the safe navigation key allowlist.",
            }
        if len(combo) == 1:
            _press_key(combo[0])
        else:
            _press_combo(*combo)
        return {"status": "ok", "message": f"Pressed '{normalized}'."}

    def _tool_inspect_screen(self, question: str = "Describe what is currently on the screen.") -> dict[str, Any]:
        if self.screen_inspector is not None:
            return self.screen_inspector(question)
        try:
            import mss  # type: ignore
        except ImportError as exc:
            return {"status": "error", "message": f"Screen capture requires mss: {exc}"}

        enable_dpi_awareness()
        mss_cls = getattr(mss, "MSS", mss.mss)
        with mss_cls() as sct:
            monitor = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
            shot = sct.grab(monitor)
        return {
            "status": "ok",
            "message": f"Captured screen ({shot.width}x{shot.height}).",
            "width": shot.width,
            "height": shot.height,
        }

    def _tool_toggle_screen_vision(self, enabled: bool) -> dict[str, Any]:
        state = bool(enabled)
        if self.vision_toggle_cb is not None:
            self.vision_toggle_cb(state)
        return {
            "status": "ok",
            "message": f"Screen vision turned {'ON' if state else 'OFF'}.",
            "enabled": state,
        }

    @staticmethod
    def _is_ignored_window_title(title: str) -> bool:
        low = title.lower()
        return ("cherry" in low and "hud" in low) or low in {
            "program manager",
            "windows input experience",
        }

    def _set_active_window_state(self, sw_cmd: int, past_verb: str) -> dict[str, Any]:
        if sys.platform != "win32":
            return {"status": "error", "message": f"{past_verb.lower()} active window requires Windows."}

        target_hwnd = _user32.GetForegroundWindow()
        target_title = ""
        if target_hwnd:
            length = _user32.GetWindowTextLengthW(target_hwnd)
            if length > 0:
                buf = ctypes.create_unicode_buffer(length + 1)
                _user32.GetWindowTextW(target_hwnd, buf, length + 1)
                target_title = buf.value.strip()

        # If Cherry's HUD was focused, fall back to the top-most non-HUD window in Z-order
        if not target_hwnd or self._is_ignored_window_title(target_title):
            target_hwnd = 0
            for hwnd, title, _pid in _enumerate_windows():
                if not self._is_ignored_window_title(title):
                    target_hwnd = hwnd
                    target_title = title
                    break

        if not target_hwnd:
            return {"status": "error", "message": "No active application window found."}

        _user32.ShowWindow(target_hwnd, sw_cmd)
        label = f"'{target_title}'" if target_title else "active window"
        return {"status": "ok", "message": f"{past_verb} {label}."}

    def _set_matching_windows_state(self, name: str, sw_cmd: int, past_verb: str) -> dict[str, Any]:
        query = (name or "").strip().lower()
        if not query:
            return {"status": "error", "message": "Please specify a window or app name."}
        if query in {"this", "current", "active", "tab", "window", "this tab", "this window", "current tab", "current window"}:
            return self._set_active_window_state(sw_cmd, past_verb)
        if sys.platform != "win32":
            return {"status": "error", "message": f"{past_verb.lower()} window requires Windows."}

        updated = 0
        for hwnd, title, _pid in _enumerate_windows():
            if self._is_ignored_window_title(title):
                continue
            if query in title.lower():
                _user32.ShowWindow(hwnd, sw_cmd)
                updated += 1
        if updated == 0:
            return {"status": "error", "message": f"No visible window matched '{name}'."}
        return {"status": "ok", "message": f"{past_verb} {updated} window(s) matching '{name}'."}

    def _tool_minimize_active_window(self) -> dict[str, Any]:
        return self._set_active_window_state(SW_MINIMIZE, "Minimized")

    def _tool_maximize_active_window(self) -> dict[str, Any]:
        return self._set_active_window_state(SW_MAXIMIZE, "Maximized")

    def _tool_minimize_app(self, name: str) -> dict[str, Any]:
        return self._set_matching_windows_state(name, SW_MINIMIZE, "Minimized")

    def _tool_maximize_app(self, name: str) -> dict[str, Any]:
        return self._set_matching_windows_state(name, SW_MAXIMIZE, "Maximized")

    def _tool_minimize_all_apps(self) -> dict[str, Any]:
        if sys.platform != "win32":
            return {"status": "error", "message": "minimize_all_apps requires Windows."}
        minimized = 0
        for hwnd, title, _pid in _enumerate_windows():
            if self._is_ignored_window_title(title):
                continue
            _user32.ShowWindow(hwnd, SW_MINIMIZE)
            minimized += 1
        return {"status": "ok", "message": f"Minimized {minimized} window(s)."}

    def _tool_control_browser_tab(self, action: str) -> dict[str, Any]:
        act = (action or "").strip().lower()
        if act in {"minimize", "minimize_window", "minimize_tab"}:
            return self._tool_minimize_active_window()
        if act in {"maximize", "maximize_window", "maximize_tab"}:
            return self._tool_maximize_active_window()
        if sys.platform != "win32":
            return {"status": "error", "message": "control_browser_tab requires Windows."}
        if act in {"new", "new_tab", "open_tab"}:
            _press_combo(VK_CONTROL, VK_T)
            return {"status": "ok", "message": "Opened a new browser tab."}
        if act in {"close", "close_tab"}:
            _press_combo(VK_CONTROL, VK_W)
            return {"status": "ok", "message": "Closed the current browser tab."}
        if act in {"next", "next_tab"}:
            _press_combo(VK_CONTROL, VK_TAB)
            return {"status": "ok", "message": "Switched to the next browser tab."}
        if act in {"prev", "previous", "prev_tab", "previous_tab"}:
            _press_combo(VK_CONTROL, VK_SHIFT, VK_TAB)
            return {"status": "ok", "message": "Switched to the previous browser tab."}
        if act in {"reopen", "reopen_tab", "undo_close"}:
            _press_combo(VK_CONTROL, VK_SHIFT, VK_T)
            return {"status": "ok", "message": "Reopened the last closed browser tab."}
        return {
            "status": "error",
            "message": f"Unsupported tab action '{action}'. Use new_tab, next_tab, prev_tab, reopen_tab, close_tab, minimize, or maximize.",
        }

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

    def _tool_shutdown_cherry(self) -> dict[str, Any]:
        if self.self_shutdown_cb is not None:
            self.self_shutdown_cb()
        return {"status": "ok", "message": "Shutting down Cherry. Goodbye!"}
