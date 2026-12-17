"""Running an exposure schedule (no Qt): :class:`ScheduleRunner` over a :class:`LithoHardware`.

Per step (on the calling thread; the litho window runs it on a worker thread):

* **Column setting** – recall the beam preset (unless kept as is), take the nominal current; the
  first one also sets the schedule's field size (its magnification – the field follows the global
  field calibration – and the stage Z, Z_cal; the WD only when more than 2 mm from the nominal).
* **Beam calibration** – by its mode: *Off* – the identity (the nominal beam); *Use stored* – the
  field size's stored calibration (nothing done at the sample); *Measure* – the stage to the
  calibration sample (X, Y, Z_cal), zoomed in, auto focus and auto stigmation (by hand when they
  fail, or when switched off; in focus at WD0).  Then, when the run's chips have heights, the beam is
  brought to their WD (the mean of their WD2 / WD2x, ``T``): the focus set to ``T`` and Z moved
  by the WD still missing – Z' = Z_cal + (T − WD0),
  focused again (WD'; auto focus only), Z'' = Z' + (T − WD'), … – until the focus found is within the
  tolerance of ``T`` (depth of focus / 4, at least 4 fine-focus steps; else an error after
  ``focus_iterations`` tries).  The grid image is taken there and fitted
  (:mod:`easyebl.litho.beamcal`), shown for Accept / Discard (``review_beam``); the stage goes
  back to Z_cal, the focus stays at ``T``.  A failure asks: Retry, Use Off (identity), or Abort.
* **Field calibration** – by its mode: *Off* – no rotation (this run only); *Use stored* – the field size's;
  *Measure* – at the stage position of the field size's settings, focused as above (at ``T``), the images at
  known stage shifts taken there (:mod:`easyebl.litho.fieldcal`), shown for Accept / Discard (``review``).  At the
  Faraday cup a full-field image finds the hole first: focused beside it, measured with it at the field's centre.
  A failure asks: Retry, use the stored one (when there is one), or Abort.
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
     field calibration (kept per field size).

A run sets the column to the schedule's field size: its magnification and the stage Z (Z_cal,
1000 × its nominal WD); the WD is kept when it is within :data:`WD_RANGE_MM` of the nominal WD,
else set to it; the Beam calibration step then focuses on the calibration sample (auto focus and
stigmation, else by hand).  A run from a step after the
fixed ones (Column setting, Beam calibration, Field calibration, Beam current) skips
them: the column is set the same way, and a beam calibration of the field size must be in force
(the beam current: the last measured one, else the Column setting's).

**Errors** never end a run by themselves: the run pauses and asks (``hardware.ask_error``) –
*Retry* (the step again; in an Exposure only the field that failed, so the fields written are not
written twice – the question says when the field's writing had begun), *Ignore* (the step / field
marked failed, the run goes on) or *Abort*.  A microscope link that is not connected (a reply was lost, or a port error)
is caught before every step and field the same way; *Retry* then reconnects it first (nothing
resent: check the instrument before) and reads the stage back.  Only the user's own Abort / Cancel
ends a run at once.

*Beam current*, by its mode: the typed value; or measured – the stage to the Faraday cup's X / Y (Z
stays), one image, the cup's centre found (:mod:`easyebl.litho.faraday`), the beam parked there and
the picoammeter read – with a map measured across the field, or the saved map; the Exposures after it
calculate their dwell from that current (``dwell = dose · step² / I``).  A failed measurement asks:
Retry, fall back (the map to the centre's current, the centre to the typed one), or Abort.
When a run finishes the stage goes to the Faraday cup (X, Y, Z_cal; the focus stays).
While it runs the GUI locks the column (the Lithography window's ``runLock``): only brightness /
contrast, ABC and zoom by beam stay free; focus and stigmation too while a focus by hand is asked.

:class:`SimulatedHardware` has a hidden truth (sample rotation / stretch, the stage → beam
rotation, the beam's scale / shear / third-order distortion, stage errors) and tells where each exposure
really landed.
"""
from __future__ import annotations

import contextlib
from dataclasses import dataclass, replace
from functools import partial
import math
import os
import threading
import time
from typing import Callable

import numpy as np

from . import beamdelay
from . import dose as dosemod
from .compiler import VectorScanSettings, scan_settings
from .coords import ChipTransform, FieldMap, StageAxes, check_field, fit_chip, stage_rotation
from .fieldcal import (WD_TOLERANCE_MM, Condition, FieldCalConfig, FieldCalError, FieldCalResult, measure_field_calibration,
                       shift_pattern)
from .geometry import as_shapes
from .height import Z_MATCH_UM
from .schedule import (FIXED_STEPS, field_pattern, BeamCalibrationStep, BeamCurrentStep, ColumnSetting, Exposure, FieldCalibrationStep, PatternLibrary,
                       Schedule,
                       ScheduleError, assign_markers, calibration_problem, exposure_dose_factors, exposure_fields,
                       field_size_of, find_beamcal, position_problem, step_problem)
from .writer import ExposureParameters

#: the WD a run keeps: within this of the field size's nominal WD (mm; else set to the nominal)
WD_RANGE_MM = 2.0
#: the focus tolerance of the beam calibration's WD search: at least this many FOCUS F steps (they are
#: larger in mm at a low accelerating voltage)
FOCUS_TOL_FINE_STEPS = 4
#: … and at least this (mm)
FOCUS_TOL_DEFAULT_MM = 0.002

#: the focus on the calibration grid: the stage Z moved back and the focus asked again after a nudge,
#: at most this many focus prompts in a row (then the step fails: the stage drifting?)
Z_NUDGE_TRIES = 3
#: markers asked for again when the magnification was changed meanwhile, at most this many times in a row
MAG_PICK_TRIES = 3
#: the progress dialog's updates (``"busy"`` events) at most this often while compiling (s)
BUSY_INTERVAL_S = 0.1


def _count_text(n: int) -> str:
    """12 345 · 1.2 M: a count for a one-line message."""
    return f"{n / 1e6:.3g} M" if n >= 1_000_000 else f"{n:,}".replace(",", " ")

__all__ = ["LithoHardware", "SimulatedHardware", "ScheduleRunner", "MarkRequest", "RunAborted", "STEP_STATES",
           "params_for_dwell", "params_for_dose", "stream_summary", "StageError", "RunError", "LinkProblem", "ERROR_CHOICES"]

STEP_STATES = ("pending", "running", "waiting", "done", "skipped", "failed", "aborted")
#: what the user can answer an error with
ERROR_CHOICES = ("retry", "ignore", "abort")
_REF_CURRENT_A = 1e-12  # dwell → dose bookkeeping for the writer (any value: the dwell is what counts)


class RunAborted(RuntimeError):
    pass


class LinkProblem(RuntimeError):
    """The microscope link is not connected (a reply was lost, or a port error)."""


class _Decided(Exception):
    """The user answered an error with Abort: the run fails with :attr:`error`."""

    def __init__(self, error: BaseException):
        super().__init__(str(error))
        self.error = error


class _Answered(Exception):
    """The user was asked about :attr:`error` already and chose :attr:`answer`."""

    def __init__(self, error: BaseException, answer: str):
        super().__init__(str(error))
        self.error, self.answer = error, answer


_IGNORED = "ignored"
#: the stage may not have moved more than this before an exposure is resumed (µm)
RESUME_STAGE_TOL_UM = 1.0
#: a field moved back into range: the pattern as measured (no offset) when this much room is left, else centred (µm)
REFIELD_ROOM_UM = 5.0


def _mag_text(mag) -> str:
    return "unknown" if mag is None else f"×{mag:g}"


@dataclass
class RunError:
    """An error during a run, for the user to decide on (:meth:`LithoHardware.ask_error`).

    *index*: the step (−1: before / after the steps); *where*: e.g. ``"field F3 (3/5)"``; *link*:
    the microscope link's problem when it is not connected (Retry reconnects it first);
    *link_log*: the link failure log written; *written*: the error came while the field was being
    written – part of it may be (Retry writes all of it again; an error the hardware marks
    ``nothing_written`` does not count); *choices*: of :data:`ERROR_CHOICES` or ``"fallback"`` – go on
    with *fallback* (its button's text, e.g. "Use Off (identity) and continue")."""

    index: int
    step: str
    where: str
    error: str
    choices: tuple = ERROR_CHOICES
    link: str | None = None
    link_log: str | None = None
    written: bool = False
    fallback: str = ""
    resume: str = ""  # where the exposure stopped ("resume" is a choice: go on from there)

    def text(self) -> str:
        head = (f"Step {self.index + 1} ({self.step})" if self.index >= 0 else self.step) + (
            f", {self.where}" if self.where else "")
        out = f"{head}:\n\n{self.error}"
        if self.link:
            out += (f"\n\nThe microscope link is {self.link}.  Check the stage and the SEM (e.g. on their "
                    "panels) before Retry: Retry reconnects the link (nothing is sent again) and reads "
                    "the stage back.")
            if self.link_log:
                out += f"\nLink log: {self.link_log}"
        if self.resume:
            out += (f"\n\nThe field {self.resume}.\n\nResume goes on from there: the same pattern, stage position "
                    "and alignment, nothing written twice. If the beam was on when the output stopped, that "
                    "spot got too much dose.\nRetry writes the WHOLE field again (the written part twice); "
                    "Ignore leaves the rest of it unwritten.\n\nDo not move the stage before Resume.")
        elif self.written:
            out += ("\n\nPART OF THIS FIELD MAY BE ALREADY WRITTEN (the error came while writing): Retry "
                    "writes all of it again (that part twice); Ignore leaves the rest of it unwritten.")
        return out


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


def stream_summary(info: dict | None, rate: float) -> str:
    """One line on how the output stream kept up: its buffer, the least ever queued, the longest the host
    took between two writes ("" without the numbers)."""
    if not info or not info.get("buffer_samples") or not rate:
        return ""
    parts = [f"output buffer {info['buffer_samples'] / rate:.3g} s"]
    if info.get("out_fill_min") is not None:
        parts.append(f"least queued {info['out_fill_min'] / rate:.3g} s")
    if info.get("max_write_gap_s"):
        parts.append(f"longest host gap {info['max_write_gap_s'] * 1e3:.0f} ms")
    if info.get("hard_stop"):
        parts.append("aborted: output stopped at once")
    return "stream: " + ", ".join(parts)


def params_for_dwell(dwell_s: float, step_um: float, settings=None, rate: float | None = None,
                     min_samples: int = 1, order: str | None = None) -> ExposureParameters:
    """Exposure parameters giving *dwell_s* per point (areas and lines at *step_um*, dots) × dose factor.
    *rate*: the DAC's sample rate – the dwell rounded to whole samples, the step scaled to keep the dose
    (*step_um* only nominal; see :class:`~easyebl.litho.writer.ExposureParameters`)."""
    i = _REF_CURRENT_A
    p = ExposureParameters(beam_current_a=i, area_dose_uC_cm2=dosemod.area_dose_uC_cm2(dwell_s, step_um, i),
                           line_dose_pC_cm=dosemod.line_dose_pC_cm(dwell_s, step_um, i),
                           dot_dose_fC=dosemod.dot_dose_fC(dwell_s, i), area_step_um=step_um, line_step_um=step_um,
                           sample_rate=rate, min_samples=int(min_samples))
    if settings is not None:
        p.fill_direction, p.serpentine = settings.fill_direction, settings.serpentine
    if order is not None:
        p.order = order
    return p


def params_for_dose(dose_uC_cm2: float, step_um: float, current_a: float, settings=None, rate: float | None = None,
                    min_samples: int = 1, order: str | None = None) -> ExposureParameters:
    """Exposure parameters of an area dose at the nominal *step_um* and beam current *current_a*: every
    point (areas, lines, dots) gets the area dwell ``dose · step² / I`` × the dose factor – with *rate*
    rounded to whole samples and the step scaled to keep the dose.  *order*: the shapes' writing order
    (an Exposure's; None: the default)."""
    if not current_a or current_a <= 0:
        raise ScheduleError("the beam current is 0: no dwell")
    return params_for_dwell(dosemod.area_dwell_s(float(dose_uC_cm2), float(step_um), float(current_a)),
                            step_um, settings, rate, min_samples, order)


