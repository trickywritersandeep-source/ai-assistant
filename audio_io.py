"""Real-time 16 kHz mic input & 24 kHz speaker output with Echo Guard and RMS metering."""

from __future__ import annotations

import collections
import logging
import queue
import threading
import time
from typing import Callable

import numpy as np

logger = logging.getLogger(__name__)

VIRTUAL_DEVICE_KEYWORDS = (
    "stereo mix",
    "what u hear",
    "loopback",
    "vb-audio",
    "voicemeeter",
    "cable output",
    "cable input",
    "blackhole",
    "soundflower",
    "virtual",
    "wave link",
    "nahimic",
    "sonar",
    "mapper",
    "primary sound capture",
    "pc speaker",
    "output with hap",
    "input ()",
    "bthhfenum",
    "steam streaming",
    "oculus",
    "nvidia broadcast",
    "krisp",
    "droidcam",
    "iriun",
    "wo mic",
)


def _is_virtual_device(name: str) -> bool:
    low = name.lower()
    return any(kw in low for kw in VIRTUAL_DEVICE_KEYWORDS)


def _supports_input_format(sd_mod, idx: int, sample_rate: int, channels: int) -> bool:
    try:
        sd_mod.check_input_settings(
            device=idx,
            samplerate=sample_rate,
            channels=channels,
            dtype="int16",
        )
        return True
    except Exception:
        return False


def select_physical_mic(
    preferred_name: str = "",
    sample_rate: int = 16000,
    channels: int = 1,
) -> int | None:
    """Auto-select a physical microphone device index, skipping virtual loopback devices."""
    import sounddevice as sd

    devices = sd.query_devices()
    if preferred_name:
        target = preferred_name.strip().lower()
        for idx, dev in enumerate(devices):
            name = str(dev.get("name", ""))
            if (
                dev.get("max_input_channels", 0) > 0
                and target in name.lower()
                and not _is_virtual_device(name)
                and _supports_input_format(sd, idx, sample_rate, channels)
            ):
                logger.info("Using configured physical mic [%d]: %s", idx, name)
                return idx

    # Check system default input first if it's physical and supports target sample rate
    try:
        default_in = sd.default.device[0]
        if isinstance(default_in, int) and 0 <= default_in < len(devices):
            dev = devices[default_in]
            name = str(dev.get("name", ""))
            if (
                dev.get("max_input_channels", 0) > 0
                and not _is_virtual_device(name)
                and _supports_input_format(sd, default_in, sample_rate, channels)
            ):
                logger.info("Selected default physical mic [%d]: %s", default_in, name)
                return default_in
    except Exception:
        pass

    # Prefer physical microphone devices (e.g. 'Microphone', 'Mic') that support 16 kHz
    fallback_idx: int | None = None
    for idx, dev in enumerate(devices):
        if dev.get("max_input_channels", 0) <= 0:
            continue
        name = str(dev.get("name", ""))
        if _is_virtual_device(name):
            continue
        if not _supports_input_format(sd, idx, sample_rate, channels):
            continue
        if "mic" in name.lower() or "headset" in name.lower():
            logger.info("Selected physical mic [%d]: %s", idx, name)
            return idx
        if fallback_idx is None:
            fallback_idx = idx

    if fallback_idx is not None:
        logger.info("Selected physical mic [%d]: %s", fallback_idx, devices[fallback_idx]["name"])
    return fallback_idx


def select_speaker_device(preferred_name: str = "") -> int | None:
    """Select preferred or default output speaker device index."""
    import sounddevice as sd

    if not preferred_name:
        return None
    target = preferred_name.strip().lower()
    devices = sd.query_devices()
    for idx, dev in enumerate(devices):
        if dev.get("max_output_channels", 0) > 0 and target in str(dev.get("name", "")).lower():
            logger.info("Using configured speaker [%d]: %s", idx, dev["name"])
            return idx
    return None


