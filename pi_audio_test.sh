#!/bin/bash
# Check that music reaches the Pi through the aux-to-USB converter.
# Run with a song playing:  bash pi_audio_test.sh
# Unmutes every sound input and turns it up, then listens to each one the
# way the lights app does. The one with music is saved for the app to use.
cd "$(dirname "$(readlink -f "$0")")" || exit 1
export LC_ALL=C
python=.venv/bin/python
[ -x "$python" ] || python=python3

echo "== USB devices =="
lsusb
if pgrep -f run_audio_visualiser.py >/dev/null; then
    echo
    echo "The lights app is open. Close its window, then run this again."
    exit 1
fi

echo
echo "== Input levels =="
for card in $(arecord -l 2>/dev/null | sed -n 's/^card \([0-9]*\):.*/\1/p' | sort -u); do
    # Unmute every control that can record, and turn it up.
    while read -r control <&4; do
        if amixer -c "$card" sget "$control" 2>/dev/null | grep -q 'Capabilities:.*\(cvolume\|cswitch\)'; then
            amixer -c "$card" sset "$control" capture 100% cap >/dev/null 2>&1 \
                || amixer -c "$card" sset "$control" cap >/dev/null 2>&1
            echo "card $card $control: $(amixer -c "$card" sget "$control" | grep -o '\[.*\]' | head -1)"
        fi
    done 4< <(amixer -c "$card" scontrols | sed -n 's/^Simple mixer control //p')
done

echo
"$python" check_inputs.py
