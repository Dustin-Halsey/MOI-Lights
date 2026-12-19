"""Real-time audio analysis: levels, frequency bands, onsets, beats, BPM.

Feed mono float blocks (values -1..1) to BeatDetector.process(). Each call
returns an AudioFrame describing the latest block. Pure numpy, no audio
or GUI dependencies, so it is easy to test and will run on the Pi.

How beats are found
- Each block is FFT'd (with the previous block for a 2x-size window).
- "Kick flux" is how much the low end (KICK_LO..KICK_HI Hz) got louder
  since the last block, the classic spectral-flux onset measure.
- A beat fires when kick flux rises above an adaptive threshold
  (recent mean + sensitivity * recent std dev, and at least
  MIN_FLUX_RATIO * recent mean), at most once per
  MIN_BEAT_INTERVAL seconds.
- BPM comes from autocorrelating the recent kick-flux history.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field

import numpy as np

BANDS = {
    "bass": (30.0, 150.0),
    "mid": (150.0, 2000.0),
    "high": (2000.0, 12000.0),
}
KICK_LO, KICK_HI = 30.0, 150.0
MIN_FLUX_RATIO = 3.0       # flux must be this many times its recent mean
MIN_BEAT_INTERVAL = 0.28   # seconds; caps detection at ~214 BPM
THRESHOLD_SECONDS = 1.5    # history used for the adaptive threshold
BPM_SECONDS = 8.0          # history used for tempo estimation
BPM_MIN, BPM_MAX = 70.0, 180.0
SPECTRUM_BARS = 32


@dataclass
class AudioFrame:
    time: float                    # seconds since detector start
    rms: float                     # overall level, 0..1
    bands: dict[str, float]        # band energy, roughly 0..1 (auto-gained)
    spectrum: np.ndarray           # SPECTRUM_BARS log-spaced bars, 0..1
    waveform: np.ndarray           # the raw block
    flux: float                    # kick onset strength (this block)
    threshold: float               # adaptive threshold it was compared with
    beat: bool                     # True on the block a beat was detected
    bpm: float                     # tempo estimate, 0 if unknown
    bpm_confidence: float          # 0..1
    beat_count: int = 0


@dataclass
class _AutoGain:
    """Tracks a slowly decaying peak so values can be shown as 0..1."""
    decay: float
    peak: float = 1e-6

    def __call__(self, x: float) -> float:
        self.peak = max(x, self.peak * self.decay, 1e-6)
        return x / self.peak


class BeatDetector:
    def __init__(self, sample_rate: int, block_size: int,
                 sensitivity: float = 1.5) -> None:
        self.sr = sample_rate
        self.block = block_size
        self.sensitivity = sensitivity
        self.fps = sample_rate / block_size

        n = block_size * 2
        self._window = np.hanning(n).astype(np.float32)
        self._prev_block = np.zeros(block_size, dtype=np.float32)
        freqs = np.fft.rfftfreq(n, 1.0 / sample_rate)
        self._kick = (freqs >= KICK_LO) & (freqs <= KICK_HI)
        self._bands = {k: (freqs >= lo) & (freqs < hi)
                       for k, (lo, hi) in BANDS.items()}
        edges = np.geomspace(40.0, min(16000.0, sample_rate / 2), SPECTRUM_BARS + 1)
        self._bar_bins = [np.where((freqs >= edges[i]) & (freqs < edges[i + 1]))[0]
                          for i in range(SPECTRUM_BARS)]
        self._prev_mag: np.ndarray | None = None

        self._flux_hist: deque[float] = deque(maxlen=max(4, int(THRESHOLD_SECONDS * self.fps)))
        self._bpm_hist: deque[float] = deque(maxlen=int(BPM_SECONDS * self.fps))
        self._band_gain = {k: _AutoGain(decay=0.999) for k in BANDS}
        self._spec_gain = _AutoGain(decay=0.999)
        self._blocks = 0
        self._last_beat_t = -1e9
        self._above = False
        self._beat_count = 0
        self._bpm = 0.0
        self._bpm_conf = 0.0

    def process(self, block: np.ndarray) -> AudioFrame:
        block = np.asarray(block, dtype=np.float32).reshape(-1)
        if block.size != self.block:
            block = np.resize(block, self.block)
        t = self._blocks / self.fps
        self._blocks += 1

        frame = np.concatenate([self._prev_block, block]) * self._window
        self._prev_block = block
        mag = np.abs(np.fft.rfft(frame)) / self.block
        logmag = np.log1p(100.0 * mag)

        if self._prev_mag is None:
            flux = 0.0
        else:
            diff = logmag[self._kick] - self._prev_mag[self._kick]
            flux = float(np.sum(np.maximum(diff, 0.0)))
        self._prev_mag = logmag

        # Adaptive threshold from recent history (excluding this block).
        if len(self._flux_hist) >= 4:
            hist = np.fromiter(self._flux_hist, dtype=np.float32)
            mean = float(hist.mean())
            # Must stand out statistically AND be clearly louder than
            # average, so steady noise doesn't trigger beats.
            threshold = max(mean + self.sensitivity * float(hist.std()),
                            mean * MIN_FLUX_RATIO)
        else:
            threshold = float("inf")
        threshold = max(threshold, 0.05)  # ignore near-silence
        self._flux_hist.append(flux)
        self._bpm_hist.append(flux)

        beat = False
        above = flux > threshold
        if above and not self._above and t - self._last_beat_t >= MIN_BEAT_INTERVAL:
            beat = True
            self._last_beat_t = t
            self._beat_count += 1
        self._above = above

        if self._blocks % max(1, int(self.fps / 4)) == 0:  # ~4x per second
            self._estimate_bpm()

        power = mag ** 2
        bands = {k: self._band_gain[k](float(np.sqrt(power[m].sum())))
                 for k, m in self._bands.items()}
        bars = np.array([logmag[b].mean() if b.size else 0.0
                         for b in self._bar_bins], dtype=np.float32)
        self._spec_gain(float(bars.max()))
        bars = bars / self._spec_gain.peak

        return AudioFrame(
            time=t,
            rms=float(np.sqrt(np.mean(block ** 2))),
            bands=bands,
            spectrum=np.clip(bars, 0.0, 1.0),
            waveform=block,
            flux=flux,
            threshold=threshold,
            beat=beat,
            bpm=self._bpm,
            bpm_confidence=self._bpm_conf,
            beat_count=self._beat_count,
        )

    def _estimate_bpm(self) -> None:
        if len(self._bpm_hist) < self._bpm_hist.maxlen // 2:
            return
        x = np.fromiter(self._bpm_hist, dtype=np.float64)
        x = x - x.mean()
        energy = float(np.dot(x, x))
        if energy <= 1e-9:
            self._bpm_conf = 0.0
            return
        ac = np.correlate(x, x, mode="full")[x.size - 1:] / energy
        lo = int(self.fps * 60.0 / BPM_MAX)
        hi = min(int(self.fps * 60.0 / BPM_MIN) + 1, ac.size - 1)
        if hi <= lo + 1:
            return
        lags = np.arange(lo, hi)
        bpms = 60.0 * self.fps / lags
        # Gentle preference for typical dance tempos to avoid half/double errors.
        weight = np.exp(-0.5 * (np.log2(bpms / 125.0) / 0.6) ** 2)
        scores = ac[lo:hi] * weight
        i = int(np.argmax(scores))
        # Parabolic interpolation for sub-block lag precision.
        lag = float(lags[i])
        if 0 < i < len(scores) - 1:
            a, b, c = scores[i - 1], scores[i], scores[i + 1]
            denom = a - 2 * b + c
            if denom != 0:
                lag += 0.5 * (a - c) / denom
        self._bpm = 60.0 * self.fps / lag
        self._bpm_conf = float(np.clip(ac[lags[i]], 0.0, 1.0))
