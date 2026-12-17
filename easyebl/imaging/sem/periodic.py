"""Tool → Stage periodic error…: the curves of the X / Y drives' periodic error in use, and measuring them
(:mod:`easyebl.imaging.periodic`).

One plot per axis over one turn of the lead screw (1 mm of encoder): the curve in use, the points as they are
measured, the new curve, and where the stage is.  A new curve is put to use as soon as it is measured (and
the correction switched on), unless its points scatter too much: then the old one stays.  Only X and Y move; the
window is modal for the whole program while it measures.
"""
from __future__ import annotations

import os
import time

import numpy as np
import pyqtgraph as pg
from PySide6 import QtCore, QtWidgets

from ...gui.folders import documents_dir
from ...microscope.correction import AxisCorrection, StageCorrection
from .. import periodic as pe
from ..engine import SCAN_SPEEDS, speed_by_name
from .stage_analysis import PIXELS, SEMAnalysisRig, StageAnalysisRun, StageTool

__all__ = ["StagePeriodicDialog", "PeriodicRun"]

COLORS = {"X": "#4fc3f7", "Y": "#ff8a65"}
OFF_COLOR = "#8a8a8a"
#: the points of the first and the second turn
TURN_COLORS = ("#ffffff", "#ffd54f")
FRACTIONS = ("1", "1/2", "1/3", "1/4")


class PeriodicRun(StageAnalysisRun):
    """The measurement with the correction off; at the end the new curve in use and the correction on, or both as before."""

    def _work(self):
        st = self.rig.stage
        self.was = st.correcting
        try:
            st.set_correcting(False)
        except RuntimeError as e:
            self.finished.emit(None, str(e))
            return
        super()._work()

    def _analysis(self):
        return pe.PeriodicMeasurement(self.rig, self.cfg, self.reference, self.m, self.folder, self.info,
                                      self.event.emit).run()

    def _last_steps(self, out):
        return [("the new curve is not in use", lambda: self._use(out)) if out is not None else
                ("the correction is not as before", lambda: self._use(None))]

    def _use(self, new):
        st = self.rig.stage
        t = time.monotonic() + 30.0
        while st.busy and time.monotonic() < t:  # (stopped: still coming to rest)
            time.sleep(0.05)
        if new is not None:
            st.set_correction(new)
        st.set_correcting(new is not None or self.was)


