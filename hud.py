"""Compact, draggable, always-on-top glassmorphic floating HUD for Cherry."""

from __future__ import annotations

import ctypes
import queue
import sys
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

# Frosted dark-glass palette with subtle cherry-rose accents
BG_GLASS = "#10131C"
BG_FROST = "#171B27"
BG_CARD = "#212738"
BG_CARD_HOVER = "#2A3248"
GLASS_BORDER = "#3A425C"
CHERRY_RED = "#E11D48"
CHERRY_RED_HOVER = "#BE123C"
CHERRY_SOFT = "#FB7185"
TEXT_PRIMARY = "#F4F4F5"
TEXT_MUTED = "#A1A9C0"

STATUS_COLORS = {
    "Listening": "#22C55E",
    "Speaking": CHERRY_SOFT,
    "Sleeping": "#60A5FA",
    "Paused": "#9CA3AF",
    "Connecting": "#A855F7",
    "Error": "#EF4444",
}


def _apply_win11_glass_effects(root: tk.Tk | tk.Toplevel) -> None:
    """Apply rounded corners and DWM transient/acrylic backdrop hint on Windows 11."""
    if sys.platform != "win32":
        return
    try:
        root.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(root.winfo_id()) or root.winfo_id()
        dwmapi = ctypes.windll.dwmapi
        # DWMWA_WINDOW_CORNER_PREFERENCE = 33, DWMWCP_ROUND = 2
        corner_pref = ctypes.c_int(2)
        dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(corner_pref), ctypes.sizeof(corner_pref))
        # DWMWA_BORDER_COLOR = 34 (COLORREF 0x00BBGGRR for subtle cherry-slate rim)
        border_color = ctypes.c_int(0x005C423A)
        dwmapi.DwmSetWindowAttribute(hwnd, 34, ctypes.byref(border_color), ctypes.sizeof(border_color))
        # DWMWA_SYSTEMBACKDROP_TYPE = 38, DWMSBT_TRANSIENTWINDOW = 3 (Acrylic)
        backdrop_type = ctypes.c_int(3)
        dwmapi.DwmSetWindowAttribute(hwnd, 38, ctypes.byref(backdrop_type), ctypes.sizeof(backdrop_type))
    except Exception:
        pass


@dataclass(slots=True)
class HUDCallbacks:
    """Callbacks invoked by HUD controls into the Cherry runtime."""

    on_toggle_mute: Callable[[bool], None] | None = None
    on_toggle_echo_guard: Callable[[bool], None] | None = None
    on_toggle_vision: Callable[[bool], None] | None = None
    on_toggle_sleep: Callable[[], None] | None = None
    on_confirm_action: Callable[[str, bool], None] | None = None
    on_close: Callable[[], None] | None = None


