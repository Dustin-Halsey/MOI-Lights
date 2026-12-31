# MOI Lights

A music-reactive DMX light controller. It listens to whatever is playing on the
computer, finds the beat, and drives 14 RGB par lights over a USB-to-DMX cable.
When no music is playing, the lights fade to full white and stay there (except in
the Fade effect, which ignores the music).

It is written in Python. The same code runs on the Windows laptop and on a
Raspberry Pi.

## Quick start (Windows)

```powershell
cd "C:\Users\dusti\Desktop\01_MOI DJ\2026 Attempt"
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt pytest
```

After that, double-click one of the launchers:

| Launcher | What it does |
|---|---|
| `audio_visualiser.bat` | **The main app.** Listens to the computer's audio, shows the spectrum, beats and BPM, and drives the lights. Pick the DMX port (COM3 / "open"), then click **Connect lights**. |
| `light_visualiser.bat` | Manual control. Sliders set each DMX channel, and a simulated stage shows the result. It can also send to the real lights. |

Leave the black console window open, because closing it closes the app. If the
app crashes, the console stays open so you can read the error.

Other entry points (run from the project folder):

```powershell
.venv\Scripts\python run_audio_visualiser.py --demo      # synthetic 128 BPM loop, no music needed
.venv\Scripts\python run_audio_visualiser.py --wav x.wav # play a WAV file through the detector
.venv\Scripts\python run_audio_visualiser.py --mic       # default microphone instead of loopback
.venv\Scripts\python dmx_test.py                         # list serial ports
.venv\Scripts\python dmx_test.py COM3 --open             # ~17 s colour test on the light at address 1
.venv\Scripts\python check_audio.py 10                   # headless: capture 10 s of loopback audio and report
.venv\Scripts\python -m pytest -q tests                  # run the tests
```

## Quick start (Raspberry Pi)

Needs Raspberry Pi OS with desktop. In Terminal on the Pi:

```bash
git clone https://github.com/Dustin-Halsey/MOI-Lights.git ~/MOI-Lights
cd ~/MOI-Lights
bash pi_setup.sh
sudo reboot
```

After the restart the app opens by itself, listens to the aux-to-USB converter
and connects to the DMX cable. Both can be plugged in or pulled out at any time.
With no converter plugged in, it listens to whatever the Pi is playing.

- **Stop it:** close the window. **Start it again:** the MOI Lights desktop icon.
- **Get the latest version:** `cd ~/MOI-Lights && git pull`, then restart the Pi.
- **If the Pi feels slow:** untick **Graphs** in the window. The lights keep going.
- **If something is wrong:** look in `~/MOI-Lights/moi_lights.log` (it gets a line
  a minute with the input level and how hard the app is working), or close the
  app and run `.venv/bin/python check_audio.py 10` (music input) or
  `.venv/bin/python dmx_test.py /dev/ttyUSB0 --open` (lights).
- **If the lights ignore the music:** close the app, play a song and run
  `bash pi_audio_test.sh`. It finds the input with the music and saves it for the
  app. Run it again if you move the cable to another socket.
- **Don't start it at power-on:** `rm ~/.config/autostart/moi-lights.desktop`

On either computer, `run_audio_visualiser.py --connect` connects to the lights
without a click. The Pi uses it; the laptop launchers don't.

## House lights

The **House lights** button in the main app fades every light to white over
2 seconds, whatever the music is doing. Click it again and the lights stay white
until the next beat, then cut straight back to the selected effect. If no music
is playing, they simply stay white until it starts. The Fade effect ignores the
music, so there the lights cut back to colour at once.

The Brightness slider and the knob are global: they dim every effect, the house
lights and the white shown when no music is playing.

## Macro pad keys

| Key | What it does |
|---|---|
| `a` | House lights on / off |
| `b` / `c` | Up / down the effect list (wraps round at the ends) |
| `1` / `3` | Brightness down / up 5% (the knob) |

The keys only work while the app's window is in front. If it isn't, the app says
"Click this window to use the macro pad keys". On the Pi the app takes the keyboard
by itself when it starts.

