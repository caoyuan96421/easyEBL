"""Vector-scan compiler: exposure runs → sample-clocked X/Y/blank streams.

Each :class:`ExposureRun` is a sequence of points exposed back-to-back with
the beam on (one scan-line span of a fill, one polyline, one dot).  Between
runs the compiler inserts::

    blank-lead (hold, blanked) → jump (blanked) → settle (blanked, at target)

with the settle time growing with jump distance.  Within a run every point
is held for ``round(dwell · rate)`` samples; optionally each point can be
preceded by a short blanked settle (``blank_between_points``, "step-and-
blank" mode, useful for dot arrays).

``beam_delay_s`` is how much later than the blanker the deflection follows the stream: the blank
edges are sent that much later, in whole samples (negative – a slow blanker: X / Y later instead).
The blanked hold at the end of a run is at least as long, so the beam is off before it leaves.
With it, X / Y already move when a line starts and still move when it ends (both blanked)::

    run-in (``RUN_IN_DELAYS`` delays, the line's first step and dwell) → line → run-out (one delay)

so the beam is at speed at the first point, and over the last one when the blanker closes.  The run-in is
taken out of the settle time, the run-out out of the blanked hold; both stop at the deflection range.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import math
from typing import Iterator, Sequence

import numpy as np

from ..core.calibration import FieldCalibration
from ..core.waveform import OutputChunk

__all__ = ["ExposureRun", "RunTable", "KINDS", "VectorScanSettings", "CompiledJob", "VectorScanCompiler",
           "CompileStats", "scan_settings",
           "device_rate"]

#: the run-in before a line, in beam delays: the speed left to gain is e⁻³ (5 %) at most (a first-order
#: lag; a steeper response settles sooner)
RUN_IN_DELAYS = 3


@dataclass
class ExposureRun:
    points_um: np.ndarray  # (M, 2) field coordinates (after alignment)
    dwell_s: np.ndarray  # (M,) requested dwell per point
    element: int = -1  # index of the source element (bookkeeping)
    kind: str = "area"

    def __post_init__(self):
        self.points_um = np.atleast_2d(np.asarray(self.points_um, float))
        d = np.asarray(self.dwell_s, float)
        if d.ndim == 0:
            d = np.full(len(self.points_um), float(d))
        if d.shape != (len(self.points_um),):
            raise ValueError("dwell_s must be scalar or one value per point")
        if np.any(d < 0):
            raise ValueError("dwell must be ≥ 0")
        self.dwell_s = d

    def __len__(self) -> int:
        return len(self.points_um)


#: the kinds of run (``RunTable.kind`` codes)
KINDS = ("area", "line", "dot")


@dataclass
class RunTable:
    """The exposure runs of a pattern in their order, compact: an area run (a scan-line span of a
    raster fill) as its grid row ``j``, first column ``i0``, ``n`` points at the ``step`` (µm), written
    backwards when ``flip`` – its points ``x = gx + (i + ½)·step``, ``y = gy + (j + ½)·step`` on the
    grid at *origin_um* (axes swapped for a fill along y) – the other runs (lines, dots) as points
    ``xpts[xoff : xoff + n]`` with their dwells ``xdw``.  *dwell* the dwell (s) of each point of an
    area run (NaN for the others); *elem* the element written (bookkeeping), *kind* a :data:`KINDS`
    code.  Points before the transform (field µm)."""

    elem: np.ndarray
    kind: np.ndarray
    n: np.ndarray
    dwell: np.ndarray
    j: np.ndarray
    i0: np.ndarray
    flip: np.ndarray
    step: np.ndarray
    xoff: np.ndarray
    xpts: np.ndarray = field(default_factory=lambda: np.zeros((0, 2)))
    xdw: np.ndarray = field(default_factory=lambda: np.zeros(0))
    origin_um: tuple = (0.0, 0.0)
    direction: str = "x"

    def __len__(self) -> int:
        return len(self.n)

    @property
    def n_points(self) -> int:
        return int(self.n.sum())

    @classmethod
    def empty(cls) -> "RunTable":
        z = np.zeros(0, np.int64)
        return cls(z, np.zeros(0, np.int8), z, np.zeros(0), z, z, np.zeros(0, bool), np.zeros(0), z)

    @classmethod
    def from_runs(cls, runs: Sequence[ExposureRun]) -> "RunTable":
        """Explicit runs (their points and dwells as given); empty ones left out."""
        runs = [r for r in runs if len(r)]
        if not runs:
            return cls.empty()
        n = np.fromiter((len(r) for r in runs), np.int64, len(runs))
        code = {k: i for i, k in enumerate(KINDS)}
        z = np.zeros(len(runs), np.int64)
        return cls(np.fromiter((r.element for r in runs), np.int64, len(runs)),
                   np.fromiter((code.get(r.kind, 0) for r in runs), np.int8, len(runs)), n,
                   np.full(len(runs), np.nan), z, z, np.zeros(len(runs), bool), np.zeros(len(runs)),
                   np.cumsum(n) - n, np.vstack([r.points_um for r in runs]),
                   np.concatenate([r.dwell_s for r in runs]))

    def slice(self, r0: int, r1: int) -> "RunTable":
        """Runs ``r0:r1`` alone (their explicit points only)."""
        xo = self.xoff[r0:r1]
        ex = xo >= 0
        if np.any(ex):
            lo = int(xo[ex].min())
            hi = int((xo[ex] + self.n[r0:r1][ex]).max())
            xpts, xdw, xo = self.xpts[lo:hi], self.xdw[lo:hi], np.where(ex, xo - lo, -1)
        else:
            xpts, xdw = np.zeros((0, 2)), np.zeros(0)
        return RunTable(self.elem[r0:r1], self.kind[r0:r1], self.n[r0:r1], self.dwell[r0:r1], self.j[r0:r1],
                        self.i0[r0:r1], self.flip[r0:r1], self.step[r0:r1], xo, xpts, xdw, self.origin_um,
                        self.direction)

    def materialize(self, r0: int = 0, r1: int | None = None) -> tuple:
        """(points (M, 2), dwell (M,)) of runs ``r0:r1``, in the writing order."""
        r1 = len(self) if r1 is None else r1
        n = self.n[r0:r1]
        tot = int(n.sum())
        pts, dw = np.empty((tot, 2)), np.empty(tot)
        if not tot:
            return pts, dw
        explicit = self.xoff[r0:r1] >= 0
        k = np.arange(tot) - np.repeat(np.cumsum(n) - n, n)
        area = ~explicit
        if np.any(area):
            on = np.repeat(area, n) if not np.all(area) else slice(None)
            na = n[area]
            ka = k[on]
            i0 = np.repeat(self.i0[r0:r1][area], na)
            idx = np.where(np.repeat(self.flip[r0:r1][area], na), i0 + np.repeat(na - 1, na) - ka, i0 + ka)
            s = self.step[r0:r1][area]
            gx, gy = float(self.origin_um[0]), float(self.origin_um[1])
            c = 0 if self.direction == "x" else 1
            if c:
                gx, gy = gy, gx
            a = np.empty((len(ka), 2))
            a[:, c] = gx + (idx + 0.5) * np.repeat(s, na)
            a[:, 1 - c] = np.repeat(gy + (self.j[r0:r1][area] + 0.5) * s, na)
            pts[on] = a
            dw[on] = np.repeat(self.dwell[r0:r1][area], na)
        if np.any(explicit):
            on = np.repeat(explicit, n)
            src = np.repeat(self.xoff[r0:r1], n)[on] + k[on]
            pts[on] = self.xpts[src]
            dw[on] = self.xdw[src]
        return pts, dw

    def to_runs(self, transform=None) -> list:
        """As :class:`ExposureRun` s (*transform* applied to the points)."""
        pts, dw = self.materialize()
        if transform is not None and len(pts):
            pts = transform.apply(pts)
        cut = np.cumsum(self.n)[:-1]
        return [ExposureRun(p, d, int(e), KINDS[int(c)]) for p, d, e, c in
                zip(np.split(pts, cut), np.split(dw, cut), self.elem, self.kind)] if len(self) else []


@dataclass
class VectorScanSettings:
    rate: float = 500e3
    settle_base_s: float = 10e-6  # after every blanked jump
    settle_per_um_s: float = 0.5e-6  # additional settle per µm of jump
    settle_max_s: float = 300e-6
    blank_lead_s: float = 2.5e-6  # blanked hold before leaving a run
    beam_delay_s: float = 0.0  # the deflection later than the blanker by this: compensated in whole samples
    max_unblanked_step_um: float | None = None  # larger in-run steps are split into jumps
    merge_runs_within_um: float | None = None  # runs starting this close continue without blanking
    blank_between_points: bool = False
    point_settle_s: float = 0.0  # blanked settle before each point (if blank_between_points)
    min_samples_per_point: int = 5  # no point shorter, at any rate: the writer scales the step instead
    chunk_samples: int = 65536
    park_um: tuple | None = (0.0, 0.0)  # final blanked position (None = stay)
    park_samples: int = 8
    quantization: str = "diffuse"  # "round": each point independently; "diffuse": error diffusion along a run

    def __post_init__(self):
        if self.quantization not in ("round", "diffuse"):
            raise ValueError("quantization must be 'round' or 'diffuse'")

    @property
    def min_point_samples(self) -> int:
        """The fewest samples a point gets (*min_samples_per_point*, at least 1)."""
        return max(int(self.min_samples_per_point), 1)

    def n(self, t: float) -> int:
        return max(0, int(round(t * self.rate)))

    @property
    def delay_samples(self) -> int:
        """Samples the blank edges are sent later than X / Y (negative: X / Y later)."""
        return int(round(self.beam_delay_s * self.rate))

    @property
    def lead_samples(self) -> int:
        """Blanked samples before leaving a run: ``blank_lead_s``, at least the delay of the blank edges."""
        return max(self.n(self.blank_lead_s), self.delay_samples)

    @property
    def run_out_samples(self) -> int:
        """Samples X / Y move on past a line's last point: until the blanker has closed (0: not corrected,
        or every point exposed standing still)."""
        return 0 if self.blank_between_points else max(0, self.delay_samples)

    @property
    def run_in_samples(self) -> int:
        """Samples X / Y move towards a line's first point, at the line's speed."""
        return RUN_IN_DELAYS * self.run_out_samples

    def settle_samples(self, dist_um: float) -> int:
        t = min(self.settle_max_s, self.settle_base_s + self.settle_per_um_s * dist_um)
        return max(1, self.n(t))


def device_rate(limit_hz: float, clock_hz: float = 100e6) -> float:
    """The fastest sample rate at or below *limit_hz* the DAQ's clock can make (*clock_hz* / N)."""
    div = max(1, int(math.ceil(clock_hz / float(limit_hz) - 1e-9)))
    return clock_hz / div


