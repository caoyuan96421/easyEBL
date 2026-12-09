"""Align Rotation (SEM imaging): turn the stage's R until the Faraday cup is where it was recorded.

The Faraday cup in view is centred from an image, then R turns the sample about the **Stage center**
by the angle between where the cup is and where it was recorded (as seen from the centre); the stage
goes to where the cup should now be, finds and centres it again – until the turn left moves the cup
less than :data:`ALIGN_TOL_UM` (the arc at its distance from the centre: with the stage at the recorded
position the cup is then that close to the centre of the field of view, plus any radial difference a
turn cannot change), after :data:`ALIGN_ROUNDS` turns, or when a turn did not at least halve the angle
(:data:`ALIGN_PROGRESS`: R's backlash / repeatability).  R turns the short way (the stage's R is
endless).  When a picoammeter is there, a cup found counts only when the beam parked in it reads at
least :data:`ALIGN_CURRENT_FRACTION` of the first reading; when it is not where the turn should put
it, the other R direction is tried (and kept: *r_direction*).

The algorithm (:func:`align_rotation`) works on an :class:`AlignRig` – the SEM window's
(:mod:`easyebl.imaging.sem.align`) or a simulated one (:class:`SimulatedRig`, tests).
"""
from __future__ import annotations

import math

import numpy as np

__all__ = ["ALIGN_TOL_UM", "ALIGN_ROUNDS", "ALIGN_CURRENT_FRACTION", "ALIGN_PROGRESS", "AlignRig",
           "AlignCancelled", "AlignError", "CupNotFound", "align_rotation", "SimulatedRig"]

#: Align Rotation stops when the turn left would move the cup less than this (µm, the arc at the cup:
#: the cup is then within it of the field's centre with the stage at its recorded position) …
ALIGN_TOL_UM = 100.0
#: … or after this many turns
ALIGN_ROUNDS = 6
#: a cup found is the cup when the beam parked in it reads at least this fraction of the first reading
ALIGN_CURRENT_FRACTION = 0.5
#: a turn that leaves more than this fraction of the angle before it is no help: Align Rotation stops
ALIGN_PROGRESS = 0.5


class AlignError(RuntimeError):
    """Align Rotation cannot go on (reported)."""


class AlignCancelled(RuntimeError):
    """Cancelled by the user."""


class CupNotFound(RuntimeError):
    """The Faraday cup was not found in the image."""


class AlignRig:
    """What Align Rotation needs (all blocking; called from a worker thread)."""

    def read_xy(self) -> tuple:
        """The stage's X, Y (µm), read now."""
        raise NotImplementedError

    def move_xy(self, x: float, y: float) -> None:
        raise NotImplementedError

    def read_r(self) -> float:
        """The stage's R (degrees, 0 … 360), read now."""
        raise NotImplementedError

    def turn_r(self, r_deg: float) -> None:
        """R to *r_deg* (0 … 360; the stage turns the short way)."""
        raise NotImplementedError

    def find_cup(self, label: str, click: bool) -> tuple:
        """Image the field and find the Faraday cup: the relative stage move (µm) that brings it to the
        middle.  Not found: :class:`CupNotFound` unless *click* (the user clicks its centre; not clicked:
        :class:`AlignCancelled`)."""
        raise NotImplementedError

    def read_current(self) -> float | None:
        """The beam current with the beam parked at the field centre (A); None: no picoammeter."""
        return None

    def log(self, text: str) -> None:
        pass

    def check(self) -> None:
        """Raise :class:`AlignCancelled` when the user cancelled."""


def _cup_here(rig: AlignRig, label: str, click: bool = True) -> np.ndarray:
    """Find the cup, move X / Y so it is in the middle; its stage position."""
    pos = np.asarray(rig.read_xy(), float)
    d = np.asarray(rig.find_cup(label, click), float)
    p = pos + d
    rig.log(f"Align Rotation: cup{label}: stage move ({d[0]:+.2f}, {d[1]:+.2f}) µm → ({p[0]:.1f}, {p[1]:.1f}) µm")
    rig.move_xy(float(p[0]), float(p[1]))
    rig.check()
    return p


def _current(rig: AlignRig) -> float | None:
    try:
        return rig.read_current()
    except AlignCancelled:
        raise
    except Exception as e:  # noqa: BLE001 - no picoammeter: the cups found are not checked
        rig.log(f"Align Rotation: the beam current cannot be read ({type(e).__name__}: {e}) – the cup is not "
                "checked by its current")
        return None


