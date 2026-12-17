"""Microscope window: SEM column settings and stage control over the RS-232 HAL.

Left: the SEM column, one setting per line (acceleration voltage, magnification,
focus / WD, stigmation, beam presets, gun alignment), the rest (coarse / fine focus,
contrast / brightness, scan, detector, condenser, freeze, scan rotation) under Advanced.  Right: the stage (STOP, Exchange Out / In, one readout per axis – double-click to move it – and the
named stage positions).
Every control queues a request on its port's link (the SEM's, or the stage
controller's own) and returns at once; the window shows readbacks as they arrive
(it never waits for a port).

Hosted by the easyEBL main window: its two panels are the side bar's Column and
Stage tabs, its toolbar sits above them, its messages go to the message list.  The
SEM's serial port is opened once and shared with SEM imaging (data bar, metadata)
and EDS (beam voltage).
"""
from __future__ import annotations

import concurrent.futures
import time

from PySide6 import QtCore, QtGui, QtWidgets

from .control import NotAvailable
from .link import MicroscopeLink
from .s3000 import commands as C
from .sem import MAGNIFICATIONS, ON_DEMAND_ITEMS, PRESET_KEYS, SCAN_MODES, SEMControl, pressure_text, vacuum_text
from .settings import MicroscopeSettings
from .stage import AXES, TRACKBALL_SPEEDS, StageControl

_DRO_STYLE = "background:#111;color:%s;border:1px solid #333;padding:0px 4px"
#: the readouts, and where: two columns, X, Y, R | Z, T (beside R: Auto-read and Advanced…)
DRO_AXES = ("X", "Y", "R", "Z", "T")
DRO_CELL = {"X": (0, 0), "Y": (1, 0), "R": (2, 0), "Z": (0, 3), "T": (1, 3)}
#: Exchange In: Z (µm) and T (deg) with the stage at the Faraday cup
EXCHANGE_IN = {"Z": 27000.0, "T": 0.0}
_STATE_COLOR = {"moving": "#fb4", "halted": "#f90", "limit": "#f55", "fault": "#f55", "uncertain": "#f55"}

__all__ = ["MicroscopeWindow", "BeamPresetDialog", "StagePositionsPanel"]

STATE_COLORS = {"connected": "#4c4", "disconnected": "#f55", "closed": "#888"}
STATE_TEXT = {"connected": "CONNECTED", "disconnected": "NOT CONNECTED", "closed": "CLOSED"}
_NOTE = "color:#9aa"


#: the STOP button's side, and the Exchange buttons' height (px)
STOP_SIZE = 40


def _stop_icon() -> QtGui.QIcon:
    """A white square."""
    pm = QtGui.QPixmap(64, 64)
    pm.fill(QtCore.Qt.white)
    return QtGui.QIcon(pm)


def _fmt_mag(m) -> str:
    return "×—" if not m else (f"×{m / 1000:g}k" if m >= 1000 else f"×{m:g}")


def _spin(lo, hi, value=0, step=1, suffix=""):
    s = QtWidgets.QSpinBox()
    s.setRange(int(lo), int(hi))
    s.setSingleStep(int(step))
    s.setValue(int(value))
    s.setSuffix(suffix)
    s.setKeyboardTracking(False)  # one request per Enter / arrow click, not per keystroke
    return s


def _dspin(lo, hi, dec, value=0.0, step=1.0, suffix=""):
    s = QtWidgets.QDoubleSpinBox()
    s.setRange(lo, hi)
    s.setDecimals(dec)
    s.setSingleStep(step)
    s.setValue(value)
    s.setSuffix(suffix)
    s.setKeyboardTracking(False)
    return s


#: the axis readouts' font (× the normal size)
DRO_FONT = 1.25


class _TitleCorner(QtCore.QObject):
    """Keeps a label (a child of a group box, in no layout) at the right end of the box's title line."""

    def __init__(self, label: QtWidgets.QLabel):
        super().__init__(label)
        self.label = label
        label.parentWidget().installEventFilter(self)
        self.place(label)

    @staticmethod
    def place(label: QtWidgets.QLabel) -> None:
        box = label.parentWidget()
        if not isinstance(box, QtWidgets.QGroupBox):
            return
        label.adjustSize()
        label.move(max(0, box.width() - label.width() - 6), 0)
        label.raise_()

    def eventFilter(self, obj, ev):  # noqa: N802
        if ev.type() in (QtCore.QEvent.Resize, QtCore.QEvent.Show):
            self.place(self.label)
        return False