def scan_settings(overrides: dict | None, rate: float | None = None,
                  max_rate: float | None = None) -> VectorScanSettings:
    """The vector-scan settings of a run: *overrides* (the schedule's ``vector_settings``) over the
    output *rate* of the DAQ (None: the default).  A rate above *max_rate* (the DAQ's limit) is refused."""
    kw = dict(overrides or {})
    if "rate" not in kw and rate:
        kw["rate"] = float(rate)
    s = VectorScanSettings(**kw)
    if max_rate and s.rate > max_rate * (1 + 1e-9):
        raise ValueError(f"the scan rate {s.rate / 1e6:g} MS/s (the schedule's vector_settings) is above the "
                         f"DAQ's output limit {max_rate / 1e6:g} MS/s")
    return s


@dataclass
class CompileStats:
    n_runs: int = 0
    n_points: int = 0
    n_jumps: int = 0
    exposure_samples: int = 0
    overhead_samples: int = 0
    rate: float = 1.0
    requested_exposure_s: float = 0.0
    dose_error_rms: float = 0.0  # relative, per point (dwell-weighted)
    dose_error_max: float = 0.0  # relative, worst single point
    dose_error_total: float = 0.0  # relative error of the total exposure time
    clamped_points: int = 0  # points whose request was below min_point_samples (overdosed)
    zero_dose_points: int = 0

    @property
    def total_samples(self) -> int:
        return self.exposure_samples + self.overhead_samples

    @property
    def exposure_time_s(self) -> float:
        return self.exposure_samples / self.rate

    @property
    def total_time_s(self) -> float:
        return self.total_samples / self.rate

    @property
    def duty_cycle(self) -> float:
        return self.exposure_samples / self.total_samples if self.total_samples else 0.0

    def as_dict(self) -> dict:
        d = dict(self.__dict__)
        d.update(
            total_samples=self.total_samples,
            exposure_time_s=self.exposure_time_s,
            total_time_s=self.total_time_s,
            duty_cycle=self.duty_cycle,
        )
        return d


