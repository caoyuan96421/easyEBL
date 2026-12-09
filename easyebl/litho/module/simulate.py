"""Simulate write: a dummy write on the stage view, shape by shape, in the order the run writes.

The fields are played in the run's order (the Exposure steps in turn, each step's fields in its
planned writing order); in a field, its shapes in the Exposure's writing order
(:meth:`~easyebl.litho.writer.ExposureParameters.ordered`).  Each shape takes its own writing time –
an area: its area × the area dose / the beam current, a line: its length × the line dose / the
current, a dot: its dwell (× its dose factor; dose 0: not written) – played *speed* × faster.  The shape being written is outlined red,
the ones written are filled (in the plot's colour mode).  No shots are compiled and nothing touches
the hardware; stage moves, jumps and settling are not shown.

The plot is frozen while it plays: zoomed to the pattern, the shapes to be written taken off, the
rest drawn once into a frame buffer (:class:`SimLayer`, over the plot, which takes the mouse – no
panning or zooming).  The shapes are painted into that buffer as they are written – only them, and
only the part of the screen they cover is updated – at about 60 frames per second.  At the end (or
stopped) the buffer stays until the plot is clicked, scrolled or changed: then the plot is back.
"""
from __future__ import annotations

import time

import numpy as np
import pyqtgraph as pg
from PySide6 import QtCore, QtGui, QtWidgets

from ..geometry import Shapes, as_shapes

__all__ = ["WriteSimulator", "SimField", "FieldTrack", "field_track", "SimLayer", "SPEEDS", "DEFAULT_SPEED"]

#: the playback speeds offered (× the real writing time)
SPEEDS = (1, 10, 100, 1000)
DEFAULT_SPEED = 100
#: frames per second while simulating (each paints only the shapes written since the last)
FPS = 60
#: the shapes painted with one path at most (a frame of a huge pattern at a high speed: millions)
PAINT_CHUNK = 20_000

C_CURRENT = (255, 60, 60)
#: the fill of a written shape (its outline in its colour)
FILL_ALPHA = 110


class SimField:
    """One field to simulate: Exposure *step*, field *index* (the plan's), its pattern (field-relative
    CCS µm), the chip map *chip*, the field centre *centre* (CCS µm), *params* () → the exposure
    parameters; *colour* (element) → the colour key it is filled in (see ``StageView._fill_color``)."""

    def __init__(self, step, index, pattern, chip, centre, params, colour=None, label=""):
        self.step, self.index, self.pattern = int(step), int(index), pattern
        self.chip, self.centre, self.params = chip, np.asarray(centre, float), params
        self.colour = colour or (lambda e: ("plain", False))
        self.label = label


def element_times(elements: list, params) -> np.ndarray:
    """The writing time (s) of each element at *params*: area × area dwell / step², length × line dwell
    per µm, a dot's dwell – each × its dose factor (whole-sample rounding of the dwell not included)."""
    sh = as_shapes(elements)
    if not len(sh):
        return np.zeros(0)
    size = sh.sizes()
    f = sh.dose
    a = params.area_dwell(1.0) / params.area_step_um ** 2
    ln = params.line_dwell_per_um(1.0)
    t = np.where(sh.kind == 0, size * a, np.where(sh.kind == 1, size * ln, 0.0)) * f
    for k in np.flatnonzero(sh.kind == 2):
        t[k] = params.dot_dwell(f[k]) if f[k] > 0 else 0.0
    return t


