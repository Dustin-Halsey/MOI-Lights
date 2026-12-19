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