class _AxisPlot(QtWidgets.QWidget):
    """One axis: the plot over one turn, and its numbers."""

    def __init__(self, axis: str, parent=None):
        super().__init__(parent)
        self.axis = axis
        self.plot = p = pg.PlotWidget()
        p.setLabel("left", f"{axis}: true − encoder (µm)")
        p.setLabel("bottom", f"{axis} encoder within one turn (µm)")
        p.showGrid(x=True, y=True, alpha=0.25)
        p.setMouseEnabled(x=False, y=False)
        p.setMenuEnabled(False)
        p.setXRange(0.0, pe.CYCLE_UM, padding=0.02)
        p.addLine(y=0.0, pen=pg.mkPen("#777", width=1))
        p.addLegend(offset=(-5, 2), colCount=4)
        self.now = pg.InfiniteLine(angle=90, pen=pg.mkPen("#66bb6a", width=1.5, style=QtCore.Qt.DotLine), label="stage",
                                   labelOpts={"position": 0.06, "color": "#66bb6a"})
        p.addItem(self.now)
        self.c_used = p.plot(pen=pg.mkPen(COLORS[axis], width=3), name="in use")
        self.c_new = p.plot(pen=pg.mkPen("#ffffff", width=1.5, style=QtCore.Qt.DashLine), name="new fit")
        self.dots = [p.plot(pen=None, symbol="o", symbolSize=8, symbolPen=pg.mkPen("#333"), symbolBrush=c, name=f"turn {k + 1}")
                     for k, c in enumerate(TURN_COLORS)]
        self.text = QtWidgets.QLabel()
        self.text.setWordWrap(True)
        self.text.setTextFormat(QtCore.Qt.RichText)
        self.text.setMinimumHeight(38)
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(p, 1)
        lay.addWidget(self.text)
        self.used: AxisCorrection | None = None
        self.on = False
        self.fit = None
        self.new_shown = False
        self._x = np.linspace(0.0, pe.CYCLE_UM, 401)

    @staticmethod
    def _amplitudes(waves) -> str:
        out = []
        for p, c, s in waves:
            h = int(round(pe.CYCLE_UM / p))
            name = FRACTIONS[h - 1] if 1 <= h <= len(FRACTIONS) else f"{p / 1000:.3g}"
            out.append(f"{name} mm: {np.hypot(c, s):.2f}")
        return ", ".join(out)

    def show_used(self, c: AxisCorrection | None, on: bool) -> None:
        self.used, self.on = c if c is not None and c.waves else None, on
        self._draw()

    def show_fit(self, fit, new: bool = False) -> None:
        """The points measured (None: none); *new*: with their curve, which is not in use."""
        self.fit, self.new_shown = fit, new
        self._draw()

    def _draw(self) -> None:
        self.c_used.setPen(pg.mkPen(COLORS[self.axis] if self.on else OFF_COLOR, width=3))
        y = np.empty(0) if self.used is None else np.array([self.used.error(v) for v in self._x])
        self.c_used.setData(self._x[:len(y)], y)
        seen = [y]
        x = e = np.empty(0)
        if self.fit is not None:
            x, e = np.array(self.fit.encoder_um), np.array(self.fit.error_um)
        turn = np.zeros(len(x), int) if not len(x) else np.minimum((x - x[0] + 1.0) // pe.CYCLE_UM, 1).astype(int)
        for k, d in enumerate(self.dots):
            d.setData(np.mod(x[turn == k], pe.CYCLE_UM), e[turn == k])
        waves = self.fit.waves if self.fit is not None and self.new_shown else ()
        n = np.array([AxisCorrection(waves).error(v) for v in self._x]) if waves and _valid(waves) else np.empty(0)
        self.c_new.setData(self._x[:len(n)], n)
        seen += [e, n]
        top = max([3.0] + [1.15 * float(np.abs(v).max()) for v in seen if len(v)])
        self.plot.setYRange(-top, 1.45 * top, padding=0.0)  # (room for the legend)
        t = (f"<b>{self.axis} in use:</b> no curve" if self.used is None else
             f"<b>{self.axis} {'in use' if self.on else 'curve (switched off)'}:</b> up to ± {self.used.largest_um():.1f} µm "
             f"({self._amplitudes(self.used.waves)} µm)")
        if self.fit is not None:
            t += f"<br><b>Measured:</b> {len(x)} of {pe.STEPS + 1} points"
            if self.fit.scatter_um is not None:
                t += f", off the curve by {self.fit.scatter_um:.2f} µm (1 σ)"
        self.text.setText(t)


def _valid(waves) -> bool:
    try:
        AxisCorrection(waves)
        return True
    except ValueError:
        return False


class StagePeriodicDialog(StageTool):
    TITLE, FOLDER = "Stage periodic error", "stage periodic error"

    def __init__(self, window, parent=None):
        super().__init__(window, parent)
        self.setWindowTitle(self.TITLE)
        self.resize(1120, 780)
        self._shown = object()  # the (correction, switch) drawn last

        self.sample = QtWidgets.QComboBox()
        self.sample.setToolTip("where it is measured: the surface 1 mm to each side must show detail (dirt, scratches), in focus – "
                               "not a regular grid")
        self.mag = QtWidgets.QComboBox()
        self.pixels = QtWidgets.QComboBox()
        for n in PIXELS:
            self.pixels.addItem(f"{n} × {n}", n)
        self.pixels.setCurrentIndex(PIXELS.index(1024))
        self.speed = QtWidgets.QComboBox()
        for s in SCAN_SPEEDS[:6]:
            self.speed.addItem(s.label(), s.name)
        self.speed.setCurrentIndex(self.speed.findData("Fast 2"))
        self.setup = QtWidgets.QGroupBox("Measurement")
        form = QtWidgets.QFormLayout(self.setup)
        form.addRow("Sample", self.sample)
        form.addRow("Magnification", self.mag)
        form.addRow("Image", self.pixels)
        form.addRow("Scan speed", self.speed)
        self.info = QtWidgets.QLabel()
        self.info.setWordWrap(True)

        self.p_img = pg.PlotWidget()
        self.p_img.setAspectLocked(True)
        self.p_img.hideAxis("left")
        self.p_img.hideAxis("bottom")
        self.p_img.setMenuEnabled(False)
        self.p_img.getViewBox().invertY(True)
        self.p_img.setMinimumHeight(250)
        self.img = pg.ImageItem(axisOrder="row-major")
        self.p_img.addItem(self.img)

        self.cb_correct = QtWidgets.QCheckBox("Correct X/Y")
        self.cb_correct.setToolTip("the same switch as in the Stage group's Advanced…: the curves are used in every X / Y move and every position "
                                   "shown.  A schedule switches it by its own setting while it runs")
        self.cb_correct.toggled.connect(self._switch)
        self.l_curve = QtWidgets.QLabel()
        self.l_curve.setWordWrap(True)
        self.b_clear = QtWidgets.QPushButton("Clear")
        self.b_clear.setToolTip("forget the curves in use: X and Y as the encoders read")
        self.b_load = QtWidgets.QPushButton("Load…")
        self.b_load.setToolTip("use saved curves")
        self.b_save = QtWidgets.QPushButton("Save…")
        self.b_save.setToolTip("save the curves in use to a file")
        self.b_clear.clicked.connect(lambda: self.clear())
        self.b_load.clicked.connect(lambda: self.load())
        self.b_save.clicked.connect(lambda: self.save())
        curve = QtWidgets.QGroupBox("Correction")
        cl = QtWidgets.QVBoxLayout(curve)
        cl.addWidget(self.cb_correct)
        cl.addWidget(self.l_curve)
        row = QtWidgets.QHBoxLayout()
        for b in (self.b_clear, self.b_load, self.b_save):
            row.addWidget(b)
        cl.addLayout(row)

        self.axes = {a: _AxisPlot(a) for a in "XY"}
        plots = QtWidgets.QVBoxLayout()
        for w in self.axes.values():
            plots.addWidget(w, 1)

        self.status = QtWidgets.QLabel()
        self.status.setWordWrap(True)
        self.bar = QtWidgets.QProgressBar()
        self.bar.setRange(0, 2 * (pe.STEPS + 1))
        self.bar.setFormat("")
        self.b_start = QtWidgets.QPushButton("Measure…")
        self.b_start.setToolTip("measure X, then Y; the new curves are put to use right away")
        self.b_start.clicked.connect(lambda: self.start())
        self.b_abort = QtWidgets.QPushButton("Stop")
        self.b_abort.setToolTip("stop the stage where it is; the curves in use stay")
        self.b_abort.setStyleSheet("QPushButton:enabled{background:#c62828;color:white;font-weight:bold}")
        self.b_abort.clicked.connect(self.abort)
        self.b_folder = QtWidgets.QPushButton("Open folder")
        self.b_folder.clicked.connect(self.open_folder)
        for b in (self.b_start, self.b_abort, self.b_folder, self.b_clear, self.b_load, self.b_save):
            b.setAutoDefault(False)
        side = QtWidgets.QWidget()
        side.setFixedWidth(310)
        sl = QtWidgets.QVBoxLayout(side)
        sl.setContentsMargins(0, 0, 0, 0)
        sl.addWidget(curve)
        sl.addWidget(self.setup)
        sl.addWidget(self.info)
        sl.addWidget(self.p_img, 1)
        mid = QtWidgets.QHBoxLayout()
        mid.addWidget(side)
        mid.addLayout(plots, 1)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(self.b_start)
        row.addWidget(self.b_abort)
        row.addWidget(self.b_folder)
        row.addWidget(self.bar, 1)
        lay = QtWidgets.QVBoxLayout(self)
        lay.addLayout(mid, 1)
        lay.addWidget(self.status)
        lay.addLayout(row)
        for w in (self.sample, self.mag, self.pixels, self.speed):
            w.currentIndexChanged.connect(self._describe)
        self._t0 = 0.0
        self.timer = QtCore.QTimer(self)
        self.timer.setInterval(300)
        self.timer.timeout.connect(self._sync)
        self.refresh()

    # ---------------------------------------------------------------- what is in use
    def refresh(self) -> None:
        self._fill(self.sample, self.mag, 100)
        self._describe()
        self._sync()

    def showEvent(self, ev):  # noqa: N802
        self.timer.start()
        super().showEvent(ev)

    def hideEvent(self, ev):  # noqa: N802
        self.timer.stop()
        super().hideEvent(ev)

    def _sync(self) -> None:
        """The curves, the switch and the stage's place as they are now."""
        st = self.window_._stage()
        c, on = (None, False) if st is None else (st.correction, st.correcting)
        if self.run is None and self._shown != (c, on):
            self._shown = (c, on)
            for a, w in self.axes.items():
                w.show_used(None if c is None else c.axes.get(a), on)
            self.cb_correct.blockSignals(True)
            self.cb_correct.setChecked(on)
            self.cb_correct.blockSignals(False)
            self.l_curve.setText("No curves: nothing is corrected." if c is None else
                                 "Curves in use" * on + "Curves known, not used" * (not on)
                                 + (f", measured {c.measured}." if c.measured else "."))
            self._buttons()
        for a, w in self.axes.items():
            e = None if st is None else st.encoder.get(a)
            w.now.setVisible(e is not None)
            if e is not None:
                w.now.setValue(float(e) % pe.CYCLE_UM)

    def _cannot_change(self) -> str | None:
        st = self.window_._stage()
        if st is None:
            return "the stage is not connected"
        if self.window_.run_lock:
            return "a lithography schedule is running"
        if self.run is not None:
            return "the measurement is running"
        if st.busy:
            return "the stage is moving"
        return None

    def _use(self, correction, on: bool, done: str) -> bool:
        """Put *correction* to use (None: none) and keep it in the settings; *done*: what to say."""
        why = self._cannot_change()
        if why is None:
            st = self.window_._stage()
            try:
                st.set_correction(correction)
                st.set_correcting(on and correction is not None)
            except RuntimeError as e:
                why = str(e)
        if why is not None:
            self.status.setText(f"Not changed: {why}.")
            self._shown = object()
            self._sync()
            return False
        self._keep()
        self.status.setText(done)
        self.window_.notify(f"{self.TITLE}: {done}")
        self._sync()
        return True

    def _keep(self) -> None:
        """What the stage uses now: into the microscope's settings."""
        st, s = self.window_._stage(), self.window_.bundle.settings
        s.stage_correction = None if st.correction is None else st.correction.to_dict()
        s.stage_correcting = st.correcting
        try:
            s.save()
        except OSError as e:
            self.window_.notify(f"{self.TITLE}: the settings were not saved ({e})")

    def _switch(self, on: bool) -> None:
        st = self.window_._stage()
        self._use(None if st is None else st.correction, on,
                  "The correction is " + ("on" if on else "off") + ": positions shifted, align the chip again.")

    def _sure(self, text: str) -> bool:
        return QtWidgets.QMessageBox.question(self, self.TITLE, text) == QtWidgets.QMessageBox.Yes

    def clear(self, confirm: bool = True) -> bool:
        if confirm and not self._sure("Forget the curves in use?  X and Y are then as the encoders read; positions shift, and the "
                                      "chip must be aligned again.\n\n(Save… keeps them in a file.)"):
            return False
        self._points(None)
        return self._use(None, False, "The curves are cleared: X and Y as the encoders read.")

    def _curve_folder(self) -> str:
        d = os.path.join(documents_dir(), "easyEBL", self.FOLDER)
        try:
            os.makedirs(d, exist_ok=True)
        except OSError:
            return documents_dir()
        return d

    def save(self, path: str | None = None) -> bool:
        st = self.window_._stage()
        c = None if st is None else st.correction
        if c is None:
            return False
        if path is None:
            name = "periodic error " + (c.measured or time.strftime("%Y-%m-%d")).replace(":", "") + ".json"
            path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "Save the periodic error curves",
                                                            os.path.join(self._curve_folder(), name), "Curves (*.json)")
            if not path:
                return False
        try:
            pe.save_curve(path, c)
        except OSError as e:
            self.status.setText(f"Not saved: {e}")
            return False
        self.status.setText(f"Saved: {path}")
        return True

    def load(self, path: str | None = None, confirm: bool = True) -> bool:
        if path is None:
            path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Load periodic error curves", self._curve_folder(),
                                                            "Curves (*.json)")
            if not path:
                return False
        try:
            c = pe.load_curve(path)
        except (OSError, ValueError) as e:
            self.status.setText(f"Not loaded: {e}")
            return False
        if confirm and not self._sure(f"Use these curves ({c.describe()}, measured {c.measured or 'at an unknown time'})?\n\nThey fit "
                                      "only if X and Y were not turned by hand with the stage controller off since then: if so, "
                                      "measure again instead.  Positions shift: align the chip again."):
            return False
        self._points(None)
        return self._use(c, True, f"Curves loaded and in use: {os.path.basename(path)}.  Align the chip again.")

    def _points(self, fits, new: bool = False) -> None:
        for a, w in self.axes.items():
            w.show_fit((fits or {}).get(a), new)

    # ---------------------------------------------------------------- measuring
    def config(self) -> pe.PeriodicConfig:
        return pe.PeriodicConfig(float(self.mag.currentData()), int(self.pixels.currentData()), self.speed.currentData())

    def _program(self) -> tuple:
        """(config, the sample's place as the encoders read (µm), range (x0, x1, y0, y1), s about); ValueError: cannot."""
        cfg, st = self.config(), self.window_._stage()
        cfg.validate(self._field_um(cfg.magnification))
        at = self.sample.currentData()
        if st is None:
            raise ValueError("the stage is not connected")
        ref = tuple(st.encoder.get(a) if at is None else st.to_encoder(a, v) for a, v in zip("XY", at or (None, None)))
        if None in ref:
            raise ValueError("the stage position is not known")
        lo, hi = pe.travel(st.backlash_um)
        one = 4.0 + cfg.pixels ** 2 * speed_by_name(cfg.speed).dwell_s * 1.2
        return cfg, ref, (ref[0] + lo, ref[0] + hi, ref[1] + lo, ref[1] + hi), one * 2 * (pe.STEPS + 1)

    def _describe(self, *_) -> None:
        if self.run is not None:
            return
        try:
            _cfg, _ref, (x0, x1, y0, y1), secs = self._program()
            t = (f"{pe.STEPS + 1} images along X, then Y, over {pe.CYCLES} turns: roughly {max(1, round(secs / 60))} min.\n"
                 f"The stage moves within X {x0:.0f} … {x1:.0f}, Y {y0:.0f} … {y1:.0f} µm; Z, T and R stay.")
        except ValueError as e:
            t = f"Not ready: {e}."
        self.info.setText(t)
        self._buttons()

    def _buttons(self) -> None:
        on = self.run is not None
        st = self.window_._stage()
        known = st is not None and st.correction is not None
        self.setup.setEnabled(not on)
        self.b_start.setEnabled(not on)
        self.b_abort.setEnabled(on)
        self.b_folder.setEnabled(self.folder is not None and os.path.isdir(self.folder))
        self.cb_correct.setEnabled(known and not on)
        self.b_clear.setEnabled(known and not on)
        self.b_save.setEnabled(known and not on)
        self.b_load.setEnabled(st is not None and not on)

    def start(self, confirm: bool = True) -> bool:
        why = self.problem()
        try:
            cfg, ref, (x0, x1, y0, y1), secs = self._program()
            if why is None and min(x0, y0) < 0:
                why = "the stage would go below 0"
        except ValueError as e:
            why = why or str(e)
        if why is not None:
            self.status.setText(f"Not started: {why}.")
            return False
        w = self.window_
        sem, st = w.bundle.sem, w._stage()
        if confirm:
            beam = "" if sem.state.get("hv_on") is not False else "\n\nThe high voltage is OFF: there will be no image."
            if not self._sure(f"The stage will move by itself for about {max(1, round(secs / 60))} min, within\n"
                              f"X {x0:.0f} … {x1:.0f} µm, Y {y0:.0f} … {y1:.0f} µm (Z, T and R stay).\n\n"
                              "Is this range free at the present Z and tilt, the beam on and the sample in focus at "
                              f"×{cfg.magnification:g}?\n\nThe new curves are used right away: align the chip again "
                              f"afterwards.{beam}"):
                return False
        self.folder = os.path.join(self._curve_folder(), time.strftime("%Y%m%d_%H%M%S"))
        info = {"sample": self.sample.currentText(), "approach_um": st.backlash_um, "encoder": dict(st.encoder),
                "curves_before": None if st.correction is None else st.correction.to_dict()}
        mirror = np.diag([-1.0 if w.stage_mirror[0] else 1.0, -1.0 if w.stage_mirror[1] else 1.0])
        self.before: StageCorrection | None = st.correction
        self._fits: dict = {}
        self._points(None)
        self.bar.setValue(0)
        self._t0 = time.monotonic()
        rig = SEMAnalysisRig(w.engine, st, cfg, getattr(w.bundle, "link", None))
        self.run = PeriodicRun(rig, sem, w.field_scale, cfg, ref, mirror, self.folder, None, info, None, self)
        self.run.event.connect(self._event)
        self.run.finished.connect(self._finished)
        self._set_modal(True)
        self._buttons()
        self.status.setText("Starting: the stage goes to the sample")
        w.notify(f"{self.TITLE}: measuring ({self.folder})")
        self.run.start()
        return True

    def _event(self, kind: str, d) -> None:
        if kind == "step":
            i, n = d["index"], d["n"]
            self.bar.setMaximum(n)
            self.bar.setValue(i)
            left = ""
            if i == 0:
                self._t0 = time.monotonic()
            elif i >= 4:
                s = (time.monotonic() - self._t0) / i * (n - i)
                left = f", about {s / 60:.0f} min left" if s >= 90 else ", about a minute left" if s >= 30 else ", nearly done"
            self.status.setText(f"Measuring {d['axis']}: image {i % (n // 2) + 1} of {n // 2}{left}")
        elif kind == "fit":
            self._fits[d["axis"]] = d["fit"]
            self.axes[d["axis"]].show_fit(d["fit"], True)
        elif kind == "image":
            a = np.asarray(d["image"], float)
            k = max(1, a.shape[0] // 512)
            a = a[::k, ::k]
            lo, hi = np.percentile(a, (1, 99))
            self.img.setImage(a, levels=(float(lo), float(hi) if hi > lo else float(lo) + 1.0))

    def _finished(self, new, why: str) -> None:
        self.run = None
        self._set_modal(False)
        st = self.window_._stage()
        used = new is not None and st is not None and st.correction == new
        if used:
            self._keep()
            self.bar.setValue(self.bar.maximum())
            t = f"<b style='color:#2e7d32'>New curves in use</b>: {new.describe()}."
            if self.before:
                g = np.linspace(0.0, pe.CYCLE_UM, 100, endpoint=False)
                d = ", ".join(f"{a} up to {max(abs(new.axes[a].error(v) - self.before.axes[a].error(v)) for v in g):.1f} µm"
                              for a in "XY" if a in self.before.axes)
                t += f"  Different from the ones before by {d}."
            t += "  Align the chip again." + (f"  But: {why}." if why else "")
        else:
            t = ("Stopped" if why == "aborted" else f"<b style='color:#c62828'>Not measured</b>: {why}".rstrip(".")) + ".  "
            t += "The curves before stay." if st is not None and st.correction is not None else "Nothing is corrected."
        self._points(self._fits, not used)
        self._shown = object()
        self._sync()
        self._buttons()
        self._describe()
        self.status.setText(t)
        self.window_.notify(f"{self.TITLE}: " + ("new curves in use, " + new.describe() if used else why))
