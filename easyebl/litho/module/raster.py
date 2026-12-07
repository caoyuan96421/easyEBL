"""The plot's frame buffer: the large, static drawing (the GDS outlines, the coloured patterns, the
written fills) drawn into one image of the view by numpy on a pool of threads, instead of Qt painting
every outline on every repaint.

Qt's own painting from Python runs on one core only (PySide6 keeps the interpreter lock while it
paints), numpy releases it: the work is split into chunks of segments / polygons, each a thread.
Outlines: every segment clipped to the image, sampled at ≤ 1 px and set (1 px wide, wider pens as a
square of pixels); fills: the scan-line fill of :func:`~easyebl.litho.fill.raster_spans_arrays` with a
pixel as the step.  Not antialiased (as the plot's lines).

:class:`RasterLayer` – the item in the plot showing the image: while the view pans / zooms the last
image moved / scaled at once (a blit), the sharp one drawn in the background and swapped in.
"""
from __future__ import annotations

import concurrent.futures
import math
import os
import threading

import numpy as np
from PySide6 import QtCore, QtGui, QtWidgets

from ..fill import raster_spans_arrays

__all__ = ["Segs", "Polys", "segments", "rasterize", "RasterLayer", "threads"]

#: chunks of about this many segments / polygon vertices, one per task
CHUNK = 60_000
#: a new image at most this long after the view or the drawing changed (ms)
DELAY_MS = 15

_pool: concurrent.futures.ThreadPoolExecutor | None = None
_pool_lock = threading.Lock()


def threads() -> int:
    """Threads drawing side by side: the logical CPUs (at most 16)."""
    return max(1, min(16, os.cpu_count() or 1))


def _get_pool() -> concurrent.futures.ThreadPoolExecutor:
    global _pool
    with _pool_lock:
        if _pool is None:
            _pool = concurrent.futures.ThreadPoolExecutor(threads(), thread_name_prefix="raster")
        return _pool


class Segs:
    """Segments for :func:`rasterize`: *seg* (S, 4) x0, y0, x1, y1 sorted by place (cells of a coarse
    grid), cut into chunks of :data:`CHUNK` with each chunk's bounding box (*box* (C, 4)): a view showing
    a part draws only the chunks there."""

    def __init__(self, seg: np.ndarray, end: np.ndarray | None = None):
        seg = np.asarray(seg, float).reshape(-1, 4)
        end = np.ones(len(seg), bool) if end is None else np.asarray(end, bool)
        if len(seg) > CHUNK:
            o = _place_order(0.5 * (seg[:, 0] + seg[:, 2]), 0.5 * (seg[:, 1] + seg[:, 3]))
            seg, end = seg[o], end[o]
        self.seg = seg
        self.end = end  # the last segment of its polyline: its end point drawn too
        self.parts = _chunks(len(seg), CHUNK)
        self.box = np.array([[seg[a:b, 0::2].min(), seg[a:b, 1::2].min(), seg[a:b, 0::2].max(), seg[a:b, 1::2].max()]
                             for a, b in self.parts]) if len(seg) else np.zeros((0, 4))

    def __len__(self) -> int:
        return len(self.seg)


