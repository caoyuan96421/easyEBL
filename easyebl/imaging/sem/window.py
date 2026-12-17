"""The SEM main window."""
from __future__ import annotations

import math
import os
import time

import numpy as np

from PySide6 import QtCore, QtGui, QtWidgets

from ..engine import SATURATION_WARN, EngineState, ImagingEngine, speed_by_name, speed_of
from ..export import auto_levels, save_frame
from .advanced import AdvancedDialog, SaveSettings
from .display import ContrastBrightness, format_length
from ...microscope.control import MicroscopeControl, StubMicroscope
from .panels import CapturePanel, FieldOfViewPanel, ImagePanel, ScanPanel
from ...gui.icons import icon, tool_bar
from .view import SEMImageView, render_annotated

__all__ = ["SEMWindow", "apply_dark_theme"]

STATE_COLORS = {
    EngineState.IDLE: "#888",
    EngineState.STARTING: "#fb0",
    EngineState.LIVE: "#4c4",
    EngineState.FREEZING: "#f90",
    EngineState.SINGLE: "#4af",
    EngineState.CAPTURE: "#4af",
    EngineState.FROZEN: "#6af",
    EngineState.ERROR: "#f55",
    EngineState.DISCONNECTED: "#f55",
    EngineState.PAUSED: "#fb4",
    EngineState.CLOSED: "#888",
}


def apply_dark_theme(app: QtWidgets.QApplication) -> None:
    app.setStyle("Fusion")
    pal = QtGui.QPalette()
    base, alt, text = QtGui.QColor(37, 39, 43), QtGui.QColor(48, 50, 55), QtGui.QColor(225, 225, 225)
    for role, col in [
        (QtGui.QPalette.Window, alt),
        (QtGui.QPalette.WindowText, text),
        (QtGui.QPalette.Base, base),
        (QtGui.QPalette.AlternateBase, alt),
        (QtGui.QPalette.Text, text),
        (QtGui.QPalette.Button, QtGui.QColor(58, 61, 67)),
        (QtGui.QPalette.ButtonText, text),
        (QtGui.QPalette.ToolTipBase, base),
        (QtGui.QPalette.ToolTipText, text),
        (QtGui.QPalette.Highlight, QtGui.QColor(42, 130, 218)),
        (QtGui.QPalette.HighlightedText, QtGui.QColor(255, 255, 255)),
    ]:
        pal.setColor(role, col)
    pal.setColor(QtGui.QPalette.Disabled, QtGui.QPalette.ButtonText, QtGui.QColor(120, 120, 120))
    pal.setColor(QtGui.QPalette.Disabled, QtGui.QPalette.Text, QtGui.QColor(120, 120, 120))
    app.setPalette(pal)
    app.setStyleSheet("QGroupBox{font-weight:bold;border:1px solid #555;border-radius:4px;margin-top:8px}"
                      "QGroupBox::title{subcontrol-origin:margin;left:8px;padding:0 3px}")


