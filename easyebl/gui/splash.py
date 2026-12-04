"""The splash screen at start: the easyEBL logo (drawn here) and one line of text for each step of
the start (the hardware opened, the windows built), until the main window shows."""
from __future__ import annotations

from PySide6 import QtCore, QtGui, QtWidgets

from .icons import ACCENT, FG, YELLOW

__all__ = ["Splash", "logo_pixmap"]

W, H = 480, 280
BG = QtGui.QColor(24, 26, 32)
DIM = QtGui.QColor(150, 160, 172)


def logo_pixmap(width: int = W, height: int = H, ratio: float = 1.0) -> QtGui.QPixmap:
    """The logo: a beam focused onto a written field, "easyEBL" and its subtitle and version."""
    from .. import __version__

    pm = QtGui.QPixmap(int(width * ratio), int(height * ratio))
    pm.setDevicePixelRatio(ratio)
    pm.fill(BG)
    p = QtGui.QPainter(pm)
    p.setRenderHint(QtGui.QPainter.Antialiasing)
    p.setPen(QtGui.QPen(QtGui.QColor(60, 66, 78), 1))
    p.drawRect(QtCore.QRectF(0.5, 0.5, width - 1, height - 1))
    # the beam: a cone onto a field with written lines
    cx, top, spot = 92.0, 34.0, 132.0
    g = QtGui.QLinearGradient(cx, top, cx, spot)
    g.setColorAt(0.0, QtGui.QColor(90, 190, 255, 30))
    g.setColorAt(1.0, QtGui.QColor(90, 190, 255, 200))
    p.setPen(QtCore.Qt.NoPen)
    p.setBrush(QtGui.QBrush(g))
    p.drawPolygon(QtGui.QPolygonF([QtCore.QPointF(cx - 26, top), QtCore.QPointF(cx + 26, top),
                                   QtCore.QPointF(cx + 1.5, spot), QtCore.QPointF(cx - 1.5, spot)]))
    field = QtCore.QRectF(cx - 50, spot, 100, 66)
    p.setPen(QtGui.QPen(DIM, 1.2))
    p.setBrush(QtCore.Qt.NoBrush)
    p.drawRect(field)
    p.setPen(QtGui.QPen(ACCENT, 2.2))
    for k in range(4):  # written lines
        y = field.top() + 12 + 14 * k
        p.drawLine(QtCore.QPointF(field.left() + 10, y), QtCore.QPointF(field.right() - (10 + 18 * (k % 2)), y))
    p.setPen(QtCore.Qt.NoPen)
    p.setBrush(YELLOW)
    p.drawEllipse(QtCore.QPointF(cx, spot), 4.0, 4.0)
    # the name
    f = QtGui.QFont(QtWidgets.QApplication.font())
    f.setPixelSize(54)
    f.setBold(True)
    x0 = 172
    while f.pixelSize() > 20 and QtGui.QFontMetrics(f).horizontalAdvance("easyEBL") > width - x0 - 24:
        f.setPixelSize(f.pixelSize() - 2)  # fits whatever the font
    p.setFont(f)
    p.setPen(FG)
    fm = QtGui.QFontMetrics(f)
    p.drawText(QtCore.QPointF(x0, 118), "easy")
    p.setPen(ACCENT)
    p.drawText(QtCore.QPointF(x0 + fm.horizontalAdvance("easy"), 118), "EBL")
    f2 = QtGui.QFont(QtWidgets.QApplication.font())
    f2.setPixelSize(14)
    p.setFont(f2)
    p.setPen(DIM)
    p.drawText(QtCore.QPointF(x0 + 2, 146), "SEM imaging · EDS · e-beam lithography")
    p.drawText(QtCore.QPointF(x0 + 2, 168), f"version {__version__}")
    p.end()
    return pm


class Splash(QtWidgets.QSplashScreen):
    """The splash screen: :meth:`step` shows a step of the start at the bottom (and lets it paint
    at once); :meth:`finish` closes it when the main window shows."""

    def __init__(self):
        screen = QtWidgets.QApplication.primaryScreen()
        ratio = screen.devicePixelRatio() if screen is not None else 1.0
        super().__init__(logo_pixmap(ratio=ratio), QtCore.Qt.WindowStaysOnTopHint)
        f = QtGui.QFont(self.font())
        f.setPixelSize(12)
        self.setFont(f)
        self.messages: list[str] = []  # every step shown (the last one on screen)

    def step(self, text: str) -> None:
        self.messages.append(text)
        self.showMessage("  " + text, QtCore.Qt.AlignBottom | QtCore.Qt.AlignLeft, DIM)
        QtWidgets.QApplication.processEvents()
