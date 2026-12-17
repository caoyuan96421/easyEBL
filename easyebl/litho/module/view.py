"""The stage view: a zoomable, pannable plot in SCS (stage µm) with the chips and their fields.

* every field of every Exposure: its field of view (dashed square at the stage target, through
  the stage → beam rotation), its pattern where the chip map puts it, a cross at its centre;
  the whole GDS – every layer, also outside the fields – is drawn gray under it (the layers the
  Exposure does not write stay gray);
* the selected step's fields: highlighted;
* chips: their CCS origin and x / y axes (through the chip map: nominal, or measured by a Global
  Align); Global Align markers (magenta ×), Local markers (cyan ×);
* marker picking (:meth:`StageView.start_pick`): the corners and centres of every polygon of the
  Exposure's GDS snap, the nearest one under the cursor is ringed;
* named stage positions, the stage (white ○) and its current field of view (green: the full
  deflection field; red: the SEM imaging scan when it is reduced or shifted);
* drawing modes (:meth:`StageView.set_modes`): the patterns coloured by field or by dose factor
  (from the GDS, see the Exposure's dose source) and the shots themselves (Show dots: 10 nm
  circles, zoomed in to 10 µm);
* Simulate write (:meth:`StageView.simulate`): a dummy write in the order of the compiled stream
  (:mod:`~easyebl.litho.module.simulate`).

The large, static drawing – the GDS outlines, the patterns (plain / by field / by dose, the selected
step's), the written fills – is not painted by its plot items (they keep the data): one frame buffer
(:class:`~easyebl.litho.module.raster.RasterLayer`) draws it into an image of the view on threads; a
pan / zoom moves the last image at once, the new one follows.
"""
from __future__ import annotations

import math

import numpy as np
import pyqtgraph as pg
from PySide6 import QtCore, QtGui, QtWidgets

from ..coords import StageAxes
from ..geometry import Shapes, as_shapes
from ..gds import layer_mask
from ...core.transforms import AffineTransform
from ..schedule import (FIELD0_NAME, Exposure, PatternSpec, exposure_fields, exposure_point_weights,
                        field_pattern)
from ..compiler import scan_settings
from ..schedule import beam_current_for
from ..writer import element_bounds, shot_points
from .raster import Polys, RasterLayer, segments
from .simulate import SimField, WriteSimulator


def _exposure_params(op, schedule, current_pa: float = 100.0, rate: float | None = None):
    """Parameters for the preview (the shots, Simulate write) at *current_pa* (0: 100 pA); *rate*:
    the DAQ's output rate (the dwell in whole samples, the step scaled as the run does; None: the
    schedule's vector-scan default)."""
    from ..runner import params_for_dose

    try:
        vs = scan_settings(getattr(schedule, "vector_settings", None), rate)
        r, n = vs.rate, vs.min_point_samples
    except Exception:  # noqa: BLE001
        r, n = None, 1
    return params_for_dose(op.dose_uC_cm2, op.step_nm * 1e-3, (current_pa or 100.0) * 1e-12,
                           getattr(schedule, "settings", None), r, n, getattr(op, "order", None))

__all__ = ["StageView", "outline_arrays", "field_color_indices", "oklab", "colour_distance", "nice_step", "snap_targets", "SNAP_PX", "MAX_DOTS", "FIELD_COLORS",
           "DOTS_ZOOM_UM", "SHOT_DIAMETER_UM"]

#: at most this many exposure points drawn (Show dots); more: every n-th
MAX_DOTS = 400_000
#: Show dots draws the shots only while the plot shows at most this much (µm, both axes)
DOTS_ZOOM_UM = 10.0
#: Show dots: each shot a filled circle this wide (µm, scales with the zoom)
SHOT_DIAMETER_UM = 0.01
#: Color by Field: 10 colours as far apart as can be in OKLab (bright on the dark plot, not too
#: saturated, away from the warning red, the selected yellow and the gray GDS); each field gets the
#: one furthest from its neighbours' (:func:`field_color_indices`)
FIELD_COLORS = ((60, 180, 165), (45, 165, 255), (195, 135, 255), (255, 195, 255), (255, 90, 180),
                (255, 195, 135), (210, 150, 0), (180, 240, 30), (90, 195, 0), (60, 240, 195))
#: Color by Dose: colour levels from the lowest to the highest dose factor (viridis); dose 0: gray
DOSE_BINS = 64
C_DOSE_ZERO = (110, 110, 110)

#: a pick snaps to a target nearer than this (screen pixels)
SNAP_PX = 12.0

C_PATTERN = (90, 190, 255)
C_WARN = (255, 90, 90)
C_OUTSIDE = (255, 0, 0)  # the vertices outside the field of view
MAX_OUTSIDE = 5000  # … at most this many drawn per field
C_SELECTED = (255, 220, 40)
SEL_WIDTH = 2.6  # the selected Exposure's outlines (its colour stays: plain, Field or Dose)
C_FOV = (80, 255, 120)
C_PLAN_FOV = (150, 150, 170, 110)
C_GLOBAL = (255, 80, 200)
C_LOCAL = (60, 230, 230)
C_POS = (255, 170, 60)
C_WCS = (255, 220, 40, 90)
C_OTHER = (120, 120, 128)
C_SCAN = (255, 50, 50)


def oklab(rgb) -> np.ndarray:
    """sRGB 0–255 (…, 3) → OKLab (…, 3)."""
    c = np.asarray(rgb, float)[..., :3] / 255.0
    c = np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)
    r, g, b = np.moveaxis(c, -1, 0)
    lms = np.cbrt(np.stack([0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b,
                            0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b,
                            0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b], -1))
    return lms @ np.array([[0.2104542553, 1.9779984951, 0.0259040371],
                           [0.7936177850, -2.4285922050, 0.7827717662],
                           [-0.0040720468, 0.4505937099, -0.8086757660]])


def colour_distance(a, b) -> np.ndarray:
    """How different colours look: their OKLab distance."""
    return np.linalg.norm(oklab(a) - oklab(b), axis=-1)


_FIELD_D = colour_distance(np.asarray(FIELD_COLORS)[:, None], np.asarray(FIELD_COLORS)[None])
#: Color by Field: fields whose centres are closer than this × the larger field size are neighbours
#: (on a grid: the 8 around, the diagonals too)
NEIGHBOUR_SIZES = 1.5


def field_color_indices(centres, sizes) -> np.ndarray:
    """Each field's colour (an index into FIELD_COLORS), in the run order: the one that looks most
    different from the colours of its neighbours already given (nearer ones count more: the
    difference × centre distance / field size), ties to the colour used least.  On a regular grid
    no two touching fields, diagonals too, share a colour."""
    pts = np.asarray(centres, float).reshape(-1, 2)
    sz = np.broadcast_to(np.asarray(sizes, float), (len(pts),)).astype(float)
    n, k = len(pts), len(FIELD_COLORS)
    out = np.zeros(n, np.int64)
    if n == 0:
        return out
    from scipy.spatial import cKDTree

    tree = cKDTree(pts)
    near = tree.query_ball_point(pts, NEIGHBOUR_SIZES * float(sz.max()))
    used = np.zeros(k)

    def score(js, d):  # how far each colour is from the nearest-weighted neighbour's
        return (_FIELD_D[:, out[js]] * np.maximum(d, 0.25)[None]).min(axis=1)

    for i in range(n):
        js = np.array([j for j in near[i] if j < i], np.int64)
        d = np.linalg.norm(pts[js] - pts[i], axis=1) / np.maximum(sz[js], sz[i]) if len(js) else np.zeros(0)
        best = np.arange(k)
        ring = d < NEIGHBOUR_SIZES
        if ring.any():
            s1 = score(js[ring], d[ring])
            best = np.flatnonzero(s1 >= s1.max() - 1e-9)
        c = int(best[np.argmin(used[best])])
        out[i] = c
        used[c] += 1
    return out


def outline_arrays(pieces, max_points: int = 2_000_000) -> tuple[np.ndarray, np.ndarray]:
    """x, y of point arrays, NaN-separated (one plot item for many shapes)."""
    parts, n = [], 0
    for p in pieces:
        parts.append(p)
        parts.append(np.array([[np.nan, np.nan]]))
        n += len(p) + 1
        if n > max_points:
            break
    if not parts:
        return np.zeros(0), np.zeros(0)
    a = np.vstack(parts)
    return a[:, 0], a[:, 1]


def _dose_color(t: float) -> tuple:
    """viridis-like colour of *t* in 0 … 1."""
    stops = ((0.0, (68, 1, 84)), (0.25, (59, 82, 139)), (0.5, (33, 145, 140)), (0.75, (94, 201, 98)),
             (1.0, (253, 231, 37)))
    t = min(1.0, max(0.0, float(t)))
    for (t0, c0), (t1, c1) in zip(stops, stops[1:]):
        if t <= t1:
            f = (t - t0) / (t1 - t0)
            return tuple(int(round(a + (b - a) * f)) for a, b in zip(c0, c1))
    return stops[-1][1]


