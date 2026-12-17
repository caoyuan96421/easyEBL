"""Stage HAL module: five-axis position readback, moves and stop, on the stage controller's own port.

:class:`StageControl` works in physical units – µm for X, Y, Z and degrees
for R (rotation) and T (tilt) – and converts to motor pulses with the
calibrated scales of the driver (X/Y 25.6 /µm, Z 22.32 /µm, R 1849 /°,
T 3528 /°).

* **Its own port** – the stage controller is on a port of its own (4800 baud, framed lines –
  docs/s3000/stage_controller_link.md) with its own link (:attr:`MicroscopeLink.stage_link`):
  worker, queue, poller, connection state, Resync, failure log.  Nothing on the SEM's port waits
  for the stage, and nothing here waits for the SEM.
* **Start-up settings** – sent once when StageControl starts (:attr:`StageControl.started`), as the
  SEM PC did at its start-up: R endless mode (below),
  T's soft limits :data:`T_SOFT_LIMITS_DEG` (the controller's own lower one lay above 18°, so T could
  not tilt down – observed), T's speed :data:`T_SPEED_DEG_S` with a :data:`T_RAMP_S` ramp (at the
  controller's own, ≈ 7°/s, T stopped part way with an overcurrent – observed; set only here, the
  trackball speed does not change it), and the trackball: X / Y gain and speed factor of the step :attr:`StageControl.trackball_speed`
  (:data:`TRACKBALL_STEPS`: slow, medium – the SEM PC's, gain 4 – and fast, gain 8;
  :meth:`StageControl.set_trackball_speed`).
* **Polling** – X/Y (``R3``), Z/T (``R3``) and R (``R1``) are read back to back on the link's
  :class:`~easyebl.microscope.poll.Poller` (a read 0.13–0.19 s, so ≈ 0.6 s per round) – also while
  the stage moves: the controller answers reads during a move with the live position (observed).
* **Moves** – absolute or relative targets for any axes.  ``C0`` starts both
  motors of a controller, so the partner axis is re-targeted at its own
  position (``hold_partners``).  A move runs on a thread of its own and sends its requests (the
  start positions, ``M0`` / ``C0`` per leg, the final reads, ``S2`` – motors free, the worm gears
  hold the stage – for the moved controllers) at ``STAGE_CMD`` priority between the polls; it
  waits for the controllers' completion events.  It returns a Future that resolves with the final
  positions when every axis has reported completion (or raises :class:`MotionError`).
  ``move_started`` / ``move_done`` events go out on ``link.events`` (kind ``"stage"``);
  :attr:`StageControl.busy` is True in between, and a second move is refused (:class:`StageBusy`).
* **One-way approach (X / Y)** – against backlash every X / Y move ends travelling
  in + for at least :attr:`StageControl.backlash_um` (default 50 µm): a move that
  would end going − (or + by less) first goes to *target − backlash* (not below 0),
  then to the target.  A move of **both** always makes this step, diagonally: first to (X − backlash,
  Y − backlash), then both to the target together – each pulls the other a little (S-3000: reversing one
  shifts the sample about 3 µm along the other), so the last leg is the same every time.
  R likewise ends turning + by at least :attr:`StageControl.r_backlash_deg`
  (default 1°), at any angle.  Z ends travelling in −, i.e. the sample going up, by at least
  :attr:`StageControl.z_backlash_um` (default 50 µm): a move down, or up by less, first goes that much below the target –
  never above it, towards the lens.  T moves directly; ``approach=False`` skips it.
* **R turns endlessly** – the controller's enhance mode as its manual says (``I2`` 360° less one pulse, ``I3`` 0,
  ``O2 1``): it keeps R's coordinate within 0 … 360° by itself, and takes targets beyond that either way: the turn
  is the target less where it is (350° → 370° is +20° and reads 10° – observed).  Any absolute R target is taken,
  modulo 360°, and reached the nearest way (359° → 1° is +2°; 725° is 5°); a relative one turns by what it says, whole
  turns too.  After the first leg of an approach the coordinate may have wrapped: the next leg's target is taken from
  where R reads then.  :attr:`StageControl.pulses` is the coordinate as read.  (C2 on R is not used: it keeps the low 16
  bits of the old coordinate – observed.)
* **Corrected X / Y** – :attr:`StageControl.correction` (:mod:`easyebl.microscope.correction`): the encoders are
  wrong by a few µm, the same at every turn of the lead screws.  Switched on (:meth:`StageControl.set_correcting`;
  off at the start) every position here – read or a target –
  is the true one; :attr:`StageControl.encoder` keeps what the encoders read.
* **Nothing to move** – the move first reads the commanded axes.  Per controller (X with Y, Z with T): when
  every commanded axis is less than :data:`SKIP_BELOW` from its target (1 µm; R / T 0.01°) they are left
  where they are; when any of them has to move, all of them are told to (C0 starts both motors anyway, and
  an axis told only to hold can end out of its tolerance).  When nothing is left nothing moves (no motion
  command, no approach, no settling): the Future resolves with the positions just read.
* **Settling** – after the completion events the moved controllers are read; X / Y / Z / T may
  still be closing in (Z seen 0.3–0.9 µm short at the event, on target 0.5 s later), so they are
  read every :attr:`StageControl.settle_poll_s` until within :attr:`StageControl.settle_tol` of
  the target (1 µm; T 0.01°) and X / Y / Z no longer closing in (:data:`STEADY_STEP_UM`) – for up to
  :attr:`StageControl.settle_timeout_s` (30 s); :attr:`StageControl.settling` holds the offsets
  meanwhile.  R does not correct: its one reading after the event must be within 0.01°.  Otherwise
  the Future raises :class:`MotionError`; it resolves with the last reading.
* **An answer held back** – seen when a move ended at the moment of a read; every answer then came only with
  the next line.  After a timeout (read, setting or move) dummy reads of R bring it out, and the read is
  tried once more if its answer was lost: no error (the driver's :attr:`StageClient.behind`).
* **No answer to a read**, nor to the dummy reads – someone may be using the stage (its trackball): the read is tried again
  after :attr:`StageControl.recover_wait_s` (10 s) – the stage's reads pause meanwhile and a move is
  refused (:class:`StageRecovering`) – up to :attr:`StageControl.recover_checks` (3) tries in all;
  then the stage link is not connected (Reconnect: :meth:`StageControl.reconnected` catches up).
  Moves and stops are never resent: an acknowledgement the dummy reads do not bring out makes the link not connected.
* **Stop** never waits in the queue: S0 goes out at once (after at most the request on the wire)
  and a move that has not started is cancelled.

X, Y and Z coordinates are unsigned until the instrument's encoding of negative values is
confirmed (driver ``CoordinateCodec``) – a target below 0 is refused.  R's and T's are signed
(observed); a T target outside :data:`T_SOFT_LIMITS_DEG` is refused.
"""
from __future__ import annotations

