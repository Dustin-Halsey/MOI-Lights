"""Turns audio analysis into DMX channel values: the "light show".

Call LightShow.update(frame, dt) once per GUI tick with the latest
AudioFrame (and whether a beat happened since the last tick). It writes
CH1-CH7 for every fixture address into a Universe, which DmxOutput sends.

All fixtures use manual mode (CH6 = 0) so we control colour directly.

Effects
- Pulse:  every light flashes on the beat, colour steps each beat.
- Chase:  each beat lights the next fixture along the row.
- Solid:  every light holds the same colour at steady full brightness, and
          all jump together to the next colour every SOLID_BEATS beats.
- Fade:   ignores the music. Every light holds the same colour at steady full
          brightness and drifts round the colour wheel in FADE_PERIOD seconds.

Idle: when no music is playing (no audio, or level below MUSIC_RMS) for
IDLE_DELAY seconds, the lights fade to full white over IDLE_FADE_IN
seconds and hold there. As soon as music is back they fade back into
the effect over IDLE_FADE_OUT seconds.

House lights: set_house_lights(True) fades from the effect to white
at the master brightness over HOUSE_FADE_IN seconds, music or not. set_house_lights(False) keeps
them white until the next beat, then cuts straight to the effect. With no
music there is no beat to wait for, so they fade to idle white, which is
always at full brightness.

Fade has no idle white, and house lights cut back to it at once.
"""

from __future__ import annotations

import colorsys

from .beat import AudioFrame
from .dmx import (CH_BLUE, CH_DIMMER, CH_GREEN, CH_MODE, CH_RED, CH_SPEED,
                  CH_STROBE, Universe, build_fixtures)

EFFECTS = ("Pulse", "Chase", "Solid", "Fade")

HUE_STEP = 0.13          # colour wheel step per beat
FLASH_DECAY = 6.0        # per second; higher = shorter flash
FLOOR = 0.08             # minimum brightness between beats (0..1)
SOLID_BEATS = 4          # beats the Solid effect holds each colour
# Hues (0..1) the Solid effect steps through. Neighbours are far
# apart on the colour wheel so that every change is obvious.
SOLID_HUES = (0.0, 0.62, 0.14, 0.83, 0.36, 0.06, 0.5, 0.75)
FADE_PERIOD = 15.0       # seconds the Fade effect takes to go through all colours

MUSIC_RMS = 0.005        # input level above this counts as music playing
IDLE_DELAY = 3.0         # seconds of no music before going white
IDLE_FADE_IN = 3.0       # seconds to fade up to full white
IDLE_FADE_OUT = 0.5      # seconds to fade from white back to the effect
HOUSE_FADE_IN = 2.0      # seconds for house lights to fade up to white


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
        self.solid_pos = 0        # index into SOLID_HUES
        self.solid_beat = 0       # beats since the last Solid colour change
        self.fade_hue = 0.0       # colour wheel position of Fade, 0..1
        self.enabled = True
        self.idle_mix = 1.0       # 0 = effect, 1 = full white (start white)
        self._quiet_for = IDLE_DELAY
        self.house_lights = False # what was asked for; see set_house_lights()
        self.house_mix = 0.0      # 0 = effect, 1 = white at master brightness

    @property
    def idle(self) -> bool:
        return self.idle_mix > 0.5

    @property
    def house_waiting(self) -> bool:
        """House lights were turned off and are waiting for a beat."""
        return not self.house_lights and self.house_mix > 0.0

    def set_house_lights(self, on: bool) -> None:
        """Fade up the house lights, or cut back to the effect on the next beat (Fade: at once)."""
        self.house_lights = on

    def toggle_house_lights(self) -> None:
        self.set_house_lights(not self.house_lights)

    def _update_house_lights(self, playing: bool, beat: bool, dt: float) -> None:
        if self.house_waiting:
            if self.effect == "Fade" or (beat and playing):
                self.house_mix = 0.0
                self.idle_mix = 0.0   # a clean cut, even if idle was fading
                return
            if self.idle_mix >= 1.0:  # no music: hand over to idle white
                self.house_mix = max(0.0, self.house_mix - dt / HOUSE_FADE_IN)
                return
        if self.house_lights or self.house_mix > 0.0:
            self.house_mix = min(1.0, self.house_mix + dt / HOUSE_FADE_IN)

    def update(self, frame: AudioFrame | None, beat: bool, dt: float) -> None:
        if not self.enabled:
            return
        n = len(self.addresses)
        decay = max(0.0, 1.0 - FLASH_DECAY * dt)
        self.flash = [f * decay for f in self.flash]

        playing = frame is not None and frame.rms > MUSIC_RMS
        self._quiet_for = 0.0 if playing else self._quiet_for + dt
        if playing or self.effect == "Fade":
            self.idle_mix = max(0.0, self.idle_mix - dt / IDLE_FADE_OUT)
        elif self._quiet_for >= IDLE_DELAY:
            self.idle_mix = min(1.0, self.idle_mix + dt / IDLE_FADE_IN)
        self._update_house_lights(playing, beat, dt)

        if self.effect == "Fade":
            self.fade_hue = (self.fade_hue + dt / FADE_PERIOD) % 1.0

        if beat:
            self.hue = (self.hue + HUE_STEP) % 1.0
            self.solid_beat += 1
            if self.solid_beat >= SOLID_BEATS:
                self.solid_beat = 0
                self.solid_pos = (self.solid_pos + 1) % len(SOLID_HUES)
            if self.effect == "Chase":
                self.chase_pos = (self.chase_pos + 1) % n
                self.flash[self.chase_pos] = 1.0
            else:
                self.flash = [1.0] * n

        for i, addr in enumerate(self.addresses):
            if self.effect == "Chase":
                level = FLOOR + (1 - FLOOR) * self.flash[i]
                hue = self.hue
            elif self.effect == "Solid":
                level = 1.0
                hue = SOLID_HUES[self.solid_pos]
            elif self.effect == "Fade":
                level = 1.0
                hue = self.fade_hue
            else:
                level = FLOOR + (1 - FLOOR) * self.flash[i]
                hue = self.hue + i * 0.03
            r, g, b = colorsys.hsv_to_rgb(hue % 1.0, 1.0, 1.0)
            dim = level * self.brightness
            # Blend towards white: first idle (full brightness), then house
            # lights on top (master brightness).
            for m, white_dim in ((self.idle_mix, 1.0),
                                 (self.house_mix, self.brightness)):
                dim += (white_dim - dim) * m
                r, g, b = (c + (1.0 - c) * m for c in (r, g, b))
            values = {
                CH_DIMMER: round(255 * dim),
                CH_RED: round(255 * r), CH_GREEN: round(255 * g),
                CH_BLUE: round(255 * b),
                CH_STROBE: 0, CH_MODE: 0, CH_SPEED: 0,
            }
            for ch, v in values.items():
                self.universe.set(addr + ch, v)

    def blackout(self) -> None:
        self.universe.clear()