def align_rotation(rig: AlignRig, cup, centre, r_direction: int = 1) -> dict:
    """Align Rotation (module docstring): the cup recorded at stage X / Y *cup*, R's axis at *centre*.
    *r_direction*: the way + R turns the sample in stage X / Y (+1: counter-clockwise).  Returns
    ``{"turned_deg", "left_deg", "arc_um", "miss_um", "radial_um", "r_direction", "rounds", "stopped"}``
    (*arc_um*: how far the turn left would move the cup; *miss_um*: how far the cup is from where it was
    recorded – off the field's centre with the stage there; *radial_um*: how much farther from the centre
    the cup is than recorded – a turn cannot change it; *stopped*: why it ended)."""
    f, c = np.asarray(cup, float), np.asarray(centre, float)
    if np.hypot(*(f - c)) < 1.0:
        raise AlignError("the Faraday cup is recorded at the Stage center: a turn cannot move it")
    sign = -1 if r_direction < 0 else 1
    want = math.atan2(*(f - c)[::-1])

    def left_of(p_):
        return math.degrees(math.remainder(want - math.atan2(*(p_ - c)[::-1]), 2 * math.pi))

    def arc_of(p_, left_):  # how far a turn by left_ moves the cup at p_
        return abs(math.radians(left_)) * float(np.hypot(*(p_ - c)))

    p = _cup_here(rig, " (centring)")
    ref = _current(rig)  # in the cup: what it reads there
    if ref is not None and not ref > 0:
        raise AlignError("no beam current at the cup's centre: is the Faraday cup in view (and the beam on)?")
    turned, rounds, prev = 0.0, 0, None
    stopped = f"{ALIGN_ROUNDS} turns made"
    for rnd in range(1, ALIGN_ROUNDS + 1):
        left = left_of(p)
        arc = arc_of(p, left)
        rig.log(f"Align Rotation: the cup is {left:+.4f}° ({arc:.0f} µm) from where it was recorded (about the "
                f"Stage center), {np.hypot(*(p - f)):.0f} µm off it")
        if arc < ALIGN_TOL_UM:
            stopped = f"within {ALIGN_TOL_UM:g} µm"
            break
        if prev is not None and abs(left) > ALIGN_PROGRESS * abs(prev):
            stopped = (f"the last turn did not bring it much closer ({prev:+.4f}° → {left:+.4f}°: R's backlash / "
                       "repeatability)")
            break
        prev = left
        r0 = float(rig.read_r())
        t = math.radians(left)
        rot = np.array([[math.cos(t), -math.sin(t)], [math.sin(t), math.cos(t)]])
        pred = c + rot @ (p - c)  # where the cup goes when the sample turns by `left`
        for k, s in enumerate((sign, -sign)):
            r = (r0 + s * left) % 360.0
            rig.log(f"Align Rotation: R {r0:.3f}° → {r:.3f}° ({s * left:+.4f}°); the cup expected at "
                    f"({pred[0]:.1f}, {pred[1]:.1f}) µm")
            rig.turn_r(r)
            rig.check()
            rig.move_xy(float(pred[0]), float(pred[1]))
            rig.check()
            try:
                q = _cup_here(rig, f" after turn {rnd}", click=k == 1)
                a = _current(rig) if ref is not None else None
                if a is not None and a < ALIGN_CURRENT_FRACTION * ref:
                    if k == 0:
                        raise CupNotFound(f"{a * 1e12:.3g} pA there, {ref * 1e12:.3g} pA in the cup")
                    raise AlignError("the Faraday cup is not where a turn either way puts it")
            except CupNotFound as e:
                if k == 1:
                    raise
                rig.log(f"Align Rotation: the cup is not where this R direction puts it ({e}) – R turns the "
                        "other way: trying that")
                continue
            p = q
            sign = s
            break
        turned += left
        rounds = rnd
    left = left_of(p)
    radial = float(np.hypot(*(p - c)) - np.hypot(*(f - c)))
    miss = float(np.hypot(*(p - f)))
    out = {"turned_deg": turned, "left_deg": left, "arc_um": arc_of(p, left), "miss_um": miss, "radial_um": radial,
           "r_direction": sign, "rounds": rounds, "stopped": stopped}
    rig.log(f"Align Rotation: turned {turned:+.4f}° in {rounds} step(s), {left:+.4f}° left ({stopped}); the "
            f"cup is {miss:.0f} µm from where it was recorded, {radial:+.1f} µm "
            f"{'farther from' if radial >= 0 else 'nearer to'} the Stage center (a turn cannot change that)")
    return out


def _rot(deg: float) -> np.ndarray:
    t = math.radians(deg)
    return np.array([[math.cos(t), -math.sin(t)], [math.sin(t), math.cos(t)]])


class SimulatedRig(AlignRig):
    """A sample with a Faraday cup at *cup_xy* (stage X / Y with R at 0) that R turns about *axis*
    (*r_sign*: + R turns it counter-clockwise for +1); the cup is found when within *view_um* of the
    field centre.  *r_errors*: where each turn lands past its target (degrees, one per turn).
    *current_a*: the cup's current (None: no picoammeter).  ``calls`` lists ("move" | "rotate", …)."""

    def __init__(self, cup_xy, axis=(60000.0, 25000.0), stage_xy=None, r_deg: float = 0.0, r_sign: int = 1,
                 view_um: float = 100.0, current_a: float | None = 200e-12, r_errors=()):
        self.cup_xy = np.asarray(cup_xy, float)
        self.axis = np.asarray(axis, float)
        self.stage = np.asarray(cup_xy if stage_xy is None else stage_xy, float)
        self.r_deg, self.r_sign = float(r_deg), int(r_sign)
        self.view_um, self.current_a = float(view_um), current_a
        self.r_errors = list(r_errors)
        self.calls: list = []
        self.lines: list = []

    def cup_now(self) -> np.ndarray:
        """Where the cup is (stage X / Y) with R where it is."""
        return self.axis + _rot(self.r_sign * self.r_deg) @ (self.cup_xy - self.axis)

    def read_xy(self):
        return tuple(self.stage)

    def move_xy(self, x, y):
        self.calls.append(("move", float(x), float(y)))
        self.stage = np.array([x, y], float)

    def read_r(self):
        return self.r_deg

    def turn_r(self, r_deg):
        t = float(r_deg) % 360.0
        t = 0.0 if t > 360.0 - 1e-9 else t
        self.calls.append(("rotate", t))
        self.r_deg = (t + (self.r_errors.pop(0) if self.r_errors else 0.0)) % 360.0

    def find_cup(self, label, click):
        d = self.cup_now() - self.stage
        if np.hypot(*d) > self.view_um:
            if click:
                raise AlignCancelled("Faraday cup centre not clicked")
            raise CupNotFound("no cup in the image")
        return tuple(d)

    def read_current(self):
        if self.current_a is None:
            return None
        return self.current_a if np.hypot(*(self.cup_now() - self.stage)) < 3.0 else 1e-15

    def log(self, text):
        self.lines.append(text)