class _Block:
    """Runs of a compiled job: their points (after the transform), dwells, whole samples per point,
    ``off`` the runs' first points (and the end), *elem*, *kind* per run, *sums* its part of the
    statistics (see :func:`_compile_into`)."""

    __slots__ = ("pts", "dw", "ns", "off", "elem", "kind", "sums")

    def __init__(self, pts, dw, ns, off, elem, kind, sums):
        self.pts, self.dw, self.ns, self.off, self.elem, self.kind, self.sums = pts, dw, ns, off, elem, kind, sums

    def __len__(self) -> int:
        return len(self.off) - 1


#: the points compiled at a time: the temporary arrays stay in the CPU's cache (the compile is bound
#: by memory traffic; larger pieces are slower, much smaller ones spend their time in Python)
SUB_BLOCK_POINTS = 8192
#: about the samples expanded at a time for the stream (a run is never split)
PIECE_SAMPLES = 1 << 18
#: a resumed exposure: the beam held blanked this long, then led back along the path for at least as long (s)
RESUME_LEAD_S = 1e-3
#: from this many points a job is compiled in the worker processes (:mod:`easyebl.litho.parallel`)
PARALLEL_POINTS = 1_000_000


def _point_samples(settings: VectorScanSettings, pts, dwell, off, const=None, current_map=None) -> np.ndarray:
    """Whole samples per point.

    ``diffuse`` carries the rounding remainder from point to point along
    the run (1-D error diffusion), so the *integrated* dose of an area is
    exact even when a single dwell is only a few clock ticks; each point is
    still within ±1 sample of its request.
    """
    s = settings
    pos = dwell > 0
    # clamp the *request* first so diffusion never hands a point 0 samples
    req = np.where(pos, np.maximum(dwell * s.rate, s.min_point_samples), 0.0)
    if s.quantization == "diffuse":
        n = _diffuse(req, off, const).astype(np.int64)
        # rounding can still yield min-1 for a point next to a large one; enforce the floor
        n = np.where(pos, np.maximum(n, s.min_point_samples), 0)
    else:
        n = np.where(pos, np.maximum(np.rint(req).astype(np.int64), s.min_point_samples), 0)
    if current_map is not None and len(n):
        n = current_map.correct_samples(pts, n)
    return n


