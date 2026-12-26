#!/bin/bash
# Set up MOI Lights on a Raspberry Pi (Raspberry Pi OS with desktop).
# Run once from the project folder:  bash pi_setup.sh
# Safe to run again after an update.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
here=$PWD

if [ "$(id -u)" -eq 0 ]; then
    echo "Run this without sudo: bash pi_setup.sh" >&2
    exit 1
fi
user=$(id -un)

echo "== Installing packages (this can take a few minutes) =="
sudo apt-get update
sudo apt-get install -y python3-tk python3-venv python3-numpy python3-serial \
    python3-cffi libpulse0 alsa-utils

echo "== Installing the Python sound library =="
# System packages supply numpy and pyserial, so nothing is compiled here.
python3 -m venv --system-site-packages .venv
.venv/bin/python -m pip install -r requirements.txt

echo "== Allowing $user to use the DMX cable =="
sudo usermod -aG dialout "$user"

echo "== Starting the lights when the Pi powers on =="
chmod +x pi_start.sh
desktop_dir=$(xdg-user-dir DESKTOP 2>/dev/null || echo "$HOME/Desktop")
mkdir -p "$HOME/.config/autostart" "$desktop_dir"
for file in "$HOME/.config/autostart/moi-lights.desktop" "$desktop_dir/moi-lights.desktop"; do
    cat > "$file" <<EOF
[Desktop Entry]
Type=Application
Name=MOI Lights
Comment=Music-reactive DMX lights
Exec="$here/pi_start.sh"
Icon=audio-x-generic
Terminal=false
EOF
    chmod +x "$file"
done
if command -v raspi-config >/dev/null; then
    # Start to the desktop, logged in, so the app can open by itself.
    sudo raspi-config nonint do_boot_behaviour B4
fi

echo
echo "Done. Restart the Pi and MOI Lights opens by itself:  sudo reboot"
