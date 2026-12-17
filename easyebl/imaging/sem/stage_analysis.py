"""Tool → Stage analysis… and Stage backlash check…: the windows, and the analysis (:mod:`easyebl.imaging.stage_analysis`) on the SEM window's
imaging engine and the microscope's stage.

Only X and Y move.  The run is a worker thread; the window is modal for the whole program meanwhile (nothing
else may move the stage or change the magnification) with a live image, the offset found so far and *Abort*.
Afterwards the stage is back at the sample's position (not after *Abort*: it stays where it stopped), the motors are released
and the magnification is as before.
"""
from __future__ import annotations

import concurrent.futures
import os
import threading
import time

import numpy as np
import pyqtgraph as pg
from PySide6 import QtCore, QtGui, QtWidgets

from ...gui.folders import documents_dir
from ..engine import SCAN_SPEEDS, speed_by_name
from ..stage_analysis import (NAMES, TESTS, AnalysisCancelled, AnalysisConfig, AnalysisError, AnalysisRig,
                              CheckConfig, StageAnalysis, check_plan, estimate_s, plan, summary_text, travel)

__all__ = ["SEMAnalysisRig", "StageAnalysisRun", "StageAnalysisDialog", "StageCheckDialog", "StageTool", "save_png"]

PIXELS = (512, 1024, 2048)
TIPS = {
    "noise": "images without any movement, at the start and at the end: the resolution and the drift",
    "scale": "a 3 × 3 grid of shifts: the true movement per encoder µm",
    "reversal": "the same position reached from both sides (the backlash), and how far an approach has to be to take it up",
    "small": "steps of 2 … 50 µm, forwards and after a reversal",
    "creep": "images over 20 s after a stop with the motors on, then after they are released",
    "returns": "away by 10 µm … the longest trip and back, as easyEBL moves the stage now",
    "strategies": "the same trips with different ways of arriving, in random order: approach distance and direction, X and Y "
                  "together or one after the other, the motors held or released",
}


def save_png(path: str, image: np.ndarray) -> dict:
    """*image* as a 16 bit gray PNG over its whole range (noted: ``scale`` = (black, white))."""
    a = np.asarray(image, float)
    lo, hi = float(a.min()), float(a.max())
    u = np.ascontiguousarray(np.rint((a - lo) / ((hi - lo) or 1.0) * 65535.0).astype(np.uint16))
    q = QtGui.QImage(u.data, u.shape[1], u.shape[0], 2 * u.shape[1], QtGui.QImage.Format_Grayscale16)
    if not q.save(path + ".png"):
        raise OSError(f"cannot write {path}.png")
    return {"scale": [lo, hi]}


