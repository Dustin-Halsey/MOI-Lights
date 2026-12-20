"""Test the physical DMX output with one light.

  python dmx_test.py                  list serial ports
  python dmx_test.py COM3             colour test on the fixture at address 1
  python dmx_test.py COM3 --pro       same, for an ENTTEC DMX USB Pro
  python dmx_test.py COM3 --address 17

Steps through red, green, blue, white, a fade and strobe, then blacks out.
"""

import argparse
import time

from moi_lights.dmx_output import DmxOutput, guess_adapter, list_ports

STEPS = [
    # (name, seconds, [dimmer, R, G, B, strobe, mode, speed])
    ("Red", 2, [255, 255, 0, 0, 0, 0, 0]),
    ("Green", 2, [255, 0, 255, 0, 0, 0, 0]),
    ("Blue", 2, [255, 0, 0, 255, 0, 0, 0]),
    ("White", 2, [255, 255, 255, 255, 0, 0, 0]),
    ("Half brightness white", 2, [128, 255, 255, 255, 0, 0, 0]),
    ("Strobe white", 3, [255, 255, 255, 255, 150, 0, 0]),
    ("Colour transition (auto)", 4, [255, 0, 0, 0, 0, 185, 120]),
]


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("port", nargs="?", help="serial port, e.g. COM3")
    p.add_argument("--pro", action="store_true", help="ENTTEC DMX USB Pro protocol")
    p.add_argument("--open", action="store_true", help="Open DMX (FTDI) protocol")
    p.add_argument("--address", type=int, default=1, help="fixture start address")
    args = p.parse_args()

    if not args.port:
        for dev, desc in list_ports():
            print(f"{dev:8} {desc}")
        return

    adapter = "pro" if args.pro else "open" if args.open else guess_adapter(args.port)
    frame = bytearray(512)
    print(f"Sending to {args.port} as '{adapter}', fixture at address {args.address}")

    with DmxOutput(args.port, adapter, get_frame=lambda: bytes(frame)) as out:
        for name, secs, values in STEPS:
            print(f"  {name}")
            frame[args.address - 1:args.address - 1 + len(values)] = bytes(values)
            end = time.monotonic() + secs
            while time.monotonic() < end:
                if out.error:
                    raise SystemExit(f"Output failed: {out.error}")
                time.sleep(0.05)
        print("  Blackout")
    print(f"Done, {out.frames_sent} frames sent.")


if __name__ == "__main__":
    main()
