"""The knobs of the simulated SEM, laid out like the manual controller of a Hitachi S-3000N.

As on the microscope the knobs act on the **SEM itself**: easyEBL is not told, it reads the focus and the
magnification back.  Turn a knob with the mouse wheel over it (one notch at a time), by dragging it round,
or with the arrow keys; **turned fast, FOCUS moves in larger steps**.
"""
from __future__ import annotations

import math
import time

from PySide6 import QtCore, QtGui, QtWidgets

from easyebl.litho.schedule import MAGNIFICATIONS
from easyebl.microscope.s3000.commands import MAG_TABLE
from easyebl.microscope.s3000.focus_wd import FINE_WEIGHT, coarse_min

__all__ = ["SEMPanel", "KNOBS"]

#: name → (x, y, radius of the cap, label under it, what it does); in the panel's units (560 × 350)
KNOBS = {
    "IMAGE SHIFT X": (72, 72, 24, "X/K1", "Not used in the tutorial"),
    "IMAGE SHIFT Y": (190, 72, 24, "Y/K2", "Not used in the tutorial"),
    "STIGMATOR X": (345, 72, 24, "X", "Stigmator, first direction"),
    "STIGMATOR Y": (465, 72, 24, "Y", "Stigmator, second direction"),
    "MAGNIFICATION": (78, 235, 52, "MAGNIFICATION", "One magnification step per notch"),
    "CONTRAST": (222, 235, 23, "CONTRAST", "Gain of the detector"),
    "BRIGHTNESS": (345, 235, 23, "BRIGHTNESS", "Offset of the detector"),
    "FOCUS": (480, 235, 35, "FOCUS", "Clockwise: longer working distance. Turned fast: larger steps"),
}
GROUPS = ((28, 26, 208, 122, "IMAGE SHIFT/MULTI FUNCTION"), (300, 26, 210, 122, "STIGMATOR/ALIGNMENT"),
          (168, 184, 232, 138, ""))
NOTCH_DEG = 7.5  # one notch of a knob
FOCUS_FINE = 2  # FOCUS F counts per notch: about 1.4 µm of WD at 27 mm
FOCUS_FAST = 16  # … times this when turned fast


class Knob(QtWidgets.QWidget):
    """One knob: ``turned(notches, fast)``."""

    turned = QtCore.Signal(int, bool)

    def __init__(self, radius: int, parent=None):
        super().__init__(parent)
        self.r = radius
        self.angle = 0.0
        self._from = None
        self._rest = 0.0
        self._last = 0.0
        s = 2 * (radius + 10)
        self.setFixedSize(s, s + 8)
        self.setCursor(QtCore.Qt.PointingHandCursor)
        self.setFocusPolicy(QtCore.Qt.StrongFocus)

    def step(self, n: int, fast: bool = False) -> None:
        if n:
            self.angle = (self.angle + n * NOTCH_DEG) % 360.0
            self.update()
            self.turned.emit(int(n), bool(fast))

    def _quick(self, n: int, gap_s: float) -> bool:
        """Is this one of a fast series?"""
        now = time.monotonic()
        dt, self._last = now - self._last, now
        return dt < gap_s * max(1, abs(n))

    def wheelEvent(self, ev):  # noqa: N802
        n = round(ev.angleDelta().y() / 120) or (1 if ev.angleDelta().y() > 0 else -1)
        self.step(n, self._quick(n, 0.045))
        ev.accept()

    def keyPressEvent(self, ev):  # noqa: N802
        n = {QtCore.Qt.Key_Right: 1, QtCore.Qt.Key_Up: 1, QtCore.Qt.Key_Left: -1, QtCore.Qt.Key_Down: -1}.get(ev.key())
        if n is None:
            return super().keyPressEvent(ev)
        self.step(n)

    def _bearing(self, pos) -> float:
        return math.degrees(math.atan2(pos.y() - self.height() / 2, pos.x() - self.width() / 2))

    def mousePressEvent(self, ev):  # noqa: N802
        self._from, self._rest = self._bearing(ev.position()), 0.0

    def mouseMoveEvent(self, ev):  # noqa: N802
        if self._from is None:
            return
        b = self._bearing(ev.position())
        self._rest += (b - self._from + 180.0) % 360.0 - 180.0
        self._from = b
        n = int(self._rest / NOTCH_DEG)
        if n:
            self._rest -= n * NOTCH_DEG
            self.step(n, self._quick(n, 0.02))

    def mouseReleaseEvent(self, _ev):  # noqa: N802
        self._from = None

    def paintEvent(self, _ev):  # noqa: N802
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        c = QtCore.QPointF(self.width() / 2, self.height() / 2 - 2)
        p.setPen(QtCore.Qt.NoPen)
        p.setBrush(QtGui.QColor(0, 0, 0, 45))
        p.drawEllipse(c + QtCore.QPointF(5, 8), self.r + 4, self.r + 4)
        p.setBrush(QtGui.QColor("#26282b"))  # the ribbed skirt
        p.drawEllipse(c + QtCore.QPointF(1, 4), self.r + 4, self.r + 4)
        p.setPen(QtGui.QPen(QtGui.QColor("#55585d"), 1.4))
        for k in range(24):
            a = math.radians(self.angle + 15 * k)
            u = QtCore.QPointF(math.cos(a), math.sin(a))
            p.drawLine(c + QtCore.QPointF(1, 4) + u * (self.r - 1), c + QtCore.QPointF(1, 4) + u * (self.r + 4))
        g = QtGui.QLinearGradient(c - QtCore.QPointF(0, self.r), c + QtCore.QPointF(0, self.r))
        g.setColorAt(0, QtGui.QColor("#dfe5e2"))
        g.setColorAt(1, QtGui.QColor("#c3ccc8"))
        p.setPen(QtGui.QPen(QtGui.QColor("#2a7fff") if self.hasFocus() else QtGui.QColor("#8d9592"), 1.2))
        p.setBrush(g)
        p.drawEllipse(c, self.r, self.r)
        a = math.radians(self.angle - 90)  # a mark, to see it turn (the real cap is plain)
        p.setPen(QtGui.QPen(QtGui.QColor("#7c8683"), 2.2))
        u = QtCore.QPointF(math.cos(a), math.sin(a))
        p.drawLine(c + u * (self.r * 0.62), c + u * (self.r * 0.88))