class MicroscopeWindow(QtWidgets.QMainWindow):
    #: Exchange In: the stage has arrived at the Faraday cup (the SEM window goes on: SEMWindow.exchange_in)
    exchangedIn = QtCore.Signal()
    #: why the SEM cannot be used for Exchange In now ("": it can); None: there is no SEM imaging (set by the program)
    exchange_in_blocked = None

    TICK_MS = 200

    def __init__(self, link: MicroscopeLink, sem: SEMControl, stage: StageControl | None,
                 settings: MicroscopeSettings | None = None, owns_link: bool = True, confirm: bool | None = None):
        super().__init__()
        self.link, self.sem, self.stage = link, sem, stage
        self.settings = settings or MicroscopeSettings()
        self.owns_link = owns_link
        # physical consequences (HV, moves, automatic routines) are confirmed on the real instrument
        self.confirm = (not link.simulated) if confirm is None else bool(confirm)
        self._sub = link.events.subscribe(maxlen=2000)
        self._syncing = False
        self.move_dialog = None  # the Stage moving window of the move in progress
        self.setWindowTitle(f"easyEBL Microscope – {sem.name}")

        self.setCentralWidget(self._scroll(self._panel()))

        #: the messages (the main window's message list follows it; the raw port traffic is
        #: written to a file when the link fails – easyebl.microscope.link)
        self.log = QtWidgets.QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(1000)

        self._make_toolbar()
        self._make_status()
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.timer.start(self.TICK_MS)
        self.notify(f"{sem.name}: SEM settings go first; read in the background: MAG and focus (WD) all the "
                    "time, HV every second round, the rest on demand (Read All)"
                    + ("; the stage (its own port): X/Y, Z/T and R all the time, also while it moves"
                       if stage is not None else "; no stage port configured"))
        self._sync_all()

    @staticmethod
    def _scroll(w):
        sc = QtWidgets.QScrollArea()
        sc.setWidget(w)
        sc.setWidgetResizable(True)
        sc.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        return sc

    # ================================================================ toolbar / status
    def _make_toolbar(self):
        tb = self.addToolBar("Microscope")
        tb.setObjectName("mic_toolbar")
        tb.setMovable(False)
        self.l_link = QtWidgets.QLabel()
        tb.addWidget(self.l_link)
        tb.addSeparator()
        self.a_reconnect = tb.addAction("Reconnect", self.reconnect)
        self.a_reconnect.setToolTip("close the SEM's and the stage's ports and open them again (any time); "
                                    "then everything is read again")
        tb.addSeparator()
        tb.addAction("Beam presets…", self.open_presets)

    def _make_status(self):
        """The port and stage-read labels (the main window's status bar takes them)."""
        self.l_bus = QtWidgets.QLabel()
        self.l_poll = QtWidgets.QLabel()
        for w in (self.l_bus, self.l_poll):
            w.setContentsMargins(6, 0, 10, 0)

    # ================================================================ SEM panel
    run_lock = ""  # set_run_lock()

    def column_controls(self) -> list:
        """What a running schedule locks: HV, magnification, beam current, presets, AGA."""
        return [self.hv_set, self.b_hv, self.mag_combo, self.beam_c, self.beam_f, self.b_presets, self.b_aga,
                self.rotation]

    def focus_controls(self) -> list:
        """What a running schedule locks except while it asks for a focus by hand: WD, focus, stigmator."""
        return [self.wd, self.focus_c, self.focus_f, self.stig_x, self.stig_y]

    def set_run_lock(self, mode: str) -> None:
        """*mode* "" (free), "run" (a lithography schedule runs: the column locked – brightness /
        contrast stay free) or "focus" (the run asks for a focus by hand: focus and stigmation free)."""
        self.run_lock = mode = mode or ""
        for w in self.column_controls():
            w.setEnabled(not mode)
        for w in self.focus_controls():
            w.setEnabled(mode != "run")
        if mode == "focus":
            self.l_lock.setText("Schedule: focus and stigmate by hand")  # (short: in the Column title line)
            self.l_lock.setToolTip("a schedule is running: focus and stigmate by hand now; the rest of the column "
                                   "is locked (brightness / contrast free)")
        elif mode:
            self.l_lock.setText("Schedule: column locked")
            self.l_lock.setToolTip("a schedule is running: the column is locked (brightness / contrast, ABC and "
                                   "zoom by beam stay free)")
        self.l_lock.setVisible(bool(mode))
        _TitleCorner.place(self.l_lock)
        if self.stage is not None:
            self._show_move_state()

    def _hv_button(self, hv_on) -> None:
        """The HV button offers the other state: OFF (red) while on, ON (green) while off or unknown."""
        if getattr(self, "_hv_shown", "x") == hv_on:
            return
        self._hv_shown = hv_on
        on = bool(hv_on)
        self.b_hv.setText("HV OFF" if on else "HV ON")
        self.b_hv.setStyleSheet("QPushButton{background:%s;color:white;font-weight:bold}"
                                % ("#8a2c2c" if on else "#2e7d32"))

    #: how long HV ON / OFF may take before the window gives up waiting (s); re-read every HV_POLL_S
    HV_TIMEOUT_S = 120.0
    HV_POLL_S = 1.0

    def toggle_hv(self):
        """HV ON / OFF (asks first); a modal window until the SEM reports it on / off."""
        sem = self.sem
        if sem.state.get("hv_on"):
            target, title = False, "HV OFF"
            fut = self._confirmed("Switch the high voltage OFF?", sem.hv_off, title)
            text = "Switching the high voltage OFF – waiting until the SEM reports it off."
        else:
            kv = self._hv_value()
            target, title = True, "HV ON"
            fut = self._confirmed(f"Switch the high voltage ON at {kv:g} kV?", lambda: sem.hv_on(kv), title)
            text = f"Switching the high voltage ON at {kv:g} kV – waiting until the SEM reports it on."
        if fut is None:
            return None
        self._wait_hv(fut, target, title, text)
        return fut

    def _wait_hv(self, fut, target: bool, title: str, text: str) -> None:
        """The blocking window of HV ON / OFF: closes when the command has been answered and HV reads
        *target* (HV is read again every HV_POLL_S while it does not), or on an error / time-out."""
        from ..gui.busy import BusyDialog

        dlg = BusyDialog(title, text, self)
        self.hv_busy = dlg
        t0 = time.monotonic()
        st = {"read": None, "t_read": t0}
        timer = QtCore.QTimer(dlg)

        def end(ok: bool, msg: str = "") -> None:
            timer.stop()
            if msg:
                self.notify(msg)
            dlg.finish(ok)
            if self.hv_busy is dlg:
                self.hv_busy = None
            self._sync_all()

        def check() -> None:
            if not fut.done():
                pass
            elif fut.exception() is not None:
                e = fut.exception()
                return end(False, f"{title}: {type(e).__name__}: {e}")
            elif self.sem.state.get("hv_on") is target:
                kv = self.sem.state.get("hv_kv")
                return end(True, f"high voltage ON at {kv:g} kV" if target and kv else
                           f"high voltage {'ON' if target else 'OFF'}")
            elif ((st["read"] is None or st["read"].done())
                  and time.monotonic() - st["t_read"] >= self.HV_POLL_S):  # answered, not there yet: read HV
                st["t_read"] = time.monotonic()
                try:
                    st["read"] = self.sem.refresh(("HV", "EMI"))
                except Exception:  # noqa: BLE001
                    pass
            el = time.monotonic() - t0
            dlg.set_progress(f"{el:.0f} s")
            if el > self.HV_TIMEOUT_S:
                end(False, f"{title}: the SEM did not report HV {'on' if target else 'off'} "
                           f"within {self.HV_TIMEOUT_S:.0f} s")

        timer.timeout.connect(check)
        timer.start(250)
        dlg.show_busy()
        check()

    #: margins inside the Column / Stage group boxes: the top one clears the title (as the main window's)
    BOX_MARGINS = (3, 12, 3, 3)

    def _panel(self):
        """The Column group (its everyday settings, the rest in the Advanced… window), then the Stage
        group – laid out without a scroll bar (only a long list of custom stage positions scrolls).  The
        main window adds Release Beam Blanker at the bottom of the Column group (``column_box``)."""
        w = QtWidgets.QWidget()
        w.setObjectName("microscope_panel")
        lay = QtWidgets.QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        stage_inner = self._stage_panel() if self.stage is not None else QtWidgets.QLabel(
            "No stage port configured (Settings: Microscope, Stage port).")
        for attr, title, inner in (("column_box", "Column", self._sem_panel()),
                                   ("stage_box", "Stage", stage_inner)):
            box = QtWidgets.QGroupBox(title)
            bl = QtWidgets.QVBoxLayout(box)
            bl.setContentsMargins(*self.BOX_MARGINS)
            bl.setSpacing(4)
            bl.addWidget(inner)
            setattr(self, attr, box)
            lay.addWidget(box)
        self.l_lock.setParent(self.column_box)  # the lock note: the Column title line's right end
        self.l_lock.setVisible(bool(self.run_lock))
        self._lock_corner = _TitleCorner(self.l_lock)
        self.adv.setParent(w, self.adv.windowFlags())  # (shown from the panel, wherever it is)
        lay.addStretch(1)
        return w

    def _sem_panel(self):
        """The column: Acceleration, Magnification, Focus (WD) – label, control, its button – and Beam
        Preset… / AGA / Advanced…; the rarer settings in the Advanced window (floating, not modal).
        Explanations in the tooltips."""
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        sem = self.sem

        #: shown while a lithography schedule runs (set_run_lock): in the Column group's title line, at its
        #: right (_panel; no line of its own)
        self.l_lock = QtWidgets.QLabel("")
        self.l_lock.setStyleSheet("color:#f84;font-weight:bold")
        self.l_lock.hide()

        f = QtWidgets.QGridLayout()
        f.setHorizontalSpacing(6)
        f.setVerticalSpacing(4)
        f.setColumnStretch(1, 1)
        lay.addLayout(f)
        rows = iter(range(100))

        def row(label, widget, button=None):
            r = next(rows)
            f.addWidget(QtWidgets.QLabel(label), r, 0)
            f.addWidget(widget, r, 1, 1, 1 if button is not None else 2)
            if button is not None:
                f.addWidget(button, r, 2)

        # --- acceleration voltage
        self.hv_set = _dspin(0.3, 30.0, 2, sem.DEFAULT_HV_KV, 0.1, " kV")
        self.hv_set.setToolTip("0.30–9.99 kV in 0.01 kV, 10.0–30.0 kV in 0.1 kV steps.  HV on: Enter (or leaving "
                               "the box) sets it on the SEM.  HV off: not sent – HV ON switches on at this value "
                               "(30 kV at start unless HV is already on)")
        self.hv_set.editingFinished.connect(self.apply_hv)
        self.b_hv = QtWidgets.QPushButton("HV ON")  # one button: switches to the other state (asks first)
        self.b_hv.setMinimumWidth(72)
        self.hv_busy = None  # the modal window while HV switches (easyebl.gui.busy.BusyDialog)
        self.b_hv.clicked.connect(self.toggle_hv)
        self._hv_button(None)
        row("Acceleration", self.hv_set, self.b_hv)

        # --- magnification (a Lithography run sets its schedule's field size itself); the combo box
        # shows the SEM's magnification, also one outside the list (as its placeholder)
        self.mag_combo = QtWidgets.QComboBox()
        for m in MAGNIFICATIONS:
            self.mag_combo.addItem(_fmt_mag(m), m)
        self.mag_combo.setMaxVisibleItems(20)
        self.mag_combo.setPlaceholderText(_fmt_mag(None))
        self.mag_combo.setCurrentIndex(-1)
        self.mag_combo.setToolTip("the SEM's magnification; pick one to set it")
        self.mag_combo.activated.connect(lambda i: self._call(sem.set_magnification, self.mag_combo.itemData(i)))
        row("Magnification", self.mag_combo)

        # --- focus / WD and stigmator
        self.wd = _dspin(3.0, 60.0, 3, 15.0, 0.1, " mm")
        self.wd.setToolTip("working distance computed from the coarse and fine focus at the accelerating voltage; "
                           "a new value sets the focus (FOCUS C and F from the focus table)")
        self.wd.valueChanged.connect(lambda v: self._user(sem.set_working_distance, float(v)))
        row("Focus (WD)", self.wd)

        # --- beam presets and the gun alignment
        b = QtWidgets.QPushButton("Beam Preset…")
        b.setToolTip("save and recall named settings: beam coarse / fine, stigmator, contrast / brightness")
        b.clicked.connect(self.open_presets)
        self.b_presets = b
        self.b_aga = QtWidgets.QPushButton("AGA")
        self.b_aga.setToolTip("Auto Gun Alignment – AGA ON: the SEM's automatic gun alignment (holds the port "
                              "until it ends)")
        #: what the button runs instead (the main window: the SEM tab's, which hands the scan to the SEM)
        self.aga_handler = None
        self.b_aga.clicked.connect(lambda: self.aga_handler() if self.aga_handler is not None else self._confirmed(
            "Run the SEM's automatic gun alignment? It takes the port until the SEM has finished.",
            lambda: sem.alignment("gun"), "auto gun alignment"))
        self.b_adv = QtWidgets.QPushButton("Advanced…")
        self.b_adv.setToolTip("the rarer column settings (Read All, stigmation, focus coarse / fine, contrast / "
                              "brightness, scan, detector, beam, freeze, scan rotation) in their own window")
        self.b_adv.clicked.connect(self.open_advanced)
        h = QtWidgets.QHBoxLayout()
        h.setSpacing(4)
        for b in (self.b_presets, self.b_aga, self.b_adv):
            h.addWidget(b, 1)
        f.addLayout(h, next(rows), 0, 1, 3)

        # --- Advanced: a floating window, not modal (the panel stays usable)
        self.adv = QtWidgets.QDialog(self)
        self.adv.setWindowTitle(f"Column – Advanced ({sem.name})")
        self.adv.setModal(False)
        av = QtWidgets.QVBoxLayout(self.adv)
        av.setContentsMargins(8, 8, 8, 8)
        av.setSpacing(6)
        self.b_read_all = QtWidgets.QPushButton("Read All")
        self.b_read_all.setMinimumHeight(34)
        fb = QtGui.QFont(self.b_read_all.font())
        fb.setBold(True)
        self.b_read_all.setFont(fb)
        self.b_read_all.setProperty("keep_font", True)
        self.b_read_all.setToolTip("read every SEM setting now (HV, emission, beam, stigmation, contrast / "
                                   "brightness, scan, detector, freeze, scan rotation …); MAG and the focus are read all "
                                   "the time, HV every few seconds")
        self.b_read_all.clicked.connect(self.read_all)
        av.addWidget(self.b_read_all)
        g = QtWidgets.QGridLayout()
        g.setHorizontalSpacing(6)
        g.setVerticalSpacing(4)
        g.setColumnStretch(1, 1)
        g.setColumnStretch(3, 1)
        av.addLayout(g)
        av.addStretch(1)

        self.stig_x = _spin(0, 4095, 2048, sem.stig_step)
        self.stig_x.valueChanged.connect(lambda v: self._user(sem.set_stigmator, "X", v))
        self.stig_y = _spin(0, 4095, 2048, sem.stig_step)
        self.stig_y.valueChanged.connect(lambda v: self._user(sem.set_stigmator, "Y", v))
        self.focus_c = _spin(0, 16383, 8192, sem.coarse_focus_step)
        self.focus_c.valueChanged.connect(lambda v: self._user(sem.set_focus, "C", v))
        self.focus_f = _spin(0, 4095, 2048, sem.focus_step)
        self.focus_f.valueChanged.connect(lambda v: self._user(sem.set_focus, "F", v))
        self.cont = _spin(0, 4095, 2048, 16)
        self.cont.valueChanged.connect(lambda v: self._user(sem.set_contrast, v))
        self.brt = _spin(0, 4095, 2048, 16)
        self.brt.valueChanged.connect(lambda v: self._user(sem.set_brightness, v))
        self.scan_combo = QtWidgets.QComboBox()
        self.scan_combo.addItem("unknown", None)  # until the first read
        for k, v in SCAN_MODES.items():
            self.scan_combo.addItem(v, k)
        self.scan_combo.setToolTip("the SEM's own scan mode (its display), read back from the SEM")
        self.scan_combo.activated.connect(
            lambda i: self.scan_combo.itemData(i) is not None and self._call(sem.set_scan, self.scan_combo.itemData(i)))
        self.det_combo = QtWidgets.QComboBox()
        self.det_combo.addItems(list(C.SIGNAL_TOKENS))
        self.det_combo.activated.connect(lambda i: self._call(sem.set_detector, self.det_combo.itemText(i)))
        tip = ("Raw 0–99 condenser settings (the remote protocol reports no calibrated probe current); "
               "Beam Preset… keeps named ones")
        self.beam_c = _spin(0, 99, 50)
        self.beam_c.valueChanged.connect(lambda v: self._user(sem.set_beam, "C", v))
        self.beam_f = _spin(0, 99, 50)
        self.beam_f.valueChanged.connect(lambda v: self._user(sem.set_beam, "F", v))
        for box in (self.beam_c, self.beam_f):
            box.setToolTip(tip)
        for r, (a, wa, b2, wb) in enumerate((("Stigmation X", self.stig_x, "Stigmation Y", self.stig_y),
                                             ("Focus coarse", self.focus_c, "Focus fine", self.focus_f),
                                             ("Contrast", self.cont, "Brightness", self.brt),
                                             ("Scan", self.scan_combo, "Detector", self.det_combo),
                                             ("Beam coarse", self.beam_c, "Beam fine", self.beam_f))):
            g.addWidget(QtWidgets.QLabel(a), r, 0)
            g.addWidget(wa, r, 1)
            g.addWidget(QtWidgets.QLabel(b2), r, 2)
            g.addWidget(wb, r, 3)
        self.b_run = QtWidgets.QPushButton("Freeze")
        self.b_run.setCheckable(True)
        self.b_run.setToolTip("RUN OFF / RUN ON – freezes the SEM's own display (does not blank the beam)")
        self.b_run.toggled.connect(lambda on: self._user(sem.set_running, not on))
        g.addWidget(self.b_run, 5, 0, 1, 2)
        self.rotation = _spin(-180, 180, 0, 1, "°")
        self.rotation.setWrapping(True)
        self.rotation.setToolTip("the SEM's raster rotation (whole degrees, −180 … 180; 0: off – the SEM takes "
                                 "0 … 359, −5° is sent as 355°) – it turns the external "
                                 "X / Y scan too, so it can bring the beam's X close to the stage's; a field size "
                                 "sets its own when a schedule runs")
        self.rotation.valueChanged.connect(lambda v: self._user(sem.set_rotation, v))
        g.addWidget(QtWidgets.QLabel("Scan rotation"), 5, 2)
        g.addWidget(self.rotation, 5, 3)
        self.pressure = QtWidgets.QLabel("–")
        self.pressure.setToolTip("the chamber pressure the SEM measures; its gauge covers 1 … 270 Pa (a pumped "
                                 "chamber in high vacuum: < 1 Pa).  Read about every 5 s")
        self.vacuum = QtWidgets.QLabel("–")
        self.vacuum.setToolTip("the vacuum mode selected on the SEM – not whether the chamber is pumped: see Pressure")
        g.addWidget(QtWidgets.QLabel("Pressure"), 6, 0)
        g.addWidget(self.pressure, 6, 1)
        g.addWidget(QtWidgets.QLabel("Vacuum mode"), 6, 2)
        g.addWidget(self.vacuum, 6, 3)
        return w

    def open_advanced(self) -> None:
        """The Advanced window: shown (not modal), or brought to the front."""
        self.adv.show()
        self.adv.raise_()
        self.adv.activateWindow()

    # ================================================================ stage panel
    def _stage_panel(self):
        """STOP, Exchange Out and Exchange In, one readout per axis (double-click: move it), then the stage positions."""
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        st = self.stage
        lay.setSpacing(3)
        self.b_stop = QtWidgets.QPushButton()
        self.b_stop.setIcon(_stop_icon())
        self.b_stop.setIconSize(QtCore.QSize(20, 20))
        self.b_stop.setFixedSize(STOP_SIZE, STOP_SIZE)
        self.b_stop.setStyleSheet("QPushButton{background:#c62828;padding:0px}"
                                  "QPushButton:pressed{background:#8e0000}")
        self.b_stop.setToolTip("Stop all axes (Esc)")
        self.b_stop.setAccessibleName("Stop all axes")
        self.b_stop.clicked.connect(self.stop_all)
        QtGui.QShortcut(QtGui.QKeySequence("Esc"), self, activated=self.stop_all)
        self.b_exchange = QtWidgets.QPushButton("Exchange Out")
        self.b_exchange_in = QtWidgets.QPushButton("Exchange In")
        for b in (self.b_exchange, self.b_exchange_in):
            b.setFixedHeight(STOP_SIZE)
            b.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
            b.setStyleSheet("QPushButton{background:#2e7d32;color:white;font-weight:bold}"
                            "QPushButton:pressed{background:#1b5e20}"
                            "QPushButton:disabled{background:#3a443b;color:#8a948b}")
        self.b_exchange.clicked.connect(lambda _=False: self.goto_exchange())
        self.b_exchange_in.clicked.connect(lambda _=False: self.exchange_in())
        r = QtWidgets.QHBoxLayout()
        r.setSpacing(6)
        r.addWidget(self.b_stop)
        r.addWidget(self.b_exchange, 1)
        r.addWidget(self.b_exchange_in, 1)
        lay.addLayout(r)

        # --- DRO: two columns (DRO_CELL)
        grid = QtWidgets.QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(2)
        self.dro, self.dro_state = {}, {}  # dro_state: the axis's motion state (the value's colour)
        for a in DRO_AXES:
            name = QtWidgets.QLabel(a)
            fn = QtGui.QFont(name.font())
            fn.setPointSizeF(fn.pointSizeF() * DRO_FONT)
            fn.setBold(True)
            name.setFont(fn)
            name.setProperty("keep_font", True)
            name.setStyleSheet("color:#9cf")
            val = DROLabel("—")
            val.setAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter)
            fv = QtGui.QFont(val.font())
            fv.setFamily("Consolas")
            fv.setBold(True)
            fv.setPointSizeF(fv.pointSizeF() * DRO_FONT)
            val.setFont(fv)
            val.setProperty("keep_font", True)
            val.setStyleSheet(_DRO_STYLE % "#7f7")
            val.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
            val.setToolTip(f"double-click: move {a}")
            val.double_clicked.connect(lambda a=a: self.open_move_dialog(a))
            unit = QtWidgets.QLabel(st.unit(a))
            unit.setMinimumWidth(22)
            row, c0 = DRO_CELL[a]
            grid.addWidget(name, row, c0)
            grid.addWidget(val, row, c0 + 1)
            grid.addWidget(unit, row, c0 + 2)
            self.dro[a], self.dro_state[a] = val, "—"
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(4, 1)
        lay.addLayout(grid)
        # beside R: Auto-read, and Advanced…: the approaches and the correction
        self.cb_poll = QtWidgets.QCheckBox("Auto-read")
        self.cb_poll.setChecked(st.polling)
        self.cb_poll.setToolTip("Read the stage positions in the background on the stage's own port: X/Y, Z/T "
                                "and R back to back, also while the stage moves")
        self.cb_poll.toggled.connect(self._stage_poll_changed)
        self.b_advanced = QtWidgets.QPushButton("Advanced…")
        self.b_advanced.setToolTip("how the stage's moves end (the approaches against backlash), and the correction of X / Y")
        self.b_advanced.clicked.connect(self.stage_advanced)
        r = QtWidgets.QHBoxLayout()
        r.addWidget(self.cb_poll)
        r.addStretch(1)
        r.addWidget(self.b_advanced)
        grid.addLayout(r, 2, 3, 1, 3)
        self.advanced_dialog = self._build_advanced(w)
        # the trackball's speed (sent to the stage controller at start-up and when changed)
        r = QtWidgets.QHBoxLayout()
        r.addWidget(QtWidgets.QLabel("Trackball"))
        self.trackball = QtWidgets.QSlider(QtCore.Qt.Horizontal)
        self.trackball.setRange(0, len(TRACKBALL_SPEEDS) - 1)
        self.trackball.setPageStep(1)
        self.trackball.setTickPosition(QtWidgets.QSlider.TicksBelow)
        self.trackball.setTickInterval(1)
        self.trackball.setValue(max(0, min(2, int(st.trackball_speed))))
        self.trackball.setToolTip("the stage trackball's speed: slow, medium (the SEM PC's), fast (twice the "
                                  "SEM PC's fast) – sent to the stage controller at once and at every start")
        r.addWidget(self.trackball, 1)
        self.l_trackball = QtWidgets.QLabel(TRACKBALL_SPEEDS[self.trackball.value()])
        self.l_trackball.setMinimumWidth(48)
        r.addWidget(self.l_trackball)
        self.trackball.valueChanged.connect(self._trackball_changed)
        lay.addLayout(r)
        # --- the stage positions (shared with the Lithography window: litho.json)
        from ..litho.settings import LithoSettings

        self.positions = StagePositionsPanel(LithoSettings.shared(), self._stage_xy, self.confirm)
        self.positions.gotoRequested.connect(self.goto_position)
        lay.addWidget(self.positions)
        self.positions.inline_messages = False  # (its messages: this window's – no line of their own)
        self.positions.messaged.connect(self.notify)
        from ..litho.module.tabs import PositionsHub

        PositionsHub.instance().changed.connect(self._exchange_tip)
        self._exchange_tip()
        self._show_move_state()
        return w

    def _stage_xy(self):
        x, y = self.stage.positions.get("X"), self.stage.positions.get("Y")
        return None if x is None or y is None else (float(x), float(y))

    def _exchange_text(self) -> str:
        p = self.positions.settings.exchange_position
        return ", ".join(f"{a} {v:g} {self.stage.unit(a)}" for a, v in p.items())

    def _exchange_tip(self, _settings=None) -> None:
        self.b_exchange.setToolTip(f"move the stage to the exchange position: {self._exchange_text()} – the sample "
                                   "lowered first, or raised last (Lithography: Stage → Exchange position…)")

    def goto_exchange(self):
        """Exchange Out: all five axes to the exchange position, the sample kept away from the lens on the way."""
        if self.run_lock:
            self.notify("a schedule is running: the stage does not go to the exchange position")
            return None
        return self.move(dict(self.positions.settings.exchange_position), relative=False, clear_z=True,
                         question=f"Move the stage to the exchange position?\n\n{self._exchange_text()}")

    def exchange_in_problem(self) -> str:
        """Why Exchange In cannot start now ("": it can): the beam on, the SEM idle or imaging, the stage still."""
        if self.run_lock:
            return "a schedule is running"
        if self.exchange_in_blocked is None:
            return "no SEM imaging"
        if not self.link.connected:
            return "the SEM is not connected"
        if self.stage is None or not self.stage.link.connected:
            return "the stage is not connected"
        if not self.sem.state.get("hv_on"):
            return "the beam is off (HV)"
        if self.stage.busy:
            return "the stage is moving"
        cup = self.positions.settings.faraday
        if cup.x == 0.0 and cup.y == 0.0:
            return "the Faraday cup's position is not recorded (Faraday Cup → Set)"
        return self.exchange_in_blocked() or ""

    def exchange_in(self):
        """Exchange In: the stage to the Faraday cup (Z, T: :data:`EXCHANGE_IN`; R stays), the sample kept away from the
        lens on the way; once there :attr:`exchangedIn` – the SEM window finds the cup and aligns the rotation."""
        why = self.exchange_in_problem()
        if why:
            self.notify(f"Exchange In: {why}")
            return None
        cup = self.positions.settings.faraday
        to = {"X": float(cup.x), "Y": float(cup.y), **EXCHANGE_IN}
        text = ", ".join(f"{a} {v:g} {self.stage.unit(a)}" for a, v in to.items())
        return self.move(to, relative=False, clear_z=True, then=self.exchangedIn.emit,
                         question=f"Move the stage to the Faraday cup?\n\n{text}\n\nThere the cup is looked for at the lowest "
                                  "magnification; when it is found, R is turned until it is where it was recorded.")

    def goto_position(self, x: float, y: float):
        """Move X, Y to (x, y); Z and the focus stay."""
        return self.move({"X": float(x), "Y": float(y)}, relative=False)

    # ================================================================ helpers
    def notify(self, msg: str):
        self.log.appendPlainText(time.strftime("%H:%M:%S  ") + msg)

    def _call(self, fn, *a, what: str = ""):
        """Queue a HAL request; failures are reported when the reply comes back."""
        try:
            fut = fn(*a)
        except NotAvailable as e:
            self.notify(f"{e} – not available")
            return None
        except Exception as e:  # noqa: BLE001 - validation errors: shown at once
            self.notify(f"not sent: {e}")
            return None
        if isinstance(fut, concurrent.futures.Future):
            fut.add_done_callback(lambda f, w=what or getattr(fn, "__name__", "request"): self._report(f, w))
        return fut

    def _report(self, fut, what):
        if fut.cancelled():
            return
        e = fut.exception()
        if e is not None:
            QtCore.QMetaObject.invokeMethod(self, "_report_error", QtCore.Qt.QueuedConnection,
                                            QtCore.Q_ARG(str, f"{what}: {type(e).__name__}: {e}"))

    @QtCore.Slot(str)
    def _report_error(self, msg: str):
        self.notify(msg)

    def _user(self, fn, *a):
        """A control changed by the user (not by a readback)."""
        if not self._syncing:
            self._call(fn, *a)

    def _confirmed(self, question: str, fn, what: str):
        if self.confirm and QtWidgets.QMessageBox.question(self, "Microscope", question) != QtWidgets.QMessageBox.Yes:
            return None
        return self._call(fn, what=what)

    def _hv_value(self) -> float:
        """The box's voltage in the S-3000's steps (0.01 kV below 10 kV, 0.1 kV above)."""
        v = self.hv_set.value()
        return round(v, 2 if v < 10 else 1)

    def apply_hv(self):
        """The voltage box (Enter / leaving it): while HV is on, sent to the SEM (in its steps);
        while off, only kept for the next HV ON."""
        v = self._hv_value()
        if abs(self.hv_set.value() - v) > 1e-9:
            self.hv_set.setValue(v)
        s = self.sem.state
        if not s.get("hv_on") or (s.get("hv_kv") is not None and abs(s["hv_kv"] - v) < 1e-6):
            return None
        return self._call(self.sem.set_hv, f"{v:.2f}" if v < 10 else f"{v:.1f}", what="HV")

    def _build_advanced(self, parent) -> QtWidgets.QDialog:
        """Advanced… of the Stage group (not modal; every change applies at once and is saved)."""
        d = QtWidgets.QDialog(parent)
        d.setWindowTitle("Stage – Advanced")
        form = QtWidgets.QFormLayout(d)
        self.backlash = _dspin(0, 1000, 1, self.settings.stage_backlash_um, 10, " µm")
        self.backlash.setToolTip("X / Y always end a move travelling in + by at least this much "
                                 "(backlash clearing: a move ending in − overshoots and comes back); 0: off")
        self.backlash.valueChanged.connect(self._backlash_changed)
        form.addRow("X/Y approach", self.backlash)
        self.z_backlash = _dspin(0, 1000, 1, self.settings.stage_z_backlash_um, 10, " µm")
        self.z_backlash.setToolTip("Z always ends a move travelling in − (the sample going up) by at least this much: a move "
                                   "down, or up by less, first goes this much below the target – never above it; 0: off")
        self.z_backlash.valueChanged.connect(self._z_backlash_changed)
        form.addRow("Z approach", self.z_backlash)
        self.r_backlash = _dspin(0, 30, 2, self.settings.stage_r_backlash_deg, 0.1, "°")
        self.r_backlash.setToolTip("R always ends a move turning + by at least this much (backlash clearing: "
                                   "a move ending in − overshoots and comes back), at any angle; 0: off")
        self.r_backlash.valueChanged.connect(self._r_backlash_changed)
        form.addRow("R approach", self.r_backlash)
        self.cb_correct = QtWidgets.QCheckBox("Correct X/Y")  # the periodic error of the drives: the switch
        self.cb_correct.toggled.connect(self._correct_changed)
        self._correct_shown = None
        self._sync_correct()
        form.addRow(self.cb_correct)
        bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Close)
        bb.rejected.connect(d.close)
        form.addRow(bb)
        return d

    def stage_advanced(self):
        """The Stage group's Advanced… dialog."""
        self.advanced_dialog.show()
        self.advanced_dialog.raise_()
        self.advanced_dialog.activateWindow()

    def _backlash_changed(self, v):
        self.settings.stage_backlash_um = float(v)
        self.stage.backlash_um = float(v)
        try:
            self.settings.save()
        except OSError:
            pass

    def _z_backlash_changed(self, v):
        self.settings.stage_z_backlash_um = float(v)
        self.stage.z_backlash_um = float(v)
        try:
            self.settings.save()
        except OSError:
            pass

    def _r_backlash_changed(self, v):
        self.settings.stage_r_backlash_deg = float(v)
        self.stage.r_backlash_deg = float(v)
        try:
            self.settings.save()
        except OSError:
            pass

    def _sync_correct(self):
        """The switch as the stage has it (also changed by SEM → Tool → Stage periodic error and by a schedule)."""
        c, on = self.stage.correction, self.stage.correcting
        if self._correct_shown == (c, on) and self.cb_correct.isChecked() == on:
            return
        self._correct_shown = (c, on)
        self.cb_correct.blockSignals(True)
        self.cb_correct.setChecked(on)
        self.cb_correct.blockSignals(False)
        self.cb_correct.setEnabled(c is not None)
        self.cb_correct.setToolTip(
            "the stage's X / Y encoders read wrong by a few µm, the same at every turn of the lead screws (1 mm): corrected "
            "in every move and position shown – "
            + (c.describe() if c is not None else "not measured yet (SEM → Tool → Stage periodic error…)")
            + ".  Switching it shifts all positions by up to that much: align the chip again.  A schedule switches it by "
              "its own setting while it runs")

    def _correct_changed(self, on):
        try:
            self.stage.set_correcting(bool(on))
        except RuntimeError as e:  # the stage is moving
            self.cb_correct.blockSignals(True)
            self.cb_correct.setChecked(self.stage.correcting)
            self.cb_correct.blockSignals(False)
            self.notify(str(e))
            return
        self.settings.stage_correcting = bool(on)
        self.notify("stage: X / Y " + ("corrected for the drives' periodic error" if on else "as the encoders read"))
        try:
            self.settings.save()
        except OSError:
            pass

    def _trackball_changed(self, v):
        v = int(v)
        self.l_trackball.setText(TRACKBALL_SPEEDS[v])
        self.settings.stage_trackball_speed = v
        try:
            self.settings.save()
        except OSError:
            pass
        self._call(self.stage.set_trackball_speed, v, what="trackball speed")

    def _stage_poll_changed(self, v):
        self.stage.set_polling(v)
        self.settings.stage_polling = bool(v)

    def refresh_sem(self):
        """Read All: every SEM setting but the focus (read all the time), the chamber pressure and the vacuum mode."""
        self._call(self.sem.read_vacuum, what="SEM read vacuum")
        return self._call(self.sem.refresh, ON_DEMAND_ITEMS, what="SEM read all")

    read_all = refresh_sem

    def open_presets(self):
        """The beam preset dialog (one instance, non-modal)."""
        d = getattr(self, "presets", None)
        if d is None:
            d = self.presets = BeamPresetDialog(self.sem, self.settings, self)
        d.show()
        d.raise_()
        d.activateWindow()
        return d

    def refresh_stage(self):
        if self.stage is not None:
            self._call(self.stage.refresh, what="stage read")

    def links(self) -> list:
        """The SEM's link and the stage controller's (if any)."""
        return self.link.links()

    def reconnect(self, which: str | None = None):
        """Reconnect the SEM's link, the stage's (*which*: "sem" / "stage") or both – any time."""
        for k in self.links():
            if which is not None and k.role != which:
                continue
            self.notify(f"{k.name}: reconnecting {k.port}…")
            fut = k.reconnect()
            fut.add_done_callback(lambda f, k=k: None if f.cancelled() or f.exception() is None else
                                  QtCore.QMetaObject.invokeMethod(
                                      self, "_report_error", QtCore.Qt.QueuedConnection,
                                      QtCore.Q_ARG(str, f"{k.name}: not connected – {f.exception()}")))

    # ================================================================ stage actions
    def stop_all(self):
        if self.stage is None:
            return
        self.stage.stop()
        self.notify("STOP sent to all axes")

    @property
    def motion_enabled(self) -> bool:
        """False while a move is in progress (a second one would be refused)."""
        return self.stage is not None and not self.stage.busy

    def _show_move_state(self):
        free = not self.stage.busy
        self.positions.set_motion_enabled(free)
        self.b_exchange.setEnabled(free and not self.run_lock)
        why = self.exchange_in_problem()
        self.b_exchange_in.setEnabled(not why)
        tip = ("move the stage to the Faraday cup, Z {Z:g} µm, T {T:g}°; find the cup at the lowest magnification and align the "
               "rotation with it").format(**EXCHANGE_IN) + (f" – not now: {why}" if why else "")
        if self.b_exchange_in.toolTip() != tip:
            self.b_exchange_in.setToolTip(tip)

    def open_move_dialog(self, axis: str):
        """Direct move of one axis (double-click on its readout)."""
        if not self.motion_enabled:
            self.notify("a stage move is in progress – wait for it to end (or STOP)")
            return None
        d = MoveDialog(axis, self.stage.unit(axis), self.stage.positions.get(axis), self)
        d.setAttribute(QtCore.Qt.WA_DeleteOnClose)
        d.accepted.connect(lambda: self.move({axis: d.value()}, relative=d.relative(), confirm=False))
        d.open()
        return d

    def move(self, targets: dict, relative: bool, confirm: bool | None = None, clear_z: bool = False,
             question: str | None = None, then=None):
        """*then*: called once the stage has arrived (not after STOP, an error or Abort)."""
        if not self.motion_enabled:
            self.notify("a stage move is in progress – wait for it to end (or STOP)")
            return None
        desc = ", ".join(f"{a} {'by ' if relative else 'to '}{v:+g} {self.stage.unit(a)}" if relative else
                         f"{a} to {v:g} {self.stage.unit(a)}" for a, v in targets.items())
        if (self.confirm if confirm is None else confirm) and QtWidgets.QMessageBox.question(
                self, "Move stage", question or f"Move {desc}?") != QtWidgets.QMessageBox.Yes:
            return None
        fut = self._call(self.stage.move, targets, relative, True, clear_z, what=f"move {desc}")
        if fut is not None:
            self.notify(f"move: {desc}")
            self._move_dialog(fut, desc, then)
        return fut

    def _move_dialog(self, fut, desc: str, then=None) -> None:
        """Every move: the modal Stage moving window (live positions, STOP) until it has ended."""
        from .movewait import StageMoveDialog

        if fut.done() and (fut.cancelled() or fut.exception() is None):
            if then is not None and not fut.cancelled():
                then()
            return
        d = StageMoveDialog(self.stage, fut, desc, self.b_stop.window())  # the window showing the Stage panel
        d.setWindowModality(QtCore.Qt.ApplicationModal)
        d.setAttribute(QtCore.Qt.WA_DeleteOnClose)
        self.move_dialog = d
        d.finished.connect(lambda _=0: setattr(self, "move_dialog", None))
        if then is not None:
            d.accepted.connect(lambda: QtCore.QTimer.singleShot(0, self, then))  # (once the window is gone)
        d.show()  # application-modal (open() would make it window-modal only)

    # ================================================================ updates
    def _tick(self):
        for ev in self._sub.drain():
            if ev.message and ev.kind in ("state", "error", "info", "stage", "stage_event"):
                self.notify(ev.message)
        self._sync_all()

    def _sync_all(self):
        s = self.sem.state
        self._syncing = True
        try:
            hv_on = s.get("hv_on")
            self._hv_button(hv_on)
            emi = s.get("emission")
            tip = ("switch the high voltage on / off (asks first) – HV is "
                   + ("on" if hv_on else "off" if hv_on is False else "not read yet")
                   + (f", emission {emi} µA" if emi is not None else ""))
            if self.b_hv.toolTip() != tip:
                self.b_hv.setToolTip(tip)
            sp = s.get("hv_kv")  # on: the SEM's voltage; off: the box keeps the value HV ON will use
            pending = getattr(self.sem, "pending", lambda name: False)("hv")  # (not back to the old one meanwhile)
            if hv_on and sp is not None and not self.hv_set.hasFocus() and not pending:
                self.hv_set.setValue(sp)
            mag = s.get("mag")
            if not self.mag_combo.view().isVisible():
                i = MAGNIFICATIONS.index(mag) if mag in MAGNIFICATIONS else -1
                if i < 0:
                    self.mag_combo.setPlaceholderText(_fmt_mag(mag))
                if self.mag_combo.currentIndex() != i:
                    self.mag_combo.setCurrentIndex(i)
            wd = s.get("wd_mm")
            if isinstance(wd, float) and abs(self.wd.value() - wd) > 5e-4 and not self.wd.hasFocus():
                self.wd.blockSignals(True)
                self.wd.setValue(wd)
                self.wd.blockSignals(False)
            for box, key in ((self.focus_c, "focus_coarse"), (self.focus_f, "focus_fine"),
                             (self.stig_x, "stig_x"), (self.stig_y, "stig_y"), (self.beam_c, "beam_coarse"),
                             (self.beam_f, "beam_fine"), (self.cont, "contrast"), (self.brt, "brightness")):
                v = s.get(key)
                if isinstance(v, int) and box.value() != v and not box.hasFocus():
                    box.setValue(v)
            rot = s.get("rotation")  # 0 … 359 from the SEM, shown −180 … 180
            if isinstance(rot, int) and not self.rotation.hasFocus():
                shown = rot - 360 if rot > 180 else rot
                if self.rotation.value() != shown:
                    self.rotation.setValue(shown)
            self.sem.watch_vacuum = self.adv.isVisible()
            for lab, item, text in ((self.pressure, "VACD", pressure_text(s.get("pressure"))),
                                    (self.vacuum, "VAC", vacuum_text(s.get("vacuum")))):
                err = self.sem.vacuum_errors.get(item)
                lab.setText("not available" if err else text)
                tip = lab.property("tip") or lab.toolTip()
                lab.setProperty("tip", tip)
                if lab.toolTip() != (new := f"{tip}\n{err}" if err else tip):
                    lab.setToolTip(new)
            if s.get("running") is not None:
                self.b_run.setChecked(not s["running"])
                self.b_run.setText("Frozen – Run" if not s["running"] else "Freeze")
            if s.get("scan") in SCAN_MODES:
                self.scan_combo.setCurrentIndex(self.scan_combo.findData(s["scan"]))
            det = s.get("detector")
            if det and self.det_combo.findText(det) >= 0:
                self.det_combo.setCurrentIndex(self.det_combo.findText(det))
        finally:
            self._syncing = False
        self._sync_links()
        if self.stage is not None:
            self._sync_stage()

    def _sync_stage(self):
        st = self.stage
        for a in DRO_AXES:
            p = st.positions.get(a)
            self.dro[a].setText("—" if p is None else (f"{p:,.1f}" if st.unit(a) == "µm" else f"{p:.3f}"))
            state = st.motion_state(a)
            if state != self.dro_state[a]:  # the motion state: the value's colour, in its tooltip
                self.dro_state[a] = state
                self.dro[a].setStyleSheet(_DRO_STYLE % _STATE_COLOR.get(state, "#7f7"))
                self.dro[a].setToolTip(f"{a}: {state} – double-click: move {a}")
        self._show_move_state()
        self._sync_correct()
        self.l_poll.setText(self._poll_text())

    def _sync_links(self):
        parts = []
        for k in self.links():
            c = STATE_COLORS.get(k.state, "#ccc")
            parts.append(f"<b style='color:{c}'>{STATE_TEXT.get(k.state, k.state.upper())}</b> "
                         f"{'Stage ' if k.role == 'stage' else 'SEM '}{k.port}")
        text = " &nbsp;|&nbsp; ".join(parts)
        if self.l_link.text() != text:
            self.l_link.setText(text)
            self.l_link.setToolTip("\n".join(f"{k.name} ({k.port}): {k.state}" + (f" – {k.error}" if k.error else "")
                                             for k in self.links()))
        # greyed while its port is not connected (Reconnect: the toolbar / the Hardware menu)
        sem_ok = self.link.connected
        if self.column_box.isEnabled() != sem_ok:
            self.column_box.setEnabled(sem_ok)
            self.column_box.setToolTip("" if sem_ok else "SEM not connected – Reconnect (Hardware menu)")
        st_ok = self.stage is not None and self.stage.link.connected
        if self.stage is not None and self.stage_box.isEnabled() != st_ok:
            self.stage_box.setEnabled(st_ok)
            self.stage_box.setToolTip("" if st_ok else "stage not connected – Reconnect (Hardware menu)")
        busy = self.link.busy_with
        self.l_bus.setText(f"SEM port: {busy}" + (f" (+{self.link.pending} queued)" if self.link.pending else "")
                           if busy else "SEM port idle")

    def _poll_text(self) -> str:
        st = self.stage
        if st is None:
            return "no stage"
        if st.recovering is not None:
            return st.recovery_text()
        p = st.poll_period_s() if st.polling else None
        tasks = [t for k in self.links() for t in k.poller.tasks()]
        self.l_poll.setToolTip("background reads – measured read time / period:\n" + "\n".join(
            f"{t.name}: {t.cost:.2f} s / " + (f"{t.period:.1f} s" if t.period else "–") for t in tasks))
        return ("stage auto-read off" if not st.polling else
                f"stage read every {p:.1f} s" + (" (moving)" if st.busy or st.moving else "") if p
                else "stage auto-read on")

    # ================================================================ lifecycle
    def closeEvent(self, ev):  # noqa: N802
        self.timer.stop()
        self._sub.close()
        if getattr(self, "advanced_dialog", None) is not None:  # (none without a stage)
            self.advanced_dialog.close()
        try:
            self.settings.save()
        except OSError:
            pass
        if self.owns_link:
            self.link.close()
        super().closeEvent(ev)