def _compile_into(table: "RunTable", pts_out, dw_out, ns_out, settings: VectorScanSettings, transform=None,
                  current_map=None, calibration=None, check: bool = False, progress=None) -> tuple:
    """Compile *table* into the arrays *pts_out* (M, 2), *dw_out*, *ns_out* (M,) – the points after
    the transform, their dwells and whole samples – a few runs at a time.  Returns (``off`` the runs'
    first points and the end – a step longer than ``max_unblanked_step_um`` splits a run – *elem*,
    *kind* per run, sums: exposure samples, requested s, zero-dose points, Σ w·err², Σ w, max |err|,
    clamped points).  ``progress(fraction)`` after each few runs (it may raise to stop)."""
    s = settings
    cum = np.cumsum(table.n)
    tot = int(cum[-1]) if len(cum) else 0
    cuts = np.unique(np.searchsorted(cum, np.arange(SUB_BLOCK_POINTS, tot, SUB_BLOCK_POINTS), side="left") + 1)
    offs, elems, kinds = [np.zeros(1, np.int64)], [], []
    sums = [0, 0.0, 0, 0.0, 0.0, 0.0, 0]
    lim = s.max_unblanked_step_um
    for r0, r1 in zip(np.r_[0, cuts], np.r_[cuts, len(table)]):
        r0, r1 = int(r0), int(r1)
        if r1 <= r0:
            continue
        if progress is not None and r0:
            progress(r0 / len(table))
        n = table.n[r0:r1]
        p0 = int(cum[r0 - 1]) if r0 else 0
        pts, dw = table.materialize(r0, r1)
        if transform is not None and len(pts):
            pts = np.asarray(transform.apply(pts), float).reshape(-1, 2)
        off = np.r_[0, np.cumsum(n)]
        elem, kind = table.elem[r0:r1], table.kind[r0:r1]
        const = table.xoff[r0:r1] < 0  # an area run: one dwell throughout
        if lim is not None and len(pts) > 1:  # a longer step inside a run: a blanked jump
            big = np.hypot(*np.diff(pts, axis=0).T) > lim
            big[off[1:-1] - 1] = False
            cut = np.flatnonzero(big) + 1
            if len(cut):
                parent = np.searchsorted(off, np.union1d(off, cut)[:-1], side="right") - 1
                off = np.union1d(off, cut)
                elem, kind, const = elem[parent], kind[parent], const[parent]
        if check and len(pts):
            calibration.um_to_volts(pts, check=True)
        ns = _point_samples(s, pts, dw, off, const, current_map)
        pts_out[p0:p0 + len(pts)] = pts
        dw_out[p0:p0 + len(pts)] = dw
        ns_out[p0:p0 + len(pts)] = ns
        offs.append(off[1:] + p0)
        elems.append(elem)
        kinds.append(kind)
        pos = dw > 0
        sums[0] += int(ns.sum())
        sums[1] += float(dw.sum())
        sums[2] += int(np.count_nonzero(~pos))
        if np.any(pos):
            rp = dw[pos]
            err = ns[pos] / s.rate / rp - 1.0
            sums[3] += float((rp * err * err).sum())
            sums[4] += float(rp.sum())
            sums[5] = max(sums[5], float(np.max(np.abs(err))))
            sums[6] += int(np.count_nonzero(rp * s.rate < s.min_point_samples))
    cat = (lambda parts, dt: np.concatenate(parts).astype(dt, copy=False) if parts else np.zeros(0, dt))
    return np.concatenate(offs), cat(elems, np.int64), cat(kinds, np.int8), tuple(sums)


def _compile_shared(task: tuple) -> tuple:
    """A worker process's part of a job: compiles its runs straight into the job's shared memory (the
    points, dwells and samples from *p0* on); returns (off, elem, kind, sums) – off from *p0*."""
    from multiprocessing import shared_memory

    names, total, p0, table, settings, transform, current_map, calibration, check = task
    shms = [shared_memory.SharedMemory(name=nm) for nm in names]
    try:
        pts = np.ndarray((total, 2), float, buffer=shms[0].buf)
        dw = np.ndarray((total,), float, buffer=shms[1].buf)
        ns = np.ndarray((total,), np.int64, buffer=shms[2].buf)
        m = table.n_points
        out = _compile_into(table, pts[p0:p0 + m], dw[p0:p0 + m], ns[p0:p0 + m], settings, transform,
                            current_map, calibration, check)
        del pts, dw, ns
        return out
    finally:
        for sh in shms:
            sh.close()


class _Shared:
    """A job's shared memory: freed with the job (or with the last array still using it)."""

    def __init__(self, nbytes: list):
        from multiprocessing import shared_memory

        self.shms = []
        try:
            for nb in nbytes:
                self.shms.append(shared_memory.SharedMemory(create=True, size=max(1, int(nb))))
        except Exception:
            self.release()
            raise

    @property
    def names(self) -> list:
        return [sh.name for sh in self.shms]

    def unlink(self) -> None:
        """The names gone (POSIX: the memory stays mapped here); nothing to do on Windows."""
        import os

        if os.name != "nt":
            for sh in self.shms:
                try:
                    sh.unlink()
                except Exception:  # noqa: BLE001
                    pass

    def release(self) -> None:
        for sh in self.shms:
            try:
                sh.close()
            except BufferError:  # an array of the job still held somewhere: freed with it
                sh._buf, sh._mmap = None, None
            except Exception:  # noqa: BLE001
                pass
        self.shms = []

    def __del__(self):
        self.release()


def _seg_index(n: np.ndarray) -> tuple:
    """(segment of each item, its index in the segment) for segments of lengths *n*."""
    tot = int(n.sum())
    return np.repeat(np.arange(len(n)), n), np.arange(tot) - np.repeat(np.cumsum(n) - n, n)


