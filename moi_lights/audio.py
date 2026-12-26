"""Audio input sources. Each one delivers mono float32 blocks on a queue.

- LoopbackSource: whatever is playing on the default output device
  (Spotify etc.). Uses the `soundcard` package: WASAPI loopback on
  Windows, the PulseAudio/PipeWire "monitor" source on Linux / the Pi.
- MicSource: the default microphone / line-in.
- AutoSource: line-in / microphone if one is plugged in, otherwise
  loopback. The default on the Pi, whose music arrives through an
  aux-to-USB converter.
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
MAX_QUEUED_BLOCKS = 20  # ~0.5 s; older audio is dropped so lights never trail far behind
INPUT_CHECK_SECONDS = 5.0  # how often AutoSource looks for a new line-in
INPUT_SILENT_SECONDS = 6.0  # silence before AutoSource tries the next input
INPUT_SILENT_RMS = 0.001   # level (0..1) below which an input counts as silent


class AudioSource:
    name = "source"

    def __init__(self, sample_rate: int = SAMPLE_RATE, block_size: int = BLOCK_SIZE):
        self.sample_rate = sample_rate
        self.block_size = block_size
        self.blocks: queue.Queue[np.ndarray] = queue.Queue(maxsize=MAX_QUEUED_BLOCKS)
        self.error: str | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._guarded_run, daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=timeout)

    def _put(self, block: np.ndarray) -> None:
        try:
            self.blocks.put_nowait(block)
        except queue.Full:  # analysis fell behind: drop the oldest block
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

    def _get_loopback(self):
        import soundcard as sc
        speaker = sc.default_speaker()
        self.name = f"Loopback: {speaker.name}"
        if sys.platform.startswith("linux"):
            # A USB sound adapter's input and output share a name, so ask
            # for the output's monitor by its exact id.
            return sc.get_microphone(id=f"{speaker.id}.monitor", include_loopback=True)
        return sc.get_microphone(id=str(speaker.name), include_loopback=True)

    def _get_mic(self):
        import soundcard as sc
        if self.loopback:
            return self._get_loopback()
        mic = sc.default_microphone()
        self.name = f"Mic: {mic.name}"
        return mic

    def _should_reopen(self) -> bool:
        """Checked between blocks: True to pick the input device again."""
        return False

    def _heard(self, block: np.ndarray) -> None:
        """Called with every recorded block."""

    def _run(self) -> None:
        import warnings
        # Import first: soundcard sets up COM itself on first import and
        # treats "already initialised" as an error. Later threads (after
        # switching inputs) still need it, hence the call afterwards.
        import soundcard as sc
        _init_com_for_thread()
        warning = getattr(sc, "SoundcardRuntimeWarning", None)  # Windows only
        if warning:
            warnings.filterwarnings("ignore", category=warning)
        while not self._stop.is_set():
            mic = self._get_mic()
            with mic.recorder(samplerate=self.sample_rate, blocksize=self.block_size) as rec:
                while not self._stop.is_set() and not self._should_reopen():
                    data = rec.record(numframes=self.block_size)
                    mono = data.mean(axis=1) if data.ndim == 2 else data
                    mono = mono.astype(np.float32)
                    self._heard(mono)
                    self._put(mono)


class LoopbackSource(_SoundcardSource):
    name = "Loopback (default output)"
    loopback = True


class MicSource(_SoundcardSource):
    name = "Microphone (default input)"
    loopback = False


def pick_input(inputs: list, default_id: str | None):
    """A line-in if there is one, else the system's default input, else the
    first one, else None."""
    lines = [mic for mic in inputs if "line" in f"{mic.name} {mic.id}".lower()]
    inputs = lines or inputs
    for mic in inputs:
        if mic.id == default_id:
            return mic
    return inputs[0] if inputs else None


def next_input(inputs: list, current_id: str | None):
    """The input after the current one, going round in a circle."""
    ids = [mic.id for mic in inputs]
    return inputs[(ids.index(current_id) + 1) % len(ids)] if current_id in ids else inputs[0]


class AutoSource(_SoundcardSource):
    """Line-in / microphone when there is one, otherwise loopback.

    It keeps checking, so plugging the converter in later, unplugging it,
    or it starting up slowly after boot all just work. (When an input
    disappears, Linux quietly moves the recording to another device, so
    there is no error to react to.)

    A converter can have several inputs, such as a line-in and a mic
    socket. While the one in use is silent, it tries the others in turn.
    """
    name = "Auto"

    def __init__(self, sample_rate: int = SAMPLE_RATE, block_size: int = BLOCK_SIZE):
        super().__init__(sample_rate, block_size)
        self._input_id: str | None = None  # None while on loopback
        self._next_check = 0.0
        self._last_sound = 0.0

    def _find_input(self):
        import soundcard as sc
        inputs = sc.all_microphones(include_loopback=False)
        for mic in inputs:  # stay on the one in use while it is there
            if mic.id == self._input_id:
                return mic
        if not inputs:
            return None
        try:
            default_id = sc.default_microphone().id
        except Exception:  # no default set, or it is a loopback monitor
            default_id = None
        return pick_input(inputs, default_id)

    def _get_mic(self):
        self._last_sound = time.monotonic()
        self._next_check = time.monotonic() + INPUT_CHECK_SECONDS
        mic = self._find_input()
        self._input_id = mic.id if mic else None
        if mic is None:
            return self._get_loopback()
        self.name = f"Line-in: {mic.name}"
        return mic

    def _should_reopen(self) -> bool:
        if time.monotonic() < self._next_check:
            return False
        self._next_check = time.monotonic() + INPUT_CHECK_SECONDS
        mic = self._find_input()
        if (mic.id if mic else None) != self._input_id:
            return True
        if mic and time.monotonic() - self._last_sound > INPUT_SILENT_SECONDS:
            import soundcard as sc
            inputs = sc.all_microphones(include_loopback=False)
            if len(inputs) > 1:
                self._input_id = next_input(inputs, self._input_id).id
                return True
        return False

    def _heard(self, block: np.ndarray) -> None:
        if float(np.sqrt(np.mean(block ** 2))) > INPUT_SILENT_RMS:
            self._last_sound = time.monotonic()


def default_source() -> AudioSource:
    """What to listen to when nothing was chosen: loopback on Windows, auto on the Pi."""
    return AutoSource() if sys.platform.startswith("linux") else LoopbackSource()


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
