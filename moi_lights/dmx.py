"""DMX universe and fixture layout for the MOI light rig.

The rig (see AGENTS.md) is 14 RGB fixtures in 2 rows of 7. Each fixture
uses a 16-channel footprint, so start addresses step by 16:
1, 17, 33, 49, 65, 81, 97. The two rows are linked: the fixture in row 2
shares the address of the one above it in row 1, so only 7 addresses
(channels 1-103) are in use. Only the first 7 channels are defined.

This module has no GUI dependencies, so the same code can drive real DMX
output on the Raspberry Pi later.
"""

from __future__ import annotations

from dataclasses import dataclass

UNIVERSE_SIZE = 512
FIXTURE_FOOTPRINT = 16
FIRST_ADDRESS = 1
ROWS = 2
FIXTURES_PER_ROW = 7
FIXTURE_COUNT = ROWS * FIXTURES_PER_ROW

# Channel offsets inside a fixture (0-based from its start address).
CH_DIMMER = 0
CH_RED = 1
CH_GREEN = 2
CH_BLUE = 3
CH_STROBE = 4
CH_MODE = 5
CH_SPEED = 6

CHANNEL_NAMES = [
    "CH1 Dimmer",
    "CH2 Red",
    "CH3 Green",
    "CH4 Blue",
    "CH5 Strobe",
    "CH6 Mode",
    "CH7 Speed/Colour",
]
CHANNELS_USED = len(CHANNEL_NAMES)


@dataclass(frozen=True)
class Fixture:
    index: int    # 0..13
    row: int      # 0..1
    column: int   # 0..6
    address: int  # 1-based DMX start address

    @property
    def label(self) -> str:
        return f"#{self.index + 1} @{self.address}"


def build_fixtures() -> list[Fixture]:
    """Fixtures numbered left to right, row 1 first; row 2 mirrors row 1."""
    fixtures = []
    for i in range(FIXTURE_COUNT):
        fixtures.append(
            Fixture(
                index=i,
                row=i // FIXTURES_PER_ROW,
                column=i % FIXTURES_PER_ROW,
                address=FIRST_ADDRESS + (i % FIXTURES_PER_ROW) * FIXTURE_FOOTPRINT,
            )
        )
    return fixtures


class Universe:
    """A 512-channel DMX universe, addressed 1..512 like a real desk."""

    def __init__(self) -> None:
        self._data = bytearray(UNIVERSE_SIZE)

    def get(self, address: int) -> int:
        return self._data[address - 1]

    def set(self, address: int, value: int) -> None:
        self._data[address - 1] = max(0, min(255, int(value)))

    def fixture_values(self, fixture: Fixture) -> list[int]:
        start = fixture.address - 1
        return list(self._data[start:start + CHANNELS_USED])

    def set_fixture_channel(self, fixture: Fixture, offset: int, value: int) -> None:
        self.set(fixture.address + offset, value)

    def clear(self) -> None:
        self._data = bytearray(UNIVERSE_SIZE)

    def as_bytes(self) -> bytes:
        """The frame to send to a DMX interface (channel 1 first)."""
        return bytes(self._data)
