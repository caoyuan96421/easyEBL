"""Stage periodic error (*Tool → Stage periodic error…*): the error of the X / Y encoders that repeats at every turn of
the lead screws (1 mm), measured in the SEM image and turned into the correction that
:class:`~easyebl.microscope.stage.StageControl` uses (:mod:`easyebl.microscope.correction`).

The shape of the error belongs to the screw, its phase to the controller's count: a screw turned by hand while the
controller is off has another phase afterwards, which nothing but a new measurement shows.  So it is quick: per axis
:data:`STEPS` equal steps over :data:`CYCLES` turns, always in +, one image at each stop.

* **Steps**: 17 over two turns, 8.5 a turn: the stops of the second turn lie between those of the first.  (With 8 a turn
  both turns have the same 8 phases, and the sine of the fourth harmonic is zero at all of them.)
* **True movement**: each image against the one before, in the same parts of the field (:data:`WINDOWS`²).  The scan is not
  calibrated here (its Y was 7 … 19 % off) and distorted: each part gets its own scale, from all its steps against the
  encoders, divided out (:func:`true_path`).
* **Fit** (:func:`fit_error`): a straight line (the image's scale, a steady drift) and the waves of 1, 1/2, 1/3 and
  1/4 turn.

No Qt; the window: :mod:`easyebl.imaging.sem.periodic`.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import json
import os
import time

import numpy as np

from ..microscope.correction import AxisCorrection, StageCorrection
from .stage_analysis import AnalysisCancelled, AnalysisError, AnalysisRig

__all__ = ["CYCLE_UM", "CYCLES", "STEPS", "HARMONICS", "PeriodicConfig", "PeriodicMeasurement", "AxisFit", "targets",
           "travel", "step_moves", "true_path", "fit_error", "save_curve", "load_curve"]

#: one turn of the lead screws (µm of encoder), X and Y
CYCLE_UM = 1000.0
CYCLES, STEPS, HARMONICS = 2, 17, 4
#: the parts of the field that are compared: WINDOWS × WINDOWS, each this share of it
WINDOWS, WINDOW_SIZE = 3, 0.36
#: a step may be at most this share of such a part
MAX_SHIFT = 0.45
#: a match below this quality is not used; a step needs this many good ones
WEAK, MIN_GOOD = 6.0, 3
#: the image may move by this share of a step more or less than its nominal scale says
MAX_SCALE_OFF = 0.35
#: a part that disagrees with the others by more than this (µm) is not used
OUTLIER_UM = 3.0
#: the fit is not put to use when the points scatter about it by more than this (µm)
MAX_SCATTER_UM = 1.5


@dataclass
class PeriodicConfig:
    magnification: float = 100.0
    pixels: int = 1024
    speed: str = "Fast 2"
    save_images: bool = True

    def validate(self, field_um: float) -> None:
        if CYCLES * CYCLE_UM / STEPS > MAX_SHIFT * WINDOW_SIZE * field_um:
            raise ValueError("the field is too small for the steps: choose a lower magnification")


def targets() -> np.ndarray:
    """The stops along an axis (µm from the sample), in +."""
    half = 0.5 * CYCLES * CYCLE_UM
    return np.linspace(-half, half, STEPS + 1)


def travel(approach_um: float) -> tuple:
    """(lowest, highest) µm from the sample that X and Y reach."""
    half = 0.5 * CYCLES * CYCLE_UM
    return -half - float(approach_um), half


# ====================================================================== images
def _filtered(image) -> np.ndarray:
    from ..litho.fieldcal import prefilter

    a = np.asarray(image, float)
    return prefilter(a, 1.2, 0.08 * min(a.shape))


def step_moves(before, after, pixel_um, step_um, stage_move, axis: int) -> np.ndarray:
    """The movement (µm, in the image's nominal scale) along *axis* from one image to the next (both filtered), in each
    part of the field; NaN: no clear match.  *step_um*: the encoders' (dx, dy); *stage_move* M: a stage move M·d brings the
    field point d to the middle."""
    from ..litho.fieldcal import FieldCalError, phase_correlation

    px, py = pixel_um
    m, step = np.asarray(stage_move, float).reshape(2, 2), np.asarray(step_um, float)
    guess = -np.linalg.solve(m, step)  # the image's shift, y up
    ny, nx = before.shape
    h, w = int(WINDOW_SIZE * ny), int(WINDOW_SIZE * nx)
    out = np.full(WINDOWS * WINDOWS, np.nan)
    for k in range(WINDOWS * WINDOWS):
        r = int(round((k // WINDOWS) * (ny - h) / (WINDOWS - 1)))
        c = int(round((k % WINDOWS) * (nx - w) / (WINDOWS - 1)))
        a, b = before[r:r + h, c:c + w], after[r:r + h, c:c + w]
        try:
            dc, dr, q = phase_correlation(a, b, guess=(guess[0] / px, -guess[1] / py), upsample=50, whitening=0.6)
        except (FieldCalError, ValueError):
            continue
        if q >= WEAK:
            moved = -m @ np.array([dc * px, -dr * py])
            if np.abs(moved - step).max() < MAX_SCALE_OFF * np.abs(step).max():
                out[k] = moved[axis]
    return out


def true_path(moves, steps_um) -> tuple:
    """(true − encoder position at each stop, the noise of a step, the steps without a match, the image's scale) from the
    :func:`step_moves` of every step and the encoders' steps: every part of the field by its own scale, what still
    differs by a constant taken out, then added up."""
    e, step = np.array(moves, float), np.asarray(steps_um, float)
    if e.size == 0:
        return np.zeros(1), 0.0, [], 1.0
    k = _median(e / step[:, None], 0)
    k = np.where(k > 0.0, k, 1.0)
    e = e / k - step[:, None]
    s, o = np.zeros(len(e)), np.zeros(e.shape[1])
    for _ in range(10):
        with np.errstate(all="ignore"):
            s = _median(e - o, 1)
            o = _median(e - s[:, None], 0)
        e[np.abs(e - s[:, None] - o) > OUTLIER_UM] = np.nan
    left = e - s[:, None] - o
    good = np.isfinite(left)
    noise = float(np.sqrt(np.mean(left[good] ** 2) / max(1.0, good.sum(1).mean()))) if good.any() else 0.0
    lost = [int(i) for i in np.flatnonzero(good.sum(1) < 1)]
    return np.concatenate([[0.0], np.cumsum(np.nan_to_num(s))]), noise, lost, float(np.median(k))


def _median(a, axis: int) -> np.ndarray:
    import warnings

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # (all NaN)
        return np.nan_to_num(np.nanmedian(a, axis=axis))


# ====================================================================== the fit
@dataclass
class AxisFit:
    """*encoder_um*: the stops; *error_um*: true − encoder there, the line taken out; *waves*: as in
    :class:`~easyebl.microscope.correction.AxisCorrection` (empty: too few points yet); *scatter_um*: 1 σ of the
    points about them."""

    encoder_um: list
    error_um: list
    waves: tuple = ()
    scatter_um: float | None = None
    noise_um: float | None = None  # of one step, from the parts of the field
    scale: float | None = None  # the image's along the axis, against its nominal one

    @property
    def good(self) -> bool:
        return bool(self.waves) and self.scatter_um is not None and self.scatter_um <= MAX_SCATTER_UM


def fit_error(encoder_um, error_um, noise_um: float | None = None) -> AxisFit:
    """The periodic error in *error_um* (true − encoder, a straight line included) at the encoder positions."""
    x, e = np.asarray(encoder_um, float), np.asarray(error_um, float)
    u = (x - x.mean()) / (0.5 * CYCLES * CYCLE_UM)
    line = np.column_stack([np.ones_like(u), u])
    periods = [CYCLE_UM / h for h in range(1, HARMONICS + 1)]
    waves = np.column_stack([f(2 * np.pi * np.fmod(x, CYCLE_UM) / p) for p in periods for f in (np.cos, np.sin)])
    a = np.column_stack([line, waves])
    if len(x) < a.shape[1] + 4:  # too few to fit yet: only the line
        c = np.linalg.lstsq(line, e, rcond=None)[0]
        return AxisFit([float(v) for v in x], [float(v) for v in e - line @ c], noise_um=noise_um)
    c = np.linalg.lstsq(a, e, rcond=None)[0]
    left = e - a @ c
    return AxisFit([float(v) for v in x], [float(v) for v in e - line @ c[:2]],
                   tuple((p, float(c[2 + 2 * k]), float(c[3 + 2 * k])) for k, p in enumerate(periods)),
                   float(np.sqrt(left @ left / (len(x) - a.shape[1]))), noise_um)


# ====================================================================== the measurement
class PeriodicMeasurement:
    """X, then Y, on an :class:`~easyebl.imaging.stage_analysis.AnalysisRig` whose stage shows the encoders as they are
    (no correction).  *on_event(kind, data)*: ``"step"`` {axis, index, n}, ``"image"`` {image, pixel_um}, ``"fit"`` {axis, fit},
    ``"log"`` {text}."""

    def __init__(self, rig: AnalysisRig, cfg: PeriodicConfig, reference, stage_move, folder: str, info: dict | None = None,
                 on_event=None):
        self.rig, self.cfg, self.folder = rig, cfg, folder
        self.reference = np.asarray(reference, float)
        self.m = np.asarray(stage_move, float).reshape(2, 2)
        self.info = dict(info or {})
        self.on_event = on_event or (lambda kind, data: None)
        self.fits: dict = {}
        self._pix = None

    def run(self) -> StageCorrection:
        """Measure both axes; the correction.  :class:`AnalysisError`: none can be had from it."""
        os.makedirs(os.path.join(self.folder, "images") if self.cfg.save_images else self.folder, exist_ok=True)
        why = "not finished"
        try:
            for j in (0, 1):
                self._axis(j)
            why = self._problem()
            if why:
                raise AnalysisError(why)
            return StageCorrection({a: AxisCorrection(f.waves) for a, f in self.fits.items()},
                                   time.strftime("%Y-%m-%d %H:%M"), "Stage periodic error")
        except AnalysisCancelled:
            why = "aborted"
            raise
        except AnalysisError as e:
            why = str(e)
            raise
        except ValueError as e:  # (the correction refuses nonsense)
            why = str(e)
            raise AnalysisError(why) from None
        finally:
            self._write(why)

    def _problem(self) -> str:
        bad = [f"{a} scatters by {f.scatter_um:.1f} µm (1 σ)" for a, f in self.fits.items() if not f.good]
        return "" if not bad else (f"the points do not follow a curve: {' and '.join(bad)}, at most {MAX_SCATTER_UM:g} µm is "
                                   "accepted.  Is the sample full of detail and in focus, and the X/Y approach long enough?")

    def _axis(self, j: int) -> None:
        axis, rig = "XY"[j], self.rig
        enc, moves, before = [], [], None
        v = targets()
        for k, d in enumerate(v):
            self.on_event("step", {"axis": axis, "index": j * len(v) + k, "n": 2 * len(v)})
            to = self.reference.copy()
            to[j] += d
            if k == 0:
                rig.go(*to)  # with the stage's own approach; from there always on in +
            else:
                rig.move(*(float(t) if i == j else None for i, t in enumerate(to)), True)
            for again in (False, True):
                at, image = self._image(f"{axis}{k:02d}")
                if before is None:
                    break
                e = step_moves(before, image, self._pix, at - enc[-1], self.m, j)
                if np.isfinite(e).sum() >= MIN_GOOD:
                    moves.append(e)
                    break
                if again:
                    raise AnalysisError(f"the images at {axis} {enc[-1][j]:.0f} and {at[j]:.0f} µm cannot be compared: too "
                                        "little detail there, out of focus, or the sample did not move as expected")
            enc.append(at)
            before = image
            x = [float(p[j]) for p in enc]
            path, noise, _lost, scale = true_path(moves, np.diff(x))
            self.fits[axis] = fit_error(x, path, noise if moves else None)
            self.fits[axis].scale = scale if moves else None
            self.on_event("fit", {"axis": axis, "fit": self.fits[axis]})
        f = self.fits[axis]
        self.on_event("log", {"text": f"{axis}: the points scatter by {f.scatter_um:.2f} µm about the curve; the image's scale is "
                                      f"{100 * (f.scale - 1):+.1f} %"})

    def _image(self, name: str) -> tuple:
        a = np.asarray(self.rig.read_xy(), float)
        image, pix = self.rig.image()
        at = 0.5 * (a + np.asarray(self.rig.read_xy(), float))
        if self._pix is not None and max(abs(p / q - 1.0) for p, q in zip(pix, self._pix)) > 1e-6:
            raise AnalysisError("the magnification changed during the measurement")
        self._pix = pix
        if self.cfg.save_images:
            self.rig.save_image(os.path.join(self.folder, "images", name), image)
        self.on_event("image", {"image": image, "pixel_um": pix})
        return at, _filtered(image)

    def _write(self, why: str) -> None:
        d = {"problem": why, "time": time.strftime("%Y-%m-%d %H:%M:%S"), "config": asdict(self.cfg),
             "reference": [float(v) for v in self.reference], "info": self.info,
             "axes": {a: asdict(f) for a, f in self.fits.items()}}
        try:
            with open(os.path.join(self.folder, "result.json"), "w", encoding="utf-8") as f:
                json.dump(d, f, indent=1, ensure_ascii=False, default=str)
        except OSError as e:
            self.on_event("log", {"text": f"the result was not written: {e}"})


# ====================================================================== files
KIND = "easyEBL stage periodic error"


def save_curve(path: str, correction: StageCorrection) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(dict(kind=KIND, **correction.to_dict()), f, indent=1, ensure_ascii=False)


def load_curve(path: str) -> StageCorrection:
    """ValueError: the file holds none."""
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        if not isinstance(d, dict) or d.get("kind") != KIND:
            raise ValueError("another kind of file")
        c = StageCorrection.from_dict(d)
    except (ValueError, TypeError, AttributeError) as e:
        raise ValueError(f"not a stage periodic error curve ({e})") from None
    if not c:
        raise ValueError("the curve is empty")
    return c
