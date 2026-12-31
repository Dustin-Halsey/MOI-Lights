import numpy as np

from moi_lights.beat import AudioFrame
from moi_lights.dmx import Universe
from moi_lights.show import EFFECTS, FADE_PERIOD, HOUSE_FADE_IN, SOLID_BEATS, LightShow


def frame(bass=0.5, rms=0.1):
    return AudioFrame(time=0, rms=rms, bands={"bass": bass, "mid": 0, "high": 0},
                      spectrum=np.zeros(32), waveform=np.zeros(8), flux=0,
                      threshold=1, beat=False, bpm=0, bpm_confidence=0)


def playing_show(u):
    """A show that has heard music long enough to leave idle white."""
    show = LightShow(u)
    for _ in range(40):
        show.update(frame(), False, 0.03)
    return show


def test_beat_flashes_all_seven_addresses():
    u = Universe()
    show = playing_show(u)
    show.update(frame(), beat=True, dt=0.03)
    for addr in (1, 17, 33, 49, 65, 81, 97):
        assert u.get(addr) > 240          # dimmer up
        assert u.get(addr + 5) == 0       # manual mode
    assert u.get(113) == 0                # nothing beyond the 7 addresses


def test_flash_decays_between_beats():
    u = Universe()
    show = playing_show(u)
    show.update(frame(), True, 0.03)
    first = u.get(1)
    for _ in range(20):
        show.update(frame(), False, 0.03)
    assert u.get(1) < first * 0.3


def test_chase_moves_one_fixture_per_beat():
    u = Universe()
    show = playing_show(u)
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


def run_for(show, seconds, f, dt=0.03):
    for _ in range(int(seconds / dt)):
        show.update(f, False, dt)


def is_full_white(u):
    return all(u.get(a) == 255 and u.get(a + 1) == 255 and u.get(a + 2) == 255
               and u.get(a + 3) == 255 and u.get(a + 4) == 0
               for a in (1, 17, 33, 49, 65, 81, 97))


def test_starts_white_before_any_music():
    u = Universe()
    show = LightShow(u)
    show.update(None, False, 0.03)
    assert is_full_white(u)


def test_silence_fades_to_full_white_and_holds():
    u = Universe()
    show = playing_show(u)
    assert not is_full_white(u)
    run_for(show, 2.5, frame(rms=0.0))      # still within the delay
    assert not show.idle and not is_full_white(u)
    run_for(show, 1.5, frame(rms=0.0))      # fading up
    mid = u.get(1)
    assert 0 < mid < 255
    run_for(show, 3.0, None)                # no audio at all
    assert is_full_white(u)
    run_for(show, 30.0, None)
    assert is_full_white(u)


def test_music_returning_fades_back_to_effect():
    u = Universe()
    show = LightShow(u)
    run_for(show, 1.0, None)
    assert is_full_white(u)
    run_for(show, 0.6, frame())
    assert not show.idle and not is_full_white(u)


def test_solid_changes_all_lights_together_every_few_beats():
    u = Universe()
    show = playing_show(u)
    show.effect = "Solid"
    show.update(frame(), False, 0.03)
    last = tuple(u.get(1 + ch) for ch in range(7))
    for beat in range(1, 41):
        show.update(frame(), True, 0.03)
        looks = {tuple(u.get(a + ch) for ch in range(7))
                 for a in (1, 17, 33, 49, 65, 81, 97)}
        assert len(looks) == 1                # every light identical
        look = looks.pop()
        assert look[0] == 255
        assert (look != last) == (beat % SOLID_BEATS == 0)
        run_for(show, 0.5, frame(bass=0.1))   # holds steady between beats
        assert tuple(u.get(1 + ch) for ch in range(7)) == look
        last = look


def test_fade_drifts_through_every_colour_with_or_without_music():
    quiet_looks = []
    smooth = 6 * 255 * 0.03 / FADE_PERIOD + 1   # largest even step per update
    for f, beats in ((None, False), (frame(1.0), True)):
        u = Universe()
        show = LightShow(u)               # starts in idle white
        show.effect = "Fade"
        run_for(show, 0.6, f)             # white gives way to colour
        looks = []
        for i in range(int(FADE_PERIOD / 0.03)):
            show.update(f, beats and i % 16 == 0, 0.03)
            fixtures = {tuple(u.get(a + ch) for ch in range(5))
                        for a in (1, 17, 33, 49, 65, 81, 97)}
            assert len(fixtures) == 1     # every light identical
            looks.append(fixtures.pop())
        assert all(look[0] == 255 and look[4] == 0 for look in looks)
        assert all(min(look[1:4]) == 0 for look in looks)          # never white
        assert max(abs(a - b) for x, y in zip(looks, looks[1:])
                   for a, b in zip(x, y)) <= smooth                # no jumps
        for ch in (1, 2, 3):              # reaches pure red, green and blue
            assert any(look[ch] == 255 and sum(look[1:4]) <= 260 for look in looks)
        quiet_looks.append(looks)
    assert quiet_looks[0] == quiet_looks[1]   # the music makes no difference


