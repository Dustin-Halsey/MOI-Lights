"""Print the sound inputs the app can record from in Auto mode."""
from moi_lights.audio import list_inputs, pick_input

inputs = list_inputs()
first = pick_input(inputs)
for mic in inputs:
    print(f"{'* ' if mic is first else '  '}{mic.name}  [{mic.id}]")
print("(* = tried first; if it is silent, Auto tries the others)" if inputs else "NONE")