import concurrent.futures
import math
import threading
import time

from .link import READ, STAGE_CMD, MicroscopeLink
from .s3000 import Axis, MotionError, MotionState, StageNoResponse, axis_unit, from_pulses, to_pulses
from .s3000.stage import AxisEvent

__all__ = ["StageControl", "StageBusy", "StageRecovering", "AXES", "TRACKBALL_SPEEDS"]

#: the trackball speed steps: 0 slow, 1 medium (the SEM PC's), 2 fast
TRACKBALL_SPEEDS = ("Slow", "Medium", "Fast")
#: per step: the speed factor (O1) and the X / Y trackball gain (I0, mask FF).  The SEM PC sets gain 4;
#: Fast doubles it (its O1 2 alone was too slow)
TRACKBALL_STEPS = ((0, 4), (1, 4), (2, 8))
TRACKBALL_MASK = "FF"
#: X / Y always end a move travelling in + by at least this much (backlash clearing)
DEFAULT_BACKLASH_UM = 50.0
APPROACH_AXES = ("X", "Y")
#: Z always ends a move travelling in − (the sample going up) by at least this much
DEFAULT_Z_BACKLASH_UM = 50.0
#: R always ends a move turning in + by at least this much (deg; backlash clearing)
DEFAULT_R_BACKLASH_DEG = 1.0
#: a relative R move no farther than this (deg): the targets are signed 24-bit (± 4537°)
R_MAX_TURN_DEG = 4000.0
#: T's soft limits (I3 lower, I2 upper), set at the start-up settings (deg)
T_SOFT_LIMITS_DEG = (-0.5, 60.0)
#: T's top speed (deg/s) and ramp time (s; I1), set at the start-up settings: faster, T stopped part
#: way with an overcurrent (event 8) while slowing down – observed
T_SPEED_DEG_S = 4.0
T_RAMP_S = 1.0
def r_target(cur: float, target: float) -> float:
    """The controller coordinate (deg) to turn R to for the angle *target* (any value: modulo 360), from *cur*: the
    nearest way (359° → 1° is +2°: 361°)."""
    return cur + math.remainder(float(target) - cur, 360.0)


def _check_target(axis: str, value: float) -> None:
    """Refuse a target the controller would not take: X / Y / Z below 0 (unsigned coordinates), T
    outside :data:`T_SOFT_LIMITS_DEG`; R is checked against its soft limits where it is resolved."""
    if axis == "T":
        lo, hi = T_SOFT_LIMITS_DEG
        if not lo - 1e-9 <= float(value) <= hi + 1e-9:
            raise ValueError(f"T: target {float(value):.2f}° is outside the soft limits {lo:g} … {hi:g}°")
    elif axis != "R" and to_pulses(axis, value) < 0:
        raise ValueError(f"{axis}: target {float(value):.1f} {axis_unit(axis)} is below the stage zero "
                         "(negative coordinates are not enabled)")


def _offset(axis: str, read: float, setpoint: float) -> float:
    """How far *read* is from *setpoint*; R turns all the way round, so 360° is 0° (−180…180)."""
    d = float(read) - float(setpoint)
    if axis == "R":
        d = (d + 180.0) % 360.0 - 180.0
    return d


#: the axes of a controller all this close to their targets are not moved (µm / deg); nothing left: no move at all
SKIP_BELOW = {"X": 1.0, "Y": 1.0, "Z": 1.0, "R": 0.01, "T": 0.01}
#: a move ends when each commanded axis reads within this of its setpoint (µm / deg)
DEFAULT_SETTLE_TOL = {"X": 1.0, "Y": 1.0, "Z": 1.0, "R": 0.01, "T": 0.01}
#: … and, unless it is this close (µm), no longer closing in: two readings in a row this much apart at most
#: (µm; what uses the position corrects for where the stage reads).  An axis that keeps moving within the
#: tolerance is waited for this long (s), then taken as it is
STEADY_NEAR_UM = 0.3
STEADY_STEP_UM = 0.2
STEADY_WAIT_S = 3.0
#: axes that keep moving after reporting STOPPED (X / Y on their encoders; Z / T seen 17–25 µm
#: short a second after STOPPED, on target later)
CORRECTING_AXES = ("X", "Y", "Z", "T")