class CherryHUD:
    """Thread-safe compact glassmorphic floating HUD anchored at bottom-right."""

    WIDTH = 308
    HEIGHT = 328
    ALPHA = 0.89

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
            self.root.configure(fg_color=BG_GLASS)
        else:
            self.root = tk.Tk()
            self.root.configure(bg=BG_GLASS)

        self.root.title("Cherry HUD")
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        try:
            self.root.attributes("-alpha", self.ALPHA)
        except tk.TclError:
            pass

        self._position_bottom_right()
        self._build_ui(initial_status)
        _apply_win11_glass_effects(self.root)
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.root.after(40, self._drain_ui_queue)

    def _position_bottom_right(self) -> None:
        self.root.update_idletasks()
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        x = max(12, sw - self.WIDTH - 16)
        y = max(12, sh - self.HEIGHT - 54)
        self.root.geometry(f"{self.WIDTH}x{self.HEIGHT}+{x}+{y}")

    def _make_glass_frame(
        self,
        parent: tk.Misc,
        *,
        fg_color: str = BG_FROST,
        border_color: str = GLASS_BORDER,
        corner_radius: int = 12,
        height: int | None = None,
    ) -> tk.Widget:
        if HAS_CTK:
            kwargs: dict = {
                "fg_color": fg_color,
                "border_color": border_color,
                "border_width": 1,
                "corner_radius": corner_radius,
            }
            if height is not None:
                kwargs["height"] = height
            return ctk.CTkFrame(parent, **kwargs)
        kwargs = {
            "bg": fg_color,
            "highlightbackground": border_color,
            "highlightthickness": 1,
            "bd": 0,
        }
        if height is not None:
            kwargs["height"] = height
        return tk.Frame(parent, **kwargs)

    def _make_toggle_btn(
        self,
        parent: tk.Widget,
        label: str,
        command: Callable[[], None],
        active: bool = False,
    ) -> tk.Widget:
        bg_col = CHERRY_RED if active else BG_CARD
        hover_col = CHERRY_RED_HOVER if active else BG_CARD_HOVER
        if HAS_CTK:
            return ctk.CTkButton(
                parent,
                text=label,
                command=command,
                fg_color=bg_col,
                hover_color=hover_col,
                text_color=TEXT_PRIMARY,
                border_color=GLASS_BORDER,
                border_width=1,
                corner_radius=9,
                height=26,
                font=("Segoe UI", 10, "bold"),
            )
        return tk.Button(
            parent,
            text=label,
            command=command,
            bg=bg_col,
            fg=TEXT_PRIMARY,
            activebackground=CHERRY_RED_HOVER,
            activeforeground=TEXT_PRIMARY,
            bd=0,
            pady=4,
            font=("Segoe UI", 8, "bold"),
            cursor="hand2",
        )

    def _update_toggle_btn(self, btn: tk.Widget, label: str, active: bool) -> None:
        bg_col = CHERRY_RED if active else BG_CARD
        hover_col = CHERRY_RED_HOVER if active else BG_CARD_HOVER
        if HAS_CTK:
            btn.configure(text=label, fg_color=bg_col, hover_color=hover_col)
        else:
            btn.configure(text=label, bg=bg_col)

    def _build_ui(self, initial_status: str) -> None:
        outer = self._make_glass_frame(
            self.root,
            fg_color=BG_GLASS,
            border_color=GLASS_BORDER,
            corner_radius=14,
        )
        outer.pack(fill="both", expand=True, padx=1, pady=1)

        # Compact Draggable Glass Header
        header = self._make_glass_frame(
            outer,
            fg_color=BG_FROST,
            border_color=GLASS_BORDER,
            corner_radius=10,
            height=32,
        )
        header.pack(fill="x", side="top", padx=7, pady=(7, 3))
        header.pack_propagate(False)
        header.bind("<ButtonPress-1>", self._start_drag)
        header.bind("<B1-Motion>", self._on_drag)

        brand = tk.Label(
            header,
            text="● CHERRY",
            bg=BG_FROST,
            fg=CHERRY_SOFT,
            font=("Segoe UI", 9, "bold"),
            cursor="fleur",
        )
        brand.pack(side="left", padx=(8, 4))
        brand.bind("<ButtonPress-1>", self._start_drag)
        brand.bind("<B1-Motion>", self._on_drag)

        self._status_lbl = tk.Label(
            header,
            text=initial_status,
            bg=BG_CARD,
            fg=STATUS_COLORS.get(initial_status, TEXT_PRIMARY),
            font=("Segoe UI", 7, "bold"),
            padx=6,
            pady=1,
        )
        self._status_lbl.pack(side="left", padx=2)
        self._status_lbl.bind("<ButtonPress-1>", self._start_drag)
        self._status_lbl.bind("<B1-Motion>", self._on_drag)

        close_btn = tk.Button(
            header,
            text="✕",
            command=self.close,
            bg=BG_FROST,
            fg=TEXT_MUTED,
            activebackground=CHERRY_RED,
            activeforeground=TEXT_PRIMARY,
            bd=0,
            font=("Segoe UI", 8, "bold"),
            cursor="hand2",
            width=3,
        )
        close_btn.pack(side="right", padx=4, pady=2)

        # Live Mic Level Bar
        meter_frame = tk.Frame(outer, bg=BG_GLASS)
        meter_frame.pack(fill="x", padx=9, pady=(3, 2))

        tk.Label(
            meter_frame,
            text="MIC",
            bg=BG_GLASS,
            fg=TEXT_MUTED,
            font=("Segoe UI", 7, "bold"),
        ).pack(side="left", padx=(0, 6))

        self._meter_canvas = tk.Canvas(
            meter_frame,
            height=6,
            bg=BG_CARD,
            highlightthickness=0,
            bd=0,
        )
        self._meter_canvas.pack(side="left", fill="x", expand=True)
        self._meter_bar = self._meter_canvas.create_rectangle(0, 0, 0, 6, fill=CHERRY_RED, width=0)

        # Confirmation Banner (hidden unless safety.py flags sensitive call)
        self._confirm_frame = tk.Frame(outer, bg="#2A1219", highlightbackground=CHERRY_RED, highlightthickness=1)
        self._confirm_label = tk.Label(
            self._confirm_frame,
            text="",
            bg="#2A1219",
            fg=TEXT_PRIMARY,
            font=("Segoe UI", 8),
            wraplength=272,
            justify="left",
        )
        self._confirm_label.pack(fill="x", padx=7, pady=(5, 3))

        btn_row = tk.Frame(self._confirm_frame, bg="#2A1219")
        btn_row.pack(fill="x", padx=7, pady=(0, 5))
        tk.Button(
            btn_row,
            text="Allow",
            command=lambda: self._resolve_confirmation(True),
            bg="#16A34A",
            fg=TEXT_PRIMARY,
            bd=0,
            padx=10,
            pady=2,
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
            padx=10,
            pady=2,
            font=("Segoe UI", 8, "bold"),
            cursor="hand2",
        ).pack(side="left")

        # Scrollable Mini Glass Transcript
        chat_frame = self._make_glass_frame(
            outer,
            fg_color=BG_FROST,
            border_color=GLASS_BORDER,
            corner_radius=10,
        )
        chat_frame.pack(fill="both", expand=True, padx=7, pady=4)

        self._transcript = tk.Text(
            chat_frame,
            bg=BG_FROST,
            fg=TEXT_PRIMARY,
            font=("Segoe UI", 8),
            wrap="word",
            bd=0,
            padx=6,
            pady=5,
            state="disabled",
            highlightthickness=0,
        )
        scroll = tk.Scrollbar(chat_frame, command=self._transcript.yview, width=10)
        self._transcript.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y", padx=(0, 2), pady=3)
        self._transcript.pack(side="left", fill="both", expand=True, padx=(3, 0), pady=3)

        self._transcript.tag_configure("user", foreground="#93C5FD", font=("Segoe UI", 8, "bold"))
        self._transcript.tag_configure("cherry", foreground=CHERRY_SOFT, font=("Segoe UI", 8, "bold"))
        self._transcript.tag_configure("tool", foreground=TEXT_MUTED, font=("Segoe UI", 7, "italic"))
        self._transcript.tag_configure("body", foreground=TEXT_PRIMARY, font=("Segoe UI", 8))

        # Quick Toggle Glass Pills
        toggles = tk.Frame(outer, bg=BG_GLASS)
        toggles.pack(fill="x", padx=6, pady=(2, 7))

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
        self._update_toggle_btn(self._mute_btn, "Mic: Muted" if self._muted else "Mic: On", self._muted)
        if self.callbacks.on_toggle_mute:
            self.callbacks.on_toggle_mute(self._muted)

    def _handle_echo_guard(self) -> None:
        self._echo_guard = not self._echo_guard
        self._update_toggle_btn(
            self._echo_btn,
            f"Echo: {'On' if self._echo_guard else 'Off'}",
            self._echo_guard,
        )
        if self.callbacks.on_toggle_echo_guard:
            self.callbacks.on_toggle_echo_guard(self._echo_guard)

    def _handle_vision(self) -> None:
        self._vision = not self._vision
        self._update_toggle_btn(
            self._vision_btn,
            f"Vision: {'On' if self._vision else 'Off'}",
            self._vision,
        )
        if self.callbacks.on_toggle_vision:
            self.callbacks.on_toggle_vision(self._vision)

    def _handle_sleep(self) -> None:
        if self.callbacks.on_toggle_sleep:
            self.callbacks.on_toggle_sleep()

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
            self._update_toggle_btn(
                self._sleep_btn,
                "Wake" if self._sleeping else "Sleep",
                self._sleeping,
            )

        self._post(_apply)

    def set_vision(self, enabled: bool) -> None:
        def _apply() -> None:
            self._vision = bool(enabled)
            self._update_toggle_btn(
                self._vision_btn,
                f"Vision: {'On' if self._vision else 'Off'}",
                self._vision,
            )

        self._post(_apply)

    def set_muted(self, muted: bool) -> None:
        def _apply() -> None:
            self._muted = bool(muted)
            self._update_toggle_btn(
                self._mute_btn,
                "Mic: Muted" if self._muted else "Mic: On",
                self._muted,
            )

        self._post(_apply)

    def bring_to_front(self) -> None:
        def _apply() -> None:
            self.root.deiconify()
            self.root.lift()
            self.root.attributes("-topmost", True)

        self._post(_apply)

    def set_mic_level(self, level: float) -> None:
        clamped = max(0.0, min(1.0, float(level)))

        def _apply() -> None:
            width = max(1, self._meter_canvas.winfo_width())
            fill_w = int(width * clamped)
            self._meter_canvas.coords(self._meter_bar, 0, 0, fill_w, 6)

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
                self._confirm_frame.pack(fill="x", padx=7, pady=3)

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