class FieldTrack:
    """A field ready to play: its *elements* in the writing order (dose 0 left out), *t_end* the time
    (s) at which each is written, *xy* their outlines on the stage (NaN-separated, element k at
    ``xy[off[k]:off[k + 1] - 1]``), *polygon* which are areas, *colours* the fill colour key of each."""

    def __init__(self, elements, times, to_scs, centre, colours):
        from .view import Outline

        self.elements = elements if isinstance(elements, Shapes) else list(elements)
        sh = as_shapes(self.elements)
        self.t_end = np.cumsum(np.asarray(times, float)) if len(times) else np.zeros(0)
        ol = Outline(sh, to_scs, centre)
        self.xy, self.off, self.polygon = ol.xy, ol.off, ol.polygon
        self.dot = sh.kind == 2
        self.colours = colours if isinstance(colours, _Colours) else list(colours)

    @property
    def n(self) -> int:
        return len(self.elements)

    @property
    def duration(self) -> float:
        return float(self.t_end[-1]) if len(self.t_end) else 0.0

    def index_at(self, t: float) -> int:
        """How many elements are written at time *t*."""
        return int(np.searchsorted(self.t_end, t, side="right"))

    def shape(self, k: int) -> np.ndarray:
        return self.xy[self.off[k]:self.off[k + 1] - 1]

    def rows(self, ks) -> np.ndarray:
        """The outlines of elements *ks* (NaN-separated)."""
        ks = np.asarray(ks, int)
        if not len(ks):
            return np.zeros((0, 2))
        ln = self.off[ks + 1] - self.off[ks]
        st = np.repeat(self.off[ks], ln) + (np.arange(ln.sum()) - np.repeat(np.r_[0, np.cumsum(ln)[:-1]], ln))
        return self.xy[st]


def field_track(f: SimField) -> FieldTrack:
    """The shapes of field *f* in the writing order, with their writing times."""
    params = f.params()
    sh = as_shapes(f.pattern)
    order = params.order_index(sh)
    els = sh.take(order[sh.dose[order] > 0])
    return FieldTrack(els, element_times(els, params), f.chip.to_scs, f.centre, _Colours(els, f.colour))


class _Colours:
    """The fill colour key of each element of *els* (``colour(element)``), worked out when asked.  A
    *colour* with ``constant`` set: one key for all; with ``by_dose``: one per dose factor."""

    def __init__(self, els, colour):
        self.els, self.colour = els, colour

    def __len__(self) -> int:
        return len(self.els)

    def __getitem__(self, j):
        return self.colour(self.els[int(j)])

    def groups(self, sel: np.ndarray):
        """(key, the elements of *sel* with it) for each key among *sel*."""
        fn = self.colour
        if getattr(fn, "constant", False):
            yield self[sel[0]], sel
        elif getattr(fn, "by_dose", False):
            d = as_shapes(self.els).dose[sel]
            for v in np.unique(d):
                part = sel[d == v]
                yield self[part[0]], part
        else:
            yield from _key_groups([self[j] for j in sel], sel)


def _key_groups(keys: list, sel: np.ndarray):
    for key in dict.fromkeys(keys):
        yield key, sel[[kk == key for kk in keys]]


def _colour_groups(tr, sel: np.ndarray):
    """(colour key, elements of *sel*) of the field track *tr*."""
    if isinstance(tr.colours, _Colours):
        return tr.colours.groups(sel)
    return _key_groups([tr.colours[j] for j in sel], sel)


