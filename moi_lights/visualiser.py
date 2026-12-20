"""Tkinter visualiser for the MOI light rig.

Run with:  python -m moi_lights.visualiser

Click fixtures on the stage to select them (Shift/Ctrl-click to add),
then move the channel sliders. Every selected fixture gets the same
values. Rows 1 and 2 share addresses, so each light is linked to the one
above or below it and they always select and change together. The stage shows what each light would output, animated in real
time, including strobe and the CH6 auto modes.
"""

from __future__ import annotations

import time
import tkinter as tk
from tkinter import ttk

from .dmx import (
    CHANNEL_NAMES, CHANNELS_USED, CH_BLUE, CH_DIMMER, CH_GREEN, CH_MODE,
    CH_RED, CH_SPEED, CH_STROBE, FIXTURES_PER_ROW, ROWS, Fixture, Universe,
    build_fixtures,
)
from .dmx_output import ADAPTER_TYPES, DmxOutput, guess_adapter, list_ports
from .fixture_model import mode_name, output_colour, strobe_hz

FRAME_MS = 33  # ~30 fps
BG = "#111216"
STAGE_BG = "#08080a"
CELL = 120
LENS_R = 34
GLOW_STEPS = 4

# Preset name -> channel values CH1..CH7
PRESETS = {
    "Red": [255, 255, 0, 0, 0, 0, 0],
    "Green": [255, 0, 255, 0, 0, 0, 0],
    "Blue": [255, 0, 0, 255, 0, 0, 0],
    "White": [255, 255, 255, 255, 0, 0, 0],
    "Strobe": [255, 255, 255, 255, 180, 0, 0],
    "Shade": [255, 0, 0, 0, 0, 85, 120],
    "Pulse": [255, 0, 0, 0, 0, 135, 120],
    "Transition": [255, 0, 0, 0, 0, 185, 60],
}


def _hex(rgb: tuple[int, int, int]) -> str:
    return "#%02x%02x%02x" % rgb


def _blend(rgb: tuple[int, int, int], bg: tuple[int, int, int], amount: float):
    return tuple(round(bg[i] + (rgb[i] - bg[i]) * amount) for i in range(3))