class DoseColorBar(QtWidgets.QWidget):
    """The colour bar of Color by Dose, on the plot's right edge: the viridis colour map from the
    lowest (bottom) to the highest (top) dose factor, with labelled ticks."""

    BAR_W, BAR_H, TICKS = 14, 180, 5

    def __init__(self, parent=None):
        super().__init__(parent)
        self.lo = self.hi = 1.0
        self.zero = False  # dose-0 shapes drawn (gray)
        self.setAttribute(QtCore.Qt.WA_TransparentForMouseEvents)
        self.hide()

    def set_range(self, lo: float, hi: float, zero: bool = False) -> None:
        self.lo, self.hi, self.zero = float(lo), float(hi), bool(zero)
        fm = self.fontMetrics()
        w = max(fm.horizontalAdvance(t) for t in self.labels() + ["dose factor", "0 (gray)"])
        self.setFixedSize(self.BAR_W + 14 + w, self.BAR_H + 2 * fm.height() + (fm.height() if zero else 0) + 10)
        self.update()

    def ticks(self) -> list:
        if self.hi - self.lo <= 1e-12:
            return [self.lo]
        return [self.lo + (self.hi - self.lo) * k / (self.TICKS - 1) for k in range(self.TICKS)]

    def labels(self) -> list:
        return [f"{v:.3f}" for v in self.ticks()]

    def paintEvent(self, _e):
        qp = QtGui.QPainter(self)
        qp.fillRect(self.rect(), QtGui.QColor(20, 20, 26, 210))
        fm = self.fontMetrics()
        qp.setPen(QtGui.QColor(220, 220, 220))
        qp.drawText(4, fm.ascent() + 3, "dose factor")
        x0, y0 = 6, fm.height() + 8
        h = self.BAR_H
        flat = self.hi - self.lo <= 1e-12
        if flat:
            qp.fillRect(x0, y0, self.BAR_W, h, QtGui.QColor(*_dose_color(0.5)))
        else:
            g = QtGui.QLinearGradient(0, y0 + h, 0, y0)
            for k in range(11):
                g.setColorAt(k / 10, QtGui.QColor(*_dose_color(k / 10)))
            qp.fillRect(x0, y0, self.BAR_W, h, QtGui.QBrush(g))
        qp.setPen(QtGui.QColor(200, 200, 200))
        qp.drawRect(x0, y0, self.BAR_W, h)
        for v, t in zip(self.ticks(), self.labels()):
            y = y0 + h / 2 if flat else y0 + h - (v - self.lo) / (self.hi - self.lo) * h
            qp.drawLine(x0 + self.BAR_W, int(y), x0 + self.BAR_W + 4, int(y))
            qp.drawText(x0 + self.BAR_W + 7, int(y + fm.ascent() / 2 - 1), t)
        if self.zero:
            y = y0 + h + 6
            qp.fillRect(x0, y, self.BAR_W, fm.height() - 2, QtGui.QColor(*C_DOSE_ZERO))
            qp.drawText(x0 + self.BAR_W + 7, y + fm.ascent() - 1, "0 (gray)")
        qp.end()


class Outline:
    """A pattern's outlines on the stage, built in one numpy pass: *xy* (M, 2) SCS µm, NaN-separated –
    a polygon closed, a line through its points, a dot as a zero-length segment – and *off* where each
    element starts in it (element k: ``xy[off[k]:off[k + 1] - 1]``); *doses* each one's dose factor."""

    def __init__(self, pattern, to_scs=None, centre=(0.0, 0.0)):
        s = as_shapes(pattern)
        self.n = len(s)
        self.doses = s.dose.astype(float)
        self.polygon = s.kind == 0
        self._by_dose = None
        if not self.n:
            self.xy, self.off = np.zeros((0, 2)), np.zeros(1, int)
            return
        n = s.counts
        closed = s.kind != 1  # polygons, dots: back to the first point
        ln = n + closed + 1
        os_ = np.r_[0, np.cumsum(ln)]
        xy = np.full((int(os_[-1]), 2), np.nan)
        xy[np.arange(len(s.xy)) + np.repeat(os_[:-1] - s.off[:-1], n)] = s.xy
        cl = np.flatnonzero(closed)
        xy[os_[cl] + n[cl]] = s.xy[s.off[cl]]
        xy += np.asarray(centre, float)
        self.xy = to_scs(xy) if to_scs is not None else xy
        self.off = os_

    def shape(self, k: int) -> np.ndarray:
        return self.xy[self.off[k]:self.off[k + 1] - 1]

    def rings(self, ks) -> tuple:
        """(points, how many each) of elements *ks*: each one's :meth:`shape` in turn."""
        ks = np.asarray(ks, np.int64)
        ln = self.off[ks + 1] - self.off[ks] - 1
        st = np.repeat(self.off[ks], ln) + (np.arange(int(ln.sum())) - np.repeat(np.cumsum(ln) - ln, ln))
        return self.xy[st], ln

    def written_bounds(self):
        """(x0, y0, x1, y1) around the elements written (dose factor > 0); None: none."""
        if "_wb" not in self.__dict__:
            ks = np.flatnonzero(self.doses > 0)
            if not len(ks):
                self._wb = None
            else:
                if len(ks) == self.n:
                    xy = self.xy
                else:
                    ln = self.off[ks + 1] - self.off[ks]
                    xy = self.xy[np.repeat(self.off[ks], ln) + (np.arange(ln.sum()) - np.repeat(np.cumsum(ln) - ln, ln))]
                lo, hi = np.nanmin(xy, axis=0), np.nanmax(xy, axis=0)
                self._wb = (float(lo[0]), float(lo[1]), float(hi[0]), float(hi[1])) if np.all(np.isfinite(lo)) else None
        return self._wb

    def by_dose(self) -> dict:
        """{dose factor: the outlines of its elements (NaN-separated)}."""
        if self._by_dose is None:
            out = {}
            for d in np.unique(self.doses):
                ks = np.flatnonzero(self.doses == d)
                if len(ks) == self.n:
                    out[float(d)] = self.xy
                    continue
                ln = self.off[ks + 1] - self.off[ks]
                st = np.repeat(self.off[ks], ln) + (np.arange(ln.sum()) - np.repeat(np.r_[0, np.cumsum(ln)[:-1]], ln))
                out[float(d)] = self.xy[st]
            self._by_dose = out
        return self._by_dose


#: a field (or the whole GDS) with more outline points than this is drawn at a level of detail
#: (:class:`LodOutline`): its outlines would take GBs and seconds to draw
LOD_POINTS = 2_000_000
#: zoomed in to at most this many outline points in view: those shapes themselves
LOD_VIEW_POINTS = 1_500_000
#: the coverage drawn zoomed out: a grid of this many cells along the pattern's longer side
LOD_GRID = 512
#: Color by dose zoomed out: at most this many dose levels (more: grouped into as many bins)
LOD_DOSES = 64


class _LodPiece:
    """What a :class:`LodOutline` draws for one view: as an :class:`Outline` – *xy* (NaN-separated),
    :meth:`by_dose`, :meth:`written_bounds`."""

    def __init__(self, xy, by_dose: dict, wb):
        self.xy, self._by_dose, self._wb = xy, by_dose, wb

    def by_dose(self) -> dict:
        return self._by_dose

    def written_bounds(self):
        return self._wb


def _boundary(occ: np.ndarray, x0: float, y0: float, cs: float) -> np.ndarray:
    """The outline of the occupied cells of the grid *occ* (H, W; cell (0, 0) at *x0*, *y0*, *cs* wide):
    each straight run of its border one segment, NaN-separated (M, 2)."""
    p = np.pad(occ, 1)
    segs = []
    for horiz in (True, False):
        # the cell edges between occupied and empty: rows of grid lines (horizontal) or columns (vertical)
        f = (p[1:, 1:-1] != p[:-1, 1:-1]) if horiz else (p[1:-1, 1:] != p[1:-1, :-1]).T
        d = np.diff(np.pad(f, ((0, 0), (1, 1))).astype(np.int8), axis=1)
        k, a = np.nonzero(d == 1)
        _, b = np.nonzero(d == -1)
        if not len(k):
            continue
        line, s0, s1 = k * cs, a * cs, b * cs
        if horiz:
            segs.append(np.column_stack([x0 + s0, y0 + line, x0 + s1, y0 + line]))
        else:
            segs.append(np.column_stack([x0 + line, y0 + s0, x0 + line, y0 + s1]))
    if not segs:
        return np.zeros((0, 2))
    s = np.vstack(segs)
    out = np.full((3 * len(s), 2), np.nan)
    out[0::3], out[1::3] = s[:, :2], s[:, 2:]
    return out


