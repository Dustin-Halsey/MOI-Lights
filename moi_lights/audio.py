"""Audio input sources. Each one delivers mono float32 blocks on a queue.

- LoopbackSource: whatever is playing on the default output device
  (Spotify etc.). Uses the `soundcard` package: WASAPI loopback on
  Windows, the PulseAudio/PipeWire "monitor" source on Linux / the Pi.
- MicSource: the default microphone / line-in.
- AutoSource: line-in / microphone if one is plugged in, otherwise
  loopback. The default on the Pi, whose music arrives through an
  aux-to-USB converter. Reads inputs straight from ALSA with `arecord`,
  because PipeWire offers only the first input of such a converter.
- WavSource: plays a .wav file through the detector in real time
  (silently), handy for repeatable tests.
- DemoSource: a synthetic 128 BPM kick/hat loop, no hardware needed.
"""

from __future__ import annotations

import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import wave
from pathlib import Path

import numpy as np

SAMPLE_RATE = 44100
BLOCK_SIZE = 1024  # ~23 ms per block at 44.1 kHz
MAX_QUEUED_BLOCKS = 20  # ~0.5 s; older audio is dropped so lights never trail far behind
INPUT_CHECK_SECONDS = 5.0  # how often AutoSource looks for a new line-in
INPUT_SILENT_RMS = 0.003   # level (0..1) an input must reach before AutoSource moves to it
INPUT_LOUDER = 2.0         # ...and how many times louder than the current one it must be
NO_DATA_SECONDS = 3.0      # an opened input that delivers nothing for this long has failed
SAVED_INPUT_FILE = Path(__file__).resolve().parent.parent / "input_device.json"
# Ways to ask arecord for audio, lowest delay first. Not every input
# works with every one; check_inputs.py finds out which does.
ARECORD_BUFFERING = (
    ("--period-time=23000", "--buffer-time=190000"),
    ("--period-size=512", "--buffer-size=8192"),
    (),  # arecord's own choice: always worked so far, ~0.1 s more delay
)
LEVEL_DECAY = 0.97         # per block: how fast an input's measured level falls (~0.7 s)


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

    def _prepare(self) -> None:
        """Runs once on the capture thread, before the first device is opened."""
        import warnings
        # Import first: soundcard sets up COM itself on first import and
        # treats "already initialised" as an error. Later threads (after
        # switching inputs) still need it, hence the call afterwards.
        import soundcard as sc
        _init_com_for_thread()
        warning = getattr(sc, "SoundcardRuntimeWarning", None)  # Windows only
        if warning:
            warnings.filterwarnings("ignore", category=warning)

    def _should_reopen(self) -> bool:
        """Checked between blocks: True to pick the input device again."""
        return False

    def _run(self) -> None:
        self._prepare()
        while not self._stop.is_set():
            self._capture(self._get_mic())

    def _capture(self, mic) -> None:
        """Record from `mic` until told to stop or reopen."""
        with mic.recorder(samplerate=self.sample_rate, blocksize=self.block_size) as rec:
            while not self._stop.is_set() and not self._should_reopen():
                data = rec.record(numframes=self.block_size)
                mono = data.mean(axis=1) if data.ndim == 2 else data
                self._put(mono.astype(np.float32))


class LoopbackSource(_SoundcardSource):
    name = "Loopback (default output)"
    loopback = True


class MicSource(_SoundcardSource):
    name = "Microphone (default input)"
    loopback = False


class AlsaInput:
    """One recording device of a sound card, read directly with `arecord`."""

    def __init__(self, card: str, device: int, name: str) -> None:
        self.card = card
        self.id = f"plughw:CARD={card},DEV={device}"
        self.name = name
        self.buffering = 0  # index into ARECORD_BUFFERING

    def recorder(self, samplerate: int, blocksize: int) -> "_AlsaRecorder":
        return _AlsaRecorder(self.id, samplerate, ARECORD_BUFFERING[self.buffering])


