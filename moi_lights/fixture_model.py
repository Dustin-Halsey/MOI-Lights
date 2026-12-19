"""Simulates what one fixture emits for a given set of channel values.

The manual (AGENTS.md) only describes the auto modes loosely, so the
behaviour of CH6 modes 11-210 here is a best guess at how this style of
cheap RGB par behaves. Manual mode (CH6 0-10) and strobe follow the spec
exactly. Tweak the constants below once the real lights have been seen.
"""

from __future__ import annotations

import colorsys
import math

from .dmx import (
    CH_BLUE, CH_DIMMER, CH_GREEN, CH_MODE, CH_RED, CH_SPEED, CH_STROBE,
)

# Strobe: CH5 8..255 maps linearly onto this flash rate range (Hz).
STROBE_MIN_HZ = 1.0
STROBE_MAX_HZ = 20.0
STROBE_DUTY = 0.25  # fraction of each flash period the light is on

# Auto-mode speed: CH7 0..255 maps onto this many colour steps per second.
AUTO_MIN_RATE = 0.1
AUTO_MAX_RATE = 4.0

# Fixed colours for "colour selection" and "colour transition" modes.
PALETTE = [
    ("Red", (255, 0, 0)),
    ("Green", (0, 255, 0)),
    ("Blue", (0, 0, 255)),
    ("Yellow", (255, 255, 0)),
    ("Magenta", (255, 0, 255)),
    ("Cyan", (0, 255, 255)),
    ("White", (255, 255, 255)),
]

MODE_MANUAL = "Manual"
MODE_SELECT = "Colour select"
MODE_SHADE = "Colour shade"
MODE_PULSE = "Colour pulse"
MODE_TRANSITION = "Colour transition"
MODE_SOUND = "Sound (unused)"


def mode_name(ch6: int) -> str:
    if ch6 <= 10:
        return MODE_MANUAL
    if ch6 <= 60:
        return MODE_SELECT
    if ch6 <= 110:
        return MODE_SHADE
    if ch6 <= 160:
        return MODE_PULSE
    if ch6 <= 210:
        return MODE_TRANSITION
    return MODE_SOUND


def strobe_hz(ch5: int) -> float:
    """Flash rate in Hz, or 0.0 when strobe is off (CH5 0-7)."""
    if ch5 < 8:
        return 0.0
    return STROBE_MIN_HZ + (ch5 - 8) / (255 - 8) * (STROBE_MAX_HZ - STROBE_MIN_HZ)


def _auto_rate(ch7: int) -> float:
    return AUTO_MIN_RATE + ch7 / 255 * (AUTO_MAX_RATE - AUTO_MIN_RATE)


def _hue_rgb(hue: float) -> tuple[int, int, int]:
    r, g, b = colorsys.hsv_to_rgb(hue % 1.0, 1.0, 1.0)
    return round(r * 255), round(g * 255), round(b * 255)


def base_colour(values: list[int], t: float) -> tuple[int, int, int]:
    """Colour before dimmer and strobe are applied."""
    ch6 = values[CH_MODE]
    ch7 = values[CH_SPEED]
    mode = mode_name(ch6)

    if mode == MODE_MANUAL:
        return values[CH_RED], values[CH_GREEN], values[CH_BLUE]

    if mode == MODE_SELECT:
        # CH7 picks one of the palette colours.
        idx = min(len(PALETTE) - 1, ch7 * len(PALETTE) // 256)
        return PALETTE[idx][1]

    if mode == MODE_SHADE:
        # Smooth fade round the colour wheel, faster with higher CH7.
        return _hue_rgb(t * _auto_rate(ch7) / len(PALETTE))

    if mode == MODE_PULSE:
        # Each palette colour fades in and out in turn.
        phase = t * _auto_rate(ch7)
        colour = PALETTE[int(phase) % len(PALETTE)][1]
        level = math.sin(math.pi * (phase % 1.0))
        return tuple(round(c * level) for c in colour)  # type: ignore[return-value]

    if mode == MODE_TRANSITION:
        # Hard jumps between palette colours.
        phase = t * _auto_rate(ch7)
        return PALETTE[int(phase) % len(PALETTE)][1]

    return 0, 0, 0  # sound mode: not used in this setup


def output_colour(values: list[int], t: float) -> tuple[int, int, int]:
    """Final RGB the fixture shows at time t (seconds)."""
    r, g, b = base_colour(values, t)
    dim = values[CH_DIMMER] / 255
    hz = strobe_hz(values[CH_STROBE])
    if hz and (t * hz) % 1.0 >= STROBE_DUTY:
        dim = 0.0
    return round(r * dim), round(g * dim), round(b * dim)
