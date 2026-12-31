"""Audio input visualiser and beat-detection test bench.

Run with:  python run_audio_visualiser.py            (what's playing; on the Pi,
                                                      the line-in if there is one)
           python run_audio_visualiser.py --connect  (also find the DMX cable and
                                                      connect to the lights)
           python run_audio_visualiser.py --demo     (synthetic 128 BPM loop)
           python run_audio_visualiser.py --mic      (default microphone)
           python run_audio_visualiser.py --wav song.wav

Shows the spectrum, bass/mid/high levels, waveform, the kick onset
signal against its adaptive threshold, detected beats and BPM. The
light show (moi_lights/show.py) turns beats into DMX values, previewed
in the bottom strip and, once connected, sent to the real lights.
"""

from __future__ import annotations

import argparse
import colorsys
import math
import sys
import time
import tkinter as tk
from collections import deque
from tkinter import filedialog, ttk

import numpy as np

from .audio import (AudioSource, AutoSource, DemoSource, LoopbackSource,
                    MicSource, WavSource, default_source)
from .beat import SPECTRUM_BARS, AudioFrame
from .dmx import Universe, build_fixtures
from .dmx_output import (ADAPTER_TYPES, DmxOutput, find_dmx_port, guess_adapter,
                         list_ports)
from .engine import LightEngine
from .fixture_model import output_colour
from .show import EFFECTS, LightShow

FRAME_MS = 30
BG = "#111216"
PANEL = "#08080a"
FG = "#d8d8de"
DIM = "#6b6b75"
ACCENT = "#4da3ff"
BEAT = "#ff5d5d"
BAND_COLOURS = {"bass": "#ff5d5d", "mid": "#ffd24d", "high": "#4da3ff"}
HISTORY_SECONDS = 6.0
RECONNECT_SECONDS = 3.0   # how often --connect looks for the DMX cable
AUDIO_RETRY_SECONDS = 5.0 # wait before reopening a failed or stalled input
MAX_DRAW_SHARE = 1 / 3    # most of the time that drawing may use, so the
                          # window stays responsive on a slow computer (the Pi)
BRIGHTNESS_STEP = 5       # percent per knob click (keys 1 and 3)
KEY_RELEASE_MS = 50       # a held key repeats as quick release + press pairs;
                          # a release only counts after this long without a press
FOCUS_SECONDS = 20.0      # --connect: how long after starting to keep asking for
                          # the keyboard, while the Pi's desktop is still loading
KEYS_HELP = "Keys: a = house lights, b / c = effect up / down, 1 / 3 = brightness down / up"
STATS_SECONDS = 60.0      # how often --connect logs how it is running

SOURCES = {
    "Auto (line-in, else loopback)": AutoSource,
    "Loopback (what's playing)": LoopbackSource,
    "Microphone": MicSource,
    "Demo loop (128 BPM)": DemoSource,
}


def _db(rms: float) -> str:
    """Level as text: 0 dB is the loudest possible, music is around -30 to -10."""
    return f"{20 * math.log10(max(rms, 1e-5)):.0f} dB"


def _plot(image: np.ndarray, ys: np.ndarray, colour: str) -> None:
    """Draw a line graph into an image (rows, columns, RGB), one y per column."""
    ys = np.clip(np.nan_to_num(ys), 0, image.shape[0] - 1).astype(int)
    before = np.concatenate([ys[:1], ys[:-1]])
    top = np.minimum(ys, before)
    lengths = np.abs(ys - before) + 1
    # Rows and columns of every pixel in the vertical run at each column.
    columns = np.repeat(np.arange(len(ys)), lengths)
    starts = np.repeat(np.cumsum(lengths) - lengths, lengths)
    rows = np.repeat(top, lengths) + np.arange(lengths.sum()) - starts
    image[rows, columns] = _rgb(colour)


def _rgb(colour: str) -> tuple[int, int, int]:
    return int(colour[1:3], 16), int(colour[3:5], 16), int(colour[5:7], 16)


def _blank(height: int, width: int) -> np.ndarray:
    pixel = bytes(_rgb(PANEL))
    return np.frombuffer(bytearray(pixel * (height * width)), dtype=np.uint8
                         ).reshape(height, width, 3)


def _show(photo: tk.PhotoImage, image: np.ndarray) -> None:
    h, w = image.shape[:2]
    photo.configure(data=b"P6 %d %d 255\n" % (w, h) + image.tobytes())


