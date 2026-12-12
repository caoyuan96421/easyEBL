"""Beam current: the Keithley 486 picoammeter (GPIB, via VISA) and the global beam-current monitor.

* :class:`Keithley486` – the instrument on an NI GPIB-USB adapter, through PyVISA (NI-VISA /
  NI-488.2 installed).  On :meth:`~Keithley486.open` it sets the parameters, then runs the
  486's zero correction once (zero check on ``C1X``, zero correct ``C2X``, zero check off
  ``C0X``; nothing read meanwhile) and checks the status word.  The 486 converts
  continuously (``T4``); :meth:`~Keithley486.read_current_a` returns the latest raw reading
  (REL off) and never triggers a conversion (no trigger overrun).
* :class:`SimulatedPicoammeter` – a reading from a callable (the simulator's beam current while
  the beam is not blanked), with a little noise.
* :class:`BeamCurrentMonitor` – the **global beam current**: polls the picoammeter in a thread
  and keeps the latest absolute value (A) for every module (beam monitor, hardware debug,
  lithography's *Measure beam current*).

486 device-dependent commands used (Instruction Manual, section 4): ``C0`` / ``C1`` zero check
off / on, ``C2`` zero correct, ``Z0`` REL off (REL is never used), ``U0`` status word,
``R0`` autorange, ``G0`` ASCII with prefix, ``T4`` continuous (multiple on X), ``S1`` line-cycle
integration, ``X`` execute.  A reading is ``<prefix><±mantissa>E<±exp>``;
a prefix starting with ``O`` is an overflow.
"""
from __future__ import annotations

import re
import threading
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Callable

import numpy as np

from .backend import HALError

#: the 486's factory GPIB address on the first GPIB board
DEFAULT_RESOURCE = "GPIB0::22::INSTR"
#: 486 zero correction, in this order: the parameters (:data:`CMD_SETUP`), zero check on (``C1``),
#: zero correct (``C2``), zero check off (``C0``).  ``Z`` is REL (a relative baseline, reading
#: prefix "Z"): never used, switched off (``Z0``) so the reading is the raw current.
CMD_ZERO_CHECK_ON = "C1X"
CMD_ZERO_CORRECT = "C2X"
CMD_ZERO_CHECK_OFF = "C0X"
#: the parameters: REL off, autorange, ASCII with prefix, line-cycle integration, T4 = continuous
#: conversions (multiple on X) – a read returns the latest reading and never triggers one, so no
#: "trigger overrun" (T1, one-shot on talk, triggers on every read and overruns while busy)
CMD_SETUP = "Z0R0G0S1T4X"
CMD_STATUS = "U0X"  # the next read is the machine status word ("486…C0…T4…Z0…")
#: settling after zero check on, the zero correction, and after zero check off (s)
ZERO_CHECK_SETTLE_S = 1.0
ZERO_CORRECT_S = 2.0
UNZERO_SETTLE_S = 1.0
#: VISA I/O timeout (ms)
VISA_TIMEOUT_MS = 5000
#: how often the monitor reads the picoammeter (s)
POLL_INTERVAL_S = 0.2
#: how often the monitor retries a lost / missing picoammeter (s)
RETRY_S = 3.0

# the whole string: a status word ("486A0B0C0…") left in the output queue is not a reading
_READING = re.compile(r"^\s*([A-Z]*)\s*([-+]?\d*\.?\d+(?:[Ee][-+]?\d+)?)\s*$")


class PicoammeterError(HALError):
    pass


class PicoammeterLostError(PicoammeterError):
    """The instrument is gone (I/O failure, closed): the monitor closes it and reconnects (an
    overflow or an unreadable reading is a plain :class:`PicoammeterError`: still connected)."""


def parse_reading(text: str) -> float:
    """Current (A, signed) of one 486 ASCII reading such as ``NDCI+1.2345E-09``; an overflow
    (prefix starting with ``O``) or an unreadable string raises :class:`PicoammeterError`."""
    m = _READING.match(text or "")
    if m is None:
        raise PicoammeterError(f"unreadable reading {text!r}")
    prefix, value = m.groups()
    if prefix.startswith("O"):
        raise PicoammeterError(f"overflow ({text.strip()})")
    return float(value)