class SEMPanel(QtWidgets.QDialog):
    """The controller: *instrument* is easyEBL's S-3000 simulator (its ``sem`` settings are changed)."""

    def __init__(self, instrument, parent=None):
        super().__init__(parent)
        self.instrument = instrument
        self.setWindowTitle("SEM manual controller (simulated)")
        self.setModal(False)
        self.setFixedSize(560, 350)
        self.knobs = {}
        for name, (x, y, r, _label, tip) in KNOBS.items():
            k = self.knobs[name] = Knob(r, self)
            k.move(x - k.width() // 2, y - k.height() // 2)
            k.setToolTip(f"{name}: {tip}")
            k.setAccessibleName(name)
            k.turned.connect(lambda n, fast, name=name: self._turned(name, n, fast))

    def turn(self, name: str, notches: int, fast: bool = False) -> None:
        """Turn a knob by *notches* (clockwise positive)."""
        self.knobs[name].step(int(notches), fast)

    def _turned(self, name: str, n: int, fast: bool) -> None:
        sem = self.instrument.sem

        def add(item: str, d: int) -> None:
            sem[item] = str(min(4095, max(0, int(float(sem[item])) + d)))

        if name.startswith("STIGMATOR"):
            add("STG " + name[-1], 4 * n)
        elif name == "CONTRAST":
            add("CONT", 12 * n)
        elif name == "BRIGHTNESS":
            add("BRT", 12 * n)
        elif name == "MAGNIFICATION":
            now = self._magnification()
            k = min(range(len(MAGNIFICATIONS)), key=lambda i: abs(MAGNIFICATIONS[i] - now))
            mag = MAGNIFICATIONS[min(len(MAGNIFICATIONS) - 1, max(0, k + n))]
            self.instrument._set_mag(MAG_TABLE[mag])
        elif name == "FOCUS":
            c = int(float(sem["FOCUS C"]))
            f = int(float(sem["FOCUS F"])) - FOCUS_FINE * (FOCUS_FAST if fast else 1) * n  # weaker lens: longer WD
            if not 200 <= f <= 3895:  # the fine range is used up: the rest goes to the coarse focus
                d = round((f - 2048) * FINE_WEIGHT)
                c, f = c + d, round(f - d / FINE_WEIGHT)
            sem["FOCUS C"], sem["FOCUS F"] = str(min(16383, max(coarse_min(sem["HV_SET"]), c))), str(min(4095, max(0, f)))

    def _magnification(self) -> float:
        t = str(self.instrument.sem["MAG"]).strip().lower()
        return float(t[:-1]) * 1000.0 if t.endswith("k") else float(t)

    def paintEvent(self, _ev):  # noqa: N802
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        p.fillRect(self.rect(), QtGui.QColor("#e9e7e1"))
        f = QtGui.QFont("Arial")
        f.setStretch(105)

        def text(x, y, s, px=11):
            f.setPixelSize(px)
            p.setFont(f)
            p.setPen(QtGui.QColor("#25282c"))
            p.drawText(QtCore.QRectF(x - 110, y, 220, 16), QtCore.Qt.AlignCenter, s)

        for x, y, w, h, label in GROUPS:
            p.setPen(QtCore.Qt.NoPen)
            p.setBrush(QtGui.QColor("#bfc1c4"))
            p.drawRoundedRect(QtCore.QRectF(x, y, w, h), 9, 9)
            if label:
                text(x + w / 2, y + h - 21, label)
        for name, (x, y, r, label, _tip) in KNOBS.items():
            text(x, y + r + (14 if r > 30 else 12), label, 12 if y > 150 else 10)