def _hex(rgb) -> str:
    return "#%02x%02x%02x" % tuple(int(max(0, min(255, c))) for c in rgb)


class AudioVisualiser(tk.Tk):
    def __init__(self, source: AudioSource, auto_connect: bool = False) -> None:
        super().__init__()
        self.title("MOI Lights - audio input & beat detection")
        self.configure(bg=BG)
        style = ttk.Style(self)
        if "clam" in style.theme_names():
            style.theme_use("clam")
        style.configure("Dark.TFrame", background=BG)
        style.configure("Dark.TLabel", background=BG, foreground=FG)

        self.source: AudioSource | None = None
        self.engine: LightEngine | None = None
        self.frame: AudioFrame | None = None
        self.flash = 0.0
        self.hue = 0.0
        self.peaks = np.zeros(SPECTRUM_BARS)
        self.flux_hist: deque = deque()
        self.beat_times: deque = deque()
        self.onset_times: deque = deque()
        self.last_data = time.monotonic()
        self.universe = Universe()
        self.show = LightShow(self.universe)
        self.fixtures = build_fixtures()[:7]  # row 2 mirrors row 1
        self.output: DmxOutput | None = None
        self.auto_connect = auto_connect
        self.next_connect = 0.0
        self.audio_retry_at: float | None = None
        self.next_draw = 0.0
        self.next_stats = time.monotonic() + STATS_SECONDS
        self.draws = 0
        self.draw_parts: dict[str, float] = {}  # seconds spent per part of the window
        self.draw_seconds = 0.0

        self._build()
        self._bind_keys()
        self.protocol("WM_DELETE_WINDOW", self._close)
        self._set_source(source)
        self.after(FRAME_MS, self._tick)

    # ---- layout ------------------------------------------------------
    def _build(self) -> None:
        top = ttk.Frame(self, padding=8, style="Dark.TFrame")
        top.pack(fill="x")
        ttk.Label(top, text="Input:", style="Dark.TLabel").pack(side="left")
        self.source_var = tk.StringVar()
        combo = ttk.Combobox(top, textvariable=self.source_var, state="readonly",
                             values=[*SOURCES, "WAV file..."], width=28)
        combo.pack(side="left", padx=6)
        combo.bind("<<ComboboxSelected>>", self._source_chosen)
        ttk.Label(top, text="Sensitivity", style="Dark.TLabel").pack(side="left", padx=(16, 4))
        self.sens_var = tk.DoubleVar(value=1.5)
        ttk.Scale(top, from_=3.0, to=0.5, variable=self.sens_var, length=160,
                  command=self._sens_changed).pack(side="left")
        self.sens_label = ttk.Label(top, text="1.5", width=4, style="Dark.TLabel")
        self.sens_label.pack(side="left", padx=4)
        self.graphs_var = tk.BooleanVar(value=True)
        tk.Checkbutton(top, text="Graphs", variable=self.graphs_var, bg=BG, fg=FG,
                       selectcolor=PANEL, activebackground=BG, activeforeground=FG,
                       highlightthickness=0).pack(side="left", padx=(8, 0))
        self.status = ttk.Label(top, text="", style="Dark.TLabel", foreground=DIM)
        self.status.pack(side="left", padx=12)

        self._build_output_bar()
        self._build_mode_bar()

        row = tk.Frame(self, bg=BG)
        row.pack(fill="x", padx=8)
        # Beat lamp + BPM
        self.lamp = tk.Canvas(row, width=200, height=200, bg=PANEL, highlightthickness=0)
        self.lamp.pack(side="left")
        self.lamp_dot = self.lamp.create_oval(40, 22, 160, 142, fill="#000", outline="#333", width=2)
        self.bpm_text = self.lamp.create_text(100, 162, text="--- BPM", fill=FG,
                                              font=("TkDefaultFont", 16, "bold"))
        self.info_text = self.lamp.create_text(100, 186, text="", fill=DIM,
                                               font=("TkDefaultFont", 9))
        # Spectrum
        # The graphs are drawn into images: on the Pi, sending each line and
        # bar to the screen separately took up to half a second per graph.
        self.spec = tk.Canvas(row, width=520, height=200, bg=PANEL, highlightthickness=0)
        self.spec_image = self._graph_image(self.spec)
        self.spec.pack(side="left", padx=8)
        self.spec.create_text(8, 8, anchor="nw", text="Spectrum 40 Hz - 16 kHz",
                              fill=DIM, font=("TkDefaultFont", 9))
        # Band meters
        self.bandc = tk.Canvas(row, width=180, height=200, bg=PANEL, highlightthickness=0)
        self.bandc.pack(side="left")
        self.band_bars = {}
        for i, (name, colour) in enumerate(BAND_COLOURS.items()):
            x = 20 + i * 55
            self.bandc.create_rectangle(x, 20, x + 35, 175, outline="#333")
            self.band_bars[name] = self.bandc.create_rectangle(x + 1, 175, x + 35, 175,
                                                               fill=colour, outline="")
            self.bandc.create_text(x + 17, 188, text=name, fill=DIM, font=("TkDefaultFont", 9))

        # Waveform
        self.wave = tk.Canvas(self, width=916, height=90, bg=PANEL, highlightthickness=0)
        self.wave_image = self._graph_image(self.wave)
        self.wave.pack(padx=8, pady=(8, 0))
        self.wave.create_text(8, 6, anchor="nw", text="Waveform", fill=DIM, font=("TkDefaultFont", 9))

        # Onset graph
        self.onset = tk.Canvas(self, width=916, height=150, bg=PANEL, highlightthickness=0)
        self.onset_image = self._graph_image(self.onset)
        self.onset.pack(padx=8, pady=8)
        self.onset.create_text(8, 6, anchor="nw", fill=DIM, font=("TkDefaultFont", 9),
                               text=f"Kick onset (white) vs threshold (red). Grey ticks = raw hits, red lines = tracked beats; last {HISTORY_SECONDS:.0f} s")

        # Light preview
        self.lights = tk.Canvas(self, width=916, height=80, bg=PANEL, highlightthickness=0)
        self.lights.pack(padx=8, pady=(0, 8))
        self.lights.create_text(8, 6, anchor="nw", text="Light preview: exactly what is sent to the 7 fixture addresses (row 2 mirrors row 1)",
                                fill=DIM, font=("TkDefaultFont", 9))
        self.light_dots = []
        self.light_colours: list[str] = []
        for i in range(7):
            cx = 916 / 7 * (i + 0.5)
            self.light_colours.append("")
            self.light_dots.append((cx, self.lights.create_oval(cx - 22, 28, cx + 22, 72, fill="#000", outline="#333")))

    @staticmethod
    def _graph_image(canvas: tk.Canvas) -> tk.PhotoImage:
        """An image filling the canvas, behind anything created after it."""
        photo = tk.PhotoImage(master=canvas, width=int(canvas["width"]), height=int(canvas["height"]))
        canvas.create_image(0, 0, anchor="nw", image=photo)
        return photo

    def _build_output_bar(self) -> None:
        bar = ttk.Frame(self, padding=(8, 0, 8, 8), style="Dark.TFrame")
        bar.pack(fill="x")
        ttk.Label(bar, text="Effect:", style="Dark.TLabel").pack(side="left")
        self.effect_var = tk.StringVar(value=self.show.effect)
        eff = ttk.Combobox(bar, textvariable=self.effect_var, values=EFFECTS,
                           state="readonly", width=8)
        eff.pack(side="left", padx=6)
        eff.bind("<<ComboboxSelected>>", lambda _e: self._set_effect(self.effect_var.get()))
        ttk.Label(bar, text="Brightness", style="Dark.TLabel").pack(side="left", padx=(12, 4))
        self.bright_var = tk.DoubleVar(value=100)
        ttk.Scale(bar, from_=0, to=100, variable=self.bright_var, length=120,
                  command=lambda v: self._set_brightness(float(v))
                  ).pack(side="left")
        ttk.Label(bar, text="DMX port:", style="Dark.TLabel").pack(side="left", padx=(20, 4))
        self.port_var = tk.StringVar()
        self.port_combo = ttk.Combobox(bar, textvariable=self.port_var, width=13,
                                       state="readonly", postcommand=self._refresh_ports)
        self.port_combo.pack(side="left")
        self.port_combo.bind("<<ComboboxSelected>>", self._port_chosen)
        self.adapter_var = tk.StringVar(value="open")
        ttk.Combobox(bar, textvariable=self.adapter_var, values=ADAPTER_TYPES,
                     width=5, state="readonly").pack(side="left", padx=4)
        self.connect_btn = ttk.Button(bar, text="Connect lights", command=self._toggle_output)
        self.connect_btn.pack(side="left", padx=4)
        self.out_status = ttk.Label(bar, text="Lights not connected",
                                    style="Dark.TLabel", foreground=DIM)
        self.out_status.pack(side="left", padx=8)
        self._refresh_ports()

    def _build_mode_bar(self) -> None:
        bar = ttk.Frame(self, padding=(8, 0, 8, 8), style="Dark.TFrame")
        bar.pack(fill="x")
        self.house_btn = tk.Button(bar, width=22, command=self._toggle_house_lights,
                                   relief="flat", highlightthickness=0)
        self.house_btn.pack(side="left", ipady=2)
        self.keys_label = ttk.Label(bar, text=KEYS_HELP, style="Dark.TLabel", foreground=DIM)
        self.keys_label.pack(side="left", padx=12)
        self.house_look: tuple | None = None
        self._update_house_button()

    # ---- macro pad keys ----------------------------------------------
    def _bind_keys(self) -> None:
        # Bound to the window, so they work whichever control was last clicked,
        # but not while typing in another window such as the file dialog.
        self.keys = {
            "a": self._toggle_house_lights,
            "b": lambda: self._step_effect(-1),
            "c": lambda: self._step_effect(1),
            "1": lambda: self._step_brightness(-BRIGHTNESS_STEP),
            "3": lambda: self._step_brightness(BRIGHTNESS_STEP),
        }
        self.held: dict[int, str | None] = {}  # keycode -> pending release timer
        self.bind("<KeyPress>", self._key_pressed)
        self.bind("<KeyRelease>", self._key_released)
        self.bind("<FocusOut>", lambda _e: self.held.clear())
        self.has_keys = True
        self.focus_until = time.monotonic() + FOCUS_SECONDS
        self.focus_force()

    def _key_pressed(self, event) -> None:
        key = event.char.lower()  # caps lock doesn't matter
        if key not in self.keys:
            return
        repeat = event.keycode in self.held
        timer = self.held.get(event.keycode)
        if timer:
            self.after_cancel(timer)
        self.held[event.keycode] = None
        # The knob may send clicks faster than KEY_RELEASE_MS: count them all.
        if not repeat or key in "13":
            self.keys[key]()

    def _key_released(self, event) -> None:
        code = event.keycode
        if code in self.held:
            self.held[code] = self.after(KEY_RELEASE_MS, lambda: self.held.pop(code, None))

    def _focus_tick(self, now: float) -> None:
        """Say so when the keys can't reach the app; --connect also asks for them."""
        has_keys = bool(self.tk.call("focus"))
        if not has_keys and self.auto_connect and now < self.focus_until:
            self.focus_force()
        if has_keys != self.has_keys:
            self.has_keys = has_keys
            self.keys_label.configure(
                text=KEYS_HELP if has_keys else "Click this window to use the macro pad keys",
                foreground=DIM if has_keys else "#ffd24d")

    def _set_effect(self, name: str) -> None:
        self.show.effect = name
        self.effect_var.set(name)

    def _step_effect(self, step: int) -> None:
        """Up (-1) or down (+1) the effect list, wrapping round at the ends."""
        self._set_effect(EFFECTS[(EFFECTS.index(self.show.effect) + step) % len(EFFECTS)])

    def _set_brightness(self, percent: float) -> None:
        percent = max(0.0, min(100.0, percent))
        self.show.brightness = percent / 100
        self.bright_var.set(percent)

    def _step_brightness(self, step: float) -> None:
        self._set_brightness(self.bright_var.get() + step)

    def _toggle_house_lights(self) -> None:
        self.show.toggle_house_lights()
        self._update_house_button()

    def _update_house_button(self) -> None:
        """Follow the show, so the button is right whatever switched the lights."""
        if self.show.house_lights:
            look = ("House lights: ON", "#ffffff", "#000000")
        elif self.show.house_waiting:
            look = ("House lights: off on beat", "#ffd24d", "#000000")
        else:
            look = ("House lights: OFF", "#2a2c34", FG)
        if look != self.house_look:
            self.house_look = look
            text, bg, fg = look
            self.house_btn.configure(text=text, bg=bg, fg=fg,
                                     activebackground=bg, activeforeground=fg)

    def _refresh_ports(self) -> None:
        try:
            ports = [p for p, _ in list_ports()]
        except ImportError:
            self.out_status.configure(text="pyserial not installed")
            return
        self.port_combo.configure(values=ports)
        if ports and self.port_var.get() not in ports:
            self.port_var.set(ports[0])
            self._port_chosen()

    def _port_chosen(self, _e=None) -> None:
        if self.port_var.get():
            self.adapter_var.set(guess_adapter(self.port_var.get()))

    def _toggle_output(self) -> None:
        self.auto_connect = False  # a click takes over from --connect
        if self.output:
            self.output.stop()
            self.output = None
            self.connect_btn.configure(text="Connect lights")
            self.out_status.configure(text="Disconnected (sent blackout)")
            return
        if not self.port_var.get():
            self.out_status.configure(text="No DMX port found")
            return
        self._connect()

    def _auto_connect_tick(self, now: float) -> None:
        """--connect: keep (re)connecting until the DMX cable is there."""
        if not self.auto_connect or self.output or now < self.next_connect:
            return
        self.next_connect = now + RECONNECT_SECONDS
        try:
            port = find_dmx_port()
        except ImportError:
            self.out_status.configure(text="pyserial not installed")
            return
        if port is None:
            self.out_status.configure(text="Looking for the DMX cable...")
            return
        self.port_var.set(port)
        self._port_chosen()
        self._connect()

    def _connect(self) -> None:
        try:
            out = DmxOutput(self.port_var.get(), self.adapter_var.get(),
                            get_frame=self.universe.as_bytes)
            out.start()
        except Exception as exc:
            self.out_status.configure(text=f"Error: {exc}"[:70])
            return
        self.output = out
        self.connect_btn.configure(text="Disconnect")

    # ---- source handling --------------------------------------------
    def _set_source(self, source: AudioSource) -> None:
        if self.engine:
            self.engine.stop()
        if self.source:
            self.source.stop()
        self.source = source
        self.engine = LightEngine(source, self.show, self.sens_var.get())
        self.flux_hist.clear()
        self.beat_times.clear()
        self.onset_times.clear()
        self.frame = None
        self.last_data = time.monotonic()
        self.audio_retry_at = None
        label = next((k for k, v in SOURCES.items() if isinstance(source, v)), "WAV file...")
        self.source_var.set(label)
        source.start()
        self.engine.start()

    def _source_chosen(self, _event=None) -> None:
        choice = self.source_var.get()
        if choice == "WAV file...":
            path = filedialog.askopenfilename(filetypes=[("WAV audio", "*.wav")])
            if not path:
                return
            try:
                self._set_source(WavSource(path))
            except Exception as exc:
                self.status.configure(text=f"Could not open file: {exc}")
            return
        self._set_source(SOURCES[choice]())

    def _audio_retry_tick(self, now: float) -> None:
        """Reopen a live input that failed (e.g. sound system still starting
        at boot) or, on Linux, stopped delivering (converter unplugged)."""
        src = self.source
        if not isinstance(src, (AutoSource, LoopbackSource, MicSource)):
            return
        # Windows loopback is silent while nothing plays, so that is no stall.
        stalled = (sys.platform.startswith("linux")
                   and now - self.last_data > AUDIO_RETRY_SECONDS)
        if src.error and self.audio_retry_at is None:
            self.audio_retry_at = now + AUDIO_RETRY_SECONDS
        if stalled or (self.audio_retry_at is not None and now >= self.audio_retry_at):
            src.stop(timeout=0)  # may be stuck waiting for audio
            self.source = None
            self._set_source(type(src)())

    def _sens_changed(self, _v=None) -> None:
        s = round(self.sens_var.get(), 1)
        self.sens_label.configure(text=f"{s:.1f}")
        if self.engine:
            self.engine.detector.sensitivity = s

    def _close(self) -> None:
        if self.output:
            self.output.stop()
        if self.engine:
            self.engine.stop()
        if self.source:
            self.source.stop()
        self.destroy()

    # ---- animation ---------------------------------------------------
    def _tick(self) -> None:
        # The lights run on the engine's thread; this only shows its results.
        beat = False
        if self.engine:
            while self.engine.frames:
                f = self.engine.frames.popleft()
                beat |= f.beat
                self.frame = f
                self.flux_hist.append((f.time, f.flux, f.threshold))
                if f.beat:
                    self.beat_times.append(f.time)
                if f.onset:
                    self.onset_times.append(f.time)
            self.last_data = self.engine.last_data
        if beat:
            self.flash = 1.0
            self.hue = (self.hue + 0.13) % 1.0
        now = time.monotonic()
        self._auto_connect_tick(now)
        self._audio_retry_tick(now)
        self._focus_tick(now)
        if now >= self.next_draw:
            self._draw()
            done = time.monotonic()
            self.draws += 1
            self.draw_seconds += done - now
            self.next_draw = done + (done - now) * (1 / MAX_DRAW_SHARE - 1)
        self.flash *= 0.85
        self._update_status()
        self._update_house_button()
        self._update_output_status()
        self._log_stats(now)
        self.after(FRAME_MS, self._tick)

    def _log_stats(self, now: float) -> None:
        """--connect: one line a minute for moi_lights.log on the Pi."""
        if now < self.next_stats:
            return
        self.next_stats = now + STATS_SECONDS
        if self.auto_connect and self.engine:
            s = self.engine.take_stats()
            print(f"{time.strftime('%H:%M:%S')} {self.source.name}: "
                  f"now {self._level_text()}, loudest {_db(s['max_rms'])}, "
                  f"audio {s['blocks'] / STATS_SECONDS:.0f} blocks/s, "
                  f"{s['ms_per_block']:.1f} ms each, backlog up to {s['max_backlog']}; "
                  f"drawing {self.draws / STATS_SECONDS:.0f}/s, "
                  f"{1000 * self.draw_seconds / max(1, self.draws):.0f} ms each ("
                  + " ".join(f"{k} {1000 * v / max(1, self.draws):.0f}"
                             for k, v in self.draw_parts.items()) + "); "
                  f"keys {'ready' if self.has_keys else 'NOT reaching the app'}; "
                  f"DMX frames {self.output.frames_sent if self.output else 0}", flush=True)
        self.draws, self.draw_seconds = 0, 0.0
        self.draw_parts.clear()

    def _update_output_status(self) -> None:
        out = self.output
        if not out:
            return
        if out.error:
            self.out_status.configure(text=f"Error: {out.error}"[:70])
            out.stop(blackout=False)  # frees the port for a reconnect
            self.output = None
            self.connect_btn.configure(text="Connect lights")
        else:
            self.out_status.configure(text=f"Sending to {out.port} ({out.frames_sent} frames)")

    def _level_text(self) -> str:
        """The input level, or with several inputs "IN1 -52 dB | IN2* -12 dB" (* = in use)."""
        levels = self.source.input_levels() if isinstance(self.source, AutoSource) else []
        if len(levels) > 1:
            return " | ".join(f"IN{n}{'*' if used else ''} "
                              + ("failed" if level is None else _db(level))
                              for n, level, used in levels)
        return _db(self.frame.rms) if self.frame else ""

    def _update_status(self) -> None:
        src = self.source
        if src is None:
            return
        if src.error or (self.engine and self.engine.error):
            text = src.error or self.engine.error
        elif time.monotonic() - self.last_data > 1.0:
            text = f"{src.name}: waiting for audio..."
        else:
            text = f"{self._level_text()}  {src.name}"
        self.status.configure(text=text[:90])

    def _draw(self) -> None:
        parts = [self._draw_lights]
        if self.frame is not None:
            parts.append(self._draw_lamp)
            if self.graphs_var.get():
                parts += [self._draw_spectrum, self._draw_bands, self._draw_wave, self._draw_onset]
        for part in parts:
            start = time.monotonic()
            part()
            self.update_idletasks()  # really draw it now, so it is timed
            name = part.__name__.replace("_draw_", "")
            self.draw_parts[name] = self.draw_parts.get(name, 0.0) + time.monotonic() - start

    def _draw_lights(self) -> None:
        # light preview: simulate the fixtures from the DMX values we send
        t = time.monotonic()
        for i, (fx, (cx, dot)) in enumerate(zip(self.fixtures, self.light_dots)):
            colour = _hex(output_colour(self.universe.fixture_values(fx), t))
            if colour != self.light_colours[i]:
                self.light_colours[i] = colour
                self.lights.itemconfigure(dot, fill=colour)

    def _draw_lamp(self) -> None:
        f = self.frame
        rgb = colorsys.hsv_to_rgb(self.hue, 0.8, 1.0)
        self.lamp.itemconfigure(self.lamp_dot, fill=_hex([c * 255 * self.flash for c in rgb]))
        conf = f.bpm_confidence
        self.lamp.itemconfigure(self.bpm_text, text=f"{f.bpm:5.1f} BPM" if f.bpm else "--- BPM",
                                fill=FG if conf > 0.2 else DIM)
        self.lamp.itemconfigure(self.info_text,
                                text=("No music: lights white" if self.show.idle
                                      else ("LOCKED" if f.locked else "searching...")
                                      + f"   conf {conf:.0%}"),
                                fill="#7fd4a0" if f.locked and not self.show.idle else DIM)

    def _draw_spectrum(self) -> None:
        f = self.frame
        h, w = 200, 520
        self.peaks = np.maximum(self.peaks * 0.97, f.spectrum)
        image = _blank(h, w)
        bw = w / SPECTRUM_BARS
        for i, (v, p) in enumerate(zip(f.spectrum, self.peaks)):
            x0, x1 = round(i * bw + 2), round((i + 1) * bw - 2)
            image[int(h - v * (h - 24)):, x0:x1] = _rgb(ACCENT)
            y = min(h - 1, int(h - p * (h - 24)))
            image[y, x0:x1] = _rgb(FG)
        _show(self.spec_image, image)

    def _draw_bands(self) -> None:
        f = self.frame
        for i, (name, item) in enumerate(self.band_bars.items()):
            x = 20 + i * 55
            v = min(1.0, f.bands[name])
            self.bandc.coords(item, x + 1, 175 - v * 154, x + 35, 175)

    def _draw_wave(self) -> None:
        f = self.frame
        image = _blank(90, 916)
        idx = np.linspace(0, len(f.waveform) - 1, 916).astype(int)
        _plot(image, 45 - np.clip(f.waveform[idx], -1, 1) * 40, "#7fd4a0")
        _show(self.wave_image, image)

    def _draw_onset(self) -> None:
        now = self.frame.time
        while self.flux_hist and self.flux_hist[0][0] < now - HISTORY_SECONDS:
            self.flux_hist.popleft()
        while self.beat_times and self.beat_times[0] < now - HISTORY_SECONDS:
            self.beat_times.popleft()
        while self.onset_times and self.onset_times[0] < now - HISTORY_SECONDS:
            self.onset_times.popleft()
        image = _blank(150, 916)
        columns = np.arange(916)
        for times, y0, y1, colour in ((self.onset_times, 130, 150, DIM),
                                      (self.beat_times, 22, 128, BEAT)):
            for t in times:
                x = min(914, max(0, int(916 - (now - t) / HISTORY_SECONDS * 916)))
                image[y0:y1, x:x + 2] = _rgb(colour)
        if len(self.flux_hist) > 2:
            arr = np.array(self.flux_hist)
            thr = np.where(np.isfinite(arr[:, 2]), arr[:, 2], 0.0)
            top = max(arr[:, 1].max(), thr.max(), 0.1) * 1.1
            xs = 916 - (now - arr[:, 0]) / HISTORY_SECONDS * 916
            _plot(image, 145 - np.interp(columns, xs, thr) / top * 120, "#b04040")
            _plot(image, 145 - np.interp(columns, xs, arr[:, 1]) / top * 120, FG)
        _show(self.onset_image, image)


def main(argv=None) -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    g = p.add_mutually_exclusive_group()
    g.add_argument("--demo", action="store_true", help="synthetic 128 BPM loop")
    g.add_argument("--mic", action="store_true", help="default microphone")
    g.add_argument("--loopback", action="store_true", help="what this computer is playing")
    g.add_argument("--wav", metavar="FILE", help="play a .wav file through the detector")
    p.add_argument("--connect", action="store_true",
                   help="find the DMX cable and connect to the lights, and reconnect if it drops")
    args = p.parse_args(argv)
    if args.demo:
        source: AudioSource = DemoSource()
    elif args.mic:
        source = MicSource()
    elif args.wav:
        source = WavSource(args.wav)
    elif args.loopback:
        source = LoopbackSource()
    else:
        source = default_source()
    AudioVisualiser(source, auto_connect=args.connect).mainloop()


if __name__ == "__main__":
    main()
