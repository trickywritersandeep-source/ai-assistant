"""Configuration, environment loading, model defaults, and Windows DPI setup for Cherry."""

from __future__ import annotations

import ctypes
import logging
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
ENV_FILE = BASE_DIR / ".env"

_DPI_INITIALIZED = False


def _load_dotenv_safe(env_path: Path) -> None:
    """Load variables from .env without overriding already-set environment variables."""
    if not env_path.exists():
        return
    try:
        from dotenv import load_dotenv

        load_dotenv(dotenv_path=env_path, override=False)
        return
    except ImportError:
        pass

    # Stdlib fallback parser when python-dotenv is unavailable
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw.strip())
    except ValueError:
        return default


def enable_dpi_awareness() -> None:
    """Enable Per-Monitor V2 DPI awareness on Windows before GUI/coordinate queries."""
    global _DPI_INITIALIZED
    if _DPI_INITIALIZED or sys.platform != "win32":
        return
    _DPI_INITIALIZED = True
    try:
        user32 = ctypes.windll.user32
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        if hasattr(user32, "SetProcessDpiAwarenessContext"):
            if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
                return
    except Exception:
        pass
    try:
        shcore = ctypes.windll.shcore
        # PROCESS_PER_MONITOR_DPI_AWARE = 2
        if hasattr(shcore, "SetProcessDpiAwareness"):
            shcore.SetProcessDpiAwareness(2)
            return
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def _normalize_nim_model(model_name: str) -> str:
    raw = (model_name or "").strip()
    if not raw:
        return "minimaxai/minimax-m3.1-flash"
    if raw.lower() == "minimax-m3.1-flash":
        return "minimaxai/minimax-m3.1-flash"
    return raw


