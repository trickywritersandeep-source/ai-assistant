"""Compact, draggable, always-on-top floating HUD for Cherry."""

from __future__ import annotations

import queue
import threading
import tkinter as tk
from dataclasses import dataclass
from typing import Callable

from config import enable_dpi_awareness

try:
    import customtkinter as ctk  # type: ignore

    HAS_CTK = True
except ImportError:
    ctk = None
    HAS_CTK = False

BG_DARK = "#121217"
BG_PANEL = "#1B1B22"
BG_CARD = "#23232D"
CHERRY_RED = "#E11D48"
CHERRY_RED_HOVER = "#BE123C"
CHERRY_SOFT = "#FB7185"
TEXT_PRIMARY = "#F4F4F5"
TEXT_MUTED = "#A1A1AA"
BORDER_SUBTLE = "#2E2E3A"

STATUS_COLORS = {
    "Listening": "#22C55E",
    "Speaking": CHERRY_SOFT,
    "Sleeping": "#60A5FA",
    "Locked": "#F59E0B",
    "Paused": "#9CA3AF",
    "Connecting": "#A855F7",
    "Error": "#EF4444",
}


@dataclass(slots=True)
class HUDCallbacks:
    """Callbacks invoked by HUD controls into the Cherry runtime."""

    on_toggle_mute: Callable[[bool], None] | None = None
    on_toggle_echo_guard: Callable[[bool], None] | None = None
    on_toggle_vision: Callable[[bool], None] | None = None
    on_toggle_sleep: Callable[[], None] | None = None
    on_confirm_action: Callable[[str, bool], None] | None = None
    on_unlock_passcode: Callable[[str], bool] | None = None
    on_close: Callable[[], None] | None = None