class Picoammeter(ABC):
    name = "picoammeter"

    @abstractmethod
    def open(self) -> "Picoammeter": ...

    @abstractmethod
    def close(self) -> None: ...

    @abstractmethod
    def read_current_a(self) -> float:
        """One fresh reading (A, signed)."""

    def zero_correct(self) -> None:
        """Zero correction (and back to measuring)."""

    @property
    def description(self) -> str:
        return self.name


class Keithley486(Picoammeter):
    name = "Keithley 486"

    def __init__(self, resource: str = DEFAULT_RESOURCE, resource_manager=None, sleep=time.sleep):
        self.resource = resource
        self._rm = resource_manager
        self._sleep = sleep
        self.inst = None
        self._lock = threading.RLock()

    def open(self) -> "Keithley486":
        with self._lock:
            if self.inst is not None:
                return self
            if self._rm is None:
                try:
                    import pyvisa
                except ImportError as e:
                    raise PicoammeterError("PyVISA is not installed (pip install pyvisa)") from e
                try:
                    self._rm = pyvisa.ResourceManager()
                except Exception as e:  # noqa: BLE001 - no VISA library
                    raise PicoammeterError(f"no VISA library (install NI-VISA / NI-488.2): {e}") from e
            try:
                inst = self._rm.open_resource(self.resource)
            except Exception as e:  # noqa: BLE001
                raise PicoammeterError(f"{self.resource}: {e}") from e
            inst.timeout = VISA_TIMEOUT_MS
            inst.read_termination = "\n"
            inst.write_termination = ""
            self.inst = inst
            try:
                self.zero_correct()
            except Exception:
                self.close()
                raise
            return self

    def close(self) -> None:
        with self._lock:
            if self.inst is not None:
                try:
                    self.inst.close()
                except Exception:  # noqa: BLE001
                    pass
            self.inst = None

    def _write(self, cmd: str) -> None:
        if self.inst is None:
            raise PicoammeterLostError("not connected")
        try:
            self.inst.write(cmd)
        except Exception as e:  # noqa: BLE001
            raise PicoammeterLostError(f"{cmd}: {e}") from e

    def zero_correct(self) -> None:
        """The parameters first (REL off, autorange, ASCII with prefix, line-cycle integration,
        continuous: reads trigger nothing), zero check on (``C1X``), zero correct (``C2X``), zero
        check off (``C0X``).  No reading is taken while zero check is on.  The status word is read
        back: zero check off, REL off, continuous, else :class:`PicoammeterError`."""
        with self._lock:
            self._write(CMD_SETUP)
            self._write(CMD_ZERO_CHECK_ON)
            self._sleep(ZERO_CHECK_SETTLE_S)
            self._write(CMD_ZERO_CORRECT)
            self._sleep(ZERO_CORRECT_S)
            self._write(CMD_ZERO_CHECK_OFF)
            self._sleep(UNZERO_SETTLE_S)
            status = self.status()
            fields = dict(re.findall(r"([A-Z])(\d)", status[3:]))  # after the "486" model number
            if fields.get("C") != "0" or fields.get("Z") != "0" or fields.get("T") != "4":
                raise PicoammeterError(f"486 not measuring after the zero correction (status {status!r})")

    def status(self) -> str:
        """The 486's machine status word (``U0``), e.g. ``486A0B0C0G0…T1Y0Z1c0``."""
        with self._lock:
            self._write(CMD_STATUS)
            try:
                return self.inst.read().strip()
            except Exception as e:  # noqa: BLE001
                raise PicoammeterLostError(f"status: {e}") from e

    def read_current_a(self) -> float:
        with self._lock:
            if self.inst is None:
                raise PicoammeterLostError("not connected")
            try:
                text = self.inst.read()
            except Exception as e:  # noqa: BLE001
                raise PicoammeterLostError(f"read: {e}") from e
        return parse_reading(text)

    @property
    def description(self) -> str:
        return f"{self.name} on {self.resource}"


