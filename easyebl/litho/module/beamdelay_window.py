"""The beam delay window (Calibration → Beam delay…): the stored calibration, and its measurement on the
calibration grid (:mod:`easyebl.litho.beamdelay`).  *Save* keeps what *Measure* found; the schedule settings
say whether exposures and images use it."""
from __future__ import annotations

import time

import numpy as np
import pyqtgraph as pg
from PySide6 import QtCore, QtWidgets

from ..beamdelay import BeamDelayConfig, BeamDelayResult, beam_delay_us, image_lag_us

__all__ = ["BeamDelayWindow"]

_COLOURS = {"X": (255, 170, 60), "Y": (90, 180, 255)}


class BeamDelayWindow(QtWidgets.QDialog):
    """``measureRequested(BeamDelayConfig)``, ``abortRequested()``, ``saveRequested(summary)``;
    the measurement's thread emits ``progress`` and ``measured`` (the result or the exception)."""

    measureRequested = QtCore.Signal(object)
    abortRequested = QtCore.Signal()
    saveRequested = QtCore.Signal(object)
    progress = QtCore.Signal(float, str)
    measured = QtCore.Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Beam delay")
        self.setModal(False)
        self.result: BeamDelayResult | None = None
        self.measuring = False
        self._kept = False  # the result is saved

        intro = QtWidgets.QLabel(
            "How much later than the blanker the beam follows X / Y.<br>Bring the calibration grid under the beam, "
            "focus on it and set the contrast, then press <b>Measure</b> (a few seconds; the SEM is set to "
            "Slow scan 2, as for a run). The magnification does not matter.")
        intro.setWordWrap(True)
        self.pitch = QtWidgets.QDoubleSpinBox()
        self.pitch.setRange(0.2, 4.0)
        self.pitch.setDecimals(2)
        self.pitch.setValue(BeamDelayConfig().pitch_um)
        self.pitch.setSuffix(" µm")
        self.b_measure = QtWidgets.QPushButton("Measure")
        self.b_measure.clicked.connect(self._measure)
        self.b_abort = QtWidgets.QPushButton("Abort")
        self.b_abort.clicked.connect(self.abortRequested)
        top = QtWidgets.QHBoxLayout()
        top.addWidget(QtWidgets.QLabel("Grid pitch"))
        top.addWidget(self.pitch)
        top.addStretch(1)
        top.addWidget(self.b_abort)
        top.addWidget(self.b_measure)

        self.bar = QtWidgets.QProgressBar()
        self.bar.setRange(0, 1000)
        self.step = QtWidgets.QLabel("")
        self.step.setWordWrap(True)

        self.numbers = QtWidgets.QLabel()
        self.numbers.setTextFormat(QtCore.Qt.RichText)
        self.numbers.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        self.shift_plot = self._plot("Shift between forward and backward lines", "scan speed (nm/µs)", "shift (nm)")
        self.step_plot = self._plot("Detector after the blanker opens", "time (µs)", "signal")
        plots = QtWidgets.QHBoxLayout()
        plots.addWidget(self.shift_plot, 1)
        plots.addWidget(self.step_plot, 1)

        self.stored = QtWidgets.QLabel("")
        self.stored.setWordWrap(True)
        self.b_save = QtWidgets.QPushButton("Save")
        self.b_save.clicked.connect(self._save)
        self.b_close = QtWidgets.QPushButton("Close")
        self.b_close.clicked.connect(self.close)
        for b in (self.b_measure, self.b_abort, self.b_save, self.b_close):
            b.setAutoDefault(False)
        bottom = QtWidgets.QHBoxLayout()
        bottom.addWidget(self.stored, 1)
        bottom.addWidget(self.b_save)
        bottom.addWidget(self.b_close)

        lay = QtWidgets.QVBoxLayout(self)
        lay.addWidget(intro)
        lay.addLayout(top)
        lay.addWidget(self.bar)
        lay.addWidget(self.step)
        lay.addWidget(self.numbers)
        lay.addLayout(plots, 1)
        lay.addLayout(bottom)
        self.progress.connect(self._on_progress)
        self.measured.connect(self._on_measured)
        self.set_measuring(False)
        self.resize(900, 620)

    @staticmethod
    def _plot(title: str, x: str, y: str) -> pg.PlotWidget:
        p = pg.PlotWidget()
        p.setBackground((18, 18, 22))
        p.setTitle(title, size="10pt")
        p.setLabel("bottom", x)
        p.setLabel("left", y)
        p.showGrid(x=True, y=True, alpha=0.25)
        return p

    # ---------------------------------------------------------------- the stored calibration
    def set_stored(self, cal: dict | None) -> None:
        if not cal:
            self.stored.setText("<b>Stored:</b> never calibrated")
            return
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(cal["time"])) if "time" in cal else "?"
        self.stored.setText(f"<b>Stored:</b> beam delay <b>{beam_delay_us(cal):.2f} µs</b> (exposures), image lag "
                            f"<b>{image_lag_us(cal):.2f} µs</b> (beam + detector), measured {when}")

    def _save(self) -> None:
        if self.result is None:
            return
        cal = self.result.summary()
        self._kept = True
        self.b_save.setEnabled(False)
        self._say("Saved", "color:#5d5")
        self.saveRequested.emit(cal)
        self.set_stored(cal)

    # ---------------------------------------------------------------- measuring
    def _measure(self) -> None:
        self.measureRequested.emit(BeamDelayConfig(pitch_um=self.pitch.value()))

    def set_measuring(self, on: bool) -> None:
        self.measuring = on
        self.b_measure.setEnabled(not on)
        self.b_abort.setVisible(on)
        self.b_save.setEnabled(not on and self.result is not None and not self._kept)
        self.pitch.setEnabled(not on)
        self.bar.setVisible(on)
        if on:
            self.bar.setValue(0)
            self._say("Starting…", "")

    def _say(self, text: str, style: str) -> None:
        self.step.setText(text)
        self.step.setStyleSheet(style)

    def _on_progress(self, fraction: float, text: str) -> None:
        if self.measuring:
            self.bar.setValue(int(1000 * min(1.0, max(0.0, fraction))))
            self._say(text + "…", "")

    def _on_measured(self, res) -> None:
        if not isinstance(res, Exception):
            self.result, self._kept = res, False
        self.set_measuring(False)
        if isinstance(res, Exception):
            self._say(f"Not measured: {res}", "color:#f77")
            return
        if res.warnings:
            self._say("Check this result: " + "; ".join(res.warnings), "color:#fb4")
        else:
            self._say("Measured: Save keeps it", "color:#5d5")
        self._fill(res)

    def _fill(self, res: BeamDelayResult) -> None:
        def err(a):
            return np.hypot(a.error_us, res.detector_error_us)

        self.numbers.setText(
            "<table cellspacing='0' cellpadding='3'>"
            f"<tr><td>X delay</td><td><b>{res.x_us:.2f} ± {err(res.x):.2f} µs</b></td>"
            f"<td style='color:#9aa'>offset {1e3 * res.x.offset_um:+.0f} nm, fit within {res.x.misfit_us:.2f} µs</td></tr>"
            f"<tr><td>Y delay</td><td><b>{res.y_us:.2f} ± {err(res.y):.2f} µs</b></td>"
            f"<td style='color:#9aa'>offset {1e3 * res.y.offset_um:+.0f} nm, fit within {res.y.misfit_us:.2f} µs</td></tr>"
            f"<tr><td>Detector</td><td>{res.detector_us:.2f} ± {res.detector_error_us:.2f} µs</td>"
            f"<td style='color:#9aa'>taken out of X and Y · one output sample: {res.sample_us:.2g} µs</td></tr></table>")
        p = self.shift_plot.getPlotItem()
        p.clear()
        if p.legend is None:
            p.addLegend(offset=(10, 10))
        for name, a in (("X", res.x), ("Y", res.y)):
            c = _COLOURS[name]
            p.plot(1e3 * np.array(a.speeds), 1e3 * np.array(a.shifts_um), pen=None, symbol="o", symbolSize=8, symbolBrush=c, symbolPen=None, name=name)
            v = np.array([0.0, max(a.speeds)])
            p.plot(1e3 * v, 1e3 * (2 * a.delay_us * v + a.offset_um), pen=pg.mkPen(c, width=1.5))
        q = self.step_plot.getPlotItem()
        q.clear()
        t = res.step_t_us
        k = t <= max(20.0, 8 * res.detector_us)
        q.plot(t[k], res.step[k], pen=pg.mkPen((120, 220, 120), width=1.5))

    def closeEvent(self, ev):  # noqa: N802
        if self.measuring:
            self.abortRequested.emit()
        super().closeEvent(ev)
