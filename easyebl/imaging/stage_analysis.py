"""Stage analysis (SEM imaging, *Tool → Stage analysis…*): where the stage really goes, seen in the image.

The stage's encoders do not see everything that moves the sample: play, creep, slips.  Here the stage makes
small programs of X / Y moves about a reference position and an image is taken at each stop, at a low
magnification.  The image's shift against the first one (phase correlation) is the sample's true
displacement; against what the encoders say it is the **offset** (true − encoder, µm) – constant for a perfect
stage.

Tests (:data:`TESTS`), in this order:

* ``noise`` – images without any movement, at the start and at the end: the resolution and the drift;
* ``scale`` – a 3 × 3 grid of shifts: the true movement per encoder µm (the map every other test uses);
* ``reversal`` – the same position reached from both sides (the play), and after coming back by 0 … 500 µm (how
  far an approach has to be to take the play up);
* ``small`` – steps of 2 … 50 µm, forwards and after a reversal;
* ``creep`` – images over 20 s after a stop with the motors on, then after they are released (S2);
* ``returns`` – away by 10 µm … the longest trip and back, with the standard approach;
* ``strategies`` – the same trips with every way of arriving (:func:`strategies`), in random order: an image after
  arriving, a trip, arriving the same way again, another image.  Ranked by how closely **all** the arrivals of a
  strategy agree, whatever was done before them (before and after one trip alone can agree by both being off).

:class:`StageAnalysis` runs them on an :class:`AnalysisRig` (the SEM window's:
:mod:`easyebl.imaging.sem.stage_analysis`) and writes a folder: ``log.jsonl`` (every move and image as it
happens), the images, ``moves.csv``, ``summary.json`` and ``summary.txt``.  :func:`analyze` works out the
results from the records – :func:`load` reads them back from a folder.

**Stage backlash check** (*Tool → Stage backlash check…*, :class:`CheckConfig`): quick, and with the stage's own moves
as everything in easyEBL makes them – the present approach included.  The same point is reached from eight
directions; the sample has to come back to the same place each time, whatever the encoders say
(:func:`check_plan`, :func:`check_results`).
"""
from __future__ import annotations

import csv
from dataclasses import asdict, dataclass, field
import json
import math
import os
import random
import time

import numpy as np

__all__ = ["TESTS", "AnalysisConfig", "AnalysisRig", "AnalysisCancelled", "AnalysisError", "Trial", "StageAnalysis",
           "Strategy", "strategies", "plan", "travel", "estimate_s", "analyze", "summary_text", "load",
           "repeat_warning", "CheckConfig", "check_plan", "check_results", "NAMES"]

TESTS = {
    "noise": "No movement",
    "scale": "Scale",
    "reversal": "Reversal",
    "small": "Small steps",
    "creep": "After stopping",
    "returns": "Return to the same point",
    "strategies": "Strategies",
}
#: … and the backlash check's, for the log
NAMES = dict(TESTS, check="Backlash check")
#: a match below this (peak-to-sidelobe ratio) is not used
WEAK = 6.0
#: a change of the offset counts as a jump beyond this (µm) and JUMP_SIGMA × the noise
JUMP_UM, JUMP_SIGMA = 3.0, 6.0
#: this many moves in a row that fail end the analysis
MAX_FAILED = 3
#: trips longer than this go only towards the side with room (the Stage center)
FREE_TRIP_UM = 500.0
CLEARING_UM = (0.0, 10.0, 20.0, 50.0, 100.0, 200.0, 500.0)
STEPS_UM = (2.0, 5.0, 10.0, 20.0, 50.0)
HELD_S, FREE_S = (0.0, 1.0, 3.0, 10.0, 20.0), (0.0, 1.0, 3.0, 10.0)


class AnalysisCancelled(RuntimeError):
    """Aborted by the user."""


class AnalysisError(RuntimeError):
    """The analysis cannot go on."""


@dataclass
class AnalysisConfig:
    tests: tuple = tuple(TESTS)
    repeats: int = 5
    max_travel_um: float = 5000.0
    magnification: float = 100.0
    pixels: int = 1024
    speed: str = "Fast 2"
    approach_um: float = 100.0  # the standard approach (the stage's backlash setting)
    seed: int = 1
    save_images: bool = True

    def validate(self) -> None:
        bad = [t for t in self.tests if t not in TESTS]
        if bad or not self.tests:
            raise ValueError("choose at least one test" if not bad else f"unknown test {bad[0]!r}")
        if not 1 <= int(self.repeats) <= 100:
            raise ValueError("repeats: 1 … 100")
        if not 10 <= self.max_travel_um <= 50000:
            raise ValueError("longest trip: 10 … 50000 µm")


@dataclass
class CheckConfig(AnalysisConfig):
    """The backlash check: *repeats* rounds of the eight directions, *max_travel_um* away."""

    tests: tuple = ("check",)
    repeats: int = 2
    max_travel_um: float = 500.0
    target_um: float = 2.0

    def validate(self) -> None:
        if not 1 <= int(self.repeats) <= 100:
            raise ValueError("rounds: 1 … 100")
        if not 10 <= self.max_travel_um <= 50000:
            raise ValueError("distance: 10 … 50000 µm")


