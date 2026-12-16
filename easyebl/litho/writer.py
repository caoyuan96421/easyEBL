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
from ..hal.backend import StreamUnderflowError
from ..hal.priority import feeding_thread
from . import dose as dosemod
from .compiler import CompiledJob, CompileStats, RunTable, VectorScanCompiler, VectorScanSettings
from .fill import line_points, raster_spans_arrays, span_points
from .geometry import Dot, Pattern, Polygon, Polyline, Shapes, as_shapes

__all__ = ["ExposureParameters", "LithoWriter", "ExposureReport", "ResumePoint", "build_runs", "build_table", "order_elements",
           "ORDERS", "order_mode", "entry_exit", "shot_points", "element_bounds", "STEP_WARN_RATIO", "order_index"]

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
    order: str = "serpentine"  # the shapes' writing order in a field: see ORDERS / order_elements
    #: the DAC's sample rate (S/s): every point's dwell is a whole number of samples (at least
    #: *min_samples*) and the point step is scaled so the dose stays exact – area: step ∝ √dwell,
    #: line: step ∝ dwell; a dot's dose is rounded.  None: the nominal step and the exact dwell.
    sample_rate: float | None = None
    min_samples: int = 1
    #: the beam current across the field (:class:`~easyebl.litho.currentmap.CurrentMap`): the compiled
    #: samples corrected point by point (whole samples, the step kept); None: no correction
    current_map: object = None

    def ordered(self, elements):
        """*elements* in the writing order (:attr:`order`, the area fill's direction): a list, or a
        :class:`~easyebl.litho.geometry.Shapes` for packed ones."""
        return order_elements(elements, self.order, direction=self.fill_direction, serpentine=self.serpentine)

    def order_index(self, elements) -> np.ndarray:
        """The writing order of *elements* as indices into them (see :meth:`ordered`)."""
        return order_index(elements, self.order, direction=self.fill_direction, serpentine=self.serpentine)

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


@dataclass
class ResumePoint:
    """Where an exposure's output stopped by itself (``error.resume_point``): its *job* goes on from
    sample *start* with ``writer.expose_job(job, start=start)``; up to *uncertain* samples from there may
    be written already (0: the count is exact)."""

    writer: "LithoWriter"
    job: CompiledJob
    start: int
    uncertain: int = 0
    info: dict = field(default_factory=dict)  # as ExposureReport.info

    def describe(self) -> str:
        n, rate = max(1, self.job.stats.total_samples), self.job.settings.rate
        s = f"stopped after {self.start / rate:.3f} s of {n / rate:.3f} s ({100 * self.start / n:.2f} % of the field)"
        if self.uncertain:
            s += f", up to {self.uncertain / rate * 1e3:.0f} ms more may be written (the DAQ's count was not readable)"
        return s


