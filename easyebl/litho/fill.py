"""Turning pattern elements into ordered exposure points.

* :func:`raster_fill` – grid-aligned raster (scan-line) fill of a polygon.
  Exposure points are pixel centres of a global grid (``origin + k·step``),
  so neighbouring polygons tile without gaps or double exposure, and a point
  is exposed iff its centre lies inside the polygon (even–odd rule).  Every
  contiguous span of a scan line becomes one *run* (exposed without blanking).
* :func:`line_points` – single-pass lines, points at the centres of equal
  sub-segments (each point represents ``spacing`` of length).
* :func:`dot_points` – dots.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import math

import numpy as np

from .geometry import Dot, Polygon, Polyline

__all__ = ["FillResult", "raster_fill", "raster_spans", "raster_spans_arrays", "span_points", "Spans", "line_points", "LinePoints", "dot_points"]


@dataclass
class FillResult:
    runs: list = field(default_factory=list)  # list of (M, 2) arrays, exposure order
    step_um: float = 0.0

    @property
    def n_points(self) -> int:
        return int(sum(len(r) for r in self.runs))

    def all_points(self) -> np.ndarray:
        return np.vstack(self.runs) if self.runs else np.zeros((0, 2))


def _row_spans(px: np.ndarray, py: np.ndarray, y: float) -> np.ndarray:
    """x-intervals [xa, xb) of the even–odd interior on the horizontal line *y*."""
    x0, y0 = px, py
    x1, y1 = np.roll(px, -1), np.roll(py, -1)
    hit = ((y0 <= y) & (y1 > y)) | ((y1 <= y) & (y0 > y))
    if not np.any(hit):
        return np.zeros((0, 2))
    xs = x0[hit] + (y - y0[hit]) * (x1[hit] - x0[hit]) / (y1[hit] - y0[hit])
    xs.sort()
    return xs.reshape(-1, 2) if len(xs) % 2 == 0 else xs[: len(xs) - 1].reshape(-1, 2)


#: :func:`raster_spans_arrays` fills this many polygons at a time (a few million at once: GBs of temporaries)
SPAN_CHUNK = 250_000


@dataclass
class Spans:
    """Scan-line runs of raster fills, as descriptors (no points): run *r* is the grid points
    ``i0[r] … i0[r] + n[r] − 1`` of row ``j[r]`` (``x = gx + (i + ½)·s``, ``y = gy + (j + ½)·s``, in the
    fill's own axes – swapped back for fills along y), written backwards when ``flip[r]``; ``poly[r]``:
    the polygon (index into the polygons filled) it belongs to.  Runs in the exposure order."""

    poly: np.ndarray
    j: np.ndarray
    i0: np.ndarray
    n: np.ndarray
    flip: np.ndarray

    def __len__(self) -> int:
        return len(self.n)


def _empty_spans() -> Spans:
    z = np.zeros(0, np.int64)
    return Spans(z, z, z, z, np.zeros(0, bool))


def raster_spans(polygons: list, step_um, origin_um=(0.0, 0.0), direction: str = "x", serpentine: bool = False,
                 reverse: bool = False, window=None) -> Spans:
    """The scan-line runs of the raster fill of every polygon of *polygons* (each at its own step:
    *step_um* a number or one per polygon), all at once – the same runs, in the same order, as
    :func:`raster_fill` of each in turn.  *window* (x0, y0, x1, y1) µm: only the grid points in it
    (the same points; the runs cut to it – for looking at, not for writing)."""
    m = len(polygons)
    if not m:
        return _empty_spans()
    nv = np.fromiter((len(p.points) for p in polygons), np.int64, m)
    allp = np.concatenate([p.points for p in polygons]) if m > 1 else polygons[0].points
    return raster_spans_arrays(allp, nv, step_um, origin_um, direction, serpentine, reverse, window)


def raster_spans_arrays(allp: np.ndarray, nv: np.ndarray, step_um, origin_um=(0.0, 0.0), direction: str = "x",
                        serpentine: bool = False, reverse: bool = False, window=None, progress=None) -> Spans:
    """:func:`raster_spans` of polygons given as arrays: *allp* (Σn, 2) every polygon's vertices in turn,
    *nv* (m,) how many each has (each ≥ 1).  ``progress(fraction)`` after each chunk of polygons
    (:data:`SPAN_CHUNK`; it may raise to stop)."""
    if direction not in ("x", "y"):
        raise ValueError("direction must be 'x' or 'y'")
    nv = np.asarray(nv, np.int64)
    m = len(nv)
    if not m:
        return _empty_spans()
    allp = np.asarray(allp, float)
    s_p = np.broadcast_to(np.asarray(step_um, float), (m,)).copy()
    if not np.all(s_p > 0):
        raise ValueError("step_um must be positive")
    if m > SPAN_CHUNK:  # each polygon's runs are its own: a chunk of them at a time (the temporaries small)
        ends = np.cumsum(nv)
        parts = []
        for a in range(0, m, SPAN_CHUNK):
            b = min(m, a + SPAN_CHUNK)
            v0 = int(ends[a - 1]) if a else 0
            sp = raster_spans_arrays(allp[v0:int(ends[b - 1])], nv[a:b], s_p[a:b], origin_um, direction, serpentine,
                                     reverse, window)
            parts.append(Spans(sp.poly + a, sp.j, sp.i0, sp.n, sp.flip))
            if progress is not None:
                progress(b / m)
        return Spans(*(np.concatenate([getattr(q, f) for q in parts]) for f in ("poly", "j", "i0", "n", "flip")))
    gx, gy = (float(origin_um[0]), float(origin_um[1]))
    k = 1 if direction == "x" else 0  # the row axis
    if direction == "y":
        gx, gy = gy, gx
    px, py = allp[:, 1 - k], allp[:, k]
    start = np.r_[0, np.cumsum(nv)[:-1]]
    pid = np.repeat(np.arange(m), nv)
    nxt = np.arange(len(px)) + 1
    nxt[start + nv - 1] = start  # each polygon closed: its last vertex to its first
    x0, y0, x1, y1 = px, py, px[nxt], py[nxt]
    s_e = s_p[pid]
    # the rows of each polygon (as raster_fill: the grid rows from its lowest to its highest vertex)
    j0 = np.ceil((np.minimum.reduceat(py, start) - gy) / s_p - 0.5).astype(np.int64)
    j1 = np.floor((np.maximum.reduceat(py, start) - gy) / s_p - 0.5).astype(np.int64)
    if window is not None:
        wx0, wy0, wx1, wy1 = (float(v) for v in window)
        if direction == "y":
            wx0, wy0, wx1, wy1 = wy0, wx0, wy1, wx1
        j0 = np.maximum(j0, np.ceil((wy0 - gy) / s_p - 0.5).astype(np.int64))
        j1 = np.minimum(j1, np.floor((wy1 - gy) / s_p - 0.5).astype(np.int64))
    # the rows each edge may cross (one more either way; the exact test below decides)
    lo, hi = np.minimum(y0, y1), np.maximum(y0, y1)
    ja = np.maximum(np.ceil((lo - gy) / s_e - 0.5).astype(np.int64) - 1, j0[pid])
    jb = np.minimum(np.floor((hi - gy) / s_e - 0.5).astype(np.int64) + 1, j1[pid])
    cnt = np.where(y0 != y1, np.maximum(jb - ja + 1, 0), 0)
    e = np.repeat(np.arange(len(px)), cnt)
    if not len(e):
        return _empty_spans()
    j = ja[e] + (np.arange(len(e)) - np.repeat(np.cumsum(cnt) - cnt, cnt))
    se = s_e[e]
    y = gy + (j + 0.5) * se
    ey0, ey1 = y0[e], y1[e]
    hit = ((ey0 <= y) & (ey1 > y)) | ((ey1 <= y) & (ey0 > y))
    e, j, y, se, ey0, ey1 = e[hit], j[hit], y[hit], se[hit], ey0[hit], ey1[hit]
    ex0 = x0[e]
    xs = ex0 + (y - ey0) * (x1[e] - ex0) / (ey1 - ey0)
    p = pid[e]
    o = np.lexsort((xs, j, p))
    xs, j, p, se = xs[o], j[o], p[o], se[o]
    # even–odd: the crossings of each row in pairs (an odd last one dropped)
    new_row = np.r_[True, (p[1:] != p[:-1]) | (j[1:] != j[:-1])]
    row_start = np.flatnonzero(new_row)
    row_len = np.diff(np.r_[row_start, len(xs)])
    rank = np.arange(len(xs)) - np.repeat(row_start, row_len)
    first = (rank % 2 == 0) & (rank + 1 < np.repeat(row_len, row_len))
    a = np.flatnonzero(first)
    xa, xb, j, p, se = xs[a], xs[a + 1], j[a], p[a], se[a]
    i0 = np.ceil((xa - gx) / se - 0.5).astype(np.int64)
    i1 = np.ceil((xb - gx) / se - 0.5).astype(np.int64) - 1  # x < xb
    if window is not None:
        i0 = np.maximum(i0, np.ceil((wx0 - gx) / se - 0.5).astype(np.int64))
        i1 = np.minimum(i1, np.floor((wx1 - gx) / se - 0.5).astype(np.int64))
    ok = i1 >= i0
    i0, i1, j, p = i0[ok], i1[ok], j[ok], p[ok]
    if not len(i0):
        return _empty_spans()
    # the rows written, counted per polygon (serpentine: every other one flipped)
    new_row = np.r_[True, (p[1:] != p[:-1]) | (j[1:] != j[:-1])]
    row_id = np.cumsum(new_row) - 1
    rs = np.flatnonzero(new_row)
    new_poly = np.r_[True, p[rs][1:] != p[rs][:-1]]
    first_row_of_poly = np.maximum.accumulate(np.where(new_poly, np.arange(len(rs)), 0))
    row_index = (np.arange(len(rs)) - first_row_of_poly)[row_id]
    flip = np.bool_(reverse) ^ (bool(serpentine) & (row_index % 2 == 1))
    # a flipped row: its runs in the reverse order
    in_row = np.arange(len(j)) - rs[row_id]
    o = np.lexsort((np.where(flip, -in_row, in_row), j, p))
    return Spans(p[o], j[o], i0[o], (i1 - i0 + 1)[o], flip[o])


def span_points(sp: Spans, step_um, origin_um=(0.0, 0.0), direction: str = "x", r0: int = 0,
                r1: int | None = None) -> np.ndarray:
    """The points (Σn, 2) of runs ``r0:r1`` of *sp* (*step_um*: a number or one per polygon)."""
    r1 = len(sp) if r1 is None else r1
    n = sp.n[r0:r1]
    tot = int(n.sum())
    if not tot:
        return np.zeros((0, 2))
    s = np.asarray(step_um, float)
    s = s[sp.poly[r0:r1]] if s.ndim else np.full(r1 - r0, float(s))
    gx, gy = (float(origin_um[0]), float(origin_um[1]))
    if direction == "y":
        gx, gy = gy, gx
    first = np.cumsum(n) - n
    k = np.arange(tot) - np.repeat(first, n)
    i0 = np.repeat(sp.i0[r0:r1], n)
    idx = np.where(np.repeat(sp.flip[r0:r1], n), i0 + np.repeat(n - 1, n) - k, i0 + k)
    sr = np.repeat(s, n)
    out = np.empty((tot, 2))
    c = 0 if direction == "x" else 1
    out[:, c] = gx + (idx + 0.5) * sr
    out[:, 1 - c] = np.repeat(gy + (sp.j[r0:r1] + 0.5) * s, n)
    return out


def raster_fill(
    polygon: Polygon,
    step_um: float,
    direction: str = "x",
    serpentine: bool = False,
    origin_um: tuple = (0.0, 0.0),
    reverse: bool = False,
) -> FillResult:
    """Grid-aligned scan-line fill.

    Parameters
    ----------
    direction:
        ``"x"`` – lines along x, stepping in y (default); ``"y"`` – lines along y.
    serpentine:
        Alternate the line direction (faster, but sensitive to deflection
        lag: alternate lines are offset by ±v·τ).
    origin_um:
        Grid origin; points are at ``origin + (k + ½)·step``.
    reverse:
        Run every line in the negative direction (unidirectional).
    """
    if not step_um > 0:
        raise ValueError("step_um must be positive")
    sp = raster_spans([polygon], step_um, origin_um, direction, serpentine, reverse)
    pts = span_points(sp, step_um, origin_um, direction)
    runs = np.split(pts, np.cumsum(sp.n)[:-1]) if len(sp) else []
    return FillResult(runs=list(runs), step_um=step_um)


@dataclass
class LinePoints:
    points: np.ndarray  # (M, 2)
    spacing_um: np.ndarray  # (M,) length represented by each point


def line_points(polyline: Polyline, step_um: float) -> LinePoints:
    """Points along a polyline, each representing an equal share of its segment."""
    if not step_um > 0:
        raise ValueError("step_um must be positive")
    out, sp = [], []
    p = polyline.points
    for a, b in zip(p[:-1], p[1:]):
        L = float(math.hypot(*(b - a)))
        if L == 0:
            continue
        n = max(1, int(round(L / step_um)))
        t = (np.arange(n) + 0.5) / n
        out.append(a + (b - a) * t[:, None])
        sp.append(np.full(n, L / n))
    if not out:
        raise ValueError("polyline has zero length")
    return LinePoints(np.vstack(out), np.concatenate(sp))


def dot_points(dots: list) -> np.ndarray:
    return np.array([[d.x, d.y] for d in dots], float).reshape(-1, 2)