class CherryHUD:
    """Thread-safe floating dark/cherry-red HUD anchored at bottom-right."""

    WIDTH = 360
    HEIGHT = 430

    def __init__(
        self,
        callbacks: HUDCallbacks | None = None,
        initial_echo_guard: bool = True,
        initial_vision: bool = False,
        initial_status: str = "Connecting",
    ) -> None:
        enable_dpi_awareness()
        self.callbacks = callbacks or HUDCallbacks()
        self._ui_queue: queue.Queue[Callable[[], None]] = queue.Queue()
        self._closed = False
        self._drag_x = 0
        self._drag_y = 0

        self._muted = False
        self._echo_guard = initial_echo_guard
        self._vision = initial_vision
        self._sleeping = initial_status == "Sleeping"
        self._pending_confirmation_id: str | None = None
        self._messages: list[tuple[str, str]] = []

        if HAS_CTK:
            ctk.set_appearance_mode("dark")
            self.root = ctk.CTk()
            self.root.configure(fg_color=BG_DARK)
        else:
            self.root = tk.Tk()
            self.root.configure(bg=BG_DARK)

        self.root.title("Cherry HUD")
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self._position_bottom_right()
        self._build_ui(initial_status)
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.root.after(40, self._drain_ui_queue)

    def _position_bottom_right(self) -> None:
        self.root.update_idletasks()
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        x = max(12, sw - self.WIDTH - 18)
        y = max(12, sh - self.HEIGHT - 56)
        self.root.geometry(f"{self.WIDTH}x{self.HEIGHT}+{x}+{y}")

    def _build_ui(self, initial_status: str) -> None:
        outer = tk.Frame(
            self.root,
            bg=BG_DARK,
            highlightbackground=CHERRY_RED,
            highlightthickness=1,
            bd=0,
        )
        outer.pack(fill="both", expand=True)

        # Header (draggable)
        header = tk.Frame(outer, bg=BG_PANEL, height=38, cursor="fleur")
        header.pack(fill="x", side="top")
        header.pack_propagate(False)
        header.bind("<ButtonPress-1>", self._start_drag)
        header.bind("<B1-Motion>", self._on_drag)

        brand = tk.Label(
            header,
            text="● CHERRY",
            bg=BG_PANEL,
            fg=CHERRY_SOFT,
            font=("Segoe UI", 10, "bold"),
            cursor="fleur",
        )
        brand.pack(side="left", padx=10)
        brand.bind("<ButtonPress-1>", self._start_drag)
        brand.bind("<B1-Motion>", self._on_drag)

        self._status_lbl = tk.Label(
            header,
            text=initial_status,
            bg=BG_CARD,
            fg=STATUS_COLORS.get(initial_status, TEXT_PRIMARY),
            font=("Segoe UI", 8, "bold"),
            padx=8,
            pady=2,
        )
        self._status_lbl.pack(side="left", padx=4)

        close_btn = tk.Button(
            header,
            text="✕",
            command=self.close,
            bg=BG_PANEL,
            fg=TEXT_MUTED,
            activebackground=CHERRY_RED,
            activeforeground=TEXT_PRIMARY,
            bd=0,
            font=("Segoe UI", 9, "bold"),
            cursor="hand2",
            width=3,
        )
        close_btn.pack(side="right", padx=4, pady=4)

        # Live Mic Level Bar
        meter_frame = tk.Frame(outer, bg=BG_DARK)
        meter_frame.pack(fill="x", padx=10, pady=(8, 4))

        tk.Label(
            meter_frame,
            text="MIC",
            bg=BG_DARK,
            fg=TEXT_MUTED,
            font=("Segoe UI", 7, "bold"),
        ).pack(side="left", padx=(0, 6))

        self._meter_canvas = tk.Canvas(
            meter_frame,
            height=8,
            bg=BG_CARD,
            highlightthickness=0,
            bd=0,
        )
        self._meter_canvas.pack(side="left", fill="x", expand=True)
        self._meter_bar = self._meter_canvas.create_rectangle(0, 0, 0, 8, fill=CHERRY_RED, width=0)

        # Passcode Lock Bar (hidden unless Locked)
        self._lock_frame = tk.Frame(outer, bg=BG_PANEL, highlightbackground="#F59E0B", highlightthickness=1)
        self._lock_entry = tk.Entry(
            self._lock_frame,
            show="*",
            bg=BG_CARD,
            fg=TEXT_PRIMARY,
            insertbackground=TEXT_PRIMARY,
            bd=0,
            font=("Segoe UI", 9),
        )
        self._lock_entry.pack(side="left", fill="x", expand=True, padx=6, pady=6)
        self._lock_entry.bind("<Return>", lambda _e: self._submit_passcode())
        tk.Button(
            self._lock_frame,
            text="Unlock",
            command=self._submit_passcode,
            bg=CHERRY_RED,
            fg=TEXT_PRIMARY,
            bd=0,
            padx=10,
            pady=3,
            font=("Segoe UI", 8, "bold"),
            cursor="hand2",
        ).pack(side="right", padx=6, pady=5)

        # Confirmation Banner (hidden unless safety.py flags sensitive call)
        self._confirm_frame = tk.Frame(outer, bg="#2A1219", highlightbackground=CHERRY_RED, highlightthickness=1)
        self._confirm_label = tk.Label(
            self._confirm_frame,
            text="",
            bg="#2A1219",
            fg=TEXT_PRIMARY,
            font=("Segoe UI", 8),
            wraplength=320,
            justify="left",
        )
        self._confirm_label.pack(fill="x", padx=8, pady=(6, 4))

        btn_row = tk.Frame(self._confirm_frame, bg="#2A1219")
        btn_row.pack(fill="x", padx=8, pady=(0, 6))
        tk.Button(
            btn_row,
            text="Allow",
            command=lambda: self._resolve_confirmation(True),
            bg="#16A34A",
            fg=TEXT_PRIMARY,
            bd=0,
            padx=12,
            pady=3,
            font=("Segoe UI", 8, "bold"),
            cursor="hand2",
        ).pack(side="left", padx=(0, 6))
        tk.Button(
            btn_row,
            text="Cancel",
            command=lambda: self._resolve_confirmation(False),
            bg=CHERRY_RED,
            fg=TEXT_PRIMARY,
            bd=0,
            padx=12,
            pady=3,
            font=("Segoe UI", 8, "bold"),
            cursor="hand2",
        ).pack(side="left")

        # Scrollable Mini Transcript
        chat_frame = tk.Frame(outer, bg=BG_PANEL, highlightbackground=BORDER_SUBTLE, highlightthickness=1)
        chat_frame.pack(fill="both", expand=True, padx=10, pady=6)

        self._transcript = tk.Text(
            chat_frame,
            bg=BG_PANEL,
            fg=TEXT_PRIMARY,
            font=("Segoe UI", 9),
            wrap="word",
            bd=0,
            padx=8,
            pady=6,
            state="disabled",
            highlightthickness=0,
        )
        scroll = tk.Scrollbar(chat_frame, command=self._transcript.yview)
        self._transcript.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self._transcript.pack(side="left", fill="both", expand=True)

        self._transcript.tag_configure("user", foreground="#93C5FD", font=("Segoe UI", 9, "bold"))
        self._transcript.tag_configure("cherry", foreground=CHERRY_SOFT, font=("Segoe UI", 9, "bold"))
        self._transcript.tag_configure("tool", foreground="#A1A1AA", font=("Segoe UI", 8, "italic"))
        self._transcript.tag_configure("body", foreground=TEXT_PRIMARY, font=("Segoe UI", 9))

        # Quick Toggle Controls
        toggles = tk.Frame(outer, bg=BG_DARK)
        toggles.pack(fill="x", padx=10, pady=(2, 10))

        self._mute_btn = self._make_toggle_btn(toggles, "Mic: On", self._handle_mute)
        self._echo_btn = self._make_toggle_btn(
            toggles,
            f"Echo: {'On' if self._echo_guard else 'Off'}",
            self._handle_echo_guard,
            active=self._echo_guard,
        )
        self._vision_btn = self._make_toggle_btn(
            toggles,
            f"Vision: {'On' if self._vision else 'Off'}",
            self._handle_vision,
            active=self._vision,
        )
        self._sleep_btn = self._make_toggle_btn(
            toggles,
            "Wake" if self._sleeping else "Sleep",
            self._handle_sleep,
            active=self._sleeping,
        )

        for idx, btn in enumerate((self._mute_btn, self._echo_btn, self._vision_btn, self._sleep_btn)):
            btn.grid(row=0, column=idx, sticky="ew", padx=2)
            toggles.grid_columnconfigure(idx, weight=1)

        if initial_status == "Locked":
            self._lock_frame.pack(fill="x", padx=10, pady=4)

    def _make_toggle_btn(
        self,
        parent: tk.Widget,
        label: str,
        command: Callable[[], None],
        active: bool = False,
    ) -> tk.Button:
        return tk.Button(
            parent,
            text=label,
            command=command,
            bg=CHERRY_RED if active else BG_CARD,
            fg=TEXT_PRIMARY,
            activebackground=CHERRY_RED_HOVER,
            activeforeground=TEXT_PRIMARY,
            bd=0,
            pady=6,
            font=("Segoe UI", 8, "bold"),
            cursor="hand2",
        )

    # ------------------------------------------------------------------
    # Dragging
    # ------------------------------------------------------------------
    def _start_drag(self, event: tk.Event) -> None:
        self._drag_x = event.x_root - self.root.winfo_x()
        self._drag_y = event.y_root - self.root.winfo_y()

    def _on_drag(self, event: tk.Event) -> None:
        x = event.x_root - self._drag_x
        y = event.y_root - self._drag_y
        self.root.geometry(f"+{x}+{y}")

    # ------------------------------------------------------------------
    # Button Actions
    # ------------------------------------------------------------------
    def _handle_mute(self) -> None:
        self._muted = not self._muted
        self._mute_btn.configure(
            text="Mic: Muted" if self._muted else "Mic: On",
            bg=CHERRY_RED if self._muted else BG_CARD,
        )
        if self.callbacks.on_toggle_mute:
            self.callbacks.on_toggle_mute(self._muted)

    def _handle_echo_guard(self) -> None:
        self._echo_guard = not self._echo_guard
        self._echo_btn.configure(
            text=f"Echo: {'On' if self._echo_guard else 'Off'}",
            bg=CHERRY_RED if self._echo_guard else BG_CARD,
        )
        if self.callbacks.on_toggle_echo_guard:
            self.callbacks.on_toggle_echo_guard(self._echo_guard)

    def _handle_vision(self) -> None:
        self._vision = not self._vision
        self._vision_btn.configure(
            text=f"Vision: {'On' if self._vision else 'Off'}",
            bg=CHERRY_RED if self._vision else BG_CARD,
        )
        if self.callbacks.on_toggle_vision:
            self.callbacks.on_toggle_vision(self._vision)

    def _handle_sleep(self) -> None:
        if self.callbacks.on_toggle_sleep:
            self.callbacks.on_toggle_sleep()

    def _submit_passcode(self) -> None:
        code = self._lock_entry.get()
        self._lock_entry.delete(0, "end")
        if self.callbacks.on_unlock_passcode and self.callbacks.on_unlock_passcode(code):
            self._lock_frame.pack_forget()

    def _resolve_confirmation(self, allow: bool) -> None:
        cid = self._pending_confirmation_id
        self._pending_confirmation_id = None
        self._confirm_frame.pack_forget()
        if cid and self.callbacks.on_confirm_action:
            self.callbacks.on_confirm_action(cid, allow)

    # ------------------------------------------------------------------
    # Thread-safe UI Update Queue
    # ------------------------------------------------------------------
    def _post(self, fn: Callable[[], None]) -> None:
        if not self._closed:
            self._ui_queue.put(fn)

    def _drain_ui_queue(self) -> None:
        if self._closed:
            return
        while True:
            try:
                fn = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            try:
                fn()
            except tk.TclError:
                return
        if not self._closed:
            self.root.after(40, self._drain_ui_queue)

    def set_status(self, status: str) -> None:
        def _apply() -> None:
            color = STATUS_COLORS.get(status, TEXT_PRIMARY)
            self._status_lbl.configure(text=status, fg=color)
            self._sleeping = status == "Sleeping"
            self._sleep_btn.configure(
                text="Wake" if self._sleeping else "Sleep",
                bg=CHERRY_RED if self._sleeping else BG_CARD,
            )
            if status == "Locked":
                if not self._lock_frame.winfo_ismapped():
                    self._lock_frame.pack(fill="x", padx=10, pady=4)
            elif self._lock_frame.winfo_ismapped():
                self._lock_frame.pack_forget()

        self._post(_apply)

    def set_muted(self, muted: bool) -> None:
        def _apply() -> None:
            self._muted = bool(muted)
            self._mute_btn.configure(
                text="Mic: Muted" if self._muted else "Mic: On",
                bg=CHERRY_RED if self._muted else BG_CARD,
            )

        self._post(_apply)

    def set_mic_level(self, level: float) -> None:
        clamped = max(0.0, min(1.0, float(level)))

        def _apply() -> None:
            width = max(1, self._meter_canvas.winfo_width())
            fill_w = int(width * clamped)
            self._meter_canvas.coords(self._meter_bar, 0, 0, fill_w, 8)

        self._post(_apply)

    def append_message(self, role: str, text: str) -> None:
        clean = (text or "").strip()
        if not clean:
            return

        def _apply() -> None:
            self._messages.append((role.lower(), clean))
            if len(self._messages) > 8:
                self._messages = self._messages[-8:]

            self._transcript.configure(state="normal")
            self._transcript.delete("1.0", "end")
            for msg_role, msg_text in self._messages:
                if msg_role == "user":
                    prefix, tag = "You: ", "user"
                elif msg_role == "tool":
                    prefix, tag = "Tool: ", "tool"
                else:
                    prefix, tag = "Cherry: ", "cherry"
                self._transcript.insert("end", prefix, tag)
                self._transcript.insert("end", f"{msg_text}\n", "body")
            self._transcript.see("end")
            self._transcript.configure(state="disabled")

        self._post(_apply)

    def show_confirmation(self, confirmation_id: str, reason: str) -> None:
        def _apply() -> None:
            self._pending_confirmation_id = confirmation_id
            self._confirm_label.configure(text=f"Confirm: {reason}")
            if not self._confirm_frame.winfo_ismapped():
                self._confirm_frame.pack(fill="x", padx=10, pady=4)

        self._post(_apply)

    def clear_confirmation(self, confirmation_id: str | None = None) -> None:
        def _apply() -> None:
            if confirmation_id is None or confirmation_id == self._pending_confirmation_id:
                self._pending_confirmation_id = None
                if self._confirm_frame.winfo_ismapped():
                    self._confirm_frame.pack_forget()

        self._post(_apply)

    def run(self) -> None:
        """Start the Tkinter/CustomTkinter main loop (must run on main thread)."""
        self.root.mainloop()

    def close(self) -> None:
        """Close the HUD cleanly and notify runtime shutdown callback."""
        if self._closed:
            return
        self._closed = True
        if self.callbacks.on_close:
            try:
                self.callbacks.on_close()
            except Exception:
                pass
        if threading.current_thread() is threading.main_thread():
            try:
                self.root.quit()
                self.root.destroy()
            except Exception:
                pass
        else:
            try:
                self.root.after(0, self.root.destroy)
            except Exception:
                pass
