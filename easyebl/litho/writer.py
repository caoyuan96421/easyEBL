"""High-level lithography: pattern + doses → compiled vector-scan job → DAQ."""
from __future__ import annotations

from dataclasses import dataclass, field, replace
import contextlib
import math
import threading
import time
from typing import Callable, Sequence

import numpy as np

from ..core.calibration import FieldCalibration
from ..core.transforms import AffineTransform
from . import dose as dosemod
from .compiler import CompiledJob, CompileStats, RunTable, VectorScanCompiler, VectorScanSettings
from .fill import line_points, raster_spans, span_points
from .geometry import Dot, Pattern, Polygon, Polyline, element_sizes

__all__ = ["ExposureParameters", "LithoWriter", "ExposureReport", "build_runs", "build_table", "order_elements",
           "ORDERS", "order_mode", "entry_exit", "shot_points", "element_bounds", "STEP_WARN_RATIO"]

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
    order: str = "least_travel"  # the shapes' writing order in a field: see ORDERS / order_elements
    #: the DAC's sample rate (S/s): every point's dwell is a whole number of samples (at least
    #: *min_samples*) and the point step is scaled so the dose stays exact – area: step ∝ √dwell,
    #: line: step ∝ dwell; a dot's dose is rounded.  None: the nominal step and the exact dwell.
    sample_rate: float | None = None
    min_samples: int = 1
    #: the beam current across the field (:class:`~easyebl.litho.currentmap.CurrentMap`): the compiled
    #: samples corrected point by point (whole samples, the step kept); None: no correction
    current_map: object = None

    def ordered(self, elements) -> list:
        """*elements* in the writing order (:attr:`order`, the area fill's direction)."""
        return order_elements(list(elements), self.order, direction=self.fill_direction,
                              serpentine=self.serpentine)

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


#: the writing orders of the shapes in a field: mode → label
ORDERS = {
    "least_travel": "Least travel",
    "as_is": "As in file",
    "y": "By Y position (CCS)",
    "size": "By size",
    "dose": "By dose factor",
    "layer": "By layer",
}
_ALIASES = {"nearest": "least_travel", "kind": "size"}  # older names
#: shapes whose sizes differ by less than this factor are one size (By size: least travel among them)
SIZE_BIN = 1.05


def order_mode(mode: str) -> str:
    """The order *mode* (an older name mapped); ValueError when unknown."""
    m = _ALIASES.get(mode, mode)
    if m not in ORDERS:
        raise ValueError(f"order must be one of {', '.join(ORDERS)} (not {mode!r})")
    return m


def entry_exit(elements: list, direction: str = "x", serpentine: bool = False) -> tuple:
    """((N, 2) where the beam starts each element, (N, 2) where it leaves it), field µm: a dot its point;
    a line its first / last point; an area (scan lines along *direction*, bottom-left first) the corner
    of its first line, and the far corner of its last one (serpentine: that line's middle)."""
    n = len(elements)
    b = element_bounds(elements)
    ent = b[:, :2].copy()
    ext = b[:, 2:].copy()
    if serpentine:
        c = 1 if direction == "x" else 0  # the axis along the scan lines: its middle
        ext[:, 1 - c] = 0.5 * (b[:, 1 - c] + b[:, 3 - c])
    for k in range(n):
        e = elements[k]
        if isinstance(e, Polyline):
            ent[k], ext[k] = e.points[0], e.points[-1]
    return ent, ext


def _least_travel(ent: np.ndarray, ext: np.ndarray, start) -> np.ndarray:
    """Greedy shortest jumps: from *start*, always the element whose entry is nearest the beam (where
    the last one left it).  A k-d tree of the entries, rebuilt as they are used up."""
    n = len(ent)
    out = np.empty(n, np.int64)
    if n <= 1:
        out[:] = np.arange(n)
        return out
    from scipy.spatial import cKDTree

    left = np.ones(n, bool)
    idx = np.arange(n)
    tree = cKDTree(ent)
    cur = np.asarray(start, float)
    for t in range(n):
        if (n - t) * 4 < len(idx) and len(idx) > 64:
            idx = idx[left[idx]]
            tree = cKDTree(ent[idx])
        k = 8
        while True:
            k = min(k, len(idx))
            _, j = tree.query(cur, k)
            c = idx[np.atleast_1d(j)]
            ok = left[c]
            if ok.any():
                i = int(c[ok.argmax()])
                break
            k *= 8
        left[i] = False
        out[t] = i
        cur = ext[i]
    return out


def _grouped(keys: np.ndarray, ent, ext, start) -> np.ndarray:
    """Groups of equal *keys* in increasing key order, least travel in each (from where the last ended)."""
    out, cur = [], np.asarray(start, float)
    for g in np.unique(keys):
        sel = np.flatnonzero(keys == g)
        o = sel[_least_travel(ent[sel], ext[sel], cur)]
        out.append(o)
        cur = ext[o[-1]]
    return np.concatenate(out) if out else np.zeros(0, np.int64)