def _diffuse(req: np.ndarray, off: np.ndarray, const: np.ndarray | None = None) -> np.ndarray:
    """``rint(cumsum(req))`` differenced, along each run (``off``) – exactly as run by run.  A run of
    one request throughout (*const*): its samples depend on that and its length only – each such pair
    worked out once.  The others: the runs of about the same length padded side by side (a cumulative
    sum along a row adds in the same order)."""
    n_run = np.diff(off)
    out = np.empty(len(req))
    if not len(req):
        return out
    const = np.zeros(len(n_run), bool) if const is None else np.asarray(const, bool)
    rc = np.flatnonzero(const & (n_run > 0))
    if len(rc):
        q, ln = req[off[rc]], n_run[rc]
        keys, inv = np.unique(np.column_stack([q, ln.astype(float)]), axis=0, return_inverse=True)
        pats = [np.diff(np.rint(np.cumsum(np.full(int(m), v))), prepend=0.0) for v, m in keys]
        size = np.fromiter((len(x) for x in pats), np.int64, len(pats))
        pool = np.concatenate(pats)
        seg, k = _seg_index(ln)
        src = (np.cumsum(size) - size)[np.ravel(inv)][seg] + k
        if len(rc) == len(n_run):
            out[:] = pool[src]
        else:
            out[off[rc][seg] + k] = pool[src]
    rest = np.flatnonzero(~const & (n_run > 0))
    if not len(rest):
        return out
    bucket = np.ceil(np.log2(np.maximum(n_run[rest], 1))).astype(np.int64)
    for b in np.unique(bucket):
        rs = rest[bucket == b]
        ln = n_run[rs]
        m = np.zeros((len(rs), int(ln.max())))
        row, col = _seg_index(ln)
        src = off[rs][row] + col
        m[row, col] = req[src]
        c = np.rint(np.cumsum(m, axis=1))
        d = np.diff(c, axis=1, prepend=0.0)
        out[src] = d[row, col]
    return out


class _ParallelUnavailable(Exception):
    """No worker processes / shared memory: the job is compiled in this process."""