class LithoHardware:
    """What the runner needs from the instrument.  Blocking calls (the runner has its own thread)."""

    #: set by the runner around :meth:`expose`: ``compile_progress(fraction, stage text)`` while the
    #: pattern is compiled (fraction 1: compiled; it raises :class:`RunAborted` to stop the compile)
    compile_progress = None
    #: set by the runner around :meth:`expose`: called when the pattern is compiled, right before the beam
    #: writes (the magnification checked again – a large field compiles for minutes)
    before_stream = None

    def output_rate(self) -> float | None:
        """The sample rate the exposure streams at by default: the DAQ's top output rate (None: the
        compiler's default)."""
        return None

    def max_output_rate(self) -> float | None:
        """The DAQ's output limit for the X / Y stream (None: not known)."""
        return None

    def measure_beam_delay(self, config=None, progress=None, abort=None):
        """The deflection's delay against the blanker, on the pattern under the beam
        (:func:`~easyebl.litho.beamdelay.measure_beam_delay`)."""
        raise RuntimeError("the beam delay needs the DAQ")

    def set_image_lag(self, lag_us: float | None) -> None:
        """Images corrected for a detector signal *lag_us* late from now on; None: as before the run."""

    def stage_axes(self) -> StageAxes:
        """The stage axes against the beam (Hardware → Configure… → Microscope)."""
        from .coords import S3000_AXES

        return S3000_AXES

    def stage_position(self) -> tuple | None:
        return None

    def stage_busy(self) -> bool:
        """A stage move is in progress."""
        return False

    def stage_z(self) -> float | None:
        return None

    def move_stage(self, x: float, y: float, z: float | None = None) -> tuple | None:
        """Move and wait until the stage is there; the (x, y) µm it ended at (the move's own last
        reading; None: not known – then :meth:`read_stage` is asked)."""
        raise NotImplementedError

    #: how far X / Y may end from a move's target (µm): the runner's, set with it
    stage_tolerance_um = 1.0

    #: the stage's X / Y motors stay on after a move (:meth:`hold_stage`)
    stage_held = False

    def hold_stage(self, on: bool) -> None:
        """True: from the next :meth:`move_stage` on the X / Y motors stay on after it; False: they are released
        (now, when they were held)."""
        self.stage_held = bool(on)

    def correct_stage(self, on: bool | None) -> str:
        """The stage's X / Y corrected for the periodic error of its drives (True) or not (False) from now on; None: as it
        was before the first call.  What came of it, for the log ("": nothing to say)."""
        return ""

    def move_notes(self) -> list:
        """What the moves since the last call had to say (failures and the user's answers), for the log."""
        return []

    def read_stage(self) -> tuple | None:
        """The stage position (X, Y) read fresh from the instrument (after a move)."""
        return self.stage_position()

    def magnification(self) -> float | None:
        return None

    def read_magnification(self) -> float | None:
        """The column magnification asked of the SEM now (:meth:`magnification`: as read last)."""
        return self.magnification()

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

    def clear_beam_monitor(self) -> None:
        """Clear the beam monitor's screen (a field's write starts; nothing without one)."""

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

    def scan_rotation(self) -> int | None:
        """The SEM's scan (raster) rotation, whole degrees (0: off; None: not known)."""
        return None

    def set_scan_rotation(self, degrees: int) -> None:
        """Set the SEM's scan rotation (whole degrees; 0: off) – it turns the external scan too."""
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

    def ask_error(self, report: RunError) -> str:
        """An error during a run (*report*): ``"retry"``, ``"ignore"`` or ``"abort"`` (of
        ``report.choices``).  Blocks until the user answers."""
        return "abort"

    def link_problem(self) -> str | None:
        """The microscope link's state when it is not connected (e.g. ``"disconnected: no response to
        '#00R3'…"``); None: connected (or no link)."""
        return None

    def link_log(self) -> str | None:
        """The link failure log written last (None: none)."""
        return None

    def resync_link(self) -> str:
        """Reconnect a link that is not connected (nothing resent) and read the stage back; what it found
        (raises when the instrument still does not answer)."""
        return ""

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

    def ask_out_of_field(self, text: str, retry: bool) -> str:
        """A field's pattern is outside the field of view (*text*): ``"retry"`` (the stage moved, aligned
        again; only with *retry*), ``"skip"`` the field or ``"abort"``."""
        return "skip" if self.ask(text + "\n\nSkip this field and continue? (No aborts the schedule.)") else "abort"

    def depth_of_focus_mm(self) -> float | None:
        """The largest defocus (mm of WD) that does not blur the live image now (None: not known)."""
        return None

    def fine_focus_step_mm(self) -> float | None:
        """One FOCUS F count in mm of WD at the present focus (None: not known)."""
        return None

    def auto_focus(self):
        """Auto focus at the present scan field (:mod:`easyebl.imaging.autotune`).  Returns its :class:`~easyebl.imaging.autotune.AutoTuneResult` (``ok`` False:
        the start values were set again)."""
        raise NotImplementedError

    def auto_stigmate(self):
        """Auto stigmation at the present scan field (see :meth:`auto_focus`)."""
        raise NotImplementedError

    def focus_far(self):
        """Auto focus, auto stigmation over the whole range, the focus again
        (:meth:`~easyebl.imaging.autotune.AutoTuner.run_far`); its result (``ok``, ``message``)."""
        raise NotImplementedError

    def focus_near(self, reference=None):
        """Auto focus close to the present WD only; auto stigmation too when the best sharpness is more than
        10 % below *reference* (:meth:`~easyebl.imaging.autotune.AutoTuner.run_near`); its result (``ok``, ``message``)."""
        raise NotImplementedError

    def expose(self, pattern, params: ExposureParameters, transform, settings: VectorScanSettings) -> object:
        """Write *pattern* (FCS) through *transform* (``apply``: FCS → XCS)."""
        raise NotImplementedError

    def resume_exposure(self, point) -> object:
        """Write the rest of an exposure that stopped at *point* (the error's ``resume_point``, a
        :class:`~easyebl.litho.writer.ResumePoint`)."""
        raise NotImplementedError

    def stream_monitor(self):
        """The :class:`~easyebl.hal.StreamMonitor` of the exposure streaming now (None: none)."""
        return None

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
        self.rotation = 0  # the SEM's scan rotation (degrees; 0: off)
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
        #: what focus_far() / focus_near() do, in turn: None finds the focus (as ask_focus), a text: fails with it, an
        #: exception: raised; then it finds it
        self.auto_answers: list = []
        self.auto_sharpness: list = []  # the best sharpness they report, in turn (then 1.0)
        self.references: list = []  # the reference each focus_near() got
        self.prompts: list = []  # the text of each ask_focus
        self.refocus_wd = None  # the WD "the user" focuses to in ask_focus (None: unchanged)
        #: (Z µm, WD mm) where the calibration sample is in focus: ask_focus then focuses to
        #: WD + focus_gain · (Z now − Z) / 1000 (the sample farther with a higher Z); None: refocus_wd
        self.focus_model = None
        self.captures = []  # (width µm, px, speed) of every capture_image
        self.focus_gain = 1.0
        self.dof_mm = 0.0002  # depth_of_focus_mm()
        self.fine_step_mm = 0.0005  # fine_focus_step_mm()
        self.alignment_answers: list = []  # what ask_alignment() answers, in turn (then "continue")
        self.field_answers: list = []  # what ask_out_of_field() answers, in turn (then ask())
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
        #: errors to raise, in turn, by "move", "image", "expose" (before writing), "expose_after"
        #: (after the field was written), "beam_current": {kind: [exception or None (passes), …]}
        self.fail = {}
        self.error_answers: list = []  # what ask_error() answers, in turn (or f(report)); then "abort"
        self.errors: list = []  # the RunError of each ask_error
        self.holds: list = []  # each hold_stage: (on, how many calls were made before it)
        self.corrected: list = []  # each correct_stage: (on, how many calls were made before it)
        self.link_state = None  # link_problem() (None: connected); resync_link() clears it
        self.resync_fails = 0  # how many resync_link() calls fail before one works

    def _maybe_fail(self, kind: str) -> None:
        q = self.fail.get(kind)
        if q:
            e = q.pop(0)
            if e is not None:  # None: this call passes
                raise e

    def ask_error(self, report):
        self.errors.append(report)
        self.calls.append(("error", report.index, report.where))
        ans = self.error_answers.pop(0) if self.error_answers else "abort"
        return ans(report) if callable(ans) else ans

    def link_problem(self):
        return self.link_state

    def resync_link(self):
        self.calls.append(("resync",))
        if self.resync_fails > 0:
            self.resync_fails -= 1
            raise RuntimeError("the stage still does not answer")
        self.link_state = None
        x, y = self.stage_position()
        return f"stage at ({x:.1f}, {y:.1f}) µm, Z {self.z:.1f} µm"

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

    def hold_stage(self, on):
        super().hold_stage(on)
        self.holds.append((bool(on), len(self.calls)))

    def correct_stage(self, on):
        self.corrected.append((on, len(self.calls)))
        return ""

    def move_stage(self, x, y, z=None):
        self.calls.append(("move", x, y) if z is None else ("move", x, y, z))
        self._maybe_fail("move")
        if self.delay_s:
            time.sleep(self.delay_s)
        self.stage = np.array([x, y], float) + self._noise(self.stage_noise)
        self.readback = np.array([x, y], float) + self.stall
        if z is not None:
            self.z = float(z)
        return self.stage_position()

    def working_distance_mm(self):
        return self.wd

    def set_working_distance(self, wd_mm):
        self.calls.append(("wd", float(wd_mm)))
        self.wd = float(wd_mm)

    def clear_beam_monitor(self):
        self.calls.append(("clear_monitor",))

    def scan_rotation(self):
        return self.rotation

    def set_scan_rotation(self, degrees):
        self.calls.append(("rotation", int(degrees)))
        self.rotation = int(degrees) % 360  # (as the SEM reads it back)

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

        self._maybe_fail("image")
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
        self._maybe_fail("beam_current")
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
        self.prompts.append(text)
        self._focus_found()
        return self.focus_answer

    def focus_far(self):
        return self._auto("autofocus far", "focus + stigmation")

    def focus_near(self, reference=None):
        self.references.append(reference)
        return self._auto("autofocus", "focus (near)")

    def _auto(self, call, kind):
        from ..imaging.autotune import AutoTuneResult

        self.calls.append((call, self.mag))
        ans = self.auto_answers.pop(0) if self.auto_answers else None
        if isinstance(ans, BaseException):
            raise ans
        if ans is None:
            self._focus_found()
        return AutoTuneResult(kind, ans is None, ans or "sharper than before", {}, {},
                              sharpness=self.auto_sharpness.pop(0) if self.auto_sharpness else 1.0)

    def _focus_found(self):
        if self.focus_model is not None:
            z0, wd0 = self.focus_model
            self.wd = float(wd0) + self.focus_gain * (self.z - float(z0)) / 1000.0
        elif self.refocus_wd is not None:
            self.wd = float(self.refocus_wd)

    def depth_of_focus_mm(self):
        return self.dof_mm

    def fine_focus_step_mm(self):
        return self.fine_step_mm

    def ask_alignment(self, text):
        self.calls.append(("align", text))
        return self.alignment_answers.pop(0) if self.alignment_answers else "continue"

    def ask_out_of_field(self, text, retry):
        if self.field_answers:
            self.calls.append(("out_of_field", text, retry))
            return self.field_answers.pop(0)
        return super().ask_out_of_field(text, retry)

    #: compile each pattern as the real hardware does (with :attr:`compile_progress`) before "writing" it
    compile_jobs = False

    def expose(self, pattern, params, transform, settings):
        if self._abort.is_set():
            return {"aborted": True}
        try:
            self._maybe_fail("expose")
            if self.compile_jobs:
                from ..core.calibration import FieldCalibration
                from .writer import LithoWriter

                LithoWriter(None, FieldCalibration(), settings).compile(pattern, params, check=False,
                                                                        progress=self.compile_progress)
            if self.before_stream is not None:
                self.before_stream()
        except Exception as e:
            e.nothing_written = True  # refused before anything was written
            raise
        if self.delay_s:
            time.sleep(self.delay_s)
        rec = {"pattern": pattern, "transform": transform, "params": params, "settings": settings,
               "field_um": self.field_um(),
               "stage": (float(self.stage[0]), float(self.stage[1])), "aborted": False}
        self.exposures.append(rec)
        self._maybe_fail("expose_after")
        return rec

    def resume_exposure(self, point):
        self.calls.append(("resume", point))
        self._maybe_fail("resume")
        return self.exposures[-1]

    def placement_error(self, rec, centre_ccs, chip_nominal: ChipTransform) -> float:
        """Max distance (true stage µm) between where an exposure was written and where its FCS really
        is (*centre_ccs*: the field centre, *chip_nominal*: the chip's nominal CCS → SCS map)."""
        pts = as_shapes(rec["pattern"]).xy
        xcs = rec["transform"].apply(pts)
        written = self.beam.to_bcs(xcs) @ np.linalg.inv(self.B).T + np.asarray(rec["stage"], float)
        true = self.true_position(chip_nominal.to_scs(pts + np.asarray(centre_ccs, float)))
        return float(np.max(np.hypot(*(written - true).T)))

    def abort(self):
        self._abort.set()


