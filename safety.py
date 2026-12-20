"""Safety and confirmation gate for sensitive or destructive Cherry actions."""

from __future__ import annotations

import ctypes
import re
import sys
import threading
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

# Editors and authoring apps that commonly hold unsaved user work
EDITOR_APP_HINTS = (
    "notepad",
    "notepad++",
    "visual studio code",
    "vs code",
    "code",
    "sublime",
    "pycharm",
    "intellij",
    "word",
    "winword",
    "excel",
    "powerpoint",
    "powerpnt",
    "paint",
    "mspaint",
    "photoshop",
    "gimp",
    "blender",
    "premiere",
    "obs",
)

UNSAVED_TITLE_MARKERS = ("*", "●", "•", "unsaved", "modified", "untitled")

DESTRUCTIVE_UI_PATTERN = re.compile(
    r"\b(delete|clear\s+chat|erase|remove|trash|empty\s+recycle|uninstall|format|purge|discard|wipe|permanently)\b",
    re.IGNORECASE,
)
DESTRUCTIVE_KEY_ACTIONS = frozenset({"delete", "del", "shift+delete", "shift+del"})

DESTRUCTIVE_TOOLS = frozenset(
    {
        "delete_file",
        "remove_file",
        "delete_folder",
        "system_power",
        "shutdown",
        "restart",
        "reboot",
        "hibernate",
        "sign_out",
        "run_shell",
        "execute_command",
    }
)

KNOWN_SAFE_TOOLS = frozenset(
    {
        "open_app",
        "open_url",
        "play_youtube",
        "play_spotify",
        "control_media",
        "control_volume",
        "control_brightness",
        "type_text",
        "write_message",
        "send_message",
        "make_call",
        "end_call",
        "click_website_text",
        "click_ui_element",
        "click_on_screen",
        "scroll_screen",
        "press_key_action",
        "open_folder",
        "inspect_screen",
        "toggle_screen_vision",
        "minimize_app",
        "minimize_active_window",
        "minimize_all_apps",
        "maximize_app",
        "maximize_active_window",
        "control_browser_tab",
        "get_system_stats",
        "get_current_time",
        "refresh_apps",
        "learn_app_path",
        "confirm_pending_action",
        "shutdown_cherry",
    }
)


@dataclass(slots=True)
class SafetyDecision:
    """Result of evaluating whether a tool call requires user confirmation."""

    requires_confirmation: bool
    reason: str = ""
    risk_level: str = "low"  # "low", "medium", "high"


def _get_visible_window_titles() -> list[str]:
    """Return visible top-level window titles on Windows."""
    if sys.platform != "win32":
        return []
    titles: list[str] = []
    try:
        user32 = ctypes.windll.user32
        EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

        def callback(hwnd: int, _lparam: int) -> bool:
            if user32.IsWindowVisible(hwnd):
                length = user32.GetWindowTextLengthW(hwnd)
                if length > 0:
                    buf = ctypes.create_unicode_buffer(length + 1)
                    user32.GetWindowTextW(hwnd, buf, length + 1)
                    if buf.value.strip():
                        titles.append(buf.value.strip())
            return True

        user32.EnumWindows(EnumWindowsProc(callback), 0)
    except Exception:
        pass
    return titles


def _has_unsaved_work(app_name: str, window_titles: list[str] | None = None) -> tuple[bool, str]:
    """Check if target app appears to be an editor or has unsaved window markers."""
    target = app_name.strip().lower()
    if not target:
        return (False, "")

    titles = window_titles if window_titles is not None else _get_visible_window_titles()
    matching_titles = [t for t in titles if target in t.lower()]

    for title in matching_titles:
        low_title = title.lower()
        if any(marker in low_title for marker in UNSAVED_TITLE_MARKERS):
            return (True, f"Window '{title}' appears to have unsaved changes.")

    if any(hint == target or hint in target for hint in EDITOR_APP_HINTS):
        return (True, f"'{app_name}' is an editor that may contain unsaved work.")

    return (False, "")