# ==================================================================== stage widgets
class StagePositionsPanel(QtWidgets.QWidget):
    """The named stage positions, one per line: ``Name: (x, y)  [Set] [Goto]`` – the calibration
    sample, the Faraday cup and the Stage center first, then the user's own (with [Rename] [Delete]);
    under them [Add Custom Location] [Align Rotation using Faraday Cup].  *Set*: the
    stage's X, Y now (asks first); *Goto*: X, Y (Z and the focus stay).  No Z is kept: the
    Lithography runs at the field size's Z.  Saved at once (``litho.json``, shared with the
    Lithography window, which draws them)."""

    gotoRequested = QtCore.Signal(float, float)
    #: Align Rotation using Faraday Cup (beside Add Custom Location): the SEM window turns R until the cup
    #: is where recorded
    alignRotationRequested = QtCore.Signal()
    messaged = QtCore.Signal(str)  # what an action did (also in msg)
    LABELS = {"calibration": "Calibration Position", "faraday": "Faraday Cup", "centre": "Stage Center"}

    def __init__(self, settings, stage_position=None, confirm: bool = True, parent=None):
        from ..litho.module.tabs import PositionsHub

        super().__init__(parent)
        self.settings = settings
        self.stage_position = stage_position or (lambda: None)  # () -> (x, y) | None
        self.confirm = confirm
        self._motion = True
        v = QtWidgets.QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(4)
        # the fixed positions, always shown; the custom ones under them, scrolled past CUSTOM_SHOWN
        self._rows = QtWidgets.QWidget()
        self.grid = QtWidgets.QGridLayout(self._rows)
        self._custom_rows = QtWidgets.QWidget()
        self.custom_grid = QtWidgets.QGridLayout(self._custom_rows)
        for g in (self.grid, self.custom_grid):
            g.setContentsMargins(0, 0, 0, 0)
            g.setHorizontalSpacing(6)
            g.setVerticalSpacing(2)
        v.addWidget(self._rows)
        self.custom_scroll = QtWidgets.QScrollArea()
        self.custom_scroll.setWidget(self._custom_rows)
        self.custom_scroll.setWidgetResizable(True)
        self.custom_scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        self.custom_scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        self.custom_scroll.setSizePolicy(QtWidgets.QSizePolicy.Preferred, QtWidgets.QSizePolicy.Fixed)
        v.addWidget(self.custom_scroll)
        h = QtWidgets.QHBoxLayout()
        self.b_add = QtWidgets.QPushButton("Add Custom Location")
        self.b_add.setToolTip("a new position at the stage's X, Y now")
        self.b_add.clicked.connect(self.add_custom)
        h.addWidget(self.b_add)
        self.b_align = QtWidgets.QPushButton("Align Rotation using Faraday Cup")
        self.b_align.setToolTip("with the Faraday cup in view: centre it from an image, then turn R about the Stage "
                                "center until the cup is where it was recorded (repeated until centred)")
        self.b_align.clicked.connect(lambda _=False: self.alignRotationRequested.emit())
        h.addWidget(self.b_align)  # (the two: the full width)
        v.addLayout(h)
        self.add_row = h
        #: what the last action did; shown here while it has text, unless inline_messages is False (the
        #: Microscope window: its messages instead – messaged)
        self.msg = QtWidgets.QLabel()
        self.msg.setWordWrap(True)
        self.msg.setStyleSheet(_NOTE)
        self.msg.hide()
        self.inline_messages = True
        v.addWidget(self.msg)
        self.rows: dict = {}  # name -> {"label", "value", "set", "goto", ("rename", "delete")}
        PositionsHub.instance().changed.connect(self._hub_changed)
        self.refresh()

    # ---------------------------------------------------------------- view
    def label(self, p) -> str:
        return self.LABELS.get(p.role, p.name)

    #: the custom positions' list: this many lines high, empty or not (more scroll)
    CUSTOM_SHOWN = 2

    def refresh(self) -> None:
        for grid in (self.grid, self.custom_grid):
            while grid.count():
                it = grid.takeAt(0)
                w = it.widget()
                if w is not None:  # off the panel at once (deleteLater alone leaves it shown until then)
                    w.hide()
                    w.setParent(None)
                    w.deleteLater()
        self.rows = {}
        rows = {True: 0, False: 0}  # the next line of the fixed / the custom grid
        custom_lines = []  # the first line of each custom position
        for p in self.settings.stage_positions:
            grid = self.grid if p.fixed else self.custom_grid
            r = rows[bool(p.fixed)]
            if not p.fixed:
                custom_lines.append(r)
            row = {"label": QtWidgets.QLabel(self.label(p) + ":"),
                   "value": QtWidgets.QLabel(f"({p.x:.1f}, {p.y:.1f})")}
            row["value"].setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
            buttons = [("set", "Set", f"{self.label(p)}: the stage's X, Y now", lambda _=False, n=p.name: self.set_here(n)),
                       ("goto", "Goto", f"move X, Y to {self.label(p)} (Z and the focus stay)",
                        lambda _=False, n=p.name: self.goto(n))]
            if not p.fixed:  # (small: a custom position is one line)
                buttons += [("rename", "✎", f"rename {p.name}", lambda _=False, n=p.name: self.rename(n)),
                            ("delete", "✕", f"delete {p.name}", lambda _=False, n=p.name: self.delete(n))]
            cell = row["label"]
            if not p.fixed:  # a custom position: one line – its name, ✎ ✕, then as the fixed ones
                cell = QtWidgets.QWidget()
                ch = QtWidgets.QHBoxLayout(cell)
                ch.setContentsMargins(0, 0, 0, 0)
                ch.setSpacing(2)
                ch.addWidget(row["label"])
            grid.addWidget(cell, r, 0)
            grid.addWidget(row["value"], r, 1)
            for k, (key, text, tip, fn) in enumerate(buttons):  # Set, Goto: one line, sharing the width left
                b = QtWidgets.QToolButton() if key in ("rename", "delete") else QtWidgets.QPushButton()
                b.setText(text)
                b.setToolTip(tip)
                b.clicked.connect(fn)
                row[key] = b
                if key in ("rename", "delete"):
                    b.setAutoRaise(True)
                    ch.addWidget(b)
                else:
                    b.setMinimumWidth(b.fontMetrics().horizontalAdvance(text) + 18)  # (not the style's minimum)
                    b.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
                    grid.addWidget(b, r, 2 + k)
            if not p.fixed:
                ch.addStretch(1)
            rows[bool(p.fixed)] = r + 1
            self.rows[p.name] = row
        for grid in (self.grid, self.custom_grid):  # the width left: Set and Goto's, evenly
            grid.setColumnStretch(4, 0)
            grid.setColumnStretch(2, 1)
            grid.setColumnStretch(3, 1)
        self._fit_custom(custom_lines, rows[False])
        self.set_motion_enabled(self._motion)

    def _fit_custom(self, starts: list, n_lines: int) -> None:
        """The custom positions' list CUSTOM_SHOWN lines high, also with fewer (or none); more scroll.  Its columns line up with the fixed positions' (theirs: a column as wide as the scroll bar at
        the end while it is shown)."""
        sc = self.custom_scroll
        g, fg = self.custom_grid, self.grid
        more = len(starts) > self.CUSTOM_SHOWN
        sbw = self.style().pixelMetric(QtWidgets.QStyle.PM_ScrollBarExtent)
        fg.setColumnMinimumWidth(4, sbw if more and starts else 0)  # (an empty column: no spacing before it)
        for c in range(4):
            w = max((it.widget().minimumWidth() if c >= 2  # (Set / Goto: their narrow minimum, stretched)
                     else min(it.widget().sizeHint().width(), it.widget().maximumWidth())
                     for grid in (fg, g) for i in range(grid.count())
                     for it in (grid.itemAt(i),) if it.widget() is not None
                     and grid.getItemPosition(i)[1] == c and grid.getItemPosition(i)[3] == 1), default=0)
            for grid in (fg, g):
                grid.setColumnMinimumWidth(c, w)
        self._custom_rows.adjustSize()
        # a line: as high as a fixed position's, or a custom one's (its ✎ ✕ buttons) – the same with none
        tb = QtWidgets.QToolButton()
        tb.setText("✎")
        tb.setAutoRaise(True)
        line = max([tb.sizeHint().height()]
                   + [grid.itemAtPosition(r, c).widget().sizeHint().height() for grid in (fg, g)
                      for r in range(grid.rowCount()) for c in range(4) if grid.itemAtPosition(r, c) is not None])
        tb.deleteLater()
        h = self.CUSTOM_SHOWN * line + g.verticalSpacing() * (self.CUSTOM_SHOWN - 1)
        for r in range(max(n_lines, g.rowCount())):  # (each line as high as a reserved one: whole lines scroll)
            g.setRowMinimumHeight(r, line if r < n_lines else 0)
        sc.setVerticalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOn if more else QtCore.Qt.ScrollBarAlwaysOff)
        sc.setFixedHeight(h + 2 * sc.frameWidth())

    def set_motion_enabled(self, on: bool) -> None:
        """Set / Goto / Add only while no move is in progress."""
        self._motion = bool(on)
        for row in self.rows.values():
            for key in ("set", "goto"):
                if key in row:
                    row[key].setEnabled(self._motion)
        self.b_add.setEnabled(self._motion)
        self.b_align.setEnabled(self._motion)

    def _hub_changed(self, settings) -> None:
        if settings is self.settings:
            self.refresh()

    # ---------------------------------------------------------------- actions
    def _position(self, name: str):
        return self.settings.positions().get(name)

    def _ask(self, title: str, text: str) -> bool:
        return not self.confirm or QtWidgets.QMessageBox.question(self, title, text) == QtWidgets.QMessageBox.Yes

    def _here(self):
        xy = self.stage_position()
        if xy is None:
            self._say("the stage position is not known (microscope not connected?)")
        return xy

    def _save(self, text: str) -> None:
        from ..litho.module.tabs import PositionsHub

        try:
            self.settings.save()
        except OSError as e:
            text = f"{text} – not saved: {e}"
        self._say(text)
        PositionsHub.instance().changed.emit(self.settings)  # this panel and the Lithography window

    def _say(self, text: str) -> None:
        self.msg.setText(text)
        self.msg.setVisible(bool(text) and self.inline_messages)
        if text:
            self.messaged.emit(text)

    def set_here(self, name: str) -> None:
        p, xy = self._position(name), self._here()
        if p is None or xy is None:
            return
        if not self._ask("Set position", f"Set {self.label(p)} to the stage's ({xy[0]:.1f}, {xy[1]:.1f})?"):
            return
        self.settings.set_position(name, *xy)
        self._save(f"{self.label(p)} set to ({xy[0]:.1f}, {xy[1]:.1f})")

    def goto(self, name: str) -> None:
        p = self._position(name)
        if p is not None:
            self.gotoRequested.emit(p.x, p.y)

    def add_custom(self) -> str | None:
        xy = self._here()
        if xy is None:
            return None
        p = self.settings.add_position(self.settings.custom_name(), *xy)
        self._save(f"{p.name} added at ({p.x:.1f}, {p.y:.1f})")
        return p.name

    def rename(self, name: str, new: str | None = None) -> None:
        if new is None:
            new, ok = QtWidgets.QInputDialog.getText(self, "Rename position", "Name", text=name)
            if not ok:
                return
        try:
            self.settings.rename_position(name, new)
        except ValueError as e:
            self._say(str(e))
            return
        self._save(f"{name} renamed {new.strip()}")

    def delete(self, name: str) -> None:
        if self._position(name) is None or not self._ask("Delete position", f"Delete {name}?"):
            return
        self.settings.delete_position(name)
        self._save(f"{name} deleted")


