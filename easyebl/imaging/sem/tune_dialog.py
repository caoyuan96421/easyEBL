"""The modal window of our auto focus / stigmation: progress, Cancel and a plot of the sharpness against the
settings tried (FOCUS F, stigmator X and Y in one plot), drawn as the images are measured.

Painted with plain Qt (no pyqtgraph): a lithography run opens one at every focus round."""
from __future__ import annotations

import math

from PySide6 import QtCore, QtGui, QtWidgets

from ...gui.busy import BusyDialog

__all__ = ["SharpnessPlot", "TuneDialog"]

#: knob -> (label, colour)
CURVES = {"focus_fine": ("Focus F", "#4fc3f7"), "stig_x": ("Stig X", "#ffb74d"), "stig_y": ("Stig Y", "#aed581")}


def _ticks(lo: float, hi: float, n: int) -> list:
    """Round values between *lo* and *hi*, about *n* of them."""
    raw = (hi - lo) / max(n, 1)
    mag = 10.0 ** math.floor(math.log10(raw))
    step = next(m * mag for m in (1, 2, 5, 10) if m * mag >= raw * 0.999)
    k = math.ceil(lo / step - 1e-9)
    out = []
    while k * step <= hi + 1e-9 * step:
        out.append(k * step)
        k += 1
    return out


class SharpnessPlot(QtWidgets.QWidget):
    """Sharpness against the setting, one curve per knob (counts).  The focus is one curve: FOCUS C drawn at
    the FOCUS F counts of the same lens change (the tuner's ``x``)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(480, 260)
        self.points: dict = {}  # knob -> {x: sharpness}
        self.last = None  # (knob, x)

    def start(self) -> None:
        self.points, self.last = {}, None
        self.update()

    def clear(self, keys) -> None:
        """Drop the curves of *keys* (searched again, with the other knobs changed)."""
        for key in keys:
            self.points.pop(key, None)
        if self.last is not None and self.last[0] in keys:
            self.last = None
        self.update()

    def add(self, key: str, x: float, score: float) -> None:
        key, x = ("focus_fine" if key == "focus_coarse" else key), float(x)
        if key not in CURVES:
            return
        self.points.setdefault(key, {})[x] = float(score)
        self.last = (key, x)
        self.update()

    def ranges(self) -> tuple:
        """(x0, x1, y0, y1) shown: every point, with a margin; the sharpness from 0."""
        xs = [x for p in self.points.values() for x in p]
        ys = [y for p in self.points.values() for y in p.values()]
        if not xs:
            return 0.0, 4095.0, 0.0, 1.0
        pad = max(0.05 * (max(xs) - min(xs)), 20.0)
        return min(xs) - pad, max(xs) + pad, 0.0, 1.1 * max(max(ys), 1e-12)

    def paintEvent(self, ev):  # noqa: N802
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing, True)
        p.fillRect(self.rect(), QtGui.QColor("#16191d"))
        fm = p.fontMetrics()
        r = QtCore.QRectF(self.rect()).adjusted(62, 10 + 1.5 * fm.height(), -12, -(2 * fm.height() + 12))
        x0, x1, y0, y1 = self.ranges()
        px = lambda x: r.left() + (x - x0) / (x1 - x0) * r.width()  # noqa: E731
        py = lambda y: r.bottom() - (y - y0) / (y1 - y0) * r.height()  # noqa: E731
        grid, text = QtGui.QPen(QtGui.QColor(255, 255, 255, 28)), QtGui.QColor("#9aa4ad")
        for x in _ticks(x0, x1, 6):
            p.setPen(grid)
            p.drawLine(QtCore.QPointF(px(x), r.top()), QtCore.QPointF(px(x), r.bottom()))
            p.setPen(text)
            p.drawText(QtCore.QRectF(px(x) - 40, r.bottom() + 3, 80, fm.height()), QtCore.Qt.AlignCenter, f"{x:g}")
        for y in _ticks(y0, y1, 5):
            p.setPen(grid)
            p.drawLine(QtCore.QPointF(r.left(), py(y)), QtCore.QPointF(r.right(), py(y)))
            p.setPen(text)
            p.drawText(QtCore.QRectF(0, py(y) - fm.height() / 2, r.left() - 6, fm.height()),
                       QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter, f"{y:.3g}")
        p.setPen(text)
        p.drawText(QtCore.QRectF(r.left(), r.bottom() + fm.height() + 6, r.width(), fm.height()),
                   QtCore.Qt.AlignCenter, "Setting (counts)")
        p.drawText(QtCore.QPointF(6, 6 + fm.ascent()), "Sharpness")
        x = r.left() + fm.horizontalAdvance("Sharpness") - 30
        for key, (label, colour) in CURVES.items():
            pts = sorted(self.points.get(key, {}).items())
            if not pts:
                continue
            c = QtGui.QColor(colour)
            p.setPen(QtGui.QPen(c, 1.6))
            p.setBrush(QtCore.Qt.NoBrush)
            q = [QtCore.QPointF(px(a), py(b)) for a, b in pts]
            p.drawPolyline(QtGui.QPolygonF(q))
            p.setBrush(c)
            for a in q:
                p.drawEllipse(a, 2.6, 2.6)
            p.drawEllipse(QtCore.QPointF(x + 5, 6 + fm.height() / 2), 4, 4)  # the legend
            p.drawText(QtCore.QPointF(x + 14, 6 + fm.ascent()), label)
            x += 30 + fm.horizontalAdvance(label)
        if self.last is not None:  # the one just measured
            key, a = self.last
            p.setBrush(QtCore.Qt.NoBrush)
            p.setPen(QtGui.QPen(QtGui.QColor("white"), 1.6))
            p.drawEllipse(QtCore.QPointF(px(a), py(self.points[key][a])), 6, 6)
        p.end()


class TuneDialog(BusyDialog):
    kind = "tune"

    def __init__(self, title: str, text: str, parent=None, **kw):
        super().__init__(title, text, parent, **kw)
        self.plot = SharpnessPlot()
        self.layout().insertWidget(1, self.plot, 1)

    def on_event(self, ev: dict) -> None:
        """An :class:`~easyebl.imaging.autotune.AutoTuner` event: "start" or "progress"."""
        if ev.get("type") == "start":
            self.plot.start()
        elif ev.get("type") == "progress":
            self.set_progress(ev.get("text", ""))
            if ev.get("clear"):
                self.plot.clear(ev["clear"])
            if ev.get("key") is not None:
                self.plot.add(ev["key"], ev.get("x", ev["value"]), ev["score"])
