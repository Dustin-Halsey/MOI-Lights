#!/bin/bash
# Start MOI Lights on the Raspberry Pi and connect to the lights.
# Runs at power-on (see pi_setup.sh) or from the desktop icon. If the app
# crashes it is started again; closing its window stops it.
cd "$(dirname "$(readlink -f "$0")")" || exit 1

exec 9> .moi_lights.lock
if ! flock -n 9; then
    echo "MOI Lights is already running." >&2
    exit 0
fi

exec >> moi_lights.log 2>&1
tail -n 500 moi_lights.log > moi_lights.log.tmp && cat moi_lights.log.tmp > moi_lights.log
rm -f moi_lights.log.tmp

echo "$(date '+%F %T') starting"
until .venv/bin/python run_audio_visualiser.py --connect "$@"; do
    echo "$(date '+%F %T') stopped with an error, starting again in 5 s"
    sleep 5
done
echo "$(date '+%F %T') closed"
