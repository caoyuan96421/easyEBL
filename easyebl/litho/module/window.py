"""The Lithography window: stage view (SCS with the chips and their fields, the stage positions of
the microscope's Stage tab), the Exposure Schedule (Field settings, chips, Exposures), calibration
and alignment status.

Hosted by the easyEBL main window (its Lithography tab).  The window works through a
:class:`~easyebl.litho.runner.LithoHardware`: :class:`~.hardware.BackendHardware` on the
easyEBL backend, or :class:`~easyebl.litho.runner.SimulatedHardware` (tests, demos).
"""
from __future__ import annotations

from dataclasses import replace
import math
import os
import threading
import time

import numpy as np
import shiboken6
from PySide6 import QtCore, QtGui, QtWidgets

from ...gui.folders import documents_dir
from ..coords import SCAN_ROTATION_SIGN, stage_rotation
from ..height import Z_MATCH_UM
from ..fieldcal import Condition
from ..runner import LithoHardware, ScheduleRunner
from ..schedule import (FIXED_STEPS, ColumnSetting, Exposure, FieldSetting, PatternLibrary, Schedule, ScheduleError,
                        assign_markers, beam_current_for, calibration_problem, exposure_fields, field_size_of,
                        find_beamcal, format_duration, plan)
from ..settings import LithoSettings, default_litho_settings_path
from ..beamdelay import beam_delay_us, image_lag_us
from .beamcal_window import BeamCalWindow
from .beamdelay_window import BeamDelayWindow
from .dialogs import FieldSizesDialog, MoveFieldsDialog, MoveStageDialog, StageAxesDialog
from .fieldcal_window import FieldCalWindow
from .hardware import GuiBridge, show_prompt
from .tabs import PositionsHub, ScheduleTab, _idx
from .simulate import SPEEDS as SIM_SPEEDS
from .view import StageView, snap_targets

__all__ = ["LithoWindow"]

SCHEDULE_FILTER = "easyEBL schedule (*.ebls.json *.json);;All files (*)"
GDS_FILTER = "GDSII (*.gds *.gds2 *.gdsii);;All files (*)"


class _RunSignals(QtCore.QObject):
    event = QtCore.Signal(str, object)
    loaded = QtCore.Signal(object, object)  # (load token, error | None): GDS files read in the background


#: a GDS file at least this large (bytes) is read in the background when the schedule is planned on
#: an edit (or set): the window stays live; smaller ones are read on the spot
BACKGROUND_GDS_BYTES = 20_000_000
#: a run's calculation (reading the GDS, preparing / compiling a field) shows the progress dialog when it
#: lasts longer than this (ms)
BUSY_DELAY_MS = 500
#: how often the output buffer's fill and the write progress are shown (ms)
STREAM_MS = 200
#: the run logs kept in the folder "litho logs"
RUN_LOGS_KEPT = 200
#: the stage this close to the calibration sample's position is on it: its WD is noted (µm)
GRID_RADIUS_UM = 3000.0


def _set_text(label, text: str) -> None:
    """Only on a change (the status is refreshed twice a second: no needless relayout)."""
    if label.text() != text:
        label.setText(text)


def _set_style(label, style: str) -> None:
    if label.styleSheet() != style:
        label.setStyleSheet(style)