class SEMAnalysisRig(AnalysisRig):
    """Images with the SEM window's engine (the full field, scan rotation 0), single straight moves of the stage."""

    def __init__(self, engine, stage, cfg: AnalysisConfig, link=None):
        self.engine, self.stage, self.cfg, self.link = engine, stage, cfg, link
        self.cancelled = threading.Event()

    def cancel(self) -> None:
        self.cancelled.set()
        try:
            self.stage.stop()
        except Exception:  # noqa: BLE001
            pass

    def check(self):
        if self.cancelled.is_set():
            raise AnalysisCancelled("aborted")

    def sleep(self, s):
        if self.cancelled.wait(s):
            raise AnalysisCancelled("aborted")

    def read_xy(self):
        self.stage.refresh(("X", "Y")).result(30)
        x, y = self.stage.positions.get("X"), self.stage.positions.get("Y")
        if x is None or y is None:
            raise AnalysisError("the stage position is not known")
        return float(x), float(y)

    def move(self, x, y, hold):
        self._wait(dict(approach=False, free=not hold), x, y)

    def go(self, x, y):
        self._wait({}, x, y)  # as everything in easyEBL moves the stage

    def _wait(self, how, x, y):
        self.check()
        fut = self.stage.move({a: float(v) for a, v in (("X", x), ("Y", y)) if v is not None}, **how)
        try:
            fut.result(self.stage.move_timeout_s + 60)
        except concurrent.futures.CancelledError:
            raise AnalysisCancelled("the stage was stopped") from None
        except Exception:
            self.check()  # (Abort stops the stage: the move fails)
            raise
        self.check()

    def free(self):
        self.stage.free_motors(("X", "Y"))

    def image(self):
        import contextlib

        self.check()
        e, n = self.engine, int(self.cfg.pixels)
        geo = dict(nx=n, ny=n, center_um=(0.0, 0.0), rotation_rad=0.0)
        w = float(e.calibration.field_size_um)
        w = min(w, float(e.capture_width(w, speed=self.cfg.speed, **geo)))
        if w <= 0:
            raise AnalysisError("no scan fits the deflection range")
        poller = getattr(self.link, "_poller", None)
        with poller.held() if poller is not None else contextlib.nullcontext():
            f = e.capture(frames=1, width_um=w, speed=self.cfg.speed, narrow=True, **geo)
            t0 = time.monotonic()
            limit = 60.0 + 10.0 * n * n * speed_by_name(self.cfg.speed).dwell_s
            while True:
                try:
                    frame = f.result(0.1)
                    break
                except concurrent.futures.TimeoutError:
                    if self.cancelled.is_set():
                        e.stop()
                        raise AnalysisCancelled("aborted") from None
                    if time.monotonic() - t0 > limit:
                        e.stop()
                        raise AnalysisError("the image was not taken") from None
            e.stop()
        return frame.image, tuple(float(v) for v in frame.config.pixel_size_um)

    def save_image(self, path, image):
        return save_png(path, image)


class StageAnalysisRun(QtCore.QObject):
    """The analysis on a worker thread, with what comes before (the sample, the magnification) and after."""

    event = QtCore.Signal(str, object)
    finished = QtCore.Signal(object, str)  # summary | None, error text

    def __init__(self, rig, sem, field_scale, cfg, reference, stage_move, folder, toward, info, trials, parent=None):
        super().__init__(parent)
        self.rig, self.sem, self.field_scale, self.cfg = rig, sem, field_scale, cfg
        self.reference, self.m, self.folder = reference, stage_move, folder
        self.toward, self.info, self.trials = toward, info, trials
        self.thread_ = threading.Thread(target=self._work, name="stage-analysis", daemon=True)

    def start(self):
        self.thread_.start()

    def cancel(self):
        self.rig.cancel()

    def _magnification(self, mag):
        got = self.sem.set_magnification(int(mag)).result(60)
        if self.field_scale is not None:
            self.field_scale.apply()
        if int(round(got or 0)) != int(mag):
            raise AnalysisError(f"the magnification is ×{got}, not ×{mag:g}")

    def _arrive(self):
        self.rig.go(*self.reference)

    def _analysis(self):
        return StageAnalysis(self.rig, self.cfg, self.reference, self.m, self.folder, self.toward,
                             float(self.rig.engine.calibration.field_size_um), self.info, on_event=self.event.emit,
                             trials=self.trials).run()

    def _last_steps(self, out) -> list:
        """[(what went wrong when it fails, f)] at the very end, *out*: the result."""
        return []

    def _work(self):
        out, why, before = None, "", None
        say = lambda t: self.event.emit("log", {"text": t})  # noqa: E731
        try:
            self.sem.refresh(("MAG",)).result(30)
            before = self.sem.magnification()
            say(f"magnification ×{self.cfg.magnification:g}")
            self._magnification(self.cfg.magnification)
            say("the stage goes to the sample")
            self._arrive()
            out = self._analysis()
        except BaseException as e:  # noqa: BLE001 - shown in the window
            out = getattr(e, "summary", None)
            why = "aborted" if isinstance(e, AnalysisCancelled) else f"{type(e).__name__}: {e}"
        problems = []
        steps = [("the motors were not released", self.rig.free)]
        if not self.rig.cancelled.is_set():
            steps.insert(0, ("the stage is not back at the sample", self._arrive))
        if before:
            steps.append((f"the magnification is not back at ×{before:g}", lambda: self._magnification(before)))
        steps += self._last_steps(out)
        for text, fn in steps:
            try:
                fn()
            except BaseException as e:  # noqa: BLE001 - all of them are tried
                problems.append(f"{text} ({type(e).__name__}: {e})")
        why = "; ".join([why] * bool(why) + problems)
        try:
            self.finished.emit(out, why)
        except RuntimeError:  # the window is gone
            pass