def test_fade_follows_brightness():
    u = Universe()
    show = playing_show(u)
    show.effect = "Fade"
    show.brightness = 0.5
    show.update(None, False, 0.03)
    assert u.get(1) == 128


def test_house_lights_cut_straight_back_to_fade_without_music():
    u = Universe()
    show = LightShow(u)
    show.effect = "Fade"
    show.set_house_lights(True)
    run_for(show, HOUSE_FADE_IN + 0.1, None)
    assert is_full_white(u)
    show.set_house_lights(False)
    show.update(None, False, 0.03)
    assert not show.house_waiting
    assert min(u.get(1 + ch) for ch in (1, 2, 3)) == 0


def test_leaving_fade_without_music_returns_to_idle_white():
    u = Universe()
    show = LightShow(u)
    show.effect = "Fade"
    run_for(show, 5.0, None)
    show.effect = "Pulse"
    run_for(show, 3.2, None)
    assert is_full_white(u)


def test_house_lights_fade_to_white_and_hold_through_beats():
    u = Universe()
    show = playing_show(u)
    show.effect = "Solid"
    show.update(frame(), False, 0.03)
    before = u.get(1 + 3)                 # blue, off in the first Solid colour
    show.set_house_lights(True)
    run_for(show, HOUSE_FADE_IN / 2, frame())
    assert before < u.get(1 + 3) < 255    # part way, not a jump
    run_for(show, HOUSE_FADE_IN, frame())
    assert is_full_white(u)
    for _ in range(8):
        show.update(frame(1.0), True, 0.03)
        assert is_full_white(u)


def test_house_lights_off_cuts_to_every_effect_on_the_next_beat():
    for effect in EFFECTS:
        if effect == "Fade":              # doesn't wait for a beat, see below
            continue
        u = Universe()
        show = playing_show(u)
        show.effect = effect
        show.toggle_house_lights()
        run_for(show, HOUSE_FADE_IN + 0.1, frame())
        show.toggle_house_lights()
        run_for(show, 1.0, frame())
        assert is_full_white(u) and show.house_waiting
        show.update(frame(), True, 0.03)  # the beat: no fade at all
        assert not show.house_waiting
        for a in (1, 17, 33, 49, 65, 81, 97):
            assert min(u.get(a + ch) for ch in (1, 2, 3)) == 0  # pure colour


def test_house_lights_back_on_before_the_beat_stay_white():
    u = Universe()
    show = playing_show(u)
    show.set_house_lights(True)
    run_for(show, HOUSE_FADE_IN + 0.1, frame())
    show.set_house_lights(False)
    show.update(frame(), False, 0.03)
    show.set_house_lights(True)
    show.update(frame(), True, 0.03)
    assert is_full_white(u)


def test_house_lights_off_without_music_leaves_idle_white():
    u = Universe()
    show = playing_show(u)
    show.set_house_lights(True)
    run_for(show, HOUSE_FADE_IN + 0.1, frame())
    show.set_house_lights(False)
    for _ in range(300):                  # music stops before any beat
        show.update(None, False, 0.03)
        assert is_full_white(u)
    assert not show.house_waiting
    run_for(show, 0.6, frame())           # music returns: usual idle fade
    assert not is_full_white(u)


def test_brightness_is_global():
    def dimmers(u):
        return {u.get(a) for a in (1, 17, 33, 49, 65, 81, 97)}

    for effect in EFFECTS:                    # every effect, at its brightest
        u = Universe()
        show = playing_show(u)
        show.effect = effect
        show.brightness = 0.5
        show.update(frame(), True, 0.03)
        assert max(dimmers(u)) == round(255 * 0.5)
        show.brightness = 0.0
        show.update(frame(), True, 0.03)
        assert dimmers(u) == {0}

    u = Universe()
    show = playing_show(u)
    show.set_house_lights(True)
    run_for(show, HOUSE_FADE_IN + 0.1, frame())
    for brightness in (0.5, 0.2, 1.0, 0.5):   # house lights, at once
        show.brightness = brightness
        show.update(frame(), True, 0.03)
        assert dimmers(u) == {round(255 * brightness)}
        assert u.get(2) == u.get(3) == u.get(4) == 255
    run_for(show, 10.0, None)                 # music stops, then house lights off:
    show.set_house_lights(False)              # no jump on the way to idle white
    for _ in range(100):
        show.update(None, False, 0.03)
        assert dimmers(u) == {round(255 * 0.5)}
    assert show.idle and not show.house_waiting
    show.brightness = 0.2                     # idle white
    show.update(None, False, 0.03)
    assert dimmers(u) == {round(255 * 0.2)}