class SimulatedPicoammeter(Picoammeter):
    name = "Simulated picoammeter"

    def __init__(self, source: Callable[[], float] | None = None, noise_a: float = 0.05e-12, seed: int = 0):
        self.source = source or (lambda: 0.0)
        self.noise_a = float(noise_a)
        self._rng = np.random.default_rng(seed)
        self.opened = False
        self.zero_corrections = 0

    def open(self) -> "SimulatedPicoammeter":
        self.opened = True
        self.zero_correct()
        return self

    def close(self) -> None:
        self.opened = False

    def zero_correct(self) -> None:
        self.zero_corrections += 1

    def read_current_a(self) -> float:
        if not self.opened:
            raise PicoammeterLostError("not connected")
        # the cup collects electrons: a negative current at the input
        return -float(self.source()) + float(self._rng.normal(0.0, self.noise_a))


@dataclass
class CurrentReading:
    current_a: float | None  # absolute value; None: no valid reading
    t: float  # time.monotonic()
    error: str = ""
    connected: bool = False  # the monitor's connection when this was taken


class BeamCurrentMonitor:
    """The global beam current: polls *meter* every *interval_s* in a thread.  :attr:`current_a`
    is the latest absolute reading (A), None when there is none (not connected, overflow, error).

    A long-lived handle: :attr:`connected` is True or False, a lost instrument is closed (so the
    next connect really reopens it, with the zero correction) and retried every
    :data:`RETRY_S`; :meth:`reconnect` closes and reopens it now, in the polling thread.
    Listeners get every :class:`CurrentReading` (from the polling thread, or the caller of
    :meth:`read`); its ``connected`` tells a connection change: one with ``connected=False`` is
    emitted on every loss / failed connect / reconnect, the first reading after a connect has
    ``connected=True``."""

    def __init__(self, meter: Picoammeter | None, interval_s: float = POLL_INTERVAL_S):
        self.meter = meter
        self.interval_s = float(interval_s)
        self.connected = False
        self.error = ""
        self.last = CurrentReading(None, 0.0, "not started")
        self._listeners: list = []
        self._lock = threading.RLock()  # one reader of the instrument at a time
        self._stop = threading.Event()
        self._wake = threading.Event()  # cut the polling wait short (stop, reconnect)
        self._reconnect = threading.Event()  # a reconnect asked for, done by the polling thread
        self._thread: threading.Thread | None = None

    # ------------------------------------------------------------------ life cycle
    def start(self) -> "BeamCurrentMonitor":
        """Connect (with the zero correction) and start polling; a failed connect is kept in
        :attr:`error` and retried by the polling thread."""
        if not self._connect():
            self._emit(self.last)
        self._start_thread()
        return self

    def _start_thread(self) -> None:
        if self.meter is None or (self._thread is not None and self._thread.is_alive()):
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="beam-current", daemon=True)
        self._thread.start()

    def reconnect(self) -> None:
        """Close the picoammeter and connect again (with the zero correction), at once, in the
        polling thread (started if need be): returns immediately, any thread.  The result comes
        to the listeners (``connected``) and :attr:`connected` / :attr:`error`."""
        if self.meter is None:
            self.error = "no picoammeter"
            self.last = CurrentReading(None, time.monotonic(), self.error)
            self._emit(self.last)
            return
        self._reconnect.set()
        self._wake.set()
        self._start_thread()

    def _connect(self) -> bool:
        if self.meter is None:
            self.error = "no picoammeter"
            return False
        with self._lock:
            if self.connected:
                return True
            try:
                self.meter.open()
            except Exception as e:  # noqa: BLE001
                self.error = str(e) or type(e).__name__
                self.last = CurrentReading(None, time.monotonic(), self.error)
                try:  # nothing half open left behind
                    self.meter.close()
                except Exception:  # noqa: BLE001
                    pass
                return False
            self.connected, self.error = True, ""
            return True

    def _disconnect(self, why: str) -> CurrentReading:
        """Close the meter (VISA session released: the next connect reopens it and zero corrects),
        not connected, *why* kept in :attr:`error`; the reading to emit."""
        with self._lock:
            if self.meter is not None:
                try:
                    self.meter.close()
                except Exception:  # noqa: BLE001
                    pass
            self.connected, self.error = False, why
            self.last = CurrentReading(None, time.monotonic(), why)
            return self.last

    def stop(self, timeout: float = 2.0) -> None:
        self._stop.set()
        self._wake.set()
        t, self._thread = self._thread, None
        if t is not None and t is not threading.current_thread():
            t.join(timeout)

    def close(self) -> None:
        self.stop()
        with self._lock:
            if self.meter is not None:
                try:
                    self.meter.close()
                except Exception:  # noqa: BLE001
                    pass
            self.connected = False

    def _run(self) -> None:
        retry = 0.0
        while True:
            self._wake.wait(self.interval_s)
            self._wake.clear()
            if self._stop.is_set():
                return
            if self._reconnect.is_set():
                self._reconnect.clear()
                self._emit(self._disconnect("reconnecting"))
                retry = 0.0
            if not self.connected:
                if time.monotonic() < retry:
                    continue
                if not self._connect():
                    retry = time.monotonic() + RETRY_S
                    self._emit(self.last)
                    continue
            self.read()

    # ------------------------------------------------------------------ readings
    def read(self) -> CurrentReading:
        """One reading now (also called by the polling thread)."""
        with self._lock:
            if not self.connected:
                r = CurrentReading(None, time.monotonic(), self.error or "not connected")
            else:
                try:
                    r = CurrentReading(abs(float(self.meter.read_current_a())), time.monotonic(),
                                       connected=True)
                except PicoammeterLostError as e:  # lost instrument: closed, reconnected later
                    r = self._disconnect(str(e) or type(e).__name__)
                except PicoammeterError as e:  # overflow, unreadable: still connected
                    r = CurrentReading(None, time.monotonic(), str(e), connected=True)
                except Exception as e:  # noqa: BLE001 - lost instrument
                    r = self._disconnect(str(e) or type(e).__name__)
            self.last = r
        self._emit(r)
        return r

    def average(self, n: int = 5, interval_s: float | None = None) -> float:
        """Mean of *n* fresh absolute readings (A); raises :class:`PicoammeterError` without one."""
        vals, why = [], ""
        for k in range(max(1, int(n))):
            if k:
                time.sleep(self.interval_s if interval_s is None else interval_s)
            r = self.read()
            if r.current_a is None:
                why = r.error
            else:
                vals.append(r.current_a)
        if not vals:
            raise PicoammeterError(f"no beam current reading ({why or 'not connected'})")
        return float(np.mean(vals))

    def zero_correct(self) -> None:
        with self._lock:
            if not self.connected:
                raise PicoammeterError(self.error or "not connected")
            try:
                self.meter.zero_correct()
            except PicoammeterLostError as e:
                self._emit(self._disconnect(str(e)))
                raise

    @property
    def current_a(self) -> float | None:
        return self.last.current_a

    @property
    def description(self) -> str:
        return self.meter.description if self.meter is not None else "none"

    # ------------------------------------------------------------------ listeners
    def add_listener(self, fn) -> None:
        self._listeners.append(fn)

    def remove_listener(self, fn) -> None:
        try:
            self._listeners.remove(fn)
        except ValueError:
            pass

    def _emit(self, r: CurrentReading) -> None:
        for fn in list(self._listeners):
            try:
                fn(r)
            except Exception:  # noqa: BLE001 - a listener never stops the polling
                pass


def create_picoammeter(kind: str, resource: str = DEFAULT_RESOURCE, source=None) -> Picoammeter | None:
    """``"keithley486"`` → :class:`Keithley486`, ``"sim"`` → :class:`SimulatedPicoammeter`, ``"none"`` → None."""
    k = (kind or "none").lower()
    if k in ("keithley486", "486", "k486"):
        return Keithley486(resource or DEFAULT_RESOURCE)
    if k in ("sim", "simulated", "simulator"):
        return SimulatedPicoammeter(source)
    if k == "none":
        return None
    raise ValueError(f"unknown picoammeter kind {kind!r}")


def format_current(a: float | None) -> str:
    """``123.4 pA`` / ``1.234 nA`` / ``—``."""
    if a is None or not np.isfinite(a):
        return "—"
    a = abs(float(a))
    for scale, unit in ((1e-6, "µA"), (1e-9, "nA"), (1e-12, "pA")):
        if a >= scale:
            return f"{a / scale:.4g} {unit}"
    return f"{a * 1e15:.3g} fA"
