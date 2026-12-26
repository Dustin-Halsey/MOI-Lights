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


def test_auto_moves_from_the_silent_input_to_the_music(monkeypatch):
    inputs = [_FakeInput("mic", 0.0005), _FakeInput("music", 0.2)]
    monkeypatch.setattr(audio, "list_inputs", lambda: inputs)
    monkeypatch.setattr(audio, "INPUT_SILENT_SECONDS", 0.05)
    src = audio.AutoSource()
    src.start()
    try:
        end = time.monotonic() + 5
        # Wait until it has heard the music, not just opened that input.
        while "music" not in src._proven and time.monotonic() < end:
            time.sleep(0.01)
        assert src.name == "Line-in: music"
        inputs[1].level = 0.0  # paused: stays put, because it has had music
        time.sleep(0.3)
        assert src.name == "Line-in: music" and src.error is None
    finally:
        src.stop()


def test_next_input_goes_round():
    a, b = _mic("a"), _mic("b")
    assert audio.next_input([a, b], "a") is b
    assert audio.next_input([a, b], "b") is a
    assert audio.next_input([a, b], "gone") is a


def test_default_source_per_platform(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    assert isinstance(audio.default_source(), audio.LoopbackSource)
    monkeypatch.setattr(sys, "platform", "linux")
    assert isinstance(audio.default_source(), audio.AutoSource)
