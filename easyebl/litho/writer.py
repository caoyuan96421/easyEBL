"""High-level lithography: pattern + doses → compiled vector-scan job → DAQ."""
from __future__ import annotations

from dataclasses import dataclass, field, replace
import contextlib
import math
import time
from typing import Callable, Sequence

import numpy as np

from ..core.calibration import FieldCalibration
from ..core.transforms import AffineTransform
from . import dose as dosemod
from .compiler import CompiledJob, CompileStats, ExposureRun, VectorScanCompiler, VectorScanSettings
from .fill import line_points, raster_fill
from .geometry import Dot, Pattern, Polygon, Polyline

__all__ = ["ExposureParameters", "LithoWriter", "ExposureReport", "build_runs", "order_elements", "STEP_WARN_RATIO"]

#: the point step actually written is this many times off the nominal one (either way): a warning
STEP_WARN_RATIO = 2.0


@dataclass
class ExposureParameters:
    beam_current_a: float = 100e-12
    area_dose_uC_cm2: float = 300.0
    line_dose_pC_cm: float = 1000.0
    dot_dose_fC: float = 10.0
    area_step_um: float = 0.02
    line_step_um: float = 0.01
    fill_direction: str = "x"
    serpentine: bool = False
    grid_origin_um: tuple = (0.0, 0.0)
    order: str = "as_is"  # as_is | nearest | kind (dots, lines, areas)
    #: the DAC's sample rate (S/s): every point's dwell is a whole number of samples (at least
    #: *min_samples*) and the point step is scaled so the dose stays exact – area: step ∝ √dwell,
    #: line: step ∝ dwell; a dot's dose is rounded.  None: the nominal step and the exact dwell.
    sample_rate: float | None = None
    min_samples: int = 1
    #: the beam current across the field (:class:`~easyebl.litho.currentmap.CurrentMap`): the compiled
    #: samples corrected point by point (whole samples, the step kept); None: no correction
    current_map: object = None

    def area_dwell(self, factor: float = 1.0) -> float:
        return dosemod.area_dwell_s(self.area_dose_uC_cm2, self.area_step_um, self.beam_current_a) * factor

    def line_dwell_per_um(self, factor: float = 1.0) -> float:
        """Dwell per µm of line length (multiply by point spacing)."""
        return dosemod.line_dwell_s(self.line_dose_pC_cm, 1.0, self.beam_current_a) * factor

    def dot_dwell(self, factor: float = 1.0) -> float:
        """A dot's dwell (whole samples with *sample_rate*: its dose rounded)."""
        return self._samples(dosemod.dot_dwell_s(self.dot_dose_fC, self.beam_current_a) * factor)[1]

    def _samples(self, t: float) -> tuple:
        """(samples, dwell) of the dwell *t* rounded to the nearest whole number of samples (≥ min)."""
        if not self.sample_rate or t <= 0:
            return None, t
        n = max(int(self.min_samples), int(round(t * self.sample_rate)))
        return n, n / self.sample_rate

    def area_point(self, factor: float = 1.0) -> tuple:
        """(point step µm, dwell s, samples | None) of an area at dose factor *factor*: the nominal step's
        dwell rounded to whole samples, the step scaled (√) so the area dose stays exact."""
        t0 = self.area_dwell(factor)
        n, t = self._samples(t0)
        return (self.area_step_um * math.sqrt(t / t0) if n else self.area_step_um), t, n

    def line_point(self, factor: float = 1.0) -> tuple:
        """(point step µm, dwell s, samples | None) of a line at *factor*: the nominal step's dwell rounded
        to whole samples, the step scaled (linearly) so the line dose stays exact."""
        t0 = self.line_dwell_per_um(factor) * self.line_step_um
        n, t = self._samples(t0)
        return (self.line_step_um * t / t0 if n else self.line_step_um), t, n

    def step_ratios(self, factors) -> tuple:
        """(lowest, highest) written ÷ nominal point step over the area / line dose *factors* (> 0)."""
        r = [self.area_point(f)[0] / self.area_step_um for f in factors if f > 0]
        return (min(r), max(r)) if r else (1.0, 1.0)


@dataclass
class ExposureReport:
    stats: CompileStats
    aborted: bool
    samples_written: int
    elapsed_s: float
    deposited_charge_c: float = float("nan")  # filled by callers that can measure it
    info: dict = field(default_factory=dict)


def _start_point(e) -> np.ndarray:
    if isinstance(e, Dot):
        return np.array([e.x, e.y])
    return np.asarray(e.points[0], float)


def order_elements(elements: list, mode: str = "as_is", start=(0.0, 0.0)) -> list:
    if mode == "as_is":
        return list(elements)
    if mode == "kind":
        rank = {"dot": 0, "line": 1, "area": 2}
        return sorted(elements, key=lambda e: rank[e.kind])
    if mode == "nearest":
        if not elements:
            return []
        pts = np.array([np.mean(np.atleast_2d(e.points), axis=0) for e in elements])
        left = np.ones(len(elements), bool)
        cur = np.asarray(start, float)
        out = []
        for _ in range(len(elements)):
            d = np.hypot(*(pts - cur).T)
            d[~left] = np.inf
            i = int(np.argmin(d))
            left[i] = False
            out.append(elements[i])
            cur = pts[i]
        return out
    raise ValueError("order must be 'as_is', 'nearest' or 'kind'")


