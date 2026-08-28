#!/usr/bin/env python3
"""
Standalone soil probe test — run this on the Pi BEFORE touching the main project.
It tries the common settings for JXCT-style 7-in-1 RS485 probes and prints
whatever it reads, so we can confirm the probe works and find its real settings.

Usage:
    python3 test_soil_probe.py

If it fails, it will try several baud rates and addresses automatically and
tell you which combination (if any) responds.
"""

import sys
import time

try:
    from pymodbus.client import ModbusSerialClient
except ImportError:
    print("pymodbus not installed. Run:  pip install pymodbus --break-system-packages")
    sys.exit(1)

# The register layout for JXCT-style 7-in-1 probes: 7 values starting at 0x0000
#   0 = moisture (x0.1 %)
#   1 = temperature (x0.1 C, signed)
#   2 = EC (uS/cm)
#   3 = pH (x0.1)
#   4 = Nitrogen (mg/kg)
#   5 = Phosphorus (mg/kg)
#   6 = Potassium (mg/kg)

PORTS = ["/dev/ttyUSB0", "/dev/ttyUSB1"]
BAUDS = [4800, 9600]        # 4800 is most common; some ship at 9600
ADDRS = [1, 2, 3]           # slave address, usually 1


def decode(regs):
    temp = regs[1]
    if temp >= 0x8000:              # sign-extend for negative temperatures
        temp -= 0x10000
    return {
        "moisture_%": regs[0] / 10.0,
        "temp_C": temp / 10.0,
        "EC_uS/cm": regs[2],
        "pH": regs[3] / 10.0,
        "N_mg/kg": regs[4],
        "P_mg/kg": regs[5],
        "K_mg/kg": regs[6],
    }


def try_read(port, baud, addr):
    client = ModbusSerialClient(port=port, baudrate=baud, parity="N",
                               stopbits=1, bytesize=8, timeout=2)
    if not client.connect():
        return None
    try:
        # pymodbus 3.x uses device_id; older uses slave/unit. Try both.
        try:
            rr = client.read_holding_registers(0x0000, count=7, device_id=addr)
        except TypeError:
            try:
                rr = client.read_holding_registers(0x0000, count=7, slave=addr)
            except TypeError:
                rr = client.read_holding_registers(0x0000, count=7, unit=addr)
        if rr.isError() or not hasattr(rr, "registers"):
            return None
        return rr.registers
    except Exception:
        return None
    finally:
        client.close()


def main():
    print("=" * 60)
    print("SOIL PROBE TEST — trying common settings...")
    print("=" * 60)

    import glob
    found_ports = glob.glob("/dev/ttyUSB*")
    if not found_ports:
        print("\n❌ No /dev/ttyUSB* device found.")
        print("   The RS485-USB adapter isn't detected. Check:")
        print("   - adapter plugged into the Pi")
        print("   - `lsusb` shows a serial/CH340/FTDI device")
        return
    print(f"\nFound serial device(s): {found_ports}\n")

    ports = found_ports + [p for p in PORTS if p not in found_ports]

    for port in ports:
        for baud in BAUDS:
            for addr in ADDRS:
                print(f"Trying {port} @ {baud} baud, address {addr} ... ", end="", flush=True)
                regs = try_read(port, baud, addr)
                if regs:
                    print("✅ RESPONSE!")
                    print("\n" + "=" * 60)
                    print("SUCCESS — your probe settings are:")
                    print(f"  port:       {port}")
                    print(f"  baud:       {baud}")
                    print(f"  address:    {addr}")
                    print("=" * 60)
                    print("\nDecoded reading:")
                    for k, v in decode(regs).items():
                        print(f"  {k:12} = {v}")
                    print("\nRaw registers:", regs)
                    print("\n👉 Send these settings + the decoded values to Claude.")
                    print("   Check: does moisture look right (0-100)? Is temp")
                    print("   sensible for the room? If moisture/temp look SWAPPED")
                    print("   or values are wild, tell Claude — the register map")
                    print("   may differ for your vendor.")
                    return
                print("no response")
                time.sleep(0.3)

    print("\n" + "=" * 60)
    print("❌ No response on any common setting.")
    print("=" * 60)
    print("Send Claude this info to debug:")
    print("  - output of:  lsusb")
    print("  - output of:  ls -l /dev/ttyUSB*")
    print("  - the wire colors on your probe and how they connect to the adapter")
    print("  - the probe's model number / any datasheet link")
    print("\nMost likely causes: A/B data lines swapped (try swapping them),")
    print("wrong power voltage, or the probe needs 12V and only has 5V.")


if __name__ == "__main__":
    main()
