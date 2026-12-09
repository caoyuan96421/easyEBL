"""The beam calibration window: progress while it images the grid, then the fit.

Opened by the Lithography window when a beam calibration runs (Field → Run beam calibration now).
Shows the grid image, the fitted X / Y scale, shear and third-order distortion terms (with the
grid's rotation and shift, which are not used), the fit quality, a map of the beam position error
over the field and a map of the fit residual; Accept keeps the calibration for its condition
(magnification, WD), Discard drops it.  :class:`DistortionView` and :func:`calibration_table` are
shared with the Field sizes dialog's *Beam distortion…*.
"""
from __future__ import annotations

import numpy as np
import pyqtgraph as pg
from PySide6 import QtCore, QtWidgets

__all__ = ["BeamCalWindow", "DistortionView", "calibration_table"]


def calibration_table(res, fit: bool = True) -> str:
    """Rich text: the scales, shear and each third-order term (its displacement at the field corner);
    *fit*: also the fit quality and the grid's rotation / shift."""
    def row(name, value, note=""):
        return (f"<tr><td style='padding-right:10px'>{name}</td><td align='right'><b>{value}</b></td>"
                f"<td style='color:#9aa;padding-left:8px'>{note}</td></tr>")

    rows = [
        row("X scale", f"{res.sx:.6f}", f"{(res.sx - 1) * 1e6:+.0f} ppm"),
        row("Y scale", f"{res.sy:.6f}", f"{(res.sy - 1) * 1e6:+.0f} ppm"),
        row("Shear", f"{res.shear * 1e3:+.3f} mrad"),
    ]
    corner = bool(res.field_um)
    rows.append(row("<u>Third order</u>", "at the corner" if corner else "× r³ (r: 1 µm)", ""))
    for name, note, d, ang in res.terms():
        val = f"{d * 1e3:+.1f} nm" if corner and ang is None else f"{d * 1e3:.1f} nm" if corner else f"{d:+.3e}"
        rows.append(row(name, val, note + (f", at {ang:+.0f}°" if ang is not None and d else "")))
    rows.append(row("<u>Second order</u>", "at the edge" if corner else "× r² (r: 1 µm)", ""))
    for name, d in res.quad_terms():
        rows.append(row(name, f"{d * 1e3:+.1f} nm" if corner else f"{d:+.3e}",
                        "at the corner" if "x·y" in name else ""))
    if corner:
        rows.append(row("Largest distortion", f"{res.max_distortion_um() * 1e3:.0f} nm", "over the field"))
    if fit:
        rows += [
            row("Fit rms", f"{res.rms_um * 1e3:.1f} nm"),
            row("Worst residual", f"{res.max_um * 1e3:.1f} nm"),
            row("Image used", f"{res.used * 100:.0f} %", "edges are left out"
                + (f", the left {res.skip_left_um:g} µm too" if res.skip_left_um else "")),
            row("<i>Grid rotation</i>", f"{res.rotation_mrad:+.2f} mrad", "not used"),
            row("<i>Grid shift</i>", f"({res.shift_um[0]:+.3f}, {res.shift_um[1]:+.3f}) µm", "not used"),
            row("Grid pitch", f"{res.pitch_um:g} µm"),
        ]
    return "<table>" + "".join(rows) + "</table>"


