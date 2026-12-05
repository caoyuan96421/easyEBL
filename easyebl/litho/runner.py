"""Running an exposure schedule (no Qt): :class:`ScheduleRunner` over a :class:`LithoHardware`.

Per step (on the calling thread; the litho window runs it on a worker thread):

* **Column setting** – recall the beam preset (unless kept as is), take the nominal current; the
  first one also sets the schedule's field size (its magnification – the field follows the global
  field calibration – and the stage Z, Z_cal; the WD only when more than 2 mm from the nominal).
* **Beam calibration** – the stage to the calibration sample (X, Y, Z_cal), zoomed in for the
  user to focus and stigmate by hand (in focus at WD0) – also when a stored calibration is used.  Then, when the run's chips have heights, the beam is
  brought to their WD (the mean of their WD2 / WD2x, ``T``): the focus set to ``T`` and Z moved
  by the WD still missing – Z' = Z_cal + (T − WD0),
  focused by hand (WD'), Z'' = Z' + (T − WD'), … – until the focus found is within the
  tolerance of ``T`` (depth of focus / 4, at least 4 fine-focus steps; else an error after
  ``focus_iterations`` tries).  The grid image is taken there and fitted
  (:mod:`easyebl.litho.beamcal`), shown for Accept / Discard (``review_beam``); the stage goes
  back to Z_cal, the focus stays at ``T``.  Or a stored calibration of the field size (``reuse``).
* **Exposure** – every field of the GDS (the Global Align field first), each:

  1. stage → ``G(c_f)`` (the chip's CCS → SCS map, nominal from the chip origin until a Global
     Align) in X, Y only – Z stays at Z_cal – then the focus to the chip's WD at the field
     centre (WD2, or the plane through WD2x); the read-back ``ŝ`` is what the field is written
     against;
  2. Global Align (its field only): the markers' XCS positions are predicted through the chain
     (:mod:`easyebl.litho.coords`), measured by the hardware (the litho window: zoomed SEM scan,
     the user clicks) twice (1 → 2 → 1 → 2), the passes compared against the alignment
     tolerance (repeat: one more pass, compared with the last / continue / abort), taken back to
     SCS and fitted: the chip's new ``G``
     (kept for all later Exposures of the chip);
  3. Local marker (if the field has one): a shift ``δ_f`` (SCS) for this field;
  4. the pattern (FCS) is checked against the field and written through
     ``xcs = beamcal⁻¹(B·(A_g·fcs + G(c_f) − ŝ + δ_f))``, ``B`` the rotation of the field size's
     field calibration (kept per field size, measured outside a schedule:
     :meth:`ScheduleRunner.field_calibrate`).

A run sets the column to the schedule's field size: its magnification and the stage Z (Z_cal,
1000 × its nominal WD); the WD is kept when it is within :data:`WD_RANGE_MM` of the nominal WD,
else set to it; the Beam calibration step then has the user focus by hand on the calibration
sample.  A run from a step after the
three fixed ones (Column setting, Beam calibration, Measure beam current) skips
them: the column is set the same way, and a beam calibration of the field size must be in force
(the beam current: the last measured one, else the Column setting's).

*Measure beam current*: the stage to the Faraday cup's X / Y (Z stays), one image, the cup's
centre found (:mod:`easyebl.litho.faraday`), the beam parked there and the picoammeter read; the
Exposures after it calculate their dwell from that current (``dwell = dose · step² / I``).
When a run finishes the stage goes to the Faraday cup (X, Y, Z_cal; the focus stays).
While it runs the GUI locks the column (the Lithography window's ``runLock``): only brightness /
contrast, ABC and zoom by beam stay free; focus and stigmation too while a focus by hand is asked.

:class:`SimulatedHardware` has a hidden truth (sample rotation / stretch, the stage → beam
rotation, the beam's scale / shear / third-order distortion, stage errors) and tells where each exposure
really landed.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import math
import threading
import time
from typing import Callable

import numpy as np

from . import dose as dosemod
from .compiler import VectorScanSettings, scan_settings
from .coords import ChipTransform, FieldMap, StageAxes, check_field, fit_chip, stage_rotation
from .fieldcal import (Condition, FieldCalConfig, FieldCalError, FieldCalResult, measure_field_calibration,
                       shift_pattern)
from .height import Z_MATCH_UM
from .schedule import (FIXED_STEPS, field_pattern, BeamCalibrationStep, BeamCurrentStep, ColumnSetting, Exposure, PatternLibrary,
                       Schedule,
                       ScheduleError, assign_markers, calibration_problem, exposure_dose_factors, exposure_fields,
                       field_size_of, find_beamcal, position_problem, step_problem)
from .writer import ExposureParameters

#: the WD a run keeps: within this of the field size's nominal WD (mm; else set to the nominal)
WD_RANGE_MM = 2.0
#: the focus tolerance of the beam calibration's WD search: at least this many FOCUS F steps
FOCUS_TOL_FINE_STEPS = 4
#: … or this (mm) when the fine-focus step is not known
FOCUS_TOL_DEFAULT_MM = 0.002

__all__ = ["LithoHardware", "SimulatedHardware", "ScheduleRunner", "MarkRequest", "RunAborted", "STEP_STATES",
           "params_for_dwell", "params_for_dose", "StageError"]

STEP_STATES = ("pending", "running", "done", "skipped", "failed", "aborted")
_REF_CURRENT_A = 1e-12  # dwell → dose bookkeeping for the writer (any value: the dwell is what counts)


class RunAborted(RuntimeError):
    pass


@dataclass
class MarkRequest:
    """One marker to measure: its CCS position, the nominal stage position (from the chip origin),
    where it is predicted in the scan (XCS) and the zoomed view width; *prompt*: the text shown
    instead of the marker's (e.g. the Faraday cup's centre)."""

    label: str
    ccs: tuple
    nominal_scs: tuple
    predicted_xcs: tuple
    view_um: float
    prompt: str = ""


def params_for_dwell(dwell_s: float, step_um: float, settings=None, rate: float | None = None,
                     min_samples: int = 1) -> ExposureParameters:
    """Exposure parameters giving *dwell_s* per point (areas and lines at *step_um*, dots) × dose factor.
    *rate*: the DAC's sample rate – the dwell rounded to whole samples, the step scaled to keep the dose
    (*step_um* only nominal; see :class:`~easyebl.litho.writer.ExposureParameters`)."""
    i = _REF_CURRENT_A
    p = ExposureParameters(beam_current_a=i, area_dose_uC_cm2=dosemod.area_dose_uC_cm2(dwell_s, step_um, i),
                           line_dose_pC_cm=dosemod.line_dose_pC_cm(dwell_s, step_um, i),
                           dot_dose_fC=dosemod.dot_dose_fC(dwell_s, i), area_step_um=step_um, line_step_um=step_um,
                           sample_rate=rate, min_samples=int(min_samples))
    if settings is not None:
        p.fill_direction, p.serpentine, p.order = settings.fill_direction, settings.serpentine, settings.order
    return p


def params_for_dose(dose_uC_cm2: float, step_um: float, current_a: float, settings=None, rate: float | None = None,
                    min_samples: int = 1) -> ExposureParameters:
    """Exposure parameters of an area dose at the nominal *step_um* and beam current *current_a*: every
    point (areas, lines, dots) gets the area dwell ``dose · step² / I`` × the dose factor – with *rate*
    rounded to whole samples and the step scaled to keep the dose."""
    if not current_a or current_a <= 0:
        raise ScheduleError("the beam current is 0: no dwell")
    return params_for_dwell(dosemod.area_dwell_s(float(dose_uC_cm2), float(step_um), float(current_a)),
                            step_um, settings, rate, min_samples)


class LithoHardware:
    """What the runner needs from the instrument.  Blocking calls (the runner has its own thread)."""

    def output_rate(self) -> float | None:
        """The sample rate the exposure streams at by default: the DAQ's top output rate (None: the
        compiler's default)."""
        return None

    def max_output_rate(self) -> float | None:
        """The DAQ's output limit for the X / Y stream (None: not known)."""
        return None

    def stage_axes(self) -> StageAxes:
        """The stage axes against the beam (Hardware → Configure… → Microscope)."""
        from .coords import S3000_AXES

        return S3000_AXES

    def stage_position(self) -> tuple | None:
        return None

    def stage_z(self) -> float | None:
        return None

    def move_stage(self, x: float, y: float, z: float | None = None) -> None:
        raise NotImplementedError

    def read_stage(self) -> tuple | None:
        """The stage position (X, Y) read fresh from the instrument (after a move)."""
        return self.stage_position()

    def magnification(self) -> float | None:
        return None

    def scan_area(self) -> tuple | None:
        """The SEM imaging scan now: (centre (x, y) XCS µm, width µm, height µm, rotation rad) – a
        reduced or shifted scan is a part of the field (None: not known)."""
        return None

    def working_distance_mm(self) -> float | None:
        """The working distance computed from the focus (None: not known)."""
        return None

    def set_working_distance(self, wd_mm: float) -> None:
        """Set the focus to the working distance *wd_mm* (and wait until it is read back)."""
        raise NotImplementedError

    #: the beam preset this program recalled last (None: not known)
    last_preset = None

    def capture_image(self, width_um: float, px: int, frames: int = 1, speed: str | None = None):
        """An image (px × px, rows run down) of a centred scan *width_um* wide, and its pixel size (µm);
        *speed*: a scan speed preset name (None: the scan's present speed)."""
        raise NotImplementedError

    def read_beam_current(self, x_um: float, y_um: float, settle_s: float, samples: int) -> float:
        """Park the beam (not blanked) at (x, y) µm from the field centre, wait *settle_s*, average
        *samples* picoammeter readings, blank again; the absolute current (A)."""
        raise NotImplementedError

    def set_magnification(self, mag: float) -> float:
        """Set the column magnification; return the new field (µm)."""
        raise NotImplementedError

    def field_um(self) -> float:
        raise NotImplementedError

    def field_at_1x_um(self) -> float:
        raise NotImplementedError

    def preset_names(self) -> list | None:
        return None

    def apply_preset(self, name: str) -> None:
        raise NotImplementedError

    def measure_marks(self, requests: list) -> list | None:
        """Measured XCS position of each marker (µm, scan coordinates), or None to abort."""
        raise NotImplementedError

    def show_cup(self, xy: tuple | None, label: str = "") -> None:
        """Mark the Faraday cup's centre found at *xy* (scan µm) on the SEM image (None: clear the mark)."""

    def ask(self, text: str) -> bool:
        return False

    def prepare_run(self) -> None:
        """At the start of a run: the SEM in RUN mode (not frozen) and on Slow scan 2 (not set back)."""

    def ask_focus(self, text: str) -> bool:
        """Wait while the user focuses and stigmates by hand (*text* says where); True: continue,
        False: abort.  The column (magnification) is set by the runner before and after."""
        return self.ask(text)

    def ask_alignment(self, text: str) -> str:
        """The Global Align passes disagree (*text*): ``"repeat"``, ``"continue"`` (use them anyway)
        or ``"abort"``."""
        return "continue" if self.ask(text + "\n\nContinue anyway? (No aborts.)") else "abort"

    def depth_of_focus_mm(self) -> float | None:
        """The largest defocus (mm of WD) that does not blur the live image now (None: not known)."""
        return None

    def fine_focus_step_mm(self) -> float | None:
        """One FOCUS F count in mm of WD at the present focus (None: not known)."""
        return None

    def auto_focus(self, mode: str = "auto"):
        """Auto focus at the present scan field (:mod:`easyebl.imaging.autotune`; ``mode`` auto /
        fine / coarse).  Returns its :class:`~easyebl.imaging.autotune.AutoTuneResult` (``ok`` False:
        the start values were set again)."""
        raise NotImplementedError

    def auto_stigmate(self):
        """Auto stigmation at the present scan field (see :meth:`auto_focus`)."""
        raise NotImplementedError

    def expose(self, pattern, params: ExposureParameters, transform, settings: VectorScanSettings) -> object:
        """Write *pattern* (FCS) through *transform* (``apply``: FCS → XCS)."""
        raise NotImplementedError

    def abort(self) -> None:
        pass


