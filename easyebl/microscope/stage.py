"""Stage HAL module: five-axis position readback, moves and stop, over the shared link.

:class:`StageControl` works in physical units – µm for X, Y, Z and degrees
for R (rotation) and T (tilt) – and converts to motor pulses with the
calibrated scales of the driver (X/Y 25.6 /µm, Z 22.32 /µm, R 1849 /°,
T 3528 /°).

* **The SEM PC has the stage** between requests (``#STAGE OFF``: its trackball works and
  it decides about motor power).  Every stage request – a position read or a move –
  switches ``#STAGE ON`` immediately before and ``#STAGE OFF`` right after (also when
  it fails or is stopped).
* **A move is one exclusive job** on the link: ``#STAGE ON``, the start positions,
  every leg (the one-way approach included), the wait until all axes have stopped,
  the final positions, ``S2`` (motors free – the worm gears hold the stage) for the
  moved controllers, ``#STAGE OFF``.  The port carries nothing else meanwhile:
  SEM settings sent during a move wait in the queue and go out after it, the
  background reads pause (:attr:`MicroscopeLink.exclusive`), and a second move is
  refused (:class:`StageBusy`).  Only STOP gets through.
* **Polling** – the X/Y controller (``R3`` reads both motors) is read every round of
  the link's :class:`~easyebl.microscope.poll.Poller`, after the SEM readbacks; every
  :data:`ZT_PERIOD_S` (10 s) Z/T is read in its place.  R is not polled (read on demand:
  :meth:`StageControl.refresh`).  Lowest priority, so SEM settings always go first.
* **Moves** – absolute or relative targets for any axes.  ``C0`` starts both
  motors of a controller, so the partner axis is re-targeted at its own
  position (``hold_partners``).  A move returns a Future that resolves with the
  final positions when every axis has reported completion (or raises
  :class:`MotionError`).  ``move_started`` / ``move_done`` events go out on
  ``link.events`` (kind ``"stage"``); :attr:`StageControl.busy` is True in between.
* **One-way approach (X / Y)** – against backlash every X / Y move ends travelling
  in + for at least :attr:`StageControl.backlash_um` (default 50 µm): a move that
  would end going − (or + by less) first goes to *target − backlash* (not below 0),
  then to the target.  R likewise ends turning + by at least :attr:`StageControl.r_backlash_deg`
  (default 1°), at any angle.  Z and T move directly; ``approach=False`` skips it.
* **R turns endlessly** – the SEM leaves R in its endless mode (``O2 1``): the coordinate is signed
  and does not wrap at 360° (observed).  An absolute R target is reached the short way (359° → 1°
  is +2°, through 360°); a relative one turns by what it says.  R's soft limits are set to
  ±:data:`R_SOFT_LIMIT_DEG` once, when StageControl starts (:attr:`StageControl.r_limits_set`; the
  SEM's lower one is about 32°: a target below it, turning down, is refused).  The controller's
  coordinate is never renamed (C2 on R keeps the low 16 bits of the old coordinate, so it can't
  wrap it – observed): :attr:`StageControl.pulses` keeps it as read, and
  :attr:`StageControl.positions` shows it modulo 360 (0 … 360°).  A short way that would end beyond
  ±:data:`R_UNWIND_DEG` turns the long way instead, back towards 0, so the coordinate stays well
  inside the soft limits.
* **Nothing to move** – the move first reads the commanded axes; an axis less than
  :data:`SKIP_BELOW` from its target (1 µm; R / T 0.01°) is left where it is, and when no
  axis is left nothing moves (no motion command, no approach, no settling): the Future
  resolves with the positions just read.
* **Settling** – every move (whoever asks for it) is: one read of the commanded axes (the
  ones already there skipped), the motion legs – each waits for the controllers to report
  STOPPED, with no position reads meanwhile – then the positions.  The controllers report
  STOPPED before the stage is really there: X / Y keep correcting on their encoders for
  several seconds and Z / T keep closing in too, so X / Y / Z / T are read every
  :attr:`StageControl.settle_poll_s` until they are
  within :attr:`StageControl.settle_tol` of the target (1 µm) – one reading inside is enough –
  for up to :attr:`StageControl.settle_timeout_s` (30 s); :attr:`StageControl.settling` holds
  the offsets meanwhile (tolerance Z 1 µm, T 0.01°).  R does not correct: its one reading
  after STOPPED must be within 0.01°.  Otherwise the Future raises
  :class:`MotionError`; it resolves with the last reading (callers need not read again).
* **A lost read is recovered** – a read outside a move is sent once; with no response in 2 s
  the relay is switched off (``#STAGE OFF`` – the SEM's answer shows it is still there) and the
  read checked at once (``#STAGE ON``, the read, ``#STAGE OFF``).  A failed check waits
  :attr:`StageControl.recover_wait_s` (15 s) for the next – the port carries the SEM reads
  meanwhile, the stage reads pause and a move is refused (:class:`StageRecovering`) – up to
  :attr:`StageControl.recover_checks` (3) checks; then the link is uncertain (Resync).  The SEM
  not answering that ``#STAGE OFF`` (or a check's ``#STAGE ON`` / ``OFF``) either – observed: still
  relaying the unanswered stage request, the stage's replies ~10 s late – is one failed check too:
  the SEM's side is resynchronised quietly and the next check waits (never uncertain at once).  Moves
  and stops are never resent: a lost reply there makes the link uncertain at once.
* **Stop** never waits in the queue: S0 goes out at once (also during the move job)
  and a queued move is cancelled.

X, Y, Z and T coordinates are unsigned until the instrument's encoding of negative values is
confirmed (driver ``CoordinateCodec``) – a target below 0 is refused.  R's are signed (observed).
"""
from __future__ import annotations