def _by_y(elements: list, ent, ext) -> np.ndarray:
    """Rows from bottom to top (a row: the typical shape's height), back and forth across."""
    b = element_bounds(elements)
    h = b[:, 3] - b[:, 1]
    h = float(np.median(h[h > 0])) if np.any(h > 0) else 0.0
    yc, xc = 0.5 * (b[:, 1] + b[:, 3]), 0.5 * (b[:, 0] + b[:, 2])
    if not h > 0:  # dots only: about as many rows as columns
        span = float(np.ptp(yc)) if len(yc) else 0.0
        h = span / max(1.0, math.sqrt(len(yc))) or 1.0
    row = np.floor((yc - yc.min()) / h).astype(np.int64)
    row = np.unique(row, return_inverse=True)[1].ravel()  # rows numbered without gaps
    x = np.where(row % 2 == 1, -xc, xc)
    return np.lexsort((x, row))


_order_memo: dict = {}
_order_lock = threading.Lock()  # the run's thread and the GUI's


def order_elements(elements: list, mode: str = "least_travel", start=(0.0, 0.0), direction: str = "x",
                   serpentine: bool = False) -> list:
    """*elements* in the writing order *mode* (:data:`ORDERS`): ``least_travel`` – from *start* (the field
    centre), always the nearest next shape (the beam's jump from where the last shape ended to where the
    next starts: see :func:`entry_exit`); ``as_is`` – as given; ``y`` – rows from bottom to top, back and
    forth; ``size`` – dots, lines, then areas, each from small to large (sizes within
    :data:`SIZE_BIN` alike); ``dose`` – dose factor from low to high; ``layer`` – GDS layer from low to
    high.  Those last three: least travel among the shapes alike.  *direction* / *serpentine*: the area
    fill (where an area ends)."""
    mode = order_mode(mode)
    els = list(elements)
    if mode == "as_is" or len(els) < 2:
        return els
    key = (mode, tuple(start), direction, bool(serpentine), tuple(map(id, els)))
    with _order_lock:
        hit = _order_memo.get(key)
    if hit is not None:  # the memo holds the elements: their ids stay theirs
        return [els[i] for i in hit[0]]
    ent, ext = entry_exit(els, direction, serpentine)
    if mode == "least_travel":
        o = _least_travel(ent, ext, start)
    elif mode == "y":
        o = _by_y(els, ent, ext)
    else:
        if mode == "size":
            rank = {"dot": 0, "line": 1, "area": 2}
            sz = element_sizes(els)
            k = np.floor(np.log(np.maximum(sz, 1e-12)) / math.log(SIZE_BIN))
            kind = np.array([rank[e.kind] for e in els], float)
            keys = kind * 1e6 + (k - k.min() if len(k) else k)
        elif mode == "dose":
            keys = np.array([float(e.dose_factor) for e in els])
        else:
            keys = np.array([-1 if e.layer is None else int(e.layer) for e in els], float)
        o = _grouped(keys, ent, ext, start)
    with _order_lock:
        while len(_order_memo) >= 64:  # the oldest out
            del _order_memo[next(iter(_order_memo))]
        _order_memo[key] = (o, els)
    return [els[i] for i in o]


def build_table(pattern: Pattern, params: ExposureParameters) -> RunTable:
    """The exposure runs of *pattern* (fill / discretise + dwell per point), compact (see
    :class:`~easyebl.litho.compiler.RunTable`; field µm, no transform): every polygon's scan-line
    runs worked out at once (:func:`~easyebl.litho.fill.raster_spans`), no points yet."""
    els = params.ordered(pattern)
    polys, p_idx, p_step, p_dw = [], [], [], []
    ex_idx, ex_kind, ex_pts, ex_dw = [], [], [], []
    area_point: dict = {}
    for idx, e in enumerate(els):
        if e.dose_factor == 0:
            continue
        if isinstance(e, Polygon):
            hit = area_point.get(e.dose_factor)
            if hit is None:
                hit = area_point[e.dose_factor] = params.area_point(e.dose_factor)
            polys.append(e)
            p_idx.append(idx)
            p_step.append(hit[0])
            p_dw.append(hit[1])
        elif isinstance(e, Polyline):
            step, dw, n = params.line_point(e.dose_factor)
            lp = line_points(e, step)
            # whole samples: every point the same dwell (the line's ends fitted: its dose within a point)
            ex_idx.append(idx)
            ex_kind.append(1)
            ex_pts.append(lp.points)
            ex_dw.append(np.full(len(lp.points), dw) if n else lp.spacing_um * params.line_dwell_per_um(e.dose_factor))
        elif isinstance(e, Dot):
            ex_idx.append(idx)
            ex_kind.append(2)
            ex_pts.append(np.array([[e.x, e.y]]))
            ex_dw.append(np.array([params.dot_dwell(e.dose_factor)]))
        else:  # pragma: no cover
            raise TypeError(f"unsupported element {type(e).__name__}")
    p_step_a = np.asarray(p_step, float)
    sp = raster_spans(polys, p_step_a, params.grid_origin_um, params.fill_direction, params.serpentine)
    poly = sp.poly
    na, nx = len(poly), len(ex_idx)
    p_idx_a, p_dw_a = np.asarray(p_idx, np.int64), np.asarray(p_dw, float)
    n_ex = np.fromiter((len(p) for p in ex_pts), np.int64, nx)
    z = np.zeros(nx, np.int64)
    elem = np.r_[p_idx_a[poly] if na else np.zeros(0, np.int64), np.asarray(ex_idx, np.int64)]
    order = np.argsort(elem, kind="stable")  # the elements' order (a polygon's runs together, in order)
    tab = RunTable(
        elem=elem,
        kind=np.r_[np.zeros(na, np.int8), np.asarray(ex_kind, np.int8)],
        n=np.r_[sp.n, n_ex],
        dwell=np.r_[p_dw_a[poly] if na else np.zeros(0), np.full(nx, np.nan)],
        j=np.r_[sp.j, z],
        i0=np.r_[sp.i0, z],
        flip=np.r_[sp.flip, np.zeros(nx, bool)],
        step=np.r_[p_step_a[poly] if na else np.zeros(0), np.zeros(nx)],
        xoff=np.r_[np.full(na, -1, np.int64), np.cumsum(n_ex) - n_ex],
        xpts=np.vstack(ex_pts) if nx else np.zeros((0, 2)),
        xdw=np.concatenate(ex_dw) if nx else np.zeros(0),
        origin_um=tuple(params.grid_origin_um),
        direction=params.fill_direction,
    )
    if not np.all(order == np.arange(len(order))):
        for name in ("elem", "kind", "n", "dwell", "j", "i0", "flip", "step", "xoff"):
            setattr(tab, name, getattr(tab, name)[order])
    return tab