## Hardware

- **Lights:** 14 RGB pars in 2 rows of 7. Each uses 16 DMX channels, of which 7
  are defined (see `AGENTS.md`). Row 2 is wired to mirror row 1, so only 7 start
  addresses are used: 1, 17, 33, 49, 65, 81, 97.
- **Interface:** a generic FTDI FT232R "Open DMX" style USB cable (VID:PID
  0403:6001). It shows up as COM3 on the development laptop. The computer
  generates the DMX signal itself. ENTTEC DMX USB Pro adapters are supported too
  (choose "pro").
- **Audio on the Pi:** an aux-to-USB converter with a line input.
- **Audio on the laptop:** the default Windows output device is captured by WASAPI loopback,
  so whatever plays through the speakers, such as Spotify, is what the lights
  react to.

## How it works

```
speakers --loopback--> audio.py --blocks--> beat.py --AudioFrame--> show.py --> dmx.Universe --> dmx_output.py --> USB-DMX --> lights
                                            (onsets, BPM,           (effects,
                                             beat tracker)           idle white)
```

1. `audio.py` captures mono 44.1 kHz audio in blocks of 1024 samples (~23 ms).
2. `beat.py` detects kick-drum onsets (spectral flux in 30–150 Hz with an
   adaptive threshold) and estimates BPM by autocorrelation. A phase-locked
   **beat tracker** then turns the onsets into a steady beat. It locks to the
   tempo, predicts each next beat, fills in missed beats, ignores off-beat hits,
   and re-locks a few seconds after a song or tempo change.
3. `show.py` turns beats into channel values with one of four effects (Pulse, Chase,
   Solid, Fade). It fades to full white after 3 s with no music. Fade ignores the
   music and drifts slowly through all the colours.
4. `dmx_output.py` sends the 512-channel universe to the adapter at about
   20–30 frames per second.

## Project layout

```
moi_lights/
  dmx.py              Fixture layout, channel offsets, 512-channel Universe (no GUI/hardware deps)
  fixture_model.py    Simulates what a fixture shows for given channel values (for on-screen previews)
  dmx_output.py       USB-DMX output: Open DMX (FTDI) and ENTTEC Pro, background send thread
  audio.py            Audio sources: Auto, Loopback, Mic, WAV file, Demo loop
  beat.py             BeatDetector (onsets, bands, spectrum, BPM) + BeatTracker (beat prediction)
  show.py             LightShow: effects + idle-white logic, writes into a Universe
  engine.py           Runs detector + show on their own thread, so a slow screen never delays the lights
  visualiser.py       Manual-control GUI (tkinter)
  audio_visualiser.py Main GUI: audio analysis display + light show + DMX connect
tests/                pytest suite (synthetic audio, no hardware needed)
run_*.py, *.bat       Entry points / Windows launchers
pi_setup.sh           One-time Raspberry Pi setup (packages, autostart)
pi_audio_test.sh      Checks that music reaches the Pi through the converter
check_inputs.py       Finds the input with music on it and saves it for the app
pi_start.sh           Raspberry Pi launcher (restarts the app if it crashes)
dmx_test.py           Hardware colour test
check_audio.py        Headless audio capture check
```

## Tuning

Most behaviour is controlled by constants at the top of each module:

- `moi_lights/beat.py`: onset threshold (`MIN_FLUX_RATIO`; the GUI
  Sensitivity slider also changes it), BPM range, and beat-tracker settings
  (`HIT_WINDOW`, `MAX_MISSES`, `MAX_STRAYS`, `TEMPO_CHANGE`, ...).
- `moi_lights/show.py`: flash decay, brightness between beats (`FLOOR`), seconds
  per loop of the Fade effect (`FADE_PERIOD`), idle-white
  timing (`IDLE_DELAY`, `IDLE_FADE_IN`,
  `IDLE_FADE_OUT`), and the house lights fade (`HOUSE_FADE_IN`).
- `moi_lights/fixture_model.py`: how the on-screen preview shows the fixture's
  built-in auto modes. This is a guess and does not affect the real lights.