class CompiledJob:
    """Validated, ready-to-stream vector-scan job.

    *runs*: :class:`ExposureRun` s or a :class:`RunTable`; *transform* (field → deflection µm) applied
    to the points first; *check*: every point checked against the deflection range.  A large job
    (:data:`PARALLEL_POINTS`) is compiled on all the CPUs: its runs in parts, each by a worker process
    (:mod:`easyebl.litho.parallel`) straight into the job's shared memory.  ``progress(fraction)``
    while it compiles (it may raise to stop)."""

    def __init__(self, runs, settings: VectorScanSettings, calibration: FieldCalibration, start_um,
                 current_map=None, transform=None, check: bool = False, progress=None):
        table = runs if isinstance(runs, RunTable) else RunTable.from_runs(runs)
        self.settings = settings
        self.calibration = calibration
        self.start_um = np.asarray(start_um, float)
        self._checked = bool(check)
        #: a :class:`~easyebl.litho.currentmap.CurrentMap`: each point's whole samples corrected by the beam
        #: current there (after the quantisation; the points stay)
        self.current_map = current_map
        self._runs = self._samples = None
        args = (settings, transform, current_map, calibration, check)
        shared = None
        if table.n_points >= PARALLEL_POINTS:
            try:
                self._blocks, shared = self._compile_parallel(table, args, progress)
            except _ParallelUnavailable:
                shared = None
        if shared is None:
            m = table.n_points
            pts, dw, ns = np.empty((m, 2)), np.empty(m), np.empty(m, np.int64)
            off, elem, kind, sums = _compile_into(table, pts, dw, ns, *args, progress=progress)
            self._blocks = [_Block(pts, dw, ns, off, elem, kind, sums)] if len(elem) else []
        self.stats = self._compute_stats()
        self._shared = shared  # (last: freed after the arrays when the job goes)

    def _compile_parallel(self, table: "RunTable", args: tuple, progress=None) -> tuple:
        """The runs in about four parts per CPU, each compiled by a worker process into shared memory."""
        from . import parallel

        if parallel.workers() < 2:
            raise _ParallelUnavailable()
        m = table.n_points
        try:
            shared = _Shared([16 * m, 8 * m, 8 * m])
        except Exception as e:  # noqa: BLE001 - no shared memory: compiled here
            raise _ParallelUnavailable() from e
        cum = np.cumsum(table.n)
        per = max(SUB_BLOCK_POINTS, m // (4 * parallel.workers()) + 1)
        cuts = np.unique(np.searchsorted(cum, np.arange(per, m, per), side="left") + 1)
        bounds = [(int(a), int(b)) for a, b in zip(np.r_[0, cuts], np.r_[cuts, len(table)]) if b > a]
        cm = args[2]
        if cm is not None and getattr(cm, "_interp", None) is not None:
            import dataclasses

            cm = dataclasses.replace(cm, _interp=None)  # (made again in the worker)
        tasks = [(shared.names, m, int(cum[a - 1]) if a else 0, table.slice(a, b), args[0], args[1], cm, args[3],
                  args[4]) for a, b in bounds]
        try:
            res = parallel.pmap(_compile_shared, tasks, progress)
        except parallel.Unavailable as e:
            shared.release()
            raise _ParallelUnavailable() from e
        except BaseException:
            shared.release()
            raise
        shared.unlink()
        pts = np.ndarray((m, 2), float, buffer=shared.shms[0].buf)
        dw = np.ndarray((m,), float, buffer=shared.shms[1].buf)
        ns = np.ndarray((m,), np.int64, buffer=shared.shms[2].buf)
        blocks = []
        for (a, _), (off, elem, kind, sums) in zip(bounds, res):
            p0 = int(cum[a - 1]) if a else 0
            p1 = int(off[-1]) + p0
            if len(elem):
                blocks.append(_Block(pts[p0:p1], dw[p0:p1], ns[p0:p1], off, elem, kind, sums))
        return blocks, shared

    # ---------------------------------------------------------------- analysis
    @property
    def runs(self) -> list:
        """The runs (:class:`ExposureRun`, views of the job's arrays)."""
        if self._runs is None:
            self._runs = [ExposureRun(b.pts[b.off[r]:b.off[r + 1]], b.dw[b.off[r]:b.off[r + 1]], int(b.elem[r]),
                                      KINDS[int(b.kind[r])]) for b in self._blocks for r in range(len(b))]
        return self._runs

    @property
    def samples(self) -> list:
        """Whole samples per point, run by run."""
        if self._samples is None:
            self._samples = [b.ns[b.off[r]:b.off[r + 1]] for b in self._blocks for r in range(len(b))]
        return self._samples

    @property
    def n_runs(self) -> int:
        return sum(len(b) for b in self._blocks)

    def exposed_points(self) -> np.ndarray:
        """Every point that gets beam time (> 0 samples), in the writing order (N, 2) µm."""
        parts = [b.pts[b.ns > 0] for b in self._blocks]
        return np.vstack(parts) if parts else np.zeros((0, 2))

    def _run_ends(self) -> tuple:
        """(first points, last points) of every run (R, 2)."""
        if not self._blocks:
            return np.zeros((0, 2)), np.zeros((0, 2))
        first = np.vstack([b.pts[b.off[:-1]] for b in self._blocks])
        last = np.vstack([b.pts[b.off[1:] - 1] for b in self._blocks])
        return first, last

    def _jumps(self) -> tuple:
        """(jump before each run (bool), its distance µm) – none where a run continues the last one
        (``merge_runs_within_um``)."""
        s = self.settings
        first, last = self._run_ends()
        prev = np.vstack([self.start_um[None], last[:-1]]) if len(first) else np.zeros((0, 2))
        dist = np.hypot(*(first - prev).T) if len(first) else np.zeros(0)
        jump = np.ones(len(first), bool)
        if s.merge_runs_within_um is not None and len(first) > 1:
            jump[1:] = dist[1:] > s.merge_runs_within_um
        return jump, dist

    def _settle(self, dist: np.ndarray) -> np.ndarray:
        s = self.settings
        t = np.minimum(s.settle_max_s, s.settle_base_s + s.settle_per_um_s * dist)
        return np.maximum(1, np.maximum(0, np.rint(t * s.rate)).astype(np.int64))

    def _compute_stats(self) -> CompileStats:
        s = self.settings
        st = CompileStats(rate=s.rate)
        jump, dist = self._jumps()
        self._jump, self._dist = jump, dist
        st.n_jumps = int(jump.sum())
        #: blanked samples from the jump to each run's first point: the settle, at least the run-in
        self._wait = self._settle(dist)
        if s.run_in_samples and len(jump):
            moves = np.concatenate([np.any(self._end_steps(b, 0, len(b))[0], axis=1) for b in self._blocks])
            self._wait = np.where(moves, np.maximum(self._wait, s.run_in_samples), self._wait)
        st.overhead_samples += st.n_jumps * s.lead_samples + int(self._wait[jump].sum())
        st.n_runs = len(jump)
        num = den = 0.0
        for b in self._blocks:
            exp, req_s, zero, wn, wd, emax, clamped = b.sums
            st.n_points += len(b.pts)
            st.exposure_samples += exp
            st.requested_exposure_s += req_s
            st.zero_dose_points += zero
            num += wn
            den += wd
            st.dose_error_max = max(st.dose_error_max, emax)
            st.clamped_points += clamped
        if s.blank_between_points:
            st.overhead_samples += s.n(s.point_settle_s) * st.n_points
        st.overhead_samples += s.lead_samples  # the end
        if s.park_um is not None:
            st.overhead_samples += s.park_samples
        st.overhead_samples += abs(s.delay_samples)
        st.dose_error_rms = math.sqrt(num / den) if den else 0.0
        if st.requested_exposure_s > 0:
            st.dose_error_total = st.exposure_samples / s.rate / st.requested_exposure_s - 1.0
        return st

    def check_field(self) -> None:
        """Raise :class:`OutOfFieldError` if any point maps outside the deflection range."""
        for b in self._blocks:
            if len(b.pts):
                self.calibration.um_to_volts(b.pts, check=True)

    # ----------------------------------------------------------------- stream
    def _end_steps(self, b: _Block, r0: int, r1: int) -> tuple:
        """(first step, last step) (R, 2) µm of the runs ``r0:r1``: what the run-in and run-out repeat – zero for
        a single point, an unexposed end, or without a beam delay to correct."""
        a, e = b.off[r0:r1], b.off[r0 + 1:r1 + 1]
        s0, s1 = np.zeros((r1 - r0, 2)), np.zeros((r1 - r0, 2))
        if self.settings.run_out_samples:
            k = np.flatnonzero((e - a > 1) & (b.ns[a] > 0))
            s0[k] = b.pts[a[k] + 1] - b.pts[a[k]]
            k = np.flatnonzero((e - a > 1) & (b.ns[e - 1] > 0))
            s1[k] = b.pts[e[k] - 1] - b.pts[e[k] - 2]
        return s0, s1

    def _steps_in_range(self, p: np.ndarray, step: np.ndarray, want: int, ns: np.ndarray) -> np.ndarray:
        """Whole steps from the points *p* (R, 2) µm, *ns* samples each, to cover *want* samples – fewer where
        the deflection range ends, none where the step is zero."""
        moves = np.any(step != 0, axis=1)
        n = np.where(moves, -(-want // np.maximum(ns, 1)), 0)
        if not np.any(n):
            return n
        cal = self.calibration
        v = cal.um_to_volts(p, check=False)
        dv = cal.um_to_volts(p + step, check=False) - v
        with np.errstate(divide="ignore", invalid="ignore"):
            room = np.where(dv != 0, (cal.v_full_scale - np.sign(dv) * v) / np.abs(dv), np.inf).min(axis=1)
        return np.minimum(n, np.floor(np.clip(room, 0, want))).astype(np.int64)

    def _raw_pieces(self, skip: int = 0) -> Iterator[tuple]:
        """(points_um (n,2), blank (n,)) pieces before delay compensation/chunking: some runs at a time.
        Pieces wholly within the first *skip* samples are not made: (their length, None) instead."""
        s = self.settings
        n_lead = s.lead_samples
        k_set = s.n(s.point_settle_s) if s.blank_between_points else 0
        pos = n_lead
        if n_lead and n_lead <= skip:
            yield n_lead, None
        elif n_lead:
            yield np.repeat(self.start_um[None], n_lead, 0), np.ones(n_lead, bool)
        jump_next = np.r_[self._jump[1:], True]
        g = 0
        for b in self._blocks:
            size = np.add.reduceat(b.ns, b.off[:-1]) + self._wait[g:g + len(b)] + n_lead
            cum = np.cumsum(size)
            cuts = np.unique(np.searchsorted(cum, np.arange(PIECE_SAMPLES, int(cum[-1]), PIECE_SAMPLES)) + 1)
            if pos < skip:  # the runs' exact lengths (as _expand makes them), to leave pieces out
                w = slice(g, g + len(b))
                end = pos + np.cumsum(np.add.reduceat(b.ns, b.off[:-1]) + k_set * np.diff(b.off)
                                      + np.where(self._jump[w], self._wait[w], 0) + np.where(jump_next[w], n_lead, 0))
            for r0, r1 in zip(np.r_[0, cuts], np.r_[cuts, len(b)]):
                if r1 > r0:
                    w = slice(g + int(r0), g + int(r1))
                    if pos < skip and int(end[r1 - 1]) <= skip:
                        yield int(end[r1 - 1]) - pos, None
                        pos = int(end[r1 - 1])
                        continue
                    skip = 0  # from here on everything is made
                    yield self._expand(b, int(r0), int(r1), self._jump[w], self._wait[w], jump_next[w])
            g += len(b)
        if s.park_um is not None:
            yield np.repeat(np.asarray(s.park_um, float)[None], s.park_samples, 0), np.ones(s.park_samples, bool)

    def _expand(self, b: _Block, r0: int, r1: int, jump, wait, jump_next) -> tuple:
        """The samples of the runs ``r0:r1``, each: the wait at its start (*wait* samples where it is jumped
        to, the run-in last), its points, the blanked hold at its end (before a jump; the run-out first).
        Written as rows – a position held for some samples – then repeated."""
        s = self.settings
        n_lead = s.lead_samples
        k_set = s.n(s.point_settle_s) if s.blank_between_points else 0
        a, e = b.off[r0:r1], b.off[r0 + 1:r1 + 1]
        p0, p1, ns0, ns1 = b.pts[a], b.pts[e - 1], b.ns[a], b.ns[e - 1]
        s0, s1 = self._end_steps(b, r0, r1)
        k0 = self._steps_in_range(p0, -s0, s.run_in_samples, ns0)
        k1 = self._steps_in_range(p1, s1, s.run_out_samples, ns1)
        per = 2 if k_set else 1  # rows per point
        n_in = np.where(jump, np.maximum(k0, 1), 0)
        n_pt = (e - a) * per
        n_out = np.where(jump_next, np.maximum(k1, 1), 0)
        n_row = n_in + n_pt + n_out
        start = np.cumsum(n_row) - n_row
        rows = int(n_row.sum())
        pos, cnt, blank = np.empty((rows, 2)), np.empty(rows, np.int64), np.ones(rows, bool)
        seg, j = _seg_index(n_in)  # the jump lands on the run-in's first position and waits there
        to = start[seg] + j
        pos[to] = p0[seg] - (k0[seg] - j)[:, None] * s0[seg]
        cnt[to] = np.where(j == 0, (wait - (n_in - 1) * ns0)[seg], ns0[seg])
        seg, j = _seg_index(n_pt)
        to = (start + n_in)[seg] + j
        src = a[seg] + j // per
        pos[to] = b.pts[src]
        exposed = j % per == per - 1
        cnt[to] = np.where(exposed, b.ns[src], k_set)
        blank[to] = ~exposed
        seg, j = _seg_index(n_out)  # the last position held for the rest
        to = (start + n_in + n_pt)[seg] + j
        pos[to] = p1[seg] + np.minimum(j + 1, k1[seg])[:, None] * s1[seg]
        cnt[to] = np.where(j == n_out[seg] - 1, (n_lead - (n_out - 1) * ns1)[seg], ns1[seg])
        return np.repeat(pos, cnt, axis=0), np.repeat(blank, cnt)

    def resume_lead(self, start: int) -> tuple:
        """(hold, run-in) samples a stream resumed at job sample *start* plays, blanked, before it."""
        if start <= 0:
            return 0, 0
        n = max(1, self.settings.n(RESUME_LEAD_S))
        return n, min(int(start), max(n, 4 * abs(self.settings.delay_samples)))

    def chunks(self, start: int = 0) -> Iterator[OutputChunk]:
        """The job's samples.  *start*: from this one on (an exposure resumed where it stopped), after a
        blanked lead (:meth:`resume_lead`): the beam waits a little way back on the path, then follows it
        as it did, unblanked again at *start* – the settling and the beam delay as in the whole job."""
        if start <= 0:
            yield from self._stream(0)
            return
        hold, left = self.resume_lead(start)
        waiting = True
        for c in self._stream(start - left):
            if waiting:
                waiting = False
                yield OutputChunk(np.full(hold, c.x[0]), np.full(hold, c.y[0]), np.ones(hold, bool))
            if left:
                k = min(left, len(c))
                left -= k
                bl = np.array(c.blank, bool)
                bl[:k] = True
                c = OutputChunk(c.x, c.y, bl)
            yield c

    def _stream(self, first: int) -> Iterator[OutputChunk]:
        """The samples from job sample *first* on."""
        s = self.settings
        cal = self.calibration
        d = s.delay_samples
        late = abs(d)  # d > 0: the blank edges d samples late, d < 0: X / Y
        size = s.chunk_samples
        buf_p: list = []
        buf_b: list = []
        n_buf = 0
        carry_p = None  # the last positions (X / Y late)
        carry_b = np.ones(late, bool)  # the last blank states (blank late)
        last = None

        def volts(pts: np.ndarray) -> np.ndarray:
            v = cal.um_to_volts(pts, check=False)
            # every point was checked, the run-ins and run-outs are limited: what is left is rounding and the
            # blanked start / park position – never a reason for the DAQ to stop an exposure
            return np.clip(v, -cal.v_full_scale, cal.v_full_scale) if self._checked else v

        def emit(pts: np.ndarray, bl: np.ndarray) -> OutputChunk:
            nonlocal carry_p, carry_b, last
            if d > 0:
                allb = np.concatenate([carry_b, bl])
                carry_b, bl = allb[-d:], allb[:-d]
            elif d < 0:
                if carry_p is None:
                    carry_p = np.repeat(pts[:1], late, 0)
                allp = np.vstack([carry_p, pts])
                carry_p, pts = allp[-late:], allp[:-late]
            last = pts[-1:]
            v = volts(pts)
            return OutputChunk(v[:, 0], v[:, 1], bl)

        drop = int(first)  # samples still to leave out (those not made are off it already)

        def cut(c: OutputChunk) -> OutputChunk:
            nonlocal drop
            k = min(drop, len(c))
            drop -= k
            return c.slice(k, len(c)) if k else c

        # (late samples more are made: what is late comes from them)
        for pts, bl in self._raw_pieces(max(0, int(first) - late)):
            if bl is None:
                drop -= pts
                continue
            if len(pts) == 0:
                continue
            buf_p.append(pts)
            buf_b.append(bl)
            n_buf += len(pts)
            while n_buf >= size:
                P, B = np.vstack(buf_p), np.concatenate(buf_b)
                c = cut(emit(P[:size], B[:size]))
                if len(c):
                    yield c
                buf_p, buf_b = [P[size:]], [B[size:]]
                n_buf -= size
        if n_buf:
            c = cut(emit(np.vstack(buf_p), np.concatenate(buf_b)))
            if len(c):
                yield c
        if d and last is not None:  # what is still late: the rest of X / Y (blanked), of the blank states (held)
            v = volts(carry_p if d < 0 else np.repeat(last, d, 0))
            c = cut(OutputChunk(v[:, 0], v[:, 1], np.ones(late, bool) if d < 0 else carry_b))
            if len(c):
                yield c

    def preview_arrays(self, max_samples: int = 2_000_000) -> OutputChunk:
        """Whole stream as one chunk (refuses very long jobs)."""
        if self.stats.total_samples > max_samples:
            raise ValueError(f"job has {self.stats.total_samples} samples (> {max_samples})")
        from ..core.waveform import concat_chunks

        return concat_chunks(self.chunks())


class VectorScanCompiler:
    def __init__(self, calibration: FieldCalibration, settings: VectorScanSettings | None = None):
        self.calibration = calibration
        self.settings = settings or VectorScanSettings()

    def compile(self, runs, start_um=None, check: bool = True, current_map=None, transform=None,
                progress=None) -> CompiledJob:
        """*runs* (:class:`ExposureRun` s or a :class:`RunTable`) → the job; *transform* (field →
        deflection µm) applied to the points first (a step longer than ``max_unblanked_step_um`` then
        split off as a jump); *check*: every point within the deflection range; ``progress(fraction)``
        while it compiles (it may raise to stop)."""
        if start_um is None:
            start_um = self.settings.park_um if self.settings.park_um is not None else (0.0, 0.0)
        return CompiledJob(runs, self.settings, self.calibration, start_um, current_map, transform=transform,
                           check=check, progress=progress)
