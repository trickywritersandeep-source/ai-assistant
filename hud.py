"""Compact, draggable, always-on-top screen-adaptive clear glassmorphic HUD for Cherry."""

from __future__ import annotations

import ctypes
import queue
import sys
import threading
import tkinter as tk
from dataclasses import dataclass
from typing import Any, Callable

from config import enable_dpi_awareness


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _rgb_hex(r: float, g: float, b: float) -> str:
    ri = int(round(_clamp(r, 0, 255)))
    gi = int(round(_clamp(g, 0, 255)))
    bi = int(round(_clamp(b, 0, 255)))
    return f"#{ri:02X}{gi:02X}{bi:02X}"


def _rgb_bgr_int(r: float, g: float, b: float) -> int:
    ri = int(round(_clamp(r, 0, 255)))
    gi = int(round(_clamp(g, 0, 255)))
    bi = int(round(_clamp(b, 0, 255)))
    return (bi << 16) | (gi << 8) | ri


def compute_adaptive_glass_theme(
    r_bg: float,
    g_bg: float,
    b_bg: float,
    prev_is_light: bool | None = None,
) -> dict[str, Any]:
    """Compute a neutral frosted glass palette adapted to the sampled screen luminance.

    Preserves the same clear glassmorphism property across light, dark, and colored
    screens while preventing harsh white boxes on dark screens, black boxes on light
    screens, or unwanted blue casts.
    """
    lum = 0.299 * r_bg + 0.587 * g_bg + 0.114 * b_bg
    t = _clamp(lum / 255.0, 0.0, 1.0)

    # Smooth frosted glass base luminance: ~52 on dark screens up to ~236 on bright white
    target_lum = 52.0 + 184.0 * t

    # Keep glass largely achromatic (88%) with 12% subtle ambient screen tone
    ambient_weight = 0.12
    neutral_shift_r = (r_bg - lum) * ambient_weight
    neutral_shift_g = (g_bg - lum) * ambient_weight
    neutral_shift_b = (b_bg - lum) * ambient_weight

    gr = target_lum + neutral_shift_r
    gg = target_lum + neutral_shift_g
    gb = target_lum + neutral_shift_b

    # Hysteresis around midpoint prevents flickering near mid-gray transitions
    if prev_is_light is None:
        is_light = lum >= 145.0
    elif prev_is_light:
        is_light = lum >= 132.0
    else:
        is_light = lum >= 158.0

    if is_light:
        rim_r = rim_g = rim_b = 255.0
        cherry_accent = "#BE123C"
        cherry_btn = "#BE123C"
        cherry_hover = "#9F1239"
        return {
            "is_light": True,
            "lum_bucket": int(round(target_lum / 4.0)),
            "bg_glass": _rgb_hex(gr, gg, gb),
            "bg_frost": _rgb_hex(gr + 16, gg + 16, gb + 16),
            "bg_pill": _rgb_hex(gr + 14, gg + 14, gb + 14),
            "bg_pill_hover": _rgb_hex(gr - 14, gg - 14, gb - 14),
            "glass_rim": "#FFFFFF",
            "glass_inner_rim": _rgb_hex(gr - 28, gg - 28, gb - 28),
            "dwm_border": 0x00FFFFFF,
            "cherry_accent": cherry_accent,
            "cherry_btn": cherry_btn,
            "cherry_hover": cherry_hover,
            "text_primary": "#111111",
            "text_muted": "#525252",
            "confirm_bg": "#FFE4E6",
            "status_colors": {
                "Listening": "#15803D",
                "Speaking": cherry_accent,
                "Sleeping": "#525252",
                "Paused": "#737373",
                "Connecting": "#404040",
                "Error": "#B91C1C",
            },
        }

    # Dark / mid-dark frosted glass: soft neutral smoke with crisp light typography
    rim_v = _clamp(target_lum + 52.0, 96.0, 170.0)
    cherry_accent = "#FB7185"
    cherry_btn = "#E11D48"
    cherry_hover = "#BE123C"
    return {
        "is_light": False,
        "lum_bucket": int(round(target_lum / 4.0)),
        "bg_glass": _rgb_hex(gr, gg, gb),
        "bg_frost": _rgb_hex(max(36.0, gr - 10), max(36.0, gg - 10), max(36.0, gb - 10)),
        "bg_pill": _rgb_hex(min(130.0, gr + 12), min(130.0, gg + 12), min(130.0, gb + 12)),
        "bg_pill_hover": _rgb_hex(min(150.0, gr + 24), min(150.0, gg + 24), min(150.0, gb + 24)),
        "glass_rim": _rgb_hex(rim_v, rim_v, rim_v),
        "glass_inner_rim": _rgb_hex(gr + 26, gg + 26, gb + 26),
        "dwm_border": _rgb_bgr_int(rim_v, rim_v, rim_v),
        "cherry_accent": cherry_accent,
        "cherry_btn": cherry_btn,
        "cherry_hover": cherry_hover,
        "text_primary": "#F5F5F5",
        "text_muted": "#C2C2C2",
        "confirm_bg": "#4C1D24",
        "status_colors": {
            "Listening": "#4ADE80",
            "Speaking": cherry_accent,
            "Sleeping": "#C4C4C4",
            "Paused": "#A3A3A3",
            "Connecting": "#E5E5E5",
            "Error": "#FCA5A5",
        },
    }


