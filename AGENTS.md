# AGENTS.md

Notes for AI agents (and humans) working on this repo. Read `README.md` first
for what the project does and how to run it.

## Project brief

We are building a custom DMX light controller that responds to musical input
and adjusts the lights to the beat of the music.

- There are 14 lights in total, in 2 rows of 7.
- **Rows are linked:** the light in row 2 receives the same DMX address as the
  one above it in row 1. Only 7 start addresses are used, 16 apart: 1, 17, 33,
  49, 65, 81, 97. In code, fixtures #1–7 are row 1 and #8–14 are row 2
  (`dmx.build_fixtures()`).
- The software runs on a Raspberry Pi, and is also tested on the laptop.
- On the laptop, music input is faked by playing Spotify on the development laptop.
  The app captures the default output device by loopback.
- When no music is playing, the lights should fade to full white and hold it.
  This is implemented in `show.py`.

## Fixture channels (16-channel mode, only CH1–7 defined)

- CH1: 0–255 overall brightness (dimmer). Use it together with CH2–CH4.
- CH2: 0 = red off, 1–255 = red from dark to bright.
- CH3: 0 = green off, 1–255 = green from dark to bright.
- CH4: 0 = blue off, 1–255 = blue from dark to bright.
- CH5: 0–7 = no strobe; 8–255 = strobe from slow to fast.
- CH6 (mode):
  - 0–10: manual control (CH1–CH5). **The light show always uses this mode.**
  - 11–60: colour selection (colour picked by CH7).
  - 61–110: colour shade (CH7 sets it; bigger = faster).
  - 111–160: colour pulse (speed set by CH7).
  - 161–210: colour transition (speed set by CH7).
  - 211–255: sound-activated mode (NOT USED in our setup).
- CH7: 0–255 colour selection / speed for the CH6 auto modes.

