"""Pi-side reader for the 7-in-1 soil probe (RS485-USB adapter, Modbus RTU).

The probe is on the rail carriage and only contacts soil while the lead screw
has it plunged — so this module is called by rail.py exactly when the Arduino
reports the 'sampling' state, never on a timer. Reads run in a worker thread
(pymodbus serial I/O is blocking) with retries, then validate through
models.validate_soil so a flaky read can't feed garbage to automation.

Register map (JXCT-style default — VERIFY against your probe's datasheet):
  holding registers 0x0000..0x0006 =
  moisture(x0.1%), temp(x0.1degC signed), EC(uS/cm), pH(x0.1), N, P, K (mg/kg)
Some vendors swap moisture/temperature or ship at 9600 baud.
"""

from __future__ import annotations

import asyncio
import logging
import random

from .config import SoilProbeCfg
from .models import SoilReading, validate_soil

log = logging.getLogger(__name__)


class SoilProbe:
    def __init__(self, cfg: SoilProbeCfg):
        self._cfg = cfg
        self._client = None
        self._addr_kw: str | None = None    # resolved on first read

    def _connect(self):
        from pymodbus.client import ModbusSerialClient

        if self._client is None:
            self._client = ModbusSerialClient(
                port=self._cfg.port, baudrate=self._cfg.baud,
                parity="N", stopbits=1, bytesize=8, timeout=2,
            )
        if not self._client.connected:
            self._client.connect()
        return self._client

    def _read_holding(self, client, address: int, count: int):
        """read_holding_registers across the pymodbus 3.x kwarg rename.

        pymodbus called the unit-address argument `slave=` up to ~3.8 and
        `device_id=` from ~3.9 (3.14 rejects `slave=` outright). requirements
        asks for >=3.6, so both spellings are in play depending on when the
        venv was built. Getting this wrong is silent: read() swallows the
        TypeError, returns None, and rail.py reads that as "probe failed" —
        so every dock logs a healthy-looking skip and no soil data is ever
        recorded. Resolve once, then reuse.
        """
        if self._addr_kw is None:
            import inspect
            params = inspect.signature(type(client).read_holding_registers).parameters
            self._addr_kw = "device_id" if "device_id" in params else "slave"
            log.debug("pymodbus unit-address kwarg: %s", self._addr_kw)
        return client.read_holding_registers(
            address, count=count, **{self._addr_kw: self._cfg.slave_addr})

    def _read_blocking(self) -> dict | None:
        client = self._connect()
        rr = self._read_holding(client, 0x0000, 7)
        if rr.isError():
            return None
        regs = rr.registers
        temp_raw = regs[1]
        if temp_raw >= 0x8000:          # sign-extend 16-bit two's complement
            temp_raw -= 0x10000
        return {
            "moist": regs[0] / 10.0,
            "temp": temp_raw / 10.0,
            "ec": regs[2],
            "ph": regs[3] / 10.0,
            "n": regs[4],
            "p": regs[5],
            "k": regs[6],
        }

    async def read(self) -> SoilReading | None:
        """Retrying, validated read. None means every attempt failed —
        the caller raises the probe and moves on rather than blocking the rail."""
        for attempt in range(1, self._cfg.read_retries + 1):
            try:
                raw = await asyncio.to_thread(self._read_blocking)
            except Exception as exc:
                log.warning("soil probe attempt %d error: %s", attempt, exc)
                raw = None
            if raw is not None:
                reading = validate_soil(raw)
                if reading is not None:
                    return reading
                log.warning("soil probe attempt %d out-of-range: %s", attempt, raw)
            await asyncio.sleep(self._cfg.retry_delay_sec)
        return None

    def close(self) -> None:
        if self._client is not None:
            try:
                self._client.close()
            except Exception:
                pass


class SharedProbe:
    """One RS485 line, two callers: the rail's docked sampling and the
    rail-free poll loop (probe_poll.py). Modbus RTU cannot interleave two
    conversations on one serial port — overlapping reads desync the framing
    and both come back as errors — so every read goes through this lock.

    The two callers want different behaviour when the line is busy:

      read()      waits its turn. The rail has the probe physically in the
                  soil and is holding the carriage there until it gets an
                  answer; queueing is exactly right.
      try_read()  gives up immediately, returning (False, None). The poll
                  loop would rather skip a tick than block for a whole dock
                  cycle and then publish a reading taken from wherever the
                  carriage moved to in the meantime.

    try_read returns a (took_the_line, reading) pair because None alone is
    ambiguous: the caller must not raise a probe alarm for a turn it skipped.
    """

    def __init__(self, probe):
        self._probe = probe
        self._lock = asyncio.Lock()

    @property
    def busy(self) -> bool:
        return self._lock.locked()

    async def read(self) -> SoilReading | None:
        async with self._lock:
            return await self._probe.read()

    async def try_read(self) -> tuple[bool, SoilReading | None]:
        if self._lock.locked():
            return False, None
        async with self._lock:
            return True, await self._probe.read()

    def close(self) -> None:
        self._probe.close()


class MockSoilProbe:
    """Synthetic readings so the full dock->plunge->read->raise cycle demos
    with no hardware. Slightly different baselines per call order keep charts
    from looking flat."""

    def __init__(self, cfg: SoilProbeCfg):
        self._n = 0

    async def read(self) -> SoilReading | None:
        self._n += 1
        await asyncio.sleep(0.3)   # pretend Modbus latency
        return validate_soil({
            "moist": round(38 + 8 * random.random(), 1),
            "temp": round(26.5 + 2 * random.random(), 1),
            "ec": round(800 + 100 * random.random()),
            "ph": round(6.2 + 0.3 * random.random(), 2),
            "n": round(50 + 10 * random.random()),
            "p": round(25 + 6 * random.random()),
            "k": round(105 + 12 * random.random()),
        })

    def close(self) -> None:
        pass