def _sample_screen_perimeter_rgb(x: int, y: int, w: int, h: int) -> tuple[float, float, float] | None:
    """Sample screen pixels immediately bordering the HUD rect to detect backdrop brightness."""
    try:
        import mss  # noqa: PLC0415
    except Exception:
        return None

    try:
        with mss.MSS() as sct:
            monitors = sct.monitors
            mon = monitors[1] if len(monitors) > 1 else monitors[0]
            ml, mt = mon["left"], mon["top"]
            mr, mb = ml + mon["width"], mt + mon["height"]

            strips: list[dict[str, int]] = []
            margin = 14
            if y - margin >= mt:
                strips.append({"left": max(ml, x), "top": y - margin, "width": min(w, mr - max(ml, x)), "height": margin})
            if x - margin >= ml:
                strips.append({"left": x - margin, "top": max(mt, y), "width": margin, "height": min(h, mb - max(mt, y))})
            if y + h + margin <= mb:
                strips.append({"left": max(ml, x), "top": y + h, "width": min(w, mr - max(ml, x)), "height": margin})
            if not strips:
                strips.append({"left": max(ml, x - 20), "top": max(mt, y - 20), "width": 40, "height": 40})

            total_r = total_g = total_b = count = 0
            for rect in strips:
                if rect["width"] <= 0 or rect["height"] <= 0:
                    continue
                shot = sct.grab(rect)
                raw = shot.raw  # BGRA bytes
                step = 32  # sample every 8th pixel (8 * 4 bytes)
                for i in range(0, len(raw) - 3, step):
                    total_b += raw[i]
                    total_g += raw[i + 1]
                    total_r += raw[i + 2]
                    count += 1
            if count == 0:
                return None
            return (total_r / count, total_g / count, total_b / count)
    except Exception:
        return None


