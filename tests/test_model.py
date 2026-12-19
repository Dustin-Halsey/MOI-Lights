from moi_lights.dmx import Universe, build_fixtures
from moi_lights.fixture_model import mode_name, output_colour, strobe_hz


def test_addresses():
    fx = build_fixtures()
    assert len(fx) == 14
    assert [f.address for f in fx[:7]] == [1, 17, 33, 49, 65, 81, 97]
    # Row 2 is linked to row 1: same addresses.
    assert [f.address for f in fx[7:]] == [f.address for f in fx[:7]]
    assert fx[7].row == 1 and fx[7].column == 0


def test_universe_writes_right_channels():
    u = Universe()
    f = build_fixtures()[1]
    u.set_fixture_channel(f, 1, 200)
    assert u.get(18) == 200
    assert u.fixture_values(f)[1] == 200


def test_manual_colour_and_dimmer():
    assert output_colour([255, 255, 0, 0, 0, 0, 0], 0.0) == (255, 0, 0)
    assert output_colour([0, 255, 255, 255, 0, 0, 0], 0.0) == (0, 0, 0)
    assert output_colour([128, 255, 0, 0, 0, 0, 0], 0.0)[0] == 128


def test_strobe():
    assert strobe_hz(7) == 0.0
    assert strobe_hz(8) == 1.0
    assert strobe_hz(255) == 20.0
    v = [255, 255, 255, 255, 8, 0, 0]  # 1 Hz, 25% duty
    assert output_colour(v, 0.1) == (255, 255, 255)
    assert output_colour(v, 0.5) == (0, 0, 0)


def test_mode_ranges():
    assert mode_name(10) == "Manual"
    assert mode_name(11) == "Colour select"
    assert mode_name(110) == "Colour shade"
    assert mode_name(111) == "Colour pulse"
    assert mode_name(210) == "Colour transition"
    assert mode_name(211).startswith("Sound")


def test_colour_select_uses_ch7():
    assert output_colour([255, 0, 0, 0, 0, 30, 0], 0) == (255, 0, 0)
    assert output_colour([255, 0, 0, 0, 0, 30, 255], 0) == (255, 255, 255)