class Polys:
    """Polygons for :func:`rasterize` (filled): *pts* every polygon's vertices in turn, *nv* how many
    each – sorted by place and cut into chunks with their bounding boxes, as :class:`Segs`."""

    def __init__(self, pts: np.ndarray, nv: np.ndarray):
        pts, nv = np.asarray(pts, float).reshape(-1, 2), np.asarray(nv, np.int64)
        ends = np.cumsum(nv)
        starts = ends - nv
        if len(nv) > 1 and len(pts) > CHUNK:
            c = np.add.reduceat(pts, starts, axis=0) / nv[:, None]
            o = _place_order(c[:, 0], c[:, 1])
            nv = nv[o]
            idx = np.repeat(starts[o], nv) + (np.arange(int(nv.sum())) - np.repeat(np.cumsum(nv) - nv, nv))
            pts = pts[idx]
            ends = np.cumsum(nv)
            starts = ends - nv
        self.pts, self.nv = pts, nv
        per = max(1, CHUNK // max(1, int(np.mean(nv)) if len(nv) else 1))
        self.parts = []
        box = []
        for a, b in _chunks(len(nv), per):
            p0, p1 = starts[a], ends[b - 1]
            self.parts.append((a, b, p0, p1))
            q = pts[p0:p1]
            box.append([q[:, 0].min(), q[:, 1].min(), q[:, 0].max(), q[:, 1].max()])
        self.box = np.array(box) if box else np.zeros((0, 4))

    def __len__(self) -> int:
        return len(self.nv)


def _place_order(x: np.ndarray, y: np.ndarray, cells: int = 256) -> np.ndarray:
    """An order of the points (x, y) by the cell of a cells × cells grid over them (row by row)."""
    x0, x1, y0, y1 = np.nanmin(x), np.nanmax(x), np.nanmin(y), np.nanmax(y)
    cx = np.clip(((x - x0) / max(x1 - x0, 1e-12) * cells).astype(np.int64), 0, cells - 1)
    cy = np.clip(((y - y0) / max(y1 - y0, 1e-12) * cells).astype(np.int64), 0, cells - 1)
    return np.argsort(cy * cells + cx, kind="stable")


def segments(x, y) -> Segs:
    """The segments of NaN-separated polylines *x*, *y* (a zero-length one: a point)."""
    if x is None or len(x) < 2:
        return Segs(np.zeros((0, 4)))
    a = np.column_stack([np.asarray(x, float), np.asarray(y, float)])
    ok = np.isfinite(a).all(axis=1)
    keep = ok[:-1] & ok[1:]
    last = keep & ~np.r_[keep[1:], False]  # no segment after it
    first = np.maximum.accumulate(np.where(ok & ~np.r_[False, ok[:-1]], np.arange(len(a)), 0))  # its run's start
    li = np.flatnonzero(last)
    last[li[(a[li + 1] == a[first[li]]).all(axis=1)]] = False  # a closed ring: its end is its start
    return Segs(np.hstack([a[:-1][keep], a[1:][keep]]), last[keep])


def rgba32(color, alpha: int = 255) -> np.uint32:
    """The premultiplied ARGB32 pixel of *color* (r, g, b[, a]) at *alpha* (when *color* has none)."""
    r, g, b = (int(c) for c in color[:3])
    a = int(color[3]) if len(color) > 3 else int(alpha)
    f = a / 255.0
    return np.uint32((a << 24) | (int(round(r * f)) << 16) | (int(round(g * f)) << 8) | int(round(b * f)))


def _kernel(width_px: float) -> list:
    """Pixel offsets drawing a pen *width_px* wide: one pixel up to 1.5, else a square."""
    k = int(round(width_px))
    if k <= 1:
        return [(0, 0)]
    lo = -(k // 2)
    return [(dx, dy) for dx in range(lo, lo + k) for dy in range(lo, lo + k)]


def _lines_chunk(img: np.ndarray, seg: np.ndarray, m: tuple, value, kernel: list, end=None) -> None:
    """Draw segments *seg* (data units) mapped by *m* (m11, m12, m21, m22, dx, dy: x' = m11 x + m21 y + dx,
    y' = m12 x + m22 y + dy) into *img* (H, W) uint32 as *value*: each sampled at about one point per
    pixel (its end: the next one's start – drawn where *end*)."""
    h, w = img.shape
    m11, m12, m21, m22, tx, ty = m
    x0 = seg[:, 0] * m11 + seg[:, 1] * m21 + tx
    y0 = seg[:, 0] * m12 + seg[:, 1] * m22 + ty
    x1 = seg[:, 2] * m11 + seg[:, 3] * m21 + tx
    y1 = seg[:, 2] * m12 + seg[:, 3] * m22 + ty
    pad = 2.0
    lo_x, hi_x, lo_y, hi_y = -pad, w - 1 + pad, -pad, h - 1 + pad
    ax, bx = np.minimum(x0, x1), np.maximum(x0, x1)
    ay, by = np.minimum(y0, y1), np.maximum(y0, y1)
    near = (bx >= lo_x) & (ax <= hi_x) & (by >= lo_y) & (ay <= hi_y)
    inside = (ax >= lo_x) & (bx <= hi_x) & (ay >= lo_y) & (by <= hi_y)
    cross = near & ~inside
    end = np.ones(len(seg), bool) if end is None else end
    parts = [(x0[inside], y0[inside], x1[inside], y1[inside], end[inside])] if inside.any() else []
    if cross.any():  # Liang–Barsky on those crossing the edge
        cx0, cy0, cx1, cy1, ce = x0[cross], y0[cross], x1[cross], y1[cross], end[cross]
        dx, dy = cx1 - cx0, cy1 - cy0
        t0, t1 = np.zeros(len(cx0)), np.ones(len(cx0))
        ok = np.ones(len(cx0), bool)
        with np.errstate(divide="ignore", invalid="ignore"):
            for p, q in ((-dx, cx0 - lo_x), (dx, hi_x - cx0), (-dy, cy0 - lo_y), (dy, hi_y - cy0)):
                r = q / p
                t0 = np.where(p < 0, np.maximum(t0, r), t0)
                t1 = np.where(p > 0, np.minimum(t1, r), t1)
                ok &= ~((p == 0) & (q < 0))
        ok &= t0 <= t1
        cx0, cy0, dx, dy, t0, t1 = cx0[ok], cy0[ok], dx[ok], dy[ok], t0[ok], t1[ok]
        parts.append((cx0 + t0 * dx, cy0 + t0 * dy, cx0 + t1 * dx, cy0 + t1 * dy, ce[ok] | (t1 < 1.0)))
    if not parts:
        return
    sx0, sy0, sx1, sy1, se = (np.concatenate(v) for v in zip(*parts))
    if not len(sx0):
        return
    sx0, sy0, sx1, sy1 = (v.astype(np.float32) for v in (sx0, sy0, sx1, sy1))
    dx, dy = sx1 - sx0, sy1 - sy0
    n = np.maximum(np.ceil(np.maximum(np.abs(dx), np.abs(dy))), 1.0).astype(np.int32)
    ns = n + se.astype(np.int32)  # (k = n: the end point)
    tot = int(ns.sum(dtype=np.int64))
    k = np.arange(tot, dtype=np.int32) - np.repeat((np.cumsum(ns) - ns).astype(np.int32), ns)
    k = k.astype(np.float32)
    ix = (np.repeat(sx0 + 0.5, ns) + k * np.repeat(dx / n, ns)).astype(np.int32)
    iy = (np.repeat(sy0 + 0.5, ns) + k * np.repeat(dy / n, ns)).astype(np.int32)
    flat = img.reshape(-1)
    for ox, oy in kernel:
        jx, jy = (ix + ox, iy + oy) if (ox or oy) else (ix, iy)
        inside = (jx >= 0) & (jx < w) & (jy >= 0) & (jy < h)
        flat[(jy[inside] * w + jx[inside])] = value


def _fill_chunk(w: int, h: int, pts: np.ndarray, nv: np.ndarray, m: tuple) -> tuple:
    """The scan-line runs of polygons (*pts* their vertices in turn, *nv* how many each) mapped by *m*
    into a w × h image: (where each starts, where each ends + 1) as indices of an (h, w + 1) grid."""
    m11, m12, m21, m22, tx, ty = m
    q = np.column_stack([pts[:, 0] * m11 + pts[:, 1] * m21 + tx, pts[:, 0] * m12 + pts[:, 1] * m22 + ty])
    st = np.cumsum(nv) - nv
    lo, hi = np.minimum.reduceat(q, st, axis=0), np.maximum.reduceat(q, st, axis=0)
    near = (hi[:, 0] >= 0) & (lo[:, 0] <= w) & (hi[:, 1] >= 0) & (lo[:, 1] <= h)
    tiny = near & (hi[:, 0] - lo[:, 0] < 2.0) & (hi[:, 1] - lo[:, 1] < 2.0)  # a pixel or two: its middle
    big = near & ~tiny
    a_s, b_s = [], []
    if tiny.any():
        c = 0.5 * (lo[tiny] + hi[tiny])
        ix, iy = c[:, 0].astype(np.int64), c[:, 1].astype(np.int64)
        ok = (ix >= 0) & (ix < w) & (iy >= 0) & (iy < h)
        f = iy[ok] * (w + 1) + ix[ok]
        a_s.append(f)
        b_s.append(f + 1)
    if big.any():
        if not big.all():
            nb = nv[big]
            idx = np.repeat(st[big], nb) + (np.arange(int(nb.sum())) - np.repeat(np.cumsum(nb) - nb, nb))
            q, nv = q[idx], nb
        sp = raster_spans_arrays(q, nv, 1.0, (0.0, 0.0), "x", window=(0.0, 0.0, float(w), float(h)))
        if len(sp):
            i0 = np.clip(sp.i0, 0, w - 1)
            i1 = np.clip(sp.i0 + sp.n - 1, 0, w - 1)
            keep = (sp.j >= 0) & (sp.j < h) & (i1 >= i0)
            row = sp.j[keep] * (w + 1)
            a_s.append(row + i0[keep])
            b_s.append(row + i1[keep] + 1)
    if not a_s:
        return np.zeros(0, np.int64), np.zeros(0, np.int64)
    return np.concatenate(a_s), np.concatenate(b_s)


def _fill(img: np.ndarray, runs: list, value) -> None:
    """Set the pixels covered by any of the *runs* (from :func:`_fill_chunk`): +1 where a run starts,
    −1 after it ends, summed along each row."""
    runs = [r for r in runs if len(r[0])]
    if not runs:
        return
    h, w = img.shape
    a = np.concatenate([r[0] for r in runs])
    b = np.concatenate([r[1] for r in runs])
    size = h * (w + 1)
    cover = np.bincount(a, minlength=size)[:size] - np.bincount(b, minlength=size)[:size]
    cover = np.cumsum(cover.reshape(h, w + 1), axis=1)[:, :w]
    img[cover > 0] = value


def _chunks(n: int, size: int) -> list:
    if n <= size:
        return [(0, n)]
    parts = math.ceil(n / size)
    edges = np.linspace(0, n, parts + 1).astype(int)
    return list(zip(edges[:-1], edges[1:]))


def _visible(box: np.ndarray, m: tuple, w: int, h: int) -> np.ndarray:
    """Which chunks (their data boxes *box* (C, 4)) reach into the image (w × h, mapped by *m*)."""
    if not len(box):
        return np.zeros(0, bool)
    m11, m12, m21, m22, tx, ty = m
    xs = np.stack([box[:, 0] * m11 + box[:, 1] * m21, box[:, 2] * m11 + box[:, 1] * m21,
                   box[:, 0] * m11 + box[:, 3] * m21, box[:, 2] * m11 + box[:, 3] * m21]) + tx
    ys = np.stack([box[:, 0] * m12 + box[:, 1] * m22, box[:, 2] * m12 + box[:, 1] * m22,
                   box[:, 0] * m12 + box[:, 3] * m22, box[:, 2] * m12 + box[:, 3] * m22]) + ty
    pad = 4.0
    return (xs.max(0) >= -pad) & (xs.min(0) <= w + pad) & (ys.max(0) >= -pad) & (ys.min(0) <= h + pad)


def rasterize(layers: list, width: int, height: int, m: tuple, scale: float = 1.0, parallel: bool = True) -> np.ndarray:
    """(H, W) uint32 premultiplied ARGB of *layers* drawn in turn (later ones over earlier ones), mapped
    by *m* (see :func:`_lines_chunk`).  A layer: ``("lines", Segs, color, pen width px)`` or
    ``("fill", Polys, color)`` (*color*: r, g, b[, a]).  Pen widths × *scale* (the device pixel
    ratio).  The chunks of a layer on the threads side by side."""
    w, h = max(1, int(width)), max(1, int(height))
    img = np.zeros((h, w), np.uint32)
    pool = _get_pool() if parallel else None
    for layer in layers:
        if layer[0] == "lines":
            _, sg, color, wpx = layer
            if not isinstance(sg, Segs):
                sg = Segs(sg)
            value, kern = rgba32(color), _kernel(wpx * scale)
            vis = _visible(sg.box, m, w, h)
            tasks = [(_lines_chunk, (img, sg.seg[a:b], m, value, kern, sg.end[a:b]))
                     for (a, b), v in zip(sg.parts, vis) if v]
        else:
            _, pl, color = layer
            value = rgba32(color)
            vis = _visible(pl.box, m, w, h)
            tasks = [(_fill_chunk, (w, h, pl.pts[p0:p1], pl.nv[a:b], m))
                     for (a, b, p0, p1), v in zip(pl.parts, vis) if v]
        if pool is None or len(tasks) <= 1:
            out = [fn(*args) for fn, args in tasks]
        else:
            out = [f.result() for f in [pool.submit(fn, *args) for fn, args in tasks]]
        if layer[0] == "fill":
            _fill(img, out, value)
    return img


def to_qimage(img: np.ndarray) -> QtGui.QImage:
    h, w = img.shape
    q = QtGui.QImage(img.data, w, h, w * 4, QtGui.QImage.Format_ARGB32_Premultiplied)
    return q.copy()  # (its own pixels: *img* may go)


class _Signals(QtCore.QObject):
    done = QtCore.Signal(int, object, object)  # generation, QImage, QTransform (data → image pixels)


class RasterLayer(QtWidgets.QGraphicsObject):
    """The frame buffer item, in a ViewBox (data coordinates).  *sources* () → the layers to draw now
    (see :func:`rasterize`); *view* the PlotWidget (its viewport: the image's size).  :meth:`request`
    after the drawing changed (the view's moves are followed by themselves); :meth:`render_now` draws it
    at once (here)."""

    def __init__(self, view, viewbox, sources):
        super().__init__()
        self._view, self._vb, self._sources = view, viewbox, sources
        self._img: QtGui.QImage | None = None
        self._t: QtGui.QTransform | None = None  # data → the image's pixels, of *_img*
        self._bounds = QtCore.QRectF()
        self._gen = 0  # the request counter
        self._shown_gen = -1
        self._busy = False
        self._dirty = False
        self.renders = 0  # images drawn (tests)
        self._sig = _Signals()
        self._sig.done.connect(self._done)
        self._timer = QtCore.QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(DELAY_MS)
        self._timer.timeout.connect(self._start)
        self._worker = concurrent.futures.ThreadPoolExecutor(1, thread_name_prefix="raster-job")
        viewbox.sigRangeChanged.connect(lambda *_: self.request())
        viewbox.sigResized.connect(lambda *_: self.request())

    # ---------------------------------------------------------------- QGraphicsItem
    def boundingRect(self) -> QtCore.QRectF:  # noqa: N802
        return self._bounds

    def set_bounds(self, rect: QtCore.QRectF) -> None:
        if rect != self._bounds:
            self.prepareGeometryChange()
            self._bounds = QtCore.QRectF(rect)

    def paint(self, p, *_):
        if self._img is None or self._t is None:
            return
        inv, ok = self._t.inverted()
        if not ok:
            return
        p.save()
        p.setTransform(inv * p.transform())
        p.drawImage(QtCore.QPointF(0.0, 0.0), self._img)
        p.restore()

    # ---------------------------------------------------------------- drawing
    def _target(self):
        """(width, height, data → image pixels, device pixel ratio) of the viewport now; None: none."""
        vp = self._view.viewport()
        dpr = float(vp.devicePixelRatioF() or 1.0)
        w, h = int(math.ceil(vp.width() * dpr)), int(math.ceil(vp.height() * dpr))
        if w < 1 or h < 1:
            return None
        # pyqtgraph sets the view matrix only before the next paint: a zoom
        # or resize just now would otherwise give the old transform here.
        self._vb.updateMatrix()
        t = self._vb.childGroup.sceneTransform() * self._view.viewportTransform() * QtGui.QTransform.fromScale(dpr, dpr)
        return w, h, t, dpr

    @staticmethod
    def _m(t: QtGui.QTransform) -> tuple:
        return (t.m11(), t.m12(), t.m21(), t.m22(), t.dx(), t.dy())

    def request(self) -> None:
        """Draw again soon (the view or the drawing changed)."""
        self._gen += 1
        self._dirty = True
        if not self._busy and not self._timer.isActive():
            self._timer.start()

    def _job(self):
        tg = self._target()
        if tg is None:
            return None
        w, h, t, dpr = tg
        return self._gen, self._sources(), w, h, t, dpr

    def _start(self) -> None:
        if self._busy:
            return
        job = self._job()
        self._dirty = False
        if job is None:
            return
        self._busy = True
        gen, layers, w, h, t, dpr = job

        def run():
            try:
                img = to_qimage(rasterize(layers, w, h, self._m(t), dpr))
            except Exception:  # noqa: BLE001 - nothing new drawn
                img = None
            self._sig.done.emit(gen, img, t)

        self._worker.submit(run)

    def _done(self, gen: int, img, t) -> None:
        self._busy = False
        if img is not None and gen > self._shown_gen:
            self._show(img, t, gen)
        if self._dirty:
            self._timer.start()

    def render_now(self) -> None:
        """Draw the image for the view and the drawing now (in this thread, its chunks on the pool)."""
        self._timer.stop()
        job = self._job()
        self._dirty = False
        if job is None:
            return
        gen, layers, w, h, t, dpr = job
        self._show(to_qimage(rasterize(layers, w, h, self._m(t), dpr)), t, gen)

    def _show(self, img, t, gen) -> None:
        """Show *img* (drawn for *t*): the item covers just the image (huge bounds: at a deep zoom more
        pixels than Qt's int rectangles hold, and update() would repaint nothing)."""
        self._img, self._t, self._shown_gen = img, t, gen
        self.renders += 1
        inv, ok = t.inverted()
        if ok:
            self.set_bounds(inv.mapRect(QtCore.QRectF(0.0, 0.0, float(img.width()), float(img.height()))))
        self.update()

    def pending(self) -> bool:
        """A newer image is still to come."""
        return self._busy or self._timer.isActive() or self._dirty