Channel offsets are constants in `moi_lights/dmx.py` (`CH_DIMMER` = 0 …
`CH_SPEED` = 6, offsets from the fixture's start address).

## Hardware facts (verified on the dev laptop)

- **DMX interface:** a generic FTDI FT232R cable (USB VID:PID 0403:6001,
  description "USB Serial Port", no DMX brand) on **COM3**. It is an "Open DMX"
  type: the PC must generate break + start code + 512 bytes at 250 kbaud 8N2.
  Use adapter type `"open"`. `dmx_test.py COM3 --open` was confirmed working on
  a real light at address 1.
- On Windows the send loop runs at about 21 fps rather than the requested 30,
  because of `time.sleep` granularity. The lights work fine at that rate.
- **Audio:** loopback of "Speakers (Realtek(R) Audio)" works through the
  `soundcard` package. Detection on real Spotify music was judged "works well
  enough" by the owner.
- **Laptop Python:** **3.8.2, 32-bit**. The project uses a `.venv` in the
  project folder, which git ignores. Python on the laptop is run as
  `.venv\Scripts\python`.

## Architecture

Keep these layers separate, so the core can run headless on the Pi:

| Layer | Modules | Rules |
|---|---|---|
| Core (no GUI, no hardware) | `dmx.py`, `beat.py`, `show.py`, `fixture_model.py` | Pure Python + numpy. Fully unit-tested. |
| Engine | `engine.py` | Own thread: blocks → beats → show. No GUI. |
| I/O | `audio.py` (soundcard), `dmx_output.py` (pyserial) | Import optional deps lazily inside functions/threads. Background threads; errors stored in `.error` for the GUI to show. |
| GUI | `visualiser.py`, `audio_visualiser.py` | tkinter only (stdlib, also on the Pi). Poll queues from a `after()` loop (~30 ms). |

Data flow: `AudioSource.blocks` (queue) → `BeatDetector.process(block)` →
`AudioFrame` (has `.beat` = tracked beat, `.onset` = raw hit, `.locked`,
`.bpm`, `.bands`, `.rms`) → `LightShow.update(frame, beat, dt)` writes
`Universe` → `DmxOutput` thread sends `universe.as_bytes()`.

`AudioFrame.beat` is the **tracked/predicted** beat. Use it for lights, not
`.onset`.

## Conventions

- **Stay compatible with Python 3.8.** Start every module with
  `from __future__ import annotations`. Don't use `match`, `X | Y` outside
  annotations, `list[int]` at runtime, or other 3.9+ syntax.
- Dependencies live in `requirements.txt` (numpy, soundcard, pyserial). Avoid
  adding heavy ones, because the code has to install on a 32-bit Windows
  Python and on a Pi.
- Put tunable numbers in UPPER_CASE constants at the top of the module, with a
  comment that gives the unit.
- Tests use synthetic audio (`audio.demo_signal`, `tests/test_beat._messy`) and
  never need hardware. Run them with `python -m pytest -q tests`. Add tests
  for new core behaviour.
- The Windows checkout uses CRLF line endings (git autocrlf). That's fine.
  Don't "fix" line endings.

## Gotchas

- **soundcard + COM on Windows:** in the capture worker thread,
  `import soundcard` must come **before** `_init_com_for_thread()`
  (`CoInitializeEx`). Otherwise soundcard raises
  `RuntimeError: Error 0x100000001`. See `audio._SoundcardSource._run`.
- WASAPI loopback delivers **no data** while nothing is playing. It does not
  send silence. The engine treats more than 1 s without blocks as "no audio" and
  passes `None` to the show, which then goes idle-white.
- The app starts in white (`LightShow.idle_mix = 1.0`) and only leaves white
  once music is detected.
- `dmx_output.DmxOutput.stop()` sends a blackout by default.
- The preview of CH6 auto modes in `fixture_model.py` is a **guess**. The real
  fixture's behaviour hasn't been checked against it.
- Raw onsets are allowed every 0.12 s (`MIN_BEAT_INTERVAL`) on purpose,
  because the tracker filters out the extras. Don't raise it to "fix" double
  beats. Tune the tracker instead.

## Workflow with the owner (Dustin)

- **"commit and push" means: commit and push straight to `main`.** This is a
  standing instruction. Don't use feature branches unless asked. Don't
  force-push.
- The working copy lives on the owner's Windows laptop at
  `C:\Users\dusti\Desktop\01_MOI DJ\2026 Attempt`. Remote:
  https://github.com/Dustin-Halsey/MOI-Lights.
- Run commands from the project folder. The owner prefers double-click `.bat`
  launchers over typing commands.
- Before handing over a change, run the tests and a short smoke run of the GUI.
  For hardware or audio features, ask the owner to check the real lights,
  because an agent can't see them.

## Raspberry Pi

Pi 3+ running Raspberry Pi OS 64-bit with desktop. No screen in normal use, but
the owner is happy with the windowed app, so there is no separate headless mode.
**Every change must keep working on both the Windows laptop and the Pi.**

- `pi_setup.sh` installs packages (numpy, pyserial and tkinter come from apt;
  the venv uses `--system-site-packages`) and writes the autostart entry.
  `pi_start.sh` runs the app with `--connect` and restarts it after a crash.
- Music arrives through an aux-to-USB converter. `AutoSource` is the default on
  Linux: line-in if present, else loopback. Windows still defaults to loopback.
- The converter is a Cubilux HLMS-C4 (USB 0bda:4dc7): separate line-in (left
  socket, arrow symbol; use this one), TRRS mic and headphone sockets. ALSA shows
  two capture devices, mic = device 0 and line-in = device 1 (confirmed on the
  Pi), but PipeWire exposes only device 0. So on Linux `AutoSource` records with
  `arecord` directly. Picking the input by level alone was fragile: the empty mic
  socket's noise peaks near -50 dB, and with both inputs open the line-in
  delivered nothing. `check_inputs.py` (run by `pi_audio_test.sh`) therefore finds
  the input with music, and the arecord buffering that works for it, using the
  app's own recording code, and saves both to `input_device.json` (git-ignored).
  Tests that pass while the app hears silence point to muting: the test script
  unmutes first, and PipeWire can mute the unused line-in again at login. The app
  now unmutes it itself (`unmute_inputs`, every few seconds).
- Tk canvas lines were very slow on the real Pi (0.5 s for each 916 px graph).
  Draw graphs with numpy into a `PhotoImage` instead. The stats line in
  `moi_lights.log` gives the time per part of the window.
- The owner's Pi checkout is `~/Desktop/MOI Lights/MOI-Lights` (note the space).
- `soundcard.SoundcardRuntimeWarning` exists only on Windows.
- The Pi's built-in `/dev/ttyAMA0` / `ttyS0` ports are not the DMX cable.
  `find_dmx_port()` matches the FTDI USB ID.
- The lights run on `LightEngine`'s thread and never wait for the GUI. Drawing is
  also throttled (`MAX_DRAW_SHARE`). Keep analysis and show code out of the GUI.
- `--connect` prints a stats line a minute, which ends up in `moi_lights.log`.
- Not yet checked on the real Pi: FTDI break timing, CPU load, and the desktop
  starting with no monitor. If DMX frames glitch, try setting the FTDI
  `latency_timer` to 1.

## Ideas / possible next steps

- Use the linked-row layout for effects, such as left/right sweeps across the 7
  addresses.
- Per-song energy detection (build-ups, drops) to switch effects automatically.
- Save GUI settings (effect, brightness, port, sensitivity) between runs.
