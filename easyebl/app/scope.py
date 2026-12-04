"""Hardware Debug → Oscilloscope / FFT…: one AI channel of the scan DAQ, streamed on its own.

The waveform shows the last *points* samples (rolling); the FFT is the amplitude spectrum
(V RMS per bin, Hann window) of each new block of *points* samples, averaged over the last
*N*.  Two ways to get the samples:

* **Own stream** – the scan DAQ for itself (an AI-only stream, the beam blanked and parked,
  under an exclusive lease): running SEM imaging / EDS acquisitions are stopped first, after a
  confirmation (``prepare``); a lithography schedule is never stopped.
* **Riding along** – a video input (a configured AI channel) while a scan runs: the scope
  watches the scan's own samples of that channel (:meth:`DAQManager.add_ai_tap`) and leaves
  the scan alone.  They come at the scan's sample rate and are downsampled in the computer
  to the chosen rate (block means of ``round(scan rate / rate)`` samples – also the
  anti-aliasing filter); the input range is the scan's, the chosen one only scales the plot.
"""
from __future__ import annotations

import threading
import time

import numpy as np
import pyqtgraph as pg
from PySide6 import QtCore, QtWidgets

from ..hal.wiring import USB6363

__all__ = ["ScopeDialog", "amplitude_spectrum"]

POINTS = (1024, 2048, 4096, 8192, 16384, 32768, 65536, 131072, 262144, 524288, 1048576)
RANGES = (0.1, 0.2, 0.5, 1.0, 2.0, 5.0, 10.0)
RATES = (1e3, 2e3, 5e3, 10e3, 20e3, 50e3, 100e3, 200e3, 500e3, 1e6, 2e6)


def amplitude_spectrum(v: np.ndarray, rate: float) -> tuple[np.ndarray, np.ndarray]:
    """(frequencies Hz, V RMS per bin) of *v*, Hann window, the mean removed."""
    v = np.asarray(v, dtype=float)
    n = v.size
    w = np.hanning(n)
    spec = np.fft.rfft((v - v.mean()) * w)
    amp = np.abs(spec) * 2.0 / w.sum() / np.sqrt(2.0)  # peak → RMS of a sine on a bin
    amp[0] /= 2.0
    return np.fft.rfftfreq(n, 1.0 / rate), amp


def _fmt_hz(f: float) -> str:
    return f"{f / 1e3:.3f} kHz" if f >= 1e3 else f"{f:.2f} Hz"


