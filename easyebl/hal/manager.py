"""Shared access to one DAQ device.

There is exactly one :class:`DAQManager` per physical device.  Application
modules (imaging, alignment, lithography, GUIs, …) each obtain their own
:class:`DAQHandle`::

    mgr = DAQManager(SimulatedBackend(cfg)).open()
    imaging = mgr.get_handle("imaging")
    litho = mgr.get_handle("litho")

Rules enforced here (not in the backends):

* **One hardware-timed operation at a time.**  ``run_stream`` takes the device
  operation lock.  A second caller either waits (``timeout``) or gets
  :class:`DeviceBusyError`.  The manager records which handle is active.
* **External scan control** is a HAL function of its own: ``set_external_control``
  switches the SEM between its internal scan and the DAQ, whatever wires
  (relay enables) the configuration maps it to.  It is claimed exclusively
  (resource ``"external_control"``), refused while a stream runs, blanks the
  beam before switching, and is handed back to the SEM (internal scan) when
  the holding handle is closed or the manager shuts down.
* **Exclusive claims for auxiliary resources.**  Software-timed lines can only
  be driven by the handle that claimed them.  Arbitrary named resources
  (``"stage"``, ``"sem_serial"`` …) can be claimed too, so the same mechanism
  coordinates future subsystems.
* **Exclusive lease.**  ``with handle.exclusive("EDS map"):`` gives one handle
  the device for a whole job (EDS spectra, maps): streams, static writes and
  switches of every other handle are refused with :class:`LeaseHeldError`
  meanwhile.  Handles registered with :meth:`DAQHandle.set_preemptible` (the
  live SEM image) are asked to stop and are told when the lease ends, so they
  can resume; a handle that is not preemptible (an exposure) is waited for.
  The lease can switch the SEM to external scan for its duration and restores
  the previous state afterwards.
* **Safe state.**  After every stream – normal end, abort or exception – the
  beam is blanked and parked.  Static writes are rejected while a stream is
  running.
* **Output validation.**  Rate limits, AO voltage limits (and NaN/inf), AI
  channel names and marker line names are checked before/while streaming.
* **Lost connection.**  If the device stops answering (USB unplugged, power
  cycled), the failing call raises :class:`DeviceLostError`, the manager
  marks the device disconnected (beam state unknown), every further operation
  fails immediately instead of hanging, and a :class:`ReconnectWatchdog`
  probes the device.  When it is back the manager reopens it, writes the safe
  state, selects the SEM's internal scan and then re-applies the external-scan
  request and static lines of handles that still hold them.  Listeners get
  ``device_lost`` / ``device_restored`` events; :meth:`wait_connected` blocks
  until the device is back.
* **Connected / not connected.**  The manager is a long-lived object: with
  ``open(allow_missing=True)`` it is created opened even when the device is
  absent *or* refuses to open (e.g. :class:`DeviceBusyError` – another program
  holds the device lock); it then starts not connected, keeps the reason in
  :attr:`DAQManager.lost_reason` and the watchdog retries (a device that
  refused is retried every ``busy_retry_interval_s`` without being probed).
  :meth:`DAQManager.reopen` (``reconnect(force=True)``) closes and reopens the
  device inside the same manager at any time, unless a stream or a lease is
  active (:attr:`DAQManager.busy`).  :attr:`DAQManager.connected` is the state.
* **Blanker release.**  :meth:`DAQManager.release_blanker` (the main window's
  *Release Beam Blanker* button) hands the scan to the SEM and drives the
  blanker to the beam-on level, so the SEM's own computer can image.  Any
  later beam use – a stream, a static write, a scan-source switch, a line
  change, a reconnect – engages the blanker again; listeners get
  ``blanker`` events (``{"released": bool}``) on every change.

Connection events (``add_listener(fn)``, ``fn(event, data)``):

* ``"opened"`` ``{"connected": bool}`` – :meth:`DAQManager.open` finished.
* ``"device_lost"`` ``{"reason": str}`` – now not connected (unplugged, refused,
  or ``{"reason": "reopening", "reopen": True}`` when :meth:`DAQManager.reopen`
  takes a connected device down; a failed reopen follows with the real reason).
* ``"device_restored"`` ``{"external_control": bool | None}`` – connected again
  (watchdog reconnect or a successful reopen).
* ``"closed"`` ``{}`` – :meth:`DAQManager.close`.

Callbacks (``on_ai``, ``progress``, listeners) run in the streaming thread
while the device lock is held: keep them short and never block on another
thread that may itself be waiting for the device (e.g. a GUI thread calling
``close()``).  GUIs should forward data through queued signals.
"""
from __future__ import annotations

import atexit
import contextlib
from dataclasses import dataclass
import itertools
import threading
import time
from typing import Callable, Iterable, Iterator, Sequence
import weakref

import numpy as np

from ..core.waveform import OutputChunk
from .backend import (
    AIConsumer,
    DAQBackend,
    DeviceBusyError,
    DeviceLostError,
    HALError,
    ResourceConflictError,
    StreamResult,
    VoltageRangeError,
)
from .config import AI_TERMINALS, AUX_OUTPUTS
from .connection import ReconnectWatchdog


__all__ = ["DAQManager", "DAQHandle", "BeamState", "EXTERNAL_CONTROL", "LeaseHeldError", "Lease"]


class LeaseHeldError(DeviceBusyError):
    """Another handle holds the device's exclusive lease (see :meth:`DAQHandle.exclusive`)."""


@dataclass(frozen=True)
class Lease:
    owner: str
    reason: str
    t_start: float

#: Resource name of the SEM internal/external scan switch.
EXTERNAL_CONTROL = "external_control"

Listener = Callable[[str, dict], None]

#: Errors that describe a *request* problem, never a lost device (no probing needed).
_LOGICAL_ERRORS = (ValueError, TypeError, KeyError, DeviceBusyError, ResourceConflictError, VoltageRangeError)


@dataclass
class BeamState:
    x_v: float
    y_v: float
    blank: bool


def _unknown_beam() -> BeamState:
    # never claim the beam is blanked if we could not blank it
    return BeamState(float("nan"), float("nan"), False)