class StageTool(QtWidgets.QDialog):
    """What the windows that move the stage by themselves share.  *window*: the SEM window (its engine, bundle and stage
    mirror); ``run``: the :class:`StageAnalysisRun` in progress."""

    def __init__(self, window, parent=None):
        super().__init__(parent)
        self.window_ = window
        self.run: StageAnalysisRun | None = None
        self.folder: str | None = None

    def _fill(self, sample, mag, default: float) -> tuple:
        """The stage positions into the combo *sample* (the Faraday cup first), the magnifications into *mag* once; the
        Stage center."""
        from ...litho.settings import LithoSettings
        from ...microscope import MAGNIFICATIONS

        s = LithoSettings.shared()
        at = sample.currentText()
        sample.blockSignals(True)
        sample.clear()
        for p in sorted(s.stage_positions, key=lambda p: p.role != "faraday"):
            if p.role != "centre" and (p.x or p.y):
                sample.addItem(p.name, (float(p.x), float(p.y)))
        sample.addItem("Where the stage is now", None)
        sample.setCurrentIndex(max(0, sample.findText(at)))
        sample.blockSignals(False)
        if not mag.count():
            mag.blockSignals(True)  # (the caller describes it when all is filled)
            for m in MAGNIFICATIONS:
                if m <= 1000:
                    mag.addItem(f"×{m:g}", m)
            mag.setCurrentIndex(max(0, mag.findData(default)))
            mag.blockSignals(False)
        return tuple(float(v) for v in s.stage_centre)

    def _field_um(self, mag: float) -> float:
        fs = getattr(self.window_, "field_scale", None)
        return float(fs.k_um) / mag if fs is not None else 1000.0

    def problem(self) -> str | None:
        """Why it cannot start now."""
        w = self.window_
        b = w.bundle
        st = w._stage()
        if st is None or getattr(b, "sem", None) is None:
            return "the microscope and its stage are not connected"
        if w.run_lock:
            return "a lithography schedule is running"
        if st.busy:
            return "the stage is moving"
        if w.align_run is not None or (w.busy is not None and not w.busy.is_done):
            return "the SEM window is busy"
        if w.engine.handle.manager.lease is not None:
            return f"the scan DAQ is in use by {w.engine.handle.manager.lease.owner}"
        return None

    def _set_modal(self, on: bool) -> None:
        """Modal for the whole program while the stage moves by itself (a shown window has to be shown again)."""
        shown = self.isVisible()
        if shown:
            self.hide()
        self.setWindowModality(QtCore.Qt.ApplicationModal if on else QtCore.Qt.NonModal)
        if shown:
            self.show()

    def abort(self) -> None:
        if self.run is not None:
            self.b_abort.setEnabled(False)
            self.status.setText("Aborting: the stage stops")
            self.run.cancel()

    def open_folder(self) -> None:
        if self.folder:
            QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(self.folder))

    def reject(self):  # Esc, the close button: not while it runs
        if self.run is None:
            super().reject()

    def closeEvent(self, ev):  # noqa: N802
        if self.run is not None:
            ev.ignore()
        else:
            super().closeEvent(ev)