class ScopeDialog(QtWidgets.QDialog):
    """See module docstring.  *prepare(what) -> bool* frees the DAQ (asks, stops SEM / EDS)."""

    stopped = QtCore.Signal(str)  # why (empty: by request), from the worker thread

    def __init__(self, backend, parent=None, prepare=None, channel: str | None = None, scanning=None):
        super().__init__(parent)
        self.setWindowTitle("Oscilloscope / FFT")
        self.setObjectName("scope")
        self.resize(900, 700)
        self.backend = backend
        self.mgr = getattr(backend, "manager", None)
        self.prepare = prepare or (lambda what: True)
        #: () -> is a scan running (that the scope could ride along)?  Default: a stream holds the DAQ
        self.scanning = scanning or (lambda: self.mgr is not None and self.mgr.active_owner not in (None, "oscilloscope"))
        self._tap_id = None
        self.mode = ""  # "own" | "tap" while running
        self._src_rate = 0.0  # tap: the scan's sample rate
        self._factor = 1  # tap: samples averaged into one
        self._carry = np.zeros(0)
        self._eff_rate = 0.0  # the rate of the samples shown
        self._t_data = 0.0
        self._owner = ""
        self.handle = self.mgr.get_handle("oscilloscope") if self.mgr is not None else None
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._halt = threading.Event()
        self._ring = np.zeros(0)
        self._w = 0
        self._avg_reset = False
        self._filled = 0
        self._new = 0  # samples since the last FFT
        self._total = 0
        self._avg: list = []
        self.spectrum: tuple | None = None  # (f, amplitude) shown
        self.error = ""

        lay = QtWidgets.QVBoxLayout(self)
        bar = QtWidgets.QHBoxLayout()
        lay.addLayout(bar)
        cfg = self.mgr.config if self.mgr is not None else None
        names = {v: k for k, v in (cfg.ai_channels.items() if cfg is not None else [])}
        self.channel = QtWidgets.QComboBox()
        for ch in USB6363.ai_for(cfg.ai_terminal if cfg is not None else "RSE"):
            self.channel.addItem(f"{ch} ({names[ch]})" if ch in names else ch, ch)
        i = self.channel.findData(channel or (next(iter(cfg.ai_channels.values())) if cfg else "ai0"))
        self.channel.setCurrentIndex(max(0, i))
        self.points = QtWidgets.QComboBox()
        for n in POINTS:
            self.points.addItem(f"{n:,}".replace(",", " "), n)
        self.points.setCurrentIndex(POINTS.index(8192))
        self.rate = QtWidgets.QComboBox()
        top = cfg.max_ai_rate(1) if cfg is not None else 2e6
        for r in RATES:
            if r <= top:
                self.rate.addItem(f"{r / 1e3:g} kS/s", r)
        self.rate.setCurrentIndex(self.rate.findData(100e3))
        self.range = QtWidgets.QComboBox()
        for r in RANGES:
            self.range.addItem(f"±{r:g} V", r)
        self.range.setCurrentIndex(RANGES.index(10.0))
        self.avg = QtWidgets.QSpinBox()
        self.avg.setRange(1, 100)
        self.avg.setValue(1)
        self.c_db = QtWidgets.QCheckBox("dB")
        self.c_db.setChecked(True)
        self.c_logf = QtWidgets.QCheckBox("log f")
        for lab, w in (("Channel", self.channel), ("Points", self.points), ("Rate", self.rate),
                       ("Range", self.range), ("Average", self.avg)):
            bar.addWidget(QtWidgets.QLabel(lab))
            bar.addWidget(w)
        bar.addWidget(self.c_db)
        bar.addWidget(self.c_logf)
        bar.addStretch(1)
        self.b_run = QtWidgets.QPushButton("Start")
        self.b_run.setCheckable(True)
        self.b_run.clicked.connect(lambda on: self.start() if on else self.stop())
        bar.addWidget(self.b_run)
        for w in (self.channel, self.points, self.rate, self.range):
            w.currentIndexChanged.connect(self._restart)
        self.avg.valueChanged.connect(lambda _v: self._avg.clear())
        self.c_db.toggled.connect(self._axes)
        self.c_logf.toggled.connect(self._axes)

        self.p_wave = pg.PlotWidget()
        self.p_wave.setLabel("left", "V")
        self.p_wave.setLabel("bottom", "time", units="s")
        self.p_wave.showGrid(x=True, y=True, alpha=0.3)
        self.c_wave = self.p_wave.plot(pen=pg.mkPen("#3ad13a", width=1))
        self.p_fft = pg.PlotWidget()
        self.p_fft.setLabel("bottom", "frequency", units="Hz")
        self.p_fft.showGrid(x=True, y=True, alpha=0.3)
        self.c_fft = self.p_fft.plot(pen=pg.mkPen("#ffb000", width=1))
        for p in (self.p_wave, self.p_fft):
            lay.addWidget(p, 1)
        self.stats = QtWidgets.QLabel("stopped")
        lay.addWidget(self.stats)
        bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Close)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        if self.mgr is None:
            self.b_run.setEnabled(False)
            self.stats.setText("No scan DAQ")
        self.stopped.connect(self._on_stopped)
        self.timer = QtCore.QTimer(self)
        self.timer.setInterval(50)
        self.timer.timeout.connect(self.redraw)
        self._axes()

    # ------------------------------------------------------------------ settings
    @property
    def running(self) -> bool:
        return self._tap_id is not None or (self._thread is not None and self._thread.is_alive())

    def video_name(self, physical: str) -> str | None:
        """The logical name of a configured (video) input, None for any other."""
        cfg = self.mgr.config if self.mgr is not None else None
        return next((k for k, v in (cfg.ai_channels.items() if cfg else []) if v == physical), None)

    def settings(self) -> dict:
        return dict(channel=self.channel.currentData(), points=int(self.points.currentData()),
                    rate=float(self.rate.currentData()), range_v=float(self.range.currentData()))

    def _axes(self) -> None:
        r = float(self.range.currentData())
        self.p_wave.setYRange(-r, r, padding=0.02)
        self.p_fft.setLabel("left", "dBV RMS" if self.c_db.isChecked() else "V RMS")
        self.p_fft.setLogMode(x=self.c_logf.isChecked(), y=False)
        self._draw_fft()

    def _restart(self, *_a) -> None:
        self._axes()
        if self.running:
            self.stop()
            self.start(ask=False)

    # ------------------------------------------------------------------ run
    def start(self, ask: bool = True) -> bool:
        if self.handle is None or self.running:
            return self.running
        s = self.settings()
        video = self.video_name(s["channel"])
        ride = video is not None and self.scanning()
        if not ride and ask and not self.prepare("Oscilloscope"):
            self.b_run.setChecked(False)
            return False
        self._reset(s["points"])
        self._avg = []
        self.spectrum = None
        self.error = ""
        self._run_settings = s
        self._halt.clear()
        self._t0 = self._t_data = time.perf_counter()
        if ride:
            self.mode = "tap"
            self._src_rate, self._factor, self._eff_rate = 0.0, 1, s["rate"]
            self._owner = self.mgr.active_owner or ""
            self._tap_id = self.mgr.add_ai_tap(video, self._on_tap)
        else:
            self.mode = "own"
            self._eff_rate = s["rate"]
            block = int(min(s["points"], max(64, s["rate"] / 50)))
            self._thread = threading.Thread(target=self._work, args=(s, block), name="oscilloscope", daemon=True)
            self._thread.start()
        self.b_run.setChecked(True)
        self.b_run.setText("Stop")
        self.timer.start()
        return True

    def _work(self, s: dict, block: int) -> None:
        why = ""
        try:
            with self.handle.exclusive("oscilloscope", timeout=2.0):
                if self._halt.is_set():
                    return self.stopped.emit("")
                self.handle.run_ai_stream(s["channel"], s["rate"], block, self._on_block, ai_range_v=s["range_v"],
                                          timeout=2.0)
        except Exception as e:  # noqa: BLE001 - shown in the dialog
            why = f"{type(e).__name__}: {e}"
        self.stopped.emit(why)

    def _reset(self, points: int) -> None:
        with self._lock:
            self._ring = np.zeros(int(points))
            self._w = self._filled = self._new = self._total = 0
            self._avg_reset = True

    def _push(self, v: np.ndarray) -> None:
        """Append samples to the circular buffer (any thread; O(len(v)))."""
        with self._lock:
            ring = self._ring
            m, n = ring.size, v.size
            if n >= m:
                ring[:] = v[-m:]
                self._w = 0
            else:
                w = self._w
                k = min(n, m - w)
                ring[w:w + k] = v[:k]
                ring[:n - k] = v[k:]
                self._w = (w + n) % m
            self._filled = min(m, self._filled + n)
            self._new += n
            self._total += n
        self._t_data = time.perf_counter()

    def _on_block(self, v: np.ndarray) -> None:  # the scope's own stream thread
        if self._halt.is_set():  # stopped before the stream had begun
            self.handle.abort()
        self._push(v)

    def _on_tap(self, v: np.ndarray, rate: float) -> None:  # a scan's streaming thread: be quick
        if rate != self._src_rate:  # a new scan (or the first block): its rate sets the downsampling
            want = self._run_settings["rate"]
            self._src_rate = float(rate)
            self._factor = max(1, int(round(rate / want)))
            self._eff_rate = rate / self._factor
            self._carry = np.zeros(0)
            self._reset(self._run_settings["points"])
        f = self._factor
        x = np.concatenate((self._carry, v)) if self._carry.size else np.asarray(v, dtype=float)
        m = x.size // f * f
        self._carry = x[m:].copy()
        if m:
            self._push(x[:m].reshape(-1, f).mean(axis=1) if f > 1 else x[:m].copy())

    def stop(self) -> None:
        self._halt.set()
        if self._tap_id is not None:
            self.mgr.remove_ai_tap(self._tap_id)
            self._tap_id = None
        if self.handle is not None:
            self.handle.abort()
        t = self._thread
        if t is not None:
            t.join(5.0)
        self._thread = None
        self.timer.stop()
        self.b_run.setChecked(False)
        self.b_run.setText("Start")
        self.redraw()

    def _on_stopped(self, why: str) -> None:
        if why:
            self.error = why
        if not self.running:
            self.timer.stop()
            self.b_run.setChecked(False)
            self.b_run.setText("Start")
            if why:
                self.stats.setText(f"stopped: {why}")

    # ------------------------------------------------------------------ display
    def redraw(self) -> None:
        s = getattr(self, "_run_settings", None)
        if s is None:
            return
        with self._lock:
            filled, new, total = self._filled, self._new, self._total
            ring, w = self._ring, self._w
            v = ring[:filled].copy() if filled < ring.size else np.concatenate((ring[w:], ring[:w]))
            take = new >= ring.size and filled == ring.size
            if take:
                self._new = 0
            if self._avg_reset:
                self._avg, self._avg_reset = [], False
                self.spectrum = None
        rate = self._eff_rate or s["rate"]
        head = ""
        if self.mode == "tap":
            idle = time.perf_counter() - self._t_data > 0.5
            head = ("waiting for a scan that records the video input · " if idle or not self._src_rate else
                    f"riding along the scan ({self._src_rate / 1e3:g} kS/s → {rate / 1e3:.4g} kS/s, "
                    f"mean of {self._factor}) · ")
        if not v.size:
            self.stats.setText(head or "no data yet")
            return
        t = np.arange(v.size) / rate
        step = max(1, v.size // 20000)  # the waveform decimated for drawing (peak-preserving would be nicer)
        self.c_wave.setData(t[::step], v[::step])
        if take:
            f, a = amplitude_spectrum(v, rate)
            self._avg.append(a)
            del self._avg[:-self.avg.value()]
            self.spectrum = (f, np.mean(self._avg, axis=0))
            self._draw_fft()
        el = time.perf_counter() - self._t0
        txt = head + (f"mean {v.mean():+.4f} V · RMS {v.std() * 1e3:.3f} mV · p-p {np.ptp(v) * 1e3:.2f} mV"
               f" · {total / el / 1e3 if el > 0 else 0:.1f} kS/s received")
        if self.spectrum is not None:
            f, a = self.spectrum
            k = int(np.argmax(a[1:])) + 1 if a.size > 1 else 0
            txt += f" · peak {_fmt_hz(f[k])} ({a[k] * 1e3:.3f} mV RMS) · avg {len(self._avg)}"
        self.stats.setText(txt)

    def peak_frequency(self) -> float | None:
        if self.spectrum is None:
            return None
        f, a = self.spectrum
        return float(f[int(np.argmax(a[1:])) + 1])

    def _draw_fft(self) -> None:
        if self.spectrum is None:
            self.c_fft.setData([], [])
            return
        f, a = self.spectrum
        f, a = f[1:], a[1:]  # no DC (it would squash a log axis)
        y = 20 * np.log10(np.maximum(a, 1e-9)) if self.c_db.isChecked() else a
        step = max(1, f.size // 50000)
        self.c_fft.setData(f[::step], y[::step])

    # ------------------------------------------------------------------ closing
    def done(self, r) -> None:  # noqa: D401 - Qt override
        self.stop()
        if self.handle is not None:
            self.handle.close()
            self.handle = None
        super().done(r)
