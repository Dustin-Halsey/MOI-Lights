#!/bin/bash
# Check that music reaches the Pi through the aux-to-USB converter.
# Run with a song playing:  bash pi_audio_test.sh
# Finds every sound input, unmutes it, turns it up, then listens to each
# one directly (without the lights app) and says what it heard.
cd "$(dirname "$(readlink -f "$0")")" || exit 1
export LC_ALL=C
SECONDS_EACH=8
python=.venv/bin/python
[ -x "$python" ] || python=python3

echo "== USB devices =="
lsusb
echo
echo "== Sound inputs =="
inputs=$(arecord -l 2>/dev/null | sed -n 's/^card \([0-9]*\): .*\[\(.*\)\], device \([0-9]*\):.*/\1 \3 \2/p')
if [ -z "$inputs" ]; then
    echo "NONE FOUND. The Pi can't see an input on the converter. Unplug it, try"
    echo "another USB port, and run this again."
    exit 1
fi
# shellcheck disable=SC2001
echo "$inputs" | sed 's/^\([0-9]*\) \([0-9]*\) /card \1, device \2: /'

if pgrep -f run_audio_visualiser.py >/dev/null; then
    echo
    echo "The lights app is open. Close its window, then run this again."
    exit 1
fi

wav=$(mktemp --suffix=.wav)
trap 'rm -f "$wav"' EXIT
while read -r card device name <&3; do
    echo
    echo "== $name (card $card) =="
    # Every control with a capture volume or switch: unmute, full level.
    amixer -c "$card" scontrols | sed -n "s/^Simple mixer control //p" | while read -r control; do
        if amixer -c "$card" sget "$control" 2>/dev/null | grep -q 'Capabilities:.*\(cvolume\|cswitch\)'; then
            amixer -c "$card" sset "$control" capture 100% cap >/dev/null 2>&1 \
                || amixer -c "$card" sset "$control" cap >/dev/null 2>&1
            echo "$control:$(amixer -c "$card" sget "$control" | grep -o '\[.*\]' | head -1)"
        fi
    done
    echo "Listening for $SECONDS_EACH seconds, keep the song playing..."
    recorded=
    for _ in 1 2 3; do  # the Pi's sound system can hold it for a few seconds
        if arecord -q -D "plughw:$card,$device" -f S16_LE -r 44100 -c 2 -d "$SECONDS_EACH" "$wav"; then
            recorded=yes
            break
        fi
        sleep 3
    done
    if [ -z "$recorded" ]; then
        echo "RESULT: could not record from it (see the error above)."
        continue
    fi
    "$python" - "$wav" <<'PY'
import sys
import wave

import numpy as np

with wave.open(sys.argv[1]) as w:
    raw = w.readframes(w.getnframes())
x = np.frombuffer(raw[:len(raw) // 2 * 2], dtype="<i2").astype(float) / 32768
if x.size == 0:
    sys.exit("RESULT: nothing was recorded.")
db = lambda v: 20 * np.log10(max(v, 1e-5))
loud = db(np.sqrt(np.mean((x - x.mean()) ** 2)))
print(f"Average {loud:.0f} dB, loudest {db(np.abs(x).max()):.0f} dB (0 is the maximum)")
if loud > -40:
    print("RESULT: there is a clear signal. This should be the music.")
elif loud > -55:
    print("RESULT: a weak signal. Turn the player up and run this again.")
else:
    print("RESULT: silence. No music is getting into this input.")
PY
done 3<<< "$inputs"
