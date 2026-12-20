import numpy as np

from moi_lights.beat import AudioFrame
from moi_lights.dmx import Universe
from moi_lights.show import EFFECTS, LightShow


def frame(bass=0.5):
    return AudioFrame(time=0, rms=0.1, bands={"bass": bass, "mid": 0, "high": 0},
                      spectrum=np.zeros(32), waveform=np.zeros(8), flux=0,
                      threshold=1, beat=False, bpm=0, bpm_confidence=0)


def test_beat_flashes_all_seven_addresses():
    u = Universe()
    show = LightShow(u)
    show.update(frame(), beat=True, dt=0.03)
    for addr in (1, 17, 33, 49, 65, 81, 97):
        assert u.get(addr) > 240          # dimmer up
        assert u.get(addr + 5) == 0       # manual mode
    assert u.get(113) == 0                # nothing beyond the 7 addresses


def test_flash_decays_between_beats():
    u = Universe()
    show = LightShow(u)
    show.update(frame(), True, 0.03)
    first = u.get(1)
    for _ in range(20):
        show.update(frame(), False, 0.03)
    assert u.get(1) < first * 0.3


def test_chase_moves_one_fixture_per_beat():
    u = Universe()
    show = LightShow(u)
    show.effect = "Chase"
    show.update(frame(), True, 0.03)
    assert u.get(1) > 240 and u.get(17) < 40
    show.update(frame(), True, 0.03)
    assert u.get(17) > 240


def test_all_effects_and_no_audio_run():
    for e in EFFECTS:
        u = Universe()
        show = LightShow(u)
        show.effect = e
        show.update(frame(1.0), True, 0.03)
        show.update(None, False, 0.03)