# ====================================================================== simulated
class _TrueBeam:
    """The simulator's hidden beam: ``bcs = D(L·xcs)``, ``D(q) = q + C(q)`` (*cubic*: the 8 third-order
    coefficients of :class:`~easyebl.litho.beamcal.BeamCalibration`; None: radial *k* only); the
    exact inverse by iteration."""

    def __init__(self, linear=None, k: float = 0.0, cubic=None):
        self.L = np.eye(2) if linear is None else np.asarray(linear, float)
        self.cubic = np.array([float(k)] + [0.0] * 7 if cubic is None else cubic, float)
        self.k = float(self.cubic[0])

    def to_bcs(self, xcs):
        from .beamcal import cubic_displacement

        q = np.atleast_2d(np.asarray(xcs, float)) @ self.L.T
        return q + cubic_displacement(q, self.cubic)

    def to_xcs(self, bcs):
        from .beamcal import cubic_displacement

        b = np.atleast_2d(np.asarray(bcs, float))
        q = b.copy()
        for _ in range(30):
            q = b - cubic_displacement(q, self.cubic)
        return q @ np.linalg.inv(self.L).T


class SimulatedHardware(LithoHardware):
    """Hardware stand-in with a hidden truth.

    * A feature at nominal stage position ``p`` (the chip origin through the stage axes) really sits
      at ``c + M·S·M·(p − c)``: the sample rotated / stretched by *sample_linear* ``S`` (beam frame;
      ``M``: the stage axes) about the *pivot* ``c``.
    * The stage reads back the commanded position (+ *stall_um*); it really stands at the command +
      a random *stage_noise_um* error.
    * With the stage really at ``s`` a sample point at true stage position ``q`` is at
      ``bcs = B·(q − s)`` (*stage_to_beam* ``B``, default ``M``), and the beam reaches ``bcs`` from
      ``xcs`` with ``bcs = D(L·xcs)`` (*beam_linear* ``L``, *beam_k* radial or *beam_cubic* all 8
      third-order terms – what the beam calibration measures).
    * :meth:`capture_image` renders a random texture, or a 1 µm grid (*grid_at*: (centre, radius)
      on the stage) – both seen through the true maps.
    """

    def __init__(self, sample_linear=None, axes: StageAxes | None = None, field_at_1x_um: float = 100_000.0,
                 magnification: float = 1000.0, stage_noise_um: float = 0.0, mark_noise_um: float = 0.0,
                 presets=("default",), seed: int = 0, delay_s: float = 0.0, start=(0.0, 0.0), pivot=(0.0, 0.0),
                 stage_to_beam=None, stall_um=(0.0, 0.0), beam_linear=None, beam_k: float = 0.0, beam_cubic=None,
                 grid_at=None, grid_pitch_um: float = 1.0, grid_rotation_rad: float = 0.01,
                 wd_mm: float | None = 15.0, image_noise: float = 0.05, image_contrast: float = 1.0,
                 start_z: float = 15000.0, cup_at=None, beam_current_a: float = 200e-12):
        from .coords import S3000_AXES

        self.sample = np.eye(2) if sample_linear is None else np.asarray(sample_linear, float)
        self.pivot = np.asarray(pivot, float)
        self.axes = axes or S3000_AXES
        self.B = self.axes.matrix if stage_to_beam is None else np.asarray(stage_to_beam, float)
        self.beam = _TrueBeam(beam_linear, beam_k, beam_cubic)
        self.k = float(field_at_1x_um)
        self.mag = float(magnification)
        self.stage_noise = float(stage_noise_um)
        self.mark_noise = float(mark_noise_um)
        self.stall = np.asarray(stall_um, float)
        self.presets = list(presets) if presets is not None else None
        self.rng = np.random.default_rng(seed)
        self.delay_s = float(delay_s)
        self.stage = np.asarray(start, float)  # where it really is
        self.readback = np.asarray(start, float)  # what it reports
        self.z = float(start_z)
        self.wd = wd_mm
        self.grid_at = grid_at
        self.grid_pitch = float(grid_pitch_um)
        self.grid_rotation = float(grid_rotation_rad)
        self.image_noise = float(image_noise)  # rms noise of the images (texture rms × contrast)
        self.image_contrast = float(image_contrast)
        self.preset = None
        self.last_preset = None
        self.exposures: list = []
        self.measurements: list = []
        self.images = 0
        self.answer = False  # what ask() answers
        self.focus_answer = True  # what ask_focus() answers
        self.refocus_wd = None  # the WD "the user" focuses to in ask_focus (None: unchanged)
        #: (Z µm, WD mm) where the calibration sample is in focus: ask_focus then focuses to
        #: WD + focus_gain · (Z now − Z) / 1000 (the sample farther with a higher Z); None: refocus_wd
        self.focus_model = None
        self.captures = []  # (width µm, px, speed) of every capture_image
        self.focus_gain = 1.0
        self.dof_mm = 0.0002  # depth_of_focus_mm()
        self.fine_step_mm = 0.0005  # fine_focus_step_mm()
        self.alignment_answers: list = []  # what ask_alignment() answers, in turn (then "continue")
        self.scan = None  # what scan_area() reports (None: not known)
        self.calls: list = []
        self._abort = threading.Event()
        self._texture = {}  # field µm -> (tile µm, periodic texture image)
        self._seed = seed
        #: a Faraday cup: ((x, y) stage µm, radius µm) – a dark hole in the images; the beam parked
        #: inside it reads *beam_current_a* (outside: nothing)
        self.cup_at = cup_at
        self.beam_current_a = float(beam_current_a)
        #: (x, y) field µm -> the current there ÷ *beam_current_a* (None: uniform)
        self.current_profile = None
        self.parked: list = []  # (x, y) µm of each read_beam_current

    def stage_axes(self) -> StageAxes:
        return self.axes

    def _noise(self, s: float) -> np.ndarray:
        return self.rng.normal(0.0, s, 2) if s > 0 else np.zeros(2)

    def true_position(self, nominal_scs) -> np.ndarray:
        m = self.axes.matrix
        return (np.atleast_2d(np.asarray(nominal_scs, float)) - self.pivot) @ (m @ self.sample @ m).T + self.pivot

    def bcs_of(self, true_scs, stage=None) -> np.ndarray:
        s = self.stage if stage is None else np.asarray(stage, float)
        return (np.atleast_2d(true_scs) - s) @ self.B.T

    def stage_position(self):
        return (float(self.readback[0]), float(self.readback[1]))

    def stage_z(self):
        return float(self.z)

    def move_stage(self, x, y, z=None):
        self.calls.append(("move", x, y) if z is None else ("move", x, y, z))
        if self.delay_s:
            time.sleep(self.delay_s)
        self.stage = np.array([x, y], float) + self._noise(self.stage_noise)
        self.readback = np.array([x, y], float) + self.stall
        if z is not None:
            self.z = float(z)

    def working_distance_mm(self):
        return self.wd

    def set_working_distance(self, wd_mm):
        self.calls.append(("wd", float(wd_mm)))
        self.wd = float(wd_mm)

    def set_magnification(self, mag):
        from .schedule import MAGNIFICATIONS

        if type(mag) is not int or mag not in MAGNIFICATIONS:  # as strict as the SEM driver
            raise ValueError(f"Magnification {mag!r} is not in the permitted list")
        self.calls.append(("mag", mag))
        self.mag = float(mag)
        return self.field_um()

    def magnification(self):
        return self.mag

    def scan_area(self):
        return self.scan

    def field_um(self):
        return self.k / self.mag

    def field_at_1x_um(self):
        return self.k

    def preset_names(self):
        return self.presets

    def apply_preset(self, name):
        if self.presets is not None and name not in self.presets:
            raise KeyError(f"no beam preset named {name!r}")
        self.calls.append(("preset", name))
        self.preset = self.last_preset = name

    def show_cup(self, xy, label=""):
        self.calls.append(("show_cup", None if xy is None else (round(float(xy[0]), 3), round(float(xy[1]), 3)), label))

    def measure_marks(self, requests):
        out = []
        for r in requests:
            b = self.bcs_of(self.true_position(r.nominal_scs))
            m = self.beam.to_xcs(b)[0] + self._noise(self.mark_noise)
            self.measurements.append((r, m))
            out.append((float(m[0]), float(m[1])))
        return out

    def _grid_here(self) -> bool:
        if self.grid_at is None:
            return False
        (cx, cy), r = self.grid_at
        return bool(np.hypot(self.stage[0] - cx, self.stage[1] - cy) <= r)

    def capture_image(self, width_um: float, px: int, frames: int = 1, speed: str | None = None):
        """The sample seen through the true maps with the stage really where it is (rows run down): a
        random texture fixed to the sample (periodic, 3 fields wide), or the grid (:attr:`grid_at`)."""
        from scipy import ndimage

        self.images += 1
        self.captures.append((float(width_um), int(px), speed))
        n = int(px)
        pix = width_um / n
        u = (np.arange(n) + 0.5) * pix - width_um / 2
        bx, by = np.meshgrid(u, -u)
        xcs = np.column_stack([bx.ravel(), by.ravel()])
        q = self.beam.to_bcs(xcs) @ np.linalg.inv(self.B).T + self.stage
        if self._grid_here():
            c, s = math.cos(self.grid_rotation), math.sin(self.grid_rotation)
            g = (q - np.asarray(self.grid_at[0], float)) @ np.array([[c, s], [-s, c]]).T / self.grid_pitch
            d = np.abs(g - np.round(g)) * self.grid_pitch  # µm to the nearest line, per axis
            w = 0.1  # half line width (µm)
            prof = np.clip(0.5 - (d - w) / pix, 0.0, 1.0)  # anti-aliased line edges
            img = np.maximum(prof[:, 0], prof[:, 1]).reshape(n, n) + self.rng.normal(0.0, 0.05, (n, n))
            return img.astype(np.float32), (pix, pix)
        f = self.field_um()
        if f not in self._texture:
            n_t = 1024
            t = ndimage.gaussian_filter(np.random.default_rng(self._seed + 1).standard_normal((n_t, n_t)), 4.0,
                                        mode="wrap")
            self._texture[f] = (3.0 * f, (t - t.mean()) / t.std())
        tile, tex = self._texture[f]
        k = tex.shape[0] / tile
        img = ndimage.map_coordinates(tex, [-q[:, 1] * k, q[:, 0] * k], order=1, mode="grid-wrap")
        img = self.image_contrast * img.reshape(n, n) + self.rng.normal(0.0, self.image_noise, (n, n))
        if self.cup_at is not None:
            img[self._in_cup(q).reshape(n, n)] = -4.0 * max(self.image_contrast, 0.5)  # the hole: dark
        return img, (pix, pix)

    def _in_cup(self, q) -> np.ndarray:
        (cx, cy), r = self.cup_at
        return np.hypot(q[..., 0] - cx, q[..., 1] - cy) <= r

    def read_beam_current(self, x_um, y_um, settle_s, samples):
        self.parked.append((float(x_um), float(y_um)))
        self.calls.append(("beam_current", float(x_um), float(y_um)))
        if self.cup_at is None:
            return 0.0
        q = self.beam.to_bcs(np.array([[x_um, y_um]], float)) @ np.linalg.inv(self.B).T + self.stage
        if not bool(self._in_cup(q)[0]):
            return 0.0
        f = 1.0 if self.current_profile is None else float(self.current_profile(float(x_um), float(y_um)))
        return self.beam_current_a * f

    def ask(self, text):
        self.calls.append(("ask", text))
        return self.answer

    def prepare_run(self):
        self.calls.append(("prepare",))

    def ask_focus(self, text):
        self.calls.append(("focus", self.mag))
        if self.focus_model is not None:
            z0, wd0 = self.focus_model
            self.wd = float(wd0) + self.focus_gain * (self.z - float(z0)) / 1000.0
        elif self.refocus_wd is not None:
            self.wd = float(self.refocus_wd)
        return self.focus_answer

    def depth_of_focus_mm(self):
        return self.dof_mm

    def fine_focus_step_mm(self):
        return self.fine_step_mm

    def ask_alignment(self, text):
        self.calls.append(("align", text))
        return self.alignment_answers.pop(0) if self.alignment_answers else "continue"

    def expose(self, pattern, params, transform, settings):
        if self._abort.is_set():
            return {"aborted": True}
        if self.delay_s:
            time.sleep(self.delay_s)
        rec = {"pattern": pattern, "transform": transform, "params": params, "settings": settings,
               "field_um": self.field_um(),
               "stage": (float(self.stage[0]), float(self.stage[1])), "aborted": False}
        self.exposures.append(rec)
        return rec

    def placement_error(self, rec, centre_ccs, chip_nominal: ChipTransform) -> float:
        """Max distance (true stage µm) between where an exposure was written and where its FCS really
        is (*centre_ccs*: the field centre, *chip_nominal*: the chip's nominal CCS → SCS map)."""
        pts = np.vstack([np.atleast_2d(e.points) for e in rec["pattern"]])
        xcs = rec["transform"].apply(pts)
        written = self.beam.to_bcs(xcs) @ np.linalg.inv(self.B).T + np.asarray(rec["stage"], float)
        true = self.true_position(chip_nominal.to_scs(pts + np.asarray(centre_ccs, float)))
        return float(np.max(np.hypot(*(written - true).T)))

    def abort(self):
        self._abort.set()


