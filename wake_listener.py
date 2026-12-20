"""Lightweight background Win32 hotkey listener that wakes or launches Cherry on Ctrl+Alt+Shift+Q."""

from __future__ import annotations

import ctypes
import logging
import os
import sys
import time
from ctypes import wintypes
from pathlib import Path

from config import CherryConfig, configure_logging
from main import WM_HOTKEY, parse_hotkey
from toggle_cherry import wake_or_start

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
WAKE_PID_FILE = DATA_DIR / "wake_listener.pid"

logger = logging.getLogger("cherry.wake")


def _is_pid_running(pid: int) -> bool:
    if pid <= 0 or pid == os.getpid():
        return False
    try:
        import psutil  # type: ignore

        if not psutil.pid_exists(pid):
            return False
        proc = psutil.Process(pid)
        if not proc.is_running() or proc.status() == psutil.STATUS_ZOMBIE:
            return False
        return "wake_listener" in " ".join(proc.cmdline()).lower()
    except Exception:
        return False


def _write_wake_pid() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = WAKE_PID_FILE.with_suffix(".pid.tmp")
    tmp.write_text(str(os.getpid()), encoding="utf-8")
    os.replace(tmp, WAKE_PID_FILE)


def _remove_wake_pid() -> None:
    try:
        if WAKE_PID_FILE.exists() and WAKE_PID_FILE.read_text(encoding="utf-8").strip() == str(os.getpid()):
            WAKE_PID_FILE.unlink(missing_ok=True)
    except OSError:
        pass


def run_wake_listener(hotkey_spec: str | None = None) -> int:
    """Block on Win32 GetMessageW waiting for the Cherry wakeup shortcut."""
    if sys.platform != "win32":
        logger.error("wake_listener.py is only supported on Windows.")
        return 1

    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")

    cfg = CherryConfig.from_env()
    configure_logging(cfg.log_level, cfg.log_file)

    if WAKE_PID_FILE.exists():
        try:
            existing = int(WAKE_PID_FILE.read_text(encoding="utf-8").strip())
            if _is_pid_running(existing):
                logger.info("Wake listener already running (PID %d).", existing)
                return 0
        except (OSError, ValueError):
            pass

    spec = (hotkey_spec or cfg.wake_hotkey or "ctrl+alt+shift+q").strip().lower()
    parsed = parse_hotkey(spec)
    if parsed is None:
        logger.error("Invalid CHERRY_WAKE_HOTKEY %r.", spec)
        return 1

    mods, vk = parsed
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
    user32.RegisterHotKey.restype = wintypes.BOOL
    user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.UnregisterHotKey.restype = wintypes.BOOL
    user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
    user32.GetMessageW.restype = ctypes.c_int

    hotkey_id = 101
    if not user32.RegisterHotKey(None, hotkey_id, mods, vk):
        err = ctypes.get_last_error()
        logger.error("Failed to register wake hotkey '%s' (err=%d).", spec, err)
        return 1

    _write_wake_pid()
    logger.info("Wake listener active for '%s' (PID %d).", spec, os.getpid())
    last_trigger = 0.0
    msg = wintypes.MSG()
    try:
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == WM_HOTKEY and msg.wParam == hotkey_id:
                now = time.monotonic()
                if now - last_trigger < 0.8:
                    continue
                last_trigger = now
                logger.info("Wake shortcut '%s' pressed.", spec)
                wake_or_start()
    except KeyboardInterrupt:
        pass
    finally:
        user32.UnregisterHotKey(None, hotkey_id)
        _remove_wake_pid()
    return 0


if __name__ == "__main__":
    raise SystemExit(run_wake_listener())