class SEMWindow(QtWidgets.QMainWindow):
    """Commercial-SEM-style front end for :class:`ImagingEngine`.

    The window never talks to the DAQ directly: commands go through the
    engine's thread-safe API, images are polled from its frame slot by a
    display timer (fixed refresh, so a busy GUI can never back up the scan).
    """

    #: an automatic function of the SEM ended (on any thread): (kind, message, ok)
    autoFinished = QtCore.Signal(str, str, bool)
    #: our auto focus / stigmation's events (AutoTuner listener, any thread), handed to the GUI thread
    tuneEvent = QtCore.Signal(object)
    #: Align Rotation ended: its result dict, or the exception that ended it
    alignRotationDone = QtCore.Signal(object)

    REFRESH_MS = 16  # display poll (≈60 Hz); frames are shown as soon as they are published
    #: how long a routine of the SEM's own (ABC, AGA) waits for the stopped scan to hand the
    #: external scan / the DAQ over before the blanker release counts as failed (s)
    SEM_RELEASE_WAIT_S = 10.0

    def __init__(
        self,
        engine: ImagingEngine,
        microscope: MicroscopeControl | None = None,
        owns_engine: bool = True,
        simulated: bool = False,
        microscope_bundle=None,
    ):
        super().__init__()
        self.engine = engine
        self.owns_engine = owns_engine
        self.simulated = simulated
        # a MicroscopeBundle (easyebl.microscope.bundle) gives the stage, the microscope window and the
        # magnification ↔ field coupling; a bare MicroscopeControl only the column
        self.bundle = microscope_bundle
        #: stage axes against the image (Hardware → Configure… → Microscope): moving the stage to +X
        #: moves the image of the sample to +x when mirrored (S-3000: X yes, Y no) – for Center with stage
        self.stage_mirror = (True, False)
        self.mic = microscope or (microscope_bundle.sem if microscope_bundle is not None else StubMicroscope())
        # the global field calibration (field = K / magnification): the bundle's, else one of our own
        self.field_scale = getattr(microscope_bundle, "field_scale", None)
        self._own_scale = self.field_scale is None
        if self._own_scale:
            from ...microscope.coupling import FieldScale

            self.field_scale = FieldScale(self.mic, [engine])
        self.save_settings = SaveSettings()
        self.cb = ContrastBrightness(ai_range_v=self._ai_range())
        self._last_seq = 0
        self._capture_future = None
        self._adv: AdvancedDialog | None = None
        self._acb_pending = True  # auto contrast on the first image
        self._abc = None  # the SEM's ABC in progress: {"resume": bool, "esc": bool}
        self.busy = None  # the modal window of a running automatic function (easyebl.gui.busy.BusyDialog)
        self._disp_times: list = []
        self._sub = engine.subscribe(maxlen=200)
        # Record: a video of the displayed image (recorder.py); the save path / discard questions
        # can be replaced (tests): ask_record_path(default) -> path | None, ask_discard(text) -> bool
        self.recorder = None
        self.record_fps = 10.0
        self._rec_key = self._rec_img = None
        self.ask_record_path = None
        self.ask_discard = None
        #: () -> the picoammeter (easyebl.hal.picoammeter.BeamCurrentMonitor) or None – Align Rotation checks
        #: the cups it finds by their current with it (set by the application)
        self.beam_current_monitor = None
        #: Align Rotation's rig: (window, stage, stage_move 2×2, monitor, log) -> AlignRig (tests replace it)
        self.align_rig_factory = None
        self.align_run = None  # the Align Rotation running (easyebl.imaging.sem.align.AlignRotationRun)

        self.view = SEMImageView()
        self.pick_bar = self._make_pick_bar()
        central = QtWidgets.QWidget()
        cl = QtWidgets.QVBoxLayout(central)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(0)
        cl.addWidget(self.pick_bar)
        cl.addWidget(self.view, 1)
        self.setCentralWidget(central)
        self.scan = ScanPanel(engine, self.notify)
        self.capture = CapturePanel()
        self.image = ImagePanel(engine, self.cb, self.notify)
        self.fov = FieldOfViewPanel(engine, self.notify)
        # auto focus / stigmation: the backend's (shared with lithography), else one of our own
        self.autotune = getattr(microscope_bundle, "autotune", None)
        self._own_autotune = False
        if self.autotune is None and all(hasattr(self.mic, a) for a in ("set_focus", "set_stigmator", "state")):
            from ..autotune import AutoTuner

            self.autotune = AutoTuner(engine, self.mic)
            self._own_autotune = True
        if self.autotune is not None:
            self.autotune.add_listener(self.tuneEvent.emit)
        side = QtWidgets.QWidget()
        sl = QtWidgets.QVBoxLayout(side)
        sl.setContentsMargins(4, 4, 4, 4)
        for w in (self.scan, self.capture, self.image, self.fov):
            sl.addWidget(w)
        self.b_adv = QtWidgets.QPushButton("Advanced…")
        self.b_adv.clicked.connect(self.open_advanced)
        sl.addWidget(self.b_adv)
        sl.addStretch(1)
        scroll = QtWidgets.QScrollArea()
        scroll.setWidget(side)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        side.setMinimumWidth(side.sizeHint().width())
        scroll.setMinimumWidth(side.sizeHint().width() + scroll.verticalScrollBar().sizeHint().width() + 6)
        dock = QtWidgets.QDockWidget("Controls")
        dock.setObjectName("controls")
        dock.setFeatures(QtWidgets.QDockWidget.DockWidgetMovable | QtWidgets.QDockWidget.DockWidgetFloatable)
        dock.setWidget(scroll)
        self.addDockWidget(QtCore.Qt.RightDockWidgetArea, dock)

        self.log = QtWidgets.QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(500)
        ldock = QtWidgets.QDockWidget("Messages")
        ldock.setObjectName("messages")
        ldock.setWidget(self.log)
        self.addDockWidget(QtCore.Qt.BottomDockWidgetArea, ldock)
        ldock.setMaximumHeight(110)

        self._make_toolbar()
        self._make_menu()
        self._make_status()
        self._make_shortcuts()

        # wiring
        self.image.levelsChanged.connect(self._redraw)
        self.image.b_acb.clicked.connect(self.auto_contrast)
        self.capture.captureRequested.connect(self.start_capture)
        self.capture.saveRequested.connect(self.save_dialog)
        self.view.centerRequested.connect(self._center_at)
        self.view.shiftDragged.connect(self._drag_shift)
        self.view.zoomSteps.connect(self.fov.zoom)  # the swept range – never the column magnification
        self.view.contextRequested.connect(self._context_menu)
        self.view.pointerMoved.connect(self._pointer)
        self.view.measureChanged.connect(self._measure_changed)
        self.autoFinished.connect(self._auto_finished)
        self.tuneEvent.connect(self._tune_busy)

        self.timer = QtCore.QTimer(self)
        self.timer.setTimerType(QtCore.Qt.PreciseTimer)
        self.timer.timeout.connect(self._tick)
        self.timer.start(self.REFRESH_MS)
        self._status_timer = QtCore.QTimer(self)
        self._status_timer.timeout.connect(self._update_status)
        self._status_timer.start(250)
        cap = engine.handle.capabilities()
        self.setWindowTitle(f"easyEBL SEM – {cap.name}")
        self.notify(f"Connected to {cap.name}. Sample clock {engine.rate / 1e6:g} MS/s.")
        self._update_status()

    # ------------------------------------------------------------------- UI
    def _make_menu(self) -> None:
        """The Tool menu (in the program: in its menu bar while the SEM tab is shown)."""
        m = self.menuBar().addMenu("&Tool")
        self.a_vibration = m.addAction("Analyze &vibration pattern…")
        self.a_vibration.setToolTip("the spectrum of the vibration along X (the fast scan) in the latest image: mains "
                                    "interference, pumps, the building")
        self.a_vibration.triggered.connect(lambda _=False: self.analyze_vibration())
        self.vibration = None  # VibrationDialog
        self.a_stage_analysis = m.addAction("&Stage analysis…")
        self.a_stage_analysis.setToolTip("how accurately the stage moves, measured in the image at low magnification: "
                                         "backlash, reproducibility, slips, the best way of arriving")
        self.a_stage_analysis.triggered.connect(lambda _=False: self.stage_analysis())
        self.stage_analysis_dialog = None  # StageAnalysisDialog
        self.a_stage_check = m.addAction("Stage &backlash check…")
        self.a_stage_check.setToolTip("quick: does the sample come back to the same place from every direction, with the "
                                      "stage's present approach?")
        self.a_stage_check.triggered.connect(lambda _=False: self.stage_check())
        self.stage_check_dialog = None  # StageCheckDialog
        self.a_stage_periodic = m.addAction("Stage &periodic error…")
        self.a_stage_periodic.setToolTip("the error of the stage's X / Y that repeats at every turn of the lead screws: measure it "
                                         "and correct it; save and load the curves")
        self.a_stage_periodic.triggered.connect(lambda _=False: self.stage_periodic_error())
        self.stage_periodic_dialog = None  # StagePeriodicDialog

    def stage_analysis(self):
        """Tool → Stage analysis: its window (one); modal only while it runs."""
        from .stage_analysis import StageAnalysisDialog

        if self.stage_analysis_dialog is None:
            self.stage_analysis_dialog = StageAnalysisDialog(self, parent=self)
        return self._show_stage_tool(self.stage_analysis_dialog)

    def stage_periodic_error(self):
        """Tool → Stage periodic error: its window (one); modal only while it measures."""
        from .periodic import StagePeriodicDialog

        if self.stage_periodic_dialog is None:
            self.stage_periodic_dialog = StagePeriodicDialog(self, parent=self)
        return self._show_stage_tool(self.stage_periodic_dialog)

    def stage_check(self):
        """Tool → Stage backlash check: its window (one); modal only while it runs."""
        from .stage_analysis import StageCheckDialog

        if self.stage_check_dialog is None:
            self.stage_check_dialog = StageCheckDialog(self, parent=self)
        return self._show_stage_tool(self.stage_check_dialog)

    @staticmethod
    def _show_stage_tool(d):
        if d.run is None:
            d.refresh()
        d.show()
        d.raise_()
        return d

    def analyze_vibration(self):
        """Tool → Analyze vibration pattern: its window (one, not modal), analysing the latest image."""
        from .vibration_dialog import VibrationDialog

        if self.vibration is None:
            self.vibration = VibrationDialog(self._vibration_frame, folder=lambda: self.save_settings.folder, parent=self)
        d = self.vibration
        d.show()
        d.raise_()
        d.analyze()
        return d

    def _vibration_frame(self, done) -> None:
        """The image to analyse: the latest complete one, or the lines scanned so far when nothing complete has
        the present settings.  An averaged image smears a vibration out: then one new frame."""
        frames = self.engine.frames
        last, full = frames.latest(), frames.latest_complete()
        if last is None:
            return done(None, "there is no SEM image yet – start a scan")
        if full is not None and (full.config == last.config or last.rows_done < 64):
            f, rows = full, None
        else:
            f, rows = last, None if last.complete else last.rows_done
        if f.frames_averaged <= 1:
            return done(f, rows)
        if self.run_lock or (self.busy is not None and not self.busy.is_done):
            return done(None, "the image is an average of several frames, and a new one cannot be taken now")
        live = self.engine.state in (EngineState.LIVE, EngineState.STARTING)
        self.notify("vibration: the image is averaged – taking one new frame")

        def got(fut):
            try:
                fr, why = fut.result(), ""
            except Exception as e:  # noqa: BLE001 - stopped, or the DAQ is busy
                fr, why = None, f"no new frame: {e}"
            if live and fr is not None:
                try:
                    self.engine.run()
                except Exception:  # noqa: BLE001 - the image is there all the same
                    pass
            done(fr, None if fr is not None else why)

        try:
            self.engine.capture(frames=1).add_done_callback(got)
        except Exception as e:  # noqa: BLE001
            done(None, f"no new frame: {e}")

    def _make_toolbar(self):
        """SEM tools (icon, text under it): scan, capture, the field, our auto functions; the overlays,
        Advanced…."""
        tb = tool_bar("sem_tools", self)
        self.addToolBar(QtCore.Qt.TopToolBarArea, tb)
        self.tools = tb

        def act(name, text, fn, tip, checkable=False):
            a = tb.addAction(icon(name), text)
            a.setToolTip(tip)
            a.setCheckable(checkable)
            if checkable:
                a.toggled.connect(fn)
            else:
                a.triggered.connect(lambda _=False: fn())
            return a

        self.a_run = act("run", "Run", lambda: self.scan._run_freeze(),
                         "Run / Stop the live scan (F5); Stop freezes at the end of the frame, again: at once")
        self.a_single = act("single", "Single", lambda: self.scan._do(self.engine.single),
                            "scan one frame, then freeze (F6)")
        self.a_capture = act("capture", "Capture", self.capture.request, "photo scan with the Capture settings (F9)")
        self.a_record = act("record", "Record", self.toggle_record,
                            "record a video of the image as displayed (with the data bar), in real time; "
                            "stop to save it as MP4 (H.264) or uncompressed AVI.  The arrow: frame rate")
        self.record_fps_menu = m = QtWidgets.QMenu(self)
        grp = QtGui.QActionGroup(m)
        for fps in (5, 10, 25):
            a = m.addAction(f"{fps} frames/s")
            a.setCheckable(True)
            a.setChecked(fps == self.record_fps)
            grp.addAction(a)
            a.triggered.connect(lambda _=False, v=float(fps): setattr(self, "record_fps", v))
        b = tb.widgetForAction(self.a_record)
        if isinstance(b, QtWidgets.QToolButton):
            b.setMenu(m)
            b.setPopupMode(QtWidgets.QToolButton.MenuButtonPopup)
        self.a_full = act("full_fov", "Full FoV", lambda: self.fov._do(self.engine.full_field),
                          "the whole field of view, no shift or rotation (Ctrl+0)")
        tb.addSeparator()
        self.a_af = act("focus", "A. F.", self.auto_focus,
                        "Autofocus – our auto focus: test images of this scan field, from the present focus outwards "
                        "until a peak is found, at most ±1 mm of WD")
        self.a_as = act("stig", "A. Stig", self.auto_stigmate,
                        "Auto stigmation – our auto stigmation: stigmator X, then Y")
        self.a_aga = act("gun", "A. G. A.", self.auto_gun_alignment,
                         "Auto gun alignment – the SEM's automatic gun alignment (AGA): the scan goes back to the "
                         "SEM while it runs, then the live scan resumes")
        self.a_acb = act("acb", "Auto C/B", self.auto_contrast_brightness,
                         "the SEM's own auto brightness / contrast (ABC): the scan goes back to the SEM "
                         "while it runs, then the live scan resumes")
        self.a_align_r = act("align_rotation", "Align R", self.align_rotation,
                             "Align Rotation – with the Faraday cup in view: centre it from an image, then turn the "
                             "stage's R about the Stage center until the cup is where it was recorded (Stage tab "
                             "→ stage positions), repeated until centred")
        tb.addSeparator()
        self.a_cross = act("crosshair", "Crosshair",
                           lambda on: (setattr(self.view, "show_crosshair", on), self.view.update()),
                           "a cross at the image centre", True)
        self.a_line = act("scan_line", "Scan line", lambda on: setattr(self.view, "show_scan_line", on),
                          "the line being scanned", True)
        self.a_line.setChecked(True)
        self.a_inset = act("inset", "Field inset",
                           lambda on: (setattr(self.view, "show_fov_inset", on), self.view.update()),
                           "lower-left corner: the scanned region within the full field of view", True)
        self.a_inset.setChecked(True)
        self.a_corr = act("corrected", "Corrected View", self._corrected_clicked,
                          "the image turned into the chip's coordinates (CCS: chip alignment and field rotation – "
                          "markers look as in the pattern) or the stage's (STS: field rotation), cropped; on "
                          "by itself when a field size is selected, the chip's while a schedule runs; with "
                          "a chip and the stage to choose from, a click offers both")
        self.a_corr.setCheckable(True)
        self.a_corr.setEnabled(False)
        self.correction_provider = None  # () -> {"options": [(key, label, 2×2)], "forced": key | None}
        self._corr_key = None  # the Corrected View shown (None: off)
        self._corr_choice = "stage"  # the user's choice (back to it after a run)
        self._corr_had = False  # options were available at the last sync
        self._corr_forced = None  # the view a running schedule asked for at the last sync (None: no run)
        tb.addSeparator()
        self.a_adv = act("advanced", "Advanced…", self.open_advanced, "scan timing, calibration, inputs, saving")
        self.tune_actions = (self.a_af, self.a_as)
        self.run_lock = ""  # set_run_lock

    def _busy(self, title: str, text: str, cls=None, **kw):
        """The modal window of an automatic function (the program waits until it closes)."""
        from ...gui.busy import BusyDialog

        cls = cls or BusyDialog
        if self.busy is not None and not self.busy.is_done:
            self.busy.finish(False)
        self.busy = cls(title, text, self, **kw).show_busy()
        return self.busy

    def _end_busy(self, ok: bool = True) -> None:
        if self.busy is not None:
            self.busy.finish(ok)
            self.busy = None

    def auto_gun_alignment(self):
        """The SEM's automatic gun alignment (``AGA ON``), like Auto C/B: our scan stops (the SEM gets
        its scan back), AGA runs until the SEM answers, then a live scan resumes.  Returns the
        thread (None: not started)."""
        return self._sem_routine(
            "aga", "Auto gun alignment", lambda: self.mic.alignment("gun"),
            "The SEM's automatic gun alignment is running on the SEM's own scan – easyEBL waits until the SEM "
            "has finished.", "Esc: the scan stays stopped afterwards")

    def _auto_finished(self, kind: str, msg: str, ok: bool) -> None:
        """GUI thread: an automatic function of the SEM ended."""
        self._end_busy(ok)
        self.notify(msg)
        if kind in ("abc", "aga"):  # the SEM's own routine ended: our scan again
            st = self._abc or {}
            self._abc = None
            if st.get("resume"):
                try:
                    self.engine.run()
                except Exception as e:  # noqa: BLE001
                    self.notify(f"{st.get('title', kind)}: the live scan did not restart: {e}")
                    self._blank_after_sem(st, kind)
            elif kind == "abc" and ok and not st.get("esc"):
                self._blank_after_sem(st, kind)  # the single image for Auto levels uses the beam anyway
                try:
                    self.engine.single()  # an image for Auto levels
                except Exception as e:  # noqa: BLE001
                    self.notify(f"Auto C/B: no image for Auto levels: {e}")
            else:  # our scan stays stopped: the beam blanked again (unless released before)
                self._blank_after_sem(st, kind)
            if kind == "abc" and ok and not st.get("esc"):
                self._acb_pending = True  # Auto levels (the Image group) on the next image

    def set_run_lock(self, mode: str) -> None:
        """A lithography schedule runs (*mode* "run"; "focus": it waits for a focus by hand): AGA locked, auto
        focus and auto stigmation too except while it waits for the focus; ABC, brightness / contrast and the scan zoom stay free."""
        self.run_lock = mode or ""
        try:
            self._sync_tools(self.engine.state)
        except Exception:  # noqa: BLE001
            for x in self.tune_actions:
                x.setEnabled(self.run_lock != "run")
            self.a_aga.setEnabled(not self.run_lock)

    def _tune_busy(self, ev: dict) -> None:
        """Our auto focus / stigmation: progress in the modal window; it closes at the end."""
        if ev.get("type") == "done" and ev.get("text"):
            self.notify(ev["text"])
        b = self.busy
        if ev.get("type") == "start" and (b is None or b.is_done):  # started elsewhere: a schedule's beam calibration
            b = self._tune_dialog("Auto focus + stigmation" if "stigmation" in ev.get("kind", "") else "Auto focus",
                                  "Focus by hand" if self.run_lock == "run" else "Cancel")
        if b is None or getattr(b, "kind", "") != "tune":
            return
        if ev.get("type") in ("start", "progress"):
            b.on_event(ev)
        elif ev.get("type") == "done":
            r = ev.get("result")
            self._end_busy(bool(getattr(r, "ok", True)))

    def _sync_tools(self, st) -> None:
        live = st in (EngineState.LIVE, EngineState.STARTING, EngineState.FREEZING, EngineState.SINGLE,
                      EngineState.CAPTURE)
        a = self.a_run
        if live != getattr(self, "_tools_live", None):
            self._tools_live = live
            a.setText("Stop" if live else "Run")
            a.setIcon(icon("stop" if live else "run"))
        t = self.autotune
        ok = t is not None and t.available and not t.busy and self.run_lock != "run"
        for x in self.tune_actions:
            x.setEnabled(ok)
        self.a_aga.setEnabled(self.abc_available and not self.run_lock)
        self.a_acb.setEnabled(self.abc_available)
        self.a_align_r.setEnabled(not self.run_lock and self.align_run is None)

    def _make_status(self):
        sb = self.statusBar()
        self.l_state = QtWidgets.QLabel()
        self.l_ext = QtWidgets.QLabel()
        self.l_ext.setToolTip("the SEM's scan source: switched to the DAQ while scanning, back when stopped")
        self.l_fps = QtWidgets.QLabel()
        self.l_buf = QtWidgets.QLabel()
        self.l_pix = QtWidgets.QLabel()
        self.l_timing = QtWidgets.QLabel()
        self.l_timing.setStyleSheet("color:#9aa")
        self.l_timing.setToolTip("set by the scan speed preset")
        self.l_ptr = QtWidgets.QLabel()
        self.l_meas = QtWidgets.QLabel()
        self.l_meas.setStyleSheet("color:#fd0")
        sb.addWidget(self.l_meas)
        self.l_corr = QtWidgets.QLabel("Raw view (beam)")
        self.l_corr.setToolTip("the coordinates the image is shown in (Corrected View)")
        sb.addPermanentWidget(self.l_corr)
        self.l_corr.setContentsMargins(6, 0, 10, 0)
        for w in (self.l_state, self.l_ext, self.l_fps, self.l_buf, self.l_pix, self.l_timing):
            sb.addPermanentWidget(w)
            w.setContentsMargins(6, 0, 10, 0)
        sb.addPermanentWidget(self.l_ptr, 1)
        self.l_ptr.setAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter)

    def _make_shortcuts(self):
        def sc(key, fn):
            s = QtGui.QShortcut(QtGui.QKeySequence(key), self)
            s.setContext(QtCore.Qt.WindowShortcut)
            s.activated.connect(fn)

        sc("F5", lambda: self.scan._run_freeze())
        sc("F6", lambda: self.scan._do(self.engine.single))
        sc("F3", lambda: (self.scan.step_speed(-1)))
        sc("F4", lambda: (self.scan.step_speed(+1)))
        sc("F9", self.capture.request)
        sc("Ctrl+S", self.save_dialog)
        sc("Ctrl+A", self.auto_contrast)
        sc("Esc", lambda: self.cancel_pick() if self.view.pick_mode else self.engine.stop())
        sc("Return", lambda: self.confirm_pick() if self.view.pick_mode else None)
        sc("Enter", lambda: self.confirm_pick() if self.view.pick_mode else None)
        for key, dx, dy in (("Shift+Left", -1, 0), ("Shift+Right", 1, 0), ("Shift+Up", 0, 1), ("Shift+Down", 0, -1)):
            sc(key, lambda dx=dx, dy=dy: self.fov.step(dx, dy))
        sc("Ctrl++", lambda: self.fov.zoom(+1))
        sc("Ctrl+=", lambda: self.fov.zoom(+1))
        sc("Ctrl+-", lambda: self.fov.zoom(-1))
        sc("Ctrl+0", lambda: self.fov._do(self.engine.full_field))

    # ---------------------------------------------------------------- helpers
    def _ai_range(self) -> float:
        return self.engine.options.ai_range_v or self.engine.daq_config.ai_range_v

    def notify(self, msg: str) -> None:
        self.log.appendPlainText(time.strftime("%H:%M:%S  ") + msg)

    # ---------------------------------------------------------------- display
    def _tick(self):
        f = self.engine.latest()
        if f is not None and f.seq != self._last_seq:
            self._last_seq = f.seq
            if self._acb_pending and f.rows_done > max(2, f.config.ny // 8):
                self._acb_pending = False
                self.auto_contrast(f)
            elif self.image.cb_auto.isChecked() and f.complete:
                self.auto_contrast(f, quiet=True)
            self.view.set_frame(f, self.levels())
            if f.complete:
                now = time.perf_counter()
                self._disp_times.append(now)
                del self._disp_times[:-30]
        for ev in self._sub.drain():
            if ev.kind == "state":
                self.scan.sync_state(EngineState(ev.data.get("state", "idle")))
            elif ev.kind == "settings":  # also changes made by the console / scripts
                self.scan.sync()
                self.fov.sync()
                self._sync_view_info()
                if ev.data.get("changes", {}).get("averaging") is not None:
                    self.image.avg.blockSignals(True)
                    self.image.avg.setValue(self.engine.options.averaging)
                    self.image.avg.blockSignals(False)
            if ev.kind in ("error", "warning") or (ev.kind == "state" and ev.data.get("state") == "error"):
                self.notify(f"{ev.kind.upper()}: {ev.message}")
            elif ev.kind == "info" and "DAQ connection" in ev.message:
                self.notify(ev.message)
        if self._capture_future is not None:
            self._poll_capture()

    def _redraw(self):
        f = self.view.frame()
        if f is not None:
            self.view.set_frame(f, self.levels())

    def levels(self):
        return self.cb.levels()

    # ------------------------------------------------------------- the SEM's ABC and AGA
    @property
    def abc_available(self) -> bool:
        """A routine of the SEM's own (ABC, AGA) can start: the microscope connected, none running."""
        return bool(getattr(self.mic, "connected", False)) and self._abc is None

    @property
    def abc_running(self) -> bool:
        """A routine of the SEM's own (ABC or AGA) is running."""
        return self._abc is not None

    def auto_contrast_brightness(self):
        """The SEM's own auto brightness / contrast (``ABC ON``), then Auto levels (the Image group).
        Returns the thread (None: not started); see :meth:`_sem_routine`."""
        return self._sem_routine(
            "abc", "Auto C/B", lambda: self.mic.auto_brightness_contrast(),
            "The SEM's auto brightness / contrast (ABC) is running on the SEM's own scan – easyEBL waits until "
            "the SEM has finished, then Auto levels.", "Esc: the scan stays stopped after ABC (no Auto levels)")

    def _sem_routine(self, kind: str, title: str, request, text: str, esc_text: str):
        """A routine of the SEM's own needs the SEM's scan: our scan stops (the engine gives the scan
        back to the SEM), *request* is sent – the S-3000 answers it when the routine has finished,
        which ends the request (at most 240 s) – and a live scan resumes (unless Esc meanwhile).  A
        modal window meanwhile; the SEM's routine cannot be interrupted.

        The routine images with the beam, so the beam blanker is released first (not sent if that
        fails); afterwards our scan takes the beam again, or – no resume – the beam is blanked again
        (left released if it was released before)."""
        import threading

        if not self.abc_available:
            self.notify(f"{title} needs the microscope's remote control" if self._abc is None
                        else f"{title}: the SEM's {self._abc.get('title', 'routine')} is still running")
            return None
        st = self.engine.state
        self._abc = {"kind": kind, "title": title, "esc": False,
                     "resume": st in (EngineState.LIVE, EngineState.STARTING, EngineState.FREEZING)}
        self.notify(f"{title}: the scan goes back to the SEM until it has finished")
        if self._blanker_manager() is not None:
            text += " The beam blanker is released for it."
        self._busy(title, text, esc=self.cancel_abc_resume, esc_text=esc_text)

        state = self._abc

        def job():
            msg, ok = f"{title}: done", True
            try:
                self.engine.stop()
                if hasattr(self.engine, "wait_idle"):
                    self.engine.wait_idle(10.0)
                self._release_for_sem(state, title)  # the SEM images with the beam: blanker released
                got = request().result(240.0)
                if isinstance(got, dict) and got:
                    msg += " – " + ", ".join(f"{k} {v}" for k, v in got.items())
            except Exception as e:  # noqa: BLE001
                msg, ok = f"{title} failed: {e}", False
            self.autoFinished.emit(kind, msg, ok)

        t = threading.Thread(target=job, name=f"easyebl-sem-{kind}", daemon=True)
        self._abc_thread = t
        t.start()
        return t

    def _blanker_manager(self):
        """The DAQ manager behind the scan engine (None: no blanker to release, e.g. a test engine)."""
        h = getattr(self.engine, "handle", None)
        return getattr(h, "manager", None) if h is not None else None

    def _release_for_sem(self, state: dict, title: str) -> None:
        """Worker thread, before a routine of the SEM's own: release the beam blanker (beam on, the
        SEM's own scan) – the routine images with the beam.  Raises (the routine is then not sent)
        if the blanker cannot be released."""
        mgr = self._blanker_manager()
        if mgr is None or not hasattr(mgr, "release_blanker"):
            return
        if mgr.blanker_released:
            return  # released already (by the user): left as it is afterwards
        # the scan thread gives the external-scan switch back (and ends its stream) a moment after
        # the engine has stopped – on the real DAQ this can take a while: retry until it has
        from ...hal.backend import DeviceBusyError, ResourceConflictError

        deadline = time.monotonic() + self.SEM_RELEASE_WAIT_S
        while True:
            try:
                mgr.release_blanker()
                break
            except (DeviceBusyError, ResourceConflictError) as e:  # LeaseHeldError is a DeviceBusyError
                if time.monotonic() >= deadline:
                    raise RuntimeError(f"the beam blanker could not be released – {e}") from e
                time.sleep(0.05)
            except Exception as e:  # noqa: BLE001
                raise RuntimeError(f"the beam blanker could not be released – {e}") from e
        state["released"] = True

    def _blank_after_sem(self, st: dict, kind: str) -> None:
        """GUI thread, after a routine of the SEM's own that does not resume our scan: blank the beam
        again if the routine released it (a live scan blanks by itself)."""
        if not st.get("released"):
            return
        h = getattr(self.engine, "handle", None)
        try:
            h.set_blank(True)
        except Exception as e:  # noqa: BLE001
            self.notify(f"{st.get('title', kind)}: the beam could not be blanked again: {e}")

    def cancel_abc_resume(self) -> None:
        """Esc during ABC / AGA: the SEM finishes its routine, but our live scan does not restart."""
        if self._abc is not None:
            self._abc["resume"] = False
            self._abc["esc"] = True

    def auto_contrast(self, frame=None, quiet: bool = False):
        """Display stretch to the image's levels (not used by the GUI: the display is direct)."""
        f = frame if frame is not None and not isinstance(frame, bool) else self.engine.latest()
        if f is None:
            return
        lo, hi = auto_levels(f.image)
        pad = 0.05 * (hi - lo)
        self.cb.ai_range_v = self._ai_range()
        self.cb.set_levels(lo - pad, hi + pad)
        self.image.sync()
        self._redraw()
        if not quiet:
            self.notify(f"auto contrast/brightness: {lo:.3g} … {hi:.3g} V")

    # ------------------------------------------------------------------ Corrected View
    def _corr_info(self) -> dict:
        fn = self.correction_provider
        if fn is None:
            return {}
        try:
            return fn() or {}
        except Exception:  # noqa: BLE001 - shown as not available
            return {}

    def _corr_state(self) -> tuple:
        """(options [(key, label, 2×2)], forced key | None) from the provider (none: no field size)."""
        st = self._corr_info()
        return list(st.get("options") or []), st.get("forced")

    def sync_corrected_view(self) -> None:
        """Follow the provider: off without options (greyed out); on by itself when options appear
        (the Lithography schedule has a field size); a running schedule's chip when the run starts (or moves to another
        chip) – the user can still pick another view or Off meanwhile; the user's choice after the run."""
        opts, forced = self._corr_state()
        keys = [o[0] for o in opts]
        forced = forced if forced in keys else None
        if not opts:
            self._corr_key = None
        elif forced is not None:
            if forced != self._corr_forced:  # the run started / went on to another chip: its view
                self._corr_key = forced
            elif self._corr_key is not None and self._corr_key not in keys:
                self._corr_key = forced
        elif self._corr_forced is not None:  # the run ended: the user's choice again
            self._corr_key = self._corr_choice if self._corr_choice in keys else keys[0]
        elif not self._corr_had:  # options just appeared (a field size): on
            self._corr_key = self._corr_choice if self._corr_choice in keys else keys[0]
        elif self._corr_key is not None and self._corr_key not in keys:
            self._corr_key = self._corr_choice if self._corr_choice in keys else keys[0]
        self._corr_had = bool(opts)
        self._corr_forced = forced
        opt = next((o for o in opts if o[0] == self._corr_key), None)
        self.view.correction = None if opt is None else opt[2]
        self.a_corr.setEnabled(bool(opts))
        self.a_corr.setChecked(opt is not None)
        self.a_corr.setText("Corrected View" if opt is None else f"Corrected View ({opt[1]})")
        if opt is None:
            self.l_corr.setText("Raw view (beam)")
        else:
            self.l_corr.setText(f"Corrected View: {opt[1]} ({'STS' if opt[0] == 'stage' else 'CCS'})"
                                + (" – the schedule's chip" if forced is not None and opt[0] == forced else ""))
        self.view.update()

    def set_corrected_view(self, key) -> None:
        """Show Corrected View *key* (an option's key; None: off) – the user's choice (while a schedule
        runs: until the run goes on to another chip or ends)."""
        opts, forced = self._corr_state()
        if key is not None and forced not in [o[0] for o in opts]:
            self._corr_choice = key
        self._corr_key = key
        self.sync_corrected_view()

    def corrected_view(self):
        """The key of the Corrected View shown (None: off)."""
        return self._corr_key

    def _corrected_clicked(self, *_):
        opts, forced = self._corr_state()
        if not opts:
            self.sync_corrected_view()
            return
        if len(opts) == 1:
            self.set_corrected_view(None if self._corr_key else opts[0][0])
            return
        m = QtWidgets.QMenu(self)
        for key, label, _ in opts:
            a = m.addAction(f"{label} ({'STS' if key == 'stage' else 'CCS'})")
            a.setCheckable(True)
            a.setChecked(key == self._corr_key)
            a.triggered.connect(lambda _=False, k=key: self.set_corrected_view(k))
        m.addSeparator()
        off = m.addAction("Off (the image as scanned)")
        off.triggered.connect(lambda: self.set_corrected_view(None))
        self.corrected_menu = m
        b = self.tools.widgetForAction(self.a_corr)
        pos = b.mapToGlobal(QtCore.QPoint(0, b.height())) if b is not None else QtGui.QCursor.pos()
        self.sync_corrected_view()  # the button's check follows the choice, not the click
        m.popup(pos)

    def _update_status(self):
        self._show_recording()
        self.sync_corrected_view()
        s = self.engine.status()
        col = STATE_COLORS.get(s.state, "#ccc")
        self.l_state.setText(f"<b style='color:{col}'>{s.state.value.upper()}</b>")
        self.scan.sync_state(s.state)
        self._sync_tools(s.state)
        disp = 0.0
        ts = self._disp_times
        if len(ts) > 2 and time.perf_counter() - ts[-1] < 2.0:
            disp = (len(ts) - 1) / max(ts[-1] - ts[0], 1e-9)
        self.l_fps.setText(f"{s.fps_hw:.2f} fps (display {disp:.1f}) · frame {s.frame_time_s:.3g} s"
                           if s.fps_hw else f"frame {s.frame_time_s:.3g} s")
        health = "" if s.margin_s is None else f", margin {s.margin_s * 1e3:.0f} ms"
        warn = f", <span style='color:#f90'>underruns {s.underruns}</span>" if s.underruns else ""
        stall = " <b style='color:#f55'>STALLED</b>" if s.stalled else ""
        if not s.connected:
            stall += " <b style='color:#f55'>DAQ DISCONNECTED – reconnecting…</b>"
        if s.saturation > SATURATION_WARN:
            stall += f" <b style='color:#f55'>VIDEO SATURATED {s.saturation:.0%}</b>"
        if self.engine.handle.has_external_control:
            ext = self.engine.handle.manager.external_control
            self.l_ext.setText("<b style='color:#4c4'>EXT SCAN</b>" if ext else
                               ("<span style='color:#999'>SEM scan</span>" if ext is False else "scan ?"))
        self.l_buf.setText(f"{s.rate / 1e6:g} MS/s · buffer {s.latency_s * 1e3:.0f} ms{health}{warn}{stall}")
        c = self.engine.config
        self.l_pix.setText(f"{c.nx}×{c.ny} · size {format_length(c.width_um)} · "
                           f"pixel {format_length(c.pixel_size_um[0])}")
        sp = speed_of(c)
        self.l_timing.setText(f"{sp.name if sp else 'custom'}: dwell {c.actual_dwell_s * 1e6:g} µs "
                              f"({c.samples_per_pixel} samples) · pre-line {c.preline_s * 1e6:g} µs · "
                              f"flyback {c.flyback_s * 1e6:g} µs · frame settle {c.frame_settle_s * 1e6:g} µs · "
                              f"pixel settle {c.settle_samples}")
        self.fov.sync()
        self._sync_microscope_info()
        self._sync_view_info()

    def _sync_microscope_info(self):
        """Data bar: accelerating voltage and working distance from the microscope (when known)."""
        kv, wd = self.mic.accelerating_voltage_kv(), self.mic.working_distance_mm()
        info = self.view.info
        new_kv = f"{kv:g} kV" if kv else "-- kV"
        new_wd = f"WD {wd:.2f} mm" if wd else "WD --"
        if info.get("kv") != new_kv or info.get("wd") != new_wd:
            info["kv"], info["wd"] = new_kv, new_wd
            self.view.update()

    def _sync_view_info(self):
        """Image magnification (column × full field / scan width) and the field inset."""
        c, cal = self.engine.config, self.engine.calibration
        info = self.view.info
        new = {"column_mag": self.field_scale.magnification, "field_um": cal.field_size_um,
               "scan": ((float(c.center_um[0]), float(c.center_um[1])), c.width_um, c.height, c.rotation_rad)}
        if any(info.get(k) != v for k, v in new.items()):
            info.update(new)
            self.view.update()

    def _measure_changed(self, line):
        if line is None:
            self.l_meas.setText("")
            return
        (x0, y0), (x1, y1) = line
        dx, dy = x1 - x0, y1 - y0
        self.l_meas.setText(f"line {format_length(math.hypot(dx, dy))}  (Δx {format_length(abs(dx))}, "
                            f"Δy {format_length(abs(dy))}, {math.degrees(math.atan2(dy, dx)):+.1f}°)")

    def measured_line_um(self) -> float | None:
        """Length (µm) of the measuring line, for calibrating the field; None without one.  Raises
        ValueError when the displayed image was not taken with the present field."""
        length = self.view.measure_length_um()
        if length is None:
            return None
        f = self.view.frame()
        now = self.engine.calibration.field_size_um
        if f is not None and abs(f.calibration.field_size_um - now) > 1e-6 * now:
            raise ValueError("the image was taken at another field (magnification or calibration changed); "
                             "take a new image and redraw the line")
        return length

    def _calibrated(self, r: float):
        self.view.scale_measure(r)  # every field µm scaled by r: the line stays on its feature
        self.fov.sync()

    def _pointer(self, xy):
        self.l_ptr.setText("" if xy is None else f"x {xy[0]:+.3f} µm, y {xy[1]:+.3f} µm")

    # ---------------------------------------------------------------- pick (lithography alignment)
    def _make_pick_bar(self) -> QtWidgets.QFrame:
        bar = QtWidgets.QFrame()
        bar.setStyleSheet("QFrame{background:#5a1846} QLabel{color:white}")
        h = QtWidgets.QHBoxLayout(bar)
        h.setContentsMargins(8, 4, 8, 4)
        self.l_pick = QtWidgets.QLabel()
        self.l_pick.setWordWrap(True)
        self.b_pick_confirm = QtWidgets.QPushButton("Confirm (Enter)")
        self.b_pick_confirm.setToolTip("the scan centre (where the green crosshair meets) is the marker position")
        self.b_pick_confirm.setStyleSheet("QPushButton{background:#2e7d32;color:white;font-weight:bold;"
                                          "padding:4px 12px}")
        self.b_pick_confirm.clicked.connect(self.confirm_pick)
        self.b_pick_reset = QtWidgets.QPushButton("Reset")
        self.b_pick_reset.setToolTip("back to the predicted position")
        self.b_pick_reset.clicked.connect(self.reset_pick)
        self.b_pick_cancel = QtWidgets.QPushButton("Cancel (Esc)")
        self.b_pick_cancel.clicked.connect(self.cancel_pick)
        h.addWidget(self.l_pick, 1)
        for b in (self.b_pick_reset, self.b_pick_cancel, self.b_pick_confirm):
            h.addWidget(b)
        bar.hide()
        return bar

    def request_pick(self, prompt: str, callback, targets=(), centre: bool = True,
                     width_um: float | None = None) -> None:
        """Ask the user for a point: ``callback((x_um, y_um))`` with the field position, or
        ``callback(None)`` when cancelled (Esc, another request, window closed).  *targets* are drawn
        as magenta crosses (e.g. the predicted mark position).

        *centre* (default): every click moves the scan centre there (beam shift; near the field edge
        the scan narrows to fit rather than the centre stopping short) so the mark comes under the
        green crosshair's centre, as often as wanted; *Confirm*
        (Enter) answers the scan centre, *Reset* goes back to the first target.  *width_um*: the scan
        width asked for (default the current one; the scan may be narrower now near the edge).
        Otherwise the first click answers."""
        self.cancel_pick()
        self._pick_cb = callback
        self._pick_centre = bool(centre)
        self._pick_home = tuple(map(float, targets[0])) if len(targets) else tuple(self.engine.config.center_um)
        self._pick_clicks = 0
        self._pick_clamped = False
        now = float(self.engine.config.width_um)
        self._pick_width = float(width_um) if width_um else now  # the width asked for
        self._pick_set_width = now
        self._pick_clamped = now < self._pick_width * (1 - 1e-6)
        self._pick_prompt = prompt
        self.view.pointPicked.connect(self._picked)
        hint = ("click the mark to centre it, again to refine · Enter confirms · Esc cancels" if centre
                else "click the mark · Esc cancels")
        self.view.start_pick(prompt + f"   ({hint})", targets, centre_cross=centre)
        if centre:
            self._update_pick_bar()
            self.pick_bar.show()
        self.notify("pick: " + prompt)

    def _update_pick_bar(self) -> None:
        c = self.engine.config.center_um
        dx, dy = c[0] - self._pick_home[0], c[1] - self._pick_home[1]
        txt = (f"<b>{self._pick_prompt}</b><br>scan centre ({c[0]:+.3f}, {c[1]:+.3f}) µm · "
               f"({dx:+.3f}, {dy:+.3f}) µm from the prediction · {self._pick_clicks} click(s)")
        if self._pick_clamped:
            txt += (f" · <span style='color:#fc6'>scan narrowed to {self.engine.config.width_um:.3g} µm to fit the "
                    "field</span>")
        self.l_pick.setText(txt)

    def _picked(self, x: float, y: float) -> None:
        if not getattr(self, "_pick_centre", False):
            cb = self._end_pick()
            if cb is not None:
                self.notify(f"picked ({x:+.3f}, {y:+.3f}) µm")
                cb((x, y))
            return
        try:
            self._pick_move(x, y)
        except Exception as e:  # noqa: BLE001
            self.notify(f"error: {e}")
            return
        self._pick_clicks += 1
        self._update_pick_bar()

    def _pick_move(self, x: float, y: float) -> None:
        """The scan centre to (x, y) at the pick's width – narrowed where it would cross the field
        edge (zoomed by hand meanwhile: that width from now on)."""
        w = float(self.engine.config.width_um)
        if abs(w - self._pick_set_width) > 1e-9 * max(w, 1.0):
            self._pick_width = w  # zoomed by hand
        cfg = self.engine.center_and_fit((x, y), self._pick_width)
        self._pick_set_width = float(cfg.width_um)
        self._pick_clamped = cfg.width_um < self._pick_width * (1 - 1e-6)
        self.fov.sync()

    def confirm_pick(self) -> None:
        """(centring pick) Answer the scan centre."""
        if getattr(self, "_pick_cb", None) is None:
            return
        c = tuple(float(v) for v in self.engine.config.center_um)
        cb = self._end_pick()
        self.notify(f"marker at ({c[0]:+.3f}, {c[1]:+.3f}) µm")
        cb(c)

    def reset_pick(self) -> None:
        if getattr(self, "_pick_cb", None) is None:
            return
        try:
            self._pick_move(*self._pick_home)
        except Exception as e:  # noqa: BLE001
            self.notify(f"error: {e}")
        self._update_pick_bar()

    def _end_pick(self):
        cb = getattr(self, "_pick_cb", None)
        self._pick_cb = None
        try:
            self.view.pointPicked.disconnect(self._picked)
        except (RuntimeError, TypeError):
            pass
        self.view.stop_pick()
        self.pick_bar.hide()
        return cb

    def cancel_pick(self) -> None:
        cb = self._end_pick() if getattr(self, "_pick_cb", None) is not None else None
        if cb is not None:
            cb(None)

    # ---------------------------------------------------------------- context menu
    def _stage(self):
        b = self.bundle
        st = getattr(b, "stage", None) if b is not None else None
        return st if st is not None and getattr(b, "connected", False) else None

    def _context_menu(self, xy, global_pos) -> None:
        m = QtWidgets.QMenu(self)
        a = m.addAction("Center with beam")
        a.setEnabled(xy is not None)
        field = self._image_field_um()  # of the image clicked on: another may be shown when the menu is used
        a.triggered.connect(lambda: self._center_at(*xy, field_um=field))
        a = m.addAction("Center with stage")
        a.setEnabled(xy is not None and self._stage() is not None)
        a.setToolTip("move the stage so the clicked point comes to the image centre")
        a.triggered.connect(lambda: self.center_with_stage(*xy, field_um=field))
        m.addSeparator()
        a = m.addAction("Clear measurement")
        a.setEnabled(self.view.measure_line() is not None)
        a.triggered.connect(self.view.clear_measure)
        m.addAction("Reset to Full FoV").triggered.connect(self.reset_full_fov)
        self._last_menu = m
        m.popup(global_pos)

    def stage_move_matrix(self) -> np.ndarray:
        """M (2 × 2): the relative stage move M·d (µm) brings a point d (µm) from the scan centre to it.
        With a field size selected the lithography's map of a field shift to a stage move (its beam
        calibration and stage ↔ beam rotation); else the stage mirror (stage and scan axes parallel)."""
        m = self._corr_info().get("stage_move")
        if m is not None:
            return np.asarray(m, float).reshape(2, 2)
        return np.diag([-1.0 if self.stage_mirror[0] else 1.0, -1.0 if self.stage_mirror[1] else 1.0])

    def stage_move_for(self, x: float, y: float) -> tuple:
        """The relative stage move (µm) that brings the field point (x, y) to the image centre
        (:meth:`stage_move_matrix`)."""
        cx, cy = self.engine.config.center_um
        d = self.stage_move_matrix() @ np.array([x - cx, y - cy], float)
        return (float(d[0]), float(d[1]))

    def _wait(self, fut, timeout_s: float = 10.0):
        """The result of a link request, the window repainting meanwhile (clicks wait)."""
        t0 = time.monotonic()
        while not fut.done():
            if time.monotonic() - t0 > timeout_s:
                raise TimeoutError("no answer from the microscope")
            QtWidgets.QApplication.processEvents(QtCore.QEventLoop.ExcludeUserInputEvents, 20)
            time.sleep(0.005)
        return fut.result(0)

    def _image_field_um(self) -> float | None:
        """The field (µm) the displayed image is labelled with: its clicks are in these µm."""
        f = self.view.frame()
        return None if f is None else float(f.calibration.field_size_um)

    def _point_now(self, x: float, y: float, field_um: float | None = None) -> tuple | None:
        """A clicked point (x, y) in the µm of the field now, the magnification read from the SEM.

        (x, y) are µm of an image labelled with the field *field_um* (default: the displayed one).  Right
        after the magnification was turned on the SEM that label is still the old one, so the point is taken
        as its share of the field and scaled to the field now.  None, with a message, when the SEM cannot be read."""
        field_um = field_um or self._image_field_um()  # (before the reading: it may change the image)
        if not self._read_column():
            return None
        r = float(self.engine.calibration.field_size_um) / field_um if field_um else 1.0
        return x * r, y * r

    def _read_column(self) -> bool:
        """Before a click on the image becomes a move: the magnification, the scan rotation and the
        stage X / Y read now (the background reading is up to a round old, the rotation is not polled at all).
        False, with a message, when they cannot be read.  Without an SEM: True."""
        b = self.bundle
        sem = getattr(b, "sem", None) if b is not None else None
        if sem is None or not getattr(b, "connected", False) or not hasattr(sem, "refresh"):
            return True
        st = self._stage()
        try:
            jobs = [sem.refresh(("MAG", "ROTATION"))] + ([st.refresh(("X", "Y"))] if st is not None else [])
            for j in jobs:
                self._wait(j)
        except Exception as e:  # noqa: BLE001
            self.notify(f"not moved: the magnification and stage could not be read ({type(e).__name__}: {e})")
            return False
        fs = getattr(b, "field_scale", None)
        if fs is not None:
            fs.apply()
        return True

    def center_with_stage(self, x: float, y: float, field_um: float | None = None) -> None:
        """The stage brings the clicked point (x, y) to the image centre, at the magnification read now
        (:meth:`_point_now`)."""
        st = self._stage()
        if st is None:
            self.notify("no stage (microscope not connected)")
            return
        xy = self._point_now(x, y, field_um)
        if xy is None:
            return
        dx, dy = self.stage_move_for(*xy)
        from ...microscope.movewait import run_blocking_move

        try:
            x0, y0 = st.positions.get("X"), st.positions.get("Y")
            end = run_blocking_move(st, {"X": dx, "Y": dy}, relative=True, parent=self) or {}
            if None in (x0, y0, end.get("X"), end.get("Y")):
                self.notify(f"stage moved by ({dx:+.2f}, {dy:+.2f}) µm")
            else:  # it stops within 1 µm of the target; an axis less than 1 µm from it does not move
                self.notify(f"stage moved by ({end['X'] - x0:+.2f}, {end['Y'] - y0:+.2f}) µm (asked for "
                            f"{dx:+.2f}, {dy:+.2f})")
        except Exception as e:  # noqa: BLE001
            self.notify(f"stage: {type(e).__name__}: {e}")

    def reset_full_fov(self) -> None:
        """The whole field of view (beam scan) and no digital zoom."""
        self.view.reset_digital_zoom()
        self.fov._do(self.engine.full_field)

    # ---------------------------------------------------------------- actions
    def _center_at(self, x, y, field_um: float | None = None):
        """Center with beam: the beam shift to the clicked point, at the magnification read now
        (:meth:`_point_now`)."""
        xy = self._point_now(x, y, field_um)
        if xy is None:
            return
        try:
            self.engine.set_beam_shift(*xy)
            self.fov.sync()
        except Exception as e:  # noqa: BLE001
            self.notify(f"error: {e}")

    def _drag_shift(self, dx, dy):
        try:
            self.engine.shift_beam(dx, dy)
            self.fov.sync()
        except Exception as e:  # noqa: BLE001
            self.notify(f"error: {e}")

    def start_capture(self, req: dict):
        if self._capture_future is not None and not self._capture_future.done():
            self.notify("a capture is already running")
            return
        try:
            frames = req.pop("frames", 1)
            self._capture_future = self.engine.capture(frames=frames, **req)
            self._capture_t0 = time.perf_counter()
            cfg = self.engine.config.with_(nx=req["nx"], ny=req["ny"], height_um=None,
                                           **speed_by_name(req["speed"]).fields())
            self._capture_eta = self.engine.frame_time_s(cfg) * frames
            self.capture.progress.setVisible(True)
            self.capture.b_capture.setEnabled(False)
            self.notify(f"capture {req['nx']}×{req['ny']}, {frames} frame(s), ≈ {self._capture_eta:.1f} s")
        except Exception as e:  # noqa: BLE001
            self.notify(f"capture not started: {e}")

    def _poll_capture(self):
        fut = self._capture_future
        el = time.perf_counter() - self._capture_t0
        self.capture.progress.setValue(int(min(1.0, el / max(self._capture_eta, 1e-3)) * 1000))
        if not fut.done():
            return
        self._capture_future = None
        self.capture.progress.setVisible(False)
        self.capture.b_capture.setEnabled(True)
        try:
            frame = fut.result()
        except Exception as e:  # noqa: BLE001
            self.notify(f"capture failed: {e}")
            return
        self.view.set_frame(frame, self.levels())
        self.notify(f"capture done ({frame.config.nx}×{frame.config.ny}, {frame.frames_averaged} frame(s))")
        if self.save_settings.auto_save:
            stem = os.path.join(self.save_settings.folder, time.strftime("sem_%Y%m%d_%H%M%S"))
            self.save_frame(frame, stem)

    def save_frame(self, frame, stem: str):
        s = self.save_settings
        try:
            meta = self.bundle.metadata() if self.bundle is not None else self.mic.snapshot()
            files = save_frame(frame, stem, levels=self.levels(), ai_range_v=self._ai_range(), formats=s.formats,
                               microscope=meta)
            if s.data_bar:
                img = render_annotated(frame, self.levels(), self.view.info)
                p = f"{stem}_databar.png"
                img.save(p)
                files.append(p)
            self.notify("saved " + ", ".join(os.path.basename(str(f)) for f in files) + f" in {os.path.dirname(stem)}")
        except Exception as e:  # noqa: BLE001
            self.notify(f"save failed: {e}")

    def save_dialog(self):
        f = self.view.frame() or self.engine.latest()
        if f is None:
            self.notify("nothing to save yet")
            return
        os.makedirs(self.save_settings.folder, exist_ok=True)
        default = os.path.join(self.save_settings.folder, time.strftime("sem_%Y%m%d_%H%M%S.tif"))
        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "Save image", default, "Images (*.tif *.png)")
        if path:
            self.save_frame(f, os.path.splitext(path)[0])

    # ---------------------------------------------------------------- record (video)
    @property
    def recording(self) -> bool:
        return self.recorder is not None

    def toggle_record(self):
        return self.stop_record() if self.recording else self.start_record()

    def start_record(self) -> bool:
        """Start recording the image as displayed (:mod:`.recorder`), at :attr:`record_fps`."""
        from .recorder import SEMRecorder

        if self.recording:
            return False
        self.recorder = SEMRecorder(self._record_image, self.record_fps, parent=self)
        self.recorder.start()
        self.record_fps_menu.setEnabled(False)
        self.notify(f"recording ({self.record_fps:g} frames/s) – Record again to stop and save")
        self._show_recording()
        return True

    def _record_image(self):
        """The image as displayed, with the data bar (the same image object while nothing changed)."""
        f = self.view.frame()
        if f is None:
            return None
        lv = self.levels()
        key = (id(f), f.seq, getattr(f, "rows_done", None), None if lv is None else tuple(lv),
               self.view.info.get("column_mag"))
        if key != self._rec_key:
            self._rec_key, self._rec_img = key, render_annotated(f, lv, self.view.info)
        return self._rec_img

    def _show_recording(self) -> None:
        a = getattr(self, "a_record", None)
        if a is None:
            return
        rec = self.recorder
        if rec is None:
            if a.text() != "Record":
                a.setText("Record")
                a.setIcon(icon("record"))
            return
        t = int(rec.elapsed_s)
        a.setText(f"REC {t // 60}:{t % 60:02d}")
        a.setIcon(icon("record_stop"))

    def stop_record(self, ask: bool = True) -> str | None:
        """Stop recording and save the video (asks where; MP4 or AVI by the file type); the saved
        path, or None (nothing recorded, discarded, cancelled).  *ask* False: discard."""
        from .recorder import FORMATS, write_avi, write_mp4

        rec, self.recorder = self.recorder, None
        self.record_fps_menu.setEnabled(True)
        self._rec_key = self._rec_img = None
        self._show_recording()
        if rec is None:
            return None
        fps = rec.fps
        store = rec.stop()
        rec.deleteLater()
        if store is None or store.count == 0:
            self.notify("recording stopped: no image was shown, nothing recorded")
            if store is not None:
                store.discard()
            return None
        n, dur = store.count, int(store.count / fps)
        what = f"{n} frames, {dur // 60}:{dur % 60:02d} at {fps:g} frames/s, {store.width}×{store.height}"
        try:
            path = None
            while ask and not path:
                os.makedirs(self.save_settings.folder, exist_ok=True)
                default = os.path.join(self.save_settings.folder, time.strftime("sem_%Y%m%d_%H%M%S.mp4"))
                path = self._ask_record_path(default, what)
                if not path and self._ask_discard(f"Discard the recording ({what})?"):
                    break
            if not path:
                self.notify(f"recording discarded ({what})")
                return None
            ext = os.path.splitext(path)[1].lower()
            if ext not in FORMATS.values():
                path, ext = path + ".mp4", ".mp4"
            prog = QtWidgets.QProgressDialog(f"Saving {os.path.basename(path)}…", "Cancel", 0, n, self)
            prog.setWindowTitle("Save the recording")
            prog.setWindowModality(QtCore.Qt.WindowModal)
            prog.setMinimumDuration(300)

            def progress(done, total):
                prog.setValue(done)
                QtWidgets.QApplication.processEvents()
                return not prog.wasCanceled()

            try:
                ok = (write_avi if ext == ".avi" else write_mp4)(path, store, fps, progress)
            except Exception as e:  # noqa: BLE001
                self.notify(f"saving the recording failed: {e}")
                QtWidgets.QMessageBox.warning(self, "Record", f"Saving the recording failed:\n{e}")
                return None
            finally:
                prog.close()
            if not ok:
                self.notify("saving the recording cancelled")
                return None
            self.notify(f"saved recording {os.path.basename(path)} ({what}) in {os.path.dirname(path)}")
            return path
        finally:
            store.discard()

    def _ask_record_path(self, default: str, what: str) -> str | None:
        from .recorder import FORMATS

        if self.ask_record_path is not None:
            return self.ask_record_path(default)
        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, f"Save the recording ({what})", default,
                                                        ";;".join(FORMATS))
        return path or None

    def _ask_discard(self, text: str) -> bool:
        if self.ask_discard is not None:
            return self.ask_discard(text)
        return QtWidgets.QMessageBox.question(self, "Record", text) == QtWidgets.QMessageBox.Yes

    def open_advanced(self):
        if self._adv is None:
            self._adv = AdvancedDialog(self.engine, self.save_settings, self, field_scale=self.field_scale,
                                       measured=self.measured_line_um, autotune=self.autotune)
            self._adv.applied.connect(self._after_advanced)
            self._adv.calibrated.connect(self._calibrated)
        self._adv.load()
        self._adv.show()
        self._adv.raise_()

    def _after_advanced(self):
        self.cb.ai_range_v = self._ai_range()
        self.scan.sync()
        self.fov.sync()
        self.image.sync()

    # ------------------------------------------------------------------ close
    # ------------------------------------------------------------- auto focus / stigmation
    def start_tune(self, what: str):
        """*what*: "focus" or "stig".  Returns the future (or None)."""
        t = self.autotune
        if t is None:
            self.notify("auto focus / stigmation needs the microscope (remote control) and the imaging engine")
            return None
        try:
            return t.auto_stigmate() if what == "stig" else t.auto_focus()
        except Exception as e:  # noqa: BLE001
            self.notify(f"auto focus / stigmation: {e}")
            return None

    def cancel_tune(self) -> None:
        if self.autotune is not None:
            self.autotune.cancel()

    def _tune_dialog(self, title: str, cancel_text: str = "Cancel"):
        """The modal window of our auto focus / stigmation, with the plot of the sharpness."""
        from .tune_dialog import TuneDialog

        return self._busy(title, f"{title}: test images of this scan field – easyEBL waits until it has finished.  "
                                 f"{cancel_text} (Esc) sets the start values again.",
                          cls=TuneDialog, cancel=self.cancel_tune, cancel_text=cancel_text)

    def _tune(self, what: str, title: str):
        fut = self.start_tune(what)
        if fut is not None:
            self._tune_dialog(title)
            if fut.done():  # (ended before the window was there)
                self._end_busy(fut.exception() is None and bool(getattr(fut.result(), "ok", True)))
        return fut

    def auto_focus(self):
        """Our auto focus in a modal window with progress and Cancel; returns a future of
        :class:`~easyebl.imaging.autotune.AutoTuneResult` (None if not started)."""
        return self._tune("focus", "Auto focus")

    def auto_stigmate(self):
        return self._tune("stig", "Auto stigmation")

    # ---------------------------------------------------------------- Align Rotation
    def exchange_in_blocked(self) -> str:
        """Why Exchange In cannot use the SEM now ("": it can – idle, or only imaging)."""
        if self.run_lock:
            return "a lithography schedule is running"
        if self.align_run is not None or self._abc is not None or (self.busy is not None and not self.busy.is_done) \
                or (self.autotune is not None and self.autotune.busy):
            return "the SEM is busy with an automatic function"
        if getattr(self, "_pick_cb", None) is not None:
            return "a position is to be clicked in the SEM image"
        if self.recording:
            return "a video is being recorded"
        st = self.engine.state
        if st == EngineState.CAPTURE:
            return "an image is being captured"
        if st == EngineState.PAUSED:
            return "another module is scanning"
        if st == EngineState.DISCONNECTED:
            return "the DAQ is not connected"
        return ""

    def exchange_in(self):
        """Exchange In, the stage at the Faraday cup: the lowest magnification, one image; the cup found there: Align
        Rotation.  The scan then goes on live (also when the cup was not found; not after Cancel)."""
        why = self.exchange_in_blocked()
        if why:
            self.notify(f"Exchange In: {why} – the rotation is not aligned")
            return None
        return self.align_rotation(exchange=True)

    def _exchange_prepare(self, rig) -> None:
        """(worker) The lowest magnification the SEM takes, then the cup must be in the image."""
        from ...microscope.sem import MAGNIFICATIONS

        fut = self.mic.set_magnification(MAGNIFICATIONS[0])  # the SEM goes to its lowest at this WD: read back
        t0 = time.monotonic()
        while not fut.done():
            rig.check()
            if time.monotonic() - t0 > 30:
                raise TimeoutError("the SEM did not answer the magnification")
            time.sleep(0.05)
        mag = fut.result()
        if not mag:
            raise RuntimeError("the SEM's magnification could not be read back")
        self.field_scale.apply()  # the field at it
        rig.check()
        rig.m = np.asarray(rig.bridge.call(lambda f: f.set_result(self.stage_move_matrix()), rig.cancelled), float)
        rig.log(f"Exchange In: ×{mag:g}, the lowest magnification (field "
                f"{self.engine.calibration.field_size_um / 1e3:.2f} mm): looking for the Faraday cup")
        rig.find_cup(" at its recorded position", click=False)

    def align_rotation(self, exchange: bool = False):
        """Align Rotation (:mod:`easyebl.imaging.align_rotation`) in the modal progress window (Cancel /
        Esc): the Faraday cup and the Stage center from the stage positions (``litho.json``), the R
        direction found kept there.  *exchange*: for :meth:`exchange_in`.  Returns the run (None: not started – the reason in the status bar)."""
        if self.align_run is not None:
            self.notify("Align Rotation is already running")
            return None
        if self.run_lock:
            self.notify("Align Rotation: a lithography schedule is running")
            return None
        st = self._stage()
        if st is None:
            self.notify("Align Rotation needs the stage (microscope not connected)")
            return None
        from ...litho.settings import LithoSettings
        from .align import AlignRotationRun, SEMAlignRig

        s = LithoSettings.shared()
        cup = s.faraday
        if cup.x == 0.0 and cup.y == 0.0:
            self.notify("Align Rotation: the Faraday cup's position is not recorded (Stage tab → Faraday Cup → Set)")
            return None
        centre = s.stage_centre
        busy = None

        def log(text):
            self.notify(text)
            if busy is not None and not busy.is_done:
                busy.set_progress(text)

        make = self.align_rig_factory or SEMAlignRig
        rig = make(self, st, self.stage_move_matrix(), self.beam_current_monitor, log)
        self.notify(f"Align Rotation: the Faraday cup recorded at ({cup.x:.1f}, {cup.y:.1f}) µm, the Stage center "
                    f"({centre[0]:.1f}, {centre[1]:.1f}) µm")
        busy = self._busy("Exchange In" if exchange else "Align Rotation",
                          ("Exchange In – " if exchange else "") + "Align Rotation: images of the Faraday cup, the stage's R turned until "
                          "the cup is where it was recorded – easyEBL waits until it has finished.",
                          cancel=rig.cancel)
        busy.kind = "align_rotation"
        self.align_run = AlignRotationRun(rig, (cup.x, cup.y), centre, s.r_direction,
                                          done=lambda res: self._align_done(res, exchange),
                                          prepare=self._exchange_prepare if exchange else None)
        self.a_align_r.setEnabled(False)
        return self.align_run

    def _align_done(self, res, exchange: bool = False) -> None:
        from ...litho.settings import LithoSettings
        from ..align_rotation import AlignCancelled, CupNotFound

        self.align_run = None
        self.a_align_r.setEnabled(not self.run_lock)
        ok = isinstance(res, dict)
        if ok:
            s = LithoSettings.shared()
            d = int(res["r_direction"])
            if d != s.r_direction:
                s.r_direction = d
                try:
                    s.save()
                except OSError:
                    pass
            self.notify(f"Align Rotation: turned {res['turned_deg']:+.3f}°, {res['left_deg']:+.3f}° left "
                        f"({res['stopped']}); the cup {res['miss_um']:.0f} µm from where it was recorded "
                        f"({res['radial_um']:+.1f} µm {'farther from' if res['radial_um'] >= 0 else 'nearer to'} "
                        "the Stage center)")
        elif isinstance(res, AlignCancelled):
            self.notify("Align Rotation: cancelled")
        elif exchange and isinstance(res, CupNotFound):
            self.notify(f"Exchange In failed: no Faraday cup at its recorded position ({res}) – the rotation is not aligned. "
                        "Bring the cup into view, then Align Rotation")
        else:
            self.notify(f"Align Rotation failed: {type(res).__name__}: {res}")
        self._end_busy(ok)
        if exchange and not isinstance(res, AlignCancelled):  # live on the cup
            try:
                self.reset_full_fov()
                self.engine.run()
            except Exception as e:  # noqa: BLE001
                self.notify(f"Exchange In: the live scan did not start: {e}")
        self.alignRotationDone.emit(res)

    def closeEvent(self, ev):  # noqa: N802
        if self.align_run is not None:
            self.align_run.rig.cancel()
        self.cancel_pick()
        if self.vibration is not None:
            self.vibration.close()
        for d in (self.stage_analysis_dialog, self.stage_check_dialog, self.stage_periodic_dialog):
            if d is not None:
                d.abort()
                d.close()
        if self.recording:  # offer to save what was recorded
            self.stop_record()
        tuner = self.autotune
        if tuner is not None:
            tuner.remove_listener(self.tuneEvent.emit)
        if tuner is not None and self._own_autotune:
            tuner.close()
        if self._own_scale:
            self.field_scale.close()
        self.timer.stop()
        self._status_timer.stop()
        try:
            self.engine.stop()  # the engine gives the scan back to the SEM when it stops
            self.engine.wait_idle(5.0)
        finally:
            self._sub.close()
            if self.owns_engine:
                self.engine.close()
        super().closeEvent(ev)