# ====================================================================== runner
class StageError(RuntimeError):
    pass


class ScheduleRunner:
    """Runs a :class:`Schedule` (see module docstring).

    ``on_event(kind, data)`` is called on the runner thread with kinds ``"step"``
    ({index, state, message}), ``"log"`` ({text}), ``"field"`` ({index, k, n, name, state, map}),
    ``"alignment"`` ({chip, transform, index}), ``"calibration_start"`` ({index, n, position,
    condition, field_um}), ``"calibration_image"`` ({k, n, shift, image, reference}),
    ``"calibration"`` ({result}), ``"beamcal_start"`` ({index, position, condition, field_um, pixels}),
    ``"beamcal_image"`` ({image, pixel_um}), ``"beamcal"`` ({result}), ``"focus_request"`` ({index,
    position, magnification}), ``"exposed"`` ({index, report}) and ``"finished"`` ({state, message}).

    ``review(result) -> bool`` / ``review_beam(result) -> bool`` (optional, blocking) decide whether
    a field / beam calibration is used: False discards it (a schedule run stops).  They are also
    called with a refused result (``result.problem`` set): True uses it anyway (an override), False
    fails the step.

    *positions*: {name: :class:`~easyebl.litho.settings.StagePosition`} with the calibration sample
    (copied); *calibration*: the field calibration of the schedule's field size; *field_sizes*:
    [FieldSize] (None: the defaults)."""

    def __init__(self, schedule: Schedule, hardware: LithoHardware, axes: StageAxes | None = None,
                 library: PatternLibrary | None = None, chips: dict | None = None,
                 on_event: Callable | None = None, calibration: FieldCalResult | None = None,
                 positions: dict | None = None, stage_tolerance_um: float = 0.5, review: Callable | None = None,
                 beamcals=None, review_beam: Callable | None = None, field_sizes=None,
                 measured_pa: float | None = None, measured_map=None, current_maps: dict | None = None):
        self.schedule = schedule
        self.hw = hardware
        self.axes = axes or hardware.stage_axes()
        self.library = library or PatternLibrary()
        self.chips = {k: v.copy() for k, v in (chips or {}).items()}
        self.calibration = calibration
        self.positions = {k: replace(v) for k, v in (positions or {}).items()}
        self.tolerance = float(stage_tolerance_um)
        self.review = review
        self.review_beam = review_beam
        self.beamcals = list(beamcals or [])
        self.field_sizes = field_sizes
        self.on_event = on_event or (lambda kind, data: None)
        self.current_pa = None
        #: the beam current measured last (pA; kept by the window between runs): used by a run that
        #: skips the fixed steps when its Measure beam current step is not skipped
        self.measured_pa = measured_pa
        #: the beam current map in force (Map beam current; None: no correction) and the one measured last
        self.current_map = None
        self.measured_map = measured_map
        #: {field size name: CurrentMap} saved (Use saved beam current map)
        self.current_maps = dict(current_maps or {})
        self.field = None
        self.magnification = None
        self.preset = getattr(hardware, "last_preset", None)
        self.states = ["pending"] * len(schedule)
        self.state = "idle"
        self.last_map: FieldMap | None = None
        self._abort = threading.Event()
        self._resume = threading.Event()
        self._resume.set()

    # ---------------------------------------------------------------- state
    def _wd(self) -> float | None:
        try:
            v = self.hw.working_distance_mm()
        except Exception:  # noqa: BLE001
            return None
        return None if v is None else float(v)

    @property
    def field_size(self):
        """The schedule's :class:`~easyebl.litho.settings.FieldSize` (None: not chosen / not known)."""
        return field_size_of(self.schedule.field_size, self.field_sizes)

    def _need_field_size(self):
        fs = self.field_size
        if fs is None:
            raise ScheduleError(f"no field size named {self.schedule.field_size!r}" if self.schedule.field_size
                                else "the schedule has no field size (its first Column setting)")
        return fs

    @property
    def condition(self) -> Condition:
        fs = self.field_size
        return Condition(self.magnification, self.preset, self._wd(), fs.name if fs is not None else None)

    @property
    def cal_position(self):
        """The calibration sample (at Z_cal)."""
        return next((p for p in self.positions.values() if p.role == "calibration"), None)

    @property
    def z_cal(self) -> float | None:
        """The stage Z of the schedule's field size: 1000 × its nominal WD (µm; None: no field size)."""
        fs = self.field_size
        return None if fs is None else 1000.0 * fs.wd_mm

    def _need_calibration_sample(self):
        p = self.cal_position
        w = calibration_problem(p)
        if w:
            raise ScheduleError(w)
        return p

    def z_of(self, p) -> float | None:
        """The stage Z of stage position *p*: Z_cal + ΔZ (None: not known)."""
        zc = self.z_cal
        if p.role == "calibration":
            return zc
        return None if zc is None or p.dz is None else zc + p.dz

    def _position(self, name: str, what: str):
        w = position_problem(name, self.positions, what)
        if w:
            raise ScheduleError(w)
        return self.positions[name]

    def beamcal(self, condition: Condition | None = None):
        return find_beamcal(self.beamcals, condition or self.condition)

    def stage_to_beam(self, condition: Condition | None = None) -> tuple[np.ndarray, bool]:
        """B in use (the rotation of the field size's field calibration with the stage mirror;
        nominal ``M``) and whether a field calibration applies."""
        cond = condition or self.condition
        cal = self.calibration
        if cal is not None and cal.valid_for(cond):
            return stage_rotation(cal.stage_to_beam, self.axes), True
        return self.axes.matrix, False

    def chip_map(self, name: str) -> ChipTransform:
        chip = self.schedule.chip(name)
        if chip is None:
            raise ScheduleError(f"no chip named {name!r}")
        return self.chips.get(name) or chip.nominal(self.axes)

    # ---------------------------------------------------------------- control
    def abort(self) -> None:
        self._abort.set()
        self._resume.set()
        self.hw.abort()

    def pause(self, on: bool = True) -> None:
        """Pause before the next step (the running step finishes)."""
        if on:
            self._resume.clear()
        else:
            self._resume.set()

    @property
    def paused(self) -> bool:
        return not self._resume.is_set()

    def _check(self) -> None:
        self._resume.wait()
        if self._abort.is_set():
            raise RunAborted("aborted")

    def _emit(self, kind: str, **data) -> None:
        try:
            self.on_event(kind, data)
        except Exception:  # noqa: BLE001 - a GUI callback must not stop the run
            pass

    def log(self, text: str) -> None:
        self._emit("log", text=text)

    def _step(self, i: int, state: str, message: str = "") -> None:
        if 0 <= i < len(self.states):
            self.states[i] = state
        self._emit("step", index=i, state=state, message=message)

    # ---------------------------------------------------------------- run
    def run(self, start: int = 0, stop: int | None = None) -> str:
        """Run the steps ``start … stop − 1`` (*stop* None: to the end); returns the final state
        (done / aborted / failed).  A *start* within the fixed steps runs from the first step; one
        after them skips them – the column must then be at the field size's magnification, the
        stage at Z_cal, and a beam calibration of the field size in force."""
        self.state = "running"
        msg = ""
        n_fixed = len(FIXED_STEPS)
        start = 0 if start < n_fixed else start
        end = len(self.schedule) if stop is None else min(int(stop), len(self.schedule))
        steps = list(range(start, end))
        i = start
        try:
            self._need_field_size()
            self._need_calibration_sample()
            self.hw.prepare_run()
            self.log("SEM: RUN mode, Slow scan 2")
            if start:
                self._resume_column()
            for i in steps:
                self._check()
                op = self.schedule[i]
                if not op.enabled and not self.schedule.is_fixed(i):
                    self._step(i, "skipped", "disabled")
                    continue
                self._step(i, "running")
                result = self._execute(i, op)
                self._step(i, "skipped" if result == "skipped" else "done", "" if result == "skipped" else result)
            self.state = "done"
            msg = f"schedule finished ({len(steps)} steps)"
            self._park()
        except RunAborted as e:
            self.state = "aborted"
            msg = str(e) or "aborted"
            if 0 <= i < len(self.states) and self.states[i] == "running":
                self._step(i, "aborted", msg)
        except Exception as e:  # noqa: BLE001 - reported
            self.state = "failed"
            msg = f"step {i + 1}: {type(e).__name__}: {e}"
            if 0 <= i < len(self.states):
                self._step(i, "failed", f"{type(e).__name__}: {e}")
        self.log(msg)
        self._emit("finished", state=self.state, message=msg)
        return self.state

    def _park(self) -> None:
        """After a finished run: the stage to the Faraday cup (X, Y; Z to Z_cal), so the beam rests in
        the cup; the focus stays.  A failure is only logged."""
        p = next((q for q in self.positions.values() if getattr(q, "role", "") == "faraday"), None)
        if p is None or p.x is None or p.y is None or self.z_cal is None:
            self.log("the stage stays: the Faraday cup's position or the field size is not known")
            return
        try:
            self.move_stage(p.x, p.y, self.z_cal)
            self.log(f"stage parked at the Faraday cup {p.name!r}")
        except Exception as e:  # noqa: BLE001 - the run is done
            self.log(f"WARNING the stage could not go to the Faraday cup {p.name!r}: {type(e).__name__}: {e}")

    def _check_z_cal(self) -> None:
        """The stage must be at Z_cal (chip heights are WDs at that Z)."""
        z = self.hw.stage_z()
        zc = self.z_cal
        if z is None or zc is None:
            raise ScheduleError("the stage Z or the field size's Z is not known")
        if abs(z - zc) > max(self.tolerance, Z_MATCH_UM):
            raise ScheduleError(f"the stage is at Z {z:.1f} µm, not at the field size's Z {zc:.1f} µm "
                                "(the chip heights are WDs at that Z)")

    def _set_magnification(self, label: str):
        """The magnification to the schedule's field size's when it differs (e.g. changed while
        focusing by hand); returns the field size."""
        fs = self._need_field_size()
        mag = self.hw.magnification()
        if mag is None or int(round(mag)) != fs.magnification:
            self.field = float(self.hw.set_magnification(fs.magnification))
            self.log(f"{label}: magnification ×{fs.magnification:g} (field size {fs.name})")
        else:
            self.field = float(self.hw.field_um())
        self.magnification = fs.magnification
        return fs

    def _set_column(self, label: str) -> None:
        """The column to the schedule's field size, whichever differs: the magnification, the stage Z
        to the field size's Z (Z_cal; X / Y stay – not limited by the largest Z move) and the WD –
        kept within :data:`WD_RANGE_MM` of the nominal WD, else set to the nominal."""
        fs = self._set_magnification(label)
        zc = self.z_cal
        z = self.hw.stage_z()
        if z is None or abs(z - zc) > max(self.tolerance, Z_MATCH_UM):
            pos = self.hw.read_stage()
            if pos is None:
                raise StageError("the stage position could not be read")
            self.log(f"{label}: stage Z {'?' if z is None else f'{z:.1f}'} → {zc:.1f} µm (field size {fs.name})")
            self.move_stage(pos[0], pos[1], zc, z_limit=False)
        now = self._wd()
        if now is None or abs(now - fs.wd_mm) > WD_RANGE_MM:
            self.hw.set_working_distance(fs.wd_mm)
            self.log(f"{label}: WD {'?' if now is None else f'{now:g}'} → {fs.wd_mm:g} mm (more than "
                     f"{WD_RANGE_MM:g} mm from field size {fs.name}'s nominal WD)")

    def _resume_column(self) -> None:
        """A run after the fixed steps: the column set to the field size (:meth:`_set_column`); a beam
        calibration must be in force."""
        self.magnification = self._need_field_size().magnification  # (for the condition)
        first = self.schedule[0]
        meas = self.schedule[len(FIXED_STEPS) - 1]
        if meas.active:
            if not self.measured_pa:
                raise ScheduleError("no beam current measured yet: run the schedule from the start (or skip "
                                    "Measure beam current and type the current there)")
            self.current_pa = float(self.measured_pa)
            self.log(f"the beam current measured last: {self.current_pa:.4g} pA")
            if meas.map_current and self.measured_map is not None:
                self.current_map = self.measured_map
                self.log(f"the beam current map measured last: {self.current_map.describe()}")
        else:
            self.current_pa = float(meas.current_pa) if meas.current_pa > 0 else None
        if self.current_map is None and meas.use_saved_map and not (meas.active and meas.map_current):
            self._use_saved_map("the fixed steps skipped")
        if first.preset:
            self.preset = first.preset
        cond = self.condition
        bc = self.beamcal(cond)
        if bc is None:
            raise ScheduleError(f"no beam calibration for {cond.describe()}: run the schedule from the start")
        self._set_column("the fixed steps skipped")
        self._check_z_cal()
        self.log(f"the fixed steps are skipped: the column set to {cond.describe()}, calibrated")

    def _execute(self, i: int, op) -> str:
        if isinstance(op, ColumnSetting):
            return self._column(i, op)
        if isinstance(op, BeamCalibrationStep):
            return self._beam_calibrate(i, op)
        if isinstance(op, BeamCurrentStep):
            return self._beam_current(i, op)
        if isinstance(op, Exposure):
            return self._exposure(i, op)
        raise TypeError(f"unknown operation {type(op).__name__}")

    def _column(self, i: int, op: ColumnSetting) -> str:
        if op.preset:
            self.hw.apply_preset(op.preset)
            self.preset = op.preset
        if op.preset or i == 0:  # another beam: its current is not known
            self.current_pa = None
            self.current_map = None
        if i == 0:
            fs = self._need_field_size()
            self._set_column("step 1")  # the focus by hand follows on the calibration sample (Beam calibration)
            zc = self.z_cal
            wd = self._wd()
            self.log(f"step 1: field size {fs.name} (×{fs.magnification:g}), Z {zc:g} µm"
                     + ("" if wd is None else f", WD {wd:g} mm"))
            return (f"field {fs.name}, ×{fs.magnification:g} ({self.field:.4g} µm), beam {op.preset or 'kept as is'}, "
                    f"Z {zc:g} µm" + ("" if wd is None else f", WD {wd:g} mm"))
        cond = self.condition
        if self.beamcal(cond) is None:
            self.log(f"step {i + 1}: no beam calibration for {cond.describe()} (an Exposure needs one)")
        return f"beam {op.preset or 'kept as is'}"

    def _beam_current(self, i: int, op: BeamCurrentStep) -> str:
        """Measure beam current (see the module docstring); *skip*: the typed current."""
        from ..hal.picoammeter import format_current

        self.current_map = None  # a new current: the map (if any) is measured again, or the saved one used
        if op.skip:
            self.current_pa = float(op.current_pa) if op.current_pa > 0 else None
            self.log(f"step {i + 1}: beam current not measured: {op.current_pa:g} pA typed")
            if op.use_saved_map:
                self._use_saved_map(f"step {i + 1}")
            return "skipped"
        p = next((q for q in self.positions.values() if q.role == "faraday"), None)
        if p is None:
            raise ScheduleError("the Faraday cup's position is not recorded (Stage positions)")
        self._set_magnification(f"step {i + 1}")  # the Beam calibration may have been skipped (reused)
        self.log(f"step {i + 1}: stage → Faraday cup ({p.x:.1f}, {p.y:.1f}) µm (Z stays)")
        self.move_stage(p.x, p.y)
        self._check()
        width = float(op.view_um) if op.view_um else float(self.hw.field_um())
        self.log(f"step {i + 1}: imaging {width:.4g} µm" + ("" if op.view_um else " (the full field)"))
        cx, cy = self._find_cup(i, width, int(op.pixels), (float(p.x), float(p.y)), (0.0, 0.0), "")
        self._check()
        self.log(f"step {i + 1}: cup centre at ({cx:+.2f}, {cy:+.2f}) µm in the field: beam parked, reading")
        self.hw.show_cup((cx, cy), "Faraday cup")
        a = float(self.hw.read_beam_current(cx, cy, float(op.settle_s), int(op.samples)))
        self.hw.show_cup(None)
        if not a > 0:
            raise ScheduleError("the picoammeter reads no beam current in the Faraday cup")
        self.current_pa = a * 1e12
        self.measured_pa = self.current_pa
        self._emit("beam_current", index=i, current_pa=self.current_pa, centre_um=(cx, cy))
        text = f"{format_current(a)} (cup centre {cx:+.2f}, {cy:+.2f} µm)"
        if op.map_current:
            m = self._map_current(i, op, (float(p.x), float(p.y)), (cx, cy), a)
            text += f"; {m.describe()}"
        elif op.use_saved_map:
            text += f"; saved {self._use_saved_map(f'step {i + 1}').describe()}"
        return text

    def _use_saved_map(self, label: str):
        """The beam current map saved for the schedule's field size corrects the following Exposures."""
        fs = self.schedule.field_size
        m = self.current_maps.get(fs) if fs else None
        if m is None:
            raise ScheduleError(f"no beam current map saved for field size {fs or '?'}: map it once (Measure beam "
                                "current → Map beam current)")
        self.current_map = m
        self.log(f"{label}: the beam current map saved for field size {fs}" + (f" ({m.measured})" if m.measured else "")
                 + f": {m.describe()}")
        return m

    def _find_cup(self, i: int, width: float, pixels: int, cup: tuple, predicted: tuple, where: str) -> tuple:
        """(x, y) µm of the Faraday cup's centre in an image *width* wide (the cup's stage position *cup*,
        expected at *predicted* in the scan): found automatically, else clicked by the user (Esc aborts
        the run)."""
        from .faraday import FaradayCupError, find_cup_centre

        image, pix = self.hw.capture_image(width, int(pixels))
        self._emit("beam_current_image", index=i, image=image, pixel_um=pix)
        try:
            return find_cup_centre(image, pix)
        except FaradayCupError as e:  # not found automatically: the user clicks the cup's centre
            self.log(f"step {i + 1}: the Faraday cup{where} was not found automatically ({e}): click its centre in "
                     "the SEM window")
            req = MarkRequest(f"step {i + 1} Faraday cup{where}", (0.0, 0.0), cup, predicted, width,
                              prompt=f"Step {i + 1}: the Faraday cup{where} was not found automatically – click the "
                                     "centre of its hole")
            got = self.hw.measure_marks([req])
            if not got:
                raise RunAborted("Faraday cup centre not clicked") from e
            cx, cy = (float(v) for v in got[0])
            self.log(f"step {i + 1}: cup centre clicked at ({cx:+.2f}, {cy:+.2f}) µm in the field")
            return cx, cy

    def _map_current(self, i: int, op: BeamCurrentStep, stage0: tuple, centre: tuple, a0: float):
        """Map beam current: the stage moves the cup to an nx × ny grid of the field (through the stage →
        beam map), a full-field image finds it at each (else a click), the current is read there; the
        map (against the centre reading *a0*) corrects the following Exposures' dwell."""
        from ..hal.picoammeter import format_current
        from .currentmap import CurrentMap

        field = float(self.hw.field_um())
        b, _ = self.stage_to_beam()
        binv = np.linalg.inv(b)
        nx, ny = op.map_n
        half = 0.5 * op.map_extent * field
        xs = np.linspace(-half, half, nx)
        ys = np.linspace(half, -half, ny)  # the top row first
        pts, ratios, rows = [list(centre)], [1.0], []
        self.log(f"step {i + 1}: mapping the beam current: {nx} × {ny} points over {100 * op.map_extent:g} % of the "
                 f"{field:.4g} µm field")
        k = 0
        for gy in ys:
            row = []
            for gx in xs:
                k += 1
                self._check()
                t = np.array([gx, gy])
                st = np.asarray(stage0, float) + binv @ (np.asarray(centre, float) - t)  # the cup at t
                self.move_stage(float(st[0]), float(st[1]))
                cx, cy = self._find_cup(i, field, op.map_pixels, stage0, (float(gx), float(gy)),
                                        f" (map point {k}/{nx * ny})")
                self._check()
                self.hw.show_cup((cx, cy), f"map {k}/{nx * ny}")
                a = float(self.hw.read_beam_current(cx, cy, float(op.settle_s), int(op.samples)))
                self.hw.show_cup(None)
                if not a > 0:
                    raise ScheduleError(f"map point {k}: the picoammeter reads no beam current in the Faraday cup at "
                                        f"({cx:+.1f}, {cy:+.1f}) µm")
                pts.append([cx, cy])
                ratios.append(a / a0)
                row.append(f"{100 * (a / a0 - 1):+6.1f} %")
                self.log(f"step {i + 1}: map point {k}/{nx * ny} at ({cx:+.1f}, {cy:+.1f}) µm: {format_current(a)} "
                         f"({100 * (a / a0 - 1):+.2f} %)")
            rows.append(" ".join(row))
        from datetime import datetime

        m = CurrentMap(np.array(pts), np.array(ratios), a0 * 1e12, field, datetime.now().isoformat(timespec="seconds"))
        self.current_map = m
        self.measured_map = m
        self.log(f"step {i + 1}: beam current map against the centre ({format_current(a0)}), rows top to bottom:\n  "
                 + "\n  ".join(rows))
        self._emit("beam_current_map", index=i, current_map=m)
        self.move_stage(*stage0)  # back to the cup at the centre
        return m

    def _beam_calibrate(self, i: int, op: BeamCalibrationStep) -> str:
        from .beamcal import BeamCalError, measure_beam_calibration

        cfg = op.config
        p = self._need_calibration_sample()
        x, y, zc = p.x, p.y, self.z_cal
        self.move_stage(x, y, zc)
        found = self._manual_focus(i, cfg)  # always: also when a stored calibration is used
        cond = self.condition
        if op.reuse:
            bc = self.beamcal(cond)
            if bc is not None:
                self.log(f"step {i + 1}: the stored beam calibration for {cond.describe()}: {bc.describe()}")
                return f"stored: {bc.describe()}"
        target = self.target_wd()
        z = zc
        if target is not None:
            z = self._focus_at_target(i, cfg, p, target, found)
        cond = self.condition
        field = float(self.hw.field_um())
        self._emit("beamcal_start", index=i, position=(x, y, z), condition=cond, field_um=field,
                   pixels=int(cfg.pixels))

        def on_image(image, pixel_um):
            self._emit("beamcal_image", image=image, pixel_um=pixel_um)

        try:
            res = measure_beam_calibration(self.hw, cfg, cond, self.log, self._check, on_image=on_image)
        except BeamCalError as e:
            if e.result is None or self.review_beam is None:
                raise
            e.result.problem = str(e)
            e.result.position = (x, y, z)
            if not self.review_beam(e.result):
                raise
            res = e.result
            self.log(f"step {i + 1}: WARNING the refused beam calibration is used (override): {e}")
        else:
            res.position = (x, y, z)
            if self.review_beam is not None and not self.review_beam(res):
                raise RunAborted("beam calibration discarded")
        self.beamcals = [b for b in self.beamcals if not b.condition.matches(cond, preset=False)] + [res]
        self._emit("beamcal", result=res)
        if target is not None:
            self._check()
            if abs(z - zc) > 1e-6:
                self.move_stage(x, y, zc)
            self.hw.set_working_distance(round(target, 4))
            self.log(f"step {i + 1}: stage back at Z_cal {zc:.1f} µm, the focus at the chips' WD {target:.4f} mm")
        return res.describe() + (f" (at WD {target:.4f} mm)" if target is not None else "")

    def target_wd(self) -> float | None:
        """The WD the beam is calibrated at: the mean of the heights (WD2, or the mean of WD2x) of
        the chips the schedule exposes (its enabled Exposures – also when only the calibration
        steps run; heights recorded at Z_cal).  None: none of them has a height – the calibration
        stays at the focus found on the grid."""
        names = []
        for op in self.schedule:
            if isinstance(op, Exposure) and op.enabled and op.chip not in names:
                names.append(op.chip)
        wds = []
        for n in names:
            chip = self.schedule.chip(n)
            if chip is None or chip.height.mode == "none" or chip.height.problem():
                continue
            w = chip.height.wds()
            if w:
                wds.append(float(np.mean(w)))
        return float(np.mean(wds)) if wds else None

    def focus_tolerance_mm(self) -> float:
        """How close the focus found must be to the target WD: a quarter of the depth of focus, at
        least FOCUS_TOL_FINE_STEPS fine-focus steps (a hand focus is not finer)."""
        dof = fine = None
        try:
            dof = self.hw.depth_of_focus_mm()
        except Exception:  # noqa: BLE001
            pass
        try:
            fine = self.hw.fine_focus_step_mm()
        except Exception:  # noqa: BLE001
            pass
        lo = FOCUS_TOL_FINE_STEPS * float(fine) if fine else FOCUS_TOL_DEFAULT_MM
        return max(lo, float(dof) / 4.0 if dof else 0.0)

    def _focus_at_target(self, i: int, cfg, p, target: float, found: float) -> float:
        """Bring the focus on the calibration sample to *target* (mm) from *found* (focused at Z_cal):
        the focus set to it, Z moved by the WD still missing, focused by hand – until the focus found
        is within :meth:`focus_tolerance_mm` of it.  Returns the stage Z there (µm)."""
        zc = self.z_cal
        tol = self.focus_tolerance_mm()
        if abs(target - found) < tol:
            self.log(f"step {i + 1}: the grid in focus at WD {found:.4f} mm, within {tol * 1e3:.2f} µm of the "
                     f"chips' WD {target:.4f} mm: calibrated at Z_cal")
            return zc
        n = max(1, int(getattr(cfg, "focus_iterations", 6)))
        z = zc + (target - found) * 1000.0
        self.log(f"step {i + 1}: the chips' WD {target:.4f} mm (the grid in focus at {found:.4f} mm): Z moves to bring the "
                 f"calibration sample into focus there (tolerance {tol * 1e3:.2f} µm)")
        for k in range(1, n + 1):
            self._check()
            self.move_stage(p.x, p.y, z)
            self.hw.set_working_distance(round(target, 4))
            found = self._ask_focus(i, cfg, f"Step {i + 1}: focus and stigmate on the calibration grid again "
                                            f"({p.name}, Z {z:.1f} µm, try {k} of {n}) – the focus is at the chips' "
                                            f"WD {target:.4f} mm and should be close – then Continue.\n\nDo not "
                                            "move the stage Z.", z)
            err = target - found
            self.log(f"step {i + 1}: try {k}: Z {z:.1f} µm, in focus at WD {found:.4f} mm "
                     f"({err * 1e3:+.2f} µm from {target:.4f} mm)")
            if abs(err) < tol:
                self.log(f"step {i + 1}: in focus at WD {found:.4f} mm with Z {z:.1f} µm "
                         f"(Z_cal {zc:+.1f} → {z - zc:+.1f} µm)")
                return z
            z += err * 1000.0
        raise ScheduleError(f"the focus did not reach the chips' WD {target:.4f} mm within {n} tries (last "
                            f"{found:.4f} mm, tolerance {tol * 1e3:.2f} µm): check the stage Z")

    def _ask_focus(self, i: int, cfg, text: str, z_expected: float) -> float:
        """Zoom in (*cfg.focus_magnification*), wait while the user focuses and stigmates by hand,
        back to the step's magnification; returns the WD in focus.  The stage Z must still be
        *z_expected*."""
        mag = int(cfg.focus_magnification)
        back = self.magnification
        self._emit("focus_request", index=i, position=self.cal_position.name, magnification=mag)
        self.hw.set_magnification(mag)
        try:
            ok = self.hw.ask_focus(text)
        finally:
            if back is not None:
                self.field = float(self.hw.set_magnification(back))
        if not ok:
            raise RunAborted("focus cancelled")
        self._check()
        zr = self.hw.stage_z()
        if zr is None or abs(zr - z_expected) > max(self.tolerance, Z_MATCH_UM):
            raise ScheduleError(f"the stage Z changed during the focus ({zr} µm, not {z_expected:.1f} µm)")
        wd = self._wd()
        if wd is None:
            raise ScheduleError("the working distance cannot be read after the focus")
        wd = round(wd, 4)
        if not 4.0 <= wd <= 60.0:
            raise ScheduleError(f"the WD after the focus ({wd:g} mm) is outside 4–60 mm")
        return wd

    def _manual_focus(self, i: int, cfg) -> float:
        """Zoom in on the calibration sample at Z_cal and wait while the user focuses and stigmates
        by hand; returns the WD in focus."""
        p = self.cal_position
        self._check_z_cal()
        self.log(f"step {i + 1}: ×{int(cfg.focus_magnification):g} on {p.name!r}: focus and stigmate by hand")
        wd = self._ask_focus(i, cfg, f"Step {i + 1}: focus and stigmate on the calibration grid ({p.name}, "
                                     f"×{int(cfg.focus_magnification):,}) – then Continue.\n\nDo not move the "
                                     "stage Z: the chip heights are WDs at this Z.", self.z_cal)
        self.log(f"step {i + 1}: the grid in focus at WD {wd:g} mm")
        return wd

    # ---------------------------------------------------------------- field calibration (standalone)
    def field_calibrate(self, config: FieldCalConfig) -> FieldCalResult:
        """The field calibration of the schedule's field size (outside a run): the column set to it
        (:meth:`_set_column`), at the stage position of *config* (Z_cal + ΔZ; the focus stays).
        Returns the result (also :attr:`calibration`, ``"calibration"`` event)."""
        self._need_field_size()
        self._need_calibration_sample()
        p = self._position(config.position, "field calibration")
        self._set_column("field calibration")
        self.move_stage(p.x, p.y, self.z_of(p))
        cond = self.condition
        bc = self.beamcal(cond)
        if bc is None:
            self.log(f"field calibration: no beam calibration for {cond.describe()} – measured with the nominal beam")
        n = len(shift_pattern(config.pattern, 1.0))
        self._emit("calibration_start", index=-1, n=n, position=(p.x, p.y), condition=cond, field_um=self.field)

        def on_image(k, n, shift, image, reference):
            self._emit("calibration_image", k=k, n=n, shift=shift, image=image, reference=reference)

        try:
            res = measure_field_calibration(self.hw, config, (p.x, p.y), cond, self.log, self._check,
                                            self.axes, on_image=on_image, beamcal=bc)
        except FieldCalError as e:
            if e.result is None or self.review is None or not self.review(e.result):
                raise
            res = e.result
            self.log(f"field calibration: WARNING the refused field calibration is used (override): {e}")
        else:
            if self.review is not None and not self.review(res):
                raise RunAborted("field calibration discarded")
        self.calibration = res
        self._emit("calibration", result=res)
        return res

    def run_field_calibration(self, config: FieldCalConfig) -> str:
        """:meth:`field_calibrate` with the run bookkeeping (``"finished"``); returns done / aborted / failed."""
        self.state = "running"
        try:
            res = self.field_calibrate(config)
            self.state, msg = "done", f"field calibration: {res.describe(self.axes)}"
        except RunAborted as e:
            self.state, msg = "aborted", str(e) or "aborted"
        except Exception as e:  # noqa: BLE001 - reported
            self.state, msg = "failed", f"field calibration: {type(e).__name__}: {e}"
        self.log(msg)
        self._emit("finished", state=self.state, message=msg)
        return self.state

    # ---------------------------------------------------------------- exposure
    def _measure(self, i: int, op: Exposure, marks: list, g: ChipTransform, nominal: ChipTransform,
                 stage: np.ndarray, b: np.ndarray, bc, kind: str) -> np.ndarray:
        """Predict and measure markers [(name, ccs)] → their measured SCS positions (N, 2)."""
        ccs = np.array([m for _, m in marks], float).reshape(-1, 2)
        fm = FieldMap(b, b @ (-stage), bc)  # SCS → XCS with the stage at its read-back: bcs = B·(p − ŝ)
        pred_scs = g.to_scs(ccs)
        pred = np.atleast_2d(fm.apply(pred_scs))
        nom = np.atleast_2d(nominal.to_scs(ccs))
        reqs = [MarkRequest(f"step {i + 1} {name}", tuple(map(float, c)), tuple(map(float, s)),
                            (float(p[0]), float(p[1])), op.view_um)
                for (name, _), c, s, p in zip(marks, ccs, nom, pred)]
        got = self.hw.measure_marks(reqs)
        if got is None:
            raise RunAborted(f"{kind} cancelled")
        self._check()
        got = np.asarray(got, float).reshape(len(marks), 2)
        bcs = np.atleast_2d(fm.xcs_to_bcs(got))
        scs = stage + bcs @ np.linalg.inv(b).T
        dev = ", ".join(f"({d[0]:+.2f}, {d[1]:+.2f})" for d in scs - pred_scs)
        self.log(f"step {i + 1}: {kind} – markers off the prediction by {dev} µm (stage)")
        return scs

    def _global_align(self, i: int, op: Exposure, g: ChipTransform, nominal: ChipTransform, stage, b, bc):
        """Global Align, confirmed: every marker measured, then all again (1 → 2 → 1 → 2), each
        pass predicted from the one before.  The last two passes must agree within the Exposure's
        alignment tolerance, else ``ask_alignment``: repeat (one more pass, predicted from the last,
        compared with it – nothing starts over) / continue (an override) / abort.  Returns the chip
        map fitted to the mean of the last two passes."""
        ccs = np.asarray(op.global_markers, float)
        marks = [(f"global marker {j + 1}", m) for j, m in enumerate(op.global_markers)]
        tol = float(op.align_tolerance_um)
        prev = self._measure(i, op, marks, g, nominal, stage, b, bc, "Global Align")
        n_pass = 1
        while True:
            g_prev, _ = fit_chip(ccs, prev, self.axes)
            n_pass += 1
            cur = self._measure(i, op, [(f"{n} (pass {n_pass})", m) for n, m in marks], g_prev, nominal, stage, b,
                                bc, "Global Align, confirmation" if n_pass == 2 else f"Global Align, pass {n_pass}")
            dev = np.hypot(*(cur - prev).T)
            worst = float(np.max(dev))
            mean = 0.5 * (prev + cur)
            if worst <= tol:
                self.log(f"step {i + 1}: Global Align confirmed: passes {n_pass - 1} and {n_pass} agree within "
                         f"{worst:.3f} µm (tolerance {tol:g} µm)")
                break
            text = (f"Step {i + 1}: Global Align passes {n_pass - 1} and {n_pass} differ by up to {worst:.3f} µm "
                    "(marker " + ", ".join(f"{j + 1}: {d:.3f}" for j, d in enumerate(dev))
                    + f" µm), more than the tolerance {tol:g} µm.")
            self.log(f"step {i + 1}: WARNING {text.split(': ', 1)[1]}")
            text += f"\n\nRepeat: one more pass, compared with pass {n_pass} (nothing starts over)."
            ans = self.hw.ask_alignment(text)
            if ans == "repeat":
                self.log(f"step {i + 1}: Global Align: pass {n_pass + 1}, compared with pass {n_pass}")
                prev = cur
                continue
            if ans == "continue":
                self.log(f"step {i + 1}: WARNING Global Align not confirmed, continued anyway (override)")
                break
            raise RunAborted("Global Align not confirmed")
        g, _ = fit_chip(ccs, mean, self.axes)
        return g

    def _exposure(self, i: int, op: Exposure) -> str:
        chip = self.schedule.chip(op.chip)
        if chip is None:
            raise ScheduleError(f"no chip named {op.chip!r}")
        nominal = chip.nominal(self.axes)
        g = self.chip_map(chip.name)
        flds = exposure_fields(op, self.library)
        if not flds:
            raise ScheduleError("the Exposure has no fields")
        field_um = self.field if self.field is not None else float(self.hw.field_um())
        asg = assign_markers(flds, op, field_um)
        flds = asg.fields
        for w in asg.warnings:
            self.log(f"step {i + 1}: WARNING {w}")
        if asg.errors:
            raise ScheduleError("; ".join(asg.errors))
        if op.global_align and asg.global_field is None:
            raise ScheduleError("the Global Align markers are not inside one field")
        if asg.field0:
            self.log(f"step {i + 1}: the Global Align markers are in no field: {flds[asg.global_field].name} at CCS "
                     f"({flds[asg.global_field].centre_ccs[0]:.2f}, {flds[asg.global_field].centre_ccs[1]:.2f}) µm")
        w = chip.height.problem()
        if w:
            raise ScheduleError(f"chip {chip.name}: {w}")
        if chip.height.mode == "none":
            self.log(f"step {i + 1}: chip {chip.name} has no height: the focus is kept")
        self._check_z_cal()
        cond = self.condition
        b, calibrated = self.stage_to_beam(cond)
        bc = self.beamcal(cond)
        if not calibrated:
            raise ScheduleError(f"no field calibration for {cond.describe()}: measure it (Calibration → Field "
                                "calibration…) or type its rotation (Field sizes…)")
        if bc is None:
            raise ScheduleError(f"no beam calibration for {cond.describe()}: add a Beam calibration step or type it "
                                "(Field sizes…)")
        try:
            settings = scan_settings(self.schedule.vector_settings, self.hw.output_rate(), self.hw.max_output_rate())
        except ValueError as e:
            raise ScheduleError(str(e)) from e
        if op.alignment_only:
            params = None  # nothing is written
        else:
            if not self.current_pa or self.current_pa <= 0:
                raise ScheduleError("no beam current: measure it (Measure beam current) or type it in a skipped "
                                    "Measure beam current step")
            params = params_for_dose(op.dose_uC_cm2, op.step_nm * 1e-3, self.current_pa * 1e-12,
                                     self.schedule.settings, settings.rate, settings.min_point_samples)
            step, dw, ns = params.area_point()
            self.log(f"step {i + 1}: {op.dose_uC_cm2:g} µC/cm² at {self.current_pa:.4g} pA: dwell "
                     f"{dw * 1e6:.4g} µs/point ({ns} samples at {settings.rate / 1e6:.4g} MS/s), point step "
                     f"{step * 1e3:.4g} nm (nominal {op.step_nm:g} nm)")
            w = step_problem(op.dose_uC_cm2, op.step_nm, self.current_pa, settings.rate,
                             settings.min_point_samples, exposure_dose_factors(op, self.library, flds))
            if w:
                self.log(f"step {i + 1}: WARNING " + w)
            if self.current_map is not None:
                params.current_map = self.current_map
                lo, hi = self.current_map.spread()
                self.log(f"step {i + 1}: the dwell corrected point by point by the beam current map (current "
                         f"{100 * lo:+.1f} … {100 * hi:+.1f} % of the centre's; whole samples, the point step kept)")
            self.log(f"step {i + 1}: streaming at {settings.rate / 1e6:.4g} MS/s ({1e6 / settings.rate:.3g} µs / sample)")
        n, written, skipped = len(asg.order), 0, 0
        for k_i, k in enumerate(asg.order):
            self._check()
            f = flds[k]
            self._emit("field", index=i, k=k_i, n=n, name=f.name, field=k, state="running", map=None)
            target = g.to_scs(np.asarray(f.centre_ccs, float))
            wd = chip.wd_at(f.centre_ccs)
            self.log(f"step {i + 1}: field {f.name} ({k_i + 1}/{n}): stage → ({target[0]:.2f}, {target[1]:.2f}) µm"
                     + (f", WD {wd:.4f} mm" if wd is not None else ""))
            stage = np.asarray(self.move_stage(float(target[0]), float(target[1])), float)
            if wd is not None:
                if not 4.0 <= wd <= 60.0:
                    raise ScheduleError(f"field {f.name}: WD {wd:.3f} mm is outside 4–60 mm (the height map?)")
                self.hw.set_working_distance(round(wd, 4))
            if op.global_align and k == asg.global_field:
                g = self._global_align(i, op, g, nominal, stage, b, bc)
                g.step = i
                self.chips[chip.name] = g
                if g.rms_um is not None:
                    self.log(f"step {i + 1}: Global Align residuals rms {g.rms_um:.3f} µm")
                self.log(f"step {i + 1}: chip {chip.name}: {g.describe(self.axes)}")
                self._emit("alignment", chip=chip.name, transform=g.copy(), index=i)
            delta = np.zeros(2)
            if k in asg.local:
                m = asg.local[k]
                scs = self._measure(i, op, [("local marker", m)], g, nominal, stage, b, bc, "Local marker")
                delta = scs[0] - g.to_scs(np.asarray(m, float))
            fm = FieldMap.make(g, f.centre_ccs, stage, b, delta, bc)
            self.last_map = fm
            if op.alignment_only or not f.path:  # nothing to write (alignment only, Field 0)
                self._emit("field", index=i, k=k_i, n=n, name=f.name, field=k, state="done", map=fm.copy(),
                           written=False)
                continue
            r = self._write(i, op, f, fm, field_um, params, settings)
            written += r == "done"
            skipped += r == "skipped"
            self._emit("field", index=i, k=k_i, n=n, name=f.name, field=k, state=r, map=fm.copy(), written=True)
        if op.alignment_only:
            return f"aligned (chip {chip.name})"
        return f"{written} of {n} field(s) exposed" + (f", {skipped} skipped" if skipped else "")

    def _write(self, i: int, op: Exposure, f, fm: FieldMap, field_um: float, params, settings) -> str:
        pat = field_pattern(f, op, self.library, fm, field_um)
        fc = check_field(pat, fm, field_um)
        if not fc.ok:
            msg = f"step {i + 1}, field {f.name}: {fc.message()}"
            self.log("WARNING " + msg)
            policy = self.schedule.settings.on_out_of_field
            if policy == "abort":
                raise RunAborted("pattern outside the field of view")
            if policy == "ask" and not self.hw.ask(msg + "\n\nSkip this field and continue? (No aborts the schedule.)"):
                raise RunAborted("pattern outside the field of view")
            return "skipped"
        self._check()
        rep = self.hw.expose(pat, params, fm, settings)
        self._emit("exposed", index=i, report=rep)
        if (isinstance(rep, dict) and rep.get("aborted")) or getattr(rep, "aborted", False):
            raise RunAborted("exposure aborted")
        return "done"

    def move_stage(self, x: float, y: float, z: float | None = None, z_limit: bool = True) -> tuple:
        """Move and check the read-back position against the target (``StageError`` when off by
        more than the tolerance); returns the read-back (x, y).  *z* None: Z stays.  A Z move
        larger than the schedule's ``max_z_change_um`` is refused (``StageError``) before anything
        moves (*z_limit* False: not – the column set to the field size's Z)."""
        if z is None:
            self.hw.move_stage(float(x), float(y))
        else:
            z = float(z)
            if z < 0:
                raise StageError(f"stage Z {z:.1f} µm is below 0 (ΔZ or Z_cal wrong?)")
            z0 = self.hw.stage_z()
            if z0 is None:
                raise StageError("the stage Z is not known")
            limit = float(self.schedule.settings.max_z_change_um)
            if z_limit and abs(z - z0) > limit:
                raise StageError(f"Z would move by {z - z0:+.1f} µm (from {z0:.1f} to {z:.1f}), more than the "
                                 f"schedule allows ({limit:g} µm): check ΔZ and Z_cal")
            self.hw.move_stage(float(x), float(y), z)
            zr = self.hw.stage_z()
            if zr is None or abs(zr - z) > max(self.tolerance, 1.0):
                raise StageError(f"the stage Z reads {zr} µm after the move, not {z:.1f}")
        pos = self.hw.read_stage()
        if pos is None:
            raise StageError("the stage position could not be read back after the move")
        err = math.hypot(pos[0] - x, pos[1] - y)
        if err > self.tolerance:
            raise StageError(f"the stage is at ({pos[0]:.2f}, {pos[1]:.2f}) µm, {err:.2f} µm from the target "
                             f"({x:.2f}, {y:.2f}) (tolerance {self.tolerance:g} µm)")
        return pos