# ====================================================================== runner
#: focusing beside the Faraday cup's hole: the zoomed-in view stays at least this far from its edge (µm)
CUP_CLEARANCE_UM = 5.0
#: pixels across the full-field images that find the hole and check the view beside it
CUP_VIEW_PIXELS = 512


@dataclass
class FocusSite:
    """Where a calibration focuses: the stage position *name*, the stage X / Y (beside the Faraday cup's hole they are
    not the position's), and how the texts call it."""

    name: str
    x: float
    y: float
    what: str = "the calibration grid"
    short: str = "the grid"
    sample: bool = True  # the calibration sample (its last focus: ScheduleRunner.grid_focus)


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
    position, magnification}), ``"exposed"`` ({index, report}), ``"notice"`` ({title, text}: for the user,
    the run goes on – e.g. the stage Z moved to Z_cal), ``"busy"`` ({text, detail, fraction}: a
    calculation – reading the GDS, preparing or compiling a field; fraction None: unknown) and ``"idle"``
    ({}: it is over), ``"grid_focus"`` ({focus}) and ``"position_focus"`` ({name, focus}): where the calibration
    sample / another position was in focus, ``"beamcal_progress"`` ({fraction, text}: the grid fit) and ``"finished"`` ({state,
    message}).

    ``review(result) -> bool`` / ``review_beam(result) -> bool`` (optional, blocking) decide whether
    a field / beam calibration is used: False discards it (a schedule run stops).  They are also
    called with a refused result (``result.problem`` set): True uses it anyway (an override), False
    fails the step.

    *positions*: {name: :class:`~easyebl.litho.settings.StagePosition`} with the calibration sample
    (copied); *calibrations*: {field size name: field calibration} (or *calibration*: one for every
    field size); *field_sizes*: [FieldSize] (None: the defaults)."""

    def __init__(self, schedule: Schedule, hardware: LithoHardware, axes: StageAxes | None = None,
                 library: PatternLibrary | None = None, chips: dict | None = None,
                 on_event: Callable | None = None, calibration: FieldCalResult | None = None,
                 positions: dict | None = None, stage_tolerance_um: float = 1.0, review: Callable | None = None,
                 beamcals=None, review_beam: Callable | None = None, field_sizes=None,
                 measured_pa: float | None = None, measured_map=None, current_maps: dict | None = None,
                 calibrations: dict | None = None, delay_cal: dict | None = None,
                 grid_focus: dict | None = None, position_focus: dict | None = None):
        self.schedule = schedule
        #: the focus used last on the calibration sample (LithoSettings.grid_focus; None: not known)
        self.grid_focus = grid_focus
        #: the same at the other positions a field calibration focuses at: {name: {wd_mm, z_um}}
        self.position_focus = {k: dict(v) for k, v in (position_focus or {}).items()}
        self._site: FocusSite | None = None  # where the calibration being measured focuses
        self._cup_image = None  # (image, pixel µm) the Faraday cup was looked for in last
        #: the best sharpness of the first auto focus of a beam calibration (after a focus by hand: of the next
        #: one): a later one clearly below it is stigmated too
        self._sharpest: float | None = None
        #: the calibrated beam delay (LithoSettings.beam_delay_measured; None: never measured)
        self.delay_cal = delay_cal
        self.hw = hardware
        self.axes = axes or hardware.stage_axes()
        self.library = library or PatternLibrary()
        self.chips = {k: v.copy() for k, v in (chips or {}).items()}
        self._calibration = calibration
        self.calibrations = calibrations
        #: the field size in force (the Field setting being run)
        self.fset = schedule.fields[0] if schedule.fields else None
        self.fs_name = self.fset.field_size if self.fset is not None else ""
        #: a calibration outside a schedule (:meth:`run_beam_calibration`, :meth:`run_field_calibration`): as if the chips were in focus
        #: at the field size's nominal WD
        self.nominal_wd = False
        #: what is measured outside a schedule ("beam" | "field"; "": a schedule runs), a field calibration's settings
        self.alone = ""
        self._fieldcal_cfg: FieldCalConfig | None = None
        self._stored_fieldcals: dict = {}  # {field size name: the field calibration a step set to Off replaced}
        self.positions = {k: replace(v) for k, v in (positions or {}).items()}
        self.tolerance = float(stage_tolerance_um)
        self.hw.stage_tolerance_um = self.tolerance
        self.review = review
        self.review_beam = review_beam
        self.beamcals = list(beamcals or [])
        self.field_sizes = field_sizes
        self.on_event = on_event or (lambda kind, data: None)
        self.current_pa = None
        #: the beam current measured last (pA; kept by the window between runs): used by a run that
        #: skips the fixed steps when its Beam current step measures
        self.measured_pa = measured_pa
        #: the beam current map in force (Map beam current; None: no correction) and the one measured last
        self.current_map = None
        self.measured_map = measured_map
        #: {field size name: CurrentMap} saved (Use saved beam current map)
        self.current_maps = dict(current_maps or {})
        self.field = None
        self.magnification = None
        self._mag_set = None  # the field size whose magnification this run has set (a change after it: warned)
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
        """The :class:`~easyebl.litho.settings.FieldSize` of the Field setting in force (None: not chosen /
        not known)."""
        return field_size_of(self.fs_name, self.field_sizes)

    @property
    def calibration(self):
        """The field calibration of the field size in force (None: none)."""
        if self.calibrations is not None:
            return self.calibrations.get(self.fs_name)
        return self._calibration

    @calibration.setter
    def calibration(self, res) -> None:
        if self.calibrations is not None:
            self.calibrations = dict(self.calibrations, **{self.fs_name: res})
        else:
            self._calibration = res

    def _need_field_size(self):
        fs = self.field_size
        if fs is None:
            raise ScheduleError(f"no field size named {self.fs_name!r}" if self.fs_name
                                else "the Field setting has no field size")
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
        """The stage Z of the field size in force: 1000 × its nominal WD (µm; None: no field size)."""
        fs = self.field_size
        return None if fs is None else 1000.0 * fs.wd_mm

    def _need_calibration_sample(self):
        p = self.cal_position
        w = calibration_problem(p)
        if w:
            raise ScheduleError(w)
        return p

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

    def _busy(self, text: str, detail: str = "", fraction: float | None = None, force: bool = True) -> None:
        """A calculation running (``"busy"`` {text, detail, fraction}: the window's progress dialog);
        at most every :data:`BUSY_INTERVAL_S` unless *force*."""
        now = time.monotonic()
        if not force and now - getattr(self, "_busy_t", 0.0) < BUSY_INTERVAL_S:
            return
        self._busy_t = now
        self._busy_on = True
        self._emit("busy", text=text, detail=detail, fraction=fraction)

    def _idle(self) -> None:
        """The calculation is over (``"idle"``)."""
        if getattr(self, "_busy_on", False):
            self._busy_on = False
            self._emit("idle")

    @contextlib.contextmanager
    def _busy_with(self, text: str, detail: str = ""):
        self._busy(text, detail)
        try:
            yield
        finally:
            self._idle()

    def log(self, text: str) -> None:
        self._emit("log", text=text)

    def _step(self, i: int, state: str, message: str = "") -> None:
        if 0 <= i < len(self.states):
            self.states[i] = state
        self._emit("step", index=i, state=state, message=message)

    # ---------------------------------------------------------------- errors: the user decides
    def _step_name(self, i: int) -> str:
        if 0 <= i < len(self.schedule.operations):
            op = self.schedule.operations[i]
            return str(getattr(op, "TITLE", type(op).__name__))
        return "before the steps" if i < 0 else "after the steps"

    def _ask_error(self, i: int, err: BaseException, where: str, choices: tuple, written: bool = False,
                   fallback: str = "", resume: str = "") -> str:
        """Pause and ask the user (Retry / Ignore / Abort / the *fallback*, of *choices*); Retry with the
        link not connected reconnects it first."""
        link = None
        try:
            link = self.hw.link_problem()
        except Exception:  # noqa: BLE001
            pass
        log_path = None
        if link:
            try:
                log_path = self.hw.link_log()
            except Exception:  # noqa: BLE001
                pass
        text = f"{type(err).__name__}: {err}"
        rep = RunError(i, self._step_name(i), where, text, tuple(choices), link, log_path, bool(written), fallback,
                       resume)
        here = (f"step {i + 1}" if i >= 0 else self._step_name(i)) + (f", {where}" if where else "")
        self.log(f"{here}: ERROR {text} – waiting for you ("
                 + " / ".join(fallback if c == "fallback" else c.capitalize() for c in choices) + ")")
        self._step(i, "waiting", text)
        self._emit("error", report=rep)
        try:
            ans = self.hw.ask_error(rep) or "abort"
        except Exception:  # noqa: BLE001 - no answer: stop
            ans = "abort"
        if self._abort.is_set():
            ans = "abort"
        if ans not in choices:
            ans = "abort" if "abort" in choices else choices[-1]
        self.log(f"{here}: {ans}")
        if ans in ("retry", "resume") and link:
            try:
                found = self.hw.resync_link()
                self.log("microscope link reconnected" + (f": {found}" if found else ""))
            except Exception as e:  # noqa: BLE001 - the retry fails again and asks again
                self.log(f"WARNING the microscope link could not be reconnected: {type(e).__name__}: {e}")
        if ans != "abort":
            self._step(i, "running", "")
        return ans

    def _guard(self, i: int, where: str, fn: Callable, choices: tuple = ERROR_CHOICES,
               written: Callable[[], bool] = lambda: False):
        """``fn()``; an error asks the user: Retry calls it again, Ignore returns :data:`_IGNORED`
        (the error kept in :attr:`ignored`), Abort fails the run with it."""
        while True:
            try:
                return fn()
            except (RunAborted, _Decided):
                raise
            except Exception as e:  # noqa: BLE001 - the user decides
                if isinstance(e, _Answered):
                    e, ans = e.error, e.answer
                else:
                    ans = self._ask_error(i, e, where, choices,
                                          written() and not getattr(e, "nothing_written", False))
                if ans == "retry":
                    self._check()
                    continue
                if ans == "ignore":
                    self.ignored.append((f"step {i + 1}" if i >= 0 else self._step_name(i))
                                        + (f", {where}" if where else "") + f": {type(e).__name__}: {e}")
                    self.last_ignored = f"{type(e).__name__}: {e}"
                    return _IGNORED
                raise _Decided(e) from e

    def _with_fallback(self, i: int, fn: Callable, fallbacks: list, where: str = ""):
        """``fn()``; an error asks the user: Retry, the first of *fallbacks* (``(button text, fallback)``;
        ``fallback()`` is then what the step does – it may fail and fall back again to the next), or
        Abort (the run fails with the error)."""
        while True:
            try:
                return fn()
            except (RunAborted, _Decided):
                raise
            except Exception as e:  # noqa: BLE001 - the user decides
                if not fallbacks:
                    raise
                label, nxt = fallbacks[0]
                ans = self._ask_error(i, e, where, ("retry", "fallback", "abort"), fallback=label)
                if ans == "retry":
                    self._check()
                    continue
                if ans == "fallback":
                    self.log(f"step {i + 1}: {label[:1].lower() + label[1:]} (after {type(e).__name__}: {e})")
                    fn, fallbacks = nxt, fallbacks[1:]
                    continue
                raise _Decided(e) from e

    def _need_link(self) -> None:
        p = self.hw.link_problem()
        if p:
            raise LinkProblem(f"the microscope link is {p}")

    def _link_ok(self, i: int, where: str = "") -> None:
        """Before a step / field: a link not connected pauses the run (Retry: reconnect, Abort)."""
        self._guard(i, where, self._need_link, ("retry", "abort"))

    # ---------------------------------------------------------------- run
    def run(self, start: int = 0, stop: int | None = None, only: tuple | None = None) -> str:
        """Run the steps ``start … stop − 1`` (*stop* None: to the end); returns the final state
        (done / aborted / failed).  A *start* at a Field setting's step runs that whole Field setting;
        one at an Exposure skips its Field setting's steps – the column is set to its field size, and
        a beam calibration of the field size must be in force.  *only*: just these of the steps."""
        self.state = "running"
        msg = ""
        start = self.schedule.run_start(start)
        fset = self.fset = self.schedule.field_of(start)
        self.fs_name = fset.field_size if fset is not None else ""
        end = len(self.schedule) if stop is None else min(int(stop), len(self.schedule))
        steps = [k for k in range(start, end) if only is None or k in only]
        i = start
        self.ignored = []  # the errors the user ignored
        self.last_ignored = ""

        def prepare():
            self._need_field_size()
            self._need_calibration_sample()
            self._need_link()
            self.hw.prepare_run()
            self.log("SEM: RUN mode, Slow scan 2")
            said = self.hw.correct_stage(bool(self.schedule.settings.periodic_correction))
            if said:
                self.log(said)
            self._prepare_lag()
            if fset is not None and start != self.schedule.field_start(fset):
                self._resume_column(fset)

        try:
            self._guard(-1, "", prepare, ("retry", "abort"))
            ops = self.schedule.operations
            for i in steps:
                self._check()
                op = ops[i]
                if not op.enabled and not isinstance(op, (ColumnSetting, BeamCurrentStep)):
                    self._step(i, "skipped", "disabled")
                    continue
                self._step(i, "running")
                self._link_ok(i)
                result = self._guard(i, "", lambda: self._execute(i, op))
                if result == _IGNORED:
                    self._step(i, "failed", f"ignored – {self.last_ignored}")
                    continue
                self._step(i, "skipped" if result == "skipped" else "done", "" if result == "skipped" else result)
            self.state = "done"
            msg = ("beam calibration finished" if self.alone == "beam"
                   else f"field calibration: {self.calibration.describe(self.axes)}"
                   if self.alone == "field" and self.calibration is not None
                   else f"schedule finished ({len(steps)} steps)")
            if self._guard(len(self.states), "the stage to the Faraday cup", self._park,
                           ("retry", "ignore")) == _IGNORED:
                self.log("WARNING the stage was not parked at the Faraday cup")
            if self.ignored:
                msg += f", {len(self.ignored)} error(s) ignored: " + "; ".join(self.ignored)
        except RunAborted as e:
            self.state = "aborted"
            msg = str(e) or "aborted"
            if 0 <= i < len(self.states) and self.states[i] in ("running", "waiting"):
                self._step(i, "aborted", msg)
        except Exception as e:  # noqa: BLE001 - reported (_Decided: the user chose Abort on it)
            if isinstance(e, _Decided):
                e = e.error
            self.state = "failed"
            msg = f"step {i + 1}: {type(e).__name__}: {e}"
            if 0 <= i < len(self.states):
                self._step(i, "failed", f"{type(e).__name__}: {e}")
        finally:
            try:
                self.hw.set_image_lag(None)
            except Exception as e:  # noqa: BLE001 - the run is over
                self.log(f"WARNING the SEM window's lag compensation was not set back: {e}")
            try:
                said = self.hw.correct_stage(None)
                if said:
                    self.log(said)
            except Exception as e:  # noqa: BLE001
                self.log(f"WARNING the stage's X / Y correction was not set back: {e}")
        self.log(msg)
        self._emit("finished", state=self.state, message=msg)
        return self.state

    def _delay_us(self) -> float:
        """The beam delay the exposures are corrected for (µs), as the schedule settings say."""
        st = self.schedule.settings
        return beamdelay.chosen_us(st.beam_delay, st.beam_delay_us, beamdelay.beam_delay_us(self.delay_cal))

    def _prepare_lag(self) -> None:
        """The run's images corrected for the lag the schedule settings say; both corrections logged."""
        st = self.schedule.settings
        lag = beamdelay.chosen_us(st.image_lag, st.image_lag_us, beamdelay.image_lag_us(self.delay_cal))
        self.hw.set_image_lag(lag)
        for what, mode, us in (("exposures: beam delay", st.beam_delay, self._delay_us()),
                               ("images: lag of beam and detector", st.image_lag, lag)):
            if mode == "calibrated" and not self.delay_cal:
                self.log(f"WARNING {what} not corrected: never calibrated (Calibration → Beam delay…)")
            else:
                self.log(f"{what} " + ("not corrected" if mode == "off" else f"{us:.2f} µs corrected ({mode})"))

    def _park(self) -> None:
        """After a finished run: the stage to the Faraday cup (X, Y; Z to Z_cal), so the beam rests in
        the cup; the focus stays.  (A failure asks: Retry / Ignore.)"""
        p = next((q for q in self.positions.values() if getattr(q, "role", "") == "faraday"), None)
        if p is None or p.x is None or p.y is None or self.z_cal is None:
            self.log("the stage stays: the Faraday cup's position or the field size is not known")
            return
        self._need_link()
        self.move_stage(p.x, p.y, self.z_cal)
        self.log(f"stage parked at the Faraday cup {p.name!r}")

    def _check_z_cal(self) -> None:
        """The stage must be at Z_cal (chip heights are WDs at that Z)."""
        z = self.hw.stage_z()
        zc = self.z_cal
        if z is None or zc is None:
            raise ScheduleError("the stage Z or the field size's Z is not known")
        if abs(z - zc) > max(self.tolerance, Z_MATCH_UM):
            raise ScheduleError(f"the stage is at Z {z:.1f} µm, not at the field size's Z {zc:.1f} µm "
                                "(the chip heights are WDs at that Z)")

    def _ensure_z_cal(self, i: int) -> None:
        """Before an Exposure: the stage at Z_cal (chip heights are WDs at that Z) – if not, moved there
        (X / Y stay, as the Column setting does), logged and a ``"notice"`` for the user; the run goes on."""
        z = self.hw.stage_z()
        zc = self.z_cal
        if z is None or zc is None:
            raise ScheduleError("the stage Z or the field size's Z is not known")
        if abs(z - zc) <= max(self.tolerance, Z_MATCH_UM):
            return
        self._move_z_back(z, zc, f"Step {i + 1}: the stage Z was {z:.1f} µm, not the field size's Z {zc:.1f} µm "
                                 f"– moved it to {zc:.1f} µm before the Exposure (the chip heights are WDs at that Z).")

    def _move_z_back(self, z: float, z_target: float, text: str) -> None:
        """The stage Z (at *z*) back to *z_target* (X / Y stay; not limited by the largest Z move), *text*
        logged and a ``"notice"`` for the user (the run goes on)."""
        pos = self.hw.read_stage()
        if pos is None:
            raise StageError("the stage position could not be read")
        self.move_stage(pos[0], pos[1], z_target, z_limit=False)
        self.log(text)
        self._emit("notice", title="Stage Z", text=text)

    def _set_magnification(self, label: str):
        """The magnification read from the SEM now, and set to the field size's in force when it differs
        (changed on the SEM or in a window since: warned in the log); returns the field size.  A
        magnification the SEM does not take is an error."""
        fs = self._need_field_size()
        mag = self._read_other_magnification(fs)
        if mag is not False:
            self.field = float(self.hw.set_magnification(fs.magnification))
            if self._mag_set == fs.name:
                self.log(f"{label}: WARNING the magnification was {_mag_text(mag)}, not ×{fs.magnification:g} (field "
                         f"size {fs.name}): set back")
            else:
                self.log(f"{label}: magnification ×{fs.magnification:g} (field size {fs.name})")
            now = self._read_other_magnification(fs)
            if now is not False:
                raise ScheduleError(f"the magnification reads {_mag_text(now)} after setting ×{fs.magnification:g} "
                                    f"(field size {fs.name})")
        else:
            self.field = float(self.hw.field_um())
        self.magnification = fs.magnification
        self._mag_set = fs.name
        return fs

    def _read_other_magnification(self, fs):
        """The magnification the SEM has now when it is not field size *fs*'s (None: unknown); False: it is."""
        mag = self.hw.read_magnification()
        return False if mag is not None and int(round(mag)) == fs.magnification else mag

    def _magnification_kept(self, label: str, what: str) -> None:
        """After *what* was measured: the magnification must still be the field size's – else it is set back
        and the measurement refused."""
        fs = self._need_field_size()
        mag = self._read_other_magnification(fs)
        if mag is not False:
            self._set_magnification(label)
            raise ScheduleError(f"the magnification changed to {_mag_text(mag)} during {what}: it is back at "
                                f"×{fs.magnification:g} – measure again")

    def _pick(self, label: str, reqs: list):
        """:meth:`LithoHardware.measure_marks` at the field size's magnification: changed while the user
        looked for the marks, it is set back and they are asked for again."""
        for _ in range(MAG_PICK_TRIES):
            self._set_magnification(label)
            got = self.hw.measure_marks(reqs)
            if got is None:
                return None
            fs = self._need_field_size()
            mag = self._read_other_magnification(fs)
            if mag is False:
                return got
            self._check()
            self.log(f"{label}: WARNING the magnification was changed to {_mag_text(mag)} during the marking: set "
                     "back, mark again")
            self._mag_set = None  # (said above)
        self._set_magnification(label)
        raise ScheduleError(f"the magnification changed during the marking {MAG_PICK_TRIES} times in a row")

    def _set_column(self, label: str) -> None:
        """The column to the field size in force, whichever differs: the magnification, the scan
        rotation, the stage Z to the field size's Z (Z_cal; X / Y stay – not limited by the largest Z
        move) and the WD – kept within :data:`WD_RANGE_MM` of the nominal WD, else set to the nominal."""
        fs = self._set_magnification(label)
        rot = self.hw.scan_rotation()
        if rot is None or int(rot) % 360 != fs.rotation_deg % 360:
            self.hw.set_scan_rotation(fs.rotation_deg)
            self.log(f"{label}: scan rotation {'?' if rot is None else f'{rot}°'} → "
                     f"{f'{fs.rotation_deg}°' if fs.rotation_deg else 'off'} (field size {fs.name})")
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

    def _resume_column(self, fset) -> None:
        """A run from an Exposure: its Field setting *fset*'s steps are skipped – the column set to the
        field size (:meth:`_set_column`); a beam calibration must be in force."""
        self.magnification = self._need_field_size().magnification  # (for the condition)
        first = fset.column
        meas = fset.current
        if meas.active:
            if not self.measured_pa:
                raise ScheduleError("no beam current measured yet: run the Field setting (or set its Beam "
                                    "current to Use typed value)")
            self.current_pa = float(self.measured_pa)
            self.log(f"the beam current measured last: {self.current_pa:.4g} pA")
            if meas.mode == "map" and self.measured_map is not None:
                self.current_map = self.measured_map
                self.log(f"the beam current map measured last: {self.current_map.describe()}")
        else:
            self.current_pa = float(meas.current_pa) if meas.current_pa > 0 else None
        if meas.mode == "saved_map":
            self._use_saved_map("the Field setting's steps skipped")
        if first.beam():
            self.preset = first.beam()
        if fset.beamcal.mode == "off":
            self._identity_beamcal(self.schedule.index(fset.beamcal), "off")
        if fset.fieldcal.mode == "off":
            self._no_rotation(self.schedule.index(fset.fieldcal))
        cond = self.condition
        bc = self.beamcal(cond)
        if bc is None:
            raise ScheduleError(f"no beam calibration for {cond.describe()}: run the Field setting first")
        self._set_column("the Field setting's steps skipped")
        self._check_z_cal()
        self.log(f"the Field setting's steps are skipped: the column set to {cond.describe()}, calibrated")

    def _execute(self, i: int, op) -> str:
        if isinstance(op, ColumnSetting):
            return self._column(i, op)
        self._set_magnification(f"step {i + 1}")  # whatever happened since: every step at the field size's
        if isinstance(op, BeamCalibrationStep):
            return self._beam_calibrate(i, op)
        if isinstance(op, FieldCalibrationStep):
            return self._field_calibrate(i, op)
        if isinstance(op, BeamCurrentStep):
            return self._beam_current(i, op)
        if isinstance(op, Exposure):
            return self._exposure(i, op)
        raise TypeError(f"unknown operation {type(op).__name__}")

    def _column(self, i: int, op: ColumnSetting) -> str:
        """A Field setting: the beam preset (Beam setting on), the field size (magnification, stage Z);
        the current in force is forgotten (another field size and beam)."""
        self.fset = self.schedule.field_of(op) or self.fset
        self.fs_name = op.field_size
        fs = self._need_field_size()
        if op.beam():
            self.hw.apply_preset(op.beam())
            self.preset = op.beam()
        self.current_pa = None
        self.current_map = None
        self._mag_set = None
        self._set_column(f"step {i + 1}")  # the focus follows on the calibration sample (Beam calibration)
        zc = self.z_cal
        wd = self._wd()
        self.log(f"step {i + 1}: field size {fs.name} (×{fs.magnification:g}), Z {zc:g} µm"
                 + ("" if wd is None else f", WD {wd:g} mm"))
        return (f"field {fs.name}, ×{fs.magnification:g} ({self.field:.4g} µm), beam {op.beam() or 'kept as is'}, "
                f"Z {zc:g} µm" + ("" if wd is None else f", WD {wd:g} mm"))

    def _beam_current(self, i: int, op: BeamCurrentStep) -> str:
        """The beam current by the step's mode (:data:`~easyebl.litho.schedule.CURRENT_MODES`): typed,
        measured at the centre, mapped, or measured at the centre with the saved map.  A measurement
        that fails asks the user: Retry (in the map: that point only), fall back (the map to the centre's
        current, the centre to the typed one), or Abort."""
        self.current_map = None  # a new current: the map (if any) is measured again, or the saved one used
        typed = lambda: self._typed_current(i, op)  # noqa: E731
        if op.mode == "typed":
            return typed()[0]
        back = ([(f"Use the typed value ({op.current_pa:g} pA) and continue", typed)] if op.current_pa > 0
                else [])
        text, cup = self._with_fallback(i, lambda: self._centre_current(i, op), back)
        if op.mode == "saved_map":
            m = self._use_saved_map(f"step {i + 1}")
            text += f"; saved {m.describe()}"
            if cup is not None:  # (a typed value: taken as the current at the map's 0 % point)
                text += self._scale_saved_map(i, m, *cup[1:])
        elif op.mode == "map" and cup is not None:  # (fallen back to the typed value: nothing to map against)
            m = self._with_fallback(i, lambda: self._map_current(i, op, *cup),  # (a point asks by itself)
                                    [("Use the centre current without a map and continue", lambda: None)])
            if m is not None:
                text += f"; {m.describe()}"
            else:
                text += "; no map (fell back)"
        return text

    def _scale_saved_map(self, i: int, m, cup: tuple, a: float) -> str:
        """The saved map *m* scaled to the current *a* (A) read at *cup*, wherever in the field the cup was found:
        the current in force is then the one at the map's 0 % point."""
        x, y = cup
        pa = a * 1e12
        ratio = pa / m.reference_from(pa, x, y)
        self.current_pa = self.measured_pa = pa / ratio
        self.log(f"step {i + 1}: {pa:.4g} pA measured at ({x:+.1f}, {y:+.1f}) µm, where the saved map is "
                 f"{100 * (ratio - 1):+.1f} %: {self.current_pa:.4g} pA at the map's 0 % point")
        if not m.covers(x, y):
            self.log(f"step {i + 1}: WARNING the cup is outside the saved map's points: the nearest point's value is "
                     "used, the dose is less certain (measure the current with the cup nearer the field centre)")
        self._emit("beam_current_reference", index=i, current_pa=self.current_pa)
        return f", {self.current_pa:.4g} pA at its 0 % point"

    def _typed_current(self, i: int, op: BeamCurrentStep) -> tuple:
        """The typed current in force: (text, None)."""
        self.current_pa = float(op.current_pa) if op.current_pa > 0 else None
        self.log(f"step {i + 1}: the beam current typed: {op.current_pa:g} pA")
        return f"typed: {op.current_pa:g} pA", None

    def _centre_current(self, i: int, op: BeamCurrentStep) -> tuple:
        """Measured in the Faraday cup at the field's centre: (text, (stage, cup centre, current A))."""
        from ..hal.picoammeter import format_current

        p = next((q for q in self.positions.values() if q.role == "faraday"), None)
        if p is None:
            raise ScheduleError("the Faraday cup's position is not recorded (Stage positions)")
        self._set_magnification(f"step {i + 1}")  # (a Retry does not start the step again)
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
        return (f"{format_current(a)} (cup centre {cx:+.2f}, {cy:+.2f} µm)",
                ((float(p.x), float(p.y)), (cx, cy), a))

    def _use_saved_map(self, label: str):
        """The beam current map saved for the field size in force corrects the following Exposures."""
        fs = self.fs_name
        m = self.current_maps.get(fs) if fs else None
        if m is None:
            raise ScheduleError(f"no beam current map saved for field size {fs or '?'}: measure one (Beam current: "
                                "Measure beam current map)")
        self.current_map = m
        self.log(f"{label}: the beam current map saved for field size {fs}" + (f" ({m.measured})" if m.measured else "")
                 + f": {m.describe()}")
        return m

    def _find_cup(self, i: int, width: float, pixels: int, cup: tuple, predicted: tuple, where: str) -> tuple:
        """(x, y) µm of the Faraday cup's centre in an image *width* wide (the cup's stage position *cup*,
        expected at *predicted* in the scan): found automatically, else clicked by the user (Esc aborts
        the run)."""
        from .faraday import FaradayCupError, find_cup_centre

        self._set_magnification(f"step {i + 1}")
        image, pix = self.hw.capture_image(width, int(pixels))
        self._cup_image = (image, pix)
        self._emit("beam_current_image", index=i, image=image, pixel_um=pix)
        try:
            return find_cup_centre(image, pix)
        except FaradayCupError as e:  # not found automatically: the user clicks the cup's centre
            self.log(f"step {i + 1}: the Faraday cup{where} was not found automatically ({e}): click its centre in "
                     "the SEM window")
            req = MarkRequest(f"step {i + 1} Faraday cup{where}", (0.0, 0.0), cup, predicted, width,
                              prompt=f"Step {i + 1}: the Faraday cup{where} was not found automatically – click the "
                                     "centre of its hole")
            got = self._pick(f"step {i + 1}", [req])
            if not got:
                raise RunAborted("Faraday cup centre not clicked") from e
            cx, cy = (float(v) for v in got[0])
            self.log(f"step {i + 1}: cup centre clicked at ({cx:+.2f}, {cy:+.2f}) µm in the field")
            return cx, cy

    def _map_current(self, i: int, op: BeamCurrentStep, stage0: tuple, centre: tuple, a0: float):
        """Map beam current: the stage moves the cup to an nx × ny grid of the field (through the stage →
        beam map), a full-field image finds it at each (else a click), the current is read there; the
        map (against the centre reading *a0*) corrects the following Exposures' dwell.  A point that fails
        asks the user: Retry (this point again, the ones measured are kept), no map (returns None), or Abort."""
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

        def point(k: int, gx: float, gy: float) -> tuple:
            """The cup's centre and the current with the cup at (gx, gy) of the field."""
            self._check()
            st = np.asarray(stage0, float) + binv @ (np.asarray(centre, float) - np.array([gx, gy]))
            self.move_stage(float(st[0]), float(st[1]))
            cx, cy = self._find_cup(i, field, op.map_pixels, stage0, (float(gx), float(gy)),
                                    f" (map point {k}/{nx * ny})")
            self._check()
            self.hw.show_cup((cx, cy), f"map {k}/{nx * ny}")
            try:
                a = float(self.hw.read_beam_current(cx, cy, float(op.settle_s), int(op.samples)))
            finally:
                self.hw.show_cup(None)
            if not a > 0:
                raise ScheduleError(f"map point {k}: the picoammeter reads no beam current in the Faraday cup at "
                                    f"({cx:+.1f}, {cy:+.1f}) µm")
            return cx, cy, a

        k = 0
        for gy in ys:
            row = []
            for gx in xs:
                k += 1
                got = self._with_fallback(i, lambda k=k, gx=gx, gy=gy: point(k, gx, gy),
                                          [("Use the centre current without a map and continue", lambda: None)],
                                          where=f"map point {k}/{nx * ny}")
                if got is None:
                    return None
                cx, cy, a = got
                if abs(gx) < 1e-9 and abs(gy) < 1e-9:  # the map's centre: the cup's current read again
                    self._emit("cup_current", index=i, current_pa=a * 1e12, where="map centre")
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
        # back to the cup at the centre (the map is measured: an error asks about this move only)
        self._guard(i, "the stage back to the Faraday cup", lambda: self.move_stage(*stage0))
        return m

    def _beam_calibrate(self, i: int, op: BeamCalibrationStep) -> str:
        """The beam calibration by the step's mode (:data:`~easyebl.litho.schedule.BEAMCAL_MODES`): off –
        the identity; stored – the field size's (nothing done at the sample); measure – a failure asks
        the user: Retry, Use Off (identity), or Abort."""
        if op.mode == "off":
            return self._identity_beamcal(i, "off")
        if op.mode == "stored":
            cond = self.condition
            bc = self.beamcal(cond)
            if bc is None:
                raise ScheduleError(f"no beam calibration stored for {cond.describe()}")
            self.log(f"step {i + 1}: the stored beam calibration for {cond.describe()}: {bc.describe()}")
            return f"stored: {bc.describe()}"
        if self.nominal_wd:  # (outside a schedule: nothing follows that could go on without one)
            return self._measure_beamcal(i)
        return self._with_fallback(i, lambda: self._measure_beamcal(i, op.auto_focus),
                                   [("Use Off (identity) and continue", lambda: self._identity_beamcal(i, "fell back"))])

    def _identity_beamcal(self, i: int, why: str) -> str:
        """The identity (the nominal beam) in force for the field size, this run only (not stored)."""
        from .beamcal import BeamCalibration

        cond = self.condition
        self.beamcals = [b for b in self.beamcals if not b.condition.matches(cond, preset=False)] + \
            [BeamCalibration(condition=cond)]
        self.log(f"step {i + 1}: beam calibration {why}: the identity (the nominal beam) for {cond.describe()}")
        return "off: the identity" if why == "off" else "fell back to Off: the identity"

    def _measure_beamcal(self, i: int, auto_focus: bool | None = None) -> str:
        """Measure as the field size says (its ``beamcal_config``; *auto_focus*: the schedule's instead of its own): focused on the calibration sample (at
        the chips' WD when they have heights), the grid imaged and fitted, reviewed."""
        from .beamcal import BeamCalError, measure_beam_calibration

        cfg = self._need_field_size().beamcal_config
        if auto_focus is not None:
            cfg = replace(cfg, auto_focus=bool(auto_focus))
        p = self._need_calibration_sample()
        x, y, zc = p.x, p.y, self.z_cal
        self._sharpest = None
        self._site = FocusSite(p.name, x, y)
        self._focus_as_last(i)
        self.move_stage(x, y, zc)
        z, target = self._focus_pass(i, cfg)
        self._set_magnification(f"step {i + 1}")
        cond = self.condition
        field = float(self.hw.field_um()) * float(cfg.image_fraction)
        self._emit("beamcal_start", index=i, position=(x, y, z), condition=cond, field_um=field,
                   pixels=int(cfg.pixels))

        def on_image(image, pixel_um):
            self._emit("beamcal_image", image=image, pixel_um=pixel_um)

        def on_progress(fraction, text):
            self._check()
            self._emit("beamcal_progress", fraction=float(fraction), text=str(text))

        try:
            res = measure_beam_calibration(self.hw, cfg, cond, self.log, self._check, on_image=on_image,
                                           on_progress=on_progress)
            self._magnification_kept(f"step {i + 1}", "the beam calibration")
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
        self._back_to_z_cal(i, x, y, z, target)
        return res.describe() + (f" (at WD {target:.4f} mm)" if target is not None else "")

    def _focus_pass(self, i: int, cfg) -> tuple:
        """Focused at :attr:`_site` (the stage there, at Z_cal): (the stage Z, the target WD) – in focus at the target
        (:meth:`target_wd`; None: none, at Z_cal where the focus was found)."""
        found = self._first_focus(i, cfg)
        target = self.target_wd()
        return (self.z_cal if target is None else self._focus_at_target(i, cfg, target, found)), target

    def _back_to_z_cal(self, i: int, x: float, y: float, z: float, target: float | None) -> None:
        """After a calibration at stage Z *z*: back at Z_cal, the focus at the target WD."""
        if target is None:
            return
        zc = self.z_cal
        self._check()
        if abs(z - zc) > 1e-6:  # (the calibration is done: an error asks about this move only)
            self._guard(i, "the stage back to Z_cal", lambda: self.move_stage(x, y, zc), ("retry", "abort"))
        self.hw.set_working_distance(round(target, 4))
        self.log(f"step {i + 1}: stage back at Z_cal {zc:.1f} µm, the focus at the {self._wd_name} {target:.4f} mm")

    def target_wd(self) -> float | None:
        """The WD the beam is calibrated at: the mean of the heights (WD2, or the mean of WD2x) of
        the chips the Field setting in force exposes (with enabled Exposures – also when only its
        steps run; heights recorded at Z_cal).  None: none of them has a height – the calibration
        stays at the focus found on the grid.  Outside a schedule: the field size's nominal WD."""
        if self.nominal_wd:
            fs = self.field_size
            return None if fs is None else float(fs.wd_mm)
        fset = self.fset
        wds = []
        for chip in (fset.chips if fset is not None else []):
            if not any(e.enabled for e in chip.exposures) or chip.height.problem():
                continue
            w = chip.height.wds()
            if w:
                wds.append(float(np.mean(w)))
        return float(np.mean(wds)) if wds else None

    @property
    def _wd_name(self) -> str:
        """What :meth:`target_wd` is, for the texts."""
        return "field size's nominal WD" if self.nominal_wd else "chips' WD"

    def focus_tolerance_mm(self) -> float:
        """How close the focus found must be to the target WD: a quarter of the depth of focus, at
        least FOCUS_TOL_FINE_STEPS fine-focus steps and FOCUS_TOL_DEFAULT_MM (a hand focus is not finer)."""
        dof = fine = None
        try:
            dof = self.hw.depth_of_focus_mm()
        except Exception:  # noqa: BLE001
            pass
        try:
            fine = self.hw.fine_focus_step_mm()
        except Exception:  # noqa: BLE001
            pass
        lo = max(FOCUS_TOL_DEFAULT_MM, FOCUS_TOL_FINE_STEPS * float(fine) if fine else 0.0)
        return max(lo, float(dof) / 4.0 if dof else 0.0)

    def _focus_as_last(self, i: int) -> None:
        """The focus to where :attr:`_site` was in focus last (:attr:`grid_focus`, :attr:`position_focus`), at
        Z_cal: the first focus starts close.  Not known: it stays."""
        s = self._site
        g = self.grid_focus if s.sample else self.position_focus.get(s.name)
        if not g:
            return
        wd = round(g["wd_mm"] + (self.z_cal - g["z_um"]) / 1000.0, 4)
        if 4.0 <= wd <= 60.0:
            self.hw.set_working_distance(wd)
            self.log(f"step {i + 1}: the focus at the {'calibration sample' if s.sample else s.name}'s last WD, {wd:.4f} mm")

    def _focus_at_target(self, i: int, cfg, target: float, found: float) -> float:
        """Bring the focus at :attr:`_site` to *target* (mm) from *found* (focused at Z_cal):
        the focus set to it, Z moved by the WD still missing, focused again – by auto focus
        near there (*cfg.auto_focus*; by hand when it fails; stigmated only when clearly less sharp than
        the first one), else by hand – until the focus found is
        within :meth:`focus_tolerance_mm` of it.  Not within *cfg.focus_iterations* tries: the next one is
        by hand, saying so, and it goes on.  Returns the stage Z there (µm)."""
        p = self._site
        zc = self.z_cal
        tol = self.focus_tolerance_mm()
        if abs(target - found) < tol:
            self.log(f"step {i + 1}: {p.short} in focus at WD {found:.4f} mm, within {tol * 1e3:.2f} µm of the "
                     f"{self._wd_name} {target:.4f} mm: calibrated at Z_cal")
            return zc
        n = max(1, int(getattr(cfg, "focus_iterations", 6)))
        auto = bool(getattr(cfg, "auto_focus", True))
        z = z1 = zc + (target - found) * 1000.0
        z_max = float(self.schedule.settings.max_z_change_um)
        self.log(f"step {i + 1}: the {self._wd_name} {target:.4f} mm ({p.short} in focus at {found:.4f} mm): Z moves to bring "
                 f"{'the calibration sample' if p.sample else 'it'} into focus there (tolerance {tol * 1e3:.2f} µm)")
        k = 0
        while True:
            k += 1
            self._check()
            if abs(z - z1) > z_max:  # (the tries do not end by themselves)
                raise ScheduleError(f"the search for the {self._wd_name} {target:.4f} mm has moved the stage Z by "
                                    f"{z - z1:+.0f} µm, more than the schedule allows ({z_max:g} µm): does the focus "
                                    "follow the stage Z?")
            # (an error asks about this move only: the focus found so far is kept)
            self._guard(i, "the stage to the focus height", lambda: self.move_stage(p.x, p.y, z), ("retry", "abort"))
            self.hw.set_working_distance(round(target, 4))
            late = k % (n + 1) == 0  # tried n times since the user was asked last
            text = (f"Step {i + 1}: focus and stigmate on {p.what} again ({p.name}, Z {z:.1f} µm, "
                    f"try {k}) – the focus is at the {self._wd_name} {target:.4f} mm and should be close – then "
                    "Continue.\n\nDo not move the stage Z.")
            if late:
                why = (f"the focus did not reach the {self._wd_name} {target:.4f} mm within {n} tries (last {found:.4f} mm, "
                       f"tolerance {tol * 1e3:.2f} µm)")
                self.log(f"step {i + 1}: WARNING {why}: asking for a focus by hand")
                text = f"{why[0].upper() + why[1:]}.  Continue goes on trying from this focus.\n\n{text}"
            found = self._ask_focus(i, cfg, text, z, auto="near" if auto and not late else "")
            err = target - found
            self.log(f"step {i + 1}: try {k}: Z {z:.1f} µm, in focus at WD {found:.4f} mm "
                     f"({err * 1e3:+.2f} µm from {target:.4f} mm)")
            if abs(err) < tol:
                self.log(f"step {i + 1}: in focus at WD {found:.4f} mm with Z {z:.1f} µm "
                         f"(Z_cal {zc:+.1f} → {z - zc:+.1f} µm)")
                return z
            z += err * 1000.0

    def _auto_focus(self, i: int, how: str) -> str | None:
        """Auto focus and stigmation (*how* "far"), or the focus only, near the present WD ("near"); None:
        done, else why not."""
        far = how == "far"
        self._emit("auto_focus", index=i, far=far,
                   at="the calibration sample" if self._site is None or self._site.sample else self._site.what)
        try:
            r = self.hw.focus_far() if far else self.hw.focus_near(self._sharpest)
            why = None if r.ok else r.message
        except Exception as e:  # noqa: BLE001 - the user focuses by hand
            why = f"{type(e).__name__}: {e}"
        self._check()  # Abort cancels it
        if why is None:
            self.log(f"step {i + 1}: {r.summary()}")
            if self._sharpest is None:
                self._sharpest = r.sharpness
            return None
        self._need_link()
        self.log(f"step {i + 1}: WARNING auto focus{' / stigmation' if far else ''} failed ({why}): asking for a focus by hand")
        return why

    def _ask_focus(self, i: int, cfg, text: str, z_expected: float, auto: str = "") -> float:
        """Zoom in (*cfg.focus_magnification*), wait while the user focuses and stigmates by hand (*auto* "far" / "near":
        :meth:`_auto_focus` instead, the user only when it fails),
        back to the step's magnification; returns the WD in focus.  The stage Z should still be
        *z_expected*: moved (a nudge) – Z back there, a notice, and the focus asked again (at most
        :data:`Z_NUDGE_TRIES` prompts, then the step fails)."""
        mag = int(cfg.focus_magnification)
        prompt = text
        for k in range(1, Z_NUDGE_TRIES + 1):
            back = self.magnification
            self.hw.set_magnification(mag)
            try:
                why = self._auto_focus(i, auto) if auto else ""
                ok = why is None
                if not ok:
                    self._sharpest = None  # the next auto focus is the reference
                    self._emit("focus_request", index=i, position=self._site.name, magnification=mag)
                    ok = self.hw.ask_focus((f"Auto focus{' / stigmation' if auto == 'far' else ''} failed: "
                                            f"{why}.\n\n" if why else "") + prompt)
            finally:
                if back is not None:
                    self.field = float(self.hw.set_magnification(back))
            if not ok:
                raise RunAborted("focus cancelled")
            self._check()
            zr = self.hw.stage_z()
            if zr is None:
                raise ScheduleError("the stage Z cannot be read after the focus")
            if abs(zr - z_expected) <= max(self.tolerance, Z_MATCH_UM):
                break
            if k == Z_NUDGE_TRIES:
                raise ScheduleError(f"the stage Z changed during the focus {k} times in a row (last {zr:.1f} µm, "
                                    f"not {z_expected:.1f} µm): is the stage drifting?")
            # moved (a nudge): Z back, the focus found at the wrong height discarded – focused again
            self._move_z_back(zr, z_expected, f"Step {i + 1}: the stage Z moved to {zr:.1f} µm during the focus – "
                                              f"moved it back to {z_expected:.1f} µm; focus again (the last focus "
                                              "was at the wrong height).")
            prompt = (f"The stage Z had moved to {zr:.1f} µm: it is back at {z_expected:.1f} µm and that focus "
                      f"is discarded – focus and stigmate again.\n\n{text}")
        wd = self._wd()
        if wd is None:
            raise ScheduleError("the working distance cannot be read after the focus")
        wd = round(wd, 4)
        if not 4.0 <= wd <= 60.0:
            raise ScheduleError(f"the WD after the focus ({wd:g} mm) is outside 4–60 mm")
        focus = {"wd_mm": wd, "z_um": float(zr)}
        if self._site.sample:
            self.grid_focus = focus
            self._emit("grid_focus", focus=dict(focus))
        else:
            self.position_focus[self._site.name] = focus
            self._emit("position_focus", name=self._site.name, focus=dict(focus))
        return wd

    def _first_focus(self, i: int, cfg) -> float:
        """Zoom in at :attr:`_site` (None: the calibration sample) at Z_cal: auto focus and stigmation (*cfg.auto_focus*), by hand when
        they fail or are off; returns the WD in focus."""
        auto = bool(getattr(cfg, "auto_focus", True))
        if self._site is None:
            c = self.cal_position
            self._site = FocusSite(c.name, c.x, c.y)
        p = self._site
        z, zc = self.hw.stage_z(), self.z_cal
        if z is None or zc is None:
            raise ScheduleError("the stage Z or the field size's Z is not known")
        if abs(z - zc) > max(self.tolerance, Z_MATCH_UM):
            self._move_z_back(z, zc, f"Step {i + 1}: the stage Z was {z:.1f} µm, not the field size's Z {zc:.1f} "
                                     f"µm – moved it to {zc:.1f} µm before the focus on {p.what}.")
        self.log(f"step {i + 1}: ×{int(cfg.focus_magnification):g} on {p.name!r}: "
                 + ("auto focus and stigmation" if auto else "focus and stigmate by hand"))
        wd = self._ask_focus(i, cfg, f"Step {i + 1}: focus and stigmate on {p.what} ({p.name}, "
                                     f"×{int(cfg.focus_magnification):,}) – then Continue.\n\nDo not move the "
                                     "stage Z: the chip heights are WDs at this Z.  (A. F. and A. Stig in the SEM window "
                                     "work meanwhile.)", self.z_cal, auto="far" if auto else "")
        self.log(f"step {i + 1}: {p.short} in focus at WD {wd:g} mm")
        return wd

    # ---------------------------------------------------------------- field calibration
    def _field_calibrate(self, i: int, op: FieldCalibrationStep) -> str:
        """The field calibration by the step's mode (:data:`~easyebl.litho.schedule.FIELDCAL_MODES`): off – no
        rotation; stored – the field size's; measure – a failure asks the user: Retry, use the stored one (when
        there is one; not outside a schedule), or Abort."""
        if op.mode == "off" and not self.alone:
            return self._no_rotation(i)
        if op.mode == "stored" and not self.alone:
            return self._stored_fieldcal(i)
        auto = None if self.alone else op.auto_focus
        stored = self._stored_fieldcals.get(self.fs_name) or self.calibration
        if self.alone or stored is None or not stored.valid_for(self.condition):
            return self._guard(i, "", lambda: self._measure_fieldcal(i, auto), ("retry", "abort"))

        def fall_back():
            z, zc = self.hw.stage_z(), self.z_cal
            if z is None or abs(z - zc) > max(self.tolerance, Z_MATCH_UM):  # (left where it was focused)
                x, y = self.hw.read_stage()[:2]
                self.move_stage(x, y, zc)
            return self._stored_fieldcal(i)

        return self._with_fallback(i, lambda: self._measure_fieldcal(i, auto),
                                   [("Use the stored field calibration and continue", fall_back)])

    def _no_rotation(self, i: int) -> str:
        """No rotation between stage and beam (the stage mirror only) for the field size, this run only (not stored)."""
        if self.calibration is not None:
            self._stored_fieldcals.setdefault(self.fs_name, self.calibration)
        cond = self.condition
        self.calibration = FieldCalResult.typed_rotation(0.0, self.axes, cond, float(self.field or 0.0))
        self.log(f"step {i + 1}: field calibration off: no rotation for {cond.describe()}")
        return "off: no rotation"

    def _stored_fieldcal(self, i: int) -> str:
        """The field size's stored field calibration in force."""
        cond = self.condition
        cal = self._stored_fieldcals.pop(self.fs_name, None) or self.calibration
        if cal is None or not cal.valid_for(cond):  # (an Exposure says no; only the steps may be run without one)
            self.log(f"step {i + 1}: WARNING no field calibration stored for {cond.describe()}")
            return "none stored"
        self.calibration = cal
        self.log(f"step {i + 1}: the stored field calibration for {cond.describe()}: {cal.describe(self.axes)}")
        self._check_cal_wd(i, "the stored field calibration", cal, self.target_wd())
        return f"stored: {cal.describe(self.axes)}"

    def _check_cal_wd(self, i: int, what: str, cal, wd: float | None) -> None:
        """Warns when calibration *cal* was measured at another WD than *wd* (its scale and shear change with it)."""
        at = getattr(getattr(cal, "condition", None), "wd_mm", None)
        if at is not None and wd is not None and abs(float(at) - float(wd)) > WD_TOLERANCE_MM:
            self.log(f"step {i + 1}: WARNING {what} was measured at WD {at:.3f} mm, {abs(at - wd):.3f} mm from "
                     f"{wd:.3f} mm used now: scale and shear change with the WD")

    def _beside_cup(self, i: int, p, cfg) -> tuple:
        """With the stage at the Faraday cup *p*: a full-field image finds the hole; when the view at the focus
        magnification would show any of it the stage is moved to bring the rim there, checked in another image
        and corrected once.  Returns (the stage X, Y with the hole at the field's centre, the X, Y to focus at,
        None or why the view there may still show the hole)."""
        from .faraday import FaradayCupError, clear_of_cup, cup_radius, find_cup_centre

        label = f"step {i + 1}"
        mag = int(cfg.focus_magnification)
        self._set_magnification(label)
        width = float(self.hw.field_um())
        here = np.array([float(p.x), float(p.y)])
        self.log(f"{label}: imaging {width:.4g} µm to find the Faraday cup's hole")
        hole = self._find_cup(i, width, CUP_VIEW_PIXELS, (float(p.x), float(p.y)), (0.0, 0.0), "")
        self._check()
        image, pix = self._cup_image
        cond = self.condition
        bc = self.beamcal(cond)
        to_stage = np.linalg.inv(self.stage_to_beam(cond)[0])  # (a feature moves by −B·Δs)

        def true_um(xy):
            return np.asarray(xy, float) if bc is None else np.asarray(bc.to_bcs(np.array([xy], float)), float)[0]

        c = true_um(hole)
        centre = here + to_stage @ c
        got = cup_radius(image, pix, hole)
        if got is None:
            return tuple(map(float, centre)), tuple(map(float, centre)), "the edge of its hole was not found in the image"
        radius, level = got
        half = float(self.hw.field_at_1x_um()) / mag / math.sqrt(2.0)  # the view's half diagonal
        gap = max(CUP_CLEARANCE_UM, 2.0 * float(np.max(pix)), 0.1 * radius)
        need = radius + half + gap
        self.log(f"{label}: the hole at ({hole[0]:+.2f}, {hole[1]:+.2f}) µm in the field, radius {radius:.1f} µm")
        at = here
        if float(np.hypot(*c)) >= need:
            self.log(f"{label}: the view at ×{mag:,} is clear of the hole")
            return tuple(map(float, centre)), tuple(map(float, at)), None
        for k in range(2):
            d = float(np.hypot(*c))
            u = c / d if d > 1e-6 else np.array([1.0, 0.0])  # the hole pushed on the way it is off already,
            tries = [at + to_stage @ (c - need * v) for v in (u, -u, np.array([-u[1], u[0]]), np.array([u[1], -u[0]]))]
            at = next((t for t in tries if t.min() >= 0), tries[0])  # unless the stage would go below 0
            self.log(f"{label}: the stage to ({at[0]:.1f}, {at[1]:.1f}) µm, to focus beside the hole")
            self.move_stage(float(at[0]), float(at[1]), self.z_cal)
            self._check()
            image, pix = self.hw.capture_image(width, CUP_VIEW_PIXELS)
            if clear_of_cup(image, pix, half + 0.5 * gap, level):
                self.log(f"{label}: the view at ×{mag:,} is clear of the hole")
                return tuple(map(float, centre)), tuple(map(float, at)), None
            if k == 0:
                try:
                    c = true_um(find_cup_centre(image, pix))
                except FaradayCupError:
                    break
                centre = at + to_stage @ c
        return (tuple(map(float, centre)), tuple(map(float, at)),
                f"the view at ×{mag:,} beside its hole still shows some of it")

    def _measure_fieldcal(self, i: int, auto_focus: bool | None = None) -> str:
        """Measure as the field size says (its ``fieldcal_config``; *auto_focus*: the schedule's instead of its own):
        focused at its stage position as the beam calibration is (at the chips' WD; outside a schedule the nominal
        one), the images at known stage shifts taken there, fitted, reviewed."""
        label = f"step {i + 1}"
        cfg = self._fieldcal_cfg or self._need_field_size().fieldcal_config
        if auto_focus is not None:
            cfg = replace(cfg, auto_focus=bool(auto_focus))
        p = self._position(cfg.position, "field calibration")
        cup = p.role == "faraday"
        sample = p.role == "calibration"
        zc = self.z_cal
        self._set_magnification(label)  # (a Retry does not start the step again)
        self._sharpest = None
        self._site = FocusSite(p.name, p.x, p.y, "the rim of the Faraday cup's hole" if cup else
                               "the calibration sample" if sample else "the structure there",
                               "the rim" if cup else "the sample", sample)
        self._focus_as_last(i)
        self.move_stage(p.x, p.y, zc)
        self._check()
        x, y = float(p.x), float(p.y)
        if cup:
            (x, y), (self._site.x, self._site.y), why = self._beside_cup(i, p, cfg)
            if why:
                self.log(f"{label}: WARNING {why}: focus by hand")
                self._site.what += f" – {why}: zoom or pan to the rim in the SEM window –"
                cfg = replace(cfg, auto_focus=False)
        z, target = self._focus_pass(i, cfg)
        self._set_magnification(label)
        self.move_stage(x, y, z)
        cond = self.condition
        bc = self.beamcal(cond)
        if bc is None:
            self.log(f"{label}: WARNING no beam calibration for {cond.describe()} – the field calibration is measured "
                     "with the nominal beam")
        elif not bc.is_identity:
            self._check_cal_wd(i, "the beam calibration the images go through", bc, cond.wd_mm)
        n = len(shift_pattern(cfg.pattern, 1.0))
        self._emit("calibration_start", index=i, n=n, position=(x, y), condition=cond, field_um=self.field)

        def on_image(k, n, shift, image, reference):
            self._emit("calibration_image", k=k, n=n, shift=shift, image=image, reference=reference)

        try:
            res = measure_field_calibration(self.hw, cfg, (x, y), cond, self.log, self._check,
                                            self.axes, on_image=on_image, beamcal=bc)
            self._magnification_kept(label, "the field calibration")
        except FieldCalError as e:
            if e.result is None or self.review is None or not self.review(e.result):
                raise
            res = e.result
            self.log(f"{label}: WARNING the refused field calibration is used (override): {e}")
        else:
            if self.review is not None and not self.review(res):
                raise RunAborted("field calibration discarded")
        self.calibration = res
        self._stored_fieldcals.pop(self.fs_name, None)
        self._emit("calibration", result=res)
        self._back_to_z_cal(i, x, y, z, target)
        return res.describe(self.axes)

    def run_field_calibration(self, config: FieldCalConfig | None = None) -> str:
        """The field calibration of the schedule's field size outside a run (Field sizes…): as its step in a run,
        as if the chips were in focus at the field size's nominal WD, by *config* (None: the field size's own).
        The stage is parked afterwards.  Returns done / aborted / failed."""
        self.nominal_wd, self.alone = True, "field"
        self._fieldcal_cfg = config
        return self.run(0, only=(0, self.schedule.index(self.schedule.fields[0].fieldcal)))

    def run_beam_calibration(self) -> str:
        """The beam calibration of the schedule's field size outside a run (Field sizes…): its two first steps as in
        a run – the column set, the calibration measured and reviewed, the stage parked – as if the chips were
        in focus at the field size's nominal WD.  Returns done / aborted / failed."""
        self.nominal_wd, self.alone = True, "beam"
        return self.run(0, stop=2)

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
        got = self._pick(f"step {i + 1}", reqs)
        if got is None:
            raise RunAborted(f"{kind} cancelled")
        self._check()
        got = np.asarray(got, float).reshape(len(marks), 2)
        bcs = np.atleast_2d(fm.xcs_to_bcs(got))
        scs = stage + bcs @ np.linalg.inv(b).T
        dev = ", ".join(f"({d[0]:+.2f}, {d[1]:+.2f})" for d in scs - pred_scs)
        self.log(f"step {i + 1}: {kind} – markers off the prediction by {dev} µm (stage)")
        return scs

    def _measure_progressive(self, i: int, op: Exposure, marks: list, g: ChipTransform, nominal: ChipTransform,
                             stage, b, bc, kind: str) -> np.ndarray:
        """:meth:`_measure` one marker at a time, each predicted from the markers measured so far: the
        first from *g*; after one, *g* shifted by how far it was off; after two, the shift, rotation
        and uniform scale (on top of *g*'s stretch and shear); after three, the full affine (:func:`fit_chip`)."""
        ccs = np.array([m for _, m in marks], float).reshape(-1, 2)
        got: list = []
        now = g
        for j, (name, m) in enumerate(marks):
            if j == 1:
                now = g.copy()
                now.offset = g.offset + (got[0] - g.to_scs(ccs[0]))
            elif j >= 2:
                now, _ = fit_chip(ccs[:j], np.array(got), self.axes, base=g.linear)
            got.append(self._measure(i, op, [(name, m)], now, nominal, stage, b, bc, f"{kind}, {name}")[0])
        return np.array(got)

    def _global_align(self, i: int, op: Exposure, g: ChipTransform, nominal: ChipTransform, stage, b, bc):
        """Global Align, confirmed: every marker measured – the first pass one at a time, each
        predicted from the markers before it (:meth:`_measure_progressive`) – then all again
        (1 → 2 → 1 → 2), each later pass predicted from the one before.  The last two passes must agree within the Exposure's
        alignment tolerance, else ``ask_alignment``: repeat (one more pass, predicted from the last,
        compared with it – nothing starts over) / continue (an override) / abort.  Returns the chip
        map fitted to the mean of the last two passes."""
        ccs = np.asarray(op.global_markers, float)
        marks = [(f"global marker {j + 1}", m) for j, m in enumerate(op.global_markers)]
        tol = float(op.align_tolerance_um)
        prev = self._measure_progressive(i, op, marks, g, nominal, stage, b, bc, "Global Align")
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
            if ans in ("repeat", "continue"):  # (the stage can be moved while the question waits)
                self._check()
                now = np.asarray(self.hw.stage_position(), float)[:2]
                if not np.all(np.abs(now - stage) <= RESUME_STAGE_TOL_UM):
                    raise StageError(f"the stage was moved during Global Align: it is at ({now[0]:.1f}, {now[1]:.1f}) µm, "
                                     f"the markers were measured at ({stage[0]:.1f}, {stage[1]:.1f}) µm")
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
        lib = self.library
        reading = (op.path and not op.alignment_only and lib is not None and hasattr(lib, "is_loaded")
                   and not lib.is_loaded(op.path))
        field_um = self.field if self.field is not None else float(self.hw.field_um())
        with (self._busy_with(f"Reading {os.path.basename(op.path)}") if reading else contextlib.nullcontext()):
            flds = exposure_fields(op, lib)
        if not flds:
            raise ScheduleError("the Exposure has no fields")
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
        self._ensure_z_cal(i)
        cond = self.condition
        b, calibrated = self.stage_to_beam(cond)
        bc = self.beamcal(cond)
        if not calibrated:
            raise ScheduleError(f"no field calibration for {cond.describe()}: measure it (Calibration → Field "
                                "sizes…) or type its rotation there")
        if bc is None:
            raise ScheduleError(f"no beam calibration for {cond.describe()}: add a Beam calibration step or type it "
                                "(Field sizes…)")
        try:
            settings = scan_settings(self.schedule.vector_settings, self.hw.output_rate(), self.hw.max_output_rate())
            settings.beam_delay_s = self._delay_us() * 1e-6
        except ValueError as e:
            raise ScheduleError(str(e)) from e
        if op.alignment_only:
            params = None  # nothing is written
        else:
            if not self.current_pa or self.current_pa <= 0:
                raise ScheduleError("no beam current: measure it or type it (the Field setting's Beam current)")
            params = params_for_dose(op.dose_uC_cm2, op.step_nm * 1e-3, self.current_pa * 1e-12,
                                     self.schedule.settings, settings.rate, settings.min_point_samples,
                                     getattr(op, "order", None))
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
            self.log(f"step {i + 1}: streaming at {settings.rate / 1e6:.4g} MS/s ({1e6 / settings.rate:.3g} µs / sample)"
                     + (f", the blanker {settings.delay_samples} samples "
                        f"({settings.delay_samples / settings.rate * 1e6:.3g} µs) later than X / Y"
                        + (f", a run-in of {settings.run_in_samples} and a run-out of {settings.run_out_samples} "
                           "samples at each line" if settings.run_in_samples else "")
                        if settings.delay_samples else ""))
        n, written, skipped, failed = len(asg.order), 0, 0, 0

        def one(k_i, k):
            nonlocal g
            self._writing = False
            f = flds[k]
            self._set_magnification(f"step {i + 1}")
            self._emit("field", index=i, k=k_i, n=n, name=f.name, field=k, state="running", map=None)
            target = g.to_scs(np.asarray(f.centre_ccs, float))
            wd = chip.wd_at(f.centre_ccs)
            self.log(f"step {i + 1}: field {f.name} ({k_i + 1}/{n}): stage → ({target[0]:.2f}, {target[1]:.2f}) µm"
                     + (f", WD {wd:.4f} mm" if wd is not None else ""))
            where = f"field {f.name} ({k_i + 1}/{n})"
            align = op.global_align and k == asg.global_field
            marks = list(op.global_markers) if align else [asg.local[k]] if k in asg.local else []
            delta = np.zeros(2)
            again = False
            while True:  # (again: the pattern was outside the field – the stage moved, aligned again)
                stage = np.asarray(self.move_stage(float(target[0]), float(target[1])), float)
                if wd is not None:
                    if not 4.0 <= wd <= 60.0:
                        raise ScheduleError(f"field {f.name}: WD {wd:.3f} mm is outside 4–60 mm (the height map?)")
                    self.hw.set_working_distance(round(wd, 4))
                if align:
                    g = self._global_align(i, op, g, nominal, stage, b, bc)
                    g.step = i
                    self.chips[chip.name] = g
                    if g.rms_um is not None:
                        self.log(f"step {i + 1}: Global Align residuals rms {g.rms_um:.3f} µm")
                    self.log(f"step {i + 1}: chip {chip.name}: {g.describe(self.axes)}")
                    self._emit("alignment", chip=chip.name, transform=g.copy(), index=i)
                if k in asg.local:
                    m = asg.local[k]
                    near = g.copy()  # predicted with the offset measured before (the first time: none)
                    near.offset = g.offset + delta
                    scs = self._measure(i, op, [("local marker", m)], near, nominal, stage, b, bc, "Local marker")
                    delta = scs[0] - g.to_scs(np.asarray(m, float))
                fm = FieldMap.make(g, f.centre_ccs, stage, b, delta, bc)
                self.last_map = fm
                if op.alignment_only or not f.path:  # nothing to write (alignment only, Field 0)
                    self._emit("field", index=i, k=k_i, n=n, name=f.name, field=k, state="done", map=fm.copy(),
                               written=False)
                    return "aligned"
                with self._busy_with(f"Preparing {where}"):
                    pat = field_pattern(f, op, lib, fm, field_um)
                    fc = check_field(pat, fm, field_um)
                if fc.ok:
                    break
                target = self._out_of_field(i, f, k, where, pat, fc, g, stage, delta, b, bc, marks, field_um)
                if target is None:
                    self._emit("field", index=i, k=k_i, n=n, name=f.name, field=k, state="skipped", map=fm.copy(),
                               written=True)
                    return "skipped"
                again = True
                self._emit("field", index=i, k=k_i, n=n, name=f.name, field=k, state="running", map=None)
            if again:
                self.log(f"step {i + 1}: field {f.name}: inside the field now, {fc.room_um:.2f} µm to spare")
                self._emit("out_of_field", index=i, field=k, points=None)
            self.hw.clear_beam_monitor()  # the monitor shows this field's pattern only
            r = self._write(i, where, pat, fm, params, settings)
            self._emit("field", index=i, k=k_i, n=n, name=f.name, field=k, state=r, map=fm.copy(), written=True)
            return r

        for k_i, k in enumerate(asg.order):
            self._check()
            f = flds[k]
            where = f"field {f.name} ({k_i + 1}/{n})"
            self._link_ok(i, where)
            # the stage's motors stay on from its move to the field's centre until the field is written, skipped or
            # aborted – also while an error or an alignment waits for the user: released, the stage can slide
            # after its position was read (S-3000, 2026-12-16: 10 µm once)
            self.hw.hold_stage(True)
            try:
                r = self._guard(i, where, lambda: one(k_i, k), written=lambda: self._writing)
            finally:
                try:
                    self.hw.hold_stage(False)
                except Exception as e:  # noqa: BLE001 - the field's result stands
                    self.log(f"WARNING {where}: the stage's motors were not released ({type(e).__name__}: {e})")
            if r == _IGNORED:
                failed += 1
                self._emit("field", index=i, k=k_i, n=n, name=f.name, field=k, state="failed", map=None,
                           written=self._writing)
                continue
            written += r == "done"
            skipped += r == "skipped"
        if op.alignment_only:
            return f"aligned (chip {chip.name})" + (f", {failed} field(s) failed (ignored)" if failed else "")
        return (f"{written} of {n} field(s) exposed" + (f", {skipped} skipped" if skipped else "")
                + (f", {failed} failed (ignored)" if failed else ""))

    @staticmethod
    def _refield(pat, f, g, delta, b, bc, marks, field_um: float) -> tuple:
        """Where the stage brings a pattern that is outside the field back into it: (stage position, its
        :class:`FieldCheck` there, "" or why not).  The offset measured goes to the stage (the beam shift is
        zero); with less than :data:`REFIELD_ROOM_UM` left so, the pattern's bounding box is centred."""
        on = g.to_scs(np.asarray(f.centre_ccs, float)) + delta  # where the field's centre is on the stage

        def at(stage):
            fm = FieldMap.make(g, f.centre_ccs, stage, b, delta, bc)
            return fm, check_field(pat, fm, field_um)

        target = on
        fm, fc = at(on)
        if fc.room_um < REFIELD_ROOM_UM:
            t, fm1, fc1 = on, fm, fc
            for _ in range(5):  # (more than once: the beam calibration may be nonlinear)
                x0, y0, x1, y1 = fc1.bbox_xcs
                mid = np.ravel(fm1.xcs_to_bcs(np.array([(x0 + x1) / 2, (y0 + y1) / 2])) - fm1.xcs_to_bcs(np.zeros(2)))
                t = t + np.linalg.solve(b, mid)
                fm1, fc1 = at(t)
            if fc1.room_um > fc.room_um:
                target, fm, fc = t, fm1, fc1
        why = ""
        if not fc.ok:
            why = f"it is too large for the field: centred, it is still {-fc.room_um:.2f} µm outside"
        elif marks:
            m = np.atleast_2d(fm.apply(np.asarray(marks, float).reshape(-1, 2) - np.asarray(f.centre_ccs, float)))
            if np.any(np.abs(m) > field_um / 2.0):
                why = "an alignment marker would then be outside the field"
        return target, fc, why

    def _out_of_field(self, i: int, f, k: int, where: str, pat, fc, g, stage, delta, b, bc, marks: list,
                      field_um: float):
        """The pattern of a field is outside the field of view: None – the field is skipped – or the stage
        position to try again at.  Aborts the run (``RunAborted``) when the policy or the user says so."""
        msg = f"step {i + 1}, field {f.name}: {fc.message()}"
        self.log("WARNING " + msg)
        self._emit("out_of_field", index=i, field=k, points=fc.outside_fcs + np.asarray(f.centre_ccs, float))
        policy = self.schedule.settings.on_out_of_field
        if policy == "skip":
            return None
        ans = "abort"
        if policy == "ask":
            target, there, why = self._refield(pat, f, g, delta, b, bc, marks, field_um)
            d = target - stage
            if why:
                text = f"Moving the stage does not help: {why}."
            else:
                text = (f"Retry moves the stage by ({d[0]:+.1f}, {d[1]:+.1f}) µm to take up the offset: the pattern then "
                        f"fits with about {there.room_um:.1f} µm to spare. "
                        + ("The markers are then aligned again, starting from this alignment." if marks else
                           "This field has no markers: its position then relies on the stage's accuracy."))
            ans = self.hw.ask_out_of_field(f"{where[:1].upper()}{where[1:]} (step {i + 1}): {fc.message()}.\n\n{text}\n\n"
                                           "The vertices outside are the red dots in the Litho view.", not why)
            self._check()
            if ans == "skip":
                return None
            if ans == "retry" and not why:
                self.log(f"step {i + 1}: {where}: the stage moves by ({d[0]:+.2f}, {d[1]:+.2f}) µm to take up the offset"
                         + (", then aligned again" if marks else ""))
                return target
        raise RunAborted("pattern outside the field of view")

    def _write(self, i: int, where: str, pat, fm: FieldMap, params, settings) -> str:
        self._check()
        text = f"Compiling {where}: {_count_text(len(pat))} shapes"

        last = [None]

        def compiled(fraction, stage):
            self._check()  # Abort stops the compile
            if fraction >= 1.0:
                self._idle()  # compiled: streaming next
            else:
                self._busy(text, stage, fraction, force=stage != last[0])  # a new stage: always shown
                last[0] = stage

        self._set_magnification(f"step {i + 1}")  # compiled for the field at this magnification …
        self._busy(text, "", 0.0)
        self.hw.compile_progress = compiled
        self.hw.before_stream = lambda: self._set_magnification(f"step {i + 1}")  # … and written at it
        self._writing = True  # from here on part of the field may be written
        try:
            rep = self._expose(i, where, lambda: self.hw.expose(pat, params, fm, settings), settings.rate)
        finally:
            self.hw.compile_progress = self.hw.before_stream = None
            self._idle()
        line = stream_summary(getattr(rep, "info", None), settings.rate)
        if line:
            self.log(f"step {i + 1}: {line}")
        self._emit("exposed", index=i, report=rep)
        if (isinstance(rep, dict) and rep.get("aborted")) or getattr(rep, "aborted", False):
            raise RunAborted("exposure aborted")
        return "done"

    def _expose(self, i: int, where: str, write: Callable, rate: float):
        """``write()``; when its output ran dry part way (the error has a ``resume_point``) the user decides:
        Resume writes the rest from there, the other answers as for every error."""
        at = np.asarray(self.hw.stage_position(), float)[:2]
        while True:
            try:
                return write()
            except Exception as e:  # noqa: BLE001
                point = getattr(e, "resume_point", None)
                if point is None or self._abort.is_set():
                    raise
                text = point.describe()
                line = stream_summary(point.info, rate)
                self.log(f"step {i + 1}, {where}: {text}" + (f"; {line}" if line else ""))
                ans = self._ask_error(i, e, where, ("resume",) + ERROR_CHOICES, True, resume=text)
                if ans != "resume":
                    raise _Answered(e, ans) from e
            self._check()
            self._link_ok(i, where)
            now = np.asarray(self.hw.stage_position(), float)[:2]
            if not np.all(np.abs(now - at) <= RESUME_STAGE_TOL_UM):
                raise StageError(f"the stage is at ({now[0]:.1f}, {now[1]:.1f}) µm now, the field was written at "
                                 f"({at[0]:.1f}, {at[1]:.1f}) µm: not resumed, the rest would not line up")
            self._emit("resumed", index=i)
            self.log(f"step {i + 1}, {where}: resumed at {point.start / rate:.3f} s")
            write = partial(self.hw.resume_exposure, point)

    def _hw_move(self, *target):
        """The hardware's move (it asks Retry / Abort itself when it fails); its notes to the log."""
        try:
            return self.hw.move_stage(*target)
        finally:
            for t in self.hw.move_notes():
                self.log(t)

    def move_stage(self, x: float, y: float, z: float | None = None, z_limit: bool = True) -> tuple:
        """Move and check the position the move ended with (its own last reading – no second read)
        against the target: ``StageError`` when X or Y is off by more than the tolerance; returns
        that (x, y).  *z* None: Z stays.  A Z move larger than the schedule's ``max_z_change_um`` is
        refused (``StageError``) before anything moves (*z_limit* False: not – the column set to the
        field size's Z)."""
        if z is None:
            pos = self._hw_move(float(x), float(y))
        else:
            z = float(z)
            if z < 0:
                raise StageError(f"stage Z {z:.1f} µm is below 0 (Z_cal wrong?)")
            z0 = self.hw.stage_z()
            if z0 is None:
                raise StageError("the stage Z is not known")
            limit = float(self.schedule.settings.max_z_change_um)
            if z_limit and abs(z - z0) > limit:
                raise StageError(f"Z would move by {z - z0:+.1f} µm (from {z0:.1f} to {z:.1f}), more than the "
                                 f"schedule allows ({limit:g} µm): check Z_cal")
            pos = self._hw_move(float(x), float(y), z)
            zr = self.hw.stage_z()
            if zr is None or abs(zr - z) > max(self.tolerance, 1.0):
                raise StageError(f"the stage Z reads {zr} µm after the move, not {z:.1f}")
        if pos is None:  # (hardware that does not report where the move ended)
            pos = self.hw.read_stage()
        if pos is None:
            raise StageError("the stage position is not known after the move")
        pos = (float(pos[0]), float(pos[1]))
        err = max(abs(pos[0] - x), abs(pos[1] - y))
        if err > self.tolerance:
            raise StageError(f"the stage is at ({pos[0]:.2f}, {pos[1]:.2f}) µm, {err:.2f} µm from the target "
                             f"({x:.2f}, {y:.2f}) (tolerance {self.tolerance:g} µm per axis)")
        return pos
