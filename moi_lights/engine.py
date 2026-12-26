"""Runs the lights on their own thread: audio blocks -> beats -> DMX values.

Keeping this away from the GUI means a slow screen (the Pi) never delays
the lights. The GUI only reads the results: it drains `frames` to draw
them, and shows `error` and the numbers from `take_stats()`.
"""

from __future__ import annotations

import queue
import threading
import time
from collections import deque

from .audio import AudioSource
from .beat import AudioFrame, BeatDetector
from .show import LightShow

IDLE_TICK = 0.03       # seconds between light updates while no audio arrives
NO_AUDIO_AFTER = 1.0   # seconds without audio before the show is told so
FRAMES_KEPT = 300      # analysis results kept for the GUI (~7 s)


class LightEngine:
    def __init__(self, source: AudioSource, show: LightShow,
                 sensitivity: float = 1.5) -> None:
        self.source = source
        self.show = show
        self.detector = BeatDetector(source.sample_rate, source.block_size, sensitivity)
        self.frames: deque[AudioFrame] = deque(maxlen=FRAMES_KEPT)
        self.last_data = time.monotonic()
        self.error: str | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._reset_stats()

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)

    def _reset_stats(self) -> None:
        self._blocks = 0
        self._busy = 0.0
        self._max_backlog = 0
        self._max_rms = 0.0

    def take_stats(self) -> dict[str, float]:
        """Totals since the last call: how much work, how far behind, how loud."""
        stats = {
            "blocks": self._blocks,
            "ms_per_block": 1000 * self._busy / max(1, self._blocks),
            "max_backlog": self._max_backlog,
            "max_rms": self._max_rms,
        }
        self._reset_stats()
        return stats

    def _run(self) -> None:
        try:
            frame = None
            last = time.monotonic()
            while not self._stop.is_set():
                try:
                    block = self.source.blocks.get(timeout=IDLE_TICK)
                except queue.Empty:
                    block = None
                now = time.monotonic()
                beat = False
                if block is not None:
                    self._max_backlog = max(self._max_backlog, self.source.blocks.qsize())
                    frame = self.detector.process(block)
                    beat = frame.beat
                    self.last_data = now
                    self.frames.append(frame)
                    self._max_rms = max(self._max_rms, frame.rms)
                live = frame if now - self.last_data < NO_AUDIO_AFTER else None
                self.show.update(live, beat, now - last)
                last = now
                if block is not None:
                    self._blocks += 1
                    self._busy += time.monotonic() - now
        except Exception as exc:  # shown in the GUI status bar
            self.error = f"{type(exc).__name__}: {exc}"