def build_runs(pattern: Pattern, params: ExposureParameters, transform: AffineTransform | None = None) -> list:
    """Convert a pattern into exposure runs (fill/discretise + dwell per point).

    *transform* (design → field, e.g. from marker alignment) is applied to the
    exposure **points** after filling, so the fill grid stays aligned with the
    design and only the placement changes.
    """
    runs: list = []
    els = order_elements(list(pattern), params.order)
    t = transform if transform is not None and not transform.is_identity() else None
    for idx, e in enumerate(els):
        if e.dose_factor == 0:
            continue
        if isinstance(e, Polygon):
            step, dw, _ = params.area_point(e.dose_factor)
            fill = raster_fill(
                e,
                step,
                direction=params.fill_direction,
                serpentine=params.serpentine,
                origin_um=params.grid_origin_um,
            )
            for r in fill.runs:
                pts = t.apply(r) if t else r
                runs.append(ExposureRun(pts, np.full(len(r), dw), idx, "area"))
        elif isinstance(e, Polyline):
            step, dw, n = params.line_point(e.dose_factor)
            lp = line_points(e, step)
            pts = t.apply(lp.points) if t else lp.points
            # whole samples: every point the same dwell (the line's ends fitted: its dose within a point)
            dwell = np.full(len(lp.points), dw) if n else lp.spacing_um * params.line_dwell_per_um(e.dose_factor)
            runs.append(ExposureRun(pts, dwell, idx, "line"))
        elif isinstance(e, Dot):
            p = np.array([[e.x, e.y]])
            runs.append(ExposureRun(t.apply(p) if t else p, np.array([params.dot_dwell(e.dose_factor)]), idx, "dot"))
        else:  # pragma: no cover
            raise TypeError(f"unsupported element {type(e).__name__}")
    return runs


class LithoWriter:
    """Expose patterns through a DAQ handle."""

    def __init__(self, handle, calibration: FieldCalibration, settings: VectorScanSettings | None = None):
        self.handle = handle
        self.calibration = calibration
        self.settings = settings or VectorScanSettings()

    def compile(
        self,
        pattern: Pattern,
        params: ExposureParameters,
        transform: AffineTransform | None = None,
        check: bool = True,
    ) -> CompiledJob:
        if params.sample_rate is None:  # whole samples at the rate streamed: the step scaled
            params = replace(params, sample_rate=self.settings.rate, min_samples=self.settings.min_point_samples)
        runs = build_runs(pattern, params, transform)
        return VectorScanCompiler(self.calibration, self.settings).compile(runs, check=check,
                                                                         current_map=params.current_map)

    def expose_job(
        self,
        job: CompiledJob,
        progress: Callable[[float], None] | None = None,
        timeout: float = 0.0,
    ) -> ExposureReport:
        total = max(1, job.stats.total_samples)
        cb = (lambda n: progress(min(1.0, n / total))) if progress else None
        t0 = time.perf_counter()
        with self._external_scan():
            res = self.handle.run_stream(job.settings.rate, job.chunks(), progress=cb, timeout=timeout)
        return ExposureReport(job.stats, res.aborted, res.samples_written, time.perf_counter() - t0)

    @contextlib.contextmanager
    def _external_scan(self):
        """The SEM on external scan (the DAQ's X / Y) for the stream: claimed on this handle (the HAL
        blanks the beam before switching) and released after it – also when it fails – unless it is
        on already (e.g. a lease with ``external_control=True``).  Without external-control lines in
        the DAQ configuration nothing is switched."""
        h = self.handle
        if not getattr(h, "has_external_control", False) or h.external_control is True:
            yield
            return
        h.set_external_control(True)
        try:
            if h.external_control is not True:
                raise RuntimeError("the SEM could not be switched to external scan: not exposing")
            yield
        finally:
            h.release("external_control")

    def expose(
        self,
        pattern: Pattern,
        params: ExposureParameters,
        transform: AffineTransform | None = None,
        progress: Callable[[float], None] | None = None,
        timeout: float = 0.0,
    ) -> ExposureReport:
        return self.expose_job(self.compile(pattern, params, transform), progress, timeout)

    # -------------------------------------------------------------- shortcuts
    def write_polygon(self, polygon: Polygon, params: ExposureParameters, **kw) -> ExposureReport:
        return self.expose(Pattern([polygon]), params, **kw)

    def write_lines(self, lines: Sequence[Polyline], params: ExposureParameters, **kw) -> ExposureReport:
        return self.expose(Pattern(list(lines)), params, **kw)

    def write_dots(self, dots: Sequence[Dot], params: ExposureParameters, **kw) -> ExposureReport:
        return self.expose(Pattern(list(dots)), params, **kw)