class DROLabel(QtWidgets.QLabel):
    """A digital-readout value; double-click opens the move dialog."""

    double_clicked = QtCore.Signal()

    def mouseDoubleClickEvent(self, ev):  # noqa: N802
        self.double_clicked.emit()
        super().mouseDoubleClickEvent(ev)


class MoveDialog(QtWidgets.QDialog):
    """Move one axis: to a position (pre-filled with the current one) or by a distance."""

    def __init__(self, axis: str, unit: str, current: float | None, parent=None):
        super().__init__(parent)
        self.axis, self.current = axis, current
        self.setWindowTitle(f"Move {axis}")
        lay = QtWidgets.QFormLayout(self)
        cur = QtWidgets.QLabel("—" if current is None else
                               (f"{current:,.1f} {unit}" if unit == "µm" else f"{current:.3f} {unit}"))
        cur.setFont(QtGui.QFont("Consolas", 14, QtGui.QFont.Bold))
        lay.addRow("Current", cur)
        self.rb_abs = QtWidgets.QRadioButton("to")
        self.rb_rel = QtWidgets.QRadioButton("by")
        r = QtWidgets.QHBoxLayout()
        r.addWidget(self.rb_abs)
        r.addWidget(self.rb_rel)
        r.addStretch(1)
        lay.addRow("Move", r)
        self.val = _dspin(-1e6, 1e6, 1 if unit == "µm" else 3, 0.0, 10.0 if unit == "µm" else 1.0, f" {unit}")
        self.val.setFont(QtGui.QFont("Consolas", 14))
        if axis == "R":
            self.val.setToolTip("to: any angle, modulo 360°, the nearest way; by: turned by exactly this much, whole turns too")
        lay.addRow(axis, self.val)
        self.rb_abs.toggled.connect(self._mode)
        if current is None:
            self.rb_rel.setChecked(True)
            self.rb_abs.setEnabled(False)  # position not read yet: relative only
        else:
            self.rb_abs.setChecked(True)
        bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        bb.button(QtWidgets.QDialogButtonBox.Ok).setText("Move")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addRow(bb)
        self.val.setFocus()
        self.val.selectAll()

    def _mode(self, absolute: bool):
        self.val.setValue(self.current if absolute and self.current is not None else 0.0)
        self.val.selectAll()

    def relative(self) -> bool:
        return self.rb_rel.isChecked()

    def value(self) -> float:
        return self.val.value()


