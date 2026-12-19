"""Audio input visualiser and beat-detection test bench.

Run with:  python run_audio_visualiser.py            (loopback: what's playing)
           python run_audio_visualiser.py --demo     (synthetic 128 BPM loop)
           python run_audio_visualiser.py --mic      (default microphone)
           python run_audio_visualiser.py --wav song.wav

Shows the spectrum, bass/mid/high levels, waveform, the kick onset
signal against its adaptive threshold, detected beats and BPM, plus a
7-light preview that flashes on each beat.
"""

from __future__ import annotations

import argparse
import colorsys
import queue
import time
import tkinter as tk
from collections import deque
from tkinter import filedialog, ttk

import numpy as np

from .audio import (AudioSource, DemoSource, LoopbackSource, MicSource,
                    WavSource)
from .beat import SPECTRUM_BARS, AudioFrame, BeatDetector

FRAME_MS = 30
BG = "#111216"
PANEL = "#08080a"
FG = "#d8d8de"
DIM = "#6b6b75"
ACCENT = "#4da3ff"
BEAT = "#ff5d5d"
BAND_COLOURS = {"bass": "#ff5d5d", "mid": "#ffd24d", "high": "#4da3ff"}
HISTORY_SECONDS = 6.0

SOURCES = {
    "Loopback (what's playing)": LoopbackSource,
    "Microphone": MicSource,
    "Demo loop (128 BPM)": DemoSource,
}


def _hex(rgb) -> str:
    return "#%02x%02x%02x" % tuple(int(max(0, min(255, c))) for c in rgb)