@dataclass(slots=True)
class CherryConfig:
    """Central runtime configuration for Cherry."""

    base_dir: Path = BASE_DIR
    data_dir: Path = field(default_factory=lambda: BASE_DIR / "data")
    chat_logs_dir: Path = field(default_factory=lambda: BASE_DIR / "data" / "chat_logs")
    memory_file: Path = field(default_factory=lambda: BASE_DIR / "data" / "memory.json")
    app_index_file: Path = field(default_factory=lambda: BASE_DIR / "data" / "app_index.json")
    pid_file: Path = field(default_factory=lambda: BASE_DIR / "data" / "cherry.pid")
    log_file: Path = field(default_factory=lambda: BASE_DIR / "cherry.log")

    # API & Models
    primary_provider: str = "nvidia_nim"
    gemini_api_key: str = ""
    gemini_live_model: str = "gemini-4-live"
    gemini_live_fallback_model: str = "gemini-3.8-live"
    gemini_reasoning_model: str = "gemini-3.8-flash"
    nvidia_nim_api_key: str = ""
    nvidia_nim_model: str = "minimaxai/minimax-m3.1-flash"
    nvidia_nim_base_url: str = "https://integrate.api.nvidia.com/v1"
    nvidia_nim_timeout_sec: float = 15.0
    groq_api_key: str = ""

    # Persona & Wake/Sleep
    voice_name: str = "Aoede"
    wake_word: str = "cherry"
    sleep_phrase: str = "sleep now"

    # Audio
    mic_sample_rate: int = 16000
    speaker_sample_rate: int = 24000
    audio_channels: int = 1
    mic_device: str = ""
    speaker_device: str = ""
    echo_guard: bool = True
    echo_duck_factor: float = 0.42

    # Screen Vision
    screen_vision: bool = True
    vision_interval_sec: float = 1.5
    vision_diff_threshold: float = 0.04

    # HUD & Logging
    hud_enabled: bool = True
    hotkey: str = "ctrl+alt+s"
    hotkey_action: str = "sleep"
    wake_hotkey: str = "ctrl+alt+shift+q"
    log_level: str = "INFO"

    def ensure_directories(self) -> None:
        """Create required data directories if they do not exist."""
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.chat_logs_dir.mkdir(parents=True, exist_ok=True)

    @classmethod
    def from_env(cls, env_path: Path | None = None) -> "CherryConfig":
        """Load configuration from environment variables and optional .env file."""
        _load_dotenv_safe(env_path or ENV_FILE)
        data_dir = BASE_DIR / "data"
        cfg = cls(
            base_dir=BASE_DIR,
            data_dir=data_dir,
            chat_logs_dir=data_dir / "chat_logs",
            memory_file=data_dir / "memory.json",
            app_index_file=data_dir / "app_index.json",
            pid_file=data_dir / "cherry.pid",
            log_file=BASE_DIR / "cherry.log",
            primary_provider=(
                os.getenv("CHERRY_PRIMARY_PROVIDER", "nvidia_nim").strip().lower() or "nvidia_nim"
            ),
            gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
            gemini_live_model=os.getenv("GEMINI_LIVE_MODEL", "gemini-4-live").strip() or "gemini-4-live",
            gemini_live_fallback_model=(
                os.getenv("GEMINI_LIVE_FALLBACK_MODEL", "gemini-3.8-live").strip() or "gemini-3.8-live"
            ),
            gemini_reasoning_model=(
                os.getenv("GEMINI_REASONING_MODEL", "gemini-3.8-flash").strip() or "gemini-3.8-flash"
            ),
            nvidia_nim_api_key=os.getenv("NVIDIA_NIM_API_KEY", "").strip(),
            nvidia_nim_model=_normalize_nim_model(
                os.getenv("NVIDIA_NIM_MODEL", "minimaxai/minimax-m3.1-flash")
            ),
            nvidia_nim_base_url=(
                os.getenv("NVIDIA_NIM_BASE_URL", "https://integrate.api.nvidia.com/v1").strip().rstrip("/")
                or "https://integrate.api.nvidia.com/v1"
            ),
            nvidia_nim_timeout_sec=max(3.0, _env_float("NVIDIA_NIM_TIMEOUT_SEC", 15.0)),
            groq_api_key=os.getenv("GROQ_API_KEY", "").strip(),
            voice_name=os.getenv("CHERRY_VOICE_NAME", "Aoede").strip() or "Aoede",
            wake_word=os.getenv("CHERRY_WAKE_WORD", "cherry").strip().lower() or "cherry",
            sleep_phrase=os.getenv("CHERRY_SLEEP_PHRASE", "sleep now").strip().lower() or "sleep now",
            mic_device=os.getenv("CHERRY_MIC_DEVICE", "").strip(),
            speaker_device=os.getenv("CHERRY_SPEAKER_DEVICE", "").strip(),
            echo_guard=_env_bool("CHERRY_ECHO_GUARD", True),
            echo_duck_factor=max(0.0, min(1.0, _env_float("CHERRY_ECHO_DUCK_FACTOR", 0.42))),
            screen_vision=_env_bool("CHERRY_SCREEN_VISION", True),
            vision_interval_sec=max(0.3, _env_float("CHERRY_VISION_INTERVAL_SEC", 1.5)),
            vision_diff_threshold=max(0.005, min(1.0, _env_float("CHERRY_VISION_DIFF_THRESHOLD", 0.04))),
            hud_enabled=_env_bool("CHERRY_HUD_ENABLED", True),
            hotkey=os.getenv("CHERRY_HOTKEY", "ctrl+alt+s").strip().lower(),
            hotkey_action=os.getenv("CHERRY_HOTKEY_ACTION", "sleep").strip().lower() or "sleep",
            wake_hotkey=os.getenv("CHERRY_WAKE_HOTKEY", "ctrl+alt+shift+q").strip().lower(),
            log_level=os.getenv("CHERRY_LOG_LEVEL", "INFO").strip().upper() or "INFO",
        )
        cfg.ensure_directories()
        return cfg


def configure_logging(level_name: str = "INFO", log_file: Path | None = None) -> logging.Logger:
    """Configure root logger for Cherry with console and optional rotating/plain file handler."""
    level = getattr(logging, level_name.upper(), logging.INFO)
    root = logging.getLogger()
    root.setLevel(level)

    formatter = logging.Formatter(
        fmt="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    if not root.handlers:
        stream_handler = logging.StreamHandler()
        stream_handler.setFormatter(formatter)
        root.addHandler(stream_handler)

    if log_file is not None:
        resolved = str(log_file.resolve())
        has_file_handler = any(
            isinstance(h, logging.FileHandler) and getattr(h, "baseFilename", None) == resolved
            for h in root.handlers
        )
        if not has_file_handler:
            file_handler = logging.FileHandler(log_file, encoding="utf-8")
            file_handler.setFormatter(formatter)
            root.addHandler(file_handler)

    return logging.getLogger("cherry")
