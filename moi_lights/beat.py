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
- BeatTracker then turns those raw onsets into a steady beat: once the
  onsets agree with the BPM it "locks", predicts each next beat from the
  tempo, nudges its phase towards onsets that land near a predicted beat,
  fills in beats the detector missed, and ignores onsets in between.
  Repeated misses, silence or a clear tempo change drop the lock, and it
  re-locks on the new song within a few beats.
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
MIN_BEAT_INTERVAL = 0.12   # seconds between raw onsets (the tracker filters extras)
THRESHOLD_SECONDS = 1.5    # history used for the adaptive threshold
BPM_SECONDS = 8.0          # history used for tempo estimation
BPM_MIN, BPM_MAX = 70.0, 180.0
SPECTRUM_BARS = 32
SILENCE_RMS = 0.003        # below this the input counts as silent

# Beat tracker tuning
TRACK_MIN_CONF = 0.15      # BPM confidence needed before locking
LOCK_STREAK = 3            # onsets on a common tempo grid needed to lock
LOCK_WINDOW = 0.08         # onset spacing must match the BPM this closely to lock
HIT_WINDOW = 0.18          # onset within this fraction of a beat = a hit
PHASE_GAIN = 0.35          # how strongly a hit pulls the predicted phase
PERIOD_GAIN = 0.10         # how strongly a hit adjusts the period
MAX_STRAYS = 3             # off-grid onsets in a row (new song?) before unlocking
MAX_MISSES = 6             # predicted beats with no onset before unlocking
HIT_HISTORY = 8            # recent predicted beats used for the hit rate
MIN_HIT_RATE = 0.375       # fewer hits than this (song changed?) = unlock
TEMPO_CHANGE = 0.06        # BPM estimate differing by this much = new tempo
TEMPO_CHANGE_BEATS = 4     # ...for this many beats in a row
SILENCE_UNLOCK = 1.5       # seconds of silence before unlocking


@dataclass
class AudioFrame:
    time: float                    # seconds since detector start
    rms: float                     # overall level, 0..1
    bands: dict[str, float]        # band energy, roughly 0..1 (auto-gained)
    spectrum: np.ndarray           # SPECTRUM_BARS log-spaced bars, 0..1
    waveform: np.ndarray           # the raw block
    flux: float                    # kick onset strength (this block)
    threshold: float               # adaptive threshold it was compared with
    beat: bool                     # True on the block of a (tracked) beat
    bpm: float                     # tempo estimate, 0 if unknown
    bpm_confidence: float          # 0..1
    beat_count: int = 0
    locked: bool = False           # tracker is predicting beats
    onset: bool = False            # raw detector hit, before tracking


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
        # Bar i averages bins _bar_edges[i] up to _bar_edges[i + 1].
        self._bar_edges = np.searchsorted(freqs, edges)
        self._bar_sizes = np.maximum(np.diff(self._bar_edges), 1)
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
        self.tracker = BeatTracker(block_seconds=1.0 / self.fps)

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

        onset = False
        above = flux > threshold
        if above and not self._above and t - self._last_beat_t >= MIN_BEAT_INTERVAL:
            onset = True
            self._last_beat_t = t
        self._above = above

        if self._blocks % max(1, int(self.fps / 4)) == 0:  # ~4x per second
            self._estimate_bpm()

        rms = float(np.sqrt(np.mean(block ** 2)))
        beat = self.tracker.update(t, onset, self._bpm, self._bpm_conf,
                                   silent=rms < SILENCE_RMS)
        if beat:
            self._beat_count += 1

        power = mag ** 2
        bands = {k: self._band_gain[k](float(np.sqrt(power[m].sum())))
                 for k, m in self._bands.items()}
        # Differences of a running sum: much faster than 32 separate means.
        total = np.concatenate([[0.0], np.cumsum(logmag, dtype=np.float64)])
        bars = (np.diff(total[self._bar_edges]) / self._bar_sizes).astype(np.float32)
        self._spec_gain(float(bars.max()))
        bars = bars / self._spec_gain.peak

        return AudioFrame(
            time=t,
            rms=rms,
            bands=bands,
            spectrum=np.clip(bars, 0.0, 1.0),
            waveform=block,
            flux=flux,
            threshold=threshold,
            beat=beat,
            onset=onset,
            bpm=self._bpm,
            bpm_confidence=self._bpm_conf,
            beat_count=self._beat_count,
            locked=self.tracker.locked,
        )

    def _estimate_bpm(self) -> None:
        if len(self._bpm_hist) < self._bpm_hist.maxlen // 2:
            return
        # sqrt compresses loud one-off hits so the regular pulse dominates.
        x = np.sqrt(np.fromiter(self._bpm_hist, dtype=np.float64))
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
        # Comb: a true beat period also correlates at twice the lag.
        lags2 = np.minimum(2 * lags, ac.size - 1)
        scores = (ac[lo:hi] + 0.5 * ac[lags2]) * weight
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


