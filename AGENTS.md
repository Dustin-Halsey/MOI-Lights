We are building a custom DMX light controller that responds to musical input to adjust the lights to the beat of the music.

There are 14 lights total, grouped in set of 2.  The lights are fixtured as 2 rows of lights, each with 7 lights.  There is an offset of 16 between each new group of light signals, IE: 1,17,33,49,65,81,97.

The goal is to eventually run the software on a Raspberry Pi.

Assume for now that we will be faking the music input by playing spotify directly on this computer for testing.

##  The lights are 16 channel:
- CH1 
    - 0-255 Color brightness control (this should be used together with CH2, CH3, or CH4).
- CH2 
    - 0 Red light off.
    - 1-255 Red brightness from dark to bright.
- Ch3
    - 0 Green light off.
    - 1-255 Green brightness from dark to bright.
- CH4
    - 0 Blue light off.
    - 1-255 Blue brightness from dark to bright.
- CH5
    - 0-7 No strobe flash
    - 8-255 Strobe flash (from slow to fast), the bigger values, the faster.
- CH6 
    - 0-10 Manual control (CH1-CH5).
    - 11-60 Color selection (colors contorted by CH7).
    - 61-110 Colors shade (colors contorted by CH7), the bigger values, the faster.
    - 111-160 Colors pulse transform (speed contorted by CH7) the bigger values, the faster.
    - 161-210 Color transition (speed contorted by CH7) the bigger values, the faster.
    - 211-255 Sound activated mode (NOT USED FOR OUR SETUP)
- CH7
    - 0-255 Colors selection/colors shade (the bigger values, the faster).


