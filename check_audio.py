"""Headless check: capture N seconds of audio and print what the detector saw.

Listens to the same input as the app: loopback on Windows, line-in on the Pi.
"""
import sys
import time

from moi_lights.audio import default_source
from moi_lights.beat import BeatDetector

seconds = float(sys.argv[1]) if len(sys.argv) > 1 else 10
src = default_source()
det = BeatDetector(src.sample_rate, src.block_size)
src.start()
end = time.monotonic() + seconds
blocks = beats = 0
peak = 0.0
f = None
while time.monotonic() < end:
    try:
        f = det.process(src.blocks.get(timeout=1))
    except Exception:
        if src.error:
            break
        continue
    blocks += 1
    beats += f.beat
    peak = max(peak, f.rms)
src.stop()
print("source:", src.name)
print("error:", src.error)
print(f"blocks: {blocks} (~{blocks * src.block_size / src.sample_rate:.1f} s of audio)")
print(f"peak rms: {peak:.3f}  beats: {beats}  bpm: {f.bpm if f else 0:.1f}  confidence: {f.bpm_confidence if f else 0:.0%}")