class StageAnalysisDialog(StageTool):
    """*window*: the SEM window (its engine, bundle and stage mirror)."""

    TITLE, FOLDER = "Stage analysis", "stage analysis"

    def __init__(self, window, parent=None):
        super().__init__(window, parent)
        self.summary: dict | None = None
        self._last = ""  # the last error or result line
        self.setWindowTitle(self.TITLE)
        self.resize(1080, 760)

        self.sample = QtWidgets.QComboBox()
        self.sample.setToolTip("where the images are taken: one clear feature that does not repeat, e.g. the Faraday cup")
        self.mag = QtWidgets.QComboBox()
        self.pixels = QtWidgets.QComboBox()
        for n in PIXELS:
            self.pixels.addItem(f"{n} × {n}", n)
        self.pixels.setCurrentIndex(PIXELS.index(1024))
        self.speed = QtWidgets.QComboBox()
        for s in SCAN_SPEEDS[:6]:
            self.speed.addItem(s.label(), s.name)
        self.speed.setCurrentIndex(self.speed.findData("Fast 2"))
        self.repeats = QtWidgets.QSpinBox()
        self.repeats.setRange(1, 100)
        self.repeats.setValue(5)
        self.repeats.setToolTip("how often each trip and each way of arriving is measured: 5 tells large differences, 20 small ones")
        self.longest = QtWidgets.QDoubleSpinBox()
        self.longest.setRange(0.1, 50.0)
        self.longest.setDecimals(1)
        self.longest.setSuffix(" mm")
        self.longest.setValue(5.0)
        self.longest.setToolTip("the longest trip away from the sample in X and in Y, towards the Stage center")
        self.images = QtWidgets.QCheckBox("Save every image")
        self.images.setChecked(True)
        self.form = form = QtWidgets.QFormLayout()
        form.addRow("Sample", self.sample)
        form.addRow("Magnification", self.mag)
        form.addRow("Image", self.pixels)
        form.addRow("Scan speed", self.speed)
        form.addRow("Repeats", self.repeats)
        form.addRow("Longest trip", self.longest)
        form.addRow(self.images)
        self.tests_box = box = QtWidgets.QGroupBox("Tests")
        v = QtWidgets.QVBoxLayout(box)
        self.tests: dict = {}
        for key, name in TESTS.items():
            c = QtWidgets.QCheckBox(name)
            c.setChecked(True)
            c.setToolTip(TIPS[key])
            c.toggled.connect(self._describe)
            v.addWidget(c)
            self.tests[key] = c
        self.info = QtWidgets.QLabel()
        self.info.setWordWrap(True)
        self.setup = QtWidgets.QWidget()
        left = QtWidgets.QVBoxLayout(self.setup)
        left.setContentsMargins(0, 0, 0, 0)
        left.addLayout(form)
        left.addWidget(box)

        self.p_img = pg.PlotWidget()
        self.p_img.setAspectLocked(True)
        self.p_img.hideAxis("left")
        self.p_img.hideAxis("bottom")
        self.img = pg.ImageItem(axisOrder="row-major")
        self.p_img.getViewBox().invertY(True)
        self.p_img.addItem(self.img)
        self.p_off = pg.PlotWidget()
        self.p_off.setLabel("left", "True − encoder position (µm)")
        self.p_off.setLabel("bottom", "Time (min)")
        self.p_off.showGrid(x=True, y=True, alpha=0.3)
        self.p_off.addLegend(offset=(5, 5))
        self.c_x = self.p_off.plot(pen=None, symbol="o", symbolSize=5, symbolPen=None, symbolBrush="#4fc3f7", name="X")
        self.c_y = self.p_off.plot(pen=None, symbol="o", symbolSize=5, symbolPen=None, symbolBrush="#ff8a65", name="Y")
        self.points: list = []
        self.text = QtWidgets.QPlainTextEdit()
        self.text.setReadOnly(True)
        self.text.setStyleSheet("font-family:Consolas")
        self.text.setPlaceholderText("The results come here.")
        right = QtWidgets.QSplitter(QtCore.Qt.Vertical)
        top = QtWidgets.QSplitter(QtCore.Qt.Horizontal)
        top.addWidget(self.p_img)
        top.addWidget(self.p_off)
        top.setSizes([320, 460])
        right.addWidget(top)
        right.addWidget(self.text)
        right.setSizes([330, 300])

        self.bar = QtWidgets.QProgressBar()
        self.bar.setFormat("")
        self.status = QtWidgets.QLabel()
        self.status.setWordWrap(True)
        self.b_start = QtWidgets.QPushButton("Start…")
        self.b_start.clicked.connect(lambda: self.start())
        self.b_abort = QtWidgets.QPushButton("Abort")
        self.b_abort.setStyleSheet("QPushButton:enabled{background:#c62828;color:white;font-weight:bold}")
        self.b_abort.clicked.connect(self.abort)
        self.b_folder = QtWidgets.QPushButton("Open folder")
        self.b_folder.clicked.connect(self.open_folder)
        for b in (self.b_start, self.b_abort, self.b_folder):
            b.setAutoDefault(False)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(self.b_start)
        row.addWidget(self.b_abort)
        row.addWidget(self.b_folder)
        row.addWidget(self.bar, 1)
        side = QtWidgets.QVBoxLayout()
        side.addWidget(self.setup)
        side.addWidget(self.info)
        side.addStretch(1)
        mid = QtWidgets.QHBoxLayout()
        mid.addLayout(side)
        mid.addWidget(right, 1)
        lay = QtWidgets.QVBoxLayout(self)
        lay.addLayout(mid, 1)
        lay.addWidget(self.status)
        lay.addLayout(row)
        self.setup.setFixedWidth(270)
        self.info.setFixedWidth(270)
        for w in (self.sample, self.mag, self.pixels, self.speed):
            w.currentIndexChanged.connect(self._describe)
        for w in (self.repeats, self.longest):
            w.valueChanged.connect(self._describe)
        self._t0 = 0.0
        self._total = 0.0
        self._done_s: list = []  # the estimate of each trial, added up
        self.refresh()

    # ---------------------------------------------------------------- the set-up
    def refresh(self) -> None:
        """The stage positions and the magnifications now."""
        self.centre = self._fill(self.sample, self.mag, 100)
        self._describe()

    def config(self) -> AnalysisConfig:
        st = self.window_._stage()
        return AnalysisConfig(tests=tuple(k for k, c in self.tests.items() if c.isChecked()),
                              repeats=self.repeats.value(), max_travel_um=1000.0 * self.longest.value(),
                              magnification=float(self.mag.currentData()), pixels=int(self.pixels.currentData()),
                              speed=self.speed.currentData(),
                              approach_um=float(getattr(st, "backlash_um", 100.0)), seed=int(time.time()) % 100000,
                              save_images=self.images.isChecked())

    def reference(self) -> tuple | None:
        """The sample's stage position (µm); None: not known."""
        p = self.sample.currentData()
        if p is not None:
            return p
        st = self.window_._stage()
        x, y = (None, None) if st is None else (st.positions.get("X"), st.positions.get("Y"))
        return None if x is None or y is None else (float(x), float(y))

    def toward(self, ref) -> tuple:
        return tuple(1 if c >= r else -1 for c, r in zip(self.centre, ref))

    def _plan(self, cfg, way) -> list:
        return plan(cfg, way, self._field_um(cfg.magnification))

    def _program(self):
        """(config, reference, toward, trials, seconds about, images); ValueError: cannot."""
        cfg, ref = self.config(), self.reference()
        if ref is None:
            raise ValueError("the stage position is not known")
        way = self.toward(ref)
        trials = self._plan(cfg, way)
        one = 1.0 + cfg.pixels ** 2 * speed_by_name(cfg.speed).dwell_s * 1.2
        images = sum(s[0] == "image" for t in trials for s in t.steps)
        return cfg, ref, way, trials, estimate_s(trials, one), images, one

    def range_um(self, ref, trials) -> tuple:
        """(x0, x1, y0, y1): the stage positions the program reaches."""
        x0, x1, y0, y1 = travel(trials, float(getattr(self.window_._stage(), "backlash_um", 100.0)))
        return ref[0] + x0, ref[0] + x1, ref[1] + y0, ref[1] + y1

    def _describe(self, *_):
        if self.run is not None:
            return
        try:
            cfg, ref, _way, trials, secs, images, _one = self._program()
            x0, x1, y0, y1 = self.range_um(ref, trials)
            t = (f"{images} images, very roughly {max(1, round(secs / 60))} min.\nThe stage moves within X {x0:.0f} … {x1:.0f}, "
                 f"Y {y0:.0f} … {y1:.0f} µm; Z, T and R stay.")
            if min(x0, y0) < 0:
                t += "\nThat is below 0: choose a shorter trip."
        except ValueError as e:
            t = f"Not ready: {e}."
        self.info.setText(t)
        self._buttons()

    def _buttons(self) -> None:
        on = self.run is not None
        self.setup.setEnabled(not on)
        self.b_start.setEnabled(not on)
        self.b_abort.setEnabled(on)
        self.b_folder.setEnabled(self.folder is not None and os.path.isdir(self.folder))

    def start(self, confirm: bool = True) -> bool:
        why = self.problem()
        try:
            cfg, ref, way, trials, secs, images, _one = self._program()
        except ValueError as e:
            why = why or str(e)
        if why is None:
            x0, x1, y0, y1 = self.range_um(ref, trials)
            if min(x0, y0) < 0:
                why = "the trips would take the stage below 0"
        if why is not None:
            self.status.setText(f"Not started: {why}.")
            return False
        w = self.window_
        sem = w.bundle.sem
        if confirm:
            beam = "" if sem.state.get("hv_on") is not False else "\n\nThe high voltage is OFF: there will be no image."
            if QtWidgets.QMessageBox.question(
                    self, self.TITLE,
                    f"The stage will move by itself for about {max(1, round(secs / 60))} min, within\n"
                    f"X {x0:.0f} … {x1:.0f} µm, Y {y0:.0f} … {y1:.0f} µm (Z, T and R stay).\n\n"
                    "Is this range free at the present Z and tilt, the beam on and the sample in focus at "
                    f"×{cfg.magnification:g}?{beam}") != QtWidgets.QMessageBox.Yes:
                return False
        self.folder = os.path.join(documents_dir(), "easyEBL", self.FOLDER, time.strftime("%Y%m%d_%H%M%S"))
        st = w._stage()
        info = {"sample": self.sample.currentText(), "toward": way, "field_at_1x_um": getattr(w.field_scale, "k_um", None),
                "positions": dict(st.positions), "sem": {k: v for k, v in sem.state.items() if not isinstance(v, (bytes, set))},
                "stage": {"backlash_um": st.backlash_um, "settle_tol": dict(st.settle_tol),
                          "settle_poll_s": st.settle_poll_s}}
        mirror = np.diag([-1.0 if w.stage_mirror[0] else 1.0, -1.0 if w.stage_mirror[1] else 1.0])
        rig = SEMAnalysisRig(w.engine, st, cfg, getattr(w.bundle, "link", None))
        self.points = []
        self._draw()
        self.text.clear()
        self.summary = None
        self._trial_s = [estimate_s([t], _one) for t in trials]
        self._t0, self._first = time.monotonic(), None
        self.bar.setRange(0, 1000)
        self.bar.setValue(0)
        self._last = ""
        self.run = StageAnalysisRun(rig, sem, w.field_scale, cfg, ref, mirror, self.folder, way, info, trials, self)
        self.run.event.connect(self._event)
        self.run.finished.connect(self._finished)
        self._set_modal(True)
        self._buttons()
        self.status.setText("Starting")
        w.notify(f"{self.TITLE}: started ({images} images; {self.folder})")
        self.run.start()
        return True

    def _event(self, kind: str, d) -> None:
        if kind == "trial":
            if self._first is None:
                self._first = time.monotonic()
            done, total = sum(self._trial_s[:d["index"]]), sum(self._trial_s) or 1.0
            self.bar.setValue(int(1000 * done / total))
            left = ""
            if done > 60:  # from how long it has taken so far
                s = (time.monotonic() - self._first) * (total - done) / done
                left = f", about {max(1, round(s / 60))} min left"
            self.status.setText(f"{NAMES[d['test']]}: {d['label']} ({d['index'] + 1} of {d['n']}){left}")
        elif kind == "image":
            a = np.asarray(d["image"], float)
            k = max(1, a.shape[0] // 512)
            a = a[::k, ::k]
            lo, hi = np.percentile(a, (1, 99))
            self.img.setImage(a, levels=(float(lo), float(hi) if hi > lo else float(lo) + 1.0))
        elif kind == "point":
            self.points.append((d["t"] / 60.0, *d["offset"]))
            self._draw()
        elif kind == "log":
            self.text.appendPlainText(d["text"])

    def _draw(self) -> None:
        p = np.array(self.points, float).reshape(-1, 3)
        self.c_x.setData(p[:, 0], p[:, 1])
        self.c_y.setData(p[:, 0], p[:, 2])

    def _finished(self, summary, why: str) -> None:
        self.run = None
        self.summary = summary
        self._set_modal(False)
        if summary is not None:
            self.text.setPlainText(summary_text(summary))
            self.bar.setValue(1000 if not summary.get("stopped") else self.bar.value())
        saved = f"  Saved in {self.folder}" if self.folder and os.path.isdir(self.folder) else ""
        self._last = (f"Stopped: {why}." if why else "Finished.") + saved
        self.status.setText(self._last)
        self.window_.notify(f"{self.TITLE}: " + self._last)
        self._buttons()

class StageCheckDialog(StageAnalysisDialog):
    """Tool → Stage backlash check: the same point reached from all directions with the stage's own moves."""

    TITLE, FOLDER = "Stage backlash check", "stage check"

    def __init__(self, window, parent=None):
        super().__init__(window, parent)
        self.tests_box.hide()
        self.resize(1000, 680)
        self.form.labelForField(self.repeats).setText("Rounds")
        self.repeats.setValue(2)
        self.repeats.setToolTip("how often the sample is reached from each of the eight directions")
        self.form.labelForField(self.longest).setText("Distance")
        self.longest.setValue(0.5)
        self.longest.setToolTip("how far away each move starts, in X and / or Y")
        self.target = QtWidgets.QDoubleSpinBox()
        self.target.setRange(0.1, 50.0)
        self.target.setDecimals(1)
        self.target.setSuffix(" µm")
        self.target.setValue(2.0)
        self.target.setToolTip("how far an arrival may be from the mean of all of them, in X and in Y")
        self.form.insertRow(self.form.rowCount() - 1, "Target", self.target)
        self._describe()

    def config(self) -> CheckConfig:
        c = super().config()
        return CheckConfig(repeats=c.repeats, max_travel_um=c.max_travel_um, magnification=c.magnification,
                           pixels=c.pixels, speed=c.speed, approach_um=c.approach_um, seed=c.seed,
                           save_images=c.save_images, target_um=self.target.value() if hasattr(self, "target") else 2.0)

    def _plan(self, cfg, way):
        return check_plan(cfg)

    def _describe(self, *_):
        super()._describe()
        if self.run is None:
            st = self.window_._stage()
            if st is not None:
                self.info.setText(self.info.text() + f"\nThe stage's own moves: X/Y approach {st.backlash_um:g} µm (set in the "
                                                     "Stage group, Advanced…).")

    def _finished(self, summary, why):
        super()._finished(summary, why)
        ok = None if summary is None else summary.get("ok")
        if ok is not None and not why:
            good = all(ok)
            self.status.setText(f"<b style='color:{'#2e7d32' if good else '#c62828'}'>{'Passed' if good else 'Not passed'}</b>: "
                                f"X {summary['worst_um'][0]:.2f} µm, Y {summary['worst_um'][1]:.2f} µm at most from the mean "
                                f"(target {summary['target_um']:g} µm).  Saved in {self.folder}")
