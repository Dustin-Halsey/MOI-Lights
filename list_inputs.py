"""Print the sound inputs the app can record from."""
from moi_lights.audio import pick_input

try:
    import soundcard as sc
    inputs = sc.all_microphones(include_loopback=False)
    try:
        default_id = sc.default_microphone().id
    except Exception:
        default_id = None
    first = pick_input(inputs, default_id)
    for mic in inputs:
        print(f"{'* ' if mic is first else '  '}{mic.name}  [{mic.id}]")
    print("(* = the one Auto tries first)" if inputs else "NONE")
except Exception as exc:
    print(f"Could not list them: {type(exc).__name__}: {exc}")