class BeatTracker:
    """Phase-locked beat prediction on top of raw onsets.

    Searching: raw onsets pass straight through as beats. When an onset
    has earlier onsets one and two BPM periods before it, it locks.
    Locked: beats are emitted at predicted times (last beat + period).
    Onsets near a predicted beat correct the phase and period; onsets
    elsewhere are ignored; predicted beats with no onset are still
    emitted (the flywheel), up to MAX_MISSES in a row.
    """

    def __init__(self, block_seconds: float) -> None:
        self.block = block_seconds
        self.locked = False
        self.period = 0.0
        self.next_beat = 0.0
        self.last_beat = -1e9
        self._hit_last = False     # an onset matched the last emitted beat
        self._hit_next = False     # an onset matched the upcoming beat early
        self._misses = 0
        self._hits: deque[bool] = deque(maxlen=HIT_HISTORY)
        self._streak = 0
        self._strays = 0
        self._recent: deque[float] = deque()
        self._last_onset = None
        self._tempo_disagree = 0
        self._silent_since = None

    def _unlock(self) -> None:
        self.locked = False
        self._streak = 0
        self._misses = 0
        self._strays = 0
        self._hits.clear()
        self._tempo_disagree = 0

    def update(self, t: float, onset: bool, bpm: float, conf: float,
               silent: bool = False) -> bool:
        est = 60.0 / bpm if bpm > 0 and conf >= TRACK_MIN_CONF else 0.0

        # Silence (song gap / paused): stop predicting after a while.
        if silent:
            if self._silent_since is None:
                self._silent_since = t
            if self.locked and t - self._silent_since > SILENCE_UNLOCK:
                self._unlock()
        else:
            self._silent_since = None

        if not self.locked:
            return self._search(t, onset, est)
        return self._track(t, onset, est)

    def _search(self, t: float, onset: bool, est: float) -> bool:
        if not onset:
            return False
        self._recent.append(t)
        while self._recent and self._recent[0] < t - 4.0:
            self._recent.popleft()
        if est:
            # Lock when earlier onsets sit on the same grid: one near each
            # of t - T, t - 2T, ... (extra off-beat onsets don't matter).
            tol = LOCK_WINDOW * est
            on_grid = all(any(abs(t - k * est - r) < tol for r in self._recent)
                          for k in range(1, LOCK_STREAK))
            if on_grid:
                self.locked = True
                self.period = est
                self.next_beat = t + est
                self._hit_last, self._hit_next = True, False
                self._misses = 0
                self._hits.clear()
        self._last_onset = t
        self.last_beat = t
        return True

    def _track(self, t: float, onset: bool, est: float) -> bool:
        T = self.period
        if onset:
            self._last_onset = t
            since = (t - self.last_beat) / T
            if since < HIT_WINDOW and not self._hit_last:
                # Late hit on the beat we already emitted.
                err = t - self.last_beat
                self.next_beat += PHASE_GAIN * err
                self.period += PERIOD_GAIN * err
                self._hit_last = True
            elif since > 1 - HIT_WINDOW and not self._hit_next:
                # Early hit on the upcoming beat.
                err = t - self.next_beat
                self.next_beat += PHASE_GAIN * err
                self.period += PERIOD_GAIN * err
                self._hit_next = True
            else:
                # Off-beat onset: ignored, but many in a row means the
                # music no longer fits our grid.
                self._strays += 1
                if self._strays >= MAX_STRAYS:
                    self._unlock()
                    return self._search(t, onset, est)
            if self._hit_last or self._hit_next:
                self._strays = 0

        if t + self.block / 2 < self.next_beat:
            return False

        # Emit the predicted beat.
        self._misses = 0 if self._hit_last else self._misses + 1
        self._hits.append(self._hit_last)
        self.last_beat = self.next_beat
        self._hit_last, self._hit_next = self._hit_next, False
        if est:
            # Follow slow tempo drift; detect real tempo changes, but
            # ignore the estimate flipping to double/half time.
            rel = est / self.period
            octave = min(abs(rel - 2.0), abs(rel - 0.5)) < TEMPO_CHANGE
            if abs(rel - 1.0) < TEMPO_CHANGE:
                self.period += 0.1 * (est - self.period)
                self._tempo_disagree = 0
            elif not octave:
                self._tempo_disagree += 1
        self.next_beat = self.last_beat + self.period
        poor = (len(self._hits) == HIT_HISTORY
                and sum(self._hits) < MIN_HIT_RATE * HIT_HISTORY)
        if (self._misses >= MAX_MISSES or poor
                or self._tempo_disagree >= TEMPO_CHANGE_BEATS):
            self._unlock()
        return True