class _AlsaRecorder:
    CHANNELS = 2

    def __init__(self, device: str, samplerate: int, buffering: tuple) -> None:
        self._command = [
            "arecord", "-q", "-D", device, "-t", "raw", "-f", "S16_LE",
            "-c", str(self.CHANNELS), "-r", str(samplerate), *buffering]
        self._process: subprocess.Popen | None = None

    def __enter__(self) -> "_AlsaRecorder":
        self._process = subprocess.Popen(
            self._command, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def close(self) -> None:
        """End the recording. Also wakes a thread that is waiting in record()."""
        if self._process and self._process.poll() is None:
            self._process.kill()
            self._process.wait()

    def record(self, numframes: int) -> np.ndarray:
        size = numframes * self.CHANNELS * 2
        data = self._process.stdout.read(size)
        if len(data) < size:  # unplugged, busy, or closed
            self.close()
            message = self._process.stderr.read().decode(errors="replace").strip()
            raise RuntimeError(message.splitlines()[-1] if message else "Input stopped")
        return (np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768.0
                ).reshape(-1, self.CHANNELS)


def parse_arecord_list(text: str) -> list[AlsaInput]:
    """The devices in the output of `arecord -l`, e.g. the line
    "card 2: HLMSC4 [CUBILUX HLMS-C4], device 1: USB Audio [USB Audio #1]"."""
    found = re.findall(r"^card \d+: (\S+) \[(.*?)\], device (\d+): .*\[(.*)\]\s*$", text, re.M)
    return [AlsaInput(card, int(dev), f"{card_name}, input {int(dev) + 1} ({dev_name})")
            for card, card_name, dev, dev_name in found]


def muted_controls(text: str) -> list[str]:
    """Recording controls that are off or at zero, from `amixer scontents`."""
    muted = []
    for block in text.split("Simple mixer control ")[1:]:
        for percent, switch in re.findall(
                r"Capture \d+ \[(\d+)%\](?: \[[^\]]*dB\])?(?: \[(on|off)\])?", block):
            if int(percent) == 0 or switch == "off":
                muted.append(block.splitlines()[0].strip())  # e.g. 'Line',0
                break
    return muted


def unmute_inputs(inputs: list) -> None:
    """Turn up any recording control that is off, on the cards of `inputs`.

    PipeWire uses only one input of a converter and can switch the others
    off when the desktop starts. A muted input records perfect silence.
    """
    if not shutil.which("amixer"):
        return
    env = {**os.environ, "LC_ALL": "C"}
    for card in {mic.card for mic in inputs if isinstance(mic, AlsaInput)}:
        result = subprocess.run(["amixer", "-c", card, "scontents"], timeout=5, env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        for control in muted_controls(result.stdout.decode(errors="replace")):
            print(f"{card}: {control} was muted, turning it on", flush=True)
            for setting in (["100%"], ["cap"]):  # it may have only one of the two
                subprocess.run(["amixer", "-q", "-c", card, "sset", control, "capture", *setting],
                               timeout=5, env=env, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)


def list_inputs() -> list:
    """Every line-in and microphone: straight from ALSA on Linux, else soundcard."""
    if sys.platform.startswith("linux") and shutil.which("arecord"):
        result = subprocess.run(["arecord", "-l"], stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=5,
                                env={**os.environ, "LC_ALL": "C"})
        return parse_arecord_list(result.stdout.decode(errors="replace"))
    import soundcard as sc
    return sc.all_microphones(include_loopback=False)


def save_input(mic: AlsaInput) -> None:
    """Make AutoSource use just this input from now on (see check_inputs.py)."""
    SAVED_INPUT_FILE.write_text(json.dumps({"id": mic.id, "buffering": mic.buffering}))


def saved_input(inputs: list):
    """The input saved by save_input, if it is plugged in, else None."""
    try:
        saved = json.loads(SAVED_INPUT_FILE.read_text())
        for mic in inputs:
            if isinstance(mic, AlsaInput) and mic.id == saved["id"]:
                mic.buffering = int(saved["buffering"]) % len(ARECORD_BUFFERING)
                return mic
    except (OSError, ValueError, KeyError, TypeError):
        pass  # nothing saved, or not readable
    return None


def pick_input(inputs: list):
    """A line-in if one is named that way, else the first input, else None."""
    for mic in inputs:
        if "line" in mic.name.lower():
            return mic
    return inputs[0] if inputs else None


class _InputReader:
    """Records one input on its own thread, for AutoSource."""

    def __init__(self, source: "AutoSource", mic, number: int) -> None:
        self.mic = mic
        self.number = number
        self.level = 0.0            # recent loudness, 0..1
        self.error: str | None = None
        self.last_data = time.monotonic()
        self._source = source
        self._recorder = None
        self._stop = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self) -> None:
        src = self._source
        try:
            _init_com_for_thread()
            self._recorder = self.mic.recorder(samplerate=src.sample_rate,
                                               blocksize=src.block_size)
            with self._recorder as rec:
                while not self._stop.is_set():
                    data = rec.record(numframes=src.block_size)
                    mono = data.mean(axis=1) if data.ndim == 2 else data
                    mono = mono.astype(np.float32)
                    rms = float(np.sqrt(np.mean(mono ** 2)))
                    self.level = max(rms, self.level * LEVEL_DECAY)
                    self.last_data = time.monotonic()
                    src.deliver(self, mono)
        except Exception as exc:
            if not self._stop.is_set() and self.error is None:
                self.error = f"{type(exc).__name__}: {exc}"
                print(f"{self.mic.name}: {self.error}", flush=True)
        self.level = 0.0

    def check(self) -> None:
        """Fail an input that was opened but delivers nothing."""
        if self.error is None and time.monotonic() - self.last_data > NO_DATA_SECONDS:
            self.error = "delivers no audio"
            print(f"{self.mic.name}: {self.error}", flush=True)
            if isinstance(self.mic, AlsaInput):  # ask differently next time
                self.mic.buffering = (self.mic.buffering + 1) % len(ARECORD_BUFFERING)
                if self._source.using_saved:
                    save_input(self.mic)
            self.stop()

    def stop(self) -> None:
        self._stop.set()
        if isinstance(self._recorder, _AlsaRecorder):
            self._recorder.close()
        self.thread.join(timeout=1)


class AutoSource(_SoundcardSource):
    """Line-in / microphone when there is one, otherwise loopback.

    A converter can have several inputs, such as a line-in and a mic
    socket. If check_inputs.py has found the one with the music, only that
    one is used. Otherwise this listens to all of them at once and uses the
    loudest. It keeps checking what is plugged in, so the converter can
    come and go.
    """
    name = "Auto"

    def __init__(self, sample_rate: int = SAMPLE_RATE, block_size: int = BLOCK_SIZE):
        super().__init__(sample_rate, block_size)
        self._readers: list[_InputReader] = []
        self._active: _InputReader | None = None
        self._lock = threading.Lock()
        self._next_check = 0.0
        self.using_saved = False    # only the input found by check_inputs.py

    def deliver(self, reader: _InputReader, block: np.ndarray) -> None:
        """Called by every reader with every block; passes on the active one's."""
        with self._lock:
            active = self._active
            if (active is not reader and reader.level > INPUT_SILENT_RMS
                    and (active is None or reader.level > INPUT_LOUDER * active.level)):
                self._activate(reader)
            if self._active is reader:
                self._put(block)

    def _activate(self, reader: _InputReader) -> None:
        self._active = reader
        self.name = f"Line-in: {reader.mic.name}"

    def input_levels(self) -> list[tuple[int, float | None, bool]]:
        """(number, level 0..1 or None if it failed, in use) for each input."""
        active = self._active
        return [(r.number, None if r.error else r.level, r is active) for r in self._readers]

    def _run(self) -> None:
        while not self._stop.is_set():
            inputs = list_inputs()
            if inputs:
                self._run_inputs(inputs)
            else:
                self._next_check = time.monotonic() + INPUT_CHECK_SECONDS
                self._prepare()
                self._capture(self._get_loopback())

    def _should_reopen(self) -> bool:
        """While on loopback: has an input been plugged in?"""
        if time.monotonic() < self._next_check:
            return False
        self._next_check = time.monotonic() + INPUT_CHECK_SECONDS
        return bool(list_inputs())

    def _run_inputs(self, inputs: list) -> None:
        """Listen to `inputs` until what is plugged in changes."""
        unmute_inputs(inputs)
        saved = saved_input(inputs)
        self.using_saved = saved is not None
        first = saved or pick_input(inputs)
        with self._lock:
            self._readers = [_InputReader(self, mic, n) for n, mic in enumerate(inputs, 1)
                             if saved in (None, mic)]
            self._activate(next(r for r in self._readers if r.mic is first))
        try:
            while not self._stop.wait(INPUT_CHECK_SECONDS):
                if [m.id for m in list_inputs()] != [m.id for m in inputs]:
                    return
                unmute_inputs(inputs)
                for r in self._readers:
                    r.check()
                broken = [r.error for r in self._readers if r.error]
                if len(broken) == len(self._readers):
                    raise RuntimeError(broken[0])
                with self._lock:
                    if self._active.error:  # carry on with one that works
                        self._activate(next(r for r in self._readers if not r.error))
                    # Try failed ones again: they may only have been busy.
                    self._readers = [_InputReader(self, r.mic, r.number) if r.error else r
                                     for r in self._readers]
        finally:
            readers, self._readers, self._active = self._readers, [], None
            for r in readers:
                r.stop()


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