class AudioIO:
    """Manages 16 kHz mono PCM capture and 24 kHz PCM playback with Echo Guard."""

    def __init__(
        self,
        mic_sample_rate: int = 16000,
        speaker_sample_rate: int = 24000,
        channels: int = 1,
        mic_device: str = "",
        speaker_device: str = "",
        echo_guard: bool = True,
        echo_duck_factor: float = 0.42,
        chunk_ms: int = 40,
        on_mic_chunk: Callable[[bytes], None] | None = None,
        on_rms_level: Callable[[float], None] | None = None,
    ) -> None:
        self.mic_sample_rate = mic_sample_rate
        self.speaker_sample_rate = speaker_sample_rate
        self.channels = channels
        self.mic_device_name = mic_device
        self.speaker_device_name = speaker_device
        self.echo_guard_enabled = echo_guard
        self.echo_duck_factor = max(0.0, min(1.0, echo_duck_factor))
        self.chunk_frames = max(160, int(mic_sample_rate * chunk_ms / 1000))

        self.on_mic_chunk = on_mic_chunk
        self.on_rms_level = on_rms_level

        self.muted = False
        self._running = False
        self._lock = threading.RLock()
        self._last_playback_ts: float = 0.0
        self._echo_tail_sec: float = 0.10

        self._play_buffer: collections.deque[bytes] = collections.deque()
        self._play_remainder = b""
        self._mic_queue: queue.Queue[bytes] = queue.Queue(maxsize=60)

        self._in_stream = None
        self._out_stream = None
        self._dispatch_thread: threading.Thread | None = None

    @property
    def is_speaking(self) -> bool:
        """Return True while Cherry has queued speaker audio or within Echo Guard tail window."""
        with self._lock:
            has_audio = bool(self._play_buffer) or bool(self._play_remainder)
        if has_audio:
            return True
        return (time.monotonic() - self._last_playback_ts) < self._echo_tail_sec

    def start(self) -> None:
        """Open sounddevice input/output streams and start the mic chunk dispatcher."""
        if self._running:
            return
        import sounddevice as sd

        in_idx = select_physical_mic(
            self.mic_device_name,
            sample_rate=self.mic_sample_rate,
            channels=self.channels,
        )
        out_idx = select_speaker_device(self.speaker_device_name)

        self._running = True
        self._dispatch_thread = threading.Thread(
            target=self._mic_dispatch_loop,
            name="cherry-mic-dispatch",
            daemon=True,
        )
        self._dispatch_thread.start()

        self._in_stream = sd.InputStream(
            samplerate=self.mic_sample_rate,
            blocksize=self.chunk_frames,
            device=in_idx,
            channels=self.channels,
            dtype="int16",
            callback=self._input_callback,
        )
        self._out_stream = sd.OutputStream(
            samplerate=self.speaker_sample_rate,
            blocksize=960,
            device=out_idx,
            channels=self.channels,
            dtype="int16",
            callback=self._output_callback,
        )
        self._in_stream.start()
        self._out_stream.start()
        logger.info(
            "AudioIO started (mic=%d Hz, speaker=%d Hz, echo_guard=%s).",
            self.mic_sample_rate,
            self.speaker_sample_rate,
            self.echo_guard_enabled,
        )

    def stop(self) -> None:
        """Close audio streams and stop worker thread cleanly."""
        self._running = False
        self.clear_playback()

        for stream_attr in ("_in_stream", "_out_stream"):
            stream = getattr(self, stream_attr, None)
            if stream is not None:
                try:
                    stream.stop()
                except Exception:
                    pass
                try:
                    stream.close()
                except Exception:
                    pass
                setattr(self, stream_attr, None)

        if self._dispatch_thread is not None and self._dispatch_thread.is_alive():
            try:
                self._mic_queue.put_nowait(b"")
            except queue.Full:
                pass
            self._dispatch_thread.join(timeout=1.5)
        self._dispatch_thread = None

    def play_audio_chunk(self, pcm_bytes: bytes) -> None:
        """Enqueue 24 kHz mono int16 PCM audio bytes for speaker playback."""
        if not pcm_bytes or not self._running:
            return
        with self._lock:
            self._play_buffer.append(pcm_bytes)
            self._last_playback_ts = time.monotonic()

    def clear_playback(self) -> None:
        """Flush any queued speaker audio (e.g. on user barge-in or mute)."""
        with self._lock:
            self._play_buffer.clear()
            self._play_remainder = b""

    def process_mic_frame(self, samples: np.ndarray) -> tuple[bytes, float]:
        """Apply Mute & Echo Guard to an int16 PCM numpy array; return (pcm_bytes, normalized_rms)."""
        if samples.size == 0:
            return (b"", 0.0)

        mono = samples.reshape(-1).astype(np.float32)
        if self.muted:
            return (b"", 0.0)

        if self.echo_guard_enabled and self.is_speaking:
            if self.echo_duck_factor <= 0.0:
                return (b"", 0.0)
            mono = mono * self.echo_duck_factor

        rms_raw = float(np.sqrt(np.mean(np.square(mono))))
        # Normalize against practical speech RMS (~4500 out of 32768) for HUD meter
        rms_norm = max(0.0, min(1.0, rms_raw / 4500.0))

        # Hard-gate ultra-low residual signal during Echo Guard without silencing normal speech
        if self.echo_guard_enabled and self.is_speaking and rms_raw < 75.0:
            return (b"", rms_norm)

        clipped = np.clip(mono, -32768, 32767).astype(np.int16)
        return (clipped.tobytes(), rms_norm)

    def _input_callback(self, indata: np.ndarray, _frames: int, _time_info, status) -> None:
        if status:
            logger.debug("Mic stream status: %s", status)
        if not self._running:
            return
        pcm_bytes, rms_norm = self.process_mic_frame(indata)
        if self.on_rms_level is not None:
            try:
                self.on_rms_level(rms_norm)
            except Exception:
                pass
        if pcm_bytes:
            try:
                self._mic_queue.put_nowait(pcm_bytes)
            except queue.Full:
                try:
                    self._mic_queue.get_nowait()
                    self._mic_queue.put_nowait(pcm_bytes)
                except (queue.Empty, queue.Full):
                    pass

    def _output_callback(self, outdata: np.ndarray, frames: int, _time_info, status) -> None:
        if status:
            logger.debug("Speaker stream status: %s", status)
        bytes_needed = frames * self.channels * 2
        collected = bytearray()

        with self._lock:
            if self._play_remainder:
                take = min(bytes_needed, len(self._play_remainder))
                collected.extend(self._play_remainder[:take])
                self._play_remainder = self._play_remainder[take:]

            while len(collected) < bytes_needed and self._play_buffer:
                chunk = self._play_buffer.popleft()
                need = bytes_needed - len(collected)
                if len(chunk) <= need:
                    collected.extend(chunk)
                else:
                    collected.extend(chunk[:need])
                    self._play_remainder = chunk[need:]

            if collected:
                self._last_playback_ts = time.monotonic()

        if len(collected) < bytes_needed:
            collected.extend(b"\x00" * (bytes_needed - len(collected)))

        arr = np.frombuffer(bytes(collected), dtype=np.int16).reshape(frames, self.channels)
        outdata[:] = arr

    def _mic_dispatch_loop(self) -> None:
        while self._running:
            try:
                chunk = self._mic_queue.get(timeout=0.2)
            except queue.Empty:
                continue
            if not chunk or not self._running:
                continue
            if self.on_mic_chunk is not None:
                try:
                    self.on_mic_chunk(chunk)
                except Exception:
                    logger.exception("Error in on_mic_chunk callback")