def evaluate_safety(tool_name: str, args: dict[str, Any] | None = None) -> SafetyDecision:
    """Evaluate a tool call and determine whether explicit confirmation is required."""
    name = (tool_name or "").strip().lower()
    arguments = args or {}

    if not name:
        return SafetyDecision(True, "Empty or unrecognized tool name.", "high")

    if name in DESTRUCTIVE_TOOLS:
        return SafetyDecision(True, f"'{name}' is a destructive or system-level action.", "high")

    if name == "close_app":
        app_name = str(arguments.get("name", "")).strip()
        if arguments.get("force"):
            return SafetyDecision(True, f"Force-closing '{app_name}' can cause data loss.", "high")
        unsaved, reason = _has_unsaved_work(app_name, arguments.get("window_titles"))
        if unsaved:
            return SafetyDecision(True, reason, "medium")
        return SafetyDecision(False, "", "low")

    if name == "run_macro":
        steps = arguments.get("steps")
        if isinstance(steps, list):
            for step in steps:
                if isinstance(step, dict):
                    sub_decision = evaluate_safety(
                        str(step.get("tool", "")),
                        step.get("args") if isinstance(step.get("args"), dict) else {},
                    )
                    if sub_decision.requires_confirmation:
                        return SafetyDecision(
                            True,
                            f"Macro contains sensitive step ({sub_decision.reason})",
                            sub_decision.risk_level,
                        )
        return SafetyDecision(False, "", "low")

    if name in {"click_on_screen", "click_ui_element", "click_website_text"}:
        ui_label = str(
            arguments.get("target")
            or arguments.get("description")
            or arguments.get("text")
            or ""
        ).strip()
        if DESTRUCTIVE_UI_PATTERN.search(ui_label):
            return SafetyDecision(
                True,
                f"Clicking '{ui_label}' may permanently delete or remove content.",
                "high",
            )
        return SafetyDecision(False, "", "low")

    if name == "press_key_action":
        key_val = str(arguments.get("key", "")).strip().lower().replace(" ", "")
        if key_val in DESTRUCTIVE_KEY_ACTIONS:
            return SafetyDecision(True, f"Pressing '{key_val}' may delete selected items.", "high")
        return SafetyDecision(False, "", "low")

    if name not in KNOWN_SAFE_TOOLS:
        return SafetyDecision(True, f"Unrecognized system action '{name}' requires confirmation.", "high")

    return SafetyDecision(False, "", "low")


def requires_confirmation(tool_name: str, args: dict[str, Any] | None = None) -> bool:
    """Return True if the requested tool call requires explicit voice or HUD confirmation."""
    return evaluate_safety(tool_name, args).requires_confirmation


def get_confirmation_reason(tool_name: str, args: dict[str, Any] | None = None) -> str:
    """Return the human-readable reason why confirmation is required (or empty string)."""
    return evaluate_safety(tool_name, args).reason


@dataclass
class PendingConfirmation:
    """Tracks a sensitive tool call waiting for user Allow / Cancel approval."""

    confirmation_id: str
    tool_name: str
    args: dict[str, Any]
    reason: str
    event: threading.Event = field(default_factory=threading.Event)
    approved: bool | None = None


class ConfirmationGate:
    """Thread-safe coordinator for pending voice/HUD confirmations."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._pending: dict[str, PendingConfirmation] = {}
        self._latest_id: str | None = None
        self._on_request_cb: Callable[[PendingConfirmation], None] | None = None

    def set_request_callback(self, callback: Callable[[PendingConfirmation], None] | None) -> None:
        """Register a UI/HUD callback invoked whenever a new confirmation is queued."""
        with self._lock:
            self._on_request_cb = callback

    def create_request(self, tool_name: str, args: dict[str, Any], reason: str) -> PendingConfirmation:
        """Register a pending confirmation request and notify HUD if attached."""
        cid = uuid.uuid4().hex[:8]
        req = PendingConfirmation(
            confirmation_id=cid,
            tool_name=tool_name,
            args=dict(args),
            reason=reason,
        )
        with self._lock:
            self._pending[cid] = req
            self._latest_id = cid
            cb = self._on_request_cb
        if cb is not None:
            try:
                cb(req)
            except Exception:
                pass
        return req

    def resolve(self, allow: bool, confirmation_id: str | None = None) -> PendingConfirmation | None:
        """Approve or deny a pending confirmation request."""
        with self._lock:
            cid = confirmation_id or self._latest_id
            if not cid or cid not in self._pending:
                return None
            req = self._pending.pop(cid)
            if self._latest_id == cid:
                self._latest_id = next(reversed(self._pending), None)
            req.approved = bool(allow)
            req.event.set()
            return req

    def get_latest(self) -> PendingConfirmation | None:
        """Return the most recent unresolved confirmation request, if any."""
        with self._lock:
            if self._latest_id and self._latest_id in self._pending:
                return self._pending[self._latest_id]
            return None