class LodOutline:
    """A huge pattern's outlines at a level of detail (more than :data:`LOD_POINTS` points): zoomed out,
    the outline of the cells of a coverage grid the shapes fall in (:data:`LOD_GRID`; Color by dose:
    one per dose level); zoomed in to at most :data:`LOD_VIEW_POINTS` points in view, the
    :class:`Outline` of the shapes in view.  *to_scs* must be affine (a chip map)."""

    def __init__(self, pattern, to_scs=None, centre=(0.0, 0.0)):
        s = as_shapes(pattern)
        self.s, self.n = s, len(s)
        self.to_scs = to_scs if to_scs is not None else (lambda p: np.asarray(p, float))
        self.centre = np.asarray(centre, float)
        self.b = s.bounds() + np.r_[self.centre, self.centre]  # each shape's box, field centre added
        o = np.asarray(self.to_scs(np.array([[0.0, 0.0], [1.0, 0.0], [0.0, 1.0]])), float)
        self._a_inv = np.linalg.inv(np.column_stack([o[1] - o[0], o[2] - o[0]]))
        self._t = o[0]
        self._pts = s.counts + (s.kind != 1) + 1  # outline rows per shape
        w = s.dose > 0
        if w.any():
            bb = self.b[w]
            c = np.array([[bb[:, 0].min(), bb[:, 1].min()], [bb[:, 2].max(), bb[:, 1].min()],
                          [bb[:, 0].min(), bb[:, 3].max()], [bb[:, 2].max(), bb[:, 3].max()]])
            q = np.asarray(self.to_scs(c), float)
            lo, hi = q.min(0), q.max(0)
            self._wb = (float(lo[0]), float(lo[1]), float(hi[0]), float(hi[1]))
        else:
            self._wb = None
        self._cover = None
        self._last = (None, None)  # (key, piece)

    def written_bounds(self):
        return self._wb

    def _in_view(self, rect) -> np.ndarray | None:
        """The shapes whose box meets the SCS rectangle *rect* (x0, y0, x1, y1); None: all."""
        if rect is None:
            return None
        x0, y0, x1, y1 = rect
        c = (np.array([[x0, y0], [x1, y0], [x0, y1], [x1, y1]], float) - self._t) @ self._a_inv.T
        lo, hi = c.min(0), c.max(0)
        b = self.b
        return np.flatnonzero((b[:, 0] <= hi[0]) & (b[:, 2] >= lo[0]) & (b[:, 1] <= hi[1]) & (b[:, 3] >= lo[1]))

    def key(self, rect) -> tuple:
        """What :meth:`view` draws for *rect*: ("cover",) or ("in", the shapes in view)."""
        idx = self._in_view(rect)
        n = int(self._pts.sum() if idx is None else self._pts[idx].sum())
        if n > LOD_VIEW_POINTS:
            return ("cover",)
        if idx is None:
            return ("in", self.n, 0, self.n - 1, -1)
        if not len(idx):
            return ("in", 0)
        return ("in", len(idx), int(idx[0]), int(idx[-1]), int(idx.sum()))

    def view(self, rect) -> _LodPiece:
        """The outlines to draw with the plot showing the SCS rectangle *rect* (None: all)."""
        k = self.key(rect)
        if self._last[0] == k:
            return self._last[1]
        if k[0] == "cover":
            piece = self.coverage()
        else:
            idx = self._in_view(rect)
            ol = Outline(self.s if idx is None else self.s.take(idx), self.to_scs, self.centre)
            piece = _LodPiece(ol.xy, ol.by_dose(), self._wb)
        self._last = (k, piece)
        return piece

    def coverage(self) -> _LodPiece:
        """The outline of the coverage grid (all shapes, and per dose level), kept."""
        if self._cover is not None:
            return self._cover
        b = self.b
        x0, y0 = b[:, 0].min(), b[:, 1].min()
        span = max(b[:, 2].max() - x0, b[:, 3].max() - y0, 1e-9)
        cs = span / LOD_GRID
        w = h = LOD_GRID
        i0 = np.clip(((b[:, 0] - x0) / cs).astype(np.int64), 0, w - 1)
        i1 = np.clip(((b[:, 2] - x0) / cs).astype(np.int64), 0, w - 1)
        j0 = np.clip(((b[:, 1] - y0) / cs).astype(np.int64), 0, h - 1)
        j1 = np.clip(((b[:, 3] - y0) / cs).astype(np.int64), 0, h - 1)
        # every cell each shape's box covers (a shape larger than a cell: several)
        nx, ny = i1 - i0 + 1, j1 - j0 + 1
        k = nx * ny
        cell = np.zeros(0, np.int64)
        shape = np.zeros(0, np.int64)
        if len(k):
            shape = np.repeat(np.arange(len(k)), k)
            r = np.arange(int(k.sum())) - np.repeat(np.cumsum(k) - k, k)
            cell = (j0[shape] + r // nx[shape]) * w + i0[shape] + r % nx[shape]
        occ = np.zeros(w * h, bool)
        occ[cell] = True
        xy = self.to_scs(_boundary(occ.reshape(h, w), x0, y0, cs))
        doses = self.s.dose
        lv = np.unique(doses)
        if len(lv) > LOD_DOSES:  # binned: each bin drawn at its shapes' mean dose
            edges = np.linspace(lv[0], lv[-1], LOD_DOSES + 1)
            g = np.clip(np.searchsorted(edges, doses, side="right") - 1, 0, LOD_DOSES - 1)
            rep = np.bincount(g, weights=doses, minlength=LOD_DOSES) / np.maximum(np.bincount(g, minlength=LOD_DOSES), 1)
        else:
            g = np.searchsorted(lv, doses)
            rep = lv
        by = {}
        gs = g[shape]
        for gi in np.unique(g):
            o = np.zeros(w * h, bool)
            o[cell[gs == gi]] = True
            by[float(rep[gi])] = self.to_scs(_boundary(o.reshape(h, w), x0, y0, cs))
        self._cover = _LodPiece(xy, by, self._wb)
        return self._cover


def _chip_key(g) -> tuple:
    return tuple(np.round(np.asarray(g.linear, float).ravel(), 12)) + tuple(np.round(np.asarray(g.offset, float), 9))


def snap_targets(op, library) -> tuple[np.ndarray, list]:
    """Where a marker pick snaps, for the Exposure *op*: every corner and the centre of every polygon of
    its GDS (all layers, also outside its fields), dots and path points – in CCS.  Returns (points
    (N, 2), kinds: "corner" / "centre" / "point")."""
    sh = as_shapes(_whole_gds(op, library)) if op.path else Shapes.empty()
    if not len(sh):
        return np.zeros((0, 2)), []
    n = sh.counts
    poly = sh.kind == 0
    # each element's points (a polygon's: corners, then its centre), element after element
    cen = np.zeros((len(sh), 2))
    pi = np.flatnonzero(poly)
    if len(pi):
        cen[pi] = _centroids(sh.take(pi))
    m = n + poly
    o = np.r_[0, np.cumsum(m)]
    a = np.empty((int(o[-1]), 2))
    a[np.arange(len(sh.xy)) + np.repeat(o[:-1] - sh.off[:-1], n)] = sh.xy
    a[o[1:][pi] - 1] = cen[pi]
    code = np.repeat(np.where(poly, 0, 2), m)  # 0 corner, 1 centre, 2 point
    code[o[1:][pi] - 1] = 1
    _, keep = np.unique(np.round(a, 6), axis=0, return_index=True)  # shared corners once
    keep = np.sort(keep)
    names = ("corner", "centre", "point")
    return a[keep], [names[c] for c in code[keep]]


def _centroids(sh) -> np.ndarray:
    """(N, 2) the area centroid of each polygon of *sh* (the vertex mean when it has no area)."""
    st, n = sh.off[:-1], sh.counts
    p = sh.xy
    nxt = np.arange(1, len(p) + 1)
    nxt[sh.off[1:] - 1] = st
    q = p[nxt]
    cross = p[:, 0] * q[:, 1] - q[:, 0] * p[:, 1]
    a = np.add.reduceat(cross, st) / 2.0
    cx = np.add.reduceat((p[:, 0] + q[:, 0]) * cross, st)
    cy = np.add.reduceat((p[:, 1] + q[:, 1]) * cross, st)
    mean = np.add.reduceat(p, st, axis=0) / n[:, None]
    ok = np.abs(a) >= 1e-12
    out = mean.copy()
    out[ok] = np.column_stack([cx[ok], cy[ok]]) / (6.0 * a[ok])[:, None]
    return out


def _whole_gds(op, library):
    """The top cell of the Exposure's GDS, flattened, every layer, in CCS (GDS + offset); [] when it
    cannot be read."""
    try:
        top = op.top
        if not top:
            tops = library.top_cells(op.path)
            if len(tops) != 1:
                return []
            top = tops[0]
        return library.get(PatternSpec("gds", op.path, top, None,
                                       AffineTransform.translation(*map(float, op.offset))))
    except Exception:  # noqa: BLE001 - shown as a warning elsewhere
        return []


def _all_in_fields(op, library) -> bool:
    """Every shape of *op*'s GDS is in its fields, on layers it writes: its top cell places the fields and
    has no shapes of its own, every layer written, no array (the gray whole GDS would draw them again)."""
    try:
        gf = library.library(op.path)
        top = op.top or (gf.tops[0] if len(gf.tops) == 1 else None)
        return bool(top is not None and op.layers is None and not getattr(op, "array", None)
                    and not len(gf.cells.get(top, ())) and gf.refs.get(top))
    except Exception:  # noqa: BLE001
        return False


def _same_fields(a: list, b: list) -> bool:
    return [(f.step, f.index, id(f.pattern)) for f in a] == [(f.step, f.index, id(f.pattern)) for f in b]


def nice_step(span: float) -> float:
    if span <= 0:
        return 1.0
    e = 10 ** math.floor(math.log10(span))
    for m in (1, 2, 5, 10):
        if span <= m * e:
            return m * e
    return 10 * e


def _beam_to_stage(xcs, centre, binv=None, beamcal=None) -> np.ndarray:
    """Scan positions (XCS, (N, 2)) on the stage at *centre*, as the markers are measured: the beam calibration
    (*beamcal*, None: XCS = BCS), then B⁻¹."""
    q = np.asarray(xcs, float)
    if beamcal is not None:
        q = np.asarray(beamcal.to_bcs(q), float)
    if binv is not None:
        q = q @ np.asarray(binv, float).T
    return q + np.asarray(centre, float)


def _beam_square(centre, half, binv=None, beamcal=None) -> np.ndarray:
    """The deflection field (a square in XCS) on the stage."""
    return _beam_to_stage(_square((0.0, 0.0), half), centre, binv, beamcal)


def _square(centre, half) -> np.ndarray:
    cx, cy = centre
    return np.array([[cx - half, cy - half], [cx + half, cy - half], [cx + half, cy + half], [cx - half, cy + half],
                     [cx - half, cy - half]])


class StageView(pg.PlotWidget):
    """See module docstring.  ``stepClicked(index)`` when a field is clicked; ``contextRequested(x, y,
    screen_pos)`` on a right click (SCS µm of the click, global screen position for a menu); in pick
    mode ``markerPicked(x, y)`` (CCS µm) and ``pickCancelled()``."""

    stepClicked = QtCore.Signal(int)
    contextRequested = QtCore.Signal(float, float, object)
    markerPicked = QtCore.Signal(float, float)
    pickCancelled = QtCore.Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAspectLocked(True)
        self.showGrid(x=True, y=True, alpha=0.25)
        self.setLabel("bottom", "stage X (SCS)", "µm")
        self.setLabel("left", "stage Y (SCS)", "µm")
        self.setBackground((18, 18, 22))
        self.getPlotItem().getViewBox().setDefaultPadding(0.05)
        self.getPlotItem().getViewBox().setMenuEnabled(False)  # our own context menu (Move…)
        self.getPlotItem().ctrlMenu = None

        def item(color, width=1.0, style=None):
            pen = pg.mkPen(color, width=width, style=style) if style is not None else pg.mkPen(color, width=width)
            it = pg.PlotDataItem(pen=pen, connect="finite")
            self.addItem(it)
            return it

        self._plan_fov = item(C_PLAN_FOV, 1, QtCore.Qt.DashLine)
        self._links = item(C_WCS, 1.5)  # the chips' CCS axes
        self._other = item(C_OTHER, 1)  # the GDS layers that are not exposed (under the exposed ones)
        self._patterns = item(C_PATTERN, 1)
        self._warn = item(C_WARN, 1.2)
        self._selected = item(C_PATTERN, SEL_WIDTH)  # the selected Exposure: thicker, in its colour
        self._selected_warn = item(C_WARN, SEL_WIDTH)
        self._fov = item(C_FOV, 2)
        self._scan = item(C_SCAN, 2)
        # the frame buffer: draws the static outlines (and fills) instead of their items
        vb = self.getPlotItem().getViewBox()
        self.raster = RasterLayer(self, vb, self._raster_sources)
        self.raster.setZValue(-0.5)  # over the fills' and dots' level, under the live items
        vb.addItem(self.raster, ignoreBounds=True)
        self._seg_memo: dict = {}  # id(item) -> (its x data, Segs)
        for it in (self._other, self._patterns, self._warn, self._selected, self._selected_warn):
            self._rasterized(it)  # the SEM imaging scan when it is a part of the field
        self._origins = pg.ScatterPlotItem(symbol="+", size=9, pen=pg.mkPen(C_PLAN_FOV[:3], width=1), brush=None)
        self._global = pg.ScatterPlotItem(symbol="x", size=12, pen=pg.mkPen(C_GLOBAL, width=2), brush=None)
        self._local = pg.ScatterPlotItem(symbol="x", size=12, pen=pg.mkPen(C_LOCAL, width=2), brush=None)
        self._positions = pg.ScatterPlotItem(symbol="s", size=10, pen=pg.mkPen(C_POS), brush=pg.mkBrush(C_POS))
        self._stage = pg.ScatterPlotItem(symbol="o", size=16, pen=pg.mkPen((255, 255, 255), width=2), brush=None)
        self._chips = pg.ScatterPlotItem(symbol="o", size=10, pen=pg.mkPen(C_SELECTED, width=2), brush=None)
        self._chip_labels: list = []
        for it in (self._origins, self._global, self._local, self._positions, self._stage, self._chips):
            self.addItem(it)
        # the exposed pattern, filled while it is written (set_written)
        # the vertices outside the field of view, as the run found them (set_outside)
        self._outside: dict = {}  # (step, field index) -> CCS points (N, 2)
        self._outside_dots = pg.ScatterPlotItem(symbol="o", size=7, pen=None, brush=pg.mkBrush(C_OUTSIDE))
        self._outside_dots.setZValue(15)
        self.addItem(self._outside_dots)
        self._written: dict = {}  # (step, field index) -> fraction written (0 … 1)
        self._fill_fields: dict = {}  # (step, field index) -> ([polygon SCS], cumulative weight, [colour key])
        self._fill_items: dict = {}  # colour -> Polys (drawn by the frame buffer, under the outlines)
        self._fills_hidden = False
        self._fill_timer = QtCore.QTimer(self)
        self._fill_timer.setSingleShot(True)
        self._fill_timer.setInterval(200)  # at most ~5 redraws / s while writing
        self._fill_timer.timeout.connect(self._update_fill)
        # drawing modes
        self.color_mode = "plain"  # "plain" | "field" | "dose"
        self.show_dots = False
        self.output_rate = lambda: None  # () -> the DAQ's output rate (the window sets it)
        self._colored: list = []  # PlotDataItems of the coloured patterns (one per colour)
        self._colored_sel: list = []  # … those of the selected Exposure (thicker)
        self._sim_fields: list = []  # every written field, in the run's order (Simulate write)
        self.simulator = WriteSimulator(self, self._fill_color)
        self.sim_layer = None  # Simulate write's frame buffer over the plot (SimLayer; None: not frozen)
        self._sim_hidden: list = []  # the items taken off for it (their visibility before)
        self._unexposed = segments(np.zeros(0), np.zeros(0))  # the gray of the layers not written (Simulate write)
        self._sim_snapping = False
        self._field0_labels: list = []  # "Field 0 (Global Align)" at its field
        self._dots = pg.PlotDataItem(pen=None, symbol="o", symbolSize=SHOT_DIAMETER_UM, symbolPen=None,
                                     symbolBrush=pg.mkBrush(90, 190, 255, 200), pxMode=False)  # 10 nm shots
        self._dots.setZValue(-1)
        self.addItem(self._dots)
        self._sample_stage = pg.PlotDataItem(pen=pg.mkPen((160, 160, 160, 170), width=1))  # the mount
        self._sample_stage.setZValue(-10)  # under everything
        self.addItem(self._sample_stage)
        self.dots_note = ""
        self._dots_live = False  # the shots drawn now (Show dots on and zoomed in to DOTS_ZOOM_UM)
        self._dot_fields: list = []  # (stage box, pattern, params, chip map, CCS centre, vector settings) per field
        self._legend_text = ""
        self._dots_timer = QtCore.QTimer(self)
        self._dots_timer.setSingleShot(True)
        self._dots_timer.setInterval(120)
        self._dots_timer.timeout.connect(self._dots_zoom_changed)
        self.getPlotItem().getViewBox().sigRangeChanged.connect(lambda *_: self._dots_timer.start()
                                                                if self.show_dots else None)
        self.getPlotItem().getViewBox().sigRangeChanged.connect(lambda *_: self._sim_view_changed())
        self._lod_active: list = []
        self._lod_timer = QtCore.QTimer(self)
        self._lod_timer.setSingleShot(True)
        self._lod_timer.setInterval(150)
        self._lod_timer.timeout.connect(self._lod_view_changed)
        self.getPlotItem().getViewBox().sigRangeChanged.connect(
            lambda *_: self._lod_timer.start() if self._lod_active else None)
        self.dose_range = None  # (lowest, highest) dose factor drawn
        self.legend = QtWidgets.QLabel(self)
        self.legend.setStyleSheet("background:rgba(20,20,26,210);color:#ddd;padding:3px")
        self.legend.hide()
        self.colorbar = DoseColorBar(self)
        self._ctx = None  # the last set_schedule arguments (a mode change redraws with them)
        self._labels: list = []
        self._fov_label = pg.TextItem("FoV", color=C_FOV, anchor=(0, 1))
        self.addItem(self._fov_label)
        self._scan_label = pg.TextItem("imaging", color=C_SCAN, anchor=(0, 1))
        self.addItem(self._scan_label)
        self._scan_label.setVisible(False)
        self._boxes: list = []  # (index, x0, y0, x1, y1) for click hit-testing
        self._snap = pg.ScatterPlotItem(symbol="o", size=16, pen=pg.mkPen((255, 255, 0), width=2), brush=None)
        self._snap.setZValue(20)
        self.addItem(self._snap)
        self._pick = None  # pick mode: {"scs": (N, 2), "ccs": (N, 2), "kinds": [...], "to_ccs": fn}
        self.pick_banner = QtWidgets.QLabel(self)
        self.pick_banner.setStyleSheet("background:rgba(60,60,0,220);color:#ffd;padding:4px;font-weight:bold")
        self.pick_banner.hide()
        self.scene().sigMouseClicked.connect(self._clicked)
        self.scene().sigMouseMoved.connect(self._moved)
        self._fitted = False
        self.flipped = (False, False)

    def set_orientation(self, axes: StageAxes, as_sem: bool = True) -> None:
        """*as_sem*: flip the mirrored stage axes so the plot looks like the SEM image (CCS x right,
        y up); the axis numbers stay stage coordinates (they then run right to left / top down)."""
        fx, fy = (bool(as_sem and axes.mirror_x), bool(as_sem and axes.mirror_y))
        if (fx, fy) == self.flipped:
            return
        vb = self.getPlotItem().getViewBox()
        vb.invertX(fx)
        vb.invertY(fy)
        self.flipped = (fx, fy)
        self.setLabel("bottom", "stage X (SCS)" + ("  ← increasing" if fx else ""), "µm")
        self.setLabel("left", "stage Y (SCS)" + ("  ↓ increasing" if fy else ""), "µm")

    # ---------------------------------------------------------------- schedule
    def set_modes(self, color: str | None = None, dots: bool | None = None) -> None:
        """Drawing modes: *color* "plain" / "field" / "dose", the exposure *dots*."""
        if color is not None:
            if color not in ("plain", "field", "dose"):
                raise ValueError("color must be plain, field or dose")
            self.color_mode = color
        if dots is not None:
            self.show_dots = bool(dots)
        if self._ctx is not None:
            self.set_schedule(*self._ctx)

    def _color_items(self, n: int) -> list:
        """(thin, thick) PlotDataItems per colour: the shapes, those of the selected Exposure."""
        while len(self._colored) < n:
            for lst, w in ((self._colored, 1.2), (self._colored_sel, SEL_WIDTH)):
                it = pg.PlotDataItem(pen=pg.mkPen((255, 255, 255), width=w), connect="finite")
                self.addItem(it)
                self._rasterized(it)
                lst.append(it)
        return list(zip(self._colored, self._colored_sel))

    def dots_zoomed_in(self) -> bool:
        """The plot shows at most DOTS_ZOOM_UM × DOTS_ZOOM_UM µm (Show dots draws the shots)."""
        (x0, x1), (y0, y1) = self.getPlotItem().getViewBox().viewRange()
        return abs(x1 - x0) <= DOTS_ZOOM_UM + 1e-9 and abs(y1 - y0) <= DOTS_ZOOM_UM + 1e-9

    def _dots_zoom_changed(self) -> None:
        """The plot moved / zoomed with Show dots on: the dots of the region shown again."""
        if self.show_dots and (self._dots_live or self.dots_zoomed_in()):
            self._update_dots()
            self._show_notes()

    def set_schedule(self, schedule, library, plans, axes: StageAxes, selected: int | None = None,
                     chips: dict | None = None) -> None:
        """*chips*: {chip name: measured ChipTransform} (else nominal)."""
        self._ctx = (schedule, library, plans, axes, selected, chips)
        self._lod_active = []  # the LodOutlines drawn (pan / zoom: drawn again when their detail changes)
        dot_fields = []
        normal, warned, sel, sel_warned, fovs, origins, glob, loc, axes_lines = [], [], [], [], [], [], [], [], []
        by_field, by_dose = [], []  # (field number, shape), (dose factor, shape)
        field0 = []  # (stage centre, half field) of the dummy Global Align fields
        sim_fields = []
        fill_fields = {}
        n_field = 0
        field_at = []  # (stage centre, field size) of each field numbered (Color by Field)
        other = []  # every layer of the GDS, gray: the exposed ones are drawn over them
        unexposed = []  # the layers no Exposure writes (gray while Simulate write plays)
        written = []  # (x0, y0, x1, y1) around each field's shapes written (Zoom to pattern)
        boxes = []
        chip_pts = []
        for c in schedule.chips:
            g = (chips or {}).get(c.name) or c.nominal(axes)
            o, x, y = g.to_scs(np.array([[0.0, 0.0], [1.0, 0.0], [0.0, 1.0]]))
            span = 50.0
            axes_lines.append(np.array([o, o + (x - o) * span]))
            axes_lines.append(np.array([o, o + (y - o) * span]))
            chip_pts.append((c.name, o, g.measured))
        for i, op in enumerate(schedule.operations):
            p = plans[i] if plans is not None and i < len(plans) else None
            if not isinstance(op, Exposure) or p is None or not p.fields or p.chip is None:
                continue
            g = p.chip
            half = p.field_um / 2.0
            binv = np.linalg.inv(p.stage_to_beam) if p.stage_to_beam is not None else axes.matrix
            for m in (op.global_markers if op.global_align else []):
                glob.append(g.to_scs(np.asarray(m, float)))
            for m in (op.local_markers if op.local_align else []):
                loc.append(g.to_scs(np.asarray(m, float)))
            try:
                defs = exposure_fields(op, library)
            except Exception:  # noqa: BLE001 - a warning in the list
                defs = []
            for fp in p.fields:
                tgt = np.asarray(fp.target, float)
                fovs.append(_beam_square(tgt, half, binv, p.beamcal))
                boxes.append((i, tgt[0] - half, tgt[1] - half, tgt[0] + half, tgt[1] + half))
                origins.append(tgt)
                if op.alignment_only or fp.index >= len(defs):
                    if fp.is_global and not op.alignment_only:  # the dummy Field 0
                        field0.append((tgt, half))
                    continue
                try:
                    pat = self._field_pattern(defs[fp.index], op, library, fp.map, p.field_um)
                except Exception:  # noqa: BLE001
                    pat = []
                c = np.asarray(fp.centre_ccs, float)
                ol = self._field_outline(pat, g, c)
                if ol.written_bounds() is not None:
                    written.append(ol.written_bounds())
                is_sel = i == selected
                if self.color_mode == "field":
                    by_field.append((n_field, ol.xy, is_sel))
                elif self.color_mode == "dose":
                    by_dose.extend((d, xy, is_sel) for d, xy in ol.by_dose().items())
                elif is_sel:
                    (sel_warned if fp.warnings else sel).append(ol.xy)
                else:
                    (warned if fp.warnings else normal).append(ol.xy)
                if (i, fp.index) in self._written:  # written (in part): the polygons in the writing order
                    fill_fields[(i, fp.index)] = self._fill_data(op, schedule, pat, self._outline(pat, g, c),
                                                                 n_field, fp.warnings, is_sel)
                n_field += 1
                field_at.append((tgt, p.field_um))
                sim_fields.append(SimField(i, fp.index, pat, g, c, self._params_fn(op, schedule, i),
                                           self._colour_fn(n_field - 1, bool(fp.warnings)),
                                           getattr(defs[fp.index], "name", "") or ""))
                if self.show_dots:
                    params = _exposure_params(op, schedule, beam_current_for(schedule, i)[0], self.output_rate())
                    h = half * 1.5  # (a field rotated on the stage: its corners further out)
                    dot_fields.append(((tgt[0] - h, tgt[1] - h, tgt[0] + h, tgt[1] + h), pat, params, g, c,
                                       getattr(schedule, "vector_settings", None)))
            if op.path and not _all_in_fields(op, library):  # the whole GDS, every layer, also what is in
                # no field (e.g. in the top cell itself) – not when it is just the fields again
                other.append(self._whole_outline(op, library, g))
                unexposed.append(self._whole_outline(op, library, g, exposed=False))
        self._other.setData(*outline_arrays(other))
        self._field_colors = self._field_color_map(field_at)
        self._unexposed = segments(*outline_arrays(unexposed))
        pts = [np.array([[b[0], b[1]], [b[2], b[3]]]) for b in written] + [np.reshape(m, (1, 2)) for m in glob + loc]
        self._pattern_points = np.vstack(pts) if pts else np.zeros((0, 2))
        self._dot_fields = dot_fields
        self._fill_fields = fill_fields
        if self.sim_layer is not None and not _same_fields(sim_fields, self._sim_fields):
            self.simulator.stop()  # the schedule changed under it
            self.simulator.clear()
        self._sim_fields = sim_fields
        self._draw_modes(by_field, by_dose)
        self._update_fill()
        self._patterns.setData(*outline_arrays(normal))
        self._warn.setData(*outline_arrays(warned))
        self._selected.setData(*outline_arrays(sel))
        self._selected_warn.setData(*outline_arrays(sel_warned))
        self._plan_fov.setData(*outline_arrays(fovs))
        self._links.setData(*outline_arrays(axes_lines))
        for it, pts in ((self._origins, origins), (self._global, glob), (self._local, loc)):
            if pts:
                it.setData(pos=np.asarray(pts, float).reshape(-1, 2))
            else:
                it.clear()
        self._draw_chips(chip_pts)
        self._draw_outside()
        for t in self._field0_labels:
            self.removeItem(t)
        self._field0_labels = []
        for tgt, half in field0:
            t = pg.TextItem(FIELD0_NAME, color=C_GLOBAL, anchor=(0, 0))
            t.setPos(tgt[0] - half, tgt[1] + half)
            self.addItem(t)
            self._field0_labels.append(t)
        self._boxes = boxes
        if not self._fitted and boxes:
            self._fitted = True
            self.zoom_all()

    def _outline(self, pat, g, c) -> Outline:
        """The :class:`Outline` of a field's pattern on the stage, kept while the pattern, the chip map
        and the field centre stay (a redraw – a selection, a colour mode – builds nothing again)."""
        memo = self.__dict__.setdefault("_outline_memo", {})
        key = (id(pat), _chip_key(g), tuple(np.round(np.asarray(c, float), 9)))
        hit = memo.get(key)
        if hit is not None and hit[0] is pat:
            return hit[1]
        ol = Outline(pat, g.to_scs, c)
        if len(memo) > 4096:
            memo.clear()
        memo[key] = (pat, ol)
        return ol

    def _whole_outline(self, op, library, g, exposed: bool = True) -> np.ndarray:
        """The whole GDS's outlines on the stage (gray), kept while the file, its top cell, the offset and
        the chip map stay; *exposed* False: only the layers the Exposure does not write."""
        memo = self.__dict__.setdefault("_whole_memo", {})
        layers = None if op.layers is None else tuple(op.layers)
        key = (id(library), getattr(library, "generation", 0), op.path, op.top, tuple(map(float, op.offset)),
               _chip_key(g), True if exposed else layers)
        hit = memo.get(key)
        if isinstance(hit, LodOutline):
            self._lod_active.append(hit)
            return hit.view(self.view_rect()).xy
        if hit is not None:
            return hit
        els = as_shapes(_whole_gds(op, library))
        if not exposed:
            els = Shapes.empty() if layers is None else els.take(~layer_mask(els, layers))
        if len(memo) > 256:
            memo.clear()
        if len(els.xy) > LOD_POINTS:
            lod = memo[key] = LodOutline(els, g.to_scs)
            self._lod_active.append(lod)
            return lod.view(self.view_rect()).xy
        xy = Outline(els, g.to_scs).xy
        memo[key] = xy
        return xy

    def _field_outline(self, pat, g, c):
        """A field's outlines to draw: its :class:`Outline` (:meth:`_outline`), or for a huge pattern
        (more than LOD_POINTS points) its :class:`LodOutline` for the view now."""
        if len(as_shapes(pat).xy) <= LOD_POINTS:
            return self._outline(pat, g, c)
        memo = self.__dict__.setdefault("_lod_memo", {})
        key = (id(pat), _chip_key(g), tuple(np.round(np.asarray(c, float), 9)))
        hit = memo.get(key)
        if hit is None or hit[0] is not pat:
            if len(memo) > 64:
                memo.clear()
            hit = memo[key] = (pat, LodOutline(pat, g.to_scs, c))
        self._lod_active.append(hit[1])
        return hit[1].view(self.view_rect())

    def view_rect(self) -> tuple:
        """The plot's view now (x0, y0, x1, y1), stage µm."""
        (x0, x1), (y0, y1) = self.getPlotItem().getViewBox().viewRange()
        return (float(x0), float(y0), float(x1), float(y1))

    def _lod_view_changed(self) -> None:
        """Panned / zoomed: a huge pattern drawn again when what it shows changes (coverage ↔ shapes in
        view)."""
        if self._ctx is None or not self._lod_active:
            return
        r = self.view_rect()
        if any(lod.key(r) != lod._last[0] for lod in self._lod_active):
            self.set_schedule(*self._ctx)

    def set_selected(self, selected: int | None) -> None:
        """Highlight step *selected*'s fields (nothing planned again: the outlines are kept)."""
        if self._ctx is not None and self._ctx[4] != selected:
            ctx = list(self._ctx)
            ctx[4] = selected
            self.set_schedule(*ctx)

    def _field_color_map(self, field_at) -> np.ndarray:
        """The fields' colours (field_color_indices), kept while their places and sizes stay."""
        key = tuple((round(float(t[0]), 3), round(float(t[1]), 3), float(f)) for t, f in field_at)
        memo = self.__dict__.get("_field_color_memo")
        if memo is not None and memo[0] == key:
            return memo[1]
        idx = field_color_indices([t for t, _ in field_at], [f for _, f in field_at]) if field_at             else np.zeros(0, np.int64)
        self._field_color_memo = (key, idx)
        return idx

    def _field_index(self, n_field: int) -> int:
        """Field *n_field*'s colour: an index into FIELD_COLORS."""
        fc = getattr(self, "_field_colors", None)
        return int(fc[n_field]) if fc is not None and 0 <= n_field < len(fc) else n_field % len(FIELD_COLORS)

    def _colour_fn(self, n_field: int, warned: bool):
        """(element) → its fill colour key in the colour mode now (as a written field is filled)."""
        mode = self.color_mode
        if mode == "dose":
            fn = lambda e: ("dose", float(e.dose_factor))  # noqa: E731
            fn.by_dose = True
            return fn
        key = ("field", n_field) if mode == "field" else ("plain", warned)
        fn = lambda e: key  # noqa: E731
        fn.constant = True
        return fn

    def _params_fn(self, op, schedule, i):
        """() → the exposure parameters of step *i* now (its beam current, the DAQ's rate)."""
        return lambda: _exposure_params(op, schedule, beam_current_for(schedule, i)[0], self.output_rate())

    # ---------------------------------------------------------------- frame buffer
    def _rasterized(self, it) -> None:
        """*it* keeps its data (bounds, tests) but is drawn by the frame buffer, not by itself."""
        it.curve.setFlag(QtWidgets.QGraphicsItem.ItemHasNoContents, True)
        it.sigPlotChanged.connect(lambda *_: self.raster.request())
        it.visibleChanged.connect(self.raster.request)

    def _segs(self, it):
        x = it.xData
        hit = self._seg_memo.get(id(it))
        if hit is not None and hit[0] is x:
            return hit[1]
        sg = segments(x, it.yData)
        self._seg_memo[id(it)] = (x, sg)
        return sg

    def _raster_sources(self) -> list:
        """What the frame buffer draws, bottom to top: the written fills, the GDS outlines, the
        patterns (plain, warned, coloured), the selected step's."""
        out = []
        if not self._fills_hidden:
            out.extend(("fill", pl, (*col[:3], 200)) for col, pl in self._fill_items.items() if len(pl))
        for it in ([self._other, self._patterns, self._warn] + list(self._colored)
                   + [self._selected, self._selected_warn] + list(self._colored_sel)):
            if not it.isVisible() or it.xData is None or not len(it.xData):
                continue
            pen = it.opts["pen"]
            pen = pg.mkPen(pen) if not isinstance(pen, QtGui.QPen) else pen
            sg = self._segs(it)
            if it is self._other and self._sim_hidden:  # Simulate write: what it writes not in gray
                sg = self._unexposed
            if len(sg):
                out.append(("lines", sg, pen.color().getRgb(), max(1.0, pen.widthF())))
        return out

    # ---------------------------------------------------------------- simulate write
    def view_to_pixels(self) -> QtGui.QTransform:
        """Plot µm → the viewport's pixels."""
        vb = self.getPlotItem().getViewBox()
        return vb.childGroup.sceneTransform() * self.viewportTransform()

    def _written_items(self) -> list:
        """The items that draw the shapes to be written (taken off while Simulate write plays)."""
        return ([self._patterns, self._warn, self._selected, self._selected_warn, self._dots]
                + list(self._colored) + list(self._colored_sel))

    def sim_freeze(self) -> None:
        """Simulate write starts: zoomed to the pattern, the shapes to be written taken off, the rest
        drawn once into the frame buffer that covers the plot (and takes the mouse)."""
        self.sim_release()
        self._sim_snapping = True
        try:
            self._sim_hidden = [(it, it.isVisible()) for it in self._written_items()]
            for it, _ in self._sim_hidden:
                it.setVisible(False)
            self._fills_hidden = True
            self.zoom_pattern()
            self.raster.render_now()  # (the grab below: the frame buffer without them, for this view)
            if self.sim_layer is None:
                from .simulate import SimLayer

                self.sim_layer = SimLayer(self)
                self.sim_layer.dismissed.connect(self.simulator.clear)
            self.sim_layer.live = True
            self.sim_layer.snapshot()
            self._sim_frozen = self._sim_view_key()
        finally:
            self._sim_snapping = False

    def _sim_view_key(self) -> tuple:
        """The view range and the viewport's size (the frozen plot: a change of either is one)."""
        (x0, x1), (y0, y1) = self.getPlotItem().getViewBox().viewRange()
        vp = self.viewport().size()
        return (round(x0, 9), round(x1, 9), round(y0, 9), round(y1, 9), vp.width(), vp.height())

    def sim_release(self) -> None:
        """The frame buffer gone: the plot drawn again as usual, the mouse back."""
        if self.sim_layer is not None:
            self.sim_layer.hide()
            self.sim_layer.deleteLater()
            self.sim_layer = None
        for it, vis in self._sim_hidden:
            it.setVisible(vis)
        self._sim_hidden = []
        if self._fills_hidden:
            self._fills_hidden = False
            self.raster.request()

    def _sim_view_changed(self) -> None:
        """The plot resized or its range changed under the frame buffer: playing – a new buffer, what
        is written painted again; finished – the plot back."""
        if self.sim_layer is None or self._sim_snapping:
            return
        if self._sim_view_key() == getattr(self, "_sim_frozen", None):
            return  # (the freeze's own zoom, signalled late: nothing moved)
        if not self.simulator.running:
            self.simulator.clear()
            return
        self._sim_snapping = True
        try:
            self.raster.render_now()
            self.sim_layer.snapshot()
            self._sim_frozen = self._sim_view_key()
            self.simulator.repaint_written()
        finally:
            self._sim_snapping = False

    def simulate(self, on: bool = True) -> None:
        """Start (from the first field, the old trail cleared) or stop Simulate write."""
        if on:
            self.simulator.start(self._sim_fields)
        else:
            self.simulator.stop()

    @property
    def sim_fields(self) -> list:
        """The fields Simulate write plays, in the run's order."""
        return list(self._sim_fields)

    def _field_pattern(self, fdef, op, library, fmap, field_um):
        """:func:`field_pattern`, the same object again while its spec, the field map and the field
        size stay (the library hands out a new pattern each call: its shots would be compiled again
        at every redraw)."""
        memo = self.__dict__.setdefault("_pattern_memo", {})
        spec = fdef.spec(op)
        m = None
        if fdef.clip and field_um and fmap is not None:
            m = (tuple(np.asarray(fmap.linear, float).ravel()), tuple(np.asarray(fmap.shift, float).ravel()),
                 id(fmap.beamcal), float(field_um))
        key = (id(library), getattr(library, "generation", 0), repr(spec), bool(fdef.clip and field_um), m)
        hit = memo.get(key)
        if hit is not None and hit[0] is library:
            return hit[1]
        pat = field_pattern(fdef, op, library, fmap, field_um)
        if len(memo) > 4096:
            memo.clear()
        memo[key] = (library, pat)
        return pat

    # ---------------------------------------------------------------- written fill
    def _fill_data(self, op, schedule, pat, outline, n_field, warned, is_sel):
        """One field's elements in the writing order (indices into *pat* / *outline*), the cumulative
        share of its beam time, the colour key (plain / field number; ("dose", None): each its own dose
        factor) and *outline*."""
        step = op.step_nm * 1e-3
        sh = as_shapes(pat)
        try:
            order = _exposure_params(op, schedule).order_index(sh)
        except Exception:  # noqa: BLE001
            order = np.arange(len(sh))
        w = exposure_point_weights(sh, step)[order]
        key = (("field", n_field) if self.color_mode == "field" else ("dose", None) if self.color_mode == "dose"
               else ("plain", bool(warned)))
        cum = np.cumsum(w) if len(w) else np.zeros(0)
        if len(cum) and cum[-1] > 0:
            cum = cum / cum[-1]
        return order, cum, key, outline

    @staticmethod
    def _written_polygons(data, frac) -> np.ndarray:
        """The polygons (indices into the outline) of fill *data* written at *frac*, in the writing order."""
        order, cum, _, ol = data
        n = len(order) if frac >= 1.0 else int(np.searchsorted(cum, frac, side="right"))
        ks = order[:n]
        return ks[ol.polygon[ks]]

    def set_written(self, step: int, field: int, fraction: float) -> None:
        """Field *field* of Exposure *step* is written up to *fraction* (0 … 1; None: forget it): its
        polygons are drawn filled in the writing order (redrawn at most ~5 × / s)."""
        key = (int(step), int(field))
        if fraction is None:
            self._written.pop(key, None)
        else:
            self._written[key] = max(0.0, min(1.0, float(fraction)))
        if key not in self._fill_fields and fraction is not None and self._ctx is not None:
            self.set_schedule(*self._ctx)  # its polygons are needed now
            return
        if not self._fill_timer.isActive():
            self._fill_timer.start()

    def set_outside(self, step: int, field: int, points) -> None:
        """Red dots on the vertices *points* (CCS µm, (N, 2)) of field *field* of Exposure *step* that are
        outside the field of view (None: no more); at most :data:`MAX_OUTSIDE` of them are drawn."""
        key = (int(step), int(field))
        if points is None or not len(points):
            self._outside.pop(key, None)
        else:
            p = np.asarray(points, float).reshape(-1, 2)
            self._outside[key] = p[::-(-len(p) // MAX_OUTSIDE)]
        self._draw_outside()

    def clear_outside(self) -> None:
        self._outside.clear()
        self._draw_outside()

    def _draw_outside(self) -> None:
        """The dots, where each Exposure's chip is now."""
        out = []
        plans = (self._ctx[2] if self._ctx is not None else None) or []
        for (step, _), p in self._outside.items():
            g = getattr(plans[step], "chip", None) if 0 <= step < len(plans) else None
            if g is not None:
                out.append(g.to_scs(p))
        if out:
            self._outside_dots.setData(pos=np.vstack(out))
        else:
            self._outside_dots.clear()

    def clear_written(self) -> None:
        self._written.clear()
        self._fill_fields = {}
        self._update_fill()

    @property
    def written(self) -> dict:
        return dict(self._written)

    def _fill_color(self, key) -> tuple:
        kind, v = key
        if kind == "field":
            return FIELD_COLORS[self._field_index(v)]
        if kind == "dose":
            if v <= 0:
                return C_DOSE_ZERO
            lo, hi = self.dose_range or (v, v)
            t = 0.5 if hi - lo <= 1e-12 else (v - lo) / (hi - lo)
            b = min(DOSE_BINS - 1, int(t * DOSE_BINS))
            return _dose_color(b / (DOSE_BINS - 1))
        return C_WARN if v else C_PATTERN

    def _update_fill(self) -> None:
        """The written fills (per colour, the polygons written so far) for the frame buffer."""
        groups: dict = {}
        for key, frac in self._written.items():
            data = self._fill_fields.get(key)
            if data is None or frac <= 0:
                continue
            ks = self._written_polygons(data, frac)
            if not len(ks):
                continue
            ck, ol = data[2], data[3]
            if ck[0] == "dose":
                d = ol.doses[ks]
                for v in np.unique(d):
                    groups.setdefault(self._fill_color(("dose", float(v))), []).append(ol.rings(ks[d == v]))
            else:
                groups.setdefault(self._fill_color(ck), []).append(ol.rings(ks))
        self._fill_items = {col: Polys(np.concatenate([q for q, _ in ps]), np.concatenate([c for _, c in ps]))
                            for col, ps in groups.items()}
        self.raster.request()

    def written_shapes(self, step: int, field: int, fraction: float, n: int) -> int:
        """How many of the *n* shapes (dose > 0) of field *field* of Exposure *step* are written at *fraction*
        of its beam time – in the writing order when its fill is known (else *n* × *fraction*)."""
        data = self._fill_fields.get((int(step), int(field)))
        f = max(0.0, min(1.0, float(fraction)))
        if data is None:
            return int(round(n * f))
        order, cum, _, ol = data
        k = len(order) if f >= 1.0 else int(np.searchsorted(cum, f, side="right"))
        return min(n, int(np.count_nonzero(ol.doses[order[:k]] > 0)))

    def filled_count(self) -> int:
        """How many polygons are drawn filled now."""
        n = 0
        for key, frac in self._written.items():
            data = self._fill_fields.get(key)
            if data is None or frac <= 0:
                continue
            n += len(self._written_polygons(data, frac))
        return n

    def _field_shots(self, pat, params, window) -> np.ndarray:
        """The shots of one field's pattern inside *window* (x0, y0, x1, y1, field µm): the points of
        the compiled job there that get beam time (zero-dose shapes are not written) – worked out for
        the window only (:func:`~easyebl.litho.writer.shot_points`)."""
        memo = self.__dict__.setdefault("_bounds_memo", {})
        hit = memo.get(id(pat))
        if hit is None or hit[0] is not pat:  # the library hands out the same pattern while it is cached
            if len(memo) > 256:
                memo.clear()
            sh = as_shapes(pat)
            hit = memo[id(pat)] = (pat, sh, element_bounds(sh))
        try:
            return shot_points(hit[1], params, window, hit[2])
        except Exception:  # noqa: BLE001
            return np.zeros((0, 2))

    def _draw_modes(self, by_field, by_dose) -> None:
        items = self._color_items(max(len(FIELD_COLORS), DOSE_BINS + 1))
        groups: list = [([], []) for _ in items]  # (others, selected) per colour
        colors: list = [None] * len(items)
        legend = ""
        self.dose_range = None
        if self.color_mode == "field":
            for k, s_, is_sel in by_field:
                groups[self._field_index(k)][is_sel].append(s_)
            colors[:len(FIELD_COLORS)] = FIELD_COLORS
        bar = None
        if self.color_mode == "dose" and by_dose:
            pos = [d for d, _, _ in by_dose if d > 0]
            lo, hi = (min(pos), max(pos)) if pos else (0.0, 0.0)
            self.dose_range = (lo, hi)
            span = hi - lo
            for d, s_, is_sel in by_dose:
                if d <= 0:
                    b = DOSE_BINS  # dose 0: not written, gray
                else:
                    b = DOSE_BINS // 2 if span <= 1e-12 else min(DOSE_BINS - 1, int((d - lo) / span * DOSE_BINS))
                groups[b][is_sel].append(s_)
            for b in range(DOSE_BINS):
                colors[b] = _dose_color(b / (DOSE_BINS - 1))
            colors[DOSE_BINS] = C_DOSE_ZERO
            bar = (lo, hi, len(pos) < len(by_dose))
        for (it, it_sel), (grp, grp_sel), col in zip(items, groups, colors):
            if col is not None:
                it.setPen(pg.mkPen(col, width=1.2))
                it_sel.setPen(pg.mkPen(col, width=SEL_WIDTH))
            it.setData(*outline_arrays(grp))
            it_sel.setData(*outline_arrays(grp_sel))
        self._update_dots()
        self._legend_text = legend
        self._show_notes()
        if bar is not None:
            self.colorbar.set_range(*bar)
            self._place_colorbar()
            self.colorbar.show()
        else:
            self.colorbar.hide()

    def _shots_in(self, x0, x1, y0, y1) -> np.ndarray:
        """The shots (SCS µm) of every field inside the stage rectangle: each field's window the
        rectangle's corners in its coordinates (a chip may be rotated), its shots back on the stage."""
        corners = np.array([[x0, y0], [x1, y0], [x1, y1], [x0, y1]])
        parts = []
        for (bx0, by0, bx1, by1), pat, params, g, c, _ in self._dot_fields:
            if bx1 < x0 or bx0 > x1 or by1 < y0 or by0 > y1:
                continue
            f = np.asarray(g.to_ccs(corners), float) - c
            w = (f[:, 0].min(), f[:, 1].min(), f[:, 0].max(), f[:, 1].max())
            pts = self._field_shots(pat, params, w)
            if len(pts):
                parts.append(np.asarray(g.to_scs(pts + c), float).reshape(-1, 2))
        a = np.vstack(parts) if parts else np.zeros((0, 2))
        return a[(a[:, 0] >= x0) & (a[:, 0] <= x1) & (a[:, 1] >= y0) & (a[:, 1] <= y1)]

    def _update_dots(self) -> None:
        """Show dots: the shots of the region shown (filled circles SHOT_DIAMETER_UM wide) – only
        zoomed in to DOTS_ZOOM_UM; worked out for that region alone each time it changes (nothing
        of the rest kept; every n-th above MAX_DOTS)."""
        self.dots_note = ""
        self._dots_live = self.show_dots and self.dots_zoomed_in()
        if self.show_dots and not self._dots_live:
            self.dots_note = f"Show dots: zoom in to {DOTS_ZOOM_UM:g} × {DOTS_ZOOM_UM:g} µm or less to see the shots"
        if not self._dots_live:
            self._dots.setData([], [])
            return
        (x0, x1), (y0, y1) = self.getPlotItem().getViewBox().viewRange()
        a = self._shots_in(min(x0, x1), max(x0, x1), min(y0, y1), max(y0, y1))
        if not len(a):
            self.dots_note = "no shots in the region shown"
            self._dots.setData([], [])
            return
        if len(a) > MAX_DOTS:
            k = int(np.ceil(len(a) / MAX_DOTS))
            self.dots_note = f"{len(a):,} shots shown: every {k}th drawn"
            a = a[::k]
        else:
            self.dots_note = f"{len(a):,} shots shown"
        self._dots.setData(a[:, 0], a[:, 1])

    def _show_notes(self) -> None:
        notes = [x for x in (self._legend_text, self.dots_note) if x]
        if notes:
            self.legend.setText("<br>".join(notes))
            self.legend.adjustSize()
            self.legend.move(self.width() - self.legend.width() - 12, 8)
            self.legend.show()
        else:
            self.legend.hide()
        if self.colorbar.isVisible():
            self._place_colorbar()

    def _place_colorbar(self) -> None:
        """The colour bar on the right edge, under the notes (or at the top)."""
        y = 8 + (self.legend.height() + 6 if self.legend.isVisible() else 0)
        self.colorbar.move(self.width() - self.colorbar.width() - 12, y)

    def zoom_pattern(self) -> None:
        """Zoom to what is written – every field's shapes with a dose (not the rest of the GDS) – and
        the alignment markers; nothing of that: Zoom to all."""
        pts = getattr(self, "_pattern_points", np.zeros((0, 2)))
        if not len(pts):
            self.zoom_all()
            return
        lo, hi = pts.min(axis=0), pts.max(axis=0)
        c, span = (lo + hi) / 2.0, np.maximum(hi - lo, 1.0)  # (one marker alone: 1 µm around it)
        self.getPlotItem().getViewBox().setRange(xRange=(c[0] - span[0] / 2, c[0] + span[0] / 2),
                                                 yRange=(c[1] - span[1] / 2, c[1] + span[1] / 2))

    def resizeEvent(self, ev):  # noqa: N802
        super().resizeEvent(ev)
        if getattr(self, "sim_layer", None) is not None:
            QtCore.QTimer.singleShot(0, self._sim_view_changed)  # (after the plot has its new layout)
        legend = getattr(self, "legend", None)  # (a resize during construction)
        if legend is not None and legend.isVisible():
            self.legend.move(self.width() - self.legend.width() - 12, 8)
        if getattr(self, "colorbar", None) is not None:
            self._place_colorbar()

    def _draw_chips(self, chips) -> None:
        for t in self._chip_labels:
            self.removeItem(t)
        self._chip_labels = []
        pts = []
        for name, o, measured in chips:
            pts.append(o)
            t = pg.TextItem(f"{name} (CCS{' aligned' if measured else ''})", color=C_SELECTED, anchor=(0, 0))
            t.setPos(*o)
            self.addItem(t)
            self._chip_labels.append(t)
        if pts:
            self._chips.setData(pos=np.asarray(pts, float).reshape(-1, 2))
        else:
            self._chips.clear()

    # ---------------------------------------------------------------- live state
    @staticmethod
    def _inferred_style(item, label, color, text: str, inferred: bool) -> None:
        """Solid, or dashed with "(inferred)" – the rotation from the field calibration of another
        magnification (the closest) or none."""
        item.setPen(pg.mkPen(color, width=2, style=QtCore.Qt.DashLine if inferred else QtCore.Qt.SolidLine))
        label.setText(f"{text} (inferred)" if inferred else text)

    def set_fov(self, stage, field_um: float, binv=None, inferred: bool = False, beamcal=None) -> None:
        """The deflection field at the stage, green: solid with a field calibration at this
        magnification, else dashed and "FoV (inferred)".  *beamcal*: the beam calibration in force (None: none)."""
        if stage is None:
            self._fov.setData([], [])
            self._fov_label.setVisible(False)
            return
        self._inferred_style(self._fov, self._fov_label, C_FOV, "FoV", inferred)
        sq = _beam_square(stage, field_um / 2.0, binv, beamcal)
        self._fov.setData(sq[:, 0], sq[:, 1])
        self._fov_label.setVisible(True)
        self._fov_label.setPos(sq[3, 0], sq[3, 1])

    def set_scan(self, stage, area, field_um: float, binv=None, inferred: bool = False, beamcal=None) -> bool:
        """The SEM imaging scan (*area*: centre XCS, width, height, rotation; see
        ``LithoHardware.scan_area``) on the stage, red – only when it is a part of the field (reduced
        or shifted); True when drawn.  *inferred*: dashed, as the FoV; *beamcal*: the beam calibration in force."""
        self._inferred_style(self._scan, self._scan_label, C_SCAN, "imaging", inferred)
        part = False
        if stage is not None and area is not None:
            (cx, cy), w, h, rot = area
            tol = 1e-3 * max(field_um, 1e-9)
            part = w < field_um - tol or h < field_um - tol or abs(cx) > tol or abs(cy) > tol
        if not part:
            self._scan.setData([], [])
            self._scan_label.setVisible(False)
            return False
        c, s_ = math.cos(rot), math.sin(rot)
        rect = np.array([[-w / 2, -h / 2], [w / 2, -h / 2], [w / 2, h / 2], [-w / 2, h / 2], [-w / 2, -h / 2]])
        xcs = rect @ np.array([[c, -s_], [s_, c]]).T + (cx, cy)
        pts = _beam_to_stage(xcs, stage, binv, beamcal)
        self._scan.setData(pts[:, 0], pts[:, 1])
        self._scan_label.setVisible(True)
        self._scan_label.setPos(pts[3, 0], pts[3, 1])
        return True

    def set_stage_positions(self, positions) -> None:
        for t in self._labels:
            self.removeItem(t)
        self._labels = []
        pts = []
        for p in positions:
            pts.append((p.x, p.y))
            t = pg.TextItem(p.name, color=C_POS, anchor=(0, 1))
            t.setPos(p.x, p.y)
            self.addItem(t)
            self._labels.append(t)
        if pts:
            self._positions.setData(pos=np.asarray(pts, float))
        else:
            self._positions.clear()

    def set_stage(self, pos) -> None:
        if pos is None:
            self._stage.clear()
        else:
            self._stage.setData(pos=[np.asarray(pos, float)])

    def set_sample_stage(self, centre=None, diameter_um: float | None = None) -> None:
        """The sample stage (mount) as a thin grey circle at *centre* (stage µm) – display only (None:
        hidden).  Not part of Zoom to all."""
        if centre is None or not diameter_um:
            self._sample_stage.clear()
            return
        t = np.linspace(0.0, 2.0 * np.pi, 361)
        r = diameter_um / 2.0
        self._sample_stage.setData(centre[0] + r * np.cos(t), centre[1] + r * np.sin(t))

    def zoom_all(self) -> None:
        items = [i for i in (self._plan_fov, self._patterns, self._warn, self._selected, self._selected_warn, self._fov, self._positions,
                             self._global, self._local, self._stage, self._chips)
                 if i.boundingRect().isValid() and not i.boundingRect().isNull()]
        self.getPlotItem().getViewBox().autoRange(items=items or None)

    # ---------------------------------------------------------------- clicks
    # ---------------------------------------------------------------- marker picking
    @property
    def picking(self) -> bool:
        return self._pick is not None

    def start_pick(self, scs, ccs, kinds, to_ccs, text: str, free: bool = False) -> None:
        """Pick mode: a click near one of the targets *scs* (SCS, N × 2; their CCS *ccs*) emits
        ``markerPicked`` with its CCS; Shift-click (*free*: any click away from a target) the clicked
        point itself (``to_ccs``: SCS → CCS); Esc / right click ``pickCancelled``.  *text* is shown in
        a banner."""
        self._pick = {"scs": np.asarray(scs, float).reshape(-1, 2), "ccs": np.asarray(ccs, float).reshape(-1, 2),
                      "kinds": list(kinds), "to_ccs": to_ccs, "free": bool(free)}
        self.set_pick_text(text)
        self.setCursor(QtCore.Qt.CrossCursor)
        self.setFocus()

    def set_pick_text(self, text: str) -> None:
        self.pick_banner.setText(text + "  ·  Shift-click: the point itself · Esc: done / cancel")
        self.pick_banner.adjustSize()
        self.pick_banner.move(8, 8)
        self.pick_banner.show()
        self.pick_banner.raise_()

    def stop_pick(self) -> None:
        self._pick = None
        self._snap.clear()
        self.pick_banner.hide()
        self.unsetCursor()

    def nearest_target(self, x: float, y: float, radius_px: float = SNAP_PX):
        """The index of the pick target nearest (x, y) SCS within *radius_px* screen pixels (None: none)."""
        if self._pick is None or not len(self._pick["scs"]):
            return None
        px, py = self.getPlotItem().getViewBox().viewPixelSize()
        d = (self._pick["scs"] - (x, y)) / (max(px, 1e-12), max(py, 1e-12))
        r = np.hypot(d[:, 0], d[:, 1])
        k = int(np.argmin(r))
        return k if r[k] <= radius_px else None

    def _moved(self, pos) -> None:
        if self._pick is None:
            return
        vb = self.getPlotItem().getViewBox()
        p = vb.mapSceneToView(pos)
        k = self.nearest_target(p.x(), p.y())
        if k is None:
            self._snap.clear()
        else:
            self._snap.setData(pos=[self._pick["scs"][k]])

    def pick_at(self, x: float, y: float, free: bool = False) -> bool:
        """A pick-mode click at SCS (x, y): the nearest target (or, *free*, the point itself) → ``markerPicked``."""
        if self._pick is None:
            return False
        if free:
            c = np.asarray(self._pick["to_ccs"]((x, y)), float)
        else:
            k = self.nearest_target(x, y)
            if k is None and not self._pick.get("free"):
                return False
            c = self._pick["ccs"][k] if k is not None else np.asarray(self._pick["to_ccs"]((x, y)), float)
        self.markerPicked.emit(float(c[0]), float(c[1]))
        return True

    def keyPressEvent(self, ev):  # noqa: N802
        if self._pick is not None and ev.key() == QtCore.Qt.Key_Escape:
            self.pickCancelled.emit()
            ev.accept()
            return
        super().keyPressEvent(ev)

    def _clicked(self, ev) -> None:
        vb = self.getPlotItem().getViewBox()
        if not vb.sceneBoundingRect().contains(ev.scenePos()):
            return
        p = vb.mapSceneToView(ev.scenePos())
        x, y = p.x(), p.y()
        if self._pick is not None:
            ev.accept()
            if ev.button() == QtCore.Qt.RightButton:
                self.pickCancelled.emit()
            elif ev.button() == QtCore.Qt.LeftButton:
                self.pick_at(x, y, free=bool(ev.modifiers() & QtCore.Qt.ShiftModifier))
            return
        if ev.button() == QtCore.Qt.RightButton:
            ev.accept()
            self.contextRequested.emit(x, y, ev.screenPos().toPoint())
            return
        if ev.button() != QtCore.Qt.LeftButton:
            return
        hits = [(i, (x - (x0 + x1) / 2) ** 2 + (y - (y0 + y1) / 2) ** 2) for i, x0, y0, x1, y1 in self._boxes
                if x0 <= x <= x1 and y0 <= y <= y1]
        if hits:
            self.stepClicked.emit(min(hits, key=lambda h: h[1])[0])
