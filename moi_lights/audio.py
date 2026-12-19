"""Audio input sources. Each one delivers mono float32 blocks on a queue.

- LoopbackSource: whatever is playing on the default output device
  (Spotify etc.). Uses the `soundcard` package: WASAPI loopback on
  Windows, the PulseAudio/PipeWire "monitor" source on Linux / the Pi.
- MicSource: the default microphone / line-in (for the Pi, later).
- WavSource: plays a .wav file through the detector in real time
  (silently), handy for repeatable tests.
- DemoSource: a synthetic 128 BPM kick/hat loop, no hardware needed.
"""

from __future__ import annotations

import queue
import sys
import threading
import time
import wave

import numpy as np

SAMPLE_RATE = 44100
BLOCK_SIZE = 1024  # ~23 ms per block at 44.1 kHz


class AudioSource:
    name = "source"

    def __init__(self, sample_rate: int = SAMPLE_RATE, block_size: int = BLOCK_SIZE):
        self.sample_rate = sample_rate
        self.block_size = block_size
        self.blocks: queue.Queue[np.ndarray] = queue.Queue(maxsize=200)
        self.error: str | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._guarded_run, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)

    def _put(self, block: np.ndarray) -> None:
        try:
            self.blocks.put_nowait(block)
        except queue.Full:  # GUI fell behind: drop the oldest block
            try:
                self.blocks.get_nowait()
            except queue.Empty:
                pass
            self.blocks.put_nowait(block)

    def _guarded_run(self) -> None:
        try:
            self._run()
        except Exception as exc:  # shown in the GUI status bar
            self.error = f"{type(exc).__name__}: {exc}"

    def _run(self) -> None:
        raise NotImplementedError


def _init_com_for_thread() -> None:
    """soundcard needs COM on whichever thread records (Windows only)."""
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.ole32.CoInitializeEx(None, 0)  # COINIT_MULTITHREADED


class _SoundcardSource(AudioSource):
    loopback = True

    def _get_mic(self):
        import soundcard as sc
        if self.loopback:
            speaker = sc.default_speaker()
            self.name = f"Loopback: {speaker.name}"
            return sc.get_microphone(id=str(speaker.name), include_loopback=True)
        mic = sc.default_microphone()
        self.name = f"Mic: {mic.name}"
        return mic

    def _run(self) -> None:
        import warnings
        # Import first: soundcard sets up COM itself on first import and
        # treats "already initialised" as an error. Later threads (after
        # switching inputs) still need it, hence the call afterwards.
        import soundcard as sc
        _init_com_for_thread()
        warnings.filterwarnings("ignore", category=sc.SoundcardRuntimeWarning)
        mic = self._get_mic()
        with mic.recorder(samplerate=self.sample_rate, blocksize=self.block_size) as rec:
            while not self._stop.is_set():
                data = rec.record(numframes=self.block_size)
                mono = data.mean(axis=1) if data.ndim == 2 else data
                self._put(mono.astype(np.float32))


class LoopbackSource(_SoundcardSource):
    name = "Loopback (default output)"
    loopback = True


class MicSource(_SoundcardSource):
    name = "Microphone (default input)"
    loopback = False


class _PacedSource(AudioSource):
    """Emits blocks at real-time speed from a generator."""

    def _blocks(self):
        raise NotImplementedError

    def _run(self) -> None:
        period = self.block_size / self.sample_rate
        next_t = time.monotonic()
        for block in self._blocks():
            if self._stop.is_set():
                return
            self._put(block)
            next_t += period
            delay = next_t - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            elif delay < -0.5:  # badly behind (e.g. laptop slept): resync
                next_t = time.monotonic()


def demo_signal(seconds: float, bpm: float = 128.0,
                sample_rate: int = SAMPLE_RATE, seed: int = 0) -> np.ndarray:
    """Synthetic dance loop: kick on every beat, hat on off-beats, pad."""
    rng = np.random.default_rng(seed)
    n = int(seconds * sample_rate)
    t = np.arange(n) / sample_rate
    out = 0.05 * np.sin(2 * np.pi * 220 * t) * (0.5 + 0.5 * np.sin(2 * np.pi * 0.25 * t))
    beat_len = 60.0 / bpm
    kick_t = np.arange(int(0.25 * sample_rate)) / sample_rate
    freq = 50 + 100 * np.exp(-kick_t * 30)
    kick = np.sin(2 * np.pi * np.cumsum(freq) / sample_rate) * np.exp(-kick_t * 12)
    hat = rng.standard_normal(int(0.04 * sample_rate)) * np.exp(-np.arange(int(0.04 * sample_rate)) / 300)
    hat = np.diff(hat, prepend=0.0) * 0.3
    b = 0.0
    while b < seconds:
        i = int(b * sample_rate)
        seg = kick[: max(0, min(len(kick), n - i))]
        out[i:i + len(seg)] += 0.8 * seg
        j = int((b + beat_len / 2) * sample_rate)
        seg = hat[: max(0, min(len(hat), n - j))]
        out[j:j + len(seg)] += seg
        b += beat_len
    return np.clip(out, -1, 1).astype(np.float32)


class DemoSource(_PacedSource):
    name = "Demo loop (128 BPM)"

    def _blocks(self):
        loop = demo_signal(60.0 / 128.0 * 16, sample_rate=self.sample_rate)
        pos = 0
        while True:
            idx = (np.arange(self.block_size) + pos) % len(loop)
            pos = (pos + self.block_size) % len(loop)
            yield loop[idx]


def read_wav(path: str) -> tuple[np.ndarray, int]:
    """Mono float32 samples and sample rate from a 16/24/32-bit PCM wav."""
    with wave.open(path, "rb") as w:
        sr, ch, width = w.getframerate(), w.getnchannels(), w.getsampwidth()
        raw = w.readframes(w.getnframes())
    if width == 2:
        data = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    elif width == 3:
        b = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3)
        ints = (b[:, 0].astype(np.int32) | (b[:, 1].astype(np.int32) << 8)
                | (b[:, 2].astype(np.int32) << 16))
        ints = np.where(ints & 0x800000, ints - 0x1000000, ints)
        data = ints.astype(np.float32) / 8388608.0
    elif width == 4:
        data = np.frombuffer(raw, dtype="<i4").astype(np.float32) / 2147483648.0
    else:
        raise ValueError(f"Unsupported sample width: {width * 8} bit")
    return data.reshape(-1, ch).mean(axis=1), sr


class WavSource(_PacedSource):
    def __init__(self, path: str, block_size: int = BLOCK_SIZE):
        data, sr = read_wav(path)
        super().__init__(sample_rate=sr, block_size=block_size)
        self._data = data
        self.name = f"File: {path}"

    def _blocks(self):
        d = self._data
        for i in range(0, len(d) - self.block_size, self.block_size):
            yield d[i:i + self.block_size]
        self.error = "File finished"
