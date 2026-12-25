"""Send a DMX universe out of a USB-DMX adapter.

Two common adapter types are supported:

- "open": FTDI-based "Open DMX" style cables (ENTTEC Open DMX USB and
  most cheap USB-DMX cables). The computer generates the DMX signal
  itself: a line break, then start code 0 and 512 channel bytes at
  250 kbaud, repeated continuously.
- "pro": ENTTEC DMX USB Pro and compatible widgets, which take a framed
  "send DMX" message and generate the signal themselves.

Both need `pyserial`. Output runs on a background thread at ~30 frames
per second and always sends the latest universe contents.
"""

from __future__ import annotations

import threading
import time
from typing import Callable

UNIVERSE_SIZE = 512
DEFAULT_FPS = 30.0
FTDI_CABLE = (0x0403, 0x6001)  # USB vendor:product ID of the DMX cable

ADAPTER_TYPES = ("open", "pro")


def list_ports() -> list[tuple[str, str]]:
    """(device, description) for every serial port, e.g. ("COM3", "USB Serial Port").

    USB ports come first, so the Pi's built-in /dev/ttyAMA0 or /dev/ttyS0
    is never the default choice ahead of the DMX cable.
    """
    from serial.tools import list_ports as lp
    out = []
    for p in sorted(lp.comports(), key=lambda p: (p.vid is None, p.device)):
        desc = p.description or ""
        if p.vid is not None:
            desc += f" [{p.vid:04X}:{p.pid:04X}]"
        out.append((p.device, desc))
    return out


def find_dmx_port() -> str | None:
    """The port the DMX cable is on (COM3, /dev/ttyUSB0, ...), or None."""
    from serial.tools import list_ports as lp
    found = sorted(p.device for p in lp.comports() if (p.vid, p.pid) == FTDI_CABLE)
    return found[0] if found else None


def guess_adapter(port: str) -> str:
    """Best guess at the adapter type for a port: "pro" or "open"."""
    from serial.tools import list_ports as lp
    for p in lp.comports():
        if p.device == port:
            text = " ".join(str(x or "") for x in (p.description, p.product, p.manufacturer))
            if "PRO" in text.upper() or (p.serial_number or "").upper().startswith("EN"):
                return "pro"
    return "open"


class DmxOutput:
    """Continuously sends frames from `get_frame()` to an adapter."""

    def __init__(self, port: str, adapter: str = "open",
                 get_frame: Callable[[], bytes] | None = None,
                 fps: float = DEFAULT_FPS) -> None:
        if adapter not in ADAPTER_TYPES:
            raise ValueError(f"adapter must be one of {ADAPTER_TYPES}")
        self.port = port
        self.adapter = adapter
        self.fps = fps
        self.get_frame = get_frame or (lambda: bytes(UNIVERSE_SIZE))
        self.error: str | None = None
        self.frames_sent = 0
        self._serial = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # ---- lifecycle ---------------------------------------------------
    def open(self) -> None:
        import serial
        # exclusive: a second copy of the app gets an error instead of
        # garbling the signal (Windows always behaves like this).
        if self.adapter == "open":
            self._serial = serial.Serial(
                self.port, baudrate=250000, bytesize=serial.EIGHTBITS,
                parity=serial.PARITY_NONE, stopbits=serial.STOPBITS_TWO,
                timeout=1, write_timeout=1, exclusive=True)
        else:
            # The Pro's virtual COM port ignores the baud rate.
            self._serial = serial.Serial(self.port, baudrate=57600,
                                         timeout=1, write_timeout=1,
                                         exclusive=True)
        self._serial.reset_output_buffer()

    def start(self) -> None:
        if self._serial is None:
            self.open()
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self, blackout: bool = True) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)
            self._thread = None
        if self._serial is not None:
            try:
                if blackout:
                    for _ in range(3):
                        self.send(bytes(UNIVERSE_SIZE))
            except Exception:
                pass
            self._serial.close()
            self._serial = None

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *exc):
        self.stop()

    # ---- sending -----------------------------------------------------
    def send(self, data: bytes) -> None:
        """Send one frame now (channel 1 first, padded/trimmed to 512)."""
        data = bytes(data[:UNIVERSE_SIZE]).ljust(UNIVERSE_SIZE, b"\x00")
        ser = self._serial
        if ser is None:
            raise RuntimeError("DMX output is not open")
        if self.adapter == "open":
            # Break (>= 88 us low) + mark-after-break, then start code + data.
            ser.break_condition = True
            time.sleep(0.0002)
            ser.break_condition = False
            time.sleep(0.00002)
            ser.write(b"\x00" + data)
            ser.flush()
        else:
            ser.write(pro_packet(data))
        self.frames_sent += 1

    def _run(self) -> None:
        period = 1.0 / self.fps
        next_t = time.monotonic()
        while not self._stop.is_set():
            try:
                self.send(self.get_frame())
            except Exception as exc:
                self.error = f"{type(exc).__name__}: {exc}"
                return
            next_t += period
            delay = next_t - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            else:
                next_t = time.monotonic()


def pro_packet(data: bytes) -> bytes:
    """ENTTEC Pro "Output Only Send DMX Packet" (label 6) message."""
    payload = b"\x00" + bytes(data)  # start code 0
    n = len(payload)
    return bytes([0x7E, 6, n & 0xFF, n >> 8]) + payload + b"\xE7"