class AudioVisualiser(tk.Tk):
    def __init__(self, source: AudioSource) -> None:
        super().__init__()
        self.title("MOI Lights - audio input & beat detection")
        self.configure(bg=BG)
        style = ttk.Style(self)
        if "clam" in style.theme_names():
            style.theme_use("clam")
        style.configure("Dark.TFrame", background=BG)
        style.configure("Dark.TLabel", background=BG, foreground=FG)

        self.source: AudioSource | None = None
        self.detector: BeatDetector | None = None
        self.frame: AudioFrame | None = None
        self.flash = 0.0
        self.hue = 0.0
        self.peaks = np.zeros(SPECTRUM_BARS)
        self.flux_hist: deque = deque()
        self.beat_times: deque = deque()
        self.last_data = time.monotonic()

        self._build()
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
                             values=[*SOURCES, "WAV file..."], width=26)
        combo.pack(side="left", padx=6)
        combo.bind("<<ComboboxSelected>>", self._source_chosen)
        ttk.Label(top, text="Sensitivity", style="Dark.TLabel").pack(side="left", padx=(16, 4))
        self.sens_var = tk.DoubleVar(value=1.5)
        ttk.Scale(top, from_=3.0, to=0.5, variable=self.sens_var, length=160,
                  command=self._sens_changed).pack(side="left")
        self.sens_label = ttk.Label(top, text="1.5", width=4, style="Dark.TLabel")
        self.sens_label.pack(side="left", padx=4)
        self.status = ttk.Label(top, text="", style="Dark.TLabel", foreground=DIM)
        self.status.pack(side="left", padx=12)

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
        self.spec = tk.Canvas(row, width=520, height=200, bg=PANEL, highlightthickness=0)
        self.spec.pack(side="left", padx=8)
        self.spec.create_text(8, 8, anchor="nw", text="Spectrum 40 Hz - 16 kHz",
                              fill=DIM, font=("TkDefaultFont", 9))
        bw = 520 / SPECTRUM_BARS
        self.bars, self.peak_marks = [], []
        for i in range(SPECTRUM_BARS):
            x0, x1 = i * bw + 2, (i + 1) * bw - 2
            self.bars.append(self.spec.create_rectangle(x0, 200, x1, 200, fill=ACCENT, outline=""))
            self.peak_marks.append(self.spec.create_line(x0, 200, x1, 200, fill=FG))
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
        self.wave.pack(padx=8, pady=(8, 0))
        self.wave.create_text(8, 6, anchor="nw", text="Waveform", fill=DIM, font=("TkDefaultFont", 9))
        self.wave_line = self.wave.create_line(0, 45, 916, 45, fill="#7fd4a0")

        # Onset graph
        self.onset = tk.Canvas(self, width=916, height=150, bg=PANEL, highlightthickness=0)
        self.onset.pack(padx=8, pady=8)
        self.onset.create_text(8, 6, anchor="nw", fill=DIM, font=("TkDefaultFont", 9),
                               text=f"Kick onset (white) vs threshold (red dashed), beats marked; last {HISTORY_SECONDS:.0f} s")
        self.flux_line = self.onset.create_line(0, 150, 1, 150, fill=FG)
        self.thr_line = self.onset.create_line(0, 150, 1, 150, fill=BEAT, dash=(4, 3))
        self.beat_marks: list[int] = []

        # Light preview
        self.lights = tk.Canvas(self, width=916, height=80, bg=PANEL, highlightthickness=0)
        self.lights.pack(padx=8, pady=(0, 8))
        self.lights.create_text(8, 6, anchor="nw", text="Light preview: flashes on beat, colour steps each beat, bass sets size",
                                fill=DIM, font=("TkDefaultFont", 9))
        self.light_dots = []
        for i in range(7):
            cx = 916 / 7 * (i + 0.5)
            self.light_dots.append((cx, self.lights.create_oval(cx - 22, 28, cx + 22, 72, fill="#000", outline="#333")))

    # ---- source handling --------------------------------------------
    def _set_source(self, source: AudioSource) -> None:
        if self.source:
            self.source.stop()
        self.source = source
        self.detector = BeatDetector(source.sample_rate, source.block_size, self.sens_var.get())
        self.flux_hist.clear()
        self.beat_times.clear()
        self.frame = None
        self.last_data = time.monotonic()
        label = next((k for k, v in SOURCES.items() if isinstance(source, v)), "WAV file...")
        self.source_var.set(label)
        source.start()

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

    def _sens_changed(self, _v=None) -> None:
        s = round(self.sens_var.get(), 1)
        self.sens_label.configure(text=f"{s:.1f}")
        if self.detector:
            self.detector.sensitivity = s

    def _close(self) -> None:
        if self.source:
            self.source.stop()
        self.destroy()

    # ---- animation ---------------------------------------------------
    def _tick(self) -> None:
        got = False
        beat = False
        if self.source and self.detector:
            while True:
                try:
                    block = self.source.blocks.get_nowait()
                except queue.Empty:
                    break
                got = True
                f = self.detector.process(block)
                beat |= f.beat
                self.frame = f
                self.flux_hist.append((f.time, f.flux, f.threshold))
                if f.beat:
                    self.beat_times.append(f.time)
        if got:
            self.last_data = time.monotonic()
        if beat:
            self.flash = 1.0
            self.hue = (self.hue + 0.13) % 1.0
        self._draw()
        self.flash *= 0.85
        self._update_status()
        self.after(FRAME_MS, self._tick)

    def _update_status(self) -> None:
        src = self.source
        if src is None:
            return
        if src.error:
            text = src.error
        elif time.monotonic() - self.last_data > 1.0:
            text = f"{src.name}: waiting for audio..."
        else:
            text = src.name
        self.status.configure(text=text[:90])

    def _draw(self) -> None:
        f = self.frame
        if f is None:
            return
        # beat lamp
        rgb = colorsys.hsv_to_rgb(self.hue, 0.8, 1.0)
        self.lamp.itemconfigure(self.lamp_dot, fill=_hex([c * 255 * self.flash for c in rgb]))
        conf = f.bpm_confidence
        self.lamp.itemconfigure(self.bpm_text, text=f"{f.bpm:5.1f} BPM" if f.bpm else "--- BPM",
                                fill=FG if conf > 0.2 else DIM)
        self.lamp.itemconfigure(self.info_text,
                                text=f"confidence {conf:.0%}   beats {f.beat_count}")
        # spectrum
        h = 200
        self.peaks = np.maximum(self.peaks * 0.97, f.spectrum)
        bw = 520 / SPECTRUM_BARS
        for i, (v, p) in enumerate(zip(f.spectrum, self.peaks)):
            x0, x1 = i * bw + 2, (i + 1) * bw - 2
            self.spec.coords(self.bars[i], x0, h - v * (h - 24), x1, h)
            y = h - p * (h - 24)
            self.spec.coords(self.peak_marks[i], x0, y, x1, y)
        # bands
        for i, (name, item) in enumerate(self.band_bars.items()):
            x = 20 + i * 55
            v = min(1.0, f.bands[name])
            self.bandc.coords(item, x + 1, 175 - v * 154, x + 35, 175)
        # waveform
        wav = f.waveform
        idx = np.linspace(0, len(wav) - 1, 300).astype(int)
        xs = np.linspace(0, 916, 300)
        ys = 45 - np.clip(wav[idx], -1, 1) * 40
        self.wave.coords(self.wave_line, *np.column_stack([xs, ys]).ravel())
        # onset graph
        now = f.time
        while self.flux_hist and self.flux_hist[0][0] < now - HISTORY_SECONDS:
            self.flux_hist.popleft()
        while self.beat_times and self.beat_times[0] < now - HISTORY_SECONDS:
            self.beat_times.popleft()
        if len(self.flux_hist) > 2:
            arr = np.array(self.flux_hist)
            thr = np.where(np.isfinite(arr[:, 2]), arr[:, 2], 0.0)
            top = max(arr[:, 1].max(), thr.max(), 0.1) * 1.1
            xs = 916 - (now - arr[:, 0]) / HISTORY_SECONDS * 916
            self.onset.coords(self.flux_line, *np.column_stack([xs, 145 - arr[:, 1] / top * 120]).ravel())
            self.onset.coords(self.thr_line, *np.column_stack([xs, 145 - thr / top * 120]).ravel())
        for m in self.beat_marks:
            self.onset.delete(m)
        self.beat_marks = []
        for bt in self.beat_times:
            x = 916 - (now - bt) / HISTORY_SECONDS * 916
            self.beat_marks.append(self.onset.create_line(x, 22, x, 150, fill=BEAT, width=2))
        # light preview
        size = 12 + 10 * min(1.0, f.bands["bass"])
        level = 0.15 + 0.85 * self.flash
        for i, (cx, dot) in enumerate(self.light_dots):
            c = colorsys.hsv_to_rgb((self.hue + i * 0.03) % 1.0, 1.0, level)
            self.lights.coords(dot, cx - size, 50 - size, cx + size, 50 + size)
            self.lights.itemconfigure(dot, fill=_hex([v * 255 for v in c]))


def main(argv=None) -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    g = p.add_mutually_exclusive_group()
    g.add_argument("--demo", action="store_true", help="synthetic 128 BPM loop")
    g.add_argument("--mic", action="store_true", help="default microphone")
    g.add_argument("--wav", metavar="FILE", help="play a .wav file through the detector")
    args = p.parse_args(argv)
    if args.demo:
        source: AudioSource = DemoSource()
    elif args.mic:
        source = MicSource()
    elif args.wav:
        source = WavSource(args.wav)
    else:
        source = LoopbackSource()
    AudioVisualiser(source).mainloop()


if __name__ == "__main__":
    main()