class LithoWindow(QtWidgets.QMainWindow):
    #: the microscope controls a run leaves to the user: "" (no run), "run" (the column locked) or
    #: "focus" (the run asks for a focus by hand: focus and stigmation free)
    runLock = QtCore.Signal(str)

    def __init__(self, hardware=None, settings: LithoSettings | None = None, parent=None):
        super().__init__(parent)
        self.settings = settings or LithoSettings.shared()  # shared with the Microscope window
        self.bridge = GuiBridge(self)
        self.sig = _RunSignals(self)
        self.sig.event.connect(self._on_event)
        self.sig.loaded.connect(self._gds_loaded)
        self._loading = None  # (token, paths) of the GDS files being read in the background
        self.measured_pa = None  # the beam current measured last (pA), for a run after the fixed steps
        self.measured_map = None  # the beam current map measured last (CurrentMap; Map beam current)
        if hardware is not None and not isinstance(hardware, LithoHardware) and callable(hardware):
            hardware = hardware(self)  # a factory: (window) -> LithoHardware (uses window.bridge)
        self.hw: LithoHardware = hardware or LithoHardware()
        if hasattr(self.hw, "status"):
            self.hw.status = lambda text: self.sig.event.emit("status", {"text": text})
        if hasattr(self.hw, "on_focus_prompt"):  # the focus prompt (GUI thread): focus and stigmation free
            self.hw.on_focus_prompt = lambda on: self._set_run_lock("focus" if on else "run")
        self.run_lock = ""
        self.axes = self.hw.stage_axes()  # Hardware → Configure… → Microscope
        self.library = PatternLibrary()
        self.schedule = Schedule([FieldSetting.new()])
        self.chips: dict = {}  # chip name -> measured ChipTransform (this window session only)
        self.fieldcal_window: FieldCalWindow | None = None
        self.beamcal_window: BeamCalWindow | None = None
        self.beamdelay_window: BeamDelayWindow | None = None
        self._delay_abort = None  # (threading.Event) while the beam delay is measured
        self._cal_future = None  # a result waiting for Accept / Discard
        self._beam_future = None
        self._cal_in_schedule = False
        self._sizes_dialog: FieldSizesDialog | None = None  # open (not modal)
        self.last_map = None  # FieldMap of the field written last
        self.runner: ScheduleRunner | None = None
        self._thread: threading.Thread | None = None
        #: the progress dialog of a run's calculation (easyebl.gui.busy.BusyDialog) and its latest state
        self.busy_dialog = None
        self._busy_data: dict | None = None
        self._question_box = None  # Run's question while it waits (_question)
        self.notices: list = []  # the open information boxes of a run's notices (_notice)
        self._busy_timer = QtCore.QTimer(self)
        self._busy_timer.setSingleShot(True)
        self._busy_timer.timeout.connect(self._open_busy)
        self.modified = False
        self.ask_on_close = True
        self.plans = None

        # --- central view
        self.view = StageView()
        self.view.stepClicked.connect(lambda i: self.tab_schedule.select(i))
        self.view.contextRequested.connect(self._context_menu)
        self.view.markerPicked.connect(self._marker_picked)
        self.view.pickCancelled.connect(self._pick_cancelled)
        self._picking = None  # marker picking on the plot: {op, kind, k, n}
        self.setCentralWidget(self.view)
        self._run_log = None  # the run's log file, open while it runs
        self._stream_timer = QtCore.QTimer(self)  # while a run is on: the output buffer and the write progress
        self._stream_timer.setInterval(STREAM_MS)
        self._stream_timer.timeout.connect(self._stream_tick)

        # --- the schedule (side dock)
        # the stage positions are edited in the microscope's Stage tab (the same settings)
        PositionsHub.instance().changed.connect(self._hub_changed)
        self.tab_schedule = ScheduleTab()
        self.tab_schedule.output_rate = lambda: self.hw.output_rate()
        self.tab_schedule.measured_map = lambda: self.measured_map
        self.tab_schedule.delay_cal = lambda: self.settings.beam_delay_measured
        self.tab_schedule.clearCurrentRequested.connect(self.clear_measured_current)
        self.view.output_rate = self._output_rate
        self.tab_schedule.new_exposure = self._new_exposure
        self.tab_schedule.new_chip = self._new_chip
        self.tab_schedule.field_sizes = lambda: self.settings.field_sizes
        self.tab_schedule.confirm = lambda: self.ask_on_close
        self.tab_schedule.fieldSizeChanged.connect(lambda f: self._update_status())
        ce = self.tab_schedule.chip_editor
        ce.confirm = lambda: self.ask_on_close
        ce.stage_position = self.hw.stage_position
        ce.stage_z = self.hw.stage_z
        ce.wd = self._wd
        ce.alignment = self._chip_status
        ce.measured = lambda name: self.chips.get(name)
        ce.forget = lambda name: self.chips.pop(name, None)
        ce.axes = lambda: self.axes
        ce.z_cal = self._chip_z_cal
        ce.to_ccs = lambda name, scs: self._chip_map(name).to_ccs(np.asarray(scs, float))
        ce.to_scs = lambda name, ccs: self._chip_map(name).to_scs(np.asarray(ccs, float))
        ce.field_centres = lambda name: [f for op in self.schedule.exposures if op.chip == name
                                         for f in self._field_centres(op)]
        ce.resetRequested.connect(self.reset_chip)
        ce.moveRequested.connect(lambda name: self.move_chip_dialog(name))
        ce.pickRequested.connect(lambda name: self.pick_height_point(name))
        ce.gotoRequested.connect(lambda x, y, z, wd: self.goto_stage(x, y, z, wd))
        ed = self.tab_schedule.editor
        ed.presets = self.hw.preset_names
        ed.positions = self.settings.positions
        ed.top_cells = self.library.top_cells
        ed.dose_text = self._dose_text
        ed.local_fields = self._local_fields
        ed.current_for = self._current_for
        ed.plan_of = self._plan_of
        ed.fields_info = self._fields_info
        ed.field_centres = self._field_centres
        ed.field_sizes = lambda: self.settings.field_sizes
        ed.stored_beamcal = self._stored_beamcal
        ed.stored_fieldcal = self._stored_fieldcal
        ed.pickGdsRequested.connect(self.pattern_for_selected)
        ed.reloadGdsRequested.connect(self.reload_pattern_for_selected)
        ed.pickMarkersRequested.connect(lambda kind, k: self.pick_markers(kind, k))
        self.tab_schedule.changed.connect(self._schedule_edited)
        self.tab_schedule.selectionChanged.connect(self._selection_changed)
        self.tab_schedule.runRequested.connect(self.run)
        self.tab_schedule.pauseRequested.connect(self.pause)
        self.tab_schedule.abortRequested.connect(self.abort)
        dock = QtWidgets.QDockWidget("Exposure Schedule")
        dock.setObjectName("litho-side")
        dock.setFeatures(QtWidgets.QDockWidget.DockWidgetMovable | QtWidgets.QDockWidget.DockWidgetFloatable)
        dock.setWidget(self.tab_schedule)
        dock.setMinimumWidth(460)
        self.addDockWidget(QtCore.Qt.RightDockWidgetArea, dock)
        self.side_dock = dock

        # --- log
        self.log_box = QtWidgets.QPlainTextEdit()
        self.log_box.setReadOnly(True)
        self.log_box.setMaximumBlockCount(2000)
        self.progress = QtWidgets.QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setMaximumWidth(180)
        self.buffer_bar = QtWidgets.QProgressBar()
        self.buffer_bar.setRange(0, 1000)
        self.buffer_bar.setFixedWidth(150)
        self.buffer_bar.setToolTip("The DAQ's output buffer while a field is written: the seconds of pattern queued ahead "
                                   "of the beam. It fills before the beam starts and runs empty at the end of the "
                                   "field; empty before that, the exposure stops (and can be resumed)")
        self._writing = None
        ld = QtWidgets.QDockWidget("Messages")
        ld.setObjectName("litho-log")
        ld.setWidget(self.log_box)
        self.addDockWidget(QtCore.Qt.BottomDockWidgetArea, ld)
        ld.setMaximumHeight(140)
        self.log_dock = ld

        self._make_menus()
        self._make_toolbar()
        self._make_status()
        self._replan_timer = QtCore.QTimer(self)
        self._replan_timer.setSingleShot(True)
        self._replan_timer.setInterval(120)
        self._replan_timer.timeout.connect(self._replan_live)
        self._grid_unsaved = False  # settings.grid_focus changed since it was written
        self._grid_left_wd = None  # the WD a run left (nan: to be read), not a focus on the sample
        self._timer = QtCore.QTimer(self)
        self._live_key = None  # what the plot shows of the stage, the FoV and the scan (_tick)
        self._timer.timeout.connect(self._tick)
        self._timer.start(500)
        self.set_schedule(self.schedule)
        self._set_running_ui(False)
        self._orient()
        self.update_sample_stage()
        self._positions_changed()
        self._tick()
        self.resize(1500, 950)

    # ================================================================ UI
    def _make_menus(self):
        mb = self.menuBar()
        tab = self.tab_schedule

        def act(menu, text, fn=None, shortcut=None):
            a = menu.addAction(text)
            if fn is not None:
                a.triggered.connect(lambda _=False, fn=fn: fn())
            if shortcut is not None:
                a.setShortcut(shortcut)
            return a

        m = mb.addMenu("&Schedule")
        self.a_new = act(m, "New", self.new_schedule, QtGui.QKeySequence.New)
        self.a_open = act(m, "Open…", self.open_dialog, QtGui.QKeySequence.Open)
        self.a_save = act(m, "Save", self.save, QtGui.QKeySequence.Save)
        self.a_save_as = act(m, "Save as…", self.save_as, QtGui.QKeySequence.SaveAs)
        m.addSeparator()
        act(m, "Validate", self.validate, "F7")
        self.a_run = act(m, "Run", lambda: self.run(0), "F5")
        self.a_run_from = act(m, "Run from the selected step", lambda: self.run(tab.run_index()), "Shift+F5")
        self.a_pause = act(m, "Pause after this step")
        self.a_pause.setCheckable(True)
        self.a_pause.toggled.connect(tab.b_pause.setChecked)
        tab.b_pause.toggled.connect(self.a_pause.setChecked)
        self.a_abort = act(m, "Abort", self.abort)
        m.addSeparator()
        self.a_reset = act(m, "Reset the alignment of all chips", self.reset_all_chips)

        m = mb.addMenu("S&tep")
        self.a_add_exp = act(m, "Add Exposure", lambda: tab.add_op(self._new_exposure()), "Ctrl+E")
        self.a_add_gds = act(m, "Add Exposure of a GDS file…", self.add_exposure_dialog, "Ctrl+I")
        self.a_add_chip = act(m, "Add Chip", tab.add_chip)
        self.a_add_field = act(m, "Add Field setting", tab.add_field)
        m.addSeparator()
        self.a_dup = act(m, "Duplicate", tab.duplicate, "Ctrl+D")
        self.a_del = act(m, "Delete", tab.delete)
        self.a_up = act(m, "Move up", lambda: tab.move(-1), "Ctrl+Up")
        self.a_down = act(m, "Move down", lambda: tab.move(+1), "Ctrl+Down")
        m.addSeparator()
        self.a_move = act(m, "Move pattern…", lambda: self.move_chip_dialog(), "Ctrl+M")
        self.field_actions = [self.a_add_exp, self.a_add_gds, self.a_add_chip, self.a_add_field, self.a_dup,
                              self.a_del, self.a_up, self.a_down, self.a_move]

        m = mb.addMenu("&Calibration")
        self.a_run_cal = act(m, "Run the selected Field setting's steps only (field size, beam setting, beam "
                                "calibration, beam current)", self.run_calibration_steps, "Ctrl+K")
        self.a_sizes = act(m, "Field sizes…", lambda: self.field_sizes_dialog())
        self.a_beamdelay = act(m, "Beam delay…", self.beam_delay_dialog)
        m.addSeparator()
        self.a_forget_beam = act(m, "Forget the beam calibration of this field size", self.forget_beamcal)
        self.a_forget_cal = act(m, "Forget the field calibration of this field size", self.forget_calibration)

        m = mb.addMenu("&View")
        act(m, "Zoom to all", self.view.zoom_all, "Ctrl+0")
        act(m, "Zoom to the selected step", self.zoom_selected, "Ctrl+9")
        m.addSeparator()
        self.a_as_sem = m.addAction("Show as the SEM image (flip mirrored stage axes)")
        self.a_as_sem.setCheckable(True)
        self.a_as_sem.setChecked(True)
        self.a_as_sem.toggled.connect(lambda on: self._orient())

        m = mb.addMenu("St&age")
        act(m, "Move stage…", lambda: self.move_stage_dialog())
        act(m, "Go to the selected step's first field", self.goto_selected_field)
        m.addSeparator()
        act(m, "Sample stages…", lambda: self.sample_stages_dialog())
        act(m, "Exchange position…", lambda: self.exchange_position_dialog())
        act(m, "Stage settings…", self.edit_axes)

    def _make_toolbar(self):
        """Plot tools (icon, text under it): zoom, move the pattern or the stage, the drawing modes."""
        from ...gui.icons import icon, tool_bar

        tb = tool_bar("litho_tools", self)
        self.addToolBar(QtCore.Qt.TopToolBarArea, tb)
        self.tools = tb

        def act(name, text, tip, fn=None, checkable=False):
            a = tb.addAction(icon(name), text)
            a.setToolTip(tip)
            a.setCheckable(checkable)
            if fn is not None:
                (a.toggled if checkable else a.triggered).connect(fn if checkable else (lambda _=False: fn()))
            return a

        self.a_zoom_pattern = act("zoom_pattern", "Zoom to pattern", "zoom the plot to what is written and the alignment markers",
                                  self.view.zoom_pattern)
        self.a_move_pattern = act("move_pattern", "Move pattern", "move the selected chip's pattern (its CCS) on "
                                  "the stage (Ctrl+M)", lambda: self.move_chip_dialog())
        self.a_move_stage = act("move_stage", "Move stage", "move the stage by a distance, to a position, a marker "
                                "or a stage position", lambda: self.move_stage_dialog())
        self.a_show_stage = act("sample_stage", "Show Stage", "outline a sample stage (mount) in grey: click to "
                                "choose it (or No stage); display only")
        self.a_show_stage.setCheckable(True)  # checked: a stage is shown (the menu sets it)
        self.stage_menu = QtWidgets.QMenu(self)
        self.stage_menu.aboutToShow.connect(self._fill_stage_menu)
        self.a_show_stage.setMenu(self.stage_menu)
        tb.widgetForAction(self.a_show_stage).setPopupMode(QtWidgets.QToolButton.InstantPopup)
        self._fill_stage_menu()
        tb.addSeparator()
        self.a_color_field = act("color_field", "Color by Field", "each field's patterns in a colour of its own",
                                 lambda on: self._color_mode("field", on), True)
        self.a_color_dose = act("color_dose", "Color by Dose", "the patterns coloured by their dose factor (from the "
                                "GDS: the Exposure's dose source)", lambda on: self._color_mode("dose", on), True)
        self.a_simulate = act("simulate", "Simulate write", "a dummy write on the plot, shape by shape in the "
                              "order the run writes (the fields in turn, each field's shapes in the writer's order): "
                              "each shape takes its writing time ÷ the speed (the arrow: 1× … 1000×); the plot zoomed to the "
                              "pattern and frozen, the shapes added back as they are written (the one being written "
                              "red); press again to stop, click the plot to go back. Nothing is sent to the hardware",
                              self._simulate, True)
        self.sim_menu = QtWidgets.QMenu(self)
        self.sim_speeds = QtGui.QActionGroup(self)
        for sp in SIM_SPEEDS:
            a = self.sim_menu.addAction(f"{sp}× the writing time")
            a.setCheckable(True)
            a.setChecked(sp == self.view.simulator.speed)
            a.triggered.connect(lambda _=False, sp=sp: self._sim_speed(sp))
            self.sim_speeds.addAction(a)
        self.a_simulate.setMenu(self.sim_menu)
        tb.widgetForAction(self.a_simulate).setPopupMode(QtWidgets.QToolButton.MenuButtonPopup)
        self.view.simulator.status.connect(self._sim_status)
        self.view.simulator.finished.connect(lambda _stopped: self._sim_ended())
        self.a_dots = act("dots", "Show dots", "the shots (10 nm filled circles, from the compiled job at the reference beam current), "
                          "compiled once (progress dialog) and kept in memory; shown while the plot is zoomed in to "
                          "10 × 10 µm or less and hidden above",
                          lambda on: self.view.set_modes(dots=on), True)
        self.field_actions = list(self.field_actions) + [self.a_move_pattern, self.a_simulate]

    # ---------------------------------------------------------------- simulate write
    def _simulate(self, on: bool) -> None:
        if on and not self.view.sim_fields:
            self.replan()
        self.view.simulate(on)

    def _sim_speed(self, speed: int) -> None:
        self.view.simulator.speed = int(speed)

    def _sim_status(self, text: str) -> None:
        if not self._running_ui:
            self.l_run.setText(text)
            done, tot = self.view.simulator.shape_progress()
            self.progress.setValue(int(round(1000 * done / tot)) if tot else 0)
            self.progress.show()

    def _sim_ended(self) -> None:
        if not self._running_ui:
            self.progress.hide()
        self.a_simulate.blockSignals(True)
        self.a_simulate.setChecked(False)
        self.a_simulate.blockSignals(False)

    def _color_mode(self, mode: str, on: bool) -> None:
        other = self.a_color_dose if mode == "field" else self.a_color_field
        if on and other.isChecked():
            other.blockSignals(True)
            other.setChecked(False)
            other.blockSignals(False)
        self.view.set_modes(color=mode if on else "plain")

    def _make_status(self):
        """One line: the selected chip and field size (the details – alignment, WD, calibrations, stage – in
        its tooltip), the chip's fields and shapes, its beam time; while a run exposes it: the shapes
        exposed, a progress bar and the time left (a message needing the user instead, until it is
        answered)."""
        sb = self.statusBar()
        self.l_chip = QtWidgets.QLabel()
        self.l_counts = QtWidgets.QLabel()
        self.l_time = QtWidgets.QLabel()
        self.l_run = QtWidgets.QLabel()
        self.l_run.setStyleSheet("color:#fd4")
        for w in (self.l_chip, self.l_counts, self.l_time):
            sb.addWidget(w)
            w.setContentsMargins(6, 0, 10, 0)
        for w in (self.l_run, self.progress, self.buffer_bar):
            sb.addPermanentWidget(w)
        for w in (self.progress, self.buffer_bar):
            sp = w.sizePolicy()
            sp.setRetainSizeWhenHidden(True)  # shown / hidden: the status bar (and the plot above it) not resized
            w.setSizePolicy(sp)
            w.hide()
        self.status_details: list = []  # the tooltip's lines (alignment, field size, WD, calibrations, …)
        self._stage_text = "stage ?"
        self._run_msg = None  # a message needing the user (an error, focus by hand): shown until the next field
        self._run_status = ""  # what the run does between fields
        self._done_fields: set = set()  # (step, field) written in this run
        self._expose_t0: dict = {}  # chip -> when its first field started (this run)
        self._write_frac = 0.0  # the field being written: its progress
        self._summary = (None, None, None)  # (the plans, (chip, steps), the chip's summary)

    def log(self, text: str) -> None:
        line = time.strftime("%H:%M:%S  ") + text
        self.log_box.appendPlainText(line)
        self._write_log(line)

    def _write_log(self, line: str) -> None:
        if self._run_log is not None:
            try:
                self._run_log.write(line + "\n")
                self._run_log.flush()  # (there after a crash too)
            except OSError:
                self._run_log = None

    def _open_run_log(self) -> None:
        """A log file for the run, ``litho logs/litho_<date>_<time>.log`` next to the settings; the last
        :data:`RUN_LOGS_KEPT` are kept."""
        self._close_run_log()
        try:
            folder = os.path.join(os.path.dirname(os.path.abspath(self.settings.path or default_litho_settings_path())), "litho logs")
            os.makedirs(folder, exist_ok=True)
            old = sorted(f for f in os.listdir(folder) if f.startswith("litho_") and f.endswith(".log"))
            for f in old[:max(0, len(old) + 1 - RUN_LOGS_KEPT)]:
                os.remove(os.path.join(folder, f))
            path = os.path.join(folder, time.strftime("litho_%Y%m%d_%H%M%S.log"))
            self._run_log = open(path, "a", encoding="utf-8")
        except OSError as e:
            self.log(f"WARNING the run's log is not saved: {e}")
            return
        self.log(f"log: {path}")

    def _close_run_log(self) -> None:
        f, self._run_log = self._run_log, None
        if f is not None:
            try:
                f.close()
            except OSError:
                pass

    def _stream_tick(self) -> None:
        """The output buffer of the field being written, and how much of the field the beam has written."""
        try:
            m = self.hw.stream_monitor()
        except Exception:  # noqa: BLE001
            m = None
        if m is None or not m.rate or not m.buffer_samples:
            self.buffer_bar.hide()
            return
        fill, size = m.fill_samples, m.buffer_samples
        frac = min(1.0, fill / size)
        state = ("Filling" if not m.running else "Last" if m.job_queued else "Buffer")
        self.buffer_bar.setValue(int(round(1000 * frac)))
        self.buffer_bar.setFormat(f"{state} {fill / m.rate:.1f} / {size / m.rate:.3g} s")
        low = m.running and not m.job_queued
        color = "#c0392b" if low and frac < 0.2 else "#b9770e" if low and frac < 0.5 else "#2e7d4f"
        _set_style(self.buffer_bar, "QProgressBar{text-align:center} QProgressBar::chunk{background:%s}" % color)
        self.buffer_bar.show()
        if m.job_samples:
            self._write_progress(m.job_done / m.job_samples)

    def _field(self) -> float:
        try:
            return float(self.hw.field_um())
        except Exception:  # noqa: BLE001
            return 100.0

    def _field_at_1x(self) -> float:
        try:
            return float(self.hw.field_at_1x_um())
        except Exception:  # noqa: BLE001
            return 100_000.0

    def _wd(self):
        try:
            return self.hw.working_distance_mm()
        except Exception:  # noqa: BLE001
            return None

    def _selected_chip(self) -> str:
        c = self.tab_schedule.selected_chip()
        if c is not None:
            return c.name
        f = self.tab_schedule.selected_field()
        chips = (f.chips if f is not None else []) or self.schedule.chips
        return chips[0].name if chips else ""

    def _selected_field(self):
        """The Field setting of the selected row (else the first)."""
        return self.tab_schedule.selected_field() or self.schedule.fields[0]

    def _field_size(self) -> str:
        """The field size of the selected Field setting (the calibration dialogs, the status, the view)."""
        return self._selected_field().field_size

    def _chip_map(self, name: str):
        chip = self.schedule.chip(name)
        return self.chips.get(name) or chip.nominal(self.axes)

    def _chip_z_cal(self, name: str):
        """Z_cal of the field size of chip *name*'s Field setting (µm; None: not known)."""
        f = self.schedule.field_of(name)
        return self.settings.z_cal(f.field_size) if f is not None else None

    def _chip_status(self, name: str) -> str:
        g = self.chips.get(name)
        return "nominal (origin)" if g is None else g.describe(self.axes)

    def _update_status(self):
        name = self._selected_chip()
        g = self.chips.get(name)
        sch = self._field_size()
        fs = field_size_of(sch, self.settings.field_sizes)
        wd = self._wd()
        # the calibrations of the schedule's field size (at its magnification, whatever the column's now)
        cond = (Condition(float(fs.magnification), getattr(self.hw, "last_preset", None), wd, fs.name)
                if fs is not None else self.condition())
        bc = self.beamcal(cond)
        cal = self.calibration
        warn = fs is None or (bc is None and bool(self.settings.beamcals)) or (cal is not None
                                                                                and not cal.valid_for(cond))
        details = [
            "Chip: none" if not name else (f"Chip {name}: nominal (no Global Align)" if g is None
                                           else f"Chip {name}: {g.describe(self.axes)}"),
            f"Field size {sch or 'none'} (selected)" + (f": ×{fs.magnification:g}, Z {self.z_cal():g} µm"
                                                        if fs is not None else ""),
            "WD ?" if wd is None else f"WD {wd:.3f} mm",
            f"Beam calibration: none for {cond.describe()}" if bc is None else f"Beam calibration: {bc.describe()}",
            (f"Field calibration: none for {sch or 'no field size'}" if cal is None
             else f"Field calibration: {cal.describe(self.axes)}" if cal.valid_for(cond)
             else f"Field calibration: for {cal.condition.describe()}, not {cond.describe()}"),
            "Last field: " + ("–" if self.last_map is None else self.last_map.describe()),
            f"field {self._field():.4g} µm (now)",
            self._stage_text,
        ]
        self.status_details = details
        _set_text(self.l_chip, (f"{name}" if name else "No chip") + f" · {sch or 'no field size'}"
                  + (" ⚠" if warn else ""))
        _set_style(self.l_chip, "color:#9aa" if not name else "color:#fb4" if warn else "")
        tip = "\n".join(details)
        if self.l_chip.toolTip() != tip:
            self.l_chip.setToolTip(tip)
        summ = self._chip_summary(name)
        a, ln, d = (sum(f[2][k] for f in summ) for k in range(3))
        _set_text(self.l_counts, f"{len(summ)} field{'' if len(summ) == 1 else 's'} · {a:,} polygons, {ln:,} lines, "
                                 f"{d:,} dots" if name else "")
        times = [f[3] for f in summ]
        _set_text(self.l_time, "" if not summ else ("beam time ?" if any(t is None for t in times)
                                                    else f"≈ {format_duration(sum(times))} beam time"))
        self._update_run(name, summ)

    def _chip_summary(self, name: str) -> list:
        """[(step, field index, (polygons, lines, dots), beam time s | None)] of chip *name*'s fields with
        shapes to write (its enabled Exposures, from the plan), kept while the plan stays."""
        key = (name, len(self.schedule.operations))
        if self._summary[0] is self.plans and self._summary[1] == key:
            return self._summary[2]
        out = []
        ops = self.schedule.operations
        for p in self.plans or []:
            op = ops[p.index] if 0 <= p.index < len(ops) else None
            if not isinstance(op, Exposure) or op.chip != name or not op.enabled or op.alignment_only:
                continue
            for fp in p.fields:
                c = tuple(getattr(fp, "counts", (0, 0, 0)))
                if not sum(c):
                    continue
                bt = (p.beam_time_s * fp.points / p.points if p.beam_time_s is not None and p.points > 0 else None)
                out.append((p.index, fp.index, c, bt))
        self._summary = (self.plans, key, out)
        return out

    def _update_run(self, name: str, summ: list) -> None:
        """The run's side of the status bar: a message needing the user; while a field of the selected chip
        is being written (or some are written), its shapes exposed / total, the progress and the time
        left; else what the run does."""
        if not getattr(self, "_running_ui", False):  # (also while the window is built)
            if not self.view.simulator.running and self.view.sim_layer is None:
                self.progress.hide()
            return
        if self._run_msg:
            _set_text(self.l_run, self._run_msg)
            return
        keys = {(f[0], f[1]) for f in summ}
        if not (self._writing in keys or keys & self._done_fields):
            _set_text(self.l_run, self._run_status or "running")
            self.progress.hide()
            return
        tot = sum(sum(f[2]) for f in summ)
        done_n, done_b, tot_b = 0, 0.0, 0.0
        for st, k, c, bt in summ:
            n, b = sum(c), (bt or 0.0)
            tot_b += b
            if (st, k) in self._done_fields:
                done_n, done_b = done_n + n, done_b + b
            elif (st, k) == self._writing:
                f = self._write_frac
                done_n += self.view.written_shapes(st, k, f, n)
                done_b += f * b
        frac = done_b / tot_b if tot_b > 0 else (done_n / tot if tot else 0.0)
        t0 = self._expose_t0.get(name)
        left = max(0.0, tot_b - done_b)
        if t0 is not None and done_b > 0:  # stage moves, alignment, settling: as they went so far
            left *= (time.monotonic() - t0) / done_b
        _set_text(self.l_run, f"{done_n:,} / {tot:,} shapes · "
                              + (f"{format_duration(left)} left" if tot_b > 0 else "time left ?"))
        self.progress.setValue(int(round(1000 * min(1.0, frac))))
        self.progress.show()

    def _set_run_text(self, text: str) -> None:
        """What the run does now (shown when no field of the selected chip is being written)."""
        self._run_status = text
        self.l_run.setText(text)

    def _tick(self):
        try:
            pos = self.hw.stage_position()
        except Exception:  # noqa: BLE001
            pos = None
        self._note_grid_focus(pos)
        self._stage_text = "stage ?" if pos is None else f"stage ({pos[0]:.1f}, {pos[1]:.1f}) µm"
        b, exact = self.fov_stage_to_beam()
        binv = np.linalg.inv(b)
        field = self._field()
        try:
            area = self.hw.scan_area()
        except Exception:  # noqa: BLE001
            area = None
        # the plot only when something drawn changed (a redraw paints every pattern again)
        bc = self._beamcal_now()
        key = (None if pos is None else tuple(np.round(np.asarray(pos, float)[:2], 2)), field,
               tuple(np.round(binv, 9).ravel()), bool(exact), repr(area), getattr(bc, "id", None))
        if key != self._live_key:
            self._live_key = key
            self.view.set_stage(pos)
            self.view.set_fov(pos, field, binv, inferred=not exact, beamcal=bc)
            self.view.set_scan(pos, area, field, binv, inferred=not exact, beamcal=bc)
        self._update_status()

    def _note_grid_focus(self, pos) -> None:
        """While the stage is within :data:`GRID_RADIUS_UM` of the calibration sample: the WD (and Z) there, as
        polled – the focus a beam calibration starts at.  A run notes its own focuses by hand instead (it also
        leaves a chip's WD set there: not taken until the WD changes)."""
        if self._running():
            self._grid_left_wd = math.nan  # whatever the run leaves
            return
        p = self.settings.calibration
        if pos is None or p is None or math.hypot(pos[0] - p.x, pos[1] - p.y) > GRID_RADIUS_UM:
            self._grid_left_wd = None
            self._save_grid_focus()
            return
        z, wd = self.hw.stage_z(), self._wd()
        if self.hw.stage_busy() or z is None or wd is None:
            return
        if self._grid_left_wd is not None:
            if math.isnan(self._grid_left_wd):
                self._grid_left_wd = wd
            if abs(wd - self._grid_left_wd) < 1e-4:
                return
            self._grid_left_wd = None
        g = {"wd_mm": float(wd), "z_um": float(z)}
        if g != self.settings.grid_focus:
            self.settings.grid_focus = g
            self._grid_unsaved = True

    def _save_grid_focus(self) -> None:
        """Written when the stage leaves the sample (and on closing), not at every change."""
        if self._grid_unsaved:
            self._grid_unsaved = False
            self._save_settings_quietly()

    def condition(self) -> Condition:
        """The column condition now (magnification, the beam preset this program recalled last, WD,
        the schedule's field size)."""
        try:
            mag = self.hw.magnification()
        except Exception:  # noqa: BLE001
            mag = None
        return Condition(mag, getattr(self.hw, "last_preset", None), self._wd(), self._field_size() or None)

    def z_cal(self) -> float | None:
        """Z_cal: the stage Z of the selected field size (1000 × its nominal WD, µm; None: none)."""
        return self.settings.z_cal(self._field_size())

    def _stored_beamcal(self, field_size: str | None = None):
        """The beam calibration stored for a field size (None: the selected one's; none: None)."""
        fs = field_size_of(field_size or self._field_size(), self.settings.field_sizes)
        if fs is None:
            return None
        return find_beamcal(self.settings.beamcals, Condition(float(fs.magnification), None, None, fs.name))

    def _stored_fieldcal(self, field_size: str):
        """(text, when) of the field calibration stored for a field size, if it applies at its magnification (else None)."""
        fs = field_size_of(field_size, self.settings.field_sizes)
        fc = self.settings.fieldcal(field_size)
        if fs is None or fc is None or not fc.valid_for(Condition(float(fs.magnification), None, None, fs.name)):
            return None
        return fc.describe(self.axes), time.strftime("%Y-%m-%d %H:%M", time.localtime(fc.timestamp))

    def _beamcal_now(self):
        """The beam calibration at the column's magnification (a run's: the one it uses; None: none)."""
        r = self.runner
        cond = replace(self.condition(), field_size=self._run_field_size() or None)
        return find_beamcal(r.beamcals if r is not None and self._running() else self.settings.beamcals, cond)

    def beamcal(self, condition: Condition | None = None):
        return find_beamcal(self.settings.beamcals, condition or self.condition())

    @property
    def calibration(self):
        """The field calibration of the selected field size (None: none)."""
        return self.settings.fieldcal(self._field_size())

    def stage_to_beam(self) -> np.ndarray:
        cond = self.condition()
        cal = self.calibration
        if cal is not None and cal.valid_for(cond):
            return stage_rotation(cal.stage_to_beam, self.axes)
        return self.axes.matrix

    def fov_stage_to_beam(self) -> tuple[np.ndarray, bool]:
        """(B, exact) for drawing the FoV: the field calibration valid now (exact), else the one
        measured / typed at the magnification closest to the column's (the field rotation changes
        slowly with the magnification), else the stage axes – both inferred."""
        cond = self.condition()
        cal = self.calibration
        if cal is not None and cal.valid_for(cond):
            return stage_rotation(cal.stage_to_beam, self.axes), True
        cals = [c for c in self.settings.fieldcals.values() if c.condition.magnification]
        if not cals:
            return self.axes.matrix, False
        mag = cond.magnification
        if not mag:
            best = cal if cal is not None else cals[0]
        else:
            best = min(cals, key=lambda c: abs(math.log(float(c.condition.magnification) / float(mag))))
        return stage_rotation(best.stage_to_beam, self.axes), False

    def _title(self):
        name = os.path.basename(self.schedule.path) if self.schedule.path else (self.schedule.name or "untitled")
        self.setWindowTitle(f"easyEBL – Lithography – {name}{' *' if self.modified else ''}")

    # ================================================================ model
    def _index_of(self, op) -> int:
        return next((k for k, o in enumerate(self.schedule.operations) if o is op), len(self.schedule.operations))

    def _current_for(self, op) -> tuple:
        """(current pA, measured) in force for *op* (see :func:`~easyebl.litho.schedule.beam_current_for`)."""
        cur, measured = beam_current_for(self.schedule, self._index_of(op))
        if measured and self.measured_pa:  # measured already: its value
            return float(self.measured_pa), False
        return cur, measured

    def _plan_of(self, op):
        if self.plans is None:
            return None
        i = next((k for k, o in enumerate(self.schedule.operations) if o is op), -1)
        return self.plans[i] if 0 <= i < len(self.plans) else None

    def _fields_info(self, op) -> str:
        p = self._plan_of(op)
        if p is None:
            return ""
        if not p.fields:
            return "no fields"
        try:
            flds = exposure_fields(op, self.library)
            asg = assign_markers(flds, op, p.field_um)
        except Exception as e:  # noqa: BLE001
            return f"{type(e).__name__}: {e}"
        parts = [f"{len(flds)} field(s) of {p.field_um:.4g} µm"]
        if op.path and op.field_placement == "lower_left":
            parts.append("centred on each cell (all layers)")
        if op.global_align:
            parts.append("Global Align in " + (asg.fields[asg.global_field].name + (", written: all fields in cell-name "
                                                "order" if asg.field0 else ", then the others in cell-name order")
                                                if asg.global_field is not None
                                                else "NO field: the markers do not fit in one field"))
        if op.local_align:
            parts.append(f"{len(asg.local)} field(s) with a Local marker")
        return " · ".join(parts)

    def _local_fields(self, op) -> list:
        """The field name each Local marker of *op* is assigned to (None: not used)."""
        p = self._plan_of(op)
        if p is None:
            return []
        try:
            asg = assign_markers(exposure_fields(op, self.library), op, p.field_um)
        except Exception:  # noqa: BLE001
            return []
        return [asg.fields[k].name if k is not None else None for k in asg.marker_field]

    def _field_centres(self, op) -> list:
        try:
            return [f.centre_ccs for f in exposure_fields(op, self.library)]
        except Exception:  # noqa: BLE001
            return []

    def _new_exposure(self) -> Exposure:
        return Exposure()  # (the schedule tab puts it on the selected chip)

    def _new_chip(self, fset, origin=None):
        """A new chip in Field setting *fset*: its origin at the stage position (0, 0 when not known), its
        focus not set (WD 0): a run is refused until it is."""
        pos = origin if origin is not None else (self.hw.stage_position() or (0.0, 0.0))
        c = self.schedule.add_chip(origin=(float(pos[0]), float(pos[1])), fs=fset)
        self.log(f"added {c.name} at ({c.origin[0]:.2f}, {c.origin[1]:.2f}) µm")
        return c

    def add_chip(self, origin=None) -> str:
        """A new chip in the selected Field setting (its origin at *origin*, else at the stage)."""
        c = self._new_chip(self._selected_field(), origin)
        self.tab_schedule._edited(c)
        return c.name

    def _schedule_edited(self):
        self.modified = True
        self._title()
        self._replan_soon()

    def _selection_changed(self, i: int) -> None:
        """Another step selected: only its fields highlighted (nothing planned again); a schedule not
        planned yet is planned."""
        if not self.plans:
            self._replan_soon()
            return
        self.view.set_selected(i if i >= 0 else None)
        self._update_status()

    def _replan_soon(self):
        self._replan_timer.start()

    # ---------------------------------------------------------------- large GDS files: read in the background
    def _unread_gds(self) -> list:
        """The large GDS files of the schedule's Exposures not read yet (:data:`BACKGROUND_GDS_BYTES`)."""
        out = []
        for op in self.schedule.operations:
            path = getattr(op, "path", "") if isinstance(op, Exposure) else ""
            if not path or path in out or self.library.is_loaded(path):
                continue
            try:
                if os.path.getsize(path) >= BACKGROUND_GDS_BYTES:
                    out.append(path)
            except OSError:
                continue  # not there: the plan says so
        return out

    @property
    def loading(self) -> bool:
        """GDS files are being read in the background (the plan follows)."""
        return self._loading is not None

    def _replan_live(self) -> None:
        """Plan again – once the large GDS files are read, in the background (the window stays live;
        the plan follows when they are in)."""
        paths = self._unread_gds()
        if not paths:
            self.replan()
            return
        if self._loading is not None and set(paths) <= set(self._loading[1]):
            return  # on its way: planned when read
        token = object()
        self._loading = (token, paths)
        ops = [op for op in self.schedule.operations if isinstance(op, Exposure) and op.path in paths]
        size = sum(os.path.getsize(q) for q in paths) / 1e6
        names = ", ".join(os.path.basename(q) for q in paths)
        self.log(f"reading {names} ({size:.0f} MB) in the background …")
        self.statusBar().showMessage(f"Reading {names} …")
        lib = self.library
        t0 = time.perf_counter()

        def job():
            err = None
            try:
                for q in paths:
                    lib.library(q)
                for op in ops:  # the fields of each (their extents: the cells flattened, kept)
                    try:
                        exposure_fields(op, lib)
                    except Exception:  # noqa: BLE001 - the plan says what is wrong
                        pass
            except Exception as e:  # noqa: BLE001
                err = e
            self.sig.loaded.emit((token, time.perf_counter() - t0, names), err)

        threading.Thread(target=job, name="litho-gds-read", daemon=True).start()

    def _gds_loaded(self, info, err) -> None:
        token, dt, names = info
        if self._loading is None or self._loading[0] is not token:
            return  # a later read took over
        self._loading = None
        self.statusBar().clearMessage()
        if err is not None:
            self.log(f"reading {names} failed: {type(err).__name__}: {err}")
        else:
            self.log(f"{names} read in {dt:.1f} s")
        self._replan_live()

    def replan(self):
        self.plans = self._plan()
        self.tab_schedule.set_plans(self.plans)
        self.tab_schedule.editor._stored_text()  # a beam calibration stored since
        sel = self.tab_schedule.selected()
        self.view.set_schedule(self.schedule, self.library, self.plans, self.axes, sel if sel >= 0 else None,
                               self.chips)
        self._update_status()
        return self.plans

    def clear_measured_current(self) -> None:
        """Clear Measured Current: forget the beam current and map measured last (the saved maps stay)."""
        if self.measured_pa is None and self.measured_map is None:
            return
        self.measured_pa = self.measured_map = None
        self.tab_schedule.b_clear_current.setEnabled(False)
        self.log("measured beam current cleared: the Exposures are planned with the typed reference current")
        self.replan()

    def _output_rate(self):
        """The DAQ's output rate the exposure streams at (None: not known: the compiler's default)."""
        try:
            return self.hw.output_rate()
        except Exception:  # noqa: BLE001
            return None

    def _plan(self, start: int = 0) -> list:
        try:
            presets = self.hw.preset_names()
        except Exception:  # noqa: BLE001
            presets = None
        return plan(self.schedule, self._field_at_1x(), self.axes, presets, self.library, self.chips,
                    calibrations=self.settings.fieldcals,
                    preset=getattr(self.hw, "last_preset", None), positions=self.settings.positions(),
                    beamcals=self.settings.beamcals, start=start, field_sizes=self.settings.field_sizes,
                    measured_pa=self.measured_pa, rate=self._output_rate(),
                    current_maps=self.settings.current_maps)

    def warnings(self) -> list:
        return [(p.index, w) for p in (self.plans or self.replan()) for w in p.warnings]

    def validate(self, start: int = 0):
        self.replan()
        ws = self.warnings()
        if self._skips_steps(start):
            ws = [(p.index, w) for p in self._plan(start) if p.index >= start for w in p.warnings]
        if not ws:
            self.log(f"validate: {len(self.schedule)} steps, no warnings")
        for i, w in ws:
            self.log(f"validate: step {i + 1}: {w}")
        return ws

    def _hub_changed(self, settings) -> None:
        if settings is self.settings:
            self._positions_changed()

    def _positions_changed(self):
        # (the Stage center: the sample stage's circle marks it – as a point it would stretch Zoom to all)
        self.view.set_stage_positions([p for p in self.settings.stage_positions if p.role != "centre"])
        if hasattr(self, "a_show_stage"):
            self.update_sample_stage()  # drawn around the Stage center
        self._replan_soon()

    def set_schedule(self, schedule: Schedule, modified: bool = False):
        self.schedule = schedule
        if hasattr(self, "view"):
            self.view.clear_written()  # another schedule: nothing of it written
            self.view.clear_outside()
        self.chips = {k: v for k, v in self.chips.items() if schedule.chip(k) is not None}
        self.modified = modified
        self.view._fitted = False
        self.tab_schedule.set_schedule(schedule)
        self._title()
        self._replan_live()

    # ================================================================ files
    def _confirm_discard(self) -> bool:
        if not self.modified or not self.ask_on_close:
            return True
        r = QtWidgets.QMessageBox.question(self, "Lithography", "Discard the unsaved changes of the schedule?")
        return r == QtWidgets.QMessageBox.Yes

    def _dir(self) -> str:
        return self.settings.last_dir or documents_dir()

    def _remember_dir(self, path: str):
        self.settings.last_dir = os.path.dirname(os.path.abspath(path))
        self._save_settings()

    def new_schedule(self):
        if self._running() or not self._confirm_discard():
            return
        self.set_schedule(Schedule([FieldSetting.new()]))

    def open_dialog(self):
        if self._running() or not self._confirm_discard():
            return
        p, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Open schedule", self._dir(), SCHEDULE_FILTER)
        if p:
            self.open_schedule(p)

    def open_schedule(self, path: str) -> bool:
        try:
            s = Schedule.load(path)
        except (OSError, ScheduleError) as e:
            self.log(f"ERROR opening {path}: {e}")
            if self.ask_on_close:
                QtWidgets.QMessageBox.warning(self, "Lithography", f"Cannot open {path}:\n{e}")
            return False
        self.library.clear()
        self.chips = {}
        self.set_schedule(s)
        self._remember_dir(path)
        self.log(f"opened {path} ({len(s)} steps, {len(s.chips)} chip(s))")
        return True

    def save(self) -> bool:
        if not self.schedule.path:
            return self.save_as()
        return self.save_to(self.schedule.path)

    def save_as(self) -> bool:
        p, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Save schedule", os.path.join(self._dir(), (self.schedule.name or "schedule") + ".ebls.json"),
            SCHEDULE_FILTER)
        return self.save_to(p) if p else False

    def save_to(self, path: str) -> bool:
        try:
            self.schedule.save(path)
        except (OSError, ScheduleError) as e:
            self.log(f"ERROR saving {path}: {e}")
            return False
        self.modified = False
        self._title()
        self._remember_dir(path)
        self.log(f"saved {path}")
        return True

    def add_exposure_dialog(self):
        if self._running():
            return
        p, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Exposure of a GDS file", self._dir(), GDS_FILTER)
        if p:
            self.add_exposure_from_gds(p)

    def add_exposure_from_gds(self, path: str) -> Exposure | None:
        self.library.forget(path)  # always the file as it is on disk now
        try:
            self.library.top_cells(path)
        except Exception as e:  # noqa: BLE001
            self.log(f"ERROR reading {path}: {e}")
            return None
        op = self._new_exposure()
        op.path = os.path.abspath(path)
        op.label = os.path.basename(path)
        self.tab_schedule.add_op(op)
        self._remember_dir(path)
        self.replan()
        p = self._plan_of(op)
        self.log(f"Exposure of {os.path.basename(path)} on {op.chip}: {len(p.fields) if p else 0} field(s)")
        return op

    def pattern_for_selected(self):
        i = self.tab_schedule.selected()
        if i < 0 or not isinstance(self.schedule[i], Exposure):
            return
        p, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Pattern GDS", self._dir(), GDS_FILTER)
        if p:
            self.set_pattern_file(i, p)

    def set_pattern_file(self, i: int, path: str) -> None:
        """Exposure *i* patterns from GDS *path* – read again from disk, also when it is the same file."""
        self.library.forget(path)
        try:
            self.library.top_cells(path)
        except Exception as e:  # noqa: BLE001
            self.log(f"ERROR reading {path}: {e}")
            return
        op = self.schedule[i]
        op.path = os.path.abspath(path)
        op.top = ""
        self._remember_dir(path)
        self.tab_schedule.refresh(select=i)
        self._schedule_edited()

    def _dose_text(self, op) -> str:
        """The Exposure's doses per layer (from the GDS datatypes)."""
        from ..gds import dose_text

        try:
            return dose_text(self.library.dose_summary(op.path, op.layers))
        except Exception as e:  # noqa: BLE001
            return f"{type(e).__name__}: {e}"

    def reload_pattern_for_selected(self):
        i = self.tab_schedule.selected()
        if i >= 0 and isinstance(self.schedule[i], Exposure):
            self.reload_pattern_file(i)

    def reload_pattern_file(self, i: int) -> bool:
        """Read Exposure *i*'s GDS file again from disk (every Exposure of that file sees the new
        contents); the top cell is kept while the file still has it."""
        op = self.schedule[i]
        if not op.path:
            return False
        self.library.forget(op.path)
        try:
            tops = self.library.top_cells(op.path)
        except Exception as e:  # noqa: BLE001
            self.log(f"ERROR reloading {op.path}: {e}")
            return False
        if op.top and op.top not in tops:
            self.log(f"reload: top cell {op.top!r} is no longer in {os.path.basename(op.path)} – "
                     "the only top-level cell is used")
            op.top = ""
        self.tab_schedule.refresh(select=i)
        self.modified = True
        self._title()
        self.replan()
        p = self._plan_of(op)
        self.log(f"reloaded {os.path.basename(op.path)}: {len(p.fields) if p else 0} field(s)")
        return True

    # ================================================================ chips / view
    def _chip_fields_scs(self, name: str) -> list:
        """(exposure, field centre SCS (nominal), half field) of every field on chip *name*."""
        plans = self.plans or self.replan()
        out = []
        for i, op in enumerate(self.schedule.operations):
            if isinstance(op, Exposure) and op.chip == name and i < len(plans):
                for fp in plans[i].fields:
                    out.append((op, fp.target, plans[i].field_um / 2.0))
        return out

    def anchors(self, name: str) -> dict:
        """Reference points for Move pattern (stage µm, through the chip's present map; None where none)."""
        chip = self.schedule.chip(name)
        if chip is None:
            return {}
        g = self.chips.get(name) or chip.nominal(self.axes)
        o = tuple(float(v) for v in g.to_scs(np.zeros(2)))
        flds = self._chip_fields_scs(name)
        first = tuple(flds[0][1]) if flds else None
        box = None
        if flds:
            xs = [f[1][0] for f in flds]
            ys = [f[1][1] for f in flds]
            h = max(f[2] for f in flds)
            box = ((min(xs) - h + max(xs) + h) / 2.0, (min(ys) - h + max(ys) + h) / 2.0)
        return {"origin": ("Chip origin (CCS 0, 0)", o),
                "first": ("First field centre", first),
                "bbox": ("Pattern centre", box),
                "marker": ("Selected marker", self._chip_markers(name))}

    def _chip_markers(self, name: str) -> list:
        """The Global and Local markers of the chip's Exposures (with alignment on), once each:
        ``(label, (x, y))`` stage µm through the chip's present map."""
        chip = self.schedule.chip(name)
        if chip is None:
            return []
        g = self.chips.get(name) or chip.nominal(self.axes)
        out, seen = [], set()
        for i, op in enumerate(self.schedule.operations):
            if not isinstance(op, Exposure) or op.chip != name:
                continue
            for kind, pts, on in (("Global", op.global_markers, op.global_align),
                                  ("Local", op.local_markers, op.local_align)):
                for j, m in enumerate(pts if on else []):
                    key = (round(float(m[0]), 4), round(float(m[1]), 4))
                    if key in seen:
                        continue
                    seen.add(key)
                    scs = g.to_scs(np.asarray(m, float))
                    out.append((f"Step {i + 1} {kind} {j + 1} (CCS {m[0]:.1f}, {m[1]:.1f})",
                                (float(scs[0]), float(scs[1]))))
        return out

    def move_chip_dialog(self, name: str | None = None, click=None, picked=None, state: dict | None = None) -> bool:
        """Move pattern…: True when the chip moved.  *Select on screen* closes the dialog, picks the
        reference point on the plot (:meth:`pick_move_point`) and opens it again (*picked*, *state*)."""
        if self._running():
            return False
        name = name or self._selected_chip()
        if not name or self.schedule.chip(name) is None:
            self.log("no chip to move (Chips tab)")
            return False
        d = MoveFieldsDialog(self.anchors(name), self.hw.stage_position(), click, self, picked=picked, state=state)
        d.setWindowTitle(f"Move pattern – chip {name}")
        self._move_dialog = d
        r = d.exec()
        if r == MoveFieldsDialog.PICK:
            self.pick_move_point(name, click, picked, d.state())
            return False
        if r != QtWidgets.QDialog.Accepted or d.value() is None:
            return False
        self.move_chip(name, *d.value())
        return True

    def pick_move_point(self, name: str, click=None, picked=None, state: dict | None = None) -> bool:
        """Move pattern's *Select on screen*: a click on the stage plot snaps to the nearest corner or
        centre of a polygon of the chip's Exposures (every layer; Shift-click: the point itself); then
        the dialog again with it.  Esc: the dialog again as it was."""
        chip = self.schedule.chip(name)
        if chip is None:
            return False
        g = self.chips.get(name) or chip.nominal(self.axes)
        pts, kinds = [], []
        for op in self.schedule.exposures:
            if op.chip == name:
                c, k = snap_targets(op, self.library)
                if len(c):
                    pts.append(g.to_scs(c))
                    kinds.extend(k)
        scs = np.vstack(pts) if pts else np.zeros((0, 2))
        if self._picking is not None:
            self.stop_pick()
        self._picking = {"kind": "move", "chip": name, "click": click, "picked": picked, "state": state or {}}
        # the targets are stage µm already: "CCS" here is the stage position itself
        self.view.start_pick(scs, scs, kinds, lambda p: np.asarray(p, float),
                             f"Move pattern – chip {name}: click the reference point (a polygon corner or centre)")
        if not len(scs):
            self.log("Move pattern: the chip's Exposures have no GDS polygons to snap to – Shift-click a point")
        return True

    def _move_point_picked(self, x: float, y: float, cancelled: bool = False) -> None:
        p = self._picking
        self._picking = None
        self.view.stop_pick()
        picked = p["picked"] if cancelled else (float(x), float(y))
        if not cancelled:
            self.log(f"Move pattern: reference point ({x:.3f}, {y:.3f}) µm")
        QtCore.QTimer.singleShot(0, lambda: self.move_chip_dialog(p["chip"], p["click"], picked, p["state"]))

    # ---------------------------------------------------------------- move stage
    def stage_targets(self, click=None) -> tuple:
        """Targets for Move stage…: (click, {chip: markers}, positions), each ``(label, (x, y))`` stage
        µm (the stage moves in X / Y only: Z and the focus stay)."""
        click_t = None
        if click is not None:
            cx, cy = float(click[0]), float(click[1])
            label = "Clicked position"
            for chip in self.schedule.chips:  # on a chip: in a field of its Exposures
                fields = self._chip_fields_scs(chip.name)
                if any(abs(cx - c[0]) <= half and abs(cy - c[1]) <= half for _, c, half in fields):
                    label = f"Clicked position (chip {chip.name})"
                    break
            click_t = (label, (cx, cy))
        markers = {chip.name: self._chip_markers(chip.name) for chip in self.schedule.chips}
        positions = [(p.name, (p.x, p.y)) for p in self.settings.stage_positions]
        return click_t, markers, positions

    def move_stage_dialog(self, click=None, exec_: bool = True):
        """Move stage…: to the clicked position (*click*: the plot's context menu), to or by typed chip or
        stage coordinates, to a marker of a chip or a stage position – X / Y only (Z and the focus stay)."""
        if self._running():
            return None
        c, markers, positions = self.stage_targets(click)
        d = MoveStageDialog(c, markers, positions, chip=self._selected_chip(), parent=self,
                            maps={n: self._chip_map(n) for n in markers}, stage=self.hw.stage_position,
                            axes=self.axes)
        self._move_stage_dialog = d
        if not exec_:
            return d
        if d.exec() == QtWidgets.QDialog.Accepted and d.value() is not None:
            self.goto_stage(*d.value())
        return d

    def move_chip(self, name: str, dx: float, dy: float) -> None:
        self.schedule.shift_chip(name, dx, dy)
        g = self.chips.get(name)
        if g is not None:  # a measured map moves along
            g.offset = g.offset + np.array([dx, dy], float)
        self.log(f"moved chip {name} by ({dx:+.3f}, {dy:+.3f}) µm")
        self.tab_schedule.refresh()
        self.modified = True
        self._title()
        self.replan()

    def pick_height_point(self, name: str) -> bool:
        """Click & Select (a chip's height map): a click on the plot is a map point (snapped to a field
        centre of the chip's Exposures; anywhere else: the point itself), at the WD in focus now."""
        if self._running() or self.schedule.chip(name) is None:
            return False
        g = self._chip_map(name)
        ccs = np.array([c for op in self.schedule.exposures if op.chip == name for c in self._field_centres(op)],
                       float).reshape(-1, 2)
        scs = g.to_scs(ccs) if len(ccs) else np.zeros((0, 2))
        if self._picking is not None:
            self.stop_pick()
        self._picking = {"kind": "height", "chip": name}
        self.view.start_pick(scs, ccs, ["centre"] * len(ccs), lambda p: g.to_ccs(np.asarray(p, float)),
                             f"Height map of {name}: click a position (a field centre snaps)", free=True)
        return True

    # ---------------------------------------------------------------- marker picking
    def pick_markers(self, kind: str, index: int = -1) -> bool:
        """Pick markers of the selected Exposure on the plot: *kind* "global" (marker *index*),
        "global_all" (1 … n in turn), "local" (each click adds one; Esc: done) or "local_replace" (Local
        marker *index* moved to the click).  A click snaps to the
        nearest corner or centre of any polygon of its GDS (every layer); Shift-click takes the point."""
        if self._running():
            return False
        i = self.tab_schedule.selected()
        op = self.schedule[i] if 0 <= i < len(self.schedule) else None
        if not isinstance(op, Exposure) or self.schedule.chip(op.chip) is None:
            self.log("pick markers: select an Exposure on a chip first")
            return False
        chip = self.schedule.chip(op.chip)
        g = self.chips.get(chip.name) or chip.nominal(self.axes)
        ccs, kinds = snap_targets(op, self.library)
        scs = g.to_scs(ccs) if len(ccs) else np.zeros((0, 2))
        n = len(op.global_markers)
        self._picking = {"op": op, "kind": kind, "k": 0 if kind == "global_all" else int(index), "n": n, "added": 0}
        self.view.start_pick(scs, ccs, kinds, lambda p: g.to_ccs(np.asarray(p, float)), self._pick_text())
        if not len(ccs):
            self.log("pick markers: the Exposure has no GDS polygons to snap to – Shift-click a point")
        return True

    def _pick_text(self) -> str:
        p = self._picking
        if p["kind"] == "local":
            return f"Local markers: click a polygon corner or centre to add one ({p['added']} added)"
        if p["kind"] == "local_replace":
            return f"Local marker {p['k'] + 1}: click its new position (a polygon corner or centre)"
        return f"Global marker {p['k'] + 1} of {p['n']}: click a polygon corner or centre"

    def _marker_picked(self, x: float, y: float) -> None:
        p = self._picking
        if p is None:
            return
        if p["kind"] == "move":
            self._move_point_picked(x, y)
            return
        if p["kind"] == "height":
            self.stop_pick()
            ce = self.tab_schedule.chip_editor
            if ce.chip is not None and ce.chip.name == p["chip"]:
                ce.add_point((x, y))
                self.log(f"{p['chip']}: height map point at CCS ({x:.2f}, {y:.2f}) µm")
            return
        op = p["op"]
        pt = (round(float(x), 6), round(float(y), 6))
        if p["kind"] == "local":
            op.local_markers = list(op.local_markers) + [pt]
            p["added"] += 1
            self.log(f"Local marker {len(op.local_markers)} at CCS ({pt[0]:.3f}, {pt[1]:.3f}) µm")
        elif p["kind"] == "local_replace":
            mk = list(op.local_markers)
            if 0 <= p["k"] < len(mk):
                mk[p["k"]] = pt
                op.local_markers = mk
                self.log(f"Local marker {p['k'] + 1} moved to CCS ({pt[0]:.3f}, {pt[1]:.3f}) µm")
        else:
            mk = list(op.global_markers)
            mk[p["k"]] = pt
            op.global_markers = mk
            self.log(f"Global marker {p['k'] + 1} at CCS ({pt[0]:.3f}, {pt[1]:.3f}) µm")
            p["k"] += 1
        ed = self.tab_schedule.editor
        if ed.op is op:
            ed.set_op(op)  # the new values in the form
        self.tab_schedule.refresh(select=self.tab_schedule.selected())
        self._schedule_edited()
        if p["kind"] in ("global", "local_replace") or (p["kind"] == "global_all" and p["k"] >= p["n"]):
            self.stop_pick()
        else:
            self.view.set_pick_text(self._pick_text())

    def _pick_cancelled(self) -> None:
        """Esc / right click in pick mode: Move pattern's pick goes back to its dialog."""
        if self._picking is not None and self._picking["kind"] == "move":
            self._move_point_picked(0.0, 0.0, cancelled=True)
            return
        self.stop_pick()

    def stop_pick(self) -> None:
        if self._picking is not None and self._picking["kind"] == "local":
            self.log(f"Local markers: {self._picking['added']} added")
        self._picking = None
        self.view.stop_pick()

    def _context_menu(self, x: float, y: float, screen_pos):
        m = QtWidgets.QMenu(self)
        a = m.addAction("Move stage…")
        a.triggered.connect(lambda: self.move_stage_dialog(click=(x, y)))
        a.setEnabled(not self._running())
        a = m.addAction("Move pattern…")
        a.triggered.connect(lambda: self.move_chip_dialog(click=(x, y)))
        a.setEnabled(not self._running() and bool(self.schedule.chips))
        m.addSeparator()
        m.addAction("Zoom to all").triggered.connect(self.view.zoom_all)
        self._last_menu = m
        m.popup(screen_pos)

    def zoom_selected(self):
        i = self.tab_schedule.selected()
        plans = self.plans or self.replan()
        if 0 <= i < len(plans) and plans[i].fields:
            t = np.array([f.target for f in plans[i].fields], float)
            h = plans[i].field_um * 0.6
            self.view.getPlotItem().getViewBox().setRange(xRange=(t[:, 0].min() - h, t[:, 0].max() + h),
                                                          yRange=(t[:, 1].min() - h, t[:, 1].max() + h))

    def update_sample_stage(self) -> None:
        """Draw the chosen sample stage (none: nothing), centred at the stage position it is under the
        beam at – display only; Show Stage looks pressed while one is shown."""
        d = self.settings.sample_stages.get(self.settings.sample_stage)
        self.view.set_sample_stage(self.settings.stage_centre if d else None, d * 1000.0 if d else None)
        if hasattr(self, "a_show_stage"):
            self.a_show_stage.setChecked(bool(d))

    def _fill_stage_menu(self) -> None:
        """Show Stage's menu: No stage, the configured stages (the shown one checked), Sample stages…."""
        m = self.stage_menu
        m.clear()
        group = QtGui.QActionGroup(m)
        for name, text in [("", "No stage")] + [(n, f"{n}  (⌀ {d:g} mm)")
                                                 for n, d in self.settings.sample_stages.items()]:
            a = m.addAction(text)
            a.setCheckable(True)
            a.setChecked(name == self.settings.sample_stage)
            a.setData(name)
            group.addAction(a)
            a.triggered.connect(lambda _=False, n=name: self.set_sample_stage(n))
        m.addSeparator()
        m.addAction("Sample stages…").triggered.connect(lambda: self.sample_stages_dialog())

    def sample_stages_dialog(self, exec_: bool = True):
        """Stage → Sample stages… (also in Show Stage's menu): the stages offered (name, diameter)."""
        from .dialogs import SampleStagesDialog

        d = SampleStagesDialog(self.settings.sample_stages, self, centre_um=self.settings.stage_centre)
        if not exec_:
            return d
        if d.exec() == QtWidgets.QDialog.Accepted:
            self.set_sample_stages(d.value())
        return d

    def set_sample_stages(self, stages: dict) -> None:
        """The configured stages (the chosen one, if deleted: none)."""
        self.settings.sample_stages = {str(k): float(v) for k, v in stages.items()}
        if self.settings.sample_stage not in self.settings.sample_stages:
            self.settings.sample_stage = ""
        self._save_settings_quietly()
        self.log("sample stages: " + (", ".join(f"{n} (⌀ {d:g} mm)" for n, d in self.settings.sample_stages.items())
                                      or "none"))
        self.update_sample_stage()

    def set_sample_stage(self, name: str) -> None:
        """The stage Show Stage outlines ("": none) – as its menu does."""
        name = name if name in self.settings.sample_stages else ""
        if name != self.settings.sample_stage:
            self.settings.sample_stage = name
            self._save_settings_quietly()
            self.log(f"sample stage: {name or 'none'}")
        self.update_sample_stage()

    def _save_settings_quietly(self) -> None:
        try:
            self.settings.save()
        except OSError as e:
            self.log(f"settings not saved: {e}")

    def _orient(self):
        self.view.set_orientation(self.axes, self.a_as_sem.isChecked())

    def goto_selected_field(self):
        i = self.tab_schedule.selected()
        plans = self.plans or self.replan()
        if 0 <= i < len(plans) and plans[i].target is not None:
            wd = plans[i].fields[0].wd
            self.goto_stage(*plans[i].target, self.z_cal() if wd is not None else None, wd)

    def _write_progress(self, f: float) -> None:
        """The write progress of the field being written: its polygons filled in the writing order (the
        status bar's progress: at its next refresh)."""
        self._write_frac = float(f)
        if self._writing is not None and f > 0:
            self.view.set_written(*self._writing, float(f))

    def _set_run_lock(self, mode: str) -> None:
        if mode and not self._running_ui:
            mode = ""  # a prompt outside a run (e.g. Run calibration steps ended)
        if mode != self.run_lock:
            self.run_lock = mode
            self.runLock.emit(mode)

    def _set_running_ui(self, on: bool):
        self._running_ui = on
        self._set_run_lock("run" if on else "")
        if on and self.view.sim_layer is not None:
            self.view.simulator.stop()  # a real run: the simulation ends, the plot is live again
            self.view.simulator.clear()
        if on:
            from ..parallel import warm

            warm()  # the compile's worker processes started now, not at the first large field
        if on and self._picking is not None:
            self.stop_pick()
        self.tab_schedule.set_running(on)
        for a in [self.a_new, self.a_open, self.a_reset, self.a_run, self.a_run_from, self.a_run_cal,
                  self.a_forget_cal, self.a_forget_beam, self.a_sizes] + self.field_actions:
            a.setEnabled(not on)
        self.a_pause.setEnabled(on)
        self.a_abort.setEnabled(on)
        if self._open_sizes() is not None:
            self._open_sizes().set_running(on)

    # ================================================================ alignment
    def edit_axes(self):
        d = StageAxesDialog(self.axes, self, self.settings.stage_tolerance_um)
        if d.exec() == QtWidgets.QDialog.Accepted:
            self.settings.stage_tolerance_um = d.tolerance()
            self._save_settings()

    def exchange_position_dialog(self, exec_: bool = True):
        """Exchange position…: where the Stage group's Exchange Position button goes."""
        from .dialogs import ExchangePositionDialog

        st = getattr(self.hw, "stage", None)  # (an array on the simulated hardware)
        d = ExchangePositionDialog(self.settings.exchange_position, getattr(st, "positions", None), self)
        self._exchange_dialog = d
        d.accepted.connect(lambda: self._set_exchange_position(d.value()))
        if exec_:
            d.exec()
        return d

    def _set_exchange_position(self, position: dict) -> None:
        self.settings.set_exchange_position(position)
        self._save_settings()
        PositionsHub.instance().changed.emit(self.settings)  # (the button's tooltip)

    def _keep_cup_current(self, pa: float) -> None:
        """The beam current just read in the Faraday cup: kept in litho.json (the Beam monitor's "Last
        measured at Faraday cup")."""
        self.settings.set_cup_current(pa)
        self._save_settings()

    def _save_settings(self):
        try:
            self.settings.save()
        except OSError as e:
            self.log(f"litho settings not saved: {e}")

    def reset_chip(self, name: str):
        if self._running():
            return
        if self.chips.pop(name, None) is not None:
            self.log(f"chip {name}: alignment reset (nominal origin)")
        self._replan_soon()

    def reset_all_chips(self):
        if self._running():
            return
        self.chips = {}
        self.last_map = None
        self.log("alignment of all chips reset (nominal origins)")
        self._replan_soon()

    # ================================================================ field calibration
    def forget_calibration(self):
        if self._running():
            return
        name = self._field_size()
        if name and self.settings.fieldcals.pop(name, None) is not None:
            self._save_settings()
            self.log(f"field calibration of field size {name} forgotten (nominal stage ↔ beam rotation)")
            self._sizes_stored()
        self._update_status()
        self._replan_soon()

    def field_sizes_dialog(self, show: bool = True):
        """Calibration → Field sizes…: edit the list, see and measure each one's calibrations.  Not modal: it stays
        open while a calibration started in it runs (*show* False: made, not shown)."""
        d = self._open_sizes()
        if d is not None and show:
            d.show()
            d.raise_()
            d.activateWindow()
            return d
        if self._running():
            return None
        st = self.settings
        d = FieldSizesDialog(st.field_sizes, self._field_at_1x(), self, fieldcals=st.fieldcals,
                             beamcals=st.beamcals, axes=self.axes, current_maps=st.current_maps,
                             positions=st.positions, select=self._field_size())
        self._sizes_dialog = d
        d.accepted.connect(lambda: self._store_sizes(d))
        d.finished.connect(lambda _: self._sizes_closed(d))
        d.configSaved.connect(self._store_config)
        d.calibrateRequested.connect(lambda kind, row: self._calibrate_row(d, kind, row))
        if show:
            d.show()
        return d

    def _open_sizes(self):
        """The Field sizes dialog while it exists (None: none)."""
        d = self._sizes_dialog
        return d if d is not None and shiboken6.isValid(d) else None

    def _sizes_closed(self, d) -> None:
        if self._sizes_dialog is d:
            self._sizes_dialog = None
        d.deleteLater()

    def _sizes_stored(self) -> None:
        """A calibration or a map was stored or forgotten: the open Field sizes dialog shows it."""
        d = self._open_sizes()
        if d is not None:
            d.set_stored(self.settings.fieldcals, self.settings.beamcals, self.settings.current_maps)

    def _store_sizes(self, d) -> None:
        maps, sizes, cals = d.current_maps(), d.value(), d.calibrations()
        self.settings.current_maps = maps
        self.set_field_sizes(sizes, cals)

    def _store_config(self, name: str, kind: str, cfg) -> None:
        """Save in Beam calibration setting… or Field calibration setting…: kept with field size *name*."""
        fs = self.settings.find_field_size(name)
        if fs is None:
            return
        setattr(fs, "beamcal_config" if kind == "beam" else "fieldcal_config", cfg)
        self._save_settings()
        self.log(f"{kind} calibration setting of field size {name} saved")

    def _calibrate_row(self, d, kind: str, row: int) -> bool:
        """Field sizes…: its table stored, then the field size of *row* calibrated."""
        if self._running():
            return False
        name = d.table.item(row, 0).text().strip()
        try:
            self._store_sizes(d)
        except ValueError as e:  # (the buttons are off then)
            self._notice("Field sizes", str(e), QtWidgets.QMessageBox.Warning)
            return False
        d.reload(self.settings.field_sizes, self.settings.fieldcals, self.settings.beamcals, self.settings.current_maps)
        return self.run_beam_calibration(name) if kind == "beam" else self.run_field_calibration(name)

    def set_field_sizes(self, sizes, calibrations: tuple | None = None) -> None:
        """The field sizes (and, from Field sizes…, *calibrations*: ({name: field calibration},
        [beam calibration]) to store)."""
        self.settings.set_field_sizes(sizes)
        if calibrations is not None:
            fcs, bcs = calibrations
            changed = (set(fcs) != set(self.settings.fieldcals) or any(fcs[k] is not self.settings.fieldcals[k] for k in fcs)
                       or len(bcs) != len(self.settings.beamcals)
                       or any(a is not b for a, b in zip(bcs, self.settings.beamcals)))
            self.settings.fieldcals, self.settings.beamcals = dict(fcs), list(bcs)
            if changed:
                self.log("calibrations (Field sizes…): " + "; ".join(
                    f"{s.name}: field " + ("NaN" if s.name not in fcs else f"{fcs[s.name].rotation_mrad(self.axes):+.3f} mrad")
                    for s in sizes))
        self._save_settings()
        self.log("field sizes: " + "; ".join(s.describe() for s in sizes))
        self._update_status()
        PositionsHub.instance().changed.emit(self.settings)
        self.tab_schedule.refresh(select=self.tab_schedule.selected())
        self._replan_soon()

    def run_field_calibration(self, name: str | None = None) -> bool:
        """Measure the field calibration of field size *name* (None: the selected Field setting's) as a schedule's
        Field calibration step does, at the field size's nominal WD."""
        return self._run_calibration("field", name)

    def run_beam_calibration(self, name: str | None = None) -> bool:
        """Measure the beam calibration of field size *name* (None: the selected Field setting's) as a schedule's
        Beam calibration step does, at the field size's nominal WD."""
        return self._run_calibration("beam", name)

    def _run_calibration(self, kind: str, name: str | None) -> bool:
        if self._running():
            return False
        name = name or self._field_size()
        fs = self.settings.find_field_size(name)
        if fs is None:
            self.log(f"{kind} calibration: the Field setting has no field size")
            return False
        s = Schedule.from_ops([ColumnSetting(field_size=name)])
        s.settings = replace(self.schedule.settings)  # (the images' lag, the largest Z move)
        self.bridge.cancelled.clear()
        self._cal_in_schedule = False
        # (its steps are not the schedule's: not shown in the tree)
        self.runner = ScheduleRunner(s, self.hw, self.axes, self.library,
                                     on_event=lambda k, data: None if k == "step" else self.sig.event.emit(k, data),
                                     positions=self.settings.positions(),
                                     stage_tolerance_um=self.settings.stage_tolerance_um,
                                     review=self._review_calibration, beamcals=self.settings.beamcals,
                                     review_beam=self._review_beamcal, field_sizes=self.settings.field_sizes,
                                     delay_cal=self.settings.beam_delay_measured, grid_focus=self.settings.grid_focus,
                                     position_focus=self.settings.position_focus)
        if kind == "beam":
            job, args = self.runner.run_beam_calibration, ()
        else:
            job, args = self.runner.run_field_calibration, (fs.fieldcal_config,)
        self._run_msg = None
        self._set_running_ui(True)
        self._set_run_text(f"{kind} calibration")
        self.log(f"{kind} calibration of field size {name}")
        self._thread = threading.Thread(target=job, args=args, name=f"litho-{kind}cal", daemon=True)
        self._thread.start()
        return True

    # ================================================================ beam delay
    def beam_delay_dialog(self) -> BeamDelayWindow:
        """Calibration → Beam delay…: the stored calibration, and its measurement on the pattern under the beam."""
        w = self.beamdelay_window
        if w is None:
            w = self.beamdelay_window = BeamDelayWindow(self)
            w.measureRequested.connect(self.measure_beam_delay)
            w.abortRequested.connect(self.abort)
            w.saveRequested.connect(self._save_beam_delay)
            w.measured.connect(self._beam_delay_done)
        if not w.isVisible():
            w.set_stored(self.settings.beam_delay_measured)
        w.show()
        w.raise_()
        return w

    def measure_beam_delay(self, config=None) -> bool:
        """Measure it (on its own thread), the SEM at Slow scan 2: the stage and the magnification stay."""
        if self._running():
            self.log("beam delay: wait until the run has finished")
            return False
        w = self.beam_delay_dialog()
        self.bridge.cancelled.clear()
        stop = self._delay_abort = threading.Event()

        def job():
            try:
                res = self.hw.measure_beam_delay(config, w.progress.emit, stop)
            except Exception as e:  # noqa: BLE001 - shown in the window
                res = e
            w.measured.emit(res)

        self._set_running_ui(True)
        w.set_measuring(True)
        self._set_run_text("measuring the beam delay")
        self._thread = threading.Thread(target=job, name="litho-beamdelay", daemon=True)
        self._thread.start()
        return True

    def _beam_delay_done(self, res) -> None:
        self._delay_abort = None
        if self._thread is not None:
            self._thread.join(5.0)  # (it has only this left to do)
        self._set_running_ui(False)
        self._run_msg = None
        self.l_run.setText("idle")
        self._update_status()
        if isinstance(res, Exception):
            self.log(f"beam delay not measured: {res}")
        else:
            self.log(f"beam delay measured: X {res.x_us:.2f}, Y {res.y_us:.2f} µs (detector {res.detector_us:.2f} µs)")

    def _save_beam_delay(self, measured: dict) -> None:
        self.settings.beam_delay_measured = measured
        self._save_settings()
        self.log(f"beam delay calibration saved: beam {beam_delay_us(measured):.2f} µs, images "
                 f"{image_lag_us(measured):.2f} µs")

    # ================================================================ beam calibration
    def forget_beamcal(self):
        if self._running():
            return
        cond = self.condition()
        if cond.field_size is None:
            fs = field_size_of(self._field_size(), self.settings.field_sizes)
            cond = Condition(fs.magnification if fs else cond.magnification, None, None, fs.name if fs else None)
        if self.settings.forget_beamcal(cond):
            self._save_settings()
            self.log(f"beam calibration for {cond.describe()} forgotten")
            self._sizes_stored()
        self._update_status()
        self._replan_soon()

    def _make_runner(self) -> ScheduleRunner:
        return ScheduleRunner(self.schedule, self.hw, self.axes, self.library, self.chips,
                              on_event=lambda kind, data: self.sig.event.emit(kind, data),
                              calibrations=self.settings.fieldcals,
                              positions=self.settings.positions(),
                              stage_tolerance_um=self.settings.stage_tolerance_um,
                              review=self._review_calibration, beamcals=self.settings.beamcals,
                              review_beam=self._review_beamcal, field_sizes=self.settings.field_sizes,
                              measured_pa=self.measured_pa, measured_map=self.measured_map,
                              current_maps=self.settings.current_maps,
                              delay_cal=self.settings.beam_delay_measured, grid_focus=self.settings.grid_focus,
                              position_focus=self.settings.position_focus)

    # ---------------------------------------------------------------- calibration windows
    def _calwin(self) -> FieldCalWindow:
        if self.fieldcal_window is None:
            w = FieldCalWindow(self)
            w.decided.connect(self._cal_decided)
            w.abortRequested.connect(self.abort)
            self.fieldcal_window = w
        return self.fieldcal_window

    def _beamwin(self) -> BeamCalWindow:
        if self.beamcal_window is None:
            w = BeamCalWindow(self)
            w.decided.connect(self._beam_decided)
            w.abortRequested.connect(self.abort)
            self.beamcal_window = w
        return self.beamcal_window

    def _review_calibration(self, res) -> bool:
        """(runner thread) Show *res* in the calibration window and wait for Accept / Discard."""
        def show(fut):
            w = self._calwin()
            w.show_result(res, self.axes, ask=True)  # a refused one too: Use anyway overrides
            self._cal_future = fut

        return bool(self.bridge.call(show, on_cancel=self._cal_cancelled))

    def _review_beamcal(self, res) -> bool:
        def show(fut):
            w = self._beamwin()
            w.show_result(res, ask=True)  # a refused one too: Use anyway overrides
            self._beam_future = fut

        return bool(self.bridge.call(show, on_cancel=self._beam_cancelled))

    def _cal_decided(self, ok: bool):
        fut, self._cal_future = self._cal_future, None
        if fut is not None and not fut.done():
            fut.set_result(bool(ok))

    def _beam_decided(self, ok: bool):
        fut, self._beam_future = self._beam_future, None
        if fut is not None and not fut.done():
            fut.set_result(bool(ok))

    def _cal_cancelled(self):
        self._cal_future = None
        if self.fieldcal_window is not None:
            self.fieldcal_window.cancel()

    def _beam_cancelled(self):
        self._beam_future = None
        if self.beamcal_window is not None:
            self.beamcal_window.cancel()

    # ================================================================ stage
    def goto_stage(self, x: float, y: float, z=None, wd=None):
        """Move the stage to (x, y) and Z *z* (None: Z stays), then the focus to *wd* (None: stays)."""
        if self._running():
            return
        where = (f"({x:.2f}, {y:.2f}" + (f", Z {z:.2f}" if z is not None else "") + ") µm"
                 + (f", WD {wd:.4f} mm" if wd is not None else ""))
        self.log(f"stage → {where}")

        def job():
            try:
                if z is None:
                    self.hw.move_stage(x, y)
                else:
                    self.hw.move_stage(x, y, z)
                if wd is not None:
                    self.hw.set_working_distance(float(wd))
                self.sig.event.emit("log", {"text": f"stage at {where}"})
            except Exception as e:  # noqa: BLE001
                self.sig.event.emit("log", {"text": f"ERROR stage move: {type(e).__name__}: {e}"})
            finally:
                for t in self.hw.move_notes():
                    self.sig.event.emit("log", {"text": t})

        threading.Thread(target=job, name="litho-goto", daemon=True).start()

    # ================================================================ run
    def _running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    # ================================================================ Corrected View (the SEM window)
    def stage_to_beam_now(self) -> np.ndarray:
        """Stage → beam rotation of the selected field size (while a run: the one in force): its field
        calibration's (with the stage mirror), else the stage axes."""
        fc = self.settings.fieldcal(self._run_field_size())
        return stage_rotation(fc.stage_to_beam, self.axes) if fc is not None else self.axes.matrix

    def corrected_views(self) -> dict:
        """What the SEM window's Corrected View can show: ``{"options": [(key, label, 2×2)], "forced":
        key | None}`` – each a map of the beam field to the shown coordinates: ``"stage"`` (STS, the
        field rotation turned back; the stage mirror as on the stage plot) and ``"chip:<name>"`` per
        chip (CCS: the chip's map in force and the field rotation – markers look as in the GDS).  The
        schedule has no field size: none.  While a schedule runs the chip of the step running (or the next
        Exposure's) is forced."""
        if field_size_of(self._run_field_size(), self.settings.field_sizes) is None:
            return {"options": [], "forced": None}
        b = self.stage_to_beam_now()
        # the image is in XCS (the scan): its beam calibration L (bcs = L·xcs) first – the deflection's
        # own scale / shear, else a turned image looks sheared
        bc = self.beamcal()
        lin = np.asarray(bc.L, float) if bc is not None else np.eye(2)
        opts = [("stage", "Stage", np.linalg.inv(b @ self.axes.matrix) @ lin)]
        for c in self.schedule.chips:
            g = self.chips.get(c.name) or c.nominal(self.axes)
            opts.append((f"chip:{c.name}", c.name, np.linalg.inv(b @ g.linear) @ lin))
        forced = None
        if self._running():
            st = self.tab_schedule.states
            i = st.index("running") if "running" in st else 0
            ops = self.schedule.operations
            chip = next((o.chip for o in ops[i:] if isinstance(o, Exposure) and o.enabled and o.chip), "")                 or next((o.chip for o in ops if isinstance(o, Exposure) and o.enabled and o.chip), "")
            forced = f"chip:{chip}" if chip and self.schedule.chip(chip) is not None else "stage"
        return {"options": opts, "forced": forced, "stage_move": self._stage_move_map()}

    def _stage_move_map(self) -> np.ndarray:
        """M for Center with stage: a field shift d (XCS) is brought to the centre by the stage move
        M·d, M = inv(B)·L.  B and L are those of the magnification the column is at – the schedule's field size
        when it has it, else another field size that has, else the field calibration of the closest one.  The
        SEM's scan rotation now may differ from the field size's (the calibrated one): B is turned by the
        difference (:data:`~easyebl.litho.coords.SCAN_ROTATION_SIGN`)."""
        sizes = self.settings.field_sizes
        fs = field_size_of(self._run_field_size(), sizes)
        try:
            mag = self.hw.magnification()
        except Exception:  # noqa: BLE001
            mag = None
        cals = self.settings.fieldcals
        if mag and int(round(mag)) != fs.magnification:
            same = [s for s in sizes if s.magnification == int(round(mag))]
            known = [s for s in sizes if s.name in cals]
            if same:
                fs = next((s for s in same if s.name in cals), same[0])
            elif known:
                fs = min(known, key=lambda s: abs(math.log(s.magnification / float(mag))))
        fc = cals.get(fs.name)
        b = stage_rotation(fc.stage_to_beam, self.axes) if fc is not None else self.axes.matrix
        bc = self.beamcal(Condition(mag if mag else fs.magnification, None, None, fs.name))
        lin = np.asarray(bc.L, float) if bc is not None else np.eye(2)
        try:
            rot = self.hw.scan_rotation()
        except Exception:  # noqa: BLE001
            rot = None
        if rot is not None:
            a = math.radians(SCAN_ROTATION_SIGN * (float(rot) - fs.rotation_deg))
            b = np.array([[math.cos(a), -math.sin(a)], [math.sin(a), math.cos(a)]]) @ b
        return np.linalg.inv(b) @ lin

    def _skips_steps(self, start: int) -> bool:
        """A run from *start* skips its Field setting's steps (it starts at an Exposure)."""
        f = self.schedule.field_of(start)
        return f is not None and start != self.schedule.field_start(f)

    def _run_field_size(self) -> str:
        """The field size of the Field setting being run (no run: the selected one's)."""
        r = self.runner
        return r.fs_name if r is not None and self._running() and r.fs_name else self._field_size()

    def run_problems(self, start: int = 0, stop: int | None = None) -> list:
        """Why the schedule cannot run (from step *start*): the field sizes, the calibration sample,
        the chips' focus, the plan's errors; from an Exposure also a beam calibration.  Empty: it can."""
        out = []
        start = self.schedule.run_start(start)
        ops = self.schedule.operations
        end = len(ops) if stop is None else min(stop, len(ops))
        f0 = self.schedule.field_of(start)
        for f in self.schedule.fields[_idx(self.schedule.fields, f0):] if f0 is not None else []:
            if self.schedule.field_start(f) >= end and f is not f0:
                break
            if field_size_of(f.field_size, self.settings.field_sizes) is None:
                out.append(f"no field size named {f.field_size!r}" if f.field_size
                           else "a Field setting has no field size")
        w = calibration_problem(self.settings.calibration)
        if w:
            out.append(w)
        used = {op.chip for i, op in enumerate(ops) if isinstance(op, Exposure) and op.enabled and start <= i < end}
        for chip in self.schedule.chips:
            if chip.name in used:
                w = chip.height.problem()
                if w:
                    out.append(f"chip {chip.name}: {w}")
        try:
            plans = self.plans or self.replan()
        except Exception:  # noqa: BLE001
            plans = []
        for p in plans or []:
            op = ops[p.index] if p.index < len(ops) else None
            if start <= p.index < end and op is not None and op.enabled:
                out.extend(f"step {p.index + 1}: {e}" for e in getattr(p, "errors", []))
        fs = field_size_of(f0.field_size, self.settings.field_sizes) if f0 is not None else None
        if self._skips_steps(start) and fs is not None:
            cond = Condition(fs.magnification, getattr(self.hw, "last_preset", None), None, fs.name)
            if self.beamcal(cond) is None:
                out.append(f"no beam calibration for {cond.describe()}: run its Field setting first")
        return out

    def _confirm_column(self, ask: bool, start: int = 0) -> bool:
        """Before a run: the run sets the column to the field size of the Field setting it starts in – the
        magnification and the stage Z (the WD only when more than 2 mm from the nominal), then focuses on
        the calibration sample when it measures the beam calibration.  Asked first (*ask*) when the magnification or the stage Z changes.  False: declined."""
        f = self.schedule.field_of(self.schedule.run_start(start))
        fs = field_size_of(f.field_size, self.settings.field_sizes) if f is not None else None
        if fs is None:
            return True  # run_problems says why
        try:
            z = self.hw.stage_z()
        except Exception:  # noqa: BLE001
            z = None
        try:
            mag = self.hw.magnification()
        except Exception:  # noqa: BLE001
            mag = None
        zc = self.settings.z_cal(fs.name)
        mag_off = mag is None or int(round(mag)) != fs.magnification
        z_off = z is None or abs(z - zc) > Z_MATCH_UM
        if not (mag_off or z_off) or not ask:
            return True
        changes = [f"magnification ×{mag:g} → ×{fs.magnification:g}" if mag else f"magnification ×{fs.magnification:g}",
                   f"stage Z {'?' if z is None else f'{z:.0f}'} → {zc:.0f} µm"]
        then = ""
        if self.schedule.run_start(start) == self.schedule.field_start(f):
            then = "".join(
                (f"then focuses and stigmates on {at} (you are asked if that fails).  " if op.auto_focus
                 else f"then asks you to focus by hand on {at}.  ")
                for op, at in ((f.beamcal, "the calibration sample"),
                               (f.fieldcal, f"{fs.fieldcal_config.position or '?'} for the field calibration"))
                if op.mode == "measure")
        if not self._question("Run schedule", f"The run sets field size {fs.describe()}:\n\n"
                              + "\n".join(changes) + "\n\n" + then + "Run?"):
            self.log(f"run cancelled: field size {fs.name} not set")
            return False
        return True

    def run_from_problem(self, start: int) -> str | None:
        """The first of :meth:`run_problems` (None: it can run)."""
        ps = self.run_problems(start)
        return ps[0] if ps else None

    def run_calibration_steps(self) -> bool:
        """Only the selected Field setting's steps: the field size (focus by hand), the beam setting, the
        beam and field calibration and the beam current."""
        s0 = self.schedule.field_start(self._selected_field())
        return self.run(s0, stop=s0 + len(FIXED_STEPS))

    def run(self, start: int = 0, confirm: bool | None = None, stop: int | None = None) -> bool:
        if self._running():
            return False
        if self._question_box is not None:  # asked already: that question first
            self._question_box.raise_()
            self._question_box.activateWindow()
            return False
        schedule, before = self.schedule, self.schedule.to_dict()
        start = self.schedule.run_start(start)
        if not self._confirm_column(self.ask_on_close if confirm is None else confirm, start):
            return False
        why = self.run_problems(start, stop)
        if why:
            for w in why:
                self.log(f"cannot run from step {start + 1}: {w}")
            if self.ask_on_close if confirm is None else confirm:
                self._notice("Run schedule", f"Cannot run from step {start + 1}:\n\n" + "\n".join(why),
                             QtWidgets.QMessageBox.Warning)
            return False
        ws = [(i, w) for i, w in self.validate(start) if i >= start and (stop is None or i < stop)]
        if ws and (self.ask_on_close if confirm is None else confirm):
            text = "\n".join(f"step {i + 1}: {w}" for i, w in ws[:15]) + ("\n…" if len(ws) > 15 else "")
            if not self._question("Run schedule", f"{len(ws)} warning(s):\n\n{text}\n\nRun anyway?"):
                return False
        if self._running():
            return False
        if self.schedule is not schedule or self.schedule.to_dict() != before:  # (editable while asked)
            self.log("not run: the schedule was changed while the question was open – press Run again")
            return False
        self.bridge.cancelled.clear()
        self._cal_in_schedule = True
        self.tab_schedule.reset_states()
        self.view.clear_written()
        self.view.clear_outside()
        self._writing = None  # (step, field) being written: the write progress fills it
        self.runner = self._make_runner()
        self._set_running_ui(True)
        self._done_fields, self._expose_t0, self._run_msg, self._write_frac = set(), {}, None, 0.0
        self.progress.setValue(0)
        self._set_run_text("running")
        self._open_run_log()
        self.log(f"run from step {start + 1}" + (f" to {stop}" if stop is not None else ""))
        self._stream_timer.start()
        self._thread = threading.Thread(target=self.runner.run, args=(start, stop), name="litho-run", daemon=True)
        self._thread.start()
        return True

    def pause(self, on: bool):
        if self.runner is not None:
            self.runner.pause(on)
            self._set_run_text("paused (after this step)" if on else "running")

    def abort(self):
        if self._delay_abort is not None:
            self._delay_abort.set()
            self.hw.abort()
        elif self.runner is not None:
            self.log("abort requested")
            self.bridge.cancelled.set()  # releases a wait for the user (e.g. Accept / Discard)
            self.runner.abort()

    def wait(self, timeout: float = 10.0) -> bool:
        """Wait for the run thread (tests), processing GUI events."""
        t0 = time.perf_counter()
        app = QtWidgets.QApplication.instance()
        while self._running() and time.perf_counter() - t0 < timeout:
            app.processEvents()
            time.sleep(0.01)
        app.processEvents()
        return not self._running()

    def _on_event(self, kind: str, data):
        if kind == "log":
            self.log(data["text"])
        elif kind == "status":
            self._run_status = data["text"]
            self._update_status()
        elif kind == "step":
            self.tab_schedule.set_state(data["index"], data["state"], data.get("message", ""))
            if data["state"] == "running" and 0 <= data["index"] < len(self.schedule):
                self.tab_schedule.select(data["index"])
        elif kind == "error":
            rep = data["report"]
            self._run_msg = "ERROR – waiting for you: " + rep.error
            self._update_status()
        elif kind == "field":
            key = (data["index"], data.get("field"))
            self._run_msg = None  # (answered: the run goes on)
            if key[1] is not None:
                if data["state"] == "running":
                    self._writing, self._write_frac = key, 0.0
                    op = self.schedule.operations[key[0]] if 0 <= key[0] < len(self.schedule.operations) else None
                    self._expose_t0.setdefault(getattr(op, "chip", ""), time.monotonic())
                else:
                    self._writing = None
                    if data["state"] == "done" and data.get("written", True):
                        self.view.set_written(*key, 1.0)
                        self._done_fields.add(key)
                    elif data["state"] in ("skipped", "failed"):
                        self.view.set_written(*key, None)
            msg = f"field {data['k'] + 1}/{data['n']} {data['name']}: {data['state']}"
            self.tab_schedule.set_state(data["index"], "running", msg)
            self._run_status = msg
            self._update_status()
            if data.get("map") is not None:
                self.last_map = data["map"]
        elif kind == "out_of_field":  # points None: inside again
            self.view.set_outside(data["index"], data["field"], data["points"])
            if data["points"] is not None:
                self._run_msg = "pattern outside the field (red dots)"
                self._update_status()
        elif kind == "resumed":
            self._run_msg = None  # (answered: the rest of the field is written)
            self._update_status()
        elif kind == "alignment":
            self.chips[data["chip"]] = data["transform"]
            self._update_status()
            self._replan_soon()
        elif kind == "calibration_start":
            w = self._calwin()
            w.start(data["n"], data["position"], data["condition"], data["field_um"], self.axes,
                    in_schedule=self._cal_in_schedule)
            w.show()
            w.raise_()
        elif kind == "calibration_image":
            if self.fieldcal_window is not None:
                self.fieldcal_window.add_image(data["k"], data["n"], data["shift"], data["image"], data["reference"])
        elif kind == "calibration":
            res = data["result"]
            name = res.condition.field_size or self._run_field_size()
            if name:
                self.settings.fieldcals[name] = res
                self._save_settings()
                self._sizes_stored()
            self.log(f"field calibration of field size {name}: {res.describe(self.axes)} (saved)")
            self._update_status()
            self._replan_soon()
        elif kind == "grid_focus":  # focused by hand on the calibration sample
            self.settings.grid_focus = dict(data["focus"])
            self._save_settings_quietly()
        elif kind == "position_focus":  # the same at another position (a field calibration)
            self.settings.position_focus[data["name"]] = dict(data["focus"])
            self._save_settings_quietly()
        elif kind == "beamcal_start":
            w = self._beamwin()
            w.start(data["position"], data["condition"], data["field_um"], data["pixels"])
            w.show()
            w.raise_()
        elif kind == "beamcal_image":
            if self.beamcal_window is not None:
                self.beamcal_window.set_image(data["image"], data["pixel_um"])
        elif kind == "beamcal_progress":
            if self.beamcal_window is not None:
                self.beamcal_window.set_fit_progress(data["fraction"], data["text"])
        elif kind == "busy":
            self._busy_data = data
            if self.busy_dialog is not None:
                self._show_busy()
            elif not self._busy_timer.isActive():
                self._busy_timer.start(BUSY_DELAY_MS)
        elif kind == "idle":
            self._end_busy()
        elif kind == "notice":
            self._notice(data.get("title", "Lithography"), data["text"])
        elif kind == "beamcal":
            self.settings.set_beamcal(data["result"])
            self._save_settings()
            self._sizes_stored()
            self.log(f"beam calibration: {data['result'].describe()} (saved for {data['result'].condition.describe()})")
            self._update_status()
            self._replan_soon()
        elif kind == "cup_current":  # read in the Faraday cup again (a map's centre): the Beam monitor's
            self._keep_cup_current(float(data["current_pa"]))
        elif kind == "beam_current":
            self._keep_cup_current(float(data["current_pa"]))
            self.measured_pa = float(data["current_pa"])
            self.measured_map = None  # (measured again, if the step maps)
            self.tab_schedule.b_clear_current.setEnabled(True)
            self.log(f"beam current measured: {self.measured_pa:.4g} pA (the following Exposures' dwell)")
            self.replan()  # the Exposures' dwell and beam time in the list
        elif kind == "beam_current_reference":  # the saved map scaled to it: the current at the map's 0 % point
            self.measured_pa = float(data["current_pa"])
            self.replan()
        elif kind == "beam_current_map":
            self.measured_map = data["current_map"]
            fs = self._run_field_size()
            if fs:
                self.settings.current_maps[fs] = self.measured_map
                self._save_settings()
                self._sizes_stored()
            self.log(f"beam current {self.measured_map.describe()}: the following Exposures' dwell is corrected by it"
                     + (f"; saved for field size {fs}" if fs else ""))
            self.replan()
        elif kind == "auto_focus":
            self._run_msg = f"auto focus{' and stigmation' if data['far'] else ''} on {data['at']}"
            self._update_status()
        elif kind == "focus_request":
            self._run_msg = f"focus and stigmate by hand at ×{data['magnification']:,}"
            self._update_status()
        elif kind == "finished":
            self._stream_timer.stop()
            self.buffer_bar.hide()
            self._close_run_log()
            self._end_busy()
            for w in (self.fieldcal_window, self.beamcal_window):
                if w is None:
                    continue
                if w.isVisible() and w.result is None and data["state"] != "done":
                    w.failed(data.get("message", data["state"]))
                else:
                    w.cancel()
            self._set_running_ui(False)
            n_ign = len(getattr(self.runner, "ignored", []) or [])
            self._run_msg = None
            self.l_run.setText(data["state"] + (f" ({n_ign} error(s) ignored)" if n_ign else ""))
            self.progress.hide()
            self.runner = None
            self._update_status()
            self._replan_soon()

    def _notice(self, title: str, text: str, icon=QtWidgets.QMessageBox.Information) -> None:
        """A message for the user that stops nothing: a box on top, not modal, closed with OK."""
        box = QtWidgets.QMessageBox(icon, title, text, QtWidgets.QMessageBox.Ok, self)
        box.finished.connect(lambda _=0, b=box: self.notices.remove(b) if b in self.notices else None)
        self.notices.append(box)
        show_prompt(box)

    def _question(self, title: str, text: str) -> bool:
        """Yes / No, on top and not modal (the schedule and the Litho view can be looked at meanwhile); returns
        when it is answered (closed: No)."""
        box = QtWidgets.QMessageBox(QtWidgets.QMessageBox.Question, title, text,
                                    QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No, self)
        self._question_box = box
        loop = QtCore.QEventLoop()
        out = []
        box.finished.connect(lambda r: (out.append(r), loop.quit()))
        show_prompt(box)
        try:
            loop.exec()
        finally:
            self._question_box = None
        return bool(out) and out[0] == QtWidgets.QMessageBox.Yes

    # ================================================================ calculation progress
    def _open_busy(self) -> None:
        """The run's calculation has lasted :data:`BUSY_DELAY_MS`: its progress dialog (Abort run)."""
        if self._busy_data is None or self.busy_dialog is not None:
            return
        from ...gui.busy import BusyDialog

        self.busy_dialog = BusyDialog("Lithography", self._busy_data.get("text", ""), self, cancel=self.abort,
                                      cancel_text="Abort run").show_busy()
        self._show_busy()

    def _show_busy(self) -> None:
        d, dlg = self._busy_data, self.busy_dialog
        if d is None or dlg is None:
            return
        dlg.set_text(d.get("text", ""))
        detail = d.get("detail") or ""
        dlg.set_progress(detail[:1].upper() + detail[1:])
        dlg.set_fraction(d.get("fraction"))

    def _end_busy(self) -> None:
        self._busy_data = None
        self._busy_timer.stop()
        if self.busy_dialog is not None:
            self.busy_dialog.finish()
            self.busy_dialog = None

    # ================================================================ close
    def closeEvent(self, ev):  # noqa: N802
        if self._running():
            if self.ask_on_close and QtWidgets.QMessageBox.question(
                    self, "Lithography", "A schedule is running. Abort it and close?") != QtWidgets.QMessageBox.Yes:
                ev.ignore()
                return
            self.abort()
            self._thread.join(10)
        elif not self._confirm_discard():
            ev.ignore()
            return
        if self._question_box is not None:
            self._question_box.reject()
        self._timer.stop()
        self._stream_timer.stop()
        self._close_run_log()
        self._save_grid_focus()
        self.view.simulator.shutdown()
        close = getattr(self.hw, "close", None)
        if close is not None:
            close()
        super().closeEvent(ev)