def _apply_clear_glass_window(root: tk.Tk | tk.Toplevel, alpha: float, border_bgr: int, dark_mode: bool) -> None:
    """Apply clear translucent glass alpha, Win11 rounded corners, and adaptive glass rim."""
    try:
        root.attributes("-alpha", alpha)
    except tk.TclError:
        pass
    if sys.platform != "win32":
        return
    try:
        root.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(root.winfo_id()) or root.winfo_id()
        dwmapi = ctypes.windll.dwmapi
        # DWMWA_USE_IMMERSIVE_DARK_MODE = 20
        dark_val = ctypes.c_int(1 if dark_mode else 0)
        dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(dark_val), ctypes.sizeof(dark_val))
        # DWMWA_WINDOW_CORNER_PREFERENCE = 33, DWMWCP_ROUND = 2
        corner_pref = ctypes.c_int(2)
        dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(corner_pref), ctypes.sizeof(corner_pref))
        # DWMWA_BORDER_COLOR = 34
        border_color = ctypes.c_int(border_bgr)
        dwmapi.DwmSetWindowAttribute(hwnd, 34, ctypes.byref(border_color), ctypes.sizeof(border_color))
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
    """Thread-safe compact screen-adaptive clear glassmorphic floating HUD."""

    WIDTH = 264
    HEIGHT = 232
    ALPHA = 0.62
    SAMPLE_INTERVAL_MS = 550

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
        self._sampling_inflight = False

        self._muted = False
        self._echo_guard = initial_echo_guard
        self._vision = initial_vision
        self._sleeping = initial_status == "Sleeping"
        self._current_status = initial_status
        self._pending_confirmation_id: str | None = None
        self._messages: list[tuple[str, str]] = []

        self.root = tk.Tk()
        self.root.title("Cherry HUD")
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)

        x, y = self._position_bottom_right()
        sampled = _sample_screen_perimeter_rgb(x, y, self.WIDTH, self.HEIGHT)
        if sampled is None:
            sampled = (42.0, 42.0, 42.0)
        self._smoothed_rgb = list(sampled)
        self._theme = compute_adaptive_glass_theme(*sampled)

        self.root.configure(bg=self._theme["bg_glass"])
        self._build_ui(initial_status)
        _apply_clear_glass_window(
            self.root,
            self.ALPHA,
            self._theme["dwm_border"],
            not self._theme["is_light"],
        )
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.root.after(40, self._drain_ui_queue)
        self.root.after(self.SAMPLE_INTERVAL_MS, self._schedule_screen_sample)

    def _position_bottom_right(self) -> tuple[int, int]:
        self.root.update_idletasks()
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        x = max(10, sw - self.WIDTH - 14)
        y = max(10, sh - self.HEIGHT - 52)
        self.root.geometry(f"{self.WIDTH}x{self.HEIGHT}+{x}+{y}")
        return x, y

    def _make_toggle_btn(
        self,
        parent: tk.Widget,
        label: str,
        command: Callable[[], None],
        active: bool = False,
    ) -> tk.Button:
        t = self._theme
        return tk.Button(
            parent,
            text=label,
            command=command,
            bg=t["cherry_btn"] if active else t["bg_pill"],
            fg="#FFFFFF" if active else t["text_primary"],
            activebackground=t["cherry_hover"] if active else t["bg_pill_hover"],
            activeforeground="#FFFFFF" if active else t["text_primary"],
            highlightbackground=t["cherry_btn"] if active else t["glass_inner_rim"],
            highlightthickness=1,
            bd=0,
            pady=3,
            font=("Segoe UI", 7, "bold"),
            cursor="hand2",
        )

    def _update_toggle_btn(self, btn: tk.Button, label: str, active: bool) -> None:
        t = self._theme
        btn.configure(
            text=label,
            bg=t["cherry_btn"] if active else t["bg_pill"],
            fg="#FFFFFF" if active else t["text_primary"],
            activebackground=t["cherry_hover"] if active else t["bg_pill_hover"],
            activeforeground="#FFFFFF" if active else t["text_primary"],
            highlightbackground=t["cherry_btn"] if active else t["glass_inner_rim"],
        )

    def _build_ui(self, initial_status: str) -> None:
        t = self._theme
        self._outer = tk.Frame(
            self.root,
            bg=t["bg_glass"],
            highlightbackground=t["glass_rim"],
            highlightthickness=1,
            bd=0,
        )
        self._outer.pack(fill="both", expand=True)

        # Compact Draggable Glass Header
        self._header = tk.Frame(self._outer, bg=t["bg_glass"], height=28, cursor="fleur")
        self._header.pack(fill="x", side="top", padx=6, pady=(4, 1))
        self._header.pack_propagate(False)
        for w in (self._header,):
            w.bind("<ButtonPress-1>", self._start_drag)
            w.bind("<B1-Motion>", self._on_drag)
            w.bind("<ButtonRelease-1>", self._end_drag)

        self._brand_lbl = tk.Label(
            self._header,
            text="● CHERRY",
            bg=t["bg_glass"],
            fg=t["cherry_accent"],
            font=("Segoe UI", 8, "bold"),
            cursor="fleur",
        )
        self._brand_lbl.pack(side="left", padx=(2, 4))
        self._brand_lbl.bind("<ButtonPress-1>", self._start_drag)
        self._brand_lbl.bind("<B1-Motion>", self._on_drag)
        self._brand_lbl.bind("<ButtonRelease-1>", self._end_drag)

        self._status_lbl = tk.Label(
            self._header,
            text=initial_status,
            bg=t["bg_frost"],
            fg=t["status_colors"].get(initial_status, t["text_primary"]),
            font=("Segoe UI", 7, "bold"),
            padx=5,
            pady=1,
        )
        self._status_lbl.pack(side="left", padx=2)
        self._status_lbl.bind("<ButtonPress-1>", self._start_drag)
        self._status_lbl.bind("<B1-Motion>", self._on_drag)
        self._status_lbl.bind("<ButtonRelease-1>", self._end_drag)

        self._close_btn = tk.Button(
            self._header,
            text="✕",
            command=self.close,
            bg=t["bg_glass"],
            fg=t["text_muted"],
            activebackground=t["cherry_btn"],
            activeforeground="#FFFFFF",
            bd=0,
            font=("Segoe UI", 8, "bold"),
            cursor="hand2",
            width=2,
        )
        self._close_btn.pack(side="right", padx=1)

        # Slim Live Mic Level Bar
        self._meter_frame = tk.Frame(self._outer, bg=t["bg_glass"])
        self._meter_frame.pack(fill="x", padx=8, pady=(1, 2))

        self._mic_lbl = tk.Label(
            self._meter_frame,
            text="MIC",
            bg=t["bg_glass"],
            fg=t["text_muted"],
            font=("Segoe UI", 6, "bold"),
        )
        self._mic_lbl.pack(side="left", padx=(0, 5))

        self._meter_canvas = tk.Canvas(
            self._meter_frame,
            height=4,
            bg=t["bg_frost"],
            highlightthickness=0,
            bd=0,
        )
        self._meter_canvas.pack(side="left", fill="x", expand=True)
        self._meter_bar = self._meter_canvas.create_rectangle(0, 0, 0, 4, fill=t["cherry_btn"], width=0)

        # Confirmation Banner (hidden unless safety.py flags sensitive call)
        self._confirm_frame = tk.Frame(
            self._outer,
            bg=t["confirm_bg"],
            highlightbackground=t["cherry_btn"],
            highlightthickness=1,
        )
        self._confirm_label = tk.Label(
            self._confirm_frame,
            text="",
            bg=t["confirm_bg"],
            fg=t["text_primary"],
            font=("Segoe UI", 7),
            wraplength=236,
            justify="left",
        )
        self._confirm_label.pack(fill="x", padx=6, pady=(4, 2))

        self._confirm_btn_row = tk.Frame(self._confirm_frame, bg=t["confirm_bg"])
        self._confirm_btn_row.pack(fill="x", padx=6, pady=(0, 4))
        tk.Button(
            self._confirm_btn_row,
            text="Allow",
            command=lambda: self._resolve_confirmation(True),
            bg="#16A34A",
            fg="#FFFFFF",
            bd=0,
            padx=8,
            pady=1,
            font=("Segoe UI", 7, "bold"),
            cursor="hand2",
        ).pack(side="left", padx=(0, 5))
        self._cancel_btn = tk.Button(
            self._confirm_btn_row,
            text="Cancel",
            command=lambda: self._resolve_confirmation(False),
            bg=t["cherry_btn"],
            fg="#FFFFFF",
            bd=0,
            padx=8,
            pady=1,
            font=("Segoe UI", 7, "bold"),
            cursor="hand2",
        )
        self._cancel_btn.pack(side="left")

        # Compact Toggle Pills (packed bottom-first so they never clip out)
        self._toggles_frame = tk.Frame(self._outer, bg=t["bg_glass"])
        self._toggles_frame.pack(side="bottom", fill="x", padx=6, pady=(2, 6))

        self._mute_btn = self._make_toggle_btn(self._toggles_frame, "Mic", self._handle_mute)
        self._echo_btn = self._make_toggle_btn(
            self._toggles_frame,
            "Echo",
            self._handle_echo_guard,
            active=self._echo_guard,
        )
        self._vision_btn = self._make_toggle_btn(
            self._toggles_frame,
            "Vision",
            self._handle_vision,
            active=self._vision,
        )
        self._sleep_btn = self._make_toggle_btn(
            self._toggles_frame,
            "Wake" if self._sleeping else "Sleep",
            self._handle_sleep,
            active=self._sleeping,
        )

        for idx, btn in enumerate((self._mute_btn, self._echo_btn, self._vision_btn, self._sleep_btn)):
            btn.grid(row=0, column=idx, sticky="ew", padx=2)
            self._toggles_frame.grid_columnconfigure(idx, weight=1)

        # Clear Frosted Mini Transcript
        self._chat_frame = tk.Frame(
            self._outer,
            bg=t["bg_frost"],
            highlightbackground=t["glass_inner_rim"],
            highlightthickness=1,
        )
        self._chat_frame.pack(fill="both", expand=True, padx=7, pady=3)

        self._transcript = tk.Text(
            self._chat_frame,
            bg=t["bg_frost"],
            fg=t["text_primary"],
            font=("Segoe UI", 8),
            wrap="word",
            height=5,
            bd=0,
            padx=5,
            pady=4,
            state="disabled",
            highlightthickness=0,
        )
        self._transcript.pack(fill="both", expand=True)

        self._apply_transcript_tags()

    def _apply_transcript_tags(self) -> None:
        t = self._theme
        self._transcript.tag_configure("user", foreground=t["text_primary"], font=("Segoe UI", 8, "bold"))
        self._transcript.tag_configure("cherry", foreground=t["cherry_accent"], font=("Segoe UI", 8, "bold"))
        self._transcript.tag_configure("tool", foreground=t["text_muted"], font=("Segoe UI", 7, "italic"))
        self._transcript.tag_configure("body", foreground=t["text_primary"], font=("Segoe UI", 8))

    # ------------------------------------------------------------------
    # Adaptive Screen Backdrop Sampling
    # ------------------------------------------------------------------
    def _schedule_screen_sample(self) -> None:
        if self._closed:
            return
        self._trigger_screen_sample()
        if not self._closed:
            self.root.after(self.SAMPLE_INTERVAL_MS, self._schedule_screen_sample)

    def _trigger_screen_sample(self) -> None:
        if self._closed or self._sampling_inflight:
            return
        try:
            x = self.root.winfo_x()
            y = self.root.winfo_y()
            w = max(self.WIDTH, self.root.winfo_width())
            h = max(self.HEIGHT, self.root.winfo_height())
        except tk.TclError:
            return

        self._sampling_inflight = True

        def _worker() -> None:
            try:
                sampled = _sample_screen_perimeter_rgb(x, y, w, h)
                if sampled is not None and not self._closed:
                    self._post(lambda s=sampled: self._update_adaptive_theme(s))
            finally:
                self._sampling_inflight = False

        threading.Thread(target=_worker, name="hud-screen-sample", daemon=True).start()

    def _update_adaptive_theme(self, sampled_rgb: tuple[float, float, float]) -> None:
        if self._closed:
            return
        # Exponential smoothing prevents abrupt flashing while moving across windows
        blend = 0.45
        for i in range(3):
            self._smoothed_rgb[i] = self._smoothed_rgb[i] * (1.0 - blend) + sampled_rgb[i] * blend

        next_theme = compute_adaptive_glass_theme(
            self._smoothed_rgb[0],
            self._smoothed_rgb[1],
            self._smoothed_rgb[2],
            prev_is_light=bool(self._theme["is_light"]),
        )
        if (
            next_theme["lum_bucket"] == self._theme["lum_bucket"]
            and next_theme["is_light"] == self._theme["is_light"]
            and next_theme["bg_glass"] == self._theme["bg_glass"]
        ):
            return

        self._theme = next_theme
        self._apply_theme()

    def _apply_theme(self) -> None:
        t = self._theme
        self.root.configure(bg=t["bg_glass"])
        self._outer.configure(bg=t["bg_glass"], highlightbackground=t["glass_rim"])
        self._header.configure(bg=t["bg_glass"])
        self._brand_lbl.configure(bg=t["bg_glass"], fg=t["cherry_accent"])
        self._status_lbl.configure(
            bg=t["bg_frost"],
            fg=t["status_colors"].get(self._current_status, t["text_primary"]),
        )
        self._close_btn.configure(bg=t["bg_glass"], fg=t["text_muted"], activebackground=t["cherry_btn"])
        self._meter_frame.configure(bg=t["bg_glass"])
        self._mic_lbl.configure(bg=t["bg_glass"], fg=t["text_muted"])
        self._meter_canvas.configure(bg=t["bg_frost"])
        self._meter_canvas.itemconfigure(self._meter_bar, fill=t["cherry_btn"])

        self._confirm_frame.configure(bg=t["confirm_bg"], highlightbackground=t["cherry_btn"])
        self._confirm_label.configure(bg=t["confirm_bg"], fg=t["text_primary"])
        self._confirm_btn_row.configure(bg=t["confirm_bg"])
        self._cancel_btn.configure(bg=t["cherry_btn"])

        self._toggles_frame.configure(bg=t["bg_glass"])
        self._update_toggle_btn(self._mute_btn, "Muted" if self._muted else "Mic", self._muted)
        self._update_toggle_btn(self._echo_btn, "Echo", self._echo_guard)
        self._update_toggle_btn(self._vision_btn, "Vision", self._vision)
        self._update_toggle_btn(self._sleep_btn, "Wake" if self._sleeping else "Sleep", self._sleeping)

        self._chat_frame.configure(bg=t["bg_frost"], highlightbackground=t["glass_inner_rim"])
        self._transcript.configure(bg=t["bg_frost"], fg=t["text_primary"])
        self._apply_transcript_tags()

        _apply_clear_glass_window(
            self.root,
            self.ALPHA,
            t["dwm_border"],
            not t["is_light"],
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

    def _end_drag(self, _event: tk.Event) -> None:
        self._trigger_screen_sample()

    # ------------------------------------------------------------------
    # Button Actions
    # ------------------------------------------------------------------
    def _handle_mute(self) -> None:
        self._muted = not self._muted
        self._update_toggle_btn(self._mute_btn, "Muted" if self._muted else "Mic", self._muted)
        if self.callbacks.on_toggle_mute:
            self.callbacks.on_toggle_mute(self._muted)

    def _handle_echo_guard(self) -> None:
        self._echo_guard = not self._echo_guard
        self._update_toggle_btn(self._echo_btn, "Echo", self._echo_guard)
        if self.callbacks.on_toggle_echo_guard:
            self.callbacks.on_toggle_echo_guard(self._echo_guard)

    def _handle_vision(self) -> None:
        self._vision = not self._vision
        self._update_toggle_btn(self._vision_btn, "Vision", self._vision)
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
            self._current_status = status
            color = self._theme["status_colors"].get(status, self._theme["text_primary"])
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
            self._update_toggle_btn(self._vision_btn, "Vision", self._vision)

        self._post(_apply)

    def set_muted(self, muted: bool) -> None:
        def _apply() -> None:
            self._muted = bool(muted)
            self._update_toggle_btn(self._mute_btn, "Muted" if self._muted else "Mic", self._muted)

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
            self._meter_canvas.coords(self._meter_bar, 0, 0, fill_w, 4)

        self._post(_apply)

    def append_message(self, role: str, text: str) -> None:
        clean = (text or "").strip()
        if not clean:
            return

        def _apply() -> None:
            self._messages.append((role.lower(), clean))
            if len(self._messages) > 6:
                self._messages = self._messages[-6:]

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
                self._confirm_frame.pack(fill="x", padx=7, pady=2)

        self._post(_apply)

    def clear_confirmation(self, confirmation_id: str | None = None) -> None:
        def _apply() -> None:
            if confirmation_id is None or confirmation_id == self._pending_confirmation_id:
                self._pending_confirmation_id = None
                if self._confirm_frame.winfo_ismapped():
                    self._confirm_frame.pack_forget()

        self._post(_apply)

    def run(self) -> None:
        """Start the Tkinter main loop (must run on main thread)."""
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
