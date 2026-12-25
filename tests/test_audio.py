from __future__ import annotations

import sys
from types import SimpleNamespace

from moi_lights import audio


def _mic(id_):
    return SimpleNamespace(id=id_, name=id_)


def test_pick_input():
    a, b = _mic("a"), _mic("b")
    assert audio.pick_input([a, b], "b") is b
    assert audio.pick_input([a, b], "speakers.monitor") is a
    assert audio.pick_input([], None) is None


def test_default_source_per_platform(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    assert isinstance(audio.default_source(), audio.LoopbackSource)
    monkeypatch.setattr(sys, "platform", "linux")
    assert isinstance(audio.default_source(), audio.AutoSource)