class DAQManager:
    """Owner of a backend; hands out :class:`DAQHandle` objects."""

    def __init__(self, backend: DAQBackend, auto_reconnect: bool = True, reconnect_interval_s: float = 0.5,
                 busy_retry_interval_s: float = 5.0):
        self.backend = backend
        self.auto_reconnect = auto_reconnect
        #: retry interval while the device refuses to open (e.g. held by another program)
        self.busy_retry_interval_s = float(busy_retry_interval_s)
        self._slow_retry = False  # the last failure was a refusal (busy …), not a missing device
        self._retry_at = 0.0  # monotonic time of the next attempt in slow-retry mode
        self._op_lock = threading.Lock()
        self._state = threading.RLock()
        self._claims: dict[str, "DAQHandle"] = {}
        self._handles: "weakref.WeakSet[DAQHandle]" = weakref.WeakSet()
        self._active: DAQHandle | None = None
        self._active_abort: threading.Event | None = None
        self._listeners: list[Listener] = []
        self._ids = itertools.count(1)
        self._beam = BeamState(backend.config.park_x_v, backend.config.park_y_v, True)
        self._line_state: dict[str, bool] = {}
        self._external: bool | None = None  # actual state (None = unknown / not configured)
        self._external_wanted = False  # what the holder of "external_control" asked for
        self._aux_state: dict[str, float] = {k: 0.0 for k in AUX_OUTPUTS}
        self._opened = False
        self._connected = threading.Event()
        self._lost_reason: str | None = None
        self.disconnects = 0
        self.reconnects = 0
        self._watchdog = ReconnectWatchdog(self, reconnect_interval_s)
        self._atexit = None
        # exclusive lease
        self._lease_handle: DAQHandle | None = None
        self._lease: Lease | None = None
        self._lease_depth = 0
        self._lease_cv = threading.Condition(self._state)
        self._lease_restore_external: bool | None = None
        self._preemptible: "weakref.WeakKeyDictionary[DAQHandle, tuple]" = weakref.WeakKeyDictionary()
        self._blanker_released = False
        self._ai_taps: dict = {}  # id -> (logical AI channel, fn(samples, rate))
        self._tap_ids = itertools.count(1)
        self._release_handle: DAQHandle | None = None

    # ------------------------------------------------------------------ lifecycle
    def open(self, allow_missing: bool = False) -> "DAQManager":
        """Open the device (safe state, SEM internal scan).

        With *allow_missing* a device that cannot be opened is not an error:
        the manager starts opened but not connected (reason in :attr:`lost_reason`)
        and connects as soon as it can.  A device that is absent is probed every
        ``reconnect_interval_s``; one that refused to open (e.g.
        :class:`DeviceBusyError`: another program holds it) is retried every
        ``busy_retry_interval_s`` without being probed.
        """
        if self._opened:
            return self
        try:
            with self._op_lock:
                self.backend.open()
                self._bring_up()
        except Exception as e:  # noqa: BLE001
            lost = self._as_lost(e)
            if lost is None or not allow_missing:
                try:
                    self.backend.close()
                except Exception:  # noqa: BLE001
                    pass
            if not allow_missing:
                raise lost if lost is not None and lost is not e else e
            self._opened = True
            self._register_atexit()
            self._emit("opened", {"connected": False})
            self._mark_lost(lost if lost is not None else e, slow=lost is None)
            return self
        self._opened = True
        self._connected.set()
        self._register_atexit()
        self._emit("opened", {"connected": True})
        return self

    def _bring_up(self) -> None:
        """Safe state, internal scan, then re-apply what handles still hold (op lock held)."""
        self._engage_blanker()
        self.backend.safe_state()
        with self._state:
            self._beam = BeamState(self.config.park_x_v, self.config.park_y_v, True)
        if self.has_external_control:
            # a defined start: the SEM drives its own scan
            self.backend.set_external_control(False)
            with self._state:
                self._external = False
                want = self._external_wanted and EXTERNAL_CONTROL in self._claims
            if want:
                self.backend.set_external_control(True)
                with self._state:
                    self._external = True
        with self._state:
            lines = {n: v for n, v in self._line_state.items() if n in self._claims}
            aux = {n: (v if n in self._claims else 0.0) for n, v in self._aux_state.items()}
        for name, value in lines.items():
            self.backend.set_static_line(name, value)
        for name, volts in aux.items():  # aux outputs: 0 V unless a handle holds a value
            self.backend.set_aux_output(name, volts)

    def _register_atexit(self) -> None:
        # if the program ends without close() (e.g. an unhandled exception), still give the scan
        # and the beam back to the SEM (blanker released, as at a normal shutdown); a weak reference
        # keeps the manager collectable
        ref = weakref.ref(self)

        def _at_exit():
            m = ref()
            if m is not None:
                try:
                    m.close(release_blanker=True)
                except Exception:  # noqa: BLE001
                    pass

        self._atexit = _at_exit
        atexit.register(_at_exit)

    def close(self, release_blanker: bool = False) -> None:
        """Stop, blank, give the scan back to the SEM, zero the aux outputs and close the device.
        With *release_blanker* (easyEBL shutting down) the beam is left on at the park position –
        the blanker released – so the SEM images as normal afterwards."""
        self._watchdog.stop()
        with self._state:
            if self._active_abort is not None:
                self._active_abort.set()
        # wait for a running stream to finish its cleanup
        with self._op_lock:
            if self._opened:
                try:
                    if self._connected.is_set():
                        self._engage_blanker()
                        self.backend.safe_state()
                        if self.has_external_control and self._external:
                            self.backend.set_external_control(False)  # give the scan back to the SEM
                            self._external = False
                        for name, volts in list(self._aux_state.items()):
                            if volts:
                                self.backend.set_aux_output(name, 0.0)
                                self._aux_state[name] = 0.0
                        if release_blanker:
                            self.backend.released_state()
                            with self._state:
                                self._beam = BeamState(float(self.config.park_x_v), float(self.config.park_y_v),
                                                       False)
                                self._blanker_released = True
                            self._emit("blanker", {"released": True})
                except Exception as e:  # noqa: BLE001 - closing must always complete
                    if self._as_lost(e) is None:
                        self._emit("error", {"message": f"close: {e}"})
                finally:
                    try:
                        if release_blanker:
                            self.backend.close(release_blanker=True)
                        else:
                            self.backend.close()
                    except Exception:  # noqa: BLE001
                        pass
                    self._opened = False
                    self._connected.clear()
                    if self._atexit is not None:
                        atexit.unregister(self._atexit)
                        self._atexit = None
                    self._emit("closed", {})

    def __enter__(self) -> "DAQManager":
        return self.open()

    def __exit__(self, *exc) -> None:
        self.close()

    # -------------------------------------------------------------- connection
    @property
    def is_open(self) -> bool:
        return self._opened

    @property
    def connected(self) -> bool:
        """True while the device is open and answering; False = not connected (see :attr:`lost_reason`)."""
        return self._connected.is_set()

    @property
    def lost_reason(self) -> str | None:
        with self._state:
            return self._lost_reason

    def wait_connected(self, timeout: float | None = None) -> bool:
        """Block until the device is connected (True) or *timeout* expires (False)."""
        return self._connected.wait(timeout)

    @property
    def reconnecting(self) -> bool:
        return self._watchdog.running

    def _as_lost(self, e: BaseException) -> DeviceLostError | None:
        """Classify a backend failure: a :class:`DeviceLostError` if the device is gone."""
        if isinstance(e, DeviceLostError):
            return e
        if isinstance(e, _LOGICAL_ERRORS):
            return None
        try:
            lost = self.backend.is_device_lost(e)
        except Exception:  # noqa: BLE001
            lost = False
        if not lost:
            # unknown failure: ask the device whether it is still there (harmless probe)
            try:
                lost = not self.backend.probe()
            except Exception:  # noqa: BLE001
                lost = True
        if lost:
            err = DeviceLostError(f"device {self.config.device} not responding: {e}")
            err.__cause__ = e
            return err
        return None

    def _mark_lost(self, err: BaseException, slow: bool = False) -> None:
        """Not connected because of *err*; *slow*: it refused to open (retry slowly, no probing)."""
        with self._state:
            was = self._connected.is_set()
            self._connected.clear()
            self._beam = _unknown_beam()
            if self.has_external_control:
                self._external = None
            self._lost_reason = str(err)
            self._slow_retry = bool(slow)
            if slow:
                self._retry_at = time.monotonic() + self.busy_retry_interval_s
            if self._active_abort is not None:
                self._active_abort.set()
        if was:
            self.disconnects += 1
        self._engage_blanker()  # unknown now; the next use blanks it again
        self._emit("device_lost", {"reason": str(err)})
        if self.auto_reconnect and self._opened:
            self._watchdog.start()

    def _try_reconnect(self) -> bool:
        """One reconnect attempt (watchdog thread).  True when the device is back."""
        if not self._opened or self._connected.is_set():
            return True
        with self._state:
            slow, retry_at = self._slow_retry, self._retry_at
        if slow:
            # the device refused to open (another program holds it …): do not probe or reset a
            # device someone else drives; just try to open it again now and then
            if time.monotonic() < retry_at:
                return False
        elif not self.backend.probe():
            return False
        if not self._op_lock.acquire(timeout=1.0):
            return False
        try:
            if not self._opened or self._connected.is_set():  # e.g. reopen() got there first
                return True
            self.backend.recover()
            self._bring_up()
        except Exception as e:  # noqa: BLE001
            refused = self._is_refusal(e)
            with self._state:
                self._beam = _unknown_beam()
                self._lost_reason = str(e) if refused else f"reconnect failed: {e}"
                self._slow_retry = refused
                if refused:
                    self._retry_at = time.monotonic() + self.busy_retry_interval_s
            return False
        finally:
            self._op_lock.release()
        self._set_connected()
        return True

    @staticmethod
    def _is_refusal(e: BaseException) -> bool:
        """The device answered but refused (busy elsewhere, bad request): retry slowly."""
        return isinstance(e, _LOGICAL_ERRORS) and not isinstance(e, DeviceLostError)

    def _set_connected(self) -> None:
        with self._state:
            self._lost_reason = None
            self._slow_retry = False
        self.reconnects += 1
        self._connected.set()
        self._emit("device_restored", {"external_control": self._external})

    def reconnect(self, timeout: float = 5.0, force: bool = False) -> bool:
        """Try to reconnect now (also starts the watchdog); True if connected within *timeout*.

        Already connected: returns True at once, unless *force* – then the device is closed
        and opened again (:meth:`reopen`)."""
        if not self._opened:
            raise HALError("manager is not open")
        if force:
            return self.reopen(timeout)
        if self._connected.is_set():
            return True
        with self._state:
            self._retry_at = 0.0  # a refused device: try again right away
        self._watchdog.start()
        return self._connected.wait(timeout)

    @property
    def busy_reason(self) -> str | None:
        """Why :meth:`reopen` would be refused now (a stream runs / a lease is held), else None."""
        with self._state:
            if self._active is not None:
                return f"'{self._active.owner}' is using the DAQ (stream running)"
            if self._lease is not None:
                return f"the DAQ is reserved by '{self._lease.owner}' ({self._lease.reason})"
        return None

    @property
    def busy(self) -> bool:
        """True while a hardware-timed stream runs or an exclusive lease is held."""
        return self.busy_reason is not None

    def reopen(self, timeout: float = 5.0) -> bool:
        """Close the device and open it again inside this manager (the user's *Reconnect*).

        Works connected or not.  Refused with :class:`DeviceBusyError` while a stream runs or
        a lease is held (:attr:`busy`), or if a short operation does not end within *timeout*.
        The beam is blanked, the backend reopened (:meth:`DAQBackend.recover`) and the state
        re-applied as after a reconnect (safe state, internal scan, then the external scan and
        lines handles still hold).  Returns :attr:`connected`; a device that cannot be opened
        leaves the manager not connected (reason in :attr:`lost_reason`, watchdog retrying).
        Events: ``device_lost`` ``{"reason": "reopening", "reopen": True}`` if it was
        connected, then ``device_restored`` – or ``device_lost`` with the failure reason."""
        if not self._opened:
            raise HALError("manager is not open")
        why = self.busy_reason
        if why:
            raise DeviceBusyError(f"cannot reconnect the DAQ now: {why}")
        if not self._op_lock.acquire(timeout=max(0.0, float(timeout))):
            raise DeviceBusyError(f"cannot reconnect the DAQ now: '{self.active_owner or 'an operation'}' "
                                  f"did not finish within {timeout:g} s")
        err: BaseException | None = None
        try:
            why = self.busy_reason  # a stream or lease may have started meanwhile
            if why:
                raise DeviceBusyError(f"cannot reconnect the DAQ now: {why}")
            was = self._connected.is_set()
            self._connected.clear()  # every other operation fails fast meanwhile
            if was:
                try:  # leave the beam blanked before the session goes away
                    self._engage_blanker()
                    self.backend.safe_state()
                except Exception:  # noqa: BLE001 - the old session may be dead
                    pass
            with self._state:
                self._beam = _unknown_beam()
                if self.has_external_control:
                    self._external = None
                self._lost_reason = "reopening"
            if was:
                self._emit("device_lost", {"reason": "reopening", "reopen": True})
            try:
                self.backend.recover()
                self._bring_up()
            except Exception as e:  # noqa: BLE001
                err = e
        finally:
            self._op_lock.release()
        if err is None:
            self._set_connected()
            return True
        self._mark_lost(err, slow=self._is_refusal(err))
        return False

    #: default sample rate of a static AI read (1000 samples = 10 ms)
    DEFAULT_STATIC_AI_RATE = 100e3

    def _call(self, fn, *args):
        """Run a backend call; a lost device is reported and turned into DeviceLostError."""
        try:
            return fn(*args)
        except Exception as e:  # noqa: BLE001
            lost = self._as_lost(e)
            if lost is None:
                raise
            self._mark_lost(lost)
            raise lost from e

    def _require_connected(self) -> None:
        if not self._connected.is_set():
            raise DeviceLostError(
                f"device {self.config.device} is not connected"
                + (f" ({self._lost_reason})" if self._lost_reason else "")
                + (" – reconnecting" if self._watchdog.running else "")
            )

    # -------------------------------------------------------------------- queries
    @property
    def config(self):
        return self.backend.config

    def capabilities(self):
        return self.backend.capabilities()

    @property
    def is_busy(self) -> bool:
        return self._op_lock.locked()

    @property
    def active_owner(self) -> str | None:
        with self._state:
            return self._active.owner if self._active else None

    @property
    def beam_state(self) -> BeamState:
        with self._state:
            return BeamState(self._beam.x_v, self._beam.y_v, self._beam.blank)

    @property
    def has_external_control(self) -> bool:
        return bool(self.config.external_control_lines)

    @property
    def external_control(self) -> bool | None:
        """True = the SEM scans from the DAQ, False = internal scan, None = not configured/unknown."""
        with self._state:
            return self._external

    @property
    def aux_state(self) -> dict:
        """{aux output: (physical channel or None for a dummy, last value in V)}."""
        with self._state:
            vals = dict(self._aux_state)
        return {n: (self.config.aux_physical(n), v) for n, v in vals.items()}

    @property
    def line_state(self) -> dict:
        with self._state:
            return dict(self._line_state)

    def handles(self) -> list["DAQHandle"]:
        return [h for h in list(self._handles) if not h.closed]

    def claims(self) -> dict[str, str]:
        with self._state:
            return {r: h.owner for r, h in self._claims.items()}

    # ------------------------------------------------------------------ handles
    def get_handle(self, owner: str) -> "DAQHandle":
        h = DAQHandle(self, owner, next(self._ids))
        self._handles.add(h)
        self._emit("handle_created", {"owner": owner})
        return h

    def abort_all(self) -> None:
        """Abort whatever stream is running (emergency stop)."""
        with self._state:
            if self._active_abort is not None:
                self._active_abort.set()

    # ---------------------------------------------------------------- listeners
    def add_listener(self, fn: Listener) -> None:
        self._listeners.append(fn)

    def remove_listener(self, fn: Listener) -> None:
        if fn in self._listeners:
            self._listeners.remove(fn)

    def _emit(self, event: str, data: dict) -> None:
        for fn in list(self._listeners):
            try:
                fn(event, data)
            except Exception:  # listeners must never break hardware control
                pass

    # -------------------------------------------------------------- lease
    @property
    def lease(self) -> Lease | None:
        """The current exclusive lease (owner, reason, start time) or None."""
        with self._state:
            return self._lease

    def wait_lease_free(self, timeout: float | None = None, owner: str | None = None) -> bool:
        """Wait until no lease is held (or it is held by *owner*); True if so."""
        deadline = None if timeout is None else time.monotonic() + timeout
        with self._lease_cv:
            while self._lease_handle is not None and self._lease_handle.owner != owner:
                left = None if deadline is None else deadline - time.monotonic()
                if left is not None and left <= 0:
                    return False
                self._lease_cv.wait(left)
            return True

    def _check_lease(self, handle: "DAQHandle") -> None:
        with self._state:
            h = self._lease_handle
            if h is not None and h is not handle:
                raise LeaseHeldError(f"the DAQ is reserved by '{h.owner}' ({self._lease.reason})")

    def _set_preemptible(self, handle: "DAQHandle", on_preempt, on_resume) -> None:
        with self._state:
            if on_preempt is None:
                self._preemptible.pop(handle, None)
            else:
                self._preemptible[handle] = (on_preempt, on_resume)

    def _acquire_lease(self, handle: "DAQHandle", reason: str, timeout: float, external_control) -> None:
        deadline = time.monotonic() + max(0.0, timeout)
        with self._lease_cv:
            if self._lease_handle is handle:  # re-entrant
                self._lease_depth += 1
                return
            while self._lease_handle is not None:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise LeaseHeldError(f"the DAQ is reserved by '{self._lease_handle.owner}' ({self._lease.reason})")
                self._lease_cv.wait(left)
            self._lease_handle = handle
            self._lease = Lease(handle.owner, str(reason), time.time())
            self._lease_depth = 1
            self._lease_restore_external = None
            active = self._active
            others = [(h, cb) for h, cb in self._preemptible.items() if h is not handle]
        ok = False
        try:
            self._require_connected()
            self._emit("lease", {"owner": handle.owner, "reason": str(reason), "active": True})
            # ask preemptible handles to give the device up (they resume when the lease ends)
            for h, (pre, _res) in others:
                try:
                    pre(self._lease)
                except Exception as e:  # noqa: BLE001
                    self._emit("error", {"owner": h.owner, "message": f"preempt callback failed: {e}"})
            if active is not None and active is not handle and active not in dict(others):
                self._emit("info", {"owner": handle.owner, "message": f"waiting for '{active.owner}' to finish"})
            # the device is ours once the running stream (if any) has ended
            left = max(0.0, deadline - time.monotonic())
            if not self._op_lock.acquire(timeout=left if left > 0 else 0.001):
                raise LeaseHeldError(
                    f"'{self.active_owner}' did not release the DAQ within {timeout:.1f} s – lease not granted")
            self._op_lock.release()
            if external_control and self.has_external_control and self._external is not True:
                self._lease_restore_external = bool(self._external)
                self._switch_external(handle, True, wait=2.0)
            ok = True
        finally:
            if not ok:
                self._end_lease(handle)

    def _release_lease(self, handle: "DAQHandle") -> None:
        with self._state:
            if self._lease_handle is not handle:
                return
            self._lease_depth -= 1
            if self._lease_depth > 0:
                return
        self._end_lease(handle)

    def _end_lease(self, handle: "DAQHandle") -> None:
        restore = self._lease_restore_external
        try:
            if restore is not None and self._connected.is_set():
                with self._state:
                    want = self._external_wanted and EXTERNAL_CONTROL in self._claims
                if self._external != want:
                    try:
                        self._switch_external(handle, want, wait=5.0)
                    except Exception as e:  # noqa: BLE001 - ending the lease must not fail
                        self._emit("error", {"owner": handle.owner, "message": f"could not restore the scan source: {e}"})
        finally:
            with self._lease_cv:
                lease = self._lease
                self._lease_handle = None
                self._lease = None
                self._lease_depth = 0
                self._lease_restore_external = None
                others = [(h, cb) for h, cb in self._preemptible.items() if h is not handle]
                self._lease_cv.notify_all()
            self._emit("lease", {"owner": handle.owner, "reason": lease.reason if lease else "", "active": False})
            for h, (_pre, res) in others:
                if res is None:
                    continue
                try:
                    res()
                except Exception as e:  # noqa: BLE001
                    self._emit("error", {"owner": h.owner, "message": f"resume callback failed: {e}"})

    # -------------------------------------------------------------- internals
    def _claim(self, handle: "DAQHandle", resources: Sequence[str]) -> None:
        with self._state:
            for r in resources:
                holder = self._claims.get(r)
                if holder is not None and holder is not handle:
                    raise ResourceConflictError(f"'{r}' is claimed by '{holder.owner}'")
            for r in resources:
                self._claims[r] = handle
        self._emit("claim", {"owner": handle.owner, "resources": list(resources)})

    def _release(self, handle: "DAQHandle", resources: Sequence[str] | None) -> None:
        with self._state:
            if resources is None:
                resources = [r for r, h in self._claims.items() if h is handle]
            resources = list(resources)
            give_back = EXTERNAL_CONTROL in resources and self._claims.get(EXTERNAL_CONTROL) is handle
        if give_back:
            with self._state:
                self._external_wanted = False
                leased_by_other = self._lease_handle is not None and self._lease_handle is not handle
                if leased_by_other and self._lease_restore_external is None:
                    self._lease_restore_external = bool(self._external)  # restored when the lease ends
            if leased_by_other:
                pass  # the lease holder uses the external scan; it is handed back when the lease ends
            elif self._external is not False:
                try:
                    self._switch_external(handle, False, wait=5.0)
                except DeviceLostError:
                    pass  # the device comes back in internal scan (reconnect selects it)
                except Exception as e:  # noqa: BLE001 - releasing must not fail; report instead
                    self._emit("error", {"owner": handle.owner, "message": f"could not return scan to the SEM: {e}"})
        for r in resources:
            if r in AUX_OUTPUTS and self._claims.get(r) is handle and self._aux_state.get(r):
                try:  # a released aux output goes back to 0 V
                    self._write_aux(handle, r, 0.0, wait=5.0, check_lease=False)
                except DeviceLostError:
                    with self._state:
                        self._aux_state[r] = 0.0
                except Exception as e:  # noqa: BLE001
                    self._emit("error", {"owner": handle.owner, "message": f"could not reset {r}: {e}"})
        with self._state:
            for r in resources:
                if self._claims.get(r) is handle:
                    del self._claims[r]
        self._emit("release", {"owner": handle.owner, "resources": list(resources)})

    def _holds(self, handle: "DAQHandle", resource: str) -> bool:
        with self._state:
            return self._claims.get(resource) is handle

    def _static(self, handle: "DAQHandle", x_v: float, y_v: float, blank: bool) -> None:
        lim = self.config.ao_limit_v
        if not (np.isfinite(x_v) and np.isfinite(y_v)):
            raise VoltageRangeError("static position must be finite")
        if abs(x_v) > lim or abs(y_v) > lim:
            raise VoltageRangeError(f"static position ({x_v:.4g}, {y_v:.4g}) V exceeds ±{lim} V")
        self._check_lease(handle)
        self._require_connected()
        if not self._op_lock.acquire(blocking=False):
            raise DeviceBusyError(f"device busy (stream owned by '{self.active_owner}')")
        try:
            self._engage_blanker()
            self._call(self.backend.write_static, float(x_v), float(y_v), bool(blank))
            with self._state:
                self._beam = BeamState(float(x_v), float(y_v), bool(blank))
        finally:
            self._op_lock.release()
        self._emit("static", {"owner": handle.owner, "x_v": x_v, "y_v": y_v, "blank": blank})

    # ------------------------------------------------------------ AI taps
    def add_ai_tap(self, channel: str, fn) -> int:
        """Watch logical AI *channel* of every stream that acquires it (and hands its data to a
        consumer): ``fn(samples, rate)`` gets each block's row (1-D volts, valid during the call)
        in the streaming thread, right after the stream's own consumer.  It must be quick and
        never block.  Returns an id for :meth:`remove_ai_tap`."""
        if channel not in self.config.ai_channels:
            raise ValueError(f"unknown AI channel '{channel}'; configured: {list(self.config.ai_channels)}")
        k = next(self._tap_ids)
        with self._state:
            taps = dict(self._ai_taps)
            taps[k] = (channel, fn)
            self._ai_taps = taps  # replaced, never mutated: the stream thread reads it without a lock
        return k

    def remove_ai_tap(self, tap_id: int) -> None:
        with self._state:
            taps = dict(self._ai_taps)
            taps.pop(tap_id, None)
            self._ai_taps = taps

    def _tapped(self, on_ai, ai_channels, rate: float):
        """*on_ai* followed by the AI taps of its channels."""
        rows = {c: i for i, c in enumerate(ai_channels)}

        def consume(block):
            on_ai(block)
            taps = self._ai_taps
            if taps:
                for ch, fn in taps.values():
                    i = rows.get(ch)
                    if i is not None:
                        try:
                            fn(block[i], rate)
                        except Exception:  # noqa: BLE001 - a watcher must never disturb a stream
                            pass

        return consume

    # ------------------------------------------------------------ blanker release
    @property
    def blanker_released(self) -> bool:
        """True while the blanker is released by :meth:`release_blanker` (beam on, SEM scans)."""
        with self._state:
            return self._blanker_released

    def _engage_blanker(self) -> None:
        """easyEBL takes the beam again: end a release (the caller then drives the blanker)."""
        with self._state:
            was, self._blanker_released = self._blanker_released, False
        if was:
            self._emit("blanker", {"released": False})

    def release_blanker(self) -> None:
        """Release the beam to the SEM: its internal scan, the blanker at the beam-on level.

        For imaging from the SEM's own computer while easyEBL is idle.  Refused while
        a stream runs, while another handle holds the lease or uses the external scan.
        The next use of the beam by any handle engages the blanker again."""
        if self._release_handle is None or self._release_handle.closed:
            self._release_handle = self.get_handle("blanker release")
        h = self._release_handle
        self._check_lease(h)
        self._require_connected()
        with self._state:
            if self._active is not None:
                raise DeviceBusyError(f"cannot release the blanker while '{self._active.owner}' scans")
            holder = self._claims.get(EXTERNAL_CONTROL)
        if self.has_external_control and self._external is not False:
            if holder is not None and holder is not h:
                raise ResourceConflictError(f"'{holder.owner}' uses the external scan")
            self._switch_external(h, False)
        cfg = self.config
        self._static(h, cfg.park_x_v, cfg.park_y_v, False)  # beam on at the park position
        with self._state:
            self._blanker_released = True
        self._emit("blanker", {"released": True})

    def _read_ai(self, handle: "DAQHandle", channels, samples: int, rate: float | None,
                 ai_range_v: float | None) -> np.ndarray:
        cfg = self.config
        chans = list(cfg.ai_channels) if channels is None else [channels] if isinstance(channels, str) \
            else list(channels)
        unknown = [c for c in chans if c not in cfg.ai_channels]
        if not chans or unknown:
            raise ValueError(f"unknown AI channel(s) {unknown}; configured: {list(cfg.ai_channels)}")
        n = int(samples)
        if not 1 <= n <= 10_000_000:
            raise ValueError("samples must be 1 … 10 000 000")
        top = cfg.max_ai_rate(len(chans))
        r = min(self.DEFAULT_STATIC_AI_RATE, top) if rate is None else float(rate)
        if not 0 < r <= top * (1 + 1e-9):
            raise ValueError(f"AI rate {r:g} S/s outside 0 … {top:g} S/s for {len(chans)} channel(s)")
        self._check_lease(handle)
        self._require_connected()
        if not self._op_lock.acquire(blocking=False):
            raise DeviceBusyError(f"device busy (stream owned by '{self.active_owner}')")
        try:
            return np.asarray(self._call(self.backend.read_ai, chans, n, r, ai_range_v), dtype=float)
        finally:
            self._op_lock.release()

    def _diag_read(self, handle: "DAQHandle", fn, *args):
        """A diagnostic read under the op lock (refused while a stream runs)."""
        self._check_lease(handle)
        self._require_connected()
        if not self._op_lock.acquire(blocking=False):
            raise DeviceBusyError(f"device busy (stream owned by '{self.active_owner}')")
        try:
            return self._call(fn, *args)
        finally:
            self._op_lock.release()

    def _run_ai(self, handle: "DAQHandle", physical: str, rate: float, block: int, on_block,
                ai_range_v: float | None, timeout: float) -> int:
        """AI-only stream (oscilloscope): the beam blanked and parked, the device held."""
        top = self.config.max_ai_rate(1)
        if not 0 < rate <= top * (1 + 1e-9):
            raise ValueError(f"AI rate {rate:g} S/s outside 0 … {top:g} S/s")
        if not 2 <= int(block) <= 10_000_000:
            raise ValueError("block must be 2 … 10 000 000 samples")
        self._check_lease(handle)
        self._require_connected()
        ok = self._op_lock.acquire(timeout=timeout) if timeout > 0 else self._op_lock.acquire(False)
        if not ok:
            raise DeviceBusyError(f"device busy (stream owned by '{self.active_owner}')")
        abort = threading.Event()
        lost = None
        n = 0
        try:
            self._check_lease(handle)
            self._engage_blanker()
            self._blank_here()
            with self._state:
                self._active = handle
                self._active_abort = abort
            self._emit("stream_started", {"owner": handle.owner, "rate": rate, "ai_only": True})
            try:
                n = self.backend.run_ai_stream(physical, float(rate), int(block), on_block, abort, ai_range_v)
            except Exception as e:  # noqa: BLE001
                lost = self._as_lost(e)
                if lost is None:
                    raise
                raise lost from e
            return n
        finally:
            with self._state:
                if self._active is handle:
                    self._active = None
                    self._active_abort = None
            self._op_lock.release()
            if lost is not None:
                self._mark_lost(lost)
            self._emit("stream_finished", {"owner": handle.owner, "aborted": True, "samples": n,
                                           "device_lost": lost is not None})

    def _blank_here(self) -> None:
        """Blank at the current position (park if the position is unknown).  Op lock held."""
        self._engage_blanker()
        b = self._beam
        x, y = (b.x_v, b.y_v) if np.isfinite(b.x_v) and np.isfinite(b.y_v) else (
            self.config.park_x_v, self.config.park_y_v)
        self._call(self.backend.write_static, x, y, True)
        with self._state:
            self._beam = BeamState(x, y, True)

    def _set_line(self, handle: "DAQHandle", name: str, value: bool) -> None:
        if name not in self.config.static_lines:
            raise HALError(f"unknown static line '{name}'")
        if not self._holds(handle, name):
            holder = self.claims().get(name)
            raise ResourceConflictError(
                f"line '{name}' must be claimed first" + (f" (held by '{holder}')" if holder else "")
            )
        self._check_lease(handle)
        self._require_connected()
        if not self._op_lock.acquire(blocking=False):
            raise DeviceBusyError("cannot switch static lines while a stream is running")
        try:
            # the line may switch deflection sources: always blank first
            self._blank_here()
            self._call(self.backend.set_static_line, name, bool(value))
            with self._state:
                self._line_state[name] = bool(value)
        finally:
            self._op_lock.release()
        self._emit("line", {"owner": handle.owner, "line": name, "value": bool(value)})

    def _switch_external(self, handle: "DAQHandle", on: bool, wait: float = 0.0) -> None:
        if not self.has_external_control:
            raise HALError("this DAQ configuration has no external-control lines")
        self._check_lease(handle)
        self._require_connected()
        ok = self._op_lock.acquire(timeout=wait) if wait > 0 else self._op_lock.acquire(blocking=False)
        if not ok:
            raise DeviceBusyError(
                f"cannot switch external scan control while a stream runs (owner '{self.active_owner}')"
            )
        try:
            # the switch changes the deflection source: blank first, at the current position
            self._blank_here()
            with self._state:
                self._external = None  # unknown while switching
            self._call(self.backend.set_external_control, bool(on))
            with self._state:
                self._external = bool(on)
        finally:
            self._op_lock.release()
        self._emit("external_control", {"owner": handle.owner, "on": bool(on)})

    def _set_external(self, handle: "DAQHandle", on: bool) -> None:
        if not self.has_external_control:
            raise HALError("this DAQ configuration has no external-control lines")
        self._check_lease(handle)
        if on and not self._holds(handle, EXTERNAL_CONTROL):
            self._claim(handle, [EXTERNAL_CONTROL])  # raises if another handle holds it
        elif not on and not self._holds(handle, EXTERNAL_CONTROL):
            holder = self.claims().get(EXTERNAL_CONTROL)
            if holder is not None:
                raise ResourceConflictError(f"external control is held by '{holder}'")
        with self._state:
            self._external_wanted = bool(on)
        self._switch_external(handle, on)

    def _write_aux(self, handle: "DAQHandle", name: str, volts: float, wait: float = 0.0,
                   check_lease: bool = True) -> None:
        if check_lease:
            self._check_lease(handle)
        self._require_connected()
        ok = self._op_lock.acquire(timeout=wait) if wait > 0 else self._op_lock.acquire(blocking=False)
        if not ok:
            raise DeviceBusyError(f"cannot set {name} while a stream runs (owner '{self.active_owner}')")
        try:
            self._call(self.backend.set_aux_output, name, float(volts))
            with self._state:
                self._aux_state[name] = float(volts)
        finally:
            self._op_lock.release()
        self._emit("aux", {"owner": handle.owner, "output": name, "volts": float(volts),
                           "physical": self.config.aux_physical(name)})

    def _set_aux(self, handle: "DAQHandle", name: str, volts: float) -> None:
        if name not in AUX_OUTPUTS:
            raise HALError(f"unknown aux output '{name}'; available: {list(AUX_OUTPUTS)}")
        if not np.isfinite(volts) or abs(volts) > self.config.ao_limit_v:
            raise VoltageRangeError(f"{name}: {volts:g} V outside ±{self.config.ao_limit_v} V")
        if not self._holds(handle, name):
            self._claim(handle, [name])  # exclusive, like the other resources
        self._write_aux(handle, name, volts)

    def _set_ai_terminal(self, handle: "DAQHandle", mode: str) -> None:
        mode = str(mode).upper()
        if mode not in AI_TERMINALS:
            raise HALError(f"unknown AI input mode '{mode}'; choose from {list(AI_TERMINALS)}")
        if mode == self.config.ai_terminal:
            return
        self._check_lease(handle)
        if not self._op_lock.acquire(blocking=False):
            raise DeviceBusyError(f"the AI input mode cannot change while a stream runs (owner '{self.active_owner}')")
        try:
            self.config.ai_terminal = mode  # used by every following stream (and the probe)
        finally:
            self._op_lock.release()
        self._emit("ai_terminal", {"owner": handle.owner, "mode": mode})

    def _validate_stream(self, rate: float, ai_channels: Sequence[str]) -> None:
        cfg = self.config
        if rate <= 0:
            raise ValueError("rate must be positive")
        ao_lim = cfg.max_ao_rate_for(cfg.stream_ao_channels)
        if rate > ao_lim * (1 + 1e-9):
            raise HALError(
                f"rate {rate:g} S/s exceeds the AO limit {ao_lim:g} S/s ({cfg.stream_ao_channels} AO channels)"
            )
        unknown = [c for c in ai_channels if c not in cfg.ai_channels]
        if unknown:
            raise HALError(f"unknown AI channel(s) {unknown}; configured: {list(cfg.ai_channels)}")
        if ai_channels and rate > cfg.max_ai_rate(len(ai_channels)) * (1 + 1e-9):
            raise HALError(
                f"AI rate {rate:g} S/s × {len(ai_channels)} channel(s) exceeds the device limit "
                f"({cfg.max_ai_rate(len(ai_channels)):g} S/s per channel)"
            )

    def _checked(self, chunks: Iterable[OutputChunk]) -> Iterator[OutputChunk]:
        lim = self.config.ao_limit_v * (1 + 1e-9)
        allowed = set(self.config.timed_lines)
        for c in chunks:
            if len(c) and not (np.all(np.isfinite(c.x)) and np.all(np.isfinite(c.y))):
                raise VoltageRangeError("output stream contains non-finite (NaN/inf) samples")
            if c.max_abs_voltage() > lim:
                raise VoltageRangeError(
                    f"output sample {c.max_abs_voltage():.4g} V exceeds ±{self.config.ao_limit_v} V"
                )
            extra = set(c.markers) - allowed
            if extra:
                raise HALError(f"marker line(s) {sorted(extra)} not configured as timed_lines")
            yield c

    def _run(
        self,
        handle: "DAQHandle",
        rate: float,
        chunks: Iterable[OutputChunk],
        ai_channels: Sequence[str],
        on_ai: AIConsumer | None,
        progress: Callable[[int], None] | None,
        timeout: float,
        latency_s: float | None = None,
        monitor=None,
        ai_range_v: float | None = None,
        before_release: Callable[[], None] | None = None,
    ) -> StreamResult:
        self._validate_stream(rate, ai_channels)
        if latency_s is not None and not (np.isfinite(latency_s) and latency_s > 0):
            raise ValueError("latency_s must be a positive number")
        if ai_range_v is not None and not (np.isfinite(ai_range_v) and ai_range_v > 0):
            raise ValueError("ai_range_v must be a positive number")
        if self._active is handle:
            raise DeviceBusyError("handle already running a stream (re-entrant call)")
        self._check_lease(handle)
        self._require_connected()
        if timeout is None or timeout < 0:
            ok = self._op_lock.acquire()
        else:
            ok = self._op_lock.acquire(timeout=timeout) if timeout > 0 else self._op_lock.acquire(False)
        if not ok:
            raise DeviceBusyError(f"device busy (stream owned by '{self.active_owner}')")
        try:
            self._check_lease(handle)  # a lease may have started while we waited
        except LeaseHeldError:
            self._op_lock.release()
            raise
        if not self._connected.is_set():  # lost while we waited for the lock
            self._op_lock.release()
            self._require_connected()
        abort = threading.Event()
        with self._state:
            self._active = handle
            self._active_abort = abort
        self._engage_blanker()
        self._emit("stream_started", {"owner": handle.owner, "rate": rate})
        t0 = time.perf_counter()
        result: StreamResult | None = None
        lost: DeviceLostError | None = None
        try:
            try:
                result = self.backend.run_stream(
                    rate,
                    self._checked(chunks),
                    tuple(ai_channels),
                    self._tapped(on_ai, tuple(ai_channels), rate) if on_ai is not None else None,
                    abort,
                    progress,
                    latency_s=latency_s,
                    monitor=monitor,
                    ai_range_v=ai_range_v,
                )
            except Exception as e:  # noqa: BLE001
                lost = self._as_lost(e)
                if lost is None:
                    raise
                raise lost from e
            return result
        finally:
            safe = False
            if lost is None:
                try:
                    self.backend.safe_state()
                    safe = True
                except Exception as e:  # noqa: BLE001
                    lost = self._as_lost(e)
                    if lost is None:
                        raise
            with self._state:
                self._beam = (BeamState(self.config.park_x_v, self.config.park_y_v, True) if safe
                              else _unknown_beam())
                self._active = None
                self._active_abort = None
            if before_release is not None:  # still holding the device: e.g. finish processing its data
                try:
                    before_release()
                except Exception:  # noqa: BLE001 - the caller's to report; the device must be released
                    pass
            self._op_lock.release()
            if lost is not None:
                self._mark_lost(lost)
            self._emit(
                "stream_finished",
                {
                    "owner": handle.owner,
                    "aborted": bool(result.aborted) if result else True,
                    "elapsed_s": time.perf_counter() - t0,
                    "samples": result.samples_written if result else 0,
                    "device_lost": lost is not None,
                },
            )
            if lost is not None and result is not None:
                raise lost  # the stream itself ended, but the device vanished during cleanup

    def _abort(self, handle: "DAQHandle") -> bool:
        with self._state:
            if self._active is handle and self._active_abort is not None:
                self._active_abort.set()
                return True
        return False