AXES = ("X", "Y", "Z", "R", "T")
_CONTROLLER = {"X": 0, "Y": 0, "R": 1, "Z": 2, "T": 2}


class StageBusy(RuntimeError):
    """A stage move was requested while another one is in progress."""


class StageRecovering(StageBusy):
    """The stage did not answer a read and easyEBL tries again later: moves and reads are refused
    until the next try (it runs by itself)."""

    quiet = True  # the link does not report it as an error: the stage event says it already


def _gather(futures) -> concurrent.futures.Future:
    """One future for several (result: list of results; first exception wins)."""
    out: concurrent.futures.Future = concurrent.futures.Future()
    futures = list(futures)
    left = [len(futures)]
    lock = threading.Lock()

    def done(_):
        with lock:
            left[0] -= 1
            if left[0] or out.done():
                return
        for f in futures:
            if f.cancelled():
                out.cancel()
                return
            if f.exception() is not None:
                out.set_exception(f.exception())
                return
        out.set_result([f.result() for f in futures])

    if not futures:
        out.set_result([])
    for f in futures:
        f.add_done_callback(done)
    return out


class StageControl:
    """The five-axis stage on its own port (see module docstring)."""

    def __init__(self, link: MicroscopeLink, polling: bool = True, move_timeout_s: float = 600.0,
                 backlash_um: float = DEFAULT_BACKLASH_UM, settle_timeout_s: float = 30.0,
                 r_backlash_deg: float = DEFAULT_R_BACKLASH_DEG, z_backlash_um: float = DEFAULT_Z_BACKLASH_UM,
                 settle_poll_s: float = 0.2, trackball_speed: int = 1, correction=None):
        if getattr(link, "role", "stage") != "stage":  # the SEM's link: the stage is on its companion
            if link.stage_link is None:
                raise ValueError("the stage needs a port of its own (stage_port)")
            link.stage = self
            link = link.stage_link
        self.link = link
        link.stage = self
        #: one-way approach distance for X and Y (µm; 0: off), see the module docstring
        self.backlash_um = float(backlash_um)
        #: one-way approach for R (deg; 0: off)
        self.r_backlash_deg = float(r_backlash_deg)
        #: one-way approach for Z, from below (µm; 0: off)
        self.z_backlash_um = float(z_backlash_um)
        self.move_timeout_s = float(move_timeout_s)
        #: settling (module docstring): tolerance per axis, the wait limit, the pause between reads
        self.settle_tol: dict = dict(DEFAULT_SETTLE_TOL)
        self.settle_timeout_s = float(settle_timeout_s)
        self.settle_poll_s = float(settle_poll_s)
        #: {axis: read − setpoint} while a move waits for the axes to settle, else None
        self.settling: dict | None = None
        self.positions: dict = {a: None for a in AXES}  # physical (µm / deg)
        self.pulses: dict = {a: None for a in AXES}
        #: X / Y as the encoders read them (µm); :attr:`positions` are the true ones (:attr:`correction`)
        self.encoder: dict = {a: None for a in APPROACH_AXES}
        self._correction = correction or None
        self._correcting = False
        self._correction_kept = ""  # who needs it to stay as it is (keep_correction)
        self.t_read: dict = {a: None for a in AXES}
        self._lock = threading.RLock()
        self._busy = False  # a move was accepted and has not ended
        self._moves: list = []  # futures of moves not ended (cancelled by stop)
        self.held: set = set()  # the controllers whose motors a move left on (move(free=False))
        self._stop_gen = 0  # incremented by every stop(): a move being sent at that moment is halted too
        self._halt_lock = threading.Lock()  # one halt sequence at a time
        self._polling = bool(polling)
        #: a read with no answer (module docstring): tries in all, and the wait between them (s)
        self.recover_checks = 3
        self.recover_wait_s = 10.0
        self._recover: tuple[int, float] | None = None  # (failed tries, monotonic time of the next one)
        self._recover_timer: threading.Timer | None = None
        #: the trackball speed sent at start-up (0 slow, 1 medium, 2 fast)
        self.trackball_speed = int(trackball_speed)
        link.session.stage.add_listener(self._on_stage_message)
        ok = lambda: self._polling and self._check_due()  # noqa: E731
        for order, (name, u) in enumerate((("stage X/Y", 0), ("stage Z/T", 2), ("stage R", 1))):
            link.poller.add(name, lambda s, u=u: self._read_controller(s, u), order=order, owner=self,
                            key=("stage-read", u), what=f"stage read (controller {u})", enabled=ok, cost_s=0.2)
        self._started_ok = False
        #: the start-up settings (module docstring): resolves with True when all were accepted
        self.started = self.send_startup()

    # ------------------------------------------------------------------ start-up
    def send_startup(self) -> concurrent.futures.Future:
        """Send the start-up settings (R endless mode, T soft limits and speed,
        trackball); a failure is reported."""
        return self.link.submit(self._startup, STAGE_CMD, "stage: start-up settings")

    def _startup(self, session) -> bool:
        st = session.stage
        t_lo, t_hi = T_SOFT_LIMITS_DEG
        speed = max(0, min(len(TRACKBALL_STEPS) - 1, int(self.trackball_speed)))
        steps = (("R endless mode", lambda: st.configure_rotary_enhance(confirm=True)),  # (it wraps at 360° itself)
                 (f"T soft limits {t_lo:g} … {t_hi:g}°",
                  lambda: st.set_soft_limits("T", to_pulses("T", t_hi), to_pulses("T", t_lo),
                                             confirm_overwrite=True)),
                 (f"T speed {T_SPEED_DEG_S:g}°/s, ramp {T_RAMP_S:g} s",
                  lambda: st.set_profile("T", to_pulses("T", T_SPEED_DEG_S), round(T_RAMP_S * 100))),
                 (f"trackball {TRACKBALL_SPEEDS[speed].lower()}", lambda: self._send_trackball(st, speed)))
        for what, fn in steps:
            try:
                fn()
            except Exception as e:  # noqa: BLE001 - reported (a lost acknowledgement: the link is not connected)
                self.link.events.emit("error", f"stage start-up: {what} not set: {e}")
                return False
        self._started_ok = True
        self.link.events.emit("stage", "stage: start-up settings sent (R endless, "
                              f"T soft limits {t_lo:g} … {t_hi:g}°, "
                              f"T speed {T_SPEED_DEG_S:g}°/s, trackball {TRACKBALL_SPEEDS[speed].lower()})")
        return True

    @staticmethod
    def _send_trackball(st, speed: int) -> None:
        """The X / Y gain (I0) and the speed factor (O1 on X, as the SEM PC sends it) of a step."""
        factor, gain = TRACKBALL_STEPS[speed]
        st.set_trackball_sensitivity("X", TRACKBALL_MASK, gain)
        st.set_trackball_sensitivity("Y", TRACKBALL_MASK, gain)
        st.set_trackball_speed("X", factor)

    def set_trackball_speed(self, speed: int) -> concurrent.futures.Future:
        """The trackball's speed step: 0 slow, 1 medium (the SEM PC's), 2 fast (:data:`TRACKBALL_STEPS`)."""
        speed = int(speed)
        if not 0 <= speed < len(TRACKBALL_STEPS):
            raise ValueError("trackball speed: 0 (slow), 1 (medium) or 2 (fast)")
        self.trackball_speed = speed
        return self.link.submit(lambda s: self._send_trackball(s.stage, speed), STAGE_CMD,
                                f"stage: trackball speed {TRACKBALL_SPEEDS[speed].lower()}")

    # ------------------------------------------------------------------ the encoders' periodic error
    @property
    def correction(self):
        """The :class:`~easyebl.microscope.correction.StageCorrection` known (None: none) – used while
        :attr:`correcting`."""
        return self._correction

    @property
    def correcting(self) -> bool:
        """The switch: positions and moves corrected (a correction is known and :meth:`set_correcting` on)."""
        return self._correcting and self._correction is not None

    def keep_correction(self, who: str = "") -> None:
        """The correction cannot be changed while *who* needs it as it is (:class:`StageBusy`; "": it can again)."""
        self._correction_kept = who or ""

    def set_correcting(self, on: bool) -> None:
        """The correction on or off, for every move and reading from now on (off at the start)."""
        self._change(self._correction, bool(on))

    def set_correction(self, correction) -> None:
        """Another *correction* (None: none); whether it is used stays as it is."""
        self._change(correction or None, self._correcting)

    def _change(self, correction, on: bool) -> None:
        with self._lock:
            if self._busy:
                raise StageBusy("a stage move is in progress: the correction cannot be changed now")
            if self._correction_kept:
                raise StageBusy(f"{self._correction_kept}: the X / Y correction cannot be changed now")
            self._correction, self._correcting = correction, on
            pos = {}
            for a, e in self.encoder.items():
                if e is not None:
                    pos[a] = self.positions[a] = self._true(a, e)
        if pos:
            self.link.events.emit("stage", "", positions=pos)

    def _true(self, axis: str, value: float) -> float:
        c = self._correction if self._correcting else None
        return value if c is None or axis not in APPROACH_AXES else c.true(axis, value)

    def to_encoder(self, axis: str, value: float) -> float:
        """What the encoder of *axis* reads at the true position *value*."""
        c = self._correction if self._correcting else None
        return float(value) if c is None or axis not in APPROACH_AXES else c.encoder(axis, value)

    # ------------------------------------------------------------------ state
    @staticmethod
    def unit(axis: str) -> str:
        return axis_unit(axis)

    def motion_state(self, axis: str) -> str:
        return self.link.session.stage.motion_state(axis).value

    @property
    def moving(self) -> bool:
        return any(s == MotionState.MOVING for s in self.link.session.stage.motion_states().values())

    @property
    def busy(self) -> bool:
        """True from an accepted :meth:`move` until it has ended."""
        return self._busy

    def snapshot(self) -> dict:
        with self._lock:
            return {f"stage_{a.lower()}": v for a, v in self.positions.items() if v is not None}

    # ------------------------------------------------------------------ polling
    @property
    def polling(self) -> bool:
        return self._polling

    def set_polling(self, on: bool) -> None:
        self._polling = bool(on)

    def poll_period_s(self, name: str = "stage X/Y") -> float | None:
        """Measured time between background reads of one controller (None: not known yet)."""
        task = self.link.poller.task(name)
        return task.period if task is not None else None

    def close(self) -> None:
        self.link.poller.remove(self)
        self.clear_recovery()

    # ------------------------------------------------------------------ no answer: try again later
    @property
    def recovering(self) -> tuple[int, float] | None:
        """While the stage does not answer: (failed tries, s until the next one)."""
        rec = self._recover
        return None if rec is None else (rec[0], max(0.0, rec[1] - time.monotonic()))

    def recovery_text(self) -> str:
        rec = self.recovering
        if rec is None:
            return ""
        return (f"stage not answering – trying again ({rec[0] + 1}/{self.recover_checks}) "
                f"in {rec[1]:.0f} s")

    def _check_due(self) -> bool:
        rec = self._recover
        return rec is None or time.monotonic() >= rec[1]

    def clear_recovery(self) -> None:
        """Forget a retry in progress (the link was resynchronised)."""
        with self._lock:
            self._recover = None
            t, self._recover_timer = self._recover_timer, None
        if t is not None:
            t.cancel()

    def reconnected(self) -> None:
        """The stage link was reconnected: no retry pending, motion states idle (the reads tell where the
        stage is), the start-up settings sent again (the controller may have restarted), positions read."""
        self.clear_recovery()
        st = self.link.session.stage
        with st._cond:
            for a in Axis:
                st._motion[a] = MotionState.IDLE
        self.started = self.send_startup()
        self.refresh()
        if self._correction is not None:
            self.link.events.emit("info", "stage connected again: if X or Y was turned by hand with its controller off, measure "
                                          "the periodic error again (SEM → Tool → Stage periodic error…)")

    def _recovering_read(self, fn, u: int):
        """A read with one try; no answer: tried again after :attr:`recover_wait_s`, up to
        :attr:`recover_checks` tries in all, then the link is not connected (module docstring)."""
        if not self._check_due():
            raise StageRecovering(self.recovery_text())
        try:
            r = fn()
        except StageNoResponse as e:
            raise self._failed_try(e, u) from e
        except BaseException:
            self.clear_recovery()  # another failure (not connected, a rejection): the usual handling
            raise
        if self._recover is not None:
            self.clear_recovery()
            self.link.events.emit("stage", "stage answering again", recovered=True)
        return r

    def _failed_try(self, e, u: int) -> BaseException:
        """One more read without an answer: :class:`StageRecovering` with the next try scheduled, or –
        after :attr:`recover_checks` – the link not connected."""
        rec = self._recover
        failed = (rec[0] if rec else 0) + 1
        if failed >= self.recover_checks:
            self.clear_recovery()
            return self.link.session.stage.mark_uncertain(
                f"{e} ({failed} tries, {self.recover_wait_s:g} s apart)")
        with self._lock:
            self._recover = (failed, time.monotonic() + self.recover_wait_s)
            self._schedule_try(u)
        msg = (f"stage not answering (try {failed}/{self.recover_checks}) – is the stage in use? "
               f"Trying again in {self.recover_wait_s:g} s")
        self.link.events.emit("stage", msg, recovering=failed)
        return StageRecovering(msg)

    def _schedule_try(self, u: int) -> None:
        """(under _lock) The next try as a read job once the wait is over (polling or not)."""
        if self._recover_timer is not None:
            self._recover_timer.cancel()

        def due():
            with self._lock:
                self._recover_timer = None
                if self._recover is None:
                    return
            try:
                self.refresh(axes=("R",) if u == 1 else (("X",) if u == 0 else ("Z",)))
            except RuntimeError:  # link closed
                pass

        t = threading.Timer(self.recover_wait_s + 0.05, due)
        t.daemon = True
        self._recover_timer = t
        t.start()

    # ------------------------------------------------------------------ reads
    def _read_controller(self, session, u: int) -> dict:
        st = session.stage
        if u == 1:
            r = self._recovering_read(lambda: st.read_position("R", recoverable=True), u)
            vals = {"R": r.value}
        else:
            r = self._recovering_read(lambda: st.read_both(u, recoverable=True), u)
            a0, a1 = (("X", "Y") if u == 0 else ("Z", "T"))
            vals = {a0: st.codec_for(a0).decode(r.axis0), a1: st.codec_for(a1).decode(r.axis1)}
        now = time.time()
        with self._lock:
            for a, p in vals.items():
                self.pulses[a] = p
                v = from_pulses(a, p)
                if a == "R":  # endless: shown 0 … 360° (the coordinate itself is in pulses)
                    v %= 360.0
                    v = 0.0 if v >= 360.0 - 1e-9 else v
                if a in self.encoder:
                    self.encoder[a] = v
                    v = self._true(a, v)
                self.positions[a] = v
                self.t_read[a] = now
            pos = {a: self.positions[a] for a in vals}
        self.link.events.emit("stage", "", positions=pos)
        return pos

    def refresh(self, axes=AXES, priority: int = READ) -> concurrent.futures.Future:
        """Read the positions of *axes* (one query per controller involved)."""
        ctrls = sorted({_CONTROLLER[a.upper()] for a in axes})
        return _gather(self.link.submit(lambda s, u=u: self._read_controller(s, u), priority,
                                        f"stage read (controller {u})", key=("stage-read", u))
                       for u in ctrls)

    # ------------------------------------------------------------------ motion
    def approach_plan(self, targets: dict, current: dict) -> list[dict]:
        """The legs of a move to absolute *targets* from *current* positions: ``[targets]`` or
        ``[pre, targets]`` where *pre* puts X / Y at ``target − backlash`` (clamped at 0) for those
        whose final travel would not be at least ``+backlash``; R likewise at ``target − r_backlash``
        (any angle: R's coordinate is signed).  X and Y both: always both, the same diagonal last leg.  Z the other way
        round: from ``target + z_backlash`` (below) up, unless it goes up by that much anyway; where it is already: stays."""
        b = self.backlash_um
        pre = {}
        both = all(a in targets for a in APPROACH_AXES)
        for a in APPROACH_AXES:
            if a not in targets or b <= 0:
                continue
            cur = current.get(a)
            t = float(targets[a])
            if both or cur is None or t - float(cur) < b - 1e-6:
                p = max(0.0, t - b)
                if cur is None or abs(p - float(cur)) > 1e-6:
                    pre[a] = p
        zb = self.z_backlash_um
        if "Z" in targets and zb > 0:
            cur, t = current.get("Z"), float(targets["Z"])
            if cur is None or SKIP_BELOW["Z"] <= abs(float(cur) - t) and float(cur) - t < zb - 1e-6:
                pre["Z"] = t + zb
        rb = self.r_backlash_deg
        if "R" in targets and rb > 0:
            cur = current.get("R")
            t = float(targets["R"])
            if cur is None or t - float(cur) < rb - 1e-6:
                pre["R"] = t - rb
        return [pre, dict(targets)] if pre else [dict(targets)]

    def move(self, targets: dict, relative: bool = False, approach: bool = True,
             clear_z: bool = False, free: bool = True) -> concurrent.futures.Future:
        """Move to *targets* {axis: value} in µm (X/Y/Z) or degrees (R/T); ``relative`` adds
        them to the current positions.  X / Y, Z and R end with the one-way approach (module docstring)
        unless *approach* is False.  *clear_z* (absolute targets only): not all axes at once but one
        group after the other, the sample kept away from the lens (:meth:`clear_plan`).
        *free* False: the motors stay on after the move (no S2) until :meth:`free_motors` or the next move that
        frees them (a move that fails frees them as always); axes near their targets are moved all the same
        when their motors are off (:attr:`held`), so they are on afterwards.
        Runs on a thread of its own, its requests between the polls;
        raises :class:`StageBusy` while another move is in progress.  The Future resolves with
        the final positions when every axis has stopped normally, else raises :class:`MotionError`."""
        tg = self._check_targets(targets, relative)
        if clear_z and relative:
            raise ValueError("clear_z needs absolute targets")
        with self._lock:
            if self._recover is not None:
                raise StageRecovering(self.recovery_text() + " – move refused")
            if self._busy:
                raise StageBusy("a stage move is in progress: wait for it to end (or STOP)")
            if self.link.state == "closed":
                raise RuntimeError("stage link closed")
            self._busy = True
            gen = self._stop_gen
        desc = ", ".join(f"{a} {'+' if relative and v >= 0 else ''}{v:g} {axis_unit(a)}" for a, v in tg.items())
        # C0 starts both motors of a controller: every axis on an involved controller may move
        axes = tuple(a for a in AXES if _CONTROLLER[a] in {_CONTROLLER[t] for t in tg})
        self.link.events.emit("stage", f"stage move: {desc}", move_started=True, targets=dict(tg),
                              relative=relative)
        fut: concurrent.futures.Future = concurrent.futures.Future()
        fut._axes = axes
        fut._request = (dict(tg), relative, approach, clear_z, free)  # for retry()
        with self._lock:
            self._moves.append(fut)

        def ended(f):
            self._forget(f)
            self._busy = False
            if f.cancelled():
                msg, ok = "stage move cancelled", False
            elif f.exception() is not None:
                msg, ok = f"stage move ended: {f.exception()}", False
            else:
                msg, ok = "stage move done", True
            self.link.events.emit("stage", msg, move_done=True, ok=ok, done=list(axes))

        fut.add_done_callback(ended)

        def run():
            if not fut.set_running_or_notify_cancel():
                return
            started: set = set()
            try:
                if clear_z:
                    res = self._run_clear(tg, approach, gen, started)
                else:
                    res = self._run_move(tg, relative, approach, gen, started, fut)
            except BaseException as e:  # noqa: BLE001 - delivered to the caller
                res, err = None, e
            else:
                err = None
            if not free and err is None:
                self.held |= started
                started = set()
            for u in sorted(started):  # S2: motors of the moved controllers free (the worm gears hold them)
                try:
                    self._job(lambda s, u=u: s.stage.motor_free(u, confirm=True), f"stage: S2 controller {u}")
                    self.held.discard(u)
                except Exception as e:  # noqa: BLE001 - reported; the move result stands
                    self.link.events.emit("error", f"stage: S2 (motor free) controller {u}: {e}")
            if err is not None:
                fut.set_exception(err)
            else:
                fut.set_result(res)

        threading.Thread(target=run, name="easyebl-stage-move", daemon=True).start()
        return fut

    def free_motors(self, axes=("X", "Y")) -> None:
        """S2 to the controllers of *axes*, as after every move (after moves with *free* False).  Blocking."""
        for u in sorted({_CONTROLLER[a] for a in axes}):
            self._job(lambda s, u=u: s.stage.motor_free(u, confirm=True), f"stage: S2 controller {u}")
            self.held.discard(u)

    def retry(self, fut) -> concurrent.futures.Future:
        """The move of *fut* (a Future of :meth:`move` that ended) again, to the same targets: a relative
        move goes to where it was to end, not by its distance once more."""
        tg, relative, approach, clear_z, free = fut._request
        return self.move(tg, relative=relative, approach=approach, clear_z=clear_z, free=free)

    @property
    def stop_count(self) -> int:
        """Incremented by every :meth:`stop`."""
        return self._stop_gen

    def _job(self, fn, what: str, timeout: float = 60.0):
        """One request of a move on the stage link (between the polls); waits for it."""
        return self.link.submit(fn, STAGE_CMD, what).result(timeout)

    def _read(self, u: int) -> dict:
        """Read one controller for a move (shares a waiting poll of the same controller)."""
        return self.link.submit(lambda s: self._read_controller(s, u), STAGE_CMD, f"stage read (controller {u})",
                                key=("stage-read", u)).result(60.0)

    @staticmethod
    def _check_targets(targets: dict, relative: bool) -> dict:
        tg = {}
        for a, v in targets.items():
            a = a.upper()
            if a not in AXES:
                raise ValueError(f"unknown axis {a!r} (X, Y, Z, R, T)")
            v = float(v)
            if not math.isfinite(v):
                raise ValueError(f"{a}: not a number")
            tg[a] = v
        if not tg:
            raise ValueError("no targets")
        if relative and all(v == 0 for v in tg.values()):
            raise ValueError("relative move of zero")
        return tg

    @staticmethod
    def clear_plan(targets: dict, z_now: float) -> list[dict]:
        """The groups of a *clear_z* move, in order: T – with Z when that lowers the sample (a larger Z) – then
        X, Y, R, then Z when it raises the sample."""
        lower = "Z" in targets and targets["Z"] >= z_now
        groups = (("Z", "T") if lower else ("T",), ("X", "Y", "R"), () if lower else ("Z",))
        out = [{a: targets[a] for a in g if a in targets} for g in groups]
        return [g for g in out if g]

    def _run_clear(self, tg: dict, approach: bool, gen: int, started: set) -> dict:
        """The groups of :meth:`clear_plan`, each a whole move; a STOP or an error ends it there."""
        for a, v in tg.items():  # before anything moves
            _check_target(a, v)
        for u in sorted(set(_CONTROLLER.values())):
            self._read(u)
        unread = [a for a in AXES if self.positions.get(a) is None]
        if unread:
            raise RuntimeError(f"the position of {', '.join(unread)} is not known: not moved")
        for group in self.clear_plan(tg, self.positions["Z"]):
            if self._stop_gen != gen:
                raise concurrent.futures.CancelledError("stopped")
            self._run_move(group, False, approach, gen, started)
        return {a: self.positions[a] for a in AXES}

    def _run_move(self, tg: dict, relative: bool, approach: bool, gen: int, started: set, fut=None) -> dict:
        """The move (on its own thread): start positions, legs, final positions.  *started*
        collects the controllers a C0 went to."""
        for u in sorted({_CONTROLLER[a] for a in tg}):  # where the axes are now
            self._read(u)
        cur = {a: self.positions.get(a) for a in tg}
        if "R" in tg and self.pulses.get("R") is not None:  # R: the controller's coordinate (endless)
            cur["R"] = from_pulses("R", self.pulses["R"])
        if relative and any(cur.get(a) is None for a in tg):
            raise RuntimeError("relative move: the start position is not known")
        absolute = {a: (cur[a] + v if relative else v) for a, v in tg.items()}
        if "R" in absolute and not relative and cur.get("R") is not None:  # any value: the nearest way to that angle
            absolute["R"] = r_target(cur["R"], absolute["R"])
        if "R" in tg and relative and abs(tg["R"]) > R_MAX_TURN_DEG:
            raise ValueError(f"R: by {tg['R']:g}° is too far at once (at most {R_MAX_TURN_DEG:g}°)")
        if fut is not None and relative:  # tried again: to the same place, not by the same distance
            fut._request = (dict(absolute), False, approach, False, fut._request[4])
        near = [a for a, v in absolute.items()  # (R in the controller's coordinate: a whole turn is a move)
                if cur.get(a) is not None and abs(cur[a] - v) < SKIP_BELOW.get(a, 0.0)]
        moving = {_CONTROLLER[a] for a in absolute if a not in near}
        if fut is not None and not fut._request[4]:  # the motors are to be on afterwards: off now – moved too
            moving |= {_CONTROLLER[a] for a in near} - self.held
        near = [a for a in near if _CONTROLLER[a] not in moving]  # one moves: its commanded partner too
        if near:
            self.link.events.emit("stage", "stage move: " + ", ".join(
                f"{a} {_offset(a, cur[a], absolute[a]):+.2f} {axis_unit(a)}" for a in near)
                + " – less than " + ", ".join(sorted({f"{SKIP_BELOW[a]:g} {axis_unit(a)}" for a in near}))
                + ": not moved")
            absolute = {a: v for a, v in absolute.items() if a not in near}
        if not absolute:
            return {a: self.positions[a] for a in AXES}
        legs = self.approach_plan(absolute, cur) if approach else [absolute]
        for a, v in absolute.items():  # before anything moves
            _check_target(a, self.to_encoder(a, v))
        st = self.link.session.stage
        moved_all: set = set()
        r_last = None  # R's target of the leg before
        for leg in legs:
            if self._stop_gen != gen:
                raise concurrent.futures.CancelledError("stopped")
            if "R" in leg:
                turns = 0
                if r_last is not None:  # the controller may have wrapped it since: the same turn from where it reads now
                    self._read(_CONTROLLER["R"])
                    turns = round((r_last - from_pulses("R", self.pulses["R"])) / 360.0)
                r_last = leg["R"] - 360.0 * turns
                leg = dict(leg, R=r_last)
            pulses = {a: to_pulses(a, max(0.0, self.to_encoder(a, v)) if a in APPROACH_AXES else v)
                      for a, v in leg.items()}
            ctrls = {_CONTROLLER[a] for a in pulses}
            started |= ctrls
            self._job(lambda s: s.stage.move(pulses, hold_partners=True, wait=False),
                      "stage move: " + ", ".join(f"{a} {v:g}" for a, v in leg.items()))
            moved = sorted({ax.name for ax in Axis if ax.controller in ctrls})
            moved_all |= set(moved)
            if self._stop_gen != gen:  # STOP arrived while M0 / C0 were on the wire: halt what C0 started
                with self._halt_lock:  # after STOP's own halts, never interleaved with them
                    for a in moved:
                        st.halt(a)
            self.link.events.emit("stage", "", moving=moved, targets=dict(leg))
            states = st.wait_for_motion(moved, timeout=self.move_timeout_s)
            bad = {a.name: s.value for a, s in states.items() if s != MotionState.COMPLETED}
            if bad:
                for u in sorted({_CONTROLLER[a] for a in moved}):
                    try:
                        self._read(u)
                    except Exception:  # noqa: BLE001
                        pass
                raise MotionError("move did not complete: " + ", ".join(f"{a}={s}" for a, s in bad.items()),
                                  states)
        for u in sorted({_CONTROLLER[a] for a in moved_all}):
            self._read(u)
        try:
            self._settle(absolute, gen)
        finally:
            self.settling = None
        return {a: self.positions[a] for a in AXES}

    def _settle(self, setpoints: dict, gen: int) -> None:
        """The axes were just read after the completion events: X / Y / Z / T are read again until
        each is within :attr:`settle_tol` of its setpoint and steady (:data:`STEADY_STEP_UM`), for up to
        :attr:`settle_timeout_s`; R does not correct – off after the event fails at once."""
        t0 = time.monotonic()
        ctrls = sorted({_CONTROLLER[a] for a in setpoints if a in CORRECTING_AXES})
        last: dict = {}  # the reading before
        inside = None  # since when every axis is within its tolerance
        while True:
            with self._lock:
                pos = {a: self.positions[a] for a in setpoints}
            if any(v is None for v in pos.values()):
                raise MotionError("settling: the position could not be read")
            off = {a: _offset(a, pos[a], v) for a, v in setpoints.items()}
            bad = {a: d for a, d in off.items() if abs(d) > self.settle_tol.get(a, 0.0)}
            if not bad:
                inside = time.monotonic() if inside is None else inside
                closing = [a for a in ("X", "Y", "Z") if a in off and abs(off[a]) > STEADY_NEAR_UM
                           and (a not in last or abs(pos[a] - last[a]) > STEADY_STEP_UM)]
                if not closing or time.monotonic() - inside > STEADY_WAIT_S:
                    return
            else:
                inside = None
            last = pos
            self.settling = off
            text = ", ".join(f"{a} {d:+.3g} {axis_unit(a)}" for a, d in bad.items())
            if bad:
                self.link.events.emit("stage", f"stage settling: {text} off", settling=dict(off))
            stuck = [a for a in bad if a not in CORRECTING_AXES]
            if stuck:
                raise MotionError("stage did not reach the setpoint: " + ", ".join(
                    f"{a} {bad[a]:+.3g} {axis_unit(a)} off" for a in stuck))
            if bad and time.monotonic() - t0 > self.settle_timeout_s:
                raise MotionError(f"stage did not settle within {self.settle_timeout_s:g} s: {text} off")
            if self._stop_gen != gen:
                raise concurrent.futures.CancelledError("stopped")
            time.sleep(self.settle_poll_s)
            if self._stop_gen != gen:
                raise concurrent.futures.CancelledError("stopped")
            for u in ctrls:
                self._read(u)

    def _forget(self, fut) -> None:
        with self._lock:
            if fut in self._moves:
                self._moves.remove(fut)

    def _halt_axes(self) -> list[str]:
        """Axes STOP halts: those of the moves in progress and any the controllers report moving;
        every axis when none is known to move (motion started elsewhere, state unknown)."""
        st = self.link.session.stage
        with self._lock:
            busy = {a for m in self._moves for a in getattr(m, "_axes", ())}
        busy |= {ax.name for ax, s in st.motion_states().items()
                 if s in (MotionState.MOVING, MotionState.UNCERTAIN)}
        return [a for a in AXES if a in busy] or list(AXES)

    def stop(self, axis: str | None = None) -> concurrent.futures.Future:
        """Halt one axis or the moving ones *now* (bypasses the queue; S0 waits at most for the request
        on the wire); a move not started yet is cancelled, and one being sent right now is halted as
        soon as it has started."""
        with self._lock:
            self._stop_gen += 1
            moves = list(self._moves)
        for m in moves:
            if m.cancel():  # still queued: it never starts
                self._forget(m)
        out: concurrent.futures.Future = concurrent.futures.Future()

        def run():
            try:
                st = self.link.session.stage
                problems = []
                with self._halt_lock:
                    for a in ([axis.upper()] if axis is not None else self._halt_axes()):
                        try:
                            st.halt(a)
                        except Exception as exc:  # noqa: BLE001 - keep going: every axis gets its S0
                            problems.append(f"{a}: {exc}")
                if problems:
                    raise MotionError("halt: " + "; ".join(problems))
                out.set_result(True)
            except BaseException as e:  # noqa: BLE001
                out.set_exception(e)
                self.link.events.emit("error", f"stage stop: {e}")

        threading.Thread(target=run, name="easyebl-stage-stop", daemon=True).start()
        self.link.events.emit("stage", "STOP " + (axis or "all axes"), stop=axis or "all")
        return out

    def acknowledge(self) -> None:
        """Return finished / halted / uncertain axes to idle (after checking the stage)."""
        st = self.link.session.stage
        for a in AXES:
            if st.motion_state(a) != MotionState.MOVING:
                st.acknowledge_motion(a)

    # ------------------------------------------------------------------ async events
    def _on_stage_message(self, msg) -> None:
        if isinstance(msg, AxisEvent):
            try:
                ax = Axis.from_address(msg.controller, msg.motor).name
            except Exception:  # noqa: BLE001
                ax = f"{msg.controller}/{msg.motor}"
            self.link.events.emit("stage_event", f"stage {ax}: {msg.meaning}", axis=ax, code=msg.code)