import concurrent.futures
import math
import threading
import time

from .link import READ, STAGE_CMD, MicroscopeLink
from .s3000 import (Axis, MotionError, MotionState, StageNoResponse, StageRejectedBySem, axis_unit, from_pulses,
                    to_pulses)
from .s3000.errors import CommandFailed, ConnectionUncertain
from .s3000.stage import AxisEvent

__all__ = ["StageControl", "StageBusy", "StageRecovering", "AXES", "ZT_PERIOD_S"]

#: Z/T (one controller) is read in place of X/Y this often in the background (s); R is not polled
ZT_PERIOD_S = 10.0
#: X / Y always end a move travelling in + by at least this much (backlash clearing)
DEFAULT_BACKLASH_UM = 50.0
APPROACH_AXES = ("X", "Y")
#: R always ends a move turning in + by at least this much (deg; backlash clearing)
DEFAULT_R_BACKLASH_DEG = 1.0
#: R's soft limits (I2 / I3) are set to ± this when StageControl starts (deg)
R_SOFT_LIMIT_DEG = 720.0
#: an absolute R target whose short way ends beyond ± this (controller coordinate, deg) turns the
#: long way instead, back towards 0
R_UNWIND_DEG = 360.0
def r_target(cur: float, target: float) -> float:
    """The controller coordinate (deg) to turn R to for the angle *target*, from *cur*: the short
    way (359° → 1° is +2°), or the long way when that would end beyond ±:data:`R_UNWIND_DEG`."""
    t = cur + math.remainder(float(target) - cur, 360.0)
    if t > R_UNWIND_DEG:
        t -= 360.0
    elif t < -R_UNWIND_DEG:
        t += 360.0
    return t


def _offset(axis: str, read: float, setpoint: float) -> float:
    """How far *read* is from *setpoint*; R turns all the way round, so 360° is 0° (−180…180)."""
    d = float(read) - float(setpoint)
    if axis == "R":
        d = (d + 180.0) % 360.0 - 180.0
    return d


#: an axis already this close to its target is not moved (µm / deg); nothing left: no move at all
SKIP_BELOW = {"X": 1.0, "Y": 1.0, "Z": 1.0, "R": 0.01, "T": 0.01}
#: a move ends when each commanded axis reads within this of its setpoint (µm / deg)
DEFAULT_SETTLE_TOL = {"X": 1.0, "Y": 1.0, "Z": 1.0, "R": 0.01, "T": 0.01}
#: axes that keep moving after reporting STOPPED (X / Y on their encoders; Z / T seen 17–25 µm
#: short a second after STOPPED, on target later)
CORRECTING_AXES = ("X", "Y", "Z", "T")

AXES = ("X", "Y", "Z", "R", "T")
_CONTROLLER = {"X": 0, "Y": 0, "R": 1, "Z": 2, "T": 2}


class StageBusy(RuntimeError):
    """A stage move was requested while another one is in progress."""


