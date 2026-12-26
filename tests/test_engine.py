from __future__ import annotations

import time

from moi_lights.audio import AudioSource, demo_signal
from moi_lights.dmx import Universe
from moi_lights.engine import LightEngine
from moi_lights.show import LightShow


def _wait(cond, seconds=5.0):
    end = time.monotonic() + seconds
    while not cond() and time.monotonic() < end:
        time.sleep(0.01)
    assert cond()


def test_engine_drives_lights_without_a_gui():
    src = AudioSource()  # never started: the test feeds it by hand
    uni = Universe()
    engine = LightEngine(src, LightShow(uni))
    engine.start()
    try:
        _wait(lambda: uni.as_bytes()[0] == 255)  # white before any music
        sig = demo_signal(6.0)
        n = len(sig) // src.block_size
        for i in range(n):
            src.blocks.put(sig[i * src.block_size:(i + 1) * src.block_size], timeout=2)
        _wait(lambda: engine.frames and engine.frames[-1].time >= (n - 1) / engine.detector.fps)
        assert engine.error is None
        assert sum(f.beat for f in engine.frames) >= 8
        assert engine.take_stats()["blocks"] == n
    finally:
        engine.stop()


def test_engine_reports_errors():
    src = AudioSource()
    engine = LightEngine(src, LightShow(Universe()))
    src.blocks.put("not audio")
    engine.start()
    _wait(lambda: engine.error is not None)
    engine.stop()