class DAQHandle:
    """Per-module access token for a shared :class:`DAQManager`."""

    def __init__(self, manager: DAQManager, owner: str, uid: int):
        self._mgr = manager
        self.owner = owner
        self.uid = uid
        self.closed = False

    def __repr__(self) -> str:
        return f"<DAQHandle {self.owner!r} #{self.uid}{' closed' if self.closed else ''}>"

    def _check(self) -> None:
        if self.closed:
            raise HALError(f"handle '{self.owner}' is closed")
        if not self._mgr.is_open:
            raise HALError("device is not open")

    # ----------------------------------------------------------------- queries
    @property
    def manager(self) -> DAQManager:
        return self._mgr

    @property
    def config(self):
        return self._mgr.config

    def capabilities(self):
        return self._mgr.capabilities()

    @property
    def is_active(self) -> bool:
        return self._mgr._active is self

    @property
    def connected(self) -> bool:
        return self._mgr.connected

    def wait_connected(self, timeout: float | None = None) -> bool:
        return self._mgr.wait_connected(timeout)

    @property
    def claimed(self) -> set[str]:
        with self._mgr._state:
            return {r for r, o in self._mgr._claims.items() if o is self}

    # ----------------------------------------------------------------- claims
    def claim(self, *resources: str) -> "DAQHandle":
        self._check()
        self._mgr._claim(self, resources)
        return self

    def release(self, *resources: str) -> None:
        self._mgr._release(self, resources if resources else None)

    # -------------------------------------------------------------- static I/O
    def park(self, x_v: float | None = None, y_v: float | None = None, blank: bool = True) -> None:
        """Move the beam statically (default: configured park position, blanked)."""
        self._check()
        cfg = self._mgr.config
        self._mgr._static(
            self, cfg.park_x_v if x_v is None else x_v, cfg.park_y_v if y_v is None else y_v, blank
        )

    def set_blank(self, blank: bool) -> None:
        self._check()
        st = self._mgr.beam_state
        if not (np.isfinite(st.x_v) and np.isfinite(st.y_v)):
            cfg = self._mgr.config
            st = BeamState(cfg.park_x_v, cfg.park_y_v, st.blank)
        self._mgr._static(self, st.x_v, st.y_v, blank)

    def set_line(self, name: str, value: bool) -> None:
        self._check()
        self._mgr._set_line(self, name, value)

    # ---------------------------------------------------------- static AI (ADC)
    def read_ai(self, channels=None, samples: int = 1000, rate: float | None = None,
                ai_range_v: float | None = None) -> np.ndarray:
        """Read the AI inputs now, without a stream (the outputs keep their static values).

        *channels*: one logical name, a list, or None = every configured AI channel.
        *samples* at *rate* S/s (None: 100 kS/s or the device limit).  Returns volts,
        shape ``(n_channels, samples)``.  Refused while a stream runs."""
        self._check()
        return self._mgr._read_ai(self, channels, samples, rate, ai_range_v)

    def read_ai_physical(self, physical, samples: int = 200, rate: float = 100e3,
                         ai_range_v: float | None = None) -> np.ndarray:
        """Diagnostics: read physical AI channels (``"ai0"`` …), configured or not.  Volts,
        shape ``(len(physical), samples)``.  Refused while a stream runs."""
        self._check()
        phys = [str(p) for p in physical]
        n = int(samples)
        if not phys or not 1 <= n <= 1_000_000:
            raise ValueError("need channels and 1 … 1 000 000 samples")
        top = self._mgr.config.max_ai_rate(len(phys))
        r = min(float(rate), top)
        return np.asarray(self._mgr._diag_read(self, self._mgr.backend.read_ai_physical, phys, n, r, ai_range_v),
                          dtype=float)

    def run_ai_stream(self, physical: str, rate: float, block: int, on_block, ai_range_v: float | None = None,
                      timeout: float = 0.0) -> int:
        """Stream one physical AI channel (``"ai3"`` …) on its own, no outputs (the oscilloscope).

        *on_block* gets each block of *block* samples (volts, valid during the call) in this
        thread until :meth:`abort`.  The beam is blanked and parked meanwhile, and the device
        is held like any stream.  Returns the number of samples delivered."""
        self._check()
        return self._mgr._run_ai(self, str(physical), float(rate), int(block), on_block, ai_range_v, timeout)

    def read_ao_readback(self, physical) -> dict | None:
        """Diagnostics: measured AO voltages ``{"ao0": V, …}`` (None: the backend cannot measure)."""
        self._check()
        return self._mgr._diag_read(self, self._mgr.backend.read_ao_readback, [str(p) for p in physical])

    def read_ai_mean(self, channels=None, samples: int = 1000, rate: float | None = None,
                     ai_range_v: float | None = None) -> dict:
        """Average of :meth:`read_ai`: ``{channel: mean volts}`` (e.g. the video signal with the
        beam parked somewhere: ``park(x, y, blank=False)`` then ``read_ai_mean("video")``)."""
        cfg = self._mgr.config
        chans = list(cfg.ai_channels) if channels is None else [channels] if isinstance(channels, str) \
            else list(channels)
        data = self.read_ai(chans, samples, rate, ai_range_v)
        return {c: float(data[i].mean()) for i, c in enumerate(chans)}

    # -------------------------------------------------------- aux analog outputs
    def set_aux_output(self, name: str, volts: float) -> None:
        """Set auxiliary analog output ``"aux0"`` / ``"aux1"`` (static, claimed by this handle).

        On boards without the matching AO channel the output is a dummy: the
        value is accepted and recorded but has no hardware effect.  Not allowed
        while a stream runs; released outputs return to 0 V.
        """
        self._check()
        self._mgr._set_aux(self, name, float(volts))

    @property
    def aux_outputs(self) -> dict:
        """{name: (physical AO channel or None if dummy, value in V)}."""
        return self._mgr.aux_state

    # ------------------------------------------------------------ AI input mode
    @property
    def ai_terminal(self) -> str:
        return self._mgr.config.ai_terminal

    def set_ai_terminal(self, mode: str) -> None:
        """Video input mode: ``"DIFF"`` (AI+ and AI− wired), ``"RSE"`` (AI+ vs AI GND), …

        A property of the wiring, so it applies to every module's following
        streams; refused while a stream runs.
        """
        self._check()
        self._mgr._set_ai_terminal(self, mode)

    # --------------------------------------------------------- external scan
    @property
    def has_external_control(self) -> bool:
        return self._mgr.has_external_control

    @property
    def external_control(self) -> bool | None:
        """True = SEM scans from the DAQ, False = SEM internal scan (None = unknown)."""
        return self._mgr.external_control

    def set_external_control(self, on: bool) -> None:
        """Switch the SEM to external (DAQ) scan or back to its internal scan.

        Claims the ``"external_control"`` resource for this handle (exclusive).
        Not allowed while a stream runs.  The beam is blanked before switching.
        Closing this handle (or releasing the resource) returns the SEM to its
        internal scan.  After a lost connection the HAL re-applies the request
        when the device is back.
        """
        self._check()
        self._mgr._set_external(self, bool(on))

    # ----------------------------------------------------------------- streams
    def run_stream(
        self,
        rate: float,
        chunks: Iterable[OutputChunk],
        ai_channels: Sequence[str] = (),
        on_ai: AIConsumer | None = None,
        progress: Callable[[int], None] | None = None,
        timeout: float = 0.0,
        latency_s: float | None = None,
        monitor=None,
        ai_range_v: float | None = None,
        before_release: Callable[[], None] | None = None,
    ) -> StreamResult:
        """Run a hardware-timed stream.

        ``timeout``: seconds to wait for the device if another handle is
        streaming (0 = fail immediately, negative/None = wait forever).
        ``latency_s``: output buffer depth (how far the host runs ahead of
        the beam); None = the configured, conservative default.  ``monitor``:
        a :class:`~easyebl.hal.backend.StreamMonitor` updated while streaming.
        ``ai_range_v``: AI input range for this stream (None = configured).
        ``before_release()``: called when the stream has ended, while the device is still held (e.g.
        to finish processing the data before a waiting lease takes the device).
        Raises :class:`DeviceLostError` if the device is (or goes) away.
        """
        self._check()
        return self._mgr._run(
            self, rate, chunks, ai_channels, on_ai, progress, timeout, latency_s, monitor, ai_range_v,
            before_release,
        )

    def abort(self) -> bool:
        """Abort this handle's running stream.  Returns True if one was running."""
        return self._mgr._abort(self)

    # ----------------------------------------------------------- exclusive lease
    @contextlib.contextmanager
    def exclusive(self, reason: str = "", timeout: float = 10.0, external_control: bool | None = None):
        """Reserve the DAQ for this handle (context manager, re-entrant).

        Every other handle's streams, static writes and switches are refused
        (:class:`LeaseHeldError`) until the block ends.  Preemptible handles
        (:meth:`set_preemptible`) are asked to stop first and are told when the
        lease ends; a running non-preemptible stream is waited for up to
        *timeout* s.  ``external_control=True`` switches the SEM to external
        scan for the lease and restores the previous scan source afterwards.
        """
        self._check()
        self._mgr._acquire_lease(self, reason, timeout, external_control)
        try:
            yield self._mgr.lease
        finally:
            self._mgr._release_lease(self)

    @property
    def lease(self) -> Lease | None:
        return self._mgr.lease

    @property
    def holds_lease(self) -> bool:
        lease = self._mgr.lease
        return lease is not None and self._mgr._lease_handle is self

    def set_preemptible(self, on_preempt: Callable | None, on_resume: Callable | None = None) -> None:
        """Let other handles' leases interrupt this one.

        ``on_preempt(lease)`` runs in the requesting thread when a lease starts:
        stop streaming promptly (e.g. abort the live scan) and do not start a new
        stream until ``on_resume()`` is called at the end of the lease.  Pass
        ``None`` to unregister.
        """
        self._check()
        self._mgr._set_preemptible(self, on_preempt, on_resume)

    # --------------------------------------------------------------- lifecycle
    def close(self) -> None:
        if not self.closed:
            self.abort()
            if self.holds_lease:
                with self._mgr._state:
                    self._mgr._lease_depth = 1
                self._mgr._release_lease(self)
            self._mgr._set_preemptible(self, None, None)
            self.release()
            self.closed = True

    def __enter__(self) -> "DAQHandle":
        return self

    def __exit__(self, *exc) -> None:
        self.close()
