"""Turns audio analysis into DMX channel values: the "light show".

Call LightShow.update(frame, dt) once per GUI tick with the latest
AudioFrame (and whether a beat happened since the last tick). It writes
CH1-CH7 for every fixture address into a Universe, which DmxOutput sends.

All fixtures use manual mode (CH6 = 0) so we control colour directly.

Effects
- Pulse:  every light flashes on the beat, colour steps each beat.
- Chase:  each beat lights the next fixture along the row.
- Bass:   brightness follows the bass level, colour drifts with beats.
- Strobe: like Pulse, but strobes on big hits (very loud bass).
"""

from __future__ import annotations

import colorsys

from .beat import AudioFrame
from .dmx import (CH_BLUE, CH_DIMMER, CH_GREEN, CH_MODE, CH_RED, CH_SPEED,
                  CH_STROBE, Universe, build_fixtures)

EFFECTS = ("Pulse", "Chase", "Bass", "Strobe")

HUE_STEP = 0.13          # colour wheel step per beat
FLASH_DECAY = 6.0        # per second; higher = shorter flash
FLOOR = 0.08             # minimum brightness between beats (0..1)
STROBE_BASS = 0.95       # bass level (0..1, auto-gained) counted as a big hit
STROBE_VALUE = 200       # CH5 value used for strobe hits


class LightShow:
    def __init__(self, universe: Universe) -> None:
        self.universe = universe
        # One entry per distinct address (rows 1 and 2 are linked).
        seen, self.addresses = set(), []
        for fx in build_fixtures():
            if fx.address not in seen:
                seen.add(fx.address)
                self.addresses.append(fx.address)
        self.effect = "Pulse"
        self.brightness = 1.0     # master, 0..1
        self.hue = 0.0
        self.flash = [0.0] * len(self.addresses)
        self.chase_pos = -1
        self.strobe_time = 0.0
        self.enabled = True

    def update(self, frame: AudioFrame | None, beat: bool, dt: float) -> None:
        if not self.enabled:
            return
        n = len(self.addresses)
        decay = max(0.0, 1.0 - FLASH_DECAY * dt)
        self.flash = [f * decay for f in self.flash]
        bass = min(1.0, frame.bands["bass"]) if frame else 0.0
        strobe = 0

        if beat:
            self.hue = (self.hue + HUE_STEP) % 1.0
            if self.effect == "Chase":
                self.chase_pos = (self.chase_pos + 1) % n
                self.flash[self.chase_pos] = 1.0
            else:
                self.flash = [1.0] * n
            if self.effect == "Strobe" and bass >= STROBE_BASS:
                self.strobe_time = 0.25

        if self.strobe_time > 0:
            self.strobe_time -= dt
            strobe = STROBE_VALUE

        for i, addr in enumerate(self.addresses):
            if self.effect == "Bass":
                level = FLOOR + (1 - FLOOR) * max(bass ** 1.5, 0.5 * self.flash[i])
                hue = self.hue + i * 0.02
            elif self.effect == "Chase":
                level = FLOOR + (1 - FLOOR) * self.flash[i]
                hue = self.hue
            else:
                level = FLOOR + (1 - FLOOR) * self.flash[i]
                hue = self.hue + i * 0.03
            r, g, b = colorsys.hsv_to_rgb(hue % 1.0, 1.0, 1.0)
            values = {
                CH_DIMMER: round(255 * level * self.brightness),
                CH_RED: round(255 * r), CH_GREEN: round(255 * g),
                CH_BLUE: round(255 * b),
                CH_STROBE: strobe, CH_MODE: 0, CH_SPEED: 0,
            }
            for ch, v in values.items():
                self.universe.set(addr + ch, v)

    def blackout(self) -> None:
        self.universe.clear()