class AnalysisRig:
    """What the analysis needs (blocking; called from a worker thread)."""

    def read_xy(self) -> tuple:
        """The encoders' X, Y (µm), read now."""
        raise NotImplementedError

    def move(self, x: float | None, y: float | None, hold: bool) -> None:
        """One straight move (µm, absolute; None: that axis is not commanded), waited for.  *hold*: the motors
        stay on afterwards."""
        raise NotImplementedError

    def go(self, x: float, y: float) -> None:
        """A move as everything in easyEBL makes it: with the stage's own approach, the motors released after."""
        raise NotImplementedError

    def free(self) -> None:
        """Release the motors."""

    def image(self) -> tuple:
        """(image, (pixel x, pixel y) µm) of the field now."""
        raise NotImplementedError

    def sleep(self, s: float) -> None:
        """Wait, raising :class:`AnalysisCancelled` when aborted."""
        t = time.monotonic() + s
        while time.monotonic() < t:
            self.check()
            time.sleep(min(0.05, max(0.0, t - time.monotonic())))

    def check(self) -> None:
        """Raise :class:`AnalysisCancelled` when the user aborted."""

    def save_image(self, path: str, image: np.ndarray) -> dict:
        """Save it (*path* without the extension); what to note about it."""
        return {}

    def clock(self) -> float:
        return time.monotonic()


@dataclass
class Trial:
    """A little program: ``("move", dx | None, dy | None, hold)`` (µm from the reference), ``("image", tag)``,
    ``("go", dx, dy)`` (the stage's own kind of move), ``("wait", s after the last stop or release)``, ``("free",)``, ``("arrive",)`` (the arrival starts: timed)."""

    test: str
    label: str
    steps: list
    meta: dict = field(default_factory=dict)


# ====================================================================== the program
@dataclass(frozen=True)
class Strategy:
    """A way of arriving."""

    name: str
    approach_um: float = 0.0  # + : arriving in +, − : in −
    one_at_a_time: bool = False
    hold: bool = False
    last_um: float = 0.0  # > 0: a stop this far before the end

    def arrive(self, x: float = 0.0, y: float = 0.0) -> list:
        b, h = self.approach_um, self.hold
        out = [("arrive",)]  # (between its legs the motors stay on, as in the stage's own approach)
        if b:
            out.append(("move", x - b, y - b, True))
        if self.last_um:
            d = math.copysign(self.last_um, b or 1.0)
            out.append(("move", x - d, y - d, True))
        return out + ([("move", x, None, True), ("move", None, y, h)] if self.one_at_a_time else [("move", x, y, h)])


def strategies(standard_um: float = 100.0) -> list:
    """The ways of arriving that are compared."""
    b = standard_um or 100.0
    out = [Strategy("direct")]
    out += [Strategy(f"approach {a:g} µm in +", a) for a in sorted({20.0, 50.0, 100.0, 200.0, 500.0} | {b})]
    out += [Strategy(f"approach {b:g} µm in −", -b),
            Strategy(f"approach {b:g} µm in +, X then Y", b, one_at_a_time=True),
            Strategy(f"approach {b:g} µm in +, motors held", b, hold=True),
            Strategy("direct, motors held", hold=True),
            Strategy(f"approach {b:g} µm in +, last 10 µm apart", b, last_um=10.0)]
    return out


def _trips(cfg: AnalysisConfig, toward, rng) -> list:
    """(dx, dy) of the trips, short and long in turn; the long ones only *toward* (signs of X, Y)."""
    far = float(cfg.max_travel_um)
    dist = sorted({d for d in (10.0, 100.0, 1000.0, far / 2, far) if 10.0 <= d <= far})
    out = []
    for _ in range(int(cfg.repeats)):
        for d in dist:
            axis = rng.choice(("x", "y", "xy"))
            sx, sy = toward if d > FREE_TRIP_UM else (rng.choice((-1, 1)), rng.choice((-1, 1)))
            out.append((sx * d if "x" in axis else 0.0, sy * d if "y" in axis else 0.0))
    return out