class StageRecovering(StageBusy):
    """The stage is not responding and easyEBL is checking it again: moves and reads are refused
    until the next check (it runs by itself)."""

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
    """The five-axis stage through the shared link (see module docstring)."""


    def __init__(self, link: MicroscopeLink, polling: bool = True, move_timeout_s: float = 600.0,
                 backlash_um: float = DEFAULT_BACKLASH_UM, settle_timeout_s: float = 30.0,
                 r_backlash_deg: float = DEFAULT_R_BACKLASH_DEG,
                 settle_poll_s: float = 0.2):
        self.link = link
        link.stage = self
        #: one-way approach distance for X and Y (µm; 0: off), see the module docstring
        self.backlash_um = float(backlash_um)
        #: one-way approach for R (deg; 0: off)
        self.r_backlash_deg = float(r_backlash_deg)
        self.move_timeout_s = float(move_timeout_s)
        #: settling (module docstring): tolerance per axis, the X / Y wait limit, the pause between reads
        self.settle_tol: dict = dict(DEFAULT_SETTLE_TOL)
        self.settle_timeout_s = float(settle_timeout_s)
        self.settle_poll_s = float(settle_poll_s)
        #: {axis: read − setpoint} while a move waits for the axes to settle, else None
        self.settling: dict | None = None
        self.positions: dict = {a: None for a in AXES}  # physical (µm / deg)
        self.pulses: dict = {a: None for a in AXES}
        self.t_read: dict = {a: None for a in AXES}
        self._lock = threading.RLock()
        self._stage_on = False
        self._in_move = False  # the move job holds #STAGE ON (reads inside it leave it on)
        self._busy = False  # a move was accepted and has not ended
        self._moves: list = []  # futures of queued / running moves (cancelled by stop)
        self._stop_gen = 0  # incremented by every stop(): a move being sent at that moment is halted too
        # one halt sequence at a time: S0 lines interleaved on the port (a second STOP, or the re-halt
        # of a move whose start was on the wire) make the SEM drop an acknowledgement
        self._halt_lock = threading.Lock()
        self._polling = bool(polling)
        #: recovery of a lost stage read (module docstring): checks in all, and the wait between them (s)
        self.recover_checks = 3
        self.recover_wait_s = 15.0
        self._recover: tuple[int, float] | None = None  # (failed checks, monotonic time of the next check)
        self._recover_timer: threading.Timer | None = None
        link.session.stage.add_listener(self._on_stage_message)
        ok = lambda: self._polling and not self._busy and self._check_due()  # noqa: E731
        link.poller.add("stage X/Y", lambda s: self._read_controller(s, 0), order=10, owner=self,
                        key=("stage-read", 0), what="stage read (controller 0)", enabled=ok, cost_s=1.1)
        link.poller.add("stage Z/T", lambda s: self._read_controller(s, 2), replaces="stage X/Y",
                        period_s=ZT_PERIOD_S, owner=self, key=("stage-read", 2), what="stage read (controller 2)",
                        enabled=ok, cost_s=1.1)
        #: R's soft limits opened (module docstring): resolves when done (an error is reported, not raised)
        self.r_limits_set = link.submit(self._open_r_limits, STAGE_CMD, "stage: R soft limits")

    def _open_r_limits(self, session) -> bool:
        lim = to_pulses("R", R_SOFT_LIMIT_DEG)
        try:
            self._stage_call(session, lambda: session.stage.set_soft_limits("R", lim, -lim, confirm_overwrite=True))
        except Exception as e:  # noqa: BLE001 - reported: R then keeps the SEM's limits
            self.link.events.emit("error", f"stage: R soft limits (±{R_SOFT_LIMIT_DEG:g}°) not set: {e}")
            return False
        self.link.events.emit("stage", f"stage: R soft limits ±{R_SOFT_LIMIT_DEG:g}°")
        return True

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
        """True from an accepted :meth:`move` until it has ended (the port is reserved for it)."""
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

    # ------------------------------------------------------------------ reads
    def _ensure_on(self, session) -> None:
        if not self._stage_on:
            session.sem.stage_control(True)
            self._stage_on = True

    def _stage_call(self, session, fn):
        """Run a stage request between ``#STAGE ON`` and ``#STAGE OFF`` (inside the move job the
        relay stays on until the job ends).  If the SEM refused it as not relaying, switch on again once."""
        self._ensure_on(session)
        try:
            try:
                return fn()
            except StageRejectedBySem:
                self._stage_on = False
                self._ensure_on(session)
                return fn()
        finally:
            if not self._in_move:
                self._stage_off(session)

    def _stage_off(self, session) -> None:
        was_on = self._stage_on
        try:
            session.sem.stage_control(False)
        except CommandFailed as e:
            # the S-3000 answers ``#STAGE OFF`` with E6 when the relay is already off: nothing to do
            if was_on or getattr(e.reply, "result", None) != "E6":
                raise
        self._stage_on = False

    # ------------------------------------------------------------------ recovery
    @property
    def recovering(self) -> tuple[int, float] | None:
        """While a lost stage read is being recovered: (failed checks, s until the next check)."""
        rec = self._recover
        return None if rec is None else (rec[0], max(0.0, rec[1] - time.monotonic()))

    def recovery_text(self) -> str:
        rec = self.recovering
        if rec is None:
            return ""
        return (f"stage not responding – retrying ({rec[0] + 1}/{self.recover_checks}) "
                f"in {rec[1]:.0f} s")

    def _check_due(self) -> bool:
        rec = self._recover
        return rec is None or time.monotonic() >= rec[1]

    def clear_recovery(self) -> None:
        """Forget a recovery in progress (the link was resynchronised)."""
        with self._lock:
            self._recover = None
            t, self._recover_timer = self._recover_timer, None
        if t is not None:
            t.cancel()

    def _recovering_read(self, session, fn, u: int):
        """A read outside a move, with recovery (module docstring): no response – the relay is
        switched off (the SEM's answer shows it is there) and the read checked again at once; a
        failed check waits :attr:`recover_wait_s` for the next one (the port free meanwhile), up to
        :attr:`recover_checks` checks, then the link is uncertain."""
        if not self._check_due():
            raise StageRecovering(self.recovery_text())
        rec = self._recover
        try:
            if rec is None:
                try:
                    return self._stage_call(session, fn)  # #STAGE OFF follows also when it fails
                except StageNoResponse as e:
                    self.link.events.emit("stage", f"stage: {e} – relay switched off, checking again")
                except ConnectionUncertain as e:
                    if not self._sem_silent_too(session, e, checking=False):
                        raise
                    raise self._failed_check(session, e, u) from e  # (the SEM busy relaying: no check at once)
            try:
                r = self._stage_call(session, fn)  # the check: #STAGE ON, the read, #STAGE OFF
            except ConnectionUncertain as e:
                if not isinstance(e, StageNoResponse) and not self._sem_silent_too(session, e, checking=True):
                    raise
                raise self._failed_check(session, e, u) from e
        except StageRecovering:
            raise
        except BaseException:
            self.clear_recovery()  # another failure (the SEM, a rejection): the usual handling
            raise
        self.clear_recovery()
        self.link.events.emit("stage", "stage link recovered: the read was answered", recovered=True)
        return r

    def _sem_silent_too(self, session, e: ConnectionUncertain, checking: bool) -> bool:
        """The SEM did not answer ``#STAGE ON`` / ``#STAGE OFF`` (*e*) while the stage was not answering
        either (the read had no response, or this is a recovery check): seen on the S-3000 – the SEM still
        relaying the unanswered stage request, its replies ~10 s late.  Then it is part of the recovery,
        not a lost link: the SEM's side is resynchronised quietly (late lines set aside), the relay state
        forgotten (the next check switches it on afresh) – True.  Any other SEM failure: False."""
        if isinstance(e, StageNoResponse):
            return False
        if not checking and not isinstance(e.__context__, StageNoResponse):
            return False  # the read was answered (or failed otherwise): a real SEM problem
        try:
            late = session.sem.resync(confirm=True)
        except Exception:  # noqa: BLE001 - not resynchronised: the usual handling
            return False
        self._stage_on = False
        self.link.events.emit("stage", f"stage: the SEM did not answer either ({e}) – checking again later"
                              + (f"; {len(late)} late line(s) set aside" if late else ""))
        return True

    def _failed_check(self, session, e, u: int) -> BaseException:
        """One more failed check (*e*): :class:`StageRecovering` with the next check scheduled, or – after
        :attr:`recover_checks` – the link uncertain."""
        rec = self._recover
        failed = (rec[0] if rec else 0) + 1
        if failed >= self.recover_checks:
            self.clear_recovery()
            return session.stage.mark_uncertain(f"{e} ({failed} checks, {self.recover_wait_s:g} s apart)")
        with self._lock:
            self._recover = (failed, time.monotonic() + self.recover_wait_s)
            self._schedule_check(u)
        msg = (f"stage not responding (check {failed}/{self.recover_checks} failed) – "
               f"next check in {self.recover_wait_s:g} s")
        self.link.events.emit("stage", msg, recovering=failed)
        return StageRecovering(msg)

    def _schedule_check(self, u: int) -> None:
        """(under _lock) The next check as a read job once the wait is over (polling or not)."""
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

    def _read_controller(self, session, u: int) -> dict:
        st = session.stage
        recover = not self._in_move  # reads inside a move: the driver's tries, then uncertain
        call = ((lambda fn: self._recovering_read(session, fn, u)) if recover
                else (lambda fn: self._stage_call(session, fn)))
        if u == 1:
            r = call(lambda: st.read_position("R", recoverable=recover))
            vals = {"R": r.value}
        else:
            r = call(lambda: st.read_both(u, recoverable=recover))
            a0, a1 = (("X", "Y") if u == 0 else ("Z", "T"))
            vals = {a0: st.codec.decode(r.axis0), a1: st.codec.decode(r.axis1)}
        now = time.time()
        with self._lock:
            for a, p in vals.items():
                self.pulses[a] = p
                v = from_pulses(a, p)
                if a == "R":  # endless: shown 0 … 360° (the coordinate itself is in pulses)
                    v %= 360.0
                    v = 0.0 if v >= 360.0 - 1e-9 else v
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
        (any angle: R's coordinate is signed)."""
        b = self.backlash_um
        pre = {}
        for a in APPROACH_AXES:
            if a not in targets or b <= 0:
                continue
            cur = current.get(a)
            t = float(targets[a])
            if cur is None or t - float(cur) < b - 1e-6:
                p = max(0.0, t - b)
                if cur is None or abs(p - float(cur)) > 1e-6:
                    pre[a] = p
        rb = self.r_backlash_deg
        if "R" in targets and rb > 0:
            cur = current.get("R")
            t = float(targets["R"])
            if cur is None or t - float(cur) < rb - 1e-6:
                pre["R"] = t - rb
        return [pre, dict(targets)] if pre else [dict(targets)]

    def move(self, targets: dict, relative: bool = False, approach: bool = True) -> concurrent.futures.Future:
        """Move to *targets* {axis: value} in µm (X/Y/Z) or degrees (R/T); ``relative`` adds
        them to the current positions.  X / Y end with the one-way approach (module docstring)
        unless *approach* is False.  One exclusive link job from ``#STAGE ON`` to ``#STAGE OFF``;
        raises :class:`StageBusy` while another move is in progress.  The Future resolves with
        the final positions when every axis has stopped normally, else raises :class:`MotionError`."""
        tg = self._check_targets(targets, relative)
        with self._lock:
            if self._recover is not None:
                raise StageRecovering(self.recovery_text() + " – move refused")
            if self._busy:
                raise StageBusy("a stage move is in progress: wait for it to end (or STOP)")
            self._busy = True
            gen = self._stop_gen
        desc = ", ".join(f"{a} {'+' if relative and v >= 0 else ''}{v:g} {axis_unit(a)}" for a, v in tg.items())
        # C0 starts both motors of a controller: every axis on an involved controller may move
        axes = tuple(a for a in AXES if _CONTROLLER[a] in {_CONTROLLER[t] for t in tg})
        self.link.events.emit("stage", f"stage move: {desc}", move_started=True, targets=dict(tg),
                              relative=relative)

        def job(session):
            self.link.exclusive = f"stage move {desc}"
            self._in_move = True
            try:
                return self._run_move(session, tg, relative, approach, gen)
            finally:
                self._in_move = False
                if self._stage_on:  # S2: motors of the moved controllers free (the worm gears hold them)
                    for u in sorted({_CONTROLLER[a] for a in tg}):
                        try:
                            session.stage.motor_free(u, confirm=True)
                        except Exception as e:  # noqa: BLE001 - reported; #STAGE OFF still follows
                            self.link.events.emit("error", f"stage: S2 (motor free) controller {u}: {e}")
                try:
                    self._stage_off(session)  # the SEM PC has the stage again
                except Exception as e:  # noqa: BLE001 - reported; the move result stands
                    self.link.events.emit("error", f"stage: #STAGE OFF after the move: {e}")
                self.link.exclusive = None

        try:
            fut = self.link.submit(job, STAGE_CMD, f"stage move {desc}")
        except BaseException:
            self._busy = False
            raise
        fut._axes = axes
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
        return fut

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

    def _run_move(self, session, tg: dict, relative: bool, approach: bool, gen: int) -> dict:
        """The move job (on the link worker): start positions, legs, final positions."""
        st = session.stage
        for u in sorted({_CONTROLLER[a] for a in tg}):  # where the axes are now
            self._read_controller(session, u)
        cur = {a: self.positions.get(a) for a in tg}
        if "R" in tg and self.pulses.get("R") is not None:  # R: the controller's coordinate (endless)
            cur["R"] = from_pulses("R", self.pulses["R"])
        if relative and any(cur.get(a) is None for a in tg):
            raise RuntimeError("relative move: the start position is not known")
        absolute = {a: (cur[a] + v if relative else v) for a, v in tg.items()}
        if "R" in absolute and not relative and cur.get("R") is not None:
            absolute["R"] = r_target(cur["R"], absolute["R"])
        if "R" in absolute and abs(absolute["R"]) > R_SOFT_LIMIT_DEG - self.r_backlash_deg:
            raise ValueError(f"R: target {absolute['R']:.1f}° (controller coordinate) is beyond the "
                             f"soft limits ±{R_SOFT_LIMIT_DEG:g}°")
        near = [a for a, v in absolute.items()
                if cur.get(a) is not None and abs(_offset(a, cur[a], v)) < SKIP_BELOW.get(a, 0.0)]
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
            if a != "R" and to_pulses(a, v) < 0:
                raise ValueError(f"{a}: target {v:.1f} {axis_unit(a)} is below the "
                                 "stage zero (negative coordinates are not enabled)")
        moved_all: set = set()
        for leg in legs:
            if self._stop_gen != gen:
                raise concurrent.futures.CancelledError("stopped")
            pulses = {a: to_pulses(a, v) for a, v in leg.items()}
            self._stage_call(session, lambda: st.move(pulses, hold_partners=True, wait=False))
            moved = sorted({ax.name for ax in Axis if ax.controller in {_CONTROLLER[a] for a in pulses}})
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
                        self._read_controller(session, u)
                    except Exception:  # noqa: BLE001
                        pass
                raise MotionError("move did not complete: " + ", ".join(f"{a}={s}" for a, s in bad.items()),
                                  states)
        for u in sorted({_CONTROLLER[a] for a in moved_all}):
            self._read_controller(session, u)
        try:
            self._settle(session, absolute, gen)
        finally:
            self.settling = None
        return {a: self.positions[a] for a in AXES}

    def _settle(self, session, setpoints: dict, gen: int) -> None:
        """The axes were just read after STOPPED: X / Y / Z / T are read again until each is within
        :attr:`settle_tol` of its setpoint (one reading inside is enough), for up to
        :attr:`settle_timeout_s`; R does not correct – off after STOPPED fails at once."""
        t0 = time.monotonic()
        ctrls = sorted({_CONTROLLER[a] for a in setpoints if a in CORRECTING_AXES})
        while True:
            with self._lock:
                pos = {a: self.positions[a] for a in setpoints}
            if any(v is None for v in pos.values()):
                raise MotionError("settling: the position could not be read")
            off = {a: _offset(a, pos[a], v) for a, v in setpoints.items()}
            bad = {a: d for a, d in off.items() if abs(d) > self.settle_tol.get(a, 0.0)}
            if not bad:
                return
            self.settling = off
            text = ", ".join(f"{a} {d:+.3g} {axis_unit(a)}" for a, d in bad.items())
            self.link.events.emit("stage", f"stage settling: {text} off", settling=dict(off))
            stuck = [a for a in bad if a not in CORRECTING_AXES]
            if stuck:
                raise MotionError("stage did not reach the setpoint: " + ", ".join(
                    f"{a} {bad[a]:+.3g} {axis_unit(a)} off" for a in stuck))
            if time.monotonic() - t0 > self.settle_timeout_s:
                raise MotionError(f"stage did not settle within {self.settle_timeout_s:g} s: {text} off")
            if self._stop_gen != gen:
                raise concurrent.futures.CancelledError("stopped")
            time.sleep(self.settle_poll_s)
            if self._stop_gen != gen:
                raise concurrent.futures.CancelledError("stopped")
            for u in ctrls:
                self._read_controller(session, u)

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
        """Halt one axis or the moving ones *now* (bypasses the queue); queued moves are cancelled,
        and a move being sent right now is halted as soon as it has started."""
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
                if not self._stage_on:  # #STAGE OFF: no easyEBL motion, and S0 would be refused
                    out.set_result(False)
                    return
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
