from __future__ import annotations

import sys
import time
from types import SimpleNamespace

import numpy as np

from moi_lights import audio


def _mic(id_):
    return SimpleNamespace(id=id_, name=id_)


ARECORD_LIST = """**** List of CAPTURE Hardware Devices ****
card 2: HLMSC4 [CUBILUX HLMS-C4], device 0: USB Audio [USB Audio]
  Subdevices: 1/1
  Subdevice #0: subdevice #0
card 2: HLMSC4 [CUBILUX HLMS-C4], device 1: USB Audio [USB Audio #1]
  Subdevices: 1/1
"""


def test_parse_arecord_list():
    first, second = audio.parse_arecord_list(ARECORD_LIST)
    assert first.id == "plughw:CARD=HLMSC4,DEV=0"
    assert second.id == "plughw:CARD=HLMSC4,DEV=1"
    assert second.name == "CUBILUX HLMS-C4, input 2 (USB Audio #1)"
    assert audio.parse_arecord_list("") == []


SCONTENTS = """Simple mixer control 'PCM',0
  Capabilities: pvolume pswitch
  Front Left: Playback 87 [0%] [-65.00dB] [off]
Simple mixer control 'Line',0
  Capabilities: cvolume cswitch
  Capture channels: Front Left - Front Right
  Limits: Capture 0 - 87
  Front Left: Capture 0 [0%] [-65.25dB] [off]
  Front Right: Capture 0 [0%] [-65.25dB] [off]
Simple mixer control 'Mic',0
  Capabilities: cvolume cswitch
  Mono: Capture 87 [100%] [0.00dB] [on]
"""


def test_muted_controls():
    assert audio.muted_controls(SCONTENTS) == ["'Line',0"]
    assert audio.muted_controls(SCONTENTS.replace("[off]", "[on]").replace("[0%]", "[40%]")) == []


def test_pick_input():
    a, b, line = _mic("a"), _mic("b"), _mic("USB Line In")
    assert audio.pick_input([a, b]) is a
    assert audio.pick_input([]) is None
    assert audio.pick_input([a, line, b]) is line


class _FakeInput:
    """Endless constant level; stands in for an AlsaInput."""

    def __init__(self, id_, level):
        self.id = self.name = id_
        self.level = level

    def recorder(self, samplerate, blocksize):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def record(self, numframes):
        time.sleep(0.001)
        return np.full((numframes, 2), self.level, dtype=np.float32)


def _wait_for(cond, seconds=5.0):
    end = time.monotonic() + seconds
    while not cond() and time.monotonic() < end:
        time.sleep(0.01)
    assert cond()


def test_auto_uses_whichever_input_has_the_music(monkeypatch):
    mic, line = _FakeInput("mic", 0.0025), _FakeInput("line", 0.0)
    monkeypatch.setattr(audio, "list_inputs", lambda: [mic, line])
    monkeypatch.setattr(audio, "pick_input", lambda inputs: mic)
    src = audio.AutoSource()
    src.start()
    try:
        _wait_for(lambda: src.name == "Line-in: mic")
        line.level = 0.2    # the music starts
        _wait_for(lambda: src.name == "Line-in: line")
        line.level = 0.0    # paused: mic noise is too quiet to switch back
        time.sleep(0.5)
        assert src.name == "Line-in: line"
        assert [(n, used) for n, _, used in src.input_levels()] == [(1, False), (2, True)]
        assert src.error is None
    finally:
        src.stop()


def test_auto_reports_when_no_input_can_be_opened(monkeypatch):
    class Broken(_FakeInput):
        def record(self, numframes):
            raise OSError("unplugged")
    monkeypatch.setattr(audio, "list_inputs", lambda: inputs)
    monkeypatch.setattr(audio, "INPUT_CHECK_SECONDS", 0.05)
    inputs = [Broken("a", 0), Broken("b", 0)]
    src = audio.AutoSource()
    src.start()
    _wait_for(lambda: src.error is not None)
    assert "unplugged" in src.error
    src.stop()


def test_auto_retries_an_input_that_was_busy(monkeypatch):
    class Busy(_FakeInput):
        tries = 0

        def __enter__(self):
            self.tries += 1
            if self.tries == 1:
                raise OSError("busy")
            return self
    line = Busy("line", 0.2)
    monkeypatch.setattr(audio, "list_inputs", lambda: inputs)
    monkeypatch.setattr(audio, "INPUT_CHECK_SECONDS", 0.05)
    inputs = [_FakeInput("mic", 0.0005), line]
    src = audio.AutoSource()
    src.start()
    try:
        _wait_for(lambda: src.name == "Line-in: line")
    finally:
        src.stop()


def test_saved_input_is_the_only_one_used(monkeypatch, tmp_path):
    monkeypatch.setattr(audio, "SAVED_INPUT_FILE", tmp_path / "input.json")
    mic, line = audio.parse_arecord_list(ARECORD_LIST)
    assert audio.saved_input([mic, line]) is None
    line.buffering = 2
    audio.save_input(line)
    mic, line = audio.parse_arecord_list(ARECORD_LIST)
    assert audio.saved_input([mic, line]) is line and line.buffering == 2
    assert audio.saved_input([mic]) is None  # not plugged in
    audio.SAVED_INPUT_FILE.write_text("nonsense")
    assert audio.saved_input([mic, line]) is None


def test_input_without_data_is_reported(monkeypatch):
    line = _FakeInput("line", 0.2)
    line.record = lambda numframes: time.sleep(0.3) or np.zeros((0, 2), np.float32)
    monkeypatch.setattr(audio, "NO_DATA_SECONDS", 0.1)
    monkeypatch.setattr(audio, "INPUT_CHECK_SECONDS", 0.15)
    monkeypatch.setattr(audio, "list_inputs", lambda: [line])
    src = audio.AutoSource()
    src.start()
    _wait_for(lambda: src.error is not None)
    assert "delivers no audio" in src.error
    src.stop()


def test_default_source_per_platform(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    assert isinstance(audio.default_source(), audio.LoopbackSource)
    monkeypatch.setattr(sys, "platform", "linux")
    assert isinstance(audio.default_source(), audio.AutoSource)
