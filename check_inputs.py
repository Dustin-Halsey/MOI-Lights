"""Find the sound input that has music on it, and save it for the lights app.

Run by pi_audio_test.sh, with a song playing. Records from each input with
the same code as the app, one at a time. If an input delivers nothing, the
other ways of asking for audio (ARECORD_BUFFERING) are tried.
"""
from __future__ import annotations

import sys
import threading
import time

import numpy as np

from moi_lights import audio

LISTEN_SECONDS = 5.0
CLEAR_DB, WEAK_DB = -40.0, -55.0


def db(value: float) -> float:
    return 20 * float(np.log10(max(value, 1e-5)))


def listen(mic) -> tuple[float, float, str]:
    """(average dB, seconds of audio received, error) for one input."""
    recorder = mic.recorder(samplerate=audio.SAMPLE_RATE, blocksize=audio.BLOCK_SIZE)
    blocks, error = [], ""
    # Ends the recording even if the input never delivers anything.
    timer = threading.Timer(LISTEN_SECONDS, recorder.close)
    end = time.monotonic() + LISTEN_SECONDS - 0.2
    try:
        with recorder:
            timer.start()
            while time.monotonic() < end:
                blocks.append(recorder.record(audio.BLOCK_SIZE))
    except (RuntimeError, OSError) as exc:
        error = str(exc)
    finally:
        timer.cancel()
    if not blocks:
        return -100.0, 0.0, error
    x = np.concatenate(blocks)
    return (db(float(np.sqrt(np.mean((x - x.mean()) ** 2)))),
            len(x) / audio.SAMPLE_RATE, "")


def main() -> int:
    inputs = [m for m in audio.list_inputs() if isinstance(m, audio.AlsaInput)]
    if not inputs:
        print("NONE FOUND. The Pi can't see an input on the converter. Unplug it,\n"
              "try another USB port, and run this again.")
        return 1
    best = None
    for number, mic in enumerate(inputs, 1):
        print(f"== IN{number}: {mic.name} ==")
        for way in range(len(audio.ARECORD_BUFFERING)):
            mic.buffering = way
            level, seconds, error = listen(mic)
            print(f"  way {way + 1}: {level:.0f} dB, {seconds:.1f} s of audio {error}", flush=True)
            if seconds > LISTEN_SECONDS / 2 and level > -99.5:
                break  # this way works (a real input is never perfectly silent)
        else:
            print("  delivers no audio")
            continue
        if best is None or level > best[0]:
            best = (level, number, mic)
    print()
    if best is None or best[0] < WEAK_DB:
        print("RESULT: silence. No music is getting into any input.")
        return 1
    level, number, mic = best
    if level < CLEAR_DB:
        print(f"RESULT: a weak signal on IN{number}. Turn the player up and run this again.")
        return 1
    audio.save_input(mic)
    print(f"RESULT: there is a clear signal on IN{number}. The lights app will now use it.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
