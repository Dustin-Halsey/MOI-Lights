import numpy as np
import pytest

from moi_lights.audio import BLOCK_SIZE, SAMPLE_RATE, demo_signal
from moi_lights.beat import BeatDetector


def run(signal, sensitivity=1.5):
    det = BeatDetector(SAMPLE_RATE, BLOCK_SIZE, sensitivity)
    frames = [det.process(signal[i:i + BLOCK_SIZE])
              for i in range(0, len(signal) - BLOCK_SIZE, BLOCK_SIZE)]
    return frames


@pytest.mark.parametrize("bpm", [100.0, 128.0, 140.0, 174.0])
def test_bpm_and_beats_on_synthetic_loop(bpm):
    seconds = 20.0
    frames = run(demo_signal(seconds, bpm=bpm))
    assert abs(frames[-1].bpm - bpm) < 2.0, frames[-1].bpm
    beats = [f.time for f in frames if f.beat]
    expected = seconds * bpm / 60.0
    # Allow a couple of beats for warm-up.
    assert expected - 3 <= len(beats) <= expected + 1, (len(beats), expected)
    gaps = np.diff(beats[2:])
    assert np.allclose(gaps, 60.0 / bpm, atol=0.03)


def test_silence_gives_no_beats():
    frames = run(np.zeros(SAMPLE_RATE * 5, dtype=np.float32))
    assert not any(f.beat for f in frames)
    assert frames[-1].rms == 0.0


def test_noise_gives_few_beats():
    rng = np.random.default_rng(1)
    noise = (0.1 * rng.standard_normal(SAMPLE_RATE * 10)).astype(np.float32)
    frames = run(noise)
    assert sum(f.beat for f in frames) < 10


def test_bands_respond_to_frequency():
    t = np.arange(SAMPLE_RATE * 2) / SAMPLE_RATE
    low = (0.5 * np.sin(2 * np.pi * 80 * t)).astype(np.float32)
    f = run(low)[-1]
    assert f.bands["bass"] > 0.9 and f.bands["high"] < 0.2


def _messy(seconds, bpm, seed=0, drop=0.2, extra=0.4):
    """Kicks with some missing and some extra off-beat low hits."""
    rng = np.random.default_rng(seed)
    n = int(seconds * SAMPLE_RATE)
    out = (0.02 * rng.standard_normal(n)).astype(np.float32)
    kt = np.arange(int(0.25 * SAMPLE_RATE)) / SAMPLE_RATE
    kick = np.sin(2 * np.pi * np.cumsum(50 + 100 * np.exp(-kt * 30)) / SAMPLE_RATE) * np.exp(-kt * 12)
    period = 60.0 / bpm
    b = 0.0
    while b < seconds:
        hits = []
        if rng.random() > drop:
            hits.append((b, 0.8))
        if rng.random() < extra:
            hits.append((b + rng.uniform(0.3, 0.7) * period, 0.5))
        for when, amp in hits:
            i = int(when * SAMPLE_RATE)
            seg = kick[: max(0, min(len(kick), n - i))]
            out[i:i + len(seg)] += amp * seg
        b += period
    return out


def _on_grid(times, bpm, offset=0.0, tol=0.12):
    period = 60.0 / bpm
    ph = ((np.asarray(times) - offset) / period) % 1.0
    return np.minimum(ph, 1 - ph) < tol


@pytest.mark.parametrize("seed", [0, 1, 2])
def test_tracker_fills_missing_and_ignores_extra_onsets(seed):
    frames = run(_messy(20.0, 124.0, seed))
    late = [f for f in frames if f.time >= 8.0]
    beats = [f.time for f in late if f.beat]
    expected = 12.0 * 124.0 / 60.0
    assert all(f.locked for f in late[-50:])
    assert abs(len(beats) - expected) <= 1, (len(beats), expected)
    assert _on_grid(beats, 124.0).all()


def test_tracker_relocks_after_tempo_change():
    sig = np.concatenate([demo_signal(15.0, bpm=120.0), demo_signal(20.0, bpm=140.0)])
    frames = run(sig)
    late = [f.time for f in frames if f.beat and f.time >= 27.0]
    assert frames[-1].locked
    assert np.allclose(np.diff(late), 60.0 / 140.0, atol=0.03)


def test_tracker_stops_predicting_in_silence():
    sig = np.concatenate([demo_signal(12.0, bpm=128.0),
                          np.zeros(SAMPLE_RATE * 5, dtype=np.float32)])
    frames = run(sig)
    assert not frames[-1].locked
    assert not any(f.beat for f in frames if f.time > 14.5)
