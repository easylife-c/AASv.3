#!/usr/bin/env python3
"""
Test ALL relay channels — clicks each one in turn so you can confirm every
pump and valve relay works before final assembly.

Wiring assumed (matches config.yaml). VERIFY against your config.yaml first!
Pumps:  water=5 N=6 P=13 K=19 Mg=26 Mn=16 Fe=20 Zn=21 S=12 Ca=7
Valves: node-1=9  node-2=10

Run:  python3 test_all_relays.py

Start WITHOUT pumps/valves connected — just listen for each relay to CLICK.
Once all click correctly, connect pumps (tubes in a WATER cup) and run again.
"""

import sys
import time

try:
    from gpiozero import OutputDevice
except ImportError:
    print("gpiozero missing. On Raspberry Pi OS it's preinstalled; else:")
    print("  pip install gpiozero lgpio --break-system-packages")
    sys.exit(1)

# (BCM pin, label) in the order they'll be tested.
# EDIT this list to match your config.yaml if any pin differs, or to test
# only the channels you've actually wired.
CHANNELS = [
    (5,  "water pump"),
    (6,  "N pump"),
    (13, "P pump"),
    (19, "K pump"),
    (26, "Mg pump"),
    (16, "Mn pump"),
    (20, "Fe pump"),
    (21, "Zn pump"),
    (12, "S pump"),
    (7,  "Ca pump"),
    (9,  "node-1 valve"),
    (10, "node-2 valve"),
]

# active_high=False = LOW-trigger board (most common). If your relays work
# BACKWARDS (on when they should be off), change to True and re-run.
# Use whatever worked in your earlier single-relay test.
ACTIVE_HIGH = False

ON_TIME = 0.8    # seconds each relay stays ON
GAP = 0.5        # pause between channels

print("=" * 55)
print(f"Testing {len(CHANNELS)} relay channels, one at a time.")
print("Listen for a CLICK (and watch the board LED) for each.")
print("=" * 55 + "\n")

relays = {}
try:
    # Build them one at a time so a bad pin points to the exact channel.
    for pin, label in CHANNELS:
        try:
            relays[pin] = OutputDevice(pin, active_high=ACTIVE_HIGH,
                                       initial_value=False)
        except Exception as e:
            print(f"  ⚠️  Could not set up {label} (BCM {pin}): {e}")
            print("      (pin may be in use or invalid — skipping)\n")

    for pin, label in CHANNELS:
        if pin not in relays:
            continue
        print(f"  {label:16} (BCM {pin:2}): ON ", end="", flush=True)
        relays[pin].on()
        time.sleep(ON_TIME)
        relays[pin].off()
        print("-> OFF")
        time.sleep(GAP)

    print("\n" + "=" * 55)
    print("Done. Checklist:")
    print("  • Every channel clicked in turn      -> all good ✅")
    print("  • One channel silent                 -> check that IN wire + pin")
    print("  • ALL backwards (on when 'OFF')       -> set ACTIVE_HIGH=True, re-run")
    print("  • Clicks but pump doesn't run (later) -> check that pump's 12V (COM/NO)")
    print("=" * 55)

finally:
    for r in relays.values():
        try:
            r.off()
            r.close()
        except Exception:
            pass