def element_bounds(elements: list) -> np.ndarray:
    """(N, 4) x0, y0, x1, y1 µm of each element (a dot: its point)."""
    if not elements:
        return np.zeros((0, 4))
    pts = [np.array([[e.x, e.y]], float) if isinstance(e, Dot) else e.points for e in elements]
    n = np.fromiter((len(q) for q in pts), np.int64, len(pts))
    allp = np.concatenate(pts)
    st = np.cumsum(n) - n
    return np.column_stack([np.minimum.reduceat(allp[:, 0], st), np.minimum.reduceat(allp[:, 1], st),
                            np.maximum.reduceat(allp[:, 0], st), np.maximum.reduceat(allp[:, 1], st)])


def shot_points(elements: list, params: ExposureParameters, window, bounds: np.ndarray | None = None) -> np.ndarray:
    """The points written of *elements* (dose > 0) inside *window* (x0, y0, x1, y1, field µm) – the
    compiled job's points there (each shape at its whole-sample step, the same global grid), without
    filling more than the window: a large pad gives only its points in view.  *bounds*:
    :func:`element_bounds` of *elements* (else worked out).  Not in the writing order."""
    x0, y0, x1, y1 = (float(v) for v in window)
    els = list(elements)
    b = element_bounds(els) if bounds is None else bounds
    if not len(els):
        return np.zeros((0, 2))
    near = np.flatnonzero((b[:, 0] <= x1) & (b[:, 2] >= x0) & (b[:, 1] <= y1) & (b[:, 3] >= y0))
    polys, steps, parts = [], [], []
    area_point: dict = {}
    for k in near:
        e = els[k]
        if e.dose_factor == 0:
            continue
        if isinstance(e, Polygon):
            hit = area_point.get(e.dose_factor)
            if hit is None:
                hit = area_point[e.dose_factor] = params.area_point(e.dose_factor)
            polys.append(e)
            steps.append(hit[0])
        elif isinstance(e, Polyline):
            parts.append(line_points(e, params.line_point(e.dose_factor)[0]).points)
        elif isinstance(e, Dot):
            parts.append(np.array([[e.x, e.y]]))
    if polys:
        st = np.asarray(steps, float)
        sp = raster_spans(polys, st, params.grid_origin_um, params.fill_direction, params.serpentine,
                          window=(x0, y0, x1, y1))
        parts.append(span_points(sp, st, params.grid_origin_um, params.fill_direction))
    if not parts:
        return np.zeros((0, 2))
    p = np.vstack(parts)
    return p[(p[:, 0] >= x0) & (p[:, 0] <= x1) & (p[:, 1] >= y0) & (p[:, 1] <= y1)]


def build_runs(pattern: Pattern, params: ExposureParameters, transform: AffineTransform | None = None) -> list:
    """Convert a pattern into exposure runs (fill/discretise + dwell per point).

    *transform* (design → field, e.g. from marker alignment) is applied to the
    exposure **points** after filling, so the fill grid stays aligned with the
    design and only the placement changes.
    """
    t = transform if transform is not None and not transform.is_identity() else None
    return build_table(pattern, params).to_runs(t)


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
        t = transform if transform is not None and not transform.is_identity() else None
        return VectorScanCompiler(self.calibration, self.settings).compile(
            build_table(pattern, params), check=check, current_map=params.current_map, transform=t)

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