class DistortionView(QtWidgets.QTabWidget):
    """Two vector maps of a beam calibration: *Beam position error* (where the beam lands − where it
    was sent, scale, shear and third order, on a 9 × 9 grid) and *Fit residual* (measured − fitted at
    the fit's points; disabled when the calibration has none)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.error_plot, self.error_title, (self._field, self._vec, self._dots) = self._page("Beam position error")
        self.res_plot, self.res_title, (self._rfield, self._rvec, self._rdots) = self._page("Fit residual")
        self.setMinimumSize(300, 320)

    def _page(self, title):
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        lay.setContentsMargins(0, 2, 0, 0)
        label = QtWidgets.QLabel()
        label.setStyleSheet("color:#9aa")
        label.setWordWrap(True)
        plot = pg.PlotWidget()
        plot.setBackground((18, 18, 22))
        plot.setAspectLocked(True)
        plot.showGrid(x=True, y=True, alpha=0.25)
        plot.setLabel("bottom", "x (XCS)", "µm")
        plot.setLabel("left", "y (XCS)", "µm")
        field = pg.PlotDataItem(pen=pg.mkPen((150, 150, 170), width=1, style=QtCore.Qt.DashLine))
        vec = pg.PlotDataItem(pen=pg.mkPen((255, 120, 80), width=1.5), connect="pairs")
        dots = pg.ScatterPlotItem(symbol="o", size=3, pen=None, brush=pg.mkBrush(200, 200, 220))
        for it in (field, vec, dots):
            plot.addItem(it)
        lay.addWidget(label)
        lay.addWidget(plot, 1)
        self.addTab(w, title)
        return plot, label, (field, vec, dots)

    @staticmethod
    def _vectors(item, dots, x, d, length):
        mx = float(np.max(np.hypot(d[:, 0], d[:, 1]))) if len(d) else 0.0
        scale = length / mx if mx > 0 else 1.0
        seg = np.empty((2 * len(x), 2))
        seg[0::2], seg[1::2] = x, x + scale * d
        item.setData(seg[:, 0], seg[:, 1])
        dots.setData(pos=x)
        return mx, scale

    def set_result(self, res) -> None:
        h = (res.field_um or 1.0) / 2.0
        sq = np.array([[-h, -h], [h, -h], [h, h], [-h, h], [-h, -h]])
        u = np.linspace(-h, h, 9)
        gx, gy = np.meshgrid(u, u)
        x = np.column_stack([gx.ravel(), gy.ravel()])
        d = np.atleast_2d(res.to_bcs(x)) - x
        mx, scale = self._vectors(self._vec, self._dots, x, d, 0.1 * h)  # the largest: a tenth of the half field
        self._field.setData(sq[:, 0], sq[:, 1])
        self.error_title.setText(f"Where the beam lands − where it was sent (scale, shear, second and third order): largest "
                                 f"{mx * 1e3:.0f} nm, drawn × {scale:.3g}")
        self.error_plot.autoRange()
        rx, rd = getattr(res, "residual_xy_um", None), getattr(res, "residual_um", None)
        self._rfield.setData(sq[:, 0], sq[:, 1])
        if rx is None or rd is None or not len(rx):
            self._rvec.setData([], [])
            self._rdots.setData(pos=np.empty((0, 2)))
            self.res_title.setText("No fit residual kept with this calibration")
            self.setTabEnabled(1, False)
            self.residual_max_um = None
            return
        self.setTabEnabled(1, True)
        rx, rd = np.asarray(rx, float), np.asarray(rd, float)
        spacing = 2 * h / max(2.0, np.sqrt(len(rx)))
        rmx, rs = self._vectors(self._rvec, self._rdots, rx, rd, 1.5 * spacing)
        rms = float(np.sqrt(np.mean(np.sum(rd * rd, axis=1))))
        self.residual_max_um = rmx
        self.res_title.setText(f"Fit residual (measured − fitted) at {len(rx)} points: rms {rms * 1e3:.1f} nm, "
                               f"largest {rmx * 1e3:.1f} nm, drawn × {rs:.3g} – a pattern here is distortion "
                               f"the model does not hold"
                               + (f" (the left {res.skip_left_um:g} µm: left out)" if getattr(res, "skip_left_um", 0)
                                  else ""))
        self.res_plot.autoRange()


class BeamCalWindow(QtWidgets.QDialog):
    """``decided(bool)`` when the user accepts (True) or discards (False) a result;
    ``abortRequested`` from the Abort button."""

    decided = QtCore.Signal(bool)
    abortRequested = QtCore.Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Beam calibration")
        self.setModal(False)
        self.result = None
        self.awaiting = False

        self.header = QtWidgets.QLabel("–")
        self.header.setWordWrap(True)
        self.bar = QtWidgets.QProgressBar()
        self.bar.setRange(0, 0)
        self.step = QtWidgets.QLabel("")

        self.image = pg.GraphicsLayoutWidget()
        self.image.setBackground((18, 18, 22))
        self._vb = self.image.addViewBox()
        self._vb.setAspectLocked(True)
        self._vb.invertY(True)
        # the full image (e.g. 5000 x 5000): drawn downsampled to the screen, every pixel when zoomed in
        self._img = pg.ImageItem(axisOrder="row-major", autoDownsample=True)
        self._vb.addItem(self._img)
        self.image.setMinimumSize(320, 320)
        self.image_hint = QtWidgets.QLabel("Wheel: zoom · drag: pan · right click: View All")
        self.image_hint.setStyleSheet("color:#9aa")

        self.numbers = QtWidgets.QLabel()
        self.numbers.setTextFormat(QtCore.Qt.RichText)
        self.numbers.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        self.numbers.setAlignment(QtCore.Qt.AlignTop | QtCore.Qt.AlignLeft)

        self.maps = DistortionView()

        self.results = QtWidgets.QWidget()
        rl = QtWidgets.QGridLayout(self.results)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.addWidget(self.numbers, 0, 0)
        rl.addWidget(self.maps, 0, 1)
        rl.setColumnStretch(1, 1)
        self.results.hide()

        self.b_abort = QtWidgets.QPushButton("Abort")
        self.b_abort.clicked.connect(self.abortRequested)
        self.b_accept = QtWidgets.QPushButton("Accept")
        self.b_accept.setDefault(True)
        self.b_accept.clicked.connect(lambda: self._decide(True))
        self.b_discard = QtWidgets.QPushButton("Discard")
        self.b_discard.clicked.connect(lambda: self._decide(False))
        self.b_close = QtWidgets.QPushButton("Close")
        self.b_close.clicked.connect(self.close)
        bb = QtWidgets.QHBoxLayout()
        bb.addStretch(1)
        for b in (self.b_abort, self.b_discard, self.b_accept, self.b_close):
            bb.addWidget(b)

        top = QtWidgets.QHBoxLayout()
        il = QtWidgets.QVBoxLayout()
        il.addWidget(self.image, 1)
        il.addWidget(self.image_hint)
        top.addLayout(il, 1)
        top.addWidget(self.results, 1)
        lay = QtWidgets.QVBoxLayout(self)
        lay.addWidget(self.header)
        lay.addWidget(self.bar)
        lay.addWidget(self.step)
        lay.addLayout(top, 1)
        lay.addLayout(bb)
        self._buttons("running")
        self.resize(1250, 680)

    # ---------------------------------------------------------------- state
    def _buttons(self, mode: str) -> None:
        """running | ask (Accept / Discard) | done (Close)."""
        self.b_abort.setVisible(mode == "running")
        self.b_accept.setVisible(mode == "ask")
        self.b_discard.setVisible(mode == "ask")
        self.b_close.setVisible(mode != "ask")

    def start(self, position, condition, field_um: float, pixels: int) -> None:
        self.result = None
        self.awaiting = False
        z = position[2] if len(position) > 2 and position[2] is not None else None
        self.header.setText(f"<b>Beam calibration</b> at stage ({position[0]:.1f}, {position[1]:.1f}"
                            + (f", Z {z:.1f}" if z is not None else "") + f") µm · {condition.describe()} · field "
                            f"{field_um:.4g} µm · {pixels} × {pixels} px ({field_um / max(1, pixels) * 1e3:.0f} nm)")
        self.bar.setRange(0, 0)
        self.bar.show()
        self.step.setText("Moving to the grid sample, then imaging the whole field…")
        self.step.setStyleSheet("")
        self._img.clear()
        self.results.hide()
        self._buttons("running")

    def set_image(self, image, pixel_um) -> None:
        img = np.asarray(image, np.float32)
        lo, hi = np.percentile(img[:: max(1, img.shape[0] // 512), :: max(1, img.shape[1] // 512)], (0.5, 99.5))
        self._img.setImage(img, levels=(float(lo), float(hi)))
        self._vb.autoRange(padding=0)
        self.step.setText("Fitting the grid…")

    def set_fit_progress(self, fraction: float, text: str) -> None:
        """The grid fit's progress: the bar as a percentage, its stage."""
        self.bar.setRange(0, 1000)
        self.bar.setValue(int(round(1000 * min(1.0, max(0.0, float(fraction))))))
        self.step.setText(f"Fitting the grid: {text}…" if text and text != "done" else "Fitting the grid…")

    def failed(self, message: str) -> None:
        self.awaiting = False
        self.bar.setRange(0, 1)
        self.bar.setValue(0)
        self.step.setText(message)
        self.step.setStyleSheet("color:#f77")
        self._buttons("done")

    def show_result(self, res, ask: bool = True) -> None:
        """Show *res*; *ask*: wait for Accept / Discard (a refused result: *Use anyway* overrides)."""
        self.result = res
        self.bar.setRange(0, 1)
        self.bar.setValue(1)
        refused = getattr(res, "problem", None) is not None
        self.awaiting = bool(ask)
        self.b_accept.setText("Use anyway" if refused else "Accept")
        self.b_accept.setDefault(not refused)
        self.b_discard.setDefault(refused)
        if refused:
            self.step.setText(f"REFUSED: {res.problem}" + (" – Use anyway to override, Discard to stop"
                                                           if self.awaiting else ""))
            self.step.setStyleSheet("color:#f77")
        else:
            self.step.setText("Measured: Accept to keep it for this condition, Discard to drop it"
                              if self.awaiting else "measured")
            self.step.setStyleSheet("color:#5d5")
        self._fill(res)
        self.results.show()
        self._buttons("ask" if self.awaiting else "done")
        self.show()
        self.raise_()

    # ---------------------------------------------------------------- content
    def _fill(self, res) -> None:
        cond = res.condition.describe() if res.condition is not None else "?"
        self.numbers.setText(calibration_table(res)
                             + f"<p style='color:#9aa'>{cond} · field {res.field_um:.4g} µm · "
                               f"{res.pixels[0]} × {res.pixels[1]} px</p>")
        self.maps.set_result(res)

    # ---------------------------------------------------------------- actions
    def _decide(self, ok: bool) -> None:
        if not self.awaiting:
            return
        self.awaiting = False
        over = ok and getattr(self.result, "problem", None) is not None
        self.step.setText(("Used anyway (override): in use for this condition" if over
                           else "Accepted: in use for this condition") if ok else "Discarded")
        self.step.setStyleSheet("color:#5d5" if ok else "color:#fb4")
        self._buttons("done")
        self.decided.emit(bool(ok))
        self.close()  # decided (the run goes on, or the step stops): the window has done its job

    def cancel(self) -> None:
        if self.awaiting:
            self.awaiting = False
            self.step.setText("Aborted")
            self._buttons("done")

    def closeEvent(self, ev):  # noqa: N802
        if self.awaiting:
            self._decide(False)
        super().closeEvent(ev)