class SimLayer(QtWidgets.QWidget):
    """The frame buffer of Simulate write, over the plot's viewport: the plot drawn once (the shapes to
    be written taken off), the written shapes painted into it as they come, the one being written
    outlined red on top.  It takes the mouse: while *live* nothing (no panning, no zooming); after,
    a click or the wheel ``dismissed``."""

    dismissed = QtCore.Signal()

    def __init__(self, view):
        super().__init__(view.viewport())
        self.view = view
        self.setAttribute(QtCore.Qt.WA_OpaquePaintEvent)
        self.setAttribute(QtCore.Qt.WA_NoSystemBackground)
        self.live = True
        self.img = QtGui.QImage()
        self._m = np.eye(3)
        self._current = QtGui.QPainterPath()
        self.painted = 0  # shapes painted (since the snapshot)
        self.hide()

    # ---------------------------------------------------------------- the buffer
    def snapshot(self) -> None:
        """The plot as it is now (this layer hidden) into the buffer; plot µm → pixels kept."""
        self.hide()
        vp = self.view.viewport()
        self.setGeometry(vp.rect())
        pm = vp.grab()
        self.img = pm.toImage().convertToFormat(QtGui.QImage.Format_ARGB32_Premultiplied)
        self.img.setDevicePixelRatio(pm.devicePixelRatio())
        t = self.view.view_to_pixels()
        self._m = np.array([[t.m11(), t.m21(), t.m31()], [t.m12(), t.m22(), t.m32()], [0.0, 0.0, 1.0]])
        self._current = QtGui.QPainterPath()
        self.painted = 0
        self.show()
        self.raise_()

    def to_px(self, xy: np.ndarray) -> np.ndarray:
        xy = np.asarray(xy, float).reshape(-1, 2)
        return xy @ self._m[:2, :2].T + self._m[:2, 2]

    def _path(self, xy: np.ndarray) -> QtGui.QPainterPath:
        px = self.to_px(xy)
        return pg.arrayToQPath(px[:, 0], px[:, 1], connect="finite")

    def add(self, xy: np.ndarray, colour, kind: str = "area", n: int = 1) -> None:
        """Paint *n* written shapes *xy* (plot µm, NaN-separated outlines): areas filled and outlined,
        lines drawn, dots as points – in *colour*; the screen updated where they are."""
        if not len(xy) or self.img.isNull():
            return
        col = QtGui.QColor(*[int(v) for v in colour[:3]])
        p = QtGui.QPainter(self.img)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        if kind == "dot":
            px = self.to_px(xy)
            px = px[np.isfinite(px[:, 0])]
            p.setPen(QtCore.Qt.NoPen)
            p.setBrush(col)
            for x, y in px:
                p.drawEllipse(QtCore.QPointF(x, y), 1.5, 1.5)
            rect = QtCore.QRectF(px[:, 0].min(), px[:, 1].min(), np.ptp(px[:, 0]), np.ptp(px[:, 1])) if len(px) \
                else QtCore.QRectF()
        else:
            path = self._path(xy)
            if kind == "area":
                path.setFillRule(QtCore.Qt.WindingFill)
                fill = QtGui.QColor(col)
                fill.setAlpha(FILL_ALPHA)
                p.fillPath(path, fill)
            p.setPen(QtGui.QPen(col, 1.0))
            p.setBrush(QtCore.Qt.NoBrush)
            p.drawPath(path)
            rect = path.boundingRect()
        p.end()
        self.painted += n
        self.update(rect.toAlignedRect().adjusted(-3, -3, 3, 3))

    def set_current(self, xy) -> None:
        """The shape being written (plot µm), outlined red over the buffer (None: none)."""
        old = self._current.boundingRect()
        self._current = self._path(xy) if xy is not None and len(xy) else QtGui.QPainterPath()
        for r in (old, self._current.boundingRect()):
            if not r.isNull():
                self.update(r.toAlignedRect().adjusted(-4, -4, 4, 4))

    # ---------------------------------------------------------------- Qt
    def paintEvent(self, ev):  # noqa: N802
        p = QtGui.QPainter(self)
        p.setClipRegion(ev.region())
        if not self.img.isNull():
            p.drawImage(QtCore.QPointF(0.0, 0.0), self.img)
        if not self._current.isEmpty():
            p.setRenderHint(QtGui.QPainter.Antialiasing)
            p.setPen(QtGui.QPen(QtGui.QColor(*C_CURRENT), 2.5))
            p.drawPath(self._current)
        p.end()

    def _mouse(self, ev) -> None:
        ev.accept()
        if not self.live:
            self.dismissed.emit()

    mousePressEvent = _mouse  # noqa: N815
    mouseDoubleClickEvent = _mouse  # noqa: N815
    wheelEvent = _mouse  # noqa: N815

    def mouseMoveEvent(self, ev):  # noqa: N802
        ev.accept()

    def mouseReleaseEvent(self, ev):  # noqa: N802
        ev.accept()