def plan(cfg: AnalysisConfig, toward=(1, 1), field_um: float = 1000.0) -> list:
    """The trials of *cfg*: long trips go *toward* (the signs of X and Y where there is room)."""
    cfg.validate()
    rng = random.Random(cfg.seed)
    n = int(cfg.repeats)
    b = float(cfg.approach_um)
    std = Strategy("standard", b)
    out: list = []
    tests = set(cfg.tests)
    still = [("image", "still")] * max(5, n)
    out.append(Trial("noise", "start", std.arrive() + (still if "noise" in tests else still[:1])))
    if "scale" in tests:
        d = min(200.0, 0.15 * field_um)
        for x, y in ((0, 0), (d, 0), (-d, 0), (0, d), (0, -d), (d, d), (-d, -d), (d, -d), (-d, d)):
            out.append(Trial("scale", f"({x:g}, {y:g})", std.arrive(x, y) + [("image", "at")]))
    if "reversal" in tests:
        for axis in "XY":
            def at(v, axis=axis):
                return (v, 0.0) if axis == "X" else (0.0, v)

            for _ in range(n):
                for side in (-1, 1):
                    out.append(Trial("reversal", f"{axis} from {'−' if side < 0 else '+'}",
                                     [("move", *at(300.0 * side), False), ("move", 0.0, 0.0, False), ("image", "at")],
                                     {"axis": axis, "side": side}))
            t = [Trial("reversal", f"{axis} back by {d:g} µm",
                       [("move", *at(300.0), False)] + ([("move", *at(-d), True)] if d else [])
                       + [("move", 0.0, 0.0, False), ("image", "at")], {"axis": axis, "clear_um": d})
                 for _ in range(max(2, n // 2)) for d in CLEARING_UM]
            rng.shuffle(t)
            out += t
    if "small" in tests:
        for _ in range(max(1, n // 2)):
            for axis in "XY":
                v = -90.0
                steps = std.arrive(*((v, 0.0) if axis == "X" else (0.0, v))) + [("image", "start")]
                for sign in (1, -1):
                    turned = sign < 0
                    for s in STEPS_UM:
                        for _k in range(2):
                            v += sign * s
                            steps += [("move", *((v, None) if axis == "X" else (None, v)), False),
                                      ("image", f"{'reversed ' if turned else ''}{sign * s:+g}")]
                            turned = False
                out.append(Trial("small", axis, steps, {"axis": axis}))
    if "creep" in tests:
        away = min(1000.0, cfg.max_travel_um) * toward[0]
        for _ in range(max(1, n // 2)):
            steps = [("move", away, 0.0, False)] + Strategy("held", b or 100.0, hold=True).arrive()
            for s in HELD_S:
                steps += [("wait", s), ("image", f"held {s:g}")]
            steps.append(("free",))
            for s in FREE_S:
                steps += [("wait", s), ("image", f"released {s:g}")]
            out.append(Trial("creep", "held, then released", steps))
    if "returns" in tests:
        out.append(Trial("returns", "start", std.arrive() + [("image", "at")], {"trip": (0.0, 0.0)}))
        for t in _trips(cfg, toward, rng):
            out.append(Trial("returns", f"{math.hypot(*t):.0f} µm",
                             [("move", *t, False)] + std.arrive() + [("image", "at")], {"trip": t}))
    if "strategies" in tests:
        trips = _trips(cfg, toward, rng)
        trips = [t for t in trips if math.hypot(*t) >= min(1000.0, cfg.max_travel_um)] or trips
        rng.shuffle(trips)
        for k in range(n):
            t = trips[k % len(trips)]  # every strategy makes the same trips
            todo = strategies(b)
            rng.shuffle(todo)
            for s in todo:
                out.append(Trial("strategies", s.name,
                                 s.arrive() + [("image", "before"), ("move", *t, s.hold)] + s.arrive()
                                 + [("image", "after")] + ([("free",)] if s.hold else []), {"trip": t}))
    if "noise" in tests:
        out.append(Trial("noise", "end", std.arrive() + still))
    return out


#: where the check comes from: name → signs of X, Y
DIRECTIONS = {"−X": (-1, 0), "+X": (1, 0), "−Y": (0, -1), "+Y": (0, 1), "−X −Y": (-1, -1), "+X +Y": (1, 1),
              "−X +Y": (-1, 1), "+X −Y": (1, -1)}


def check_plan(cfg: CheckConfig) -> list:
    """The trials of the backlash check: away in every direction and back, each round in another order."""
    cfg.validate()
    rng = random.Random(cfg.seed)
    d = float(cfg.max_travel_um)
    out = [Trial("check", "start", [("go", -d, -d), ("go", 0.0, 0.0)] + [("image", "still")] * 4)]
    for _ in range(int(cfg.repeats)):
        names = list(DIRECTIONS)
        rng.shuffle(names)
        for k in names:
            x, y = DIRECTIONS[k]
            out.append(Trial("check", f"from {k}", [("go", x * d, y * d), ("go", 0.0, 0.0), ("image", "arrived")],
                             {"from": k, "trip": (x * d, y * d)}))
    return out


def travel(trials, approach_um: float = 0.0) -> tuple:
    """(x0, x1, y0, y1) µm from the reference that *trials* reach (*approach_um*: the stage's own, for ``go``)."""
    x, y = [0.0], [0.0]
    for t in trials:
        for s in t.steps:
            if s[0] == "move":
                x += [] if s[1] is None else [s[1]]
                y += [] if s[2] is None else [s[2]]
            elif s[0] == "go":
                x += [s[1], s[1] - approach_um]
                y += [s[2], s[2] - approach_um]
    return min(x), max(x), min(y), max(y)


def estimate_s(trials, image_s: float, move_s: float = 2.0, um_per_s: float = 2000.0) -> float:
    """About how long *trials* take."""
    out, at = 0.0, [0.0, 0.0]
    for t in trials:
        last = 0.0
        for s in t.steps:
            if s[0] in ("move", "go"):
                to = [at[0] if s[1] is None else s[1], at[1] if s[2] is None else s[2]]
                out += move_s * (2 if s[0] == "go" else 1) + max(abs(to[0] - at[0]), abs(to[1] - at[1])) / um_per_s
                at, last = to, 0.0
            elif s[0] == "image":
                out += image_s
                last += image_s
            elif s[0] == "wait":
                out += max(0.0, s[1] - last)
                last = max(last, s[1])
            elif s[0] == "free":
                last = 0.0
    return out


# ====================================================================== images
def _filtered(image) -> np.ndarray:
    from ..litho.fieldcal import prefilter

    a = np.asarray(image, float)
    return prefilter(a, 1.5, 0.08 * min(a.shape))


def image_shift(ref: np.ndarray, img: np.ndarray, pixel_um, guess_um=(0.0, 0.0)) -> tuple:
    """(shift (x, y) µm of *img*'s content against *ref*'s, match quality); both already :func:`_filtered`."""
    from ..litho.fieldcal import phase_correlation

    px, py = pixel_um
    dc, dr, q = phase_correlation(ref, img, guess=(guess_um[0] / px, -guess_um[1] / py), whitening=0.6)
    return np.array([dc * px, -dr * py]), float(q)  # rows run down, y up


def repeat_warning(image, pixel_um) -> str | None:
    """Why the sample is not a good one (its image repeats, or shows nothing), or None."""
    a = _filtered(image)
    w = np.outer(np.hanning(a.shape[0]), np.hanning(a.shape[1]))
    c = np.fft.fftshift(np.fft.ifft2(np.abs(np.fft.fft2((a - a.mean()) * w)) ** 2).real)
    cov = np.fft.fftshift(np.fft.ifft2(np.abs(np.fft.fft2(w)) ** 2).real)  # the window's own fall-off
    ny, nx = c.shape
    if not c.max() > 0:
        return "the image shows nothing"
    c = c / c.max() / np.maximum(cov / cov.max(), 0.15)
    yy, xx = np.mgrid[:ny, :nx]
    r = np.hypot((yy - ny // 2) * pixel_um[1], (xx - nx // 2) * pixel_um[0])
    # beyond the central peak: from where the correlation first falls low, out to a third of the image
    bins = np.arange(0.0, min(nx * pixel_um[0], ny * pixel_um[1]) / 3, 2 * max(pixel_um))
    top = np.array([c[(r >= lo) & (r < hi)].max() for lo, hi in zip(bins[:-1], bins[1:])])
    low = np.flatnonzero(top < 0.4)
    if not len(low):
        return None
    k = int(low[0]) + int(np.argmax(top[low[0]:]))
    if top[k] > 0.7:
        return (f"the image repeats about every {bins[k]:.0f} µm: a shift of that much cannot be told from none "
                "(choose a sample with one clear feature, e.g. the Faraday cup)")
    return None


# ====================================================================== the run
class StageAnalysis:
    """One analysis.  *stage_move*: the relative stage move M·d brings a field point d to the middle (to start
    with; the scale test measures it).  *reference*: the stage position (µm).  *on_event(kind, data)*:
    ``"trial"``, ``"image"``, ``"point"``, ``"log"``."""

    def __init__(self, rig: AnalysisRig, cfg: AnalysisConfig, reference, stage_move, folder: str, toward=(1, 1),
                 field_um: float = 1000.0, info: dict | None = None, on_event=None, trials=None):
        self.rig, self.cfg = rig, cfg
        self.reference = np.asarray(reference, float)
        self.m = np.asarray(stage_move, float).reshape(2, 2)
        self.folder = folder
        self.info = dict(info or {})
        self.check = isinstance(cfg, CheckConfig)
        self.trials = (trials if trials is not None else check_plan(cfg) if self.check
                       else plan(cfg, toward, field_um))
        self.records: list = []
        self.on_event = on_event or (lambda kind, data: None)
        self.warning: str | None = None
        self._ref = None  # the first image, filtered
        self._pix = None
        self._enc0 = None
        self._off = np.zeros(2)
        self._failed = 0
        self._log = None
        self._t0 = 0.0

    # ---------------------------------------------------------------- log
    def _now(self) -> float:
        return round(self.rig.clock() - self._t0, 3)

    def _write(self, kind: str, **data) -> None:
        if self._log is not None:
            self._log.write(json.dumps(dict(data, type=kind), ensure_ascii=False, default=_plain) + "\n")
            self._log.flush()

    def log(self, text: str) -> None:
        self._write("note", t=self._now(), text=text)
        self.on_event("log", {"text": text})

    # ---------------------------------------------------------------- run
    def run(self) -> dict:
        """Run the trials; the summary (:func:`analyze`).  Aborted or failed: what was measured is still
        analysed and written, then the error is raised (its ``summary`` holds the results)."""
        os.makedirs(os.path.join(self.folder, "images") if self.cfg.save_images else self.folder, exist_ok=True)
        self._t0 = self.rig.clock()
        err: BaseException | None = None
        self._log = open(os.path.join(self.folder, "log.jsonl"), "w", encoding="utf-8")
        try:
            self._write("header", config=asdict(self.cfg), reference=self.reference, stage_move=self.m,
                        trials=len(self.trials), started=time.strftime("%Y-%m-%d %H:%M:%S"), info=self.info)
            for i, t in enumerate(self.trials):
                self.rig.check()
                self.on_event("trial", {"index": i, "n": len(self.trials), "test": t.test, "label": t.label})
                self._trial(i, t)
            self._write("end", t=self._now())
        except BaseException as e:  # noqa: BLE001 - what there is is written first
            err = e
            self._write("end", t=self._now(), error=f"{type(e).__name__}: {e}")
        finally:
            self._log.close()
            self._log = None
        out = (check_results(self.records, self.m, self.cfg.target_um, self.cfg.approach_um) if self.check
               else analyze(self.records, self.m))
        out["warning"] = self.warning
        out["stopped"] = None if err is None else f"{type(err).__name__}: {err}"
        write_results(self.folder, self.records, out)
        if err is not None:
            err.summary = out
            raise err
        return out

    def _trial(self, i: int, t: Trial) -> None:
        rig = self.rig
        target = [None, None]
        stop = rig.clock()
        arrive = took = None
        held = False
        try:
            for s in t.steps:
                rig.check()
                if s[0] == "arrive":
                    arrive = rig.clock()
                elif s[0] == "go":
                    target = [s[1], s[2]]
                    t0 = rig.clock()
                    if not self._move(i, t, s):
                        return
                    stop = rig.clock()
                    took = round(stop - t0, 3)
                elif s[0] == "move":
                    target = [o if v is None else v for v, o in zip(s[1:3], target)]
                    held = held or bool(s[3])  # (also when it fails half way)
                    if not self._move(i, t, s):
                        return
                    held = bool(s[3])
                    stop = rig.clock()
                    took = None if arrive is None else round(stop - arrive, 3)
                elif s[0] == "free":
                    rig.free()
                    stop, held = rig.clock(), False
                    self._write("free", t=self._now(), trial=i)
                elif s[0] == "wait":
                    left = s[1] - (rig.clock() - stop)
                    if left > 0:
                        rig.sleep(left)
                else:
                    self._image(i, t, s[1], target, rig.clock() - stop, took)
        finally:
            if held:
                try:
                    rig.free()
                except Exception:  # noqa: BLE001 - the error on the way is the one to report
                    pass

    def _move(self, i: int, t: Trial, s) -> bool:
        x, y = (None if v is None else float(r + v) for r, v in zip(self.reference, s[1:3]))
        t0 = self.rig.clock()
        err = None
        own = s[0] == "go"
        hold = not own and bool(s[3])
        try:
            if own:
                self.rig.go(x, y)
            else:
                self.rig.move(x, y, hold)
        except AnalysisCancelled:
            raise
        except Exception as e:  # noqa: BLE001 - noted; a few in a row end the analysis
            err = e
        self.rig.check()
        enc = None
        try:
            enc = self.rig.read_xy()
        except AnalysisCancelled:
            raise
        except Exception as e:  # noqa: BLE001
            err = err or e
        self._write("move", t=round(t0 - self._t0, 3), trial=i, test=t.test, label=t.label, to=[x, y],
                    hold=hold, own_approach=own, seconds=round(self.rig.clock() - t0, 3), encoder=enc,
                    error=None if err is None else f"{type(err).__name__}: {err}")
        if err is None:
            self._failed = 0
            return True
        self._failed += 1
        self.log(f"{NAMES[t.test]}, {t.label}: the move failed ({type(err).__name__}: {err}): this one is left out")
        if self._failed >= MAX_FAILED:
            raise AnalysisError(f"{self._failed} stage moves in a row failed, the last with "
                                f"{type(err).__name__}: {err}")
        return False

    def _image(self, i: int, t: Trial, tag: str, target, since_stop: float, arrive_s) -> None:
        rig = self.rig
        before = np.asarray(rig.read_xy(), float)
        when = rig.clock() - self._t0
        image, pix = rig.image()
        after = np.asarray(rig.read_xy(), float)
        enc = 0.5 * (before + after)
        a = _filtered(image)
        if self._ref is None:
            self._ref, self._enc0, self._pix = a, enc, pix
            self.warning = repeat_warning(image, pix)
            if self.warning:
                self.log("WARNING: " + self.warning)
        if a.shape != self._ref.shape or max(abs(p / q - 1.0) for p, q in zip(pix, self._pix)) > 1e-6:
            raise AnalysisError("the magnification or the image size changed during the analysis")
        rel = enc - self._enc0
        guess = -np.linalg.solve(self.m, rel + self._off)  # image shift = −B·(stage shift), B = M⁻¹
        try:
            shift, q = image_shift(self._ref, a, pix, guess)
        except Exception as e:  # noqa: BLE001 - hardly any overlap
            shift, q = np.array([np.nan, np.nan]), 0.0
            self.log(f"{NAMES[t.test]}, {t.label}: the image does not match the first one ({e})")
        n = len(self.records)
        rec = {"n": n, "t": round(when, 3), "trial": i, "test": t.test, "label": t.label, "tag": tag, "meta": t.meta,
               "target": list(target), "encoder": [round(float(v), 4) for v in enc],
               "rel": [round(float(v), 4) for v in rel],
               "moved_while_imaged": [round(float(v), 4) for v in after - before],
               "since_stop_s": round(since_stop, 3), "arrive_s": arrive_s,
               "shift": [round(float(v), 4) if np.isfinite(v) else None for v in shift], "quality": round(q, 2)}
        if self.cfg.save_images:
            name = f"{n:04d}_{t.test}"
            rec["image"] = name
            rec.update(rig.save_image(os.path.join(self.folder, "images", name), image))
        self.records.append(rec)
        self._write("image", **rec)
        if _ok(rec):
            off = -self.m @ shift - rel
            self._off = off
            self.on_event("point", {"n": n, "t": when, "test": t.test, "label": t.label, "tag": tag,
                                    "offset": (float(off[0]), float(off[1]))})
        self.on_event("image", {"image": image, "pixel_um": pix})


def _plain(v):
    if isinstance(v, np.ndarray):
        return v.tolist()
    if isinstance(v, np.generic):
        return v.item()
    return str(v)


# ====================================================================== results
def _rms(v) -> float | None:
    v = np.asarray(v, float)
    return float(np.sqrt(np.mean(v ** 2))) if v.size else None


def _ok(r) -> bool:
    return r["quality"] >= WEAK and all(v is not None for v in r["shift"])


def _offsets(records) -> np.ndarray:
    return np.array([r["offset"] for r in records], float).reshape(-1, 2)


def _change(a, b) -> np.ndarray:
    """How far the offset changed from record *a* to *b*."""
    return np.subtract(b["offset"], a["offset"])


def _pairs(records):
    """(record, the next one), both usable."""
    return [(a, b) for a, b in zip(records[:-1], records[1:]) if a["offset"] and b["offset"]]


def _changes(v) -> dict:
    v = np.asarray(v, float).reshape(-1, 2)
    r = np.hypot(v[:, 0], v[:, 1])
    return {"n": len(v), "rms_um": _rms(r), "x_rms_um": _rms(v[:, 0]), "y_rms_um": _rms(v[:, 1]),
            "median_um": float(np.median(r)), "largest_um": float(r.max())}


def _place(records, m) -> list:
    """Every record's ``true`` displacement and ``offset`` with the map *m*; the usable ones."""
    for r in records:
        r["true"] = r["offset"] = None
        if _ok(r):
            true = -m @ np.asarray(r["shift"], float)
            r["true"] = [float(v) for v in true]
            r["offset"] = [float(v) for v in true - np.asarray(r["rel"], float)]
    return [r for r in records if r["offset"]]


def check_results(records, stage_move, target_um: float = 2.0, approach_um: float | None = None) -> dict:
    """The backlash check's results.  Judged: the offset (true − encoder position) of every arrival against their
    mean, a steady drift taken out – in X and in Y at most *target_um* off.  (What the encoders show themselves,
    up to their 1 µm tolerance, is known and corrected for: given as ``encoder_um``.)"""
    m = np.asarray(stage_move, float).reshape(2, 2)
    good = _place(records, m)
    out: dict = {"kind": "check", "images": len(records), "weak_images": len(records) - len(good),
                 "target_um": float(target_um), "approach_um": approach_um, "arrivals": 0, "ok": None}
    still = [r for r in good if r["tag"] == "still"]
    if len(still) > 2:
        out["noise_um"] = [float(v) for v in np.std(np.diff(_offsets(still), axis=0), axis=0) / math.sqrt(2.0)]
    rs = still[-1:] + [r for r in good if r["tag"] == "arrived"]
    n = len(rs)
    out["arrivals"] = n
    if n < 4:
        return out
    t = np.array([r["t"] for r in rs], float)
    t -= t.mean()
    o = _offsets(rs)
    o -= o.mean(0)
    slope = t @ o / (t @ t)
    left = o - np.outer(t, slope)
    worst = np.abs(left).max(0)
    enc = np.array([r["rel"] for r in rs], float)
    out.update(drift_um_per_min=[float(v) for v in slope * 60.0], worst_um=[float(v) for v in worst],
               sigma_um=[float(v) for v in np.sqrt(np.sum(left ** 2, axis=0) / (n - 2))],
               range_um=[float(v) for v in np.ptp(left, axis=0)], encoder_um=[float(v) for v in np.ptp(enc, axis=0)],
               ok=[bool(v <= target_um) for v in worst], move_s=float(np.median([r["arrive_s"] or 0.0 for r in rs])))
    by: dict = {}
    for r, d in zip(rs, left):
        r["left"] = [float(v) for v in d]
        if r["tag"] == "arrived":
            by.setdefault(r["meta"]["from"], []).append(d)
    out["from"] = {k: {"n": len(v), "mean_um": [float(x) for x in np.mean(v, axis=0)],
                       "rounds_um": [float(x) for x in np.ptp(v, axis=0)]} for k, v in by.items()}
    # does it depend on where the move came from (the approach is too short), or not (slips)?
    if len(by) > 1 and min(len(v) for v in by.values()) > 1:
        out["by_direction"] = [bool(np.ptp([np.mean(v, axis=0)[k] for v in by.values()])
                                    > 1.5 * max(np.ptp(v, axis=0)[k] for v in by.values())) for k in (0, 1)]
    return out


def _check_text(s: dict) -> str:
    t = []
    if s.get("stopped"):
        t.append(f"NOT FINISHED: {s['stopped']}")
    if s.get("warning"):
        t.append(f"WARNING: {s['warning']}")
    if s["ok"] is None:
        return "\n".join(t + [f"Too few arrivals for a result ({s['arrivals']})."])
    good = all(s["ok"])
    t.append(f"{'PASSED' if good else 'NOT PASSED'}: {s['arrivals']} arrivals from all directions"
             + ("" if s["approach_um"] is None else f", approach {s['approach_um']:g} µm")
             + f"; at most {s['target_um']:g} µm from their mean wanted")
    t.append("")
    for k, a in enumerate("XY"):
        t.append(f"  {a}: {'ok ' if s['ok'][k] else 'TOO FAR'}  farthest {s['worst_um'][k]:.2f} µm, 1 σ {s['sigma_um'][k]:.2f} µm, "
                 f"range {s['range_um'][k]:.2f} µm")
    if not good:
        t.append("")
        why = s.get("by_direction")
        for k, a in enumerate("XY"):
            if not s["ok"][k]:
                t.append(f"  {a}: " + ("not clear why: more rounds tell" if why is None else
                                       "it depends on where the move came from: the approach is too short"
                                       if why[k] else
                                       "it does not repeat for the same direction: slips or drift, not backlash – see "
                                       "Stage analysis"))
    t += ["", "By where the move came from (mean, µm; in brackets the difference between rounds)"]
    for k in DIRECTIONS:
        if k in s["from"]:
            d = s["from"][k]
            t.append(f"  from {k:6s} X {d['mean_um'][0]:+6.2f} ({d['rounds_um'][0]:.2f})   Y {d['mean_um'][1]:+6.2f} "
                     f"({d['rounds_um'][1]:.2f})")
    t += ["", f"Drift taken out: {_xy(s['drift_um_per_min'])} µm/min"]
    if "noise_um" in s:
        t.append(f"Image resolution (1 σ): {_xy(s['noise_um'], '.2f')} µm")
    t.append(f"The encoders' own difference (known, not counted): {_xy(s['encoder_um'], '.2f')} µm")
    t.append(f"{s['images']} images" + (f", {s['weak_images']} of them not usable" if s["weak_images"] else "")
             + f"; one move takes {s['move_s']:.1f} s")
    return "\n".join(t)


def analyze(records, stage_move) -> dict:
    """The results of *records* (see :class:`StageAnalysis`); every record gets its ``true`` displacement and
    ``offset`` (µm, stage axes) with the scale test's map, else *stage_move*."""
    m = np.asarray(stage_move, float).reshape(2, 2)
    out: dict = {"images": len(records), "weak_images": sum(not _ok(r) for r in records)}
    m = _scale(records, m, out)
    good = _place(records, m)
    pairs = _pairs(records)
    _noise(good, out)
    _reversal(good, out)
    # ---- small steps
    small: dict = {}
    for a, b in pairs:
        if b["test"] == "small" and a["trial"] == b["trial"]:
            axis = b["meta"]["axis"]
            small.setdefault((axis, b["tag"]), []).append(_change(a, b)["XY".index(axis)])
    if small:
        out["small_steps"] = [{"axis": a, "step": s, "error_um": float(np.median(v)), "rms_um": _rms(v), "n": len(v)}
                              for (a, s), v in small.items()]
    _creep(good, out)
    # ---- returns
    ret: dict = {}
    for a, b in pairs:
        if b["test"] == "returns" == a["test"] and b["trial"] == a["trial"] + 1:
            ret.setdefault(round(math.hypot(*b["meta"]["trip"])), []).append(_change(a, b))
    if ret:
        out["returns"] = [dict(distance_um=d, **_changes(v)) for d, v in sorted(ret.items())]
    _strategies(good, pairs, out)
    _jumps(pairs, out)
    n0, n1 = (_offsets([r for r in good if r["test"] == "noise" and r["label"] == k]) for k in ("start", "end"))
    if len(n0) and len(n1):
        out["start_to_end_um"] = [float(v) for v in n1.mean(0) - n0.mean(0)]
    return out


def _scale(records, m, out) -> np.ndarray:
    """The map M of the scale test (*m* without one)."""
    from ..litho.fieldcal import FieldCalError, fit_stage_to_beam

    rs = [r for r in records if r["test"] == "scale" and _ok(r)]
    if len(rs) < 5:
        return m
    try:
        b, _, res = fit_stage_to_beam([r["rel"] for r in rs], [r["shift"] for r in rs])
        inv = np.linalg.inv(b)
    except (FieldCalError, np.linalg.LinAlgError) as e:
        out["scale"] = {"error": str(e)}
        return m
    g = m @ b  # against the map to start with: the true movement per encoder µm of X, of Y (columns)
    angle = math.degrees(math.atan2(g[1, 1], g[0, 1]) - math.atan2(g[1, 0], g[0, 0]))
    out["scale"] = {"x": float(np.hypot(*g[:, 0])), "y": float(np.hypot(*g[:, 1])), "axes_angle_deg": angle % 360.0,
                    "rms_um": _rms(np.hypot(res[:, 0], res[:, 1])), "stage_to_beam": b.tolist()}
    return inv


def _noise(good, out) -> None:
    sigma, drift = [], []
    for k in ("start", "end"):
        rs = [r for r in good if r["test"] == "noise" and r["label"] == k]
        if len(rs) < 4:
            continue
        t = np.array([r["t"] for r in rs], float)
        t -= t.mean()
        o = _offsets(rs)
        o -= o.mean(0)
        slope = t @ o / (t @ t)
        left = o - np.outer(t, slope)
        sigma.append(np.sqrt(np.sum(left ** 2, axis=0) / (len(rs) - 2)))
        drift.append(slope * 60.0)
    if sigma:
        out["noise"] = {"sigma_um": [float(v) for v in np.mean(sigma, axis=0)],
                        "drift_um_per_min": [float(v) for v in np.mean(drift, axis=0)]}


def _reversal(good, out) -> None:
    rev = {}
    for k, axis in enumerate("XY"):
        rs = [r for r in good if r["test"] == "reversal" and r["meta"].get("axis") == axis]

        def along(key, value, k=k, rs=rs):
            return _offsets([r for r in rs if r["meta"].get(key) == value])[:, k]

        d: dict = {}
        plus, minus = along("side", -1), along("side", 1)  # arriving in + (from the − side), in −
        n = min(len(plus), len(minus))
        if n:
            diff = minus[:n] - plus[:n]
            d.update(play_um=float(np.median(diff)), n=n, spread_um=float(np.std(diff, ddof=1)) if n > 1 else None)
        full = along("clear_um", max(CLEARING_UM))
        if len(full):
            d["after_approach_um"] = {f"{c:g}": float(np.median(v) - np.median(full)) for c in CLEARING_UM
                                      if len(v := along("clear_um", c))}
        if d:
            rev[axis] = d
    if rev:
        out["reversal"] = rev


def _creep(good, out) -> None:
    by: dict = {}
    for t in sorted({r["trial"] for r in good if r["test"] == "creep"}):
        rs = [r for r in good if r["trial"] == t]
        if rs[0]["tag"] == f"held {HELD_S[0]:g}":
            for r in rs[1:]:
                by.setdefault(r["tag"], {})[t] = _change(rs[0], r)
    if not by:
        return
    out["creep"] = {k: [float(x) for x in np.median(list(v.values()), axis=0)] for k, v in by.items()}
    last, first = by.get(f"held {HELD_S[-1]:g}", {}), by.get(f"released {FREE_S[0]:g}", {})
    both = sorted(set(last) & set(first))
    if both:
        out["release_um"] = [float(x) for x in np.median([first[t] - last[t] for t in both], axis=0)]


def _strategies(good, pairs, out) -> None:
    by: dict = {}
    for r in good:
        if r["test"] == "strategies":
            by.setdefault(r["label"], []).append(r)
    trips: dict = {}
    for a, b in pairs:
        if b["test"] == "strategies" and b["tag"] == "after" and a["trial"] == b["trial"]:
            trips.setdefault(b["label"], []).append(float(np.hypot(*_change(a, b))))
    rows = []
    for k, rs in by.items():
        if len(rs) < 2:
            continue
        o = _offsets(rs)
        mean = o.mean(0)
        row = _changes(o - mean)
        row["rms_um"] = float(np.sqrt(np.sum((o - mean) ** 2) / (len(rs) - 1)))
        rows.append(dict(name=k, **row, trials=len({r["trial"] for r in rs}), mean_um=[float(v) for v in mean],
                         trip_rms_um=_rms(trips.get(k, [])),
                         arrive_s=float(np.median([r["arrive_s"] or 0.0 for r in rs]))))
    if rows:
        out["strategies"] = sorted(rows, key=lambda d: d["rms_um"])


def _jumps(pairs, out) -> None:
    """Changes far beyond the noise between two images that should agree: without a move between them, or after
    arriving the same way."""
    lim = max(JUMP_UM, JUMP_SIGMA * max(out["noise"]["sigma_um"]) if "noise" in out else 0.0)
    out["jump_limit_um"] = lim
    out["jumps"] = []
    for a, b in pairs:
        one = a["trial"] == b["trial"]
        if not ((b["test"] in ("noise", "creep") and one) or b["test"] == "returns" == a["test"]
                or (b["test"] == "strategies" and b["tag"] == "after" and one)):
            continue
        d = _change(a, b)
        if float(np.hypot(*d)) > lim:
            out["jumps"].append({"image": b["n"], "t": b["t"], "test": b["test"], "label": b["label"], "tag": b["tag"],
                                 "trip": b["meta"].get("trip"), "change_um": [float(v) for v in d]})


def _xy(v, f: str = "+.2f") -> str:
    return f"X {v[0]:{f}}, Y {v[1]:{f}}"


def summary_text(s: dict) -> str:
    """The results in words."""
    if s.get("kind") == "check":
        return _check_text(s)
    t = []
    if s.get("stopped"):
        t.append(f"NOT FINISHED: {s['stopped']}")
    if s.get("warning"):
        t.append(f"WARNING: {s['warning']}")
    t.append(f"{s['images']} images" + (f", {s['weak_images']} of them not usable" if s["weak_images"] else ""))
    if "noise" in s:
        t += ["", "No movement", f"  resolution (1 σ): {_xy(s['noise']['sigma_um'], '.2f')} µm",
              f"  drift: {_xy(s['noise']['drift_um_per_min'])} µm/min"]
    sc = s.get("scale")
    if sc:
        t += ["", "Scale (true movement per encoder µm, against the calibration in use)"]
        t.append(f"  not measured: {sc['error']}" if "error" in sc else
                 f"  X {sc['x']:.4f}, Y {sc['y']:.4f}; the axes {sc['axes_angle_deg']:.2f}° apart; left over "
                 f"{sc['rms_um']:.2f} µm rms")
    if "reversal" in s:
        t += ["", "Reversal (true position arriving in − against arriving in +, same encoder reading)"]
        for a, d in s["reversal"].items():
            if "play_um" in d:
                t.append(f"  {a}: {d['play_um']:+.2f} µm"
                         + (f" (± {d['spread_um']:.2f}, {d['n']} pairs)" if d["spread_um"] is not None else ""))
            if "after_approach_um" in d:
                t.append(f"  {a}, left after an approach in + of: " + ", ".join(
                    f"{k} µm: {v:+.2f}" for k, v in d["after_approach_um"].items()))
    if "small_steps" in s:
        t += ["", "Small steps (true step − encoder step, µm)"]
        for a in "XY":
            t.append(f"  {a}: " + ", ".join(f"{d['step']}: {d['error_um']:+.2f}" for d in s["small_steps"]
                                            if d["axis"] == a))
    if "creep" in s:
        t += ["", "After stopping (change since the first image, µm)"]
        t += [f"  {k} s: {_xy(v)}" for k, v in s["creep"].items()]
        if "release_um" in s:
            t.append(f"  when the motors are released: {_xy(s['release_um'])}")
    if "returns" in s:
        t += ["", "Return to the same point (change of true − encoder position)"]
        t += [f"  after {d['distance_um']} µm: {d['rms_um']:.2f} µm rms, largest {d['largest_um']:.2f} ({d['n']} trips)"
              for d in s["returns"]]
    if "strategies" in s:
        few = min(d["trials"] for d in s["strategies"]) < 3
        t += ["", ("Strategies, NOT RANKED (too few trials): compare the means" if few else "Strategies, best first")
              + " – how far their arrivals are from each other (true − encoder position)"]
        for d in s["strategies"]:
            t.append(f"  {d['rms_um']:6.2f} µm rms, farthest {d['largest_um']:.2f} from the mean {_xy(d['mean_um'], '+.1f')}, "
                     f"{d['arrive_s']:.1f} s: {d['name']} ({d['n']} arrivals, {d['trials']} trial"
                     f"{'s' if d['trials'] != 1 else ''})")
        if few:
            t.append("  (before and after one trip can agree by both being off: at least 3 trials of each are needed)")
    t += ["", f"Jumps of more than {s['jump_limit_um']:.1f} µm: " + (str(len(s["jumps"])) if s["jumps"] else "none")]
    for j in s["jumps"]:
        trip = f", trip ({j['trip'][0]:+.0f}, {j['trip'][1]:+.0f}) µm" if j.get("trip") else ""
        t.append(f"  image {j['image']}, {j['t'] / 60:.1f} min: {_xy(j['change_um'])} µm – {TESTS[j['test']]}, "
                 f"{j['label']}{trip}")
    if "start_to_end_um" in s:
        t.append(f"From start to end: {_xy(s['start_to_end_um'])} µm (drift and lasting slips together)")
    return "\n".join(t)


COLUMNS = ("n", "t_s", "test", "label", "tag", "trial", "trip_x", "trip_y", "target_x", "target_y", "encoder_x",
           "encoder_y", "true_x", "true_y", "offset_x", "offset_y", "quality", "since_stop_s", "arrive_s", "image")


def write_results(folder: str, records, summary: dict) -> None:
    """``moves.csv``, ``summary.json`` and ``summary.txt`` in *folder* (true, offset and target: µm from the
    reference)."""
    none = (None, None)
    with open(os.path.join(folder, "moves.csv"), "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow(COLUMNS)
        for r in records:
            two = [r["meta"].get("trip") or none, r["target"], r["encoder"], r["true"] or none, r["offset"] or none]
            w.writerow([r["n"], r["t"], r["test"], r["label"], r["tag"], r["trial"],
                        *("" if v is None else f"{v:.4f}" for p in two for v in p),
                        r["quality"], r["since_stop_s"], r["arrive_s"], r.get("image", "")])
    with open(os.path.join(folder, "summary.json"), "w", encoding="utf-8") as fh:
        json.dump(summary, fh, indent=1, ensure_ascii=False, default=_plain)
    with open(os.path.join(folder, "summary.txt"), "w", encoding="utf-8") as fh:
        fh.write(summary_text(summary) + "\n")


def load(folder: str) -> tuple:
    """(header, moves, records) of an analysis' ``log.jsonl`` – e.g. for :func:`analyze` again."""
    head, moves, records = {}, [], []
    with open(os.path.join(folder, "log.jsonl"), encoding="utf-8") as fh:
        for line in fh:
            d = json.loads(line)
            kind = d.pop("type")
            if kind == "header":
                head = d
            elif kind == "move":
                moves.append(d)
            elif kind == "image":
                records.append(d)
    return head, moves, records