#: the writing orders of the shapes in a field: mode → label
ORDERS = {
    "serpentine": "Serpentine",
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
#: without numba, least travel among more shapes than this: back-and-forth rows (:func:`_serpentine_rows`)
#: – the search then takes a step per shape in Python (about a minute for 5 million); compiled (numba) it
#: takes a few seconds for millions and has no limit
LEAST_TRAVEL_MAX = 200_000
#: least travel by the compiled search (numba) when it is there
USE_JIT = True


def order_mode(mode: str) -> str:
    """The order *mode* (an older name mapped); ValueError when unknown."""
    m = _ALIASES.get(mode, mode)
    if m not in ORDERS:
        raise ValueError(f"order must be one of {', '.join(ORDERS)} (not {mode!r})")
    return m


def entry_exit(elements, direction: str = "x", serpentine: bool = False) -> tuple:
    """((N, 2) where the beam starts each element, (N, 2) where it leaves it), field µm: a dot its point;
    a line its first / last point; an area (scan lines along *direction*, bottom-left first) the corner
    of its first line, and the far corner of its last one (serpentine: that line's middle)."""
    s = as_shapes(elements)
    b = s.bounds()
    ent = b[:, :2].copy()
    ext = b[:, 2:].copy()
    if serpentine:
        c = 1 if direction == "x" else 0  # the axis along the scan lines: its middle
        ext[:, 1 - c] = 0.5 * (b[:, 1 - c] + b[:, 3 - c])
    line = s.kind == 1
    if line.any():
        first, last = s.first_last()
        ent[line], ext[line] = first[line], last[line]
    return ent, ext


def _least_travel(ent: np.ndarray, ext: np.ndarray, start) -> np.ndarray:
    """Greedy shortest jumps: from *start*, always the element whose entry is nearest the beam (where
    the last one left it); equally near ones: the lower index first.  Compiled (numba: a grid of the
    entries) when it is there, else a k-d tree of the entries, rebuilt as they are used up."""
    n = len(ent)
    out = np.empty(n, np.int64)
    if n <= 1:
        out[:] = np.arange(n)
        return out
    if USE_JIT:
        from . import _jit

        if _jit.AVAILABLE:
            return _jit.greedy_order(np.ascontiguousarray(ent, float), np.ascontiguousarray(ext, float),
                                     float(start[0]), float(start[1]))
    if n > LEAST_TRAVEL_MAX:  # a step per shape in Python: about a minute for millions – rows instead
        return _serpentine_rows(ent, ext, start)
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


def _serpentine_rows(ent: np.ndarray, ext: np.ndarray, start) -> np.ndarray:
    """The Serpentine order (and least travel for very many shapes without numba:
    :data:`LEAST_TRAVEL_MAX`): rows of the typical shape's height, back and forth, from the bottom row up
    or the top row down (whichever is nearer *start*), the first row from its end nearer *start*.  Close
    to the greedy order for a dense array."""
    c = 0.5 * (ent + ext)
    h = np.abs(ext[:, 1] - ent[:, 1])
    h = float(np.median(h[h > 0])) if np.any(h > 0) else 0.0
    if not h > 0:
        span = float(np.ptp(c[:, 1]))
        h = span / max(1.0, math.sqrt(len(c))) or 1.0
    row = np.floor((c[:, 1] - c[:, 1].min()) / h).astype(np.int64)
    rows, row = np.unique(row, return_inverse=True)
    row = row.ravel()
    # the rows from the bottom up, or from the top down: whichever starts nearer *start*
    lo, hi = c[:, 1].min(), c[:, 1].max()
    down = abs(float(start[1]) - hi) < abs(float(start[1]) - lo)
    r = (len(rows) - 1 - row) if down else row
    x = c[:, 0]
    left = abs(float(start[0]) - x.min()) <= abs(float(start[0]) - x.max())  # the first row from that side
    x = np.where((r % 2 == 1) == left, -x, x)
    return np.lexsort((x, r))


def _grouped(keys: np.ndarray, ent, ext, start) -> np.ndarray:
    """Groups of equal *keys* in increasing key order, least travel in each (from where the last ended)."""
    out, cur = [], np.asarray(start, float)
    for g in np.unique(keys):
        sel = np.flatnonzero(keys == g)
        o = sel[_least_travel(ent[sel], ext[sel], cur)]
        out.append(o)
        cur = ext[o[-1]]
    return np.concatenate(out) if out else np.zeros(0, np.int64)


def _by_y(elements, ent, ext) -> np.ndarray:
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


def _packed(elements):
    """(the elements as Shapes, whether they came packed)."""
    if isinstance(elements, Shapes):
        return elements, True
    if isinstance(elements, Pattern) and elements.is_packed:
        return elements.elements, True
    return None, False


def order_index(elements, mode: str = "serpentine", start=(0.0, 0.0), direction: str = "x",
                serpentine: bool = False) -> np.ndarray:
    """:func:`order_elements` as indices into *elements* (kept for the same elements: a packed
    :class:`~easyebl.litho.geometry.Shapes` – the same object – or a list of the same elements)."""
    mode = order_mode(mode)
    s, packed = _packed(elements)
    els = None if packed else list(elements)
    n = len(s) if packed else len(els)
    if mode == "as_is" or n < 2:
        return np.arange(n)
    token = ("shapes", id(s)) if packed else ("ids", tuple(map(id, els)))
    key = (mode, tuple(start), direction, bool(serpentine), token)
    with _order_lock:
        hit = _order_memo.get(key)
    if hit is not None:  # the memo holds the elements: their ids stay theirs
        return hit[0]
    if not packed:
        s = Shapes.from_elements(els)
    ent, ext = entry_exit(s, direction, serpentine)
    if mode == "least_travel":
        o = _least_travel(ent, ext, start)
    elif mode == "serpentine":
        o = _serpentine_rows(ent, ext, start)
    elif mode == "y":
        o = _by_y(s, ent, ext)
    else:
        if mode == "size":
            rank = np.array([2, 1, 0], float)  # dots, lines, then areas
            sz = s.sizes()
            k = np.floor(np.log(np.maximum(sz, 1e-12)) / math.log(SIZE_BIN))
            keys = rank[s.kind] * 1e6 + (k - k.min() if len(k) else k)
        elif mode == "dose":
            keys = s.dose.astype(float)
        else:
            keys = s.layer.astype(float)  # -1: no layer
        o = _grouped(keys, ent, ext, start)
    with _order_lock:
        while len(_order_memo) >= 64:  # the oldest out
            del _order_memo[next(iter(_order_memo))]
        _order_memo[key] = (o, s if packed else els)
    return o


def order_elements(elements, mode: str = "serpentine", start=(0.0, 0.0), direction: str = "x",
                   serpentine: bool = False):
    """*elements* in the writing order *mode* (:data:`ORDERS`): ``serpentine`` – rows of the typical
    shape's height, back and forth, from the end nearer *start* (:func:`_serpentine_rows`); ``least_travel``
    – from *start* (the field centre), always the nearest next shape (the beam's jump from where the last shape ended to where the
    next starts: see :func:`entry_exit`); ``as_is`` – as given; ``y`` – rows from bottom to top, back and
    forth; ``size`` – dots, lines, then areas, each from small to large (sizes within
    :data:`SIZE_BIN` alike); ``dose`` – dose factor from low to high; ``layer`` – GDS layer from low to
    high.  Those last three: least travel among the shapes alike.  *direction* / *serpentine*: the area
    fill (where an area ends).  Packed elements (a :class:`~easyebl.litho.geometry.Shapes` or a packed
    pattern) come back packed; a list as a list."""
    s, packed = _packed(elements)
    o = order_index(s if packed else (els := list(elements)), mode, start, direction, serpentine)
    if packed:
        return s.take(o)
    return [els[i] for i in o]


#: a compile's stages and where each ends (fraction of the whole): see :meth:`LithoWriter.compile`
COMPILE_STAGES = (("writing order", 0.1), ("filling areas", 0.35), ("compiling samples", 1.0))


def _stage(progress, k: int):
    """``progress(fraction, text)`` for the compile stage *k* (:data:`COMPILE_STAGES`) as
    ``f(fraction of the stage)``; None without *progress*."""
    if progress is None:
        return None
    text, hi = COMPILE_STAGES[k]
    lo = COMPILE_STAGES[k - 1][1] if k else 0.0
    return lambda f: progress(lo + (hi - lo) * min(1.0, max(0.0, float(f))), text)


def build_table(pattern: Pattern, params: ExposureParameters, progress=None) -> RunTable:
    """The exposure runs of *pattern* (fill / discretise + dwell per point), compact (see
    :class:`~easyebl.litho.compiler.RunTable`; field µm, no transform): every polygon's scan-line
    runs worked out at once (:func:`~easyebl.litho.fill.raster_spans_arrays`), no points yet.
    ``progress(fraction, text)`` through its first two :data:`COMPILE_STAGES` (it may raise to stop)."""
    order_p, fill_p = _stage(progress, 0), _stage(progress, 1)
    if order_p is not None:
        order_p(0.0)
    s = as_shapes(params.ordered(pattern))
    if fill_p is not None:
        fill_p(0.0)
    written = s.dose != 0
    pi = np.flatnonzero(written & (s.kind == 0))
    ex_idx, ex_kind, ex_pts, ex_dw = [], [], [], []
    for idx in np.flatnonzero(written & (s.kind != 0)):  # lines and dots: few
        e = s.element(int(idx))
        if isinstance(e, Polyline):
            step, dw, n = params.line_point(e.dose_factor)
            lp = line_points(e, step)
            # whole samples: every point the same dwell (the line's ends fitted: its dose within a point)
            ex_idx.append(int(idx))
            ex_kind.append(1)
            ex_pts.append(lp.points)
            ex_dw.append(np.full(len(lp.points), dw) if n else lp.spacing_um * params.line_dwell_per_um(e.dose_factor))
        else:
            ex_idx.append(int(idx))
            ex_kind.append(2)
            ex_pts.append(np.array([[e.x, e.y]]))
            ex_dw.append(np.array([params.dot_dwell(e.dose_factor)]))
    doses, inv = np.unique(s.dose[pi], return_inverse=True)
    pts = [params.area_point(float(d)) for d in doses]
    p_step_a = np.array([p[0] for p in pts], float)[inv.ravel()] if len(pi) else np.zeros(0)
    p_dw_a = np.array([p[1] for p in pts], float)[inv.ravel()] if len(pi) else np.zeros(0)
    a = s.take(pi)
    sp = raster_spans_arrays(a.xy, a.counts, p_step_a, params.grid_origin_um, params.fill_direction,
                             params.serpentine, progress=fill_p)
    poly = sp.poly
    na, nx = len(poly), len(ex_idx)
    p_idx_a = pi.astype(np.int64)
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


def element_bounds(elements) -> np.ndarray:
    """(N, 4) x0, y0, x1, y1 µm of each element (a dot: its point)."""
    return as_shapes(elements).bounds()


def shot_points(elements, params: ExposureParameters, window, bounds: np.ndarray | None = None) -> np.ndarray:
    """The points written of *elements* (dose > 0) inside *window* (x0, y0, x1, y1, field µm) – the
    compiled job's points there (each shape at its whole-sample step, the same global grid), without
    filling more than the window: a large pad gives only its points in view.  *bounds*:
    :func:`element_bounds` of *elements* (else worked out).  Not in the writing order."""
    x0, y0, x1, y1 = (float(v) for v in window)
    s = as_shapes(elements)
    if not len(s):
        return np.zeros((0, 2))
    b = s.bounds() if bounds is None else bounds
    near = (b[:, 0] <= x1) & (b[:, 2] >= x0) & (b[:, 1] <= y1) & (b[:, 3] >= y0) & (s.dose != 0)
    parts = []
    for k in np.flatnonzero(near & (s.kind != 0)):  # lines and dots
        e = s.element(int(k))
        if isinstance(e, Polyline):
            parts.append(line_points(e, params.line_point(e.dose_factor)[0]).points)
        else:
            parts.append(np.array([[e.x, e.y]]))
    pi = np.flatnonzero(near & (s.kind == 0))
    if len(pi):
        a = s.take(pi)
        doses, inv = np.unique(a.dose, return_inverse=True)
        st = np.array([params.area_point(float(d))[0] for d in doses], float)[inv.ravel()]
        sp = raster_spans_arrays(a.xy, a.counts, st, params.grid_origin_um, params.fill_direction, params.serpentine,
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
        progress: Callable[[float, str], None] | None = None,
    ) -> CompiledJob:
        """The job of *pattern*: its writing order, the areas filled, the samples compiled;
        ``progress(fraction of the whole, stage text)`` through :data:`COMPILE_STAGES` (it may raise to
        stop the compile)."""
        if params.sample_rate is None:  # whole samples at the rate streamed: the step scaled
            params = replace(params, sample_rate=self.settings.rate, min_samples=self.settings.min_point_samples)
        t = transform if transform is not None and not transform.is_identity() else None
        table = build_table(pattern, params, progress)
        comp_p = _stage(progress, 2)
        if comp_p is not None:
            comp_p(0.0)
        job = VectorScanCompiler(self.calibration, self.settings).compile(
            table, check=check, current_map=params.current_map, transform=t, progress=comp_p)
        if comp_p is not None:
            comp_p(1.0)
        return job

    def expose_job(
        self,
        job: CompiledJob,
        progress: Callable[[float], None] | None = None,
        timeout: float = 0.0,
        start: int = 0,
        monitor=None,
    ) -> ExposureReport:
        """Stream *job*, from its sample *start* on (an exposure resumed).  *monitor*: a
        :class:`~easyebl.hal.StreamMonitor` to follow the buffer and the job with.  Output that runs dry
        raises ``StreamUnderflowError`` with a :class:`ResumePoint` as ``resume_point`` (when the DAQ
        knows how far it got)."""
        total = max(1, job.stats.total_samples)
        first = int(start) - sum(job.resume_lead(start))  # the job sample of the stream's first one
        cb = (lambda n: progress(min(1.0, max(0, first + n) / total))) if progress else None
        kw = {}
        if monitor is not None:
            monitor.job_samples, monitor.job_first = total, first
            kw["monitor"] = monitor
        # a long output buffer (the DAQ's litho_buffer_s): nothing changes during an exposure, so the host
        # may run far ahead – a stall (the GUI busy) does not starve the output
        buffer_s = getattr(getattr(self.handle, "config", None), "litho_buffer_s", None)
        t0 = time.perf_counter()
        # this thread makes the samples (job.chunks()) and feeds them: ahead of the GUI, COM polling, …
        try:
            with self._external_scan(), feeding_thread():
                res = self.handle.run_stream(job.settings.rate, job.chunks(start), progress=cb, timeout=timeout,
                                             latency_s=buffer_s, **kw)
        except StreamUnderflowError as e:
            if e.stop is None:
                raise
            at = min(total, max(int(start), first + e.stop.played))
            if at >= total and not e.stop.uncertain:  # dry after the last sample: all of it is written
                return ExposureReport(job.stats, False, at, time.perf_counter() - t0, info=dict(e.stop.info))
            e.resume_point = ResumePoint(self, job, at, e.stop.uncertain, dict(e.stop.info))
            raise
        info = dict(getattr(res, "info", None) or {})
        return ExposureReport(job.stats, res.aborted, max(0, first + res.samples_written), time.perf_counter() - t0,
                              info=info)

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