class WriteSimulator(QtCore.QObject):
    """Plays :class:`SimField` s on a :class:`~easyebl.litho.module.view.StageView` (see module
    docstring).  ``status(text)`` while it plays; ``finished(stopped)`` at the end (or stopped).
    *fill_color* (key) → RGB of a written shape's fill."""

    status = QtCore.Signal(str)
    finished = QtCore.Signal(bool)

    def __init__(self, view, fill_color=None, parent=None):
        super().__init__(parent)
        self.view = view
        self.fill_color = fill_color or (lambda key: (90, 190, 255))
        self.speed = DEFAULT_SPEED
        self.fields: list = []
        self._timer = QtCore.QTimer(self)
        self._timer.setInterval(int(1000 / FPS))
        self._timer.timeout.connect(self._tick)
        self._n_filled = 0
        self._done: list = []  # the fields played (their tracks): painted again after a resize
        self._reset_state()

    @property
    def layer(self):
        """The frame buffer on the plot (None: the plot is not frozen)."""
        return self.view.sim_layer

    # ------------------------------------------------------------------ control
    @property
    def running(self) -> bool:
        return self._timer.isActive()

    def start(self, fields: list) -> None:
        """Play *fields* (in this order) from the start: the plot frozen, the shapes to be written taken
        off (what the last simulation painted gone)."""
        self.stop(emit=False)
        self.clear()
        self.fields = list(fields)
        self._reset_state()
        if not self.fields:
            self.status.emit("Simulate write: nothing to write")
            self.finished.emit(False)
            return
        self.view.sim_freeze()
        self._last = time.perf_counter()
        self._timer.start()
        self._tick()

    def stop(self, emit: bool = True) -> None:
        """Stop now (what is painted stays, until the plot is clicked)."""
        was = self._timer.isActive()
        self._timer.stop()
        if self.layer is not None:
            self.layer.set_current(None)
            self.layer.live = False
        if was and emit:
            self.status.emit(self._text(stopped=True))
            self.finished.emit(True)

    def clear(self) -> None:
        """The frame buffer gone: the plot back as it was (pan and zoom too)."""
        self._n_filled = 0
        self._done = []
        self.view.sim_release()

    def shutdown(self) -> None:
        self.stop(emit=False)

    # ------------------------------------------------------------------ playing
    def _reset_state(self) -> None:
        self._i = 0  # the field playing
        self._track = None
        self._t = 0.0  # time in the field (s)
        self._done_s = 0.0  # the writing time of the fields done
        self._k = 0  # the elements of the field written
        self._last = time.perf_counter()

    def _tick(self) -> None:
        now = time.perf_counter()
        dt, self._last = now - self._last, now
        budget = dt * self.speed  # writing seconds to play this tick
        while self._timer.isActive():
            if self._track is None:
                try:
                    self._track = field_track(self.fields[self._i])
                except Exception as e:  # noqa: BLE001 - shown, skipped
                    self.status.emit(f"Simulate write: {self._field_name()} skipped ({e})")
                    self._track = None
                    self._next_field(0.0)
                    if not self._timer.isActive():
                        return
                    continue
                self._t, self._k = 0.0, 0
            tr = self._track
            left = tr.duration - self._t
            if budget < left:
                self._t += budget
                self._advance(tr, tr.index_at(self._t))
                self.status.emit(self._text())
                return
            budget -= max(0.0, left)
            self._advance(tr, tr.n)
            self._next_field(tr.duration)
            if not self._timer.isActive():
                return

    def _next_field(self, duration: float) -> None:
        self._done_s += duration
        if self._track is not None:
            self._done.append(self._track)
        self._i += 1
        self._track = None
        self._t, self._k = 0.0, 0
        if self.layer is not None:
            self.layer.set_current(None)
        if self._i >= len(self.fields):
            self._timer.stop()
            if self.layer is not None:
                self.layer.live = False
            self.status.emit(self._text(done=True))
            self.finished.emit(False)

    def _advance(self, tr: FieldTrack, k: int) -> None:
        """Elements up to *k* written: the new ones painted, element *k* outlined as being written."""
        layer = self.layer
        if layer is None:
            return
        if k > self._k:
            self._paint(layer, tr, np.arange(self._k, k))
            self._k = k
        layer.set_current(tr.shape(k) if k < tr.n else None)

    def _paint(self, layer, tr: FieldTrack, ks: np.ndarray) -> None:
        """Elements *ks* of *tr* into the buffer, one path per kind and colour."""
        kinds = np.where(tr.polygon[ks], 0, np.where(tr.dot[ks], 2, 1))
        for code, kind in ((0, "area"), (1, "line"), (2, "dot")):
            sel = ks[kinds == code]
            if not len(sel):
                continue
            for key, part in _colour_groups(tr, sel):
                col = self.fill_color(key)
                for a in range(0, len(part), PAINT_CHUNK):  # a path of at most so many shapes at a time
                    q = part[a:a + PAINT_CHUNK]
                    layer.add(tr.rows(q), col, kind, len(q))
                if kind == "area":
                    self._n_filled += len(part)

    def repaint_written(self) -> None:
        """Everything written so far painted again (a new buffer: the plot resized)."""
        layer = self.layer
        if layer is None:
            return
        n = self._n_filled
        for tr in self._done:
            self._paint(layer, tr, np.arange(tr.n))
        if self._track is not None:
            if self._k:
                self._paint(layer, self._track, np.arange(self._k))
            layer.set_current(self._track.shape(self._k) if self._k < self._track.n else None)
        self._n_filled = n

    # ------------------------------------------------------------------ status
    def _field_name(self) -> str:
        f = self.fields[self._i] if self._i < len(self.fields) else None
        lab = f" ({f.label})" if f is not None and f.label else ""
        return f"field {self._i + 1}/{len(self.fields)}{lab}"

    @property
    def writing_time_s(self) -> float:
        """The writing time played so far (s)."""
        return self._done_s + (self._t if self._track is not None else 0.0)

    @property
    def field_number(self) -> int:
        return self._i

    def shape_progress(self) -> tuple:
        """(shapes played, shapes to play) – those written (dose factor > 0), every field."""
        tot = getattr(self, "_total", None)
        if tot is None or tot[0] is not self.fields:
            tot = self._total = (self.fields, sum(int(np.count_nonzero(as_shapes(f.pattern).dose > 0))
                                                  for f in self.fields))
        done = sum(tr.n for tr in self._done) + (min(self._k, self._track.n) if self._track is not None else 0)
        return min(done, tot[1]), tot[1]

    @property
    def filled_count(self) -> int:
        """How many areas are painted (filled) now."""
        return self._n_filled

    def _text(self, stopped: bool = False, done: bool = False) -> str:
        t = _fmt_time(self.writing_time_s)
        if done:
            return f"Simulate write: done – {len(self.fields)} field(s), {t} of writing"
        f = self.fields[min(self._i, len(self.fields) - 1)] if self.fields else None
        shape = ""
        tr = self._track
        if tr is not None and tr.n:
            pct = 100.0 * self._t / tr.duration if tr.duration > 0 else 100.0
            shape = f", shape {min(self._k + 1, tr.n)}/{tr.n} ({pct:.0f} %)"
        step = f"step {f.step + 1}, " if f is not None else ""
        head = "stopped" if stopped else f"{self.speed}×"
        return f"Simulate write ({head}): {step}{self._field_name()}{shape} – {t} of writing"


def _fmt_time(s: float) -> str:
    if s < 60:
        return f"{s:.1f} s"
    m, s = divmod(s, 60)
    if m < 60:
        return f"{int(m)} min {s:02.0f} s"
    h, m = divmod(m, 60)
    return f"{int(h)} h {int(m):02d} min"
