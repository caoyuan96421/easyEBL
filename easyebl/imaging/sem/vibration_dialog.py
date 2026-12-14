"""Tool → Analyze vibration pattern: the spectrum of the X (fast scan) vibration in the latest SEM frame
(:mod:`easyebl.imaging.vibration`)."""
from __future__ import annotations

import csv
import os
import threading
import time

import numpy as np
import pyqtgraph as pg
from PySide6 import QtCore, QtWidgets

from ..engine import SCAN_SPEEDS
from ..vibration import MAINS_HZ, VibrationError, analyze_frame, blind_mains, line_timing

__all__ = ["VibrationDialog", "better_speeds", "peak_text"]


def better_speeds(cfg, mains: float) -> list:
    """The scan speeds at which the first three harmonics of *mains* are seen at this resolution."""
    out = []
    for s in SCAN_SPEEDS:
        if s.dwell_s * cfg.rate < 1 - 1e-9:
            continue
        c = cfg.with_(**s.fields())
        if not blind_mains(line_timing(c)[0] * (2 if c.bidirectional else 1), c.ny // (2 if c.bidirectional else 1), mains):
            out.append(s.name)
    return out


def peak_text(p, mains_hz: float) -> str:
    """What a peak is, in words."""
    if p.mains:
        t = f"mains: {p.mains} × {mains_hz:g} Hz"
    else:
        t = "other"
    if p.doubtful:
        t += ", doubtful"
    if p.brightness:
        t += "; in the brightness too"
    return t


class VibrationDialog(QtWidgets.QDialog):
    """*get_frame(done)*: calls ``done(frame, rows)`` (rows None: all) or ``done(None, why)`` – at once or
    later, from any thread.  *folder()*: where Save starts."""

    _got = QtCore.Signal(object, object)
    _ready = QtCore.Signal(object, str)

    def __init__(self, get_frame, folder=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Vibration along X")
        self.resize(900, 720)
        self.get_frame = get_frame
        self.folder = folder or os.getcwd
        self.result = None  # VibrationSpectrum
        self.frame = None
        self.busy = False
        self._thread: threading.Thread | None = None
        self._got.connect(self._start)
        self._ready.connect(self._show)

        lay = QtWidgets.QVBoxLayout(self)
        bar = QtWidgets.QHBoxLayout()
        lay.addLayout(bar)
        self.b_again = QtWidgets.QPushButton("Analyze again")
        self.b_again.setToolTip("analyze the SEM image as it is now")
        self.b_again.clicked.connect(lambda: self.analyze())
        self.b_save = QtWidgets.QPushButton("Save CSV…")
        self.b_save.setToolTip("the spectrum, the peaks and the movement over time")
        self.b_save.clicked.connect(lambda: self.save())
        self.mains = QtWidgets.QComboBox()
        self.mains.addItem("Auto", 0.0)
        for m in MAINS_HZ:
            self.mains.addItem(f"{m:g} Hz", m)
        self.mains.addItem("None", None)
        self.mains.setToolTip("the dotted lines at the mains frequency and its multiples; Auto: the one found")
        self.mains.currentIndexChanged.connect(lambda _i: self._lines())
        self.c_log = QtWidgets.QCheckBox("Log scale")
        self.c_log.toggled.connect(lambda on: self._draw())
        bar.addWidget(self.b_again)
        bar.addWidget(self.b_save)
        bar.addStretch(1)
        bar.addWidget(self.c_log)
        bar.addWidget(QtWidgets.QLabel("Mains lines"))
        bar.addWidget(self.mains)

        self.info = QtWidgets.QLabel()
        self.info.setWordWrap(True)
        lay.addWidget(self.info)
        split = QtWidgets.QSplitter(QtCore.Qt.Vertical)
        lay.addWidget(split, 1)
        self.p_spec = pg.PlotWidget()
        self.p_spec.setLabel("left", "X movement (nm, zero to peak)")
        self.p_spec.setLabel("bottom", "Frequency (Hz)")
        self.p_spec.showGrid(x=True, y=True, alpha=0.3)
        self.c_spec = self.p_spec.plot(pen=pg.mkPen("#4fc3f7", width=1), connect="finite")
        self.c_noise = self.p_spec.plot(pen=pg.mkPen("#888", width=1, style=QtCore.Qt.DashLine), connect="finite")
        self.c_peaks = pg.ScatterPlotItem(size=9, pen=pg.mkPen("#111"))
        self.p_spec.addItem(self.c_peaks)
        self._marks: list = []
        self.p_time = pg.PlotWidget()
        self.p_time.setLabel("left", "X movement (nm)")
        self.p_time.setLabel("bottom", "Time in the image (s)")
        self.p_time.showGrid(x=True, y=True, alpha=0.3)
        self.c_time = self.p_time.plot(pen=pg.mkPen("#aed581", width=1), connect="finite")
        self.table = QtWidgets.QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Frequency (Hz)", "Movement (nm)", "× noise", "What it is"])
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        for w, stretch in ((self.p_spec, 4), (self.table, 2), (self.p_time, 2)):
            split.addWidget(w)
            split.setStretchFactor(split.count() - 1, stretch)
        split.setSizes([360, 150, 160])
        self.note = QtWidgets.QLabel(
            "Gray ranges cannot be seen: near a multiple of the line rate a vibration looks the same in neighbouring "
            "lines, like the sample itself – another scan speed moves them.  Gray dots are doubtful: weak, or very "
            "small.  One image does not say what moves: exact mains multiples suggest a stray magnetic field or "
            "electrical pickup, other frequencies pumps, fans or the building.")
        self.note.setWordWrap(True)
        lay.addWidget(self.note)
        self._buttons()

    # ------------------------------------------------------------------ analysis
    def analyze(self) -> None:
        """Get the frame and analyse it in the background."""
        if self.busy:
            return
        self.busy = True
        self._buttons()
        self.info.setText("Analyzing the image…")
        self.get_frame(lambda frame, rows=None: self._got.emit(frame, rows))

    def _start(self, frame, rows) -> None:
        if frame is None:
            self._show(None, str(rows))
            return
        self.frame = frame

        def job():
            try:
                r, why = analyze_frame(frame, rows), ""
            except VibrationError as e:
                r, why = None, str(e)
            except Exception as e:  # noqa: BLE001 - shown in the window
                r, why = None, f"{type(e).__name__}: {e}"
            try:
                self._ready.emit(r, why)
            except RuntimeError:  # the window is gone
                pass

        self._thread = threading.Thread(target=job, name="vibration", daemon=True)
        self._thread.start()

    def _show(self, result, why: str) -> None:
        self.busy = False
        self.result = result
        self._buttons()
        self.info.setText(self._summary() if result is not None else f"Not analyzed: {why}.")
        self.table.setRowCount(0)
        for p in sorted(result.peaks, key=lambda p: -p.amplitude_nm) if result is not None else ():
            i = self.table.rowCount()
            self.table.insertRow(i)
            for c, t in enumerate((f"{p.freq_hz:.2f}", f"{p.amplitude_nm:.3g}", f"{p.snr:.1f}",
                                   peak_text(p, result.mains_hz))):
                self.table.setItem(i, c, QtWidgets.QTableWidgetItem(t))
        self._draw()

    def _summary(self) -> str:
        r, cfg = self.result, self.frame.config
        sure = [p for p in r.peaks if not p.doubtful]
        head = (f"{len(sure)} clear peak{'s' if len(sure) != 1 else ''}" if sure else "No clear vibration found") + \
            f"; noise level {np.nanmedian(r.noise_nm):.2g} nm."
        t = (f"{head}  {cfg.nx} × {r.lines} lines{' of one direction' if cfg.bidirectional else ''}, "
             f"{cfg.pixel_size_um[0] * 1e3:.3g} nm/pixel, {r.lines * r.line_period_s:.3g} s; line rate "
             f"{r.line_rate_hz:.4g} Hz; seen up to {r.f_max:.0f} Hz, resolution {r.resolution_hz:.2g} Hz.")
        for m in ([r.mains_hz] if r.mains_hz else MAINS_HZ):
            blind = blind_mains(r.line_period_s, r.lines, m)
            if blind:
                names = better_speeds(cfg, m)
                t += (f"\nAt this scan speed {', '.join(f'{f:g}' for f in blind)} Hz cannot be seen"
                      + (f"; {m:g} Hz and its multiples can at: {', '.join(names)}." if names else "."))
        if cfg.bidirectional:
            t += "\nTwo-way scan: only every other line is used; a one-way scan is more reliable."
        if r.gain < 0.6:
            t += "\nNoisy or soft image: the movements are less certain (a sharper or slower image helps)."
        return t

    def _buttons(self) -> None:
        self.b_again.setEnabled(not self.busy)
        self.b_save.setEnabled(not self.busy and self.result is not None)

    # ------------------------------------------------------------------ display
    def _draw(self) -> None:
        r = self.result
        log = self.c_log.isChecked()
        self.p_spec.setLogMode(y=log)
        if r is None:
            for c in (self.c_spec, self.c_noise, self.c_time):
                c.setData([], [])
            self.c_peaks.setData([], [])
            self._lines()
            return
        # drawn with the highest of each group of points
        f, a, n = r.freq_hz, r.amplitude_nm, r.noise_nm
        k = max(1, len(f) // 4000)
        m = len(f) // k * k
        with np.errstate(all="ignore"):
            top = np.max(np.where(np.isfinite(a[:m]), a[:m], -np.inf).reshape(-1, k), axis=1)
        top[~np.isfinite(top)] = np.nan
        self.c_spec.setData(f[:m:k], np.maximum(top, 1e-4))
        seen = np.where(np.isfinite(a), n, np.nan)
        self.c_noise.setData(f[:m:k], np.maximum(seen[:m:k], 1e-4))
        ys = [np.log10(max(p.amplitude_nm, 1e-4)) if log else p.amplitude_nm for p in r.peaks]
        self.c_peaks.setData([p.freq_hz for p in r.peaks], ys,
                             brush=[pg.mkBrush("#888" if p.doubtful else "#ff7043" if p.mains else "#ffd54f") for p in r.peaks])
        step = max(1, len(r.time_s) // 20000)
        self.c_time.setData(r.time_s[::step], r.shift_nm[::step])
        self.p_spec.setXRange(0, r.f_max, padding=0.01)
        self._lines()

    def _lines(self) -> None:
        """The blind ranges (gray) and the mains multiples (dotted)."""
        for x in self._marks:
            self.p_spec.removeItem(x)
        self._marks = []
        r = self.result
        if r is None:
            return
        blind = np.isnan(r.amplitude_nm).astype(int)
        edge = np.flatnonzero(np.diff(np.concatenate(([0], blind, [0]))))
        for a, b in list(zip(edge[::2], edge[1::2]))[:200]:
            x = pg.LinearRegionItem((r.freq_hz[a], r.freq_hz[min(b, len(r.freq_hz) - 1)]), movable=False,
                                    brush=pg.mkBrush(128, 128, 128, 50), pen=pg.mkPen(None))
            x.setZValue(-20)
            self._marks.append(x)
        m = self.mains.currentData()
        m = r.mains_hz if m == 0.0 else m
        for k in range(1, int(r.f_max / m) + 1) if m else ():
            self._marks.append(pg.InfiniteLine(k * m, pen=pg.mkPen("#ff7043", width=1, style=QtCore.Qt.DotLine)))
        for x in self._marks:
            self.p_spec.addItem(x, ignoreBounds=True)

    # ------------------------------------------------------------------ saving
    def save(self, path: str | None = None) -> str | None:
        r = self.result
        if r is None:
            return None
        if path is None:
            start = os.path.join(self.folder(), time.strftime("vibration_%Y%m%d_%H%M%S.csv"))
            path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "Save the vibration spectrum", start, "CSV (*.csv)")
        if not path:
            return None
        try:
            with open(path, "w", newline="", encoding="utf-8-sig") as fh:
                w = csv.writer(fh)
                w.writerow(["# " + self._summary().replace("\n", " ")])
                w.writerow(["peak_hz", "movement_nm", "times_noise", "what"])
                for p in r.peaks:
                    w.writerow([f"{p.freq_hz:.4f}", f"{p.amplitude_nm:.5g}", f"{p.snr:.2f}", peak_text(p, r.mains_hz)])
                w.writerow([])
                w.writerow(["frequency_hz", "movement_nm", "noise_nm", "brightness_percent", "", "time_s", "shift_nm"])
                spec = list(zip(r.freq_hz, r.amplitude_nm, r.noise_nm, r.brightness))
                for i in range(max(len(spec), len(r.time_s))):
                    left = [f"{v:.6g}" if np.isfinite(v) else "" for v in spec[i]] if i < len(spec) else [""] * 4
                    right = ([f"{r.time_s[i]:.7g}", f"{r.shift_nm[i]:.5g}" if np.isfinite(r.shift_nm[i]) else ""]
                             if i < len(r.time_s) else [])
                    w.writerow(left + [""] + right)
        except OSError as e:
            self.info.setText(f"Not saved: {e}")
            return None
        self.info.setText(f"{self._summary()}\nSaved {path}")
        return path