# ==================================================================== beam presets
PRESET_COLUMNS = (("beam_coarse", "Beam C"), ("beam_fine", "Beam F"), ("stig_x", "Stig X"), ("stig_y", "Stig Y"),
                  ("contrast", "Contrast"), ("brightness", "Brightness"))
assert [k for k, _ in PRESET_COLUMNS] == list(PRESET_KEYS)


class BeamPresetDialog(QtWidgets.QDialog):
    """Named presets of beam 1 (coarse / fine), stigmator X / Y and contrast / brightness.

    *Save current…* reads the six settings fresh from the SEM and stores them
    under a name; *Recall* sends the selected preset (double-click does the
    same).  Names and values can be edited in the table.  Presets are kept in
    the microscope settings file and saved on every change.
    """

    _read_done = QtCore.Signal(object, object, object)  # (name, values | None, error | None) – from the port thread
    _sent = QtCore.Signal(str, object)  # (name, error | None)

    def __init__(self, sem: SEMControl, settings: MicroscopeSettings, parent=None):
        super().__init__(parent)
        self.sem, self.settings = sem, settings
        self.setWindowTitle("Beam presets")
        self.resize(720, 360)
        self._filling = False
        lay = QtWidgets.QVBoxLayout(self)
        self.table = QtWidgets.QTableWidget(0, 1 + len(PRESET_COLUMNS))
        self.table.setHorizontalHeaderLabels(["Name"] + [t for _, t in PRESET_COLUMNS])
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QtWidgets.QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.EditKeyPressed
                                   | QtWidgets.QAbstractItemView.SelectedClicked)
        self.table.verticalHeader().setVisible(False)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QtWidgets.QHeaderView.Stretch)
        for i in range(1, self.table.columnCount()):
            hh.setSectionResizeMode(i, QtWidgets.QHeaderView.ResizeToContents)
        self.table.itemChanged.connect(self._edited)
        self.table.itemDoubleClicked.connect(lambda _it: self.recall())
        self.table.itemSelectionChanged.connect(self._sync_buttons)
        lay.addWidget(self.table, 1)

        self.l_current = QtWidgets.QLabel()
        self.l_current.setStyleSheet(_NOTE)
        lay.addWidget(self.l_current)

        row = QtWidgets.QHBoxLayout()
        self.b_save = QtWidgets.QPushButton("Save current…")
        self.b_save.setToolTip("read the six settings from the SEM and store them under a new name")
        self.b_save.clicked.connect(lambda: self.save_current())
        self.b_update = QtWidgets.QPushButton("Update from SEM")
        self.b_update.setToolTip("overwrite the selected preset with the SEM's current settings")
        self.b_update.clicked.connect(self.update_selected)
        self.b_recall = QtWidgets.QPushButton("Recall")
        self.b_recall.setToolTip("send the selected preset to the SEM (double-clicking a row does the same)")
        self.b_recall.setStyleSheet("font-weight:bold")
        self.b_recall.clicked.connect(lambda: self.recall())
        self.b_up = QtWidgets.QPushButton("▲")
        self.b_up.setToolTip("move up")
        self.b_up.clicked.connect(lambda: self.move_selected(-1))
        self.b_down = QtWidgets.QPushButton("▼")
        self.b_down.setToolTip("move down")
        self.b_down.clicked.connect(lambda: self.move_selected(+1))
        self.b_delete = QtWidgets.QPushButton("Delete")
        self.b_delete.clicked.connect(self.delete_selected)
        for b in (self.b_save, self.b_update, self.b_recall):
            row.addWidget(b)
        row.addStretch(1)
        for b in (self.b_up, self.b_down, self.b_delete):
            row.addWidget(b)
        b = QtWidgets.QPushButton("Close")
        b.clicked.connect(self.close)
        row.addWidget(b)
        lay.addLayout(row)
        self.l_msg = QtWidgets.QLabel(" ")
        lay.addWidget(self.l_msg)

        self._read_done.connect(self._on_read)
        self._sent.connect(self._on_sent)
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self._show_current)
        self.timer.start(500)
        self._fill()
        self._show_current()

    # ---------------------------------------------------------------- model
    @property
    def presets(self) -> list:
        return self.settings.beam_presets

    def _save(self):
        try:
            self.settings.save()
        except OSError as e:
            self._msg(f"presets not saved: {e}", error=True)

    def _msg(self, text: str, error: bool = False):
        self.l_msg.setText(text)
        self.l_msg.setStyleSheet("color:#f77" if error else "color:#9c9")
        parent = self.parent()
        if parent is not None and hasattr(parent, "notify"):
            parent.notify("beam presets: " + text)

    def _index(self, name: str) -> int:
        return next((i for i, p in enumerate(self.presets) if p.get("name") == name), -1)

    def selected(self) -> int:
        rows = self.table.selectionModel().selectedRows()
        return rows[0].row() if rows else -1

    def _fill(self, select: int | None = None):
        self._filling = True
        try:
            self.table.setRowCount(len(self.presets))
            for r, p in enumerate(self.presets):
                self.table.setItem(r, 0, QtWidgets.QTableWidgetItem(str(p.get("name", ""))))
                for c, (k, _t) in enumerate(PRESET_COLUMNS, start=1):
                    it = QtWidgets.QTableWidgetItem(str(p.get(k, "")))
                    it.setTextAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter)
                    self.table.setItem(r, c, it)
        finally:
            self._filling = False
        if select is not None and 0 <= select < len(self.presets):
            self.table.selectRow(select)
        self._sync_buttons()

    def _sync_buttons(self):
        r = self.selected()
        for b in (self.b_update, self.b_recall, self.b_delete):
            b.setEnabled(r >= 0)
        self.b_up.setEnabled(r > 0)
        self.b_down.setEnabled(0 <= r < len(self.presets) - 1)

    def _show_current(self):
        s = self.sem.state
        self.l_current.setText("SEM now:   " + "   ".join(
            f"{t} {s.get(k) if s.get(k) is not None else '—'}" for k, t in PRESET_COLUMNS))

    # ---------------------------------------------------------------- editing in the table
    def _edited(self, item):
        if self._filling:
            return
        r, c = item.row(), item.column()
        p = self.presets[r]
        text = item.text().strip()
        if c == 0:
            if not text:
                self._msg("a preset needs a name", error=True)
            elif self._index(text) not in (-1, r):
                self._msg(f"a preset named {text!r} exists already", error=True)
            else:
                p["name"] = text
                self._save()
        else:
            key, title = PRESET_COLUMNS[c - 1]
            lo, hi = self.sem.preset_limits(key)
            try:
                v = int(text)
                if not lo <= v <= hi:
                    raise ValueError
            except ValueError:
                self._msg(f"{title} must be a whole number {lo}…{hi}", error=True)
            else:
                p[key] = v
                self._save()
        # re-show the stored values (reverts a refused edit); deferred: the editor is still closing
        QtCore.QTimer.singleShot(0, lambda: self._fill(select=r))

    # ---------------------------------------------------------------- actions
    def _new_name(self) -> str:
        n = len(self.presets) + 1
        while self._index(f"Preset {n}") >= 0:
            n += 1
        return f"Preset {n}"

    def save_current(self, name: str | None = None):
        """Read the settings from the SEM and store them as *name* (asked when not given)."""
        if name is None:
            name, ok = QtWidgets.QInputDialog.getText(self, "Save beam preset", "Name:", text=self._new_name())
            if not ok:
                return None
        name = name.strip()
        if not name:
            return self._msg("a preset needs a name", error=True)
        if self._index(name) >= 0 and QtWidgets.QMessageBox.question(
                self, "Beam presets", f"Overwrite the preset {name!r}?") != QtWidgets.QMessageBox.Yes:
            return None
        return self._read(name)

    def update_selected(self):
        r = self.selected()
        if r < 0:
            return None
        name = self.presets[r]["name"]
        if QtWidgets.QMessageBox.question(self, "Beam presets", f"Overwrite {name!r} with the SEM's current "
                                          "settings?") != QtWidgets.QMessageBox.Yes:
            return None
        return self._read(name)

    def _read(self, name: str):
        try:
            fut = self.sem.read_preset()
        except Exception as e:  # noqa: BLE001 - link closed / refused
            return self._msg(f"cannot read the SEM: {e}", error=True)
        self._msg(f"reading the SEM settings for {name!r}…")
        self.b_save.setEnabled(False)
        fut.add_done_callback(lambda f: self._read_done.emit(
            name, None if f.cancelled() or f.exception() else f.result(),
            "cancelled" if f.cancelled() else f.exception()))
        return fut

    def _on_read(self, name, values, error):
        self.b_save.setEnabled(True)
        if values is None:
            return self._msg(f"{name!r} not saved – reading the SEM failed: {error}", error=True)
        entry = {"name": name, **values}
        i = self._index(name)
        if i >= 0:
            self.presets[i] = entry
        else:
            self.presets.append(entry)
            i = len(self.presets) - 1
        self._save()
        self._fill(select=i)
        self._msg(f"saved {name!r}")
        return None

    def recall(self, name: str | None = None):
        """Send the selected preset (or the one called *name*) to the SEM."""
        i = self.selected() if name is None else self._index(name)
        if i < 0:
            return None
        p = self.presets[i]
        try:
            fut = self.sem.apply_preset(p)
        except Exception as e:  # noqa: BLE001 - incomplete / out-of-range preset, link refused
            self._msg(f"{p.get('name')!r} not sent: {e}", error=True)
            return None
        self._msg(f"sending {p['name']!r}…")
        fut.add_done_callback(lambda f, n=p["name"]: self._sent.emit(
            n, "cancelled" if f.cancelled() else f.exception()))
        return fut

    def _on_sent(self, name, error):
        if error is None:
            self._msg(f"recalled {name!r}")
        else:
            self._msg(f"recalling {name!r} failed: {error}", error=True)

    def move_selected(self, step: int):
        r = self.selected()
        j = r + step
        if r < 0 or not 0 <= j < len(self.presets):
            return
        self.presets[r], self.presets[j] = self.presets[j], self.presets[r]
        self._save()
        self._fill(select=j)

    def delete_selected(self):
        r = self.selected()
        if r < 0:
            return
        name = self.presets[r]["name"]
        if QtWidgets.QMessageBox.question(self, "Beam presets", f"Delete the preset {name!r}?") \
                != QtWidgets.QMessageBox.Yes:
            return
        del self.presets[r]
        self._save()
        self._fill(select=min(r, len(self.presets) - 1))
        self._msg(f"deleted {name!r}")