class Visualiser(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("MOI Lights - DMX visualiser")
        self.configure(bg=BG)
        self.universe = Universe()
        self.fixtures = build_fixtures()
        self.selected: set[int] = set(range(len(self.fixtures)))
        self._loading = False
        self._start = time.monotonic()

        style = ttk.Style(self)
        if "clam" in style.theme_names():
            style.theme_use("clam")

        self._build_stage()
        self._build_controls()
        self._load_sliders()
        self._refresh_selection()
        self.after(FRAME_MS, self._tick)

    # ---- stage -------------------------------------------------------
    def _build_stage(self) -> None:
        w = FIXTURES_PER_ROW * CELL
        h = ROWS * (CELL + 20) + 10
        self.canvas = tk.Canvas(self, width=w, height=h, bg=STAGE_BG,
                                highlightthickness=0)
        self.canvas.pack(padx=10, pady=(10, 4))
        self.items: list[dict] = []
        for fx in self.fixtures:
            cx = fx.column * CELL + CELL / 2
            cy = fx.row * (CELL + 20) + CELL / 2 + 5
            glows = []
            for step in range(GLOW_STEPS, 0, -1):
                r = LENS_R + step * 6
                glows.append(self.canvas.create_oval(
                    cx - r, cy - r, cx + r, cy + r, fill=STAGE_BG, outline=""))
            lens = self.canvas.create_oval(
                cx - LENS_R, cy - LENS_R, cx + LENS_R, cy + LENS_R,
                fill="#000000", outline="#333", width=2)
            ring = self.canvas.create_rectangle(
                cx - CELL / 2 + 4, cy - CELL / 2 + 2, cx + CELL / 2 - 4,
                cy + CELL / 2 + 12, outline="", width=2)
            label = self.canvas.create_text(
                cx, cy + CELL / 2 + 4, text=fx.label, fill="#888",
                font=("TkDefaultFont", 9))
            for item in (*glows, lens, ring, label):
                self.canvas.tag_bind(item, "<Button-1>",
                                     lambda e, i=fx.index: self._click(e, i))
            self.items.append({"glows": glows, "lens": lens, "ring": ring})

    def _linked(self, index: int) -> set[int]:
        """All fixtures sharing this fixture's DMX address."""
        addr = self.fixtures[index].address
        return {f.index for f in self.fixtures if f.address == addr}

    def _click(self, event, index: int) -> None:
        additive = event.state & 0x0001 or event.state & 0x0004  # Shift/Ctrl
        group = self._linked(index)
        if additive:
            if group <= self.selected:
                self.selected -= group
            else:
                self.selected |= group
        else:
            self.selected = group
        self._refresh_selection()
        self._load_sliders()

    def _refresh_selection(self) -> None:
        for fx, it in zip(self.fixtures, self.items):
            colour = "#4da3ff" if fx.index in self.selected else ""
            self.canvas.itemconfigure(it["ring"], outline=colour)
        n = len({self.fixtures[i].address for i in self.selected})
        self.sel_label.configure(
            text=f"{n} address{'es' if n != 1 else ''} selected"
                 f" ({len(self.selected)} lights)")

    # ---- controls ----------------------------------------------------
    def _build_controls(self) -> None:
        panel = ttk.Frame(self, padding=10)
        panel.pack(fill="both", expand=True)

        sel = ttk.Frame(panel)
        sel.pack(fill="x", pady=(0, 8))
        ttk.Label(sel, text="Select:").pack(side="left")
        for text, ids in (
            ("All", range(len(self.fixtures))),
            ("Odd", [f.index for f in self.fixtures if f.column % 2 == 0]),
            ("Even", [f.index for f in self.fixtures if f.column % 2 == 1]),
        ):
            ttk.Button(sel, text=text, width=7,
                       command=lambda ids=ids: self._select(ids)).pack(
                side="left", padx=2)
        self.sel_label = ttk.Label(sel, text="")
        self.sel_label.pack(side="left", padx=12)

        body = ttk.Frame(panel)
        body.pack(fill="both", expand=True)

        sliders = ttk.LabelFrame(body, text="Channels (applied to selection)",
                                 padding=8)
        sliders.pack(side="left", fill="both", expand=True)
        self.vars: list[tk.IntVar] = []
        self.hints: list[ttk.Label] = []
        for ch, name in enumerate(CHANNEL_NAMES):
            var = tk.IntVar(value=0)
            ttk.Label(sliders, text=name, width=17).grid(row=ch, column=0,
                                                         sticky="w")
            ttk.Scale(sliders, from_=0, to=255, variable=var, length=320,
                      command=lambda _v, c=ch: self._slider_moved(c)).grid(
                row=ch, column=1, padx=6, pady=2)
            spin = ttk.Spinbox(sliders, from_=0, to=255, width=5,
                               textvariable=var,
                               command=lambda c=ch: self._slider_moved(c))
            spin.grid(row=ch, column=2)
            spin.bind("<Return>", lambda _e, c=ch: self._slider_moved(c))
            spin.bind("<FocusOut>", lambda _e, c=ch: self._slider_moved(c))
            hint = ttk.Label(sliders, text="", width=24, foreground="#666")
            hint.grid(row=ch, column=3, sticky="w", padx=6)
            self.vars.append(var)
            self.hints.append(hint)

        side = ttk.Frame(body, padding=(10, 0, 0, 0))
        side.pack(side="left", fill="y")
        presets = ttk.LabelFrame(side, text="Presets", padding=6)
        presets.pack(fill="x")
        for i, name in enumerate(PRESETS):
            ttk.Button(presets, text=name, width=10,
                       command=lambda n=name: self._apply_preset(n)).grid(
                row=i // 2, column=i % 2, padx=2, pady=2)
        ttk.Button(side, text="Blackout (all)", command=self._blackout).pack(
            fill="x", pady=(8, 0))

        self._build_output(side)

        dmx = ttk.LabelFrame(side, text="DMX out (first selected)", padding=6)
        dmx.pack(fill="x", pady=(8, 0))
        self.dmx_text = tk.Label(dmx, text="", font=("Courier", 9),
                                 justify="left", anchor="w")
        self.dmx_text.pack(fill="x")

    # ---- physical output --------------------------------------------
    def _build_output(self, parent) -> None:
        box = ttk.LabelFrame(parent, text="Physical DMX output", padding=6)
        box.pack(fill="x", pady=(8, 0))
        self.port_var = tk.StringVar()
        self.adapter_var = tk.StringVar(value="open")
        self.port_combo = ttk.Combobox(box, textvariable=self.port_var,
                                       width=12, state="readonly")
        self.port_combo.grid(row=0, column=0, sticky="we")
        self.port_combo.bind("<<ComboboxSelected>>", self._port_chosen)
        ttk.Button(box, text="Refresh", width=8,
                   command=self._refresh_ports).grid(row=0, column=1, padx=(4, 0))
        ttk.Combobox(box, textvariable=self.adapter_var, values=ADAPTER_TYPES,
                     width=12, state="readonly").grid(row=1, column=0,
                                                      sticky="we", pady=4)
        self.connect_btn = ttk.Button(box, text="Connect", width=8,
                                      command=self._toggle_output)
        self.connect_btn.grid(row=1, column=1, padx=(4, 0))
        self.out_status = ttk.Label(box, text="Not connected", width=26)
        self.out_status.grid(row=2, column=0, columnspan=2, sticky="w")
        self.output: DmxOutput | None = None
        self._refresh_ports()
        self.protocol("WM_DELETE_WINDOW", self._close)

    def _refresh_ports(self) -> None:
        try:
            ports = list_ports()
        except ImportError:
            self.out_status.configure(text="pyserial not installed")
            return
        self._port_desc = dict(ports)
        self.port_combo.configure(values=[p for p, _ in ports])
        if ports and self.port_var.get() not in self._port_desc:
            self.port_var.set(ports[0][0])
            self._port_chosen()
        if not ports:
            self.out_status.configure(text="No serial ports found")

    def _port_chosen(self, _e=None) -> None:
        port = self.port_var.get()
        if port:
            self.adapter_var.set(guess_adapter(port))
            self.out_status.configure(text=self._port_desc.get(port, "")[:30])

    def _toggle_output(self) -> None:
        if self.output:
            self.output.stop()
            self.output = None
            self.connect_btn.configure(text="Connect")
            self.out_status.configure(text="Disconnected (sent blackout)")
            return
        port = self.port_var.get()
        if not port:
            return
        try:
            out = DmxOutput(port, self.adapter_var.get(),
                            get_frame=self.universe.as_bytes)
            out.start()
        except Exception as exc:
            self.out_status.configure(text=f"Error: {exc}"[:60])
            return
        self.output = out
        self.connect_btn.configure(text="Stop")

    def _close(self) -> None:
        if self.output:
            self.output.stop()
        self.destroy()

    def _select(self, ids) -> None:
        self.selected = set()
        for i in ids:
            self.selected |= self._linked(i)
        self._refresh_selection()
        self._load_sliders()

    def _first_selected(self) -> Fixture | None:
        if not self.selected:
            return None
        return self.fixtures[min(self.selected)]

    def _load_sliders(self) -> None:
        fx = self._first_selected()
        values = self.universe.fixture_values(fx) if fx else [0] * CHANNELS_USED
        self._loading = True
        for var, v in zip(self.vars, values):
            var.set(v)
        self._loading = False
        self._update_hints(values)

    def _slider_moved(self, ch: int) -> None:
        if self._loading:
            return
        try:
            value = int(float(self.vars[ch].get()))
        except (tk.TclError, ValueError):
            return
        value = max(0, min(255, value))
        if self.vars[ch].get() != value:
            self._loading = True
            self.vars[ch].set(value)
            self._loading = False
        for i in self.selected:
            self.universe.set_fixture_channel(self.fixtures[i], ch, value)
        fx = self._first_selected()
        if fx:
            self._update_hints(self.universe.fixture_values(fx))

    def _apply_preset(self, name: str) -> None:
        for i in self.selected:
            for ch, v in enumerate(PRESETS[name]):
                self.universe.set_fixture_channel(self.fixtures[i], ch, v)
        self._load_sliders()

    def _blackout(self) -> None:
        self.universe.clear()
        self._load_sliders()

    def _update_hints(self, values: list[int]) -> None:
        hz = strobe_hz(values[CH_STROBE])
        texts = {
            CH_DIMMER: f"{values[CH_DIMMER] * 100 // 255}%",
            CH_RED: "off" if values[CH_RED] == 0 else "",
            CH_GREEN: "off" if values[CH_GREEN] == 0 else "",
            CH_BLUE: "off" if values[CH_BLUE] == 0 else "",
            CH_STROBE: f"{hz:.1f} Hz" if hz else "no strobe",
            CH_MODE: mode_name(values[CH_MODE]),
            CH_SPEED: "" if values[CH_MODE] <= 10 else "auto speed/colour",
        }
        for ch, hint in enumerate(self.hints):
            hint.configure(text=texts.get(ch, ""))
        fx = self._first_selected()
        if fx:
            lines = [f"{fx.address + ch:>3}: {v:>3}"
                     for ch, v in enumerate(values)]
            self.dmx_text.configure(text="\n".join(lines))
        else:
            self.dmx_text.configure(text="(none selected)")

    # ---- animation ---------------------------------------------------
    def _tick(self) -> None:
        t = time.monotonic() - self._start
        bg = (8, 8, 10)
        for fx, it in zip(self.fixtures, self.items):
            rgb = output_colour(self.universe.fixture_values(fx), t)
            self.canvas.itemconfigure(it["lens"], fill=_hex(rgb))
            for n, glow in enumerate(it["glows"]):
                # outermost first: faintest
                amount = 0.12 * (n + 1)
                self.canvas.itemconfigure(glow, fill=_hex(_blend(rgb, bg, amount)))
        if self.output:
            if self.output.error:
                self.out_status.configure(text=f"Error: {self.output.error}"[:60])
                self.output = None
                self.connect_btn.configure(text="Connect")
            else:
                self.out_status.configure(
                    text=f"Sending to {self.output.port}: {self.output.frames_sent} frames")
        self.after(FRAME_MS, self._tick)


def main() -> None:
    Visualiser().mainloop()


if __name__ == "__main__":
    main()
