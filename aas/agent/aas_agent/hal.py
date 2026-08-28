"""Hardware abstraction layer: valves, pumps, and tank float switches.

Real GPIO implementations sit behind interfaces with mock twins, so the agent
runs and demos on any machine. Nothing here contains policy — sequencing and
safety live in manifold.py; this layer only switches pins.

GPIO backend: lgpio directly (works on Raspberry Pi OS AND Ubuntu, where
gpiozero's pin-factory autodetection can fail). One chip handle is opened
once and shared by every pin; call hal_cleanup() on shutdown to release it.
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod

log = logging.getLogger(__name__)

# ---- shared lgpio chip handle -----------------------------------------------
# Opened lazily on first real-hardware use so mock mode needs no lgpio at all.
_CHIP = None


def _chip():
    global _CHIP
    if _CHIP is None:
        import lgpio  # only imported on the real Pi
        _CHIP = lgpio.gpiochip_open(0)
        log.info("lgpio chip opened (handle %s)", _CHIP)
    return _CHIP


def hal_cleanup() -> None:
    """Release the GPIO chip. Safe to call even if nothing was opened."""
    global _CHIP
    if _CHIP is not None:
        import lgpio
        try:
            lgpio.gpiochip_close(_CHIP)
        except Exception:
            pass
        _CHIP = None


# ---- relays (valves and pumps share the same electrical interface) ----------
class Switchable(ABC):
    @abstractmethod
    def on(self) -> None: ...

    @abstractmethod
    def off(self) -> None: ...

    @abstractmethod
    def is_on(self) -> bool: ...

    def close(self) -> None:
        pass


class MockSwitch(Switchable):
    def __init__(self, kind: str, name: str):
        self.kind, self.name = kind, name
        self._on = False

    def on(self) -> None:
        self._on = True
        log.info("[MOCK] %s %s ON", self.kind, self.name)

    def off(self) -> None:
        self._on = False
        log.info("[MOCK] %s %s OFF", self.kind, self.name)

    def is_on(self) -> bool:
        return self._on


class GpioSwitch(Switchable):
    """Relay-driven device via lgpio. active_high=False matches LOW-trigger
    relay boards (relay ON when the pin is driven LOW) — confirmed correct
    for this build's boards."""

    def __init__(self, kind: str, name: str, pin: int, active_high: bool = False):
        import lgpio

        self.kind, self.name, self.pin = kind, name, pin
        self._active_high = active_high
        h = _chip()
        # claim as output starting OFF
        lgpio.gpio_claim_output(h, pin, self._level(False))
        self._on = False

    def _level(self, want_on: bool) -> int:
        # active_high=False: ON = LOW (0), OFF = HIGH (1)
        if self._active_high:
            return 1 if want_on else 0
        return 0 if want_on else 1

    def on(self) -> None:
        import lgpio
        lgpio.gpio_write(_chip(), self.pin, self._level(True))
        self._on = True

    def off(self) -> None:
        import lgpio
        lgpio.gpio_write(_chip(), self.pin, self._level(False))
        self._on = False

    def is_on(self) -> bool:
        return self._on

    def close(self) -> None:
        import lgpio
        try:
            lgpio.gpio_write(_chip(), self.pin, self._level(False))
            lgpio.gpio_free(_chip(), self.pin)
        except Exception:
            pass


# ---- tank float switches -----------------------------------------------------
class FloatSwitch(ABC):
    """Tank-empty ground truth. The software tank estimate can drift; the
    float cannot — a dose is refused outright when its tank float reads empty."""

    @abstractmethod
    def is_empty(self) -> bool: ...


class GpioFloatSwitch(FloatSwitch):
    """Float input via lgpio with an internal pull-up."""

    def __init__(self, name: str, pin: int):
        import lgpio

        self.name, self.pin = name, pin
        h = _chip()
        # claim as input with pull-up (SET_PULL_UP flag)
        lgpio.gpio_claim_input(h, pin, lgpio.SET_PULL_UP)

    def is_empty(self) -> bool:
        import lgpio
        # Float hangs down (circuit open, reads HIGH via pull-up) when the
        # liquid is below it. If your floats read inverted, flip this.
        return lgpio.gpio_read(_chip(), self.pin) == 1


class NoFloatSwitch(FloatSwitch):
    """Stand-in for a tank with no float fitted (float_pin: null).

    Always reports "not empty", so manifold gate 5 stops refusing every dose.
    This is a real reduction in safety, not a mock: it is the one gate that
    cannot drift, and without it a tank refilled without `tank_set` — or a
    mis-measured pump_flow_ml_per_sec — leaves the agent dosing from an empty
    tank while the software level says it is full. Distinct from
    MockFloatSwitch so that running on real hardware without floats is
    visible in logs rather than looking like mock mode.
    """

    def __init__(self, name: str):
        self.name = name
        log.warning("tank %s has NO float switch (float_pin: null) — the "
                    "tank-empty hardware interlock is DISABLED for it; only "
                    "the software level and daily caps remain", name)

    def is_empty(self) -> bool:
        return False


class MockFloatSwitch(FloatSwitch):
    def __init__(self, name: str):
        self.name = name
        self.empty = False   # tests/demos can set this to simulate an empty tank

    def is_empty(self) -> bool:
        return self.empty


# ---- builders ------------------------------------------------------------------
def build_fluid_pumps(fluids: dict, mock: bool) -> dict[str, Switchable]:
    """One dedicated peristaltic pump per fluid tank."""
    if mock:
        return {f: MockSwitch("pump", f) for f in fluids}
    return {f: GpioSwitch("pump", f, cfg.pump_pin) for f, cfg in fluids.items()}


def build_node_valves(nodes: list, mock: bool) -> dict[str, Switchable]:
    """One routing solenoid per node, on the pressure side of the pumps."""
    if mock:
        return {n.node_id: MockSwitch("valve", n.node_id) for n in nodes}
    return {n.node_id: GpioSwitch("valve", n.node_id, n.valve_pin)
            for n in nodes}


def build_floats(fluids: dict, mock: bool) -> dict[str, FloatSwitch]:
    """A tank with float_pin: null gets a NoFloatSwitch — see that class for
    what is given up. Mixing fitted and unfitted tanks is supported, so
    floats can be added a tank at a time."""
    if mock:
        return {f: MockFloatSwitch(f) for f in fluids}
    out: dict[str, FloatSwitch] = {}
    for name, cfg in fluids.items():
        out[name] = (GpioFloatSwitch(name, cfg.float_pin)
                     if cfg.float_pin is not None else NoFloatSwitch(name))
    missing = [n for n, f in out.items() if isinstance(f, NoFloatSwitch)]
    if missing:
        log.warning("no float switch on %d/%d tanks (%s) — tank-empty "
                    "interlock disabled for those", len(missing), len(out),
                    ", ".join(missing))
    return out
