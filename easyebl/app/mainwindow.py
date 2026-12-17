"""The easyEBL main window: every subsystem in one window (sized for a 1920 × 1080 screen).

* **Centre** – tabs *SEM*, *EDS*, *Lithography*: the image / spectrum / stage plot of each, with
  its tools at the top (icon, text under it).
* **Left** – the microscope: column (HV, field size, magnification, focus, stigmator, beam, display)
  and stage (STOP, position, moves, the stage positions), and the beam monitor (the scan coils'
  X / Y as an oscilloscope in XY mode).
* **Right** – the settings of the subsystem of the active tab (SEM scan / field of view / column,
  EDS acquire / map / composition with the Data Manager under them, lithography chips and
  exposure schedule).
* **Bottom** – side by side: the messages of every subsystem (coloured by source, warnings and
  errors marked) and the EDS live spectrum.  A marker pick of the lithography brings the SEM tab
  forward (the pick is there).
* **Status bar** – a light per piece of hardware (green connected, blue simulator, orange waiting
  or check, red failed), and the chamber's vacuum (green: below 1 Pa, red: not).
* **Menus** – *File*, *Hardware*, the active subsystem's menus (its *File* items in the program's
  *File*), *Panels*, *Help*; a subsystem's keyboard shortcuts work only while its tab is shown.  **Esc stops everything**: the stage (every axis), a running
  exposure schedule, EDS acquisitions, the auto functions and the SEM scan.

The subsystem windows are built as before (:class:`~easyebl.imaging.sem.window.SEMWindow`,
:class:`~easyebl.eds.gui.window.EDSWindow`, :class:`~easyebl.litho.module.LithoWindow`,
:class:`~easyebl.microscope.gui.MicroscopeWindow`) and their panels moved in here: they keep their
logic.  The program runs in the foreground: closing this window shuts easyEBL down.

Menu bar: *File* (the active tab's file actions, then Shut down) · *Hardware* · the active tab's
own menus · *Panels* · *Help*.
"""
from __future__ import annotations

import os
import time

from PySide6 import QtCore, QtGui, QtWidgets

from .backend import COMPONENTS

__all__ = ["MainWindow", "ModuleHost", "MessageLog"]

TABS = (("sem", "SEM"), ("eds", "EDS"), ("litho", "Lithography"))
#: margins inside the panels' group boxes: the top one clears the title (the theme draws it in the
#: box's margin, 8 px)
_BOX_MARGINS = (3, 12, 3, 3)
_STATE_COLORS = {"ok": "#4c4", "sim": "#6af", "waiting": "#fb4", "warn": "#fb4", "error": "#f55", "off": "#777"}


def _placeholder(text: str) -> QtWidgets.QLabel:
    lab = QtWidgets.QLabel(text)
    lab.setAlignment(QtCore.Qt.AlignCenter)
    lab.setWordWrap(True)
    lab.setStyleSheet("color:#9aa")
    return lab


def _unscroll(w: QtWidgets.QWidget) -> QtWidgets.QWidget:
    """The widget inside a QScrollArea (taken out of it), else *w*."""
    if isinstance(w, QtWidgets.QScrollArea) and w.widget() is not None:
        inner = w.takeWidget()
        w.deleteLater()
        return inner
    return w


class _MinimumWidth(QtCore.QObject):
    """Event filter: keeps a widget fixed at its layout's minimum width (again on every layout change)."""

    EVENTS = (QtCore.QEvent.LayoutRequest, QtCore.QEvent.Show, QtCore.QEvent.StyleChange,
              QtCore.QEvent.FontChange)

    def fit(self, w: QtWidgets.QWidget) -> None:
        lay = w.layout()
        width = lay.minimumSize().width() if lay is not None else w.minimumSizeHint().width()
        if width > 0 and (w.minimumWidth() != width or w.maximumWidth() != width):
            w.setFixedWidth(width)

    def eventFilter(self, obj, ev):  # noqa: N802
        if ev.type() in self.EVENTS and isinstance(obj, QtWidgets.QWidget):
            self.fit(obj)
        return False


def _dock_named(win: QtWidgets.QMainWindow, name: str) -> QtWidgets.QDockWidget | None:
    for d in win.findChildren(QtWidgets.QDockWidget):
        if d.objectName() == name:
            return d
    return None


def _take_dock(win: QtWidgets.QMainWindow, name: str) -> QtWidgets.QWidget | None:
    """Remove dock *name* from *win*; returns its contents (out of a scroll area)."""
    d = _dock_named(win, name)
    if d is None:
        return None
    w = d.widget()
    win.removeDockWidget(d)
    d.toggleViewAction().setVisible(False)
    if w is not None:
        w.setParent(None)
        w = _unscroll(w)
    d.hide()
    return w


def _all_actions(menu: QtWidgets.QMenu) -> list:
    out = []
    for a in menu.actions():
        out.append(a)
        if a.menu() is not None:
            out.extend(_all_actions(a.menu()))
    return out


class ModuleHost:
    """One subsystem in the main window: its window (embedded, the tab), what was moved out of it,
    its menus, toolbars and shortcuts (enabled while its tab is shown)."""

    def __init__(self, key: str, window: QtWidgets.QMainWindow | None):
        self.key = key
        self.window = window
        self.right: QtWidgets.QWidget | None = None
        self.log: QtWidgets.QWidget | None = None
        self.menus: list = []  # QMenu
        self.toolbars: list = []  # QToolBar
        self.shortcuts: list = []  # window-wide QShortcut
        self.action_keys: dict = {}  # QAction -> [QKeySequence]
        self.moved: list = []  # widgets moved into the main window (deleted with the host)
        self.file_actions: list = []  # its File menu's actions, in the program's File menu

    def take_menus(self) -> None:
        mb = self.window.menuBar()
        for a in list(mb.actions()):
            if a.menu() is None:
                continue
            self.menus.append(a.menu())
        mb.hide()

    def take_toolbars(self) -> None:
        """The window's toolbars stay in it (the top of its tab); their keys are switched per tab."""
        for tb in self.window.findChildren(QtWidgets.QToolBar):
            if tb.parent() is self.window:
                self.toolbars.append(tb)

    def collect_shortcuts(self) -> None:
        """Window-wide shortcuts and menu / toolbar actions with keys; Esc ones are switched off
        for good (Esc is the main window's: stop everything)."""
        esc = QtGui.QKeySequence("Esc")
        for s in self.window.findChildren(QtGui.QShortcut):
            if s.context() not in (QtCore.Qt.WindowShortcut, QtCore.Qt.ApplicationShortcut):
                continue
            if s.key() == esc:
                s.setEnabled(False)
                continue
            self.shortcuts.append(s)
        acts = []
        for m in self.menus:
            acts.extend(_all_actions(m))
        for tb in self.toolbars:
            acts.extend(tb.actions())
        for a in acts:
            keys = [k for k in a.shortcuts() if k != esc]
            if a.shortcuts():
                a.setShortcuts(keys)
            if keys:
                self.action_keys[a] = keys

    def set_active(self, on: bool) -> None:
        for m in self.menus:
            m.menuAction().setVisible(on)
        for a in self.file_actions:
            a.setVisible(on)
        for s in self.shortcuts:
            s.setEnabled(on)
        for a, keys in self.action_keys.items():
            a.setShortcuts(keys if on else [])


class MessageLog(QtWidgets.QPlainTextEdit):
    """Every subsystem's messages in one list: the source in its colour, warnings orange,
    errors red.  :meth:`follow` copies what a subsystem writes into its own message box."""

    COLORS = {"easyEBL": "#e6e6e6", "SEM": "#8ecbff", "EDS": "#9be29b", "Lithography": "#ffc27a",
              "Microscope": "#d6b4ff"}
    ERROR_WORDS = ("error", "failed", "fail:", "cannot", "not available", "stop (esc)", "disconnected", "aborted")
    WARN_WORDS = ("warning", "warn:", "check ", "not changed", "no improvement", "outside", "too ")

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setReadOnly(True)
        self.setMaximumBlockCount(3000)
        self.setLineWrapMode(QtWidgets.QPlainTextEdit.WidgetWidth)
        self._followed: list = []

    def kind(self, line: str) -> str:
        low = line.lower()
        if any(w in low for w in self.ERROR_WORDS):
            return "error"
        if any(w in low for w in self.WARN_WORDS):
            return "warning"
        return "info"

    def add(self, source: str, text: str) -> None:
        import html

        src = self.COLORS.get(source, "#cccccc")
        for line in str(text).splitlines():
            if not line.strip():
                continue
            k = self.kind(line)
            style = {"error": "color:#ff6b6b;font-weight:bold", "warning": "color:#ffd04d"}.get(k, f"color:{src}")
            self.appendHtml(f"<span style='color:{src}'>[{html.escape(source)}]</span> "
                            f"<span style='{style}'>{html.escape(line)}</span>")

    def follow(self, source: str, box: QtWidgets.QPlainTextEdit) -> None:
        """Copy *box*'s lines here (those already in it, then every new one)."""
        doc = box.document()
        self.add(source, box.toPlainText())

        def changed(pos, _removed, added, doc=doc, source=source):
            if added <= 0:
                return
            c = QtGui.QTextCursor(doc)
            c.setPosition(min(pos, doc.characterCount() - 1))
            c.setPosition(min(pos + added, doc.characterCount() - 1), QtGui.QTextCursor.KeepAnchor)
            self.add(source, c.selectedText().replace(" ", "\n"))

        doc.contentsChange.connect(changed)
        self._followed.append((doc, changed))

    def unfollow_all(self) -> None:
        for doc, fn in self._followed:
            try:
                doc.contentsChange.disconnect(fn)
            except (RuntimeError, TypeError):
                pass
        self._followed = []


# ==================================================================== the window
class MainWindow(QtWidgets.QMainWindow):
    """See module docstring.  *app* is the :class:`~easyebl.app.gui.EasyEBLApp`; :meth:`build`
    creates the subsystems from its backend, :meth:`teardown` closes them (before a reconnect)."""

    STATE_VERSION = 2
    #: the Release Beam Blanker button's height (px): one line (its hint in the tooltip), so Column and
    #: Stage fits the side bar without a scroll bar
    RELEASE_HEIGHT = 44

    def __init__(self, app, settings_path: str | None = None):
        super().__init__()
        from .gui import make_icon

        self.app = app
        self.setWindowTitle("easyEBL")
        self.setWindowIcon(make_icon())
        self.setObjectName("easyebl_main")
        self.setDockNestingEnabled(True)
        self.settings_path = settings_path
        self.hosts: dict[str, ModuleHost] = {}
        self.mic = None  # MicroscopeWindow (its panels are in the left dock)
        self.live_spectrum = None
        self._restored = False

        # --- centre: one tab per subsystem (each with its own tools at the top)
        self.tabs = QtWidgets.QTabWidget()
        self.tabs.setDocumentMode(True)
        self.setCentralWidget(self.tabs)
        self._pages = {}
        for key, title in TABS:
            page = QtWidgets.QWidget()
            lay = QtWidgets.QVBoxLayout(page)
            lay.setContentsMargins(0, 0, 0, 0)
            self._pages[key] = page
            self.tabs.addTab(page, title)
        self.tabs.currentChanged.connect(lambda _i: self._activate())

        # --- docks
        self.left_dock = self._dock("Microscope", "main_left", QtCore.Qt.LeftDockWidgetArea)
        self.right_dock = self._dock("Settings", "main_right", QtCore.Qt.RightDockWidgetArea)
        self.bottom_dock = self._dock("Data", "main_bottom", QtCore.Qt.BottomDockWidgetArea)
        # left: the microscope's tools, the Column group (Release Beam Blanker at its bottom), the Stage
        # group (with the stage positions), the beam monitor
        self.left = QtWidgets.QWidget()
        lv = QtWidgets.QVBoxLayout(self.left)
        lv.setContentsMargins(2, 2, 2, 2)
        lv.setSpacing(2)
        self.left_panel = QtWidgets.QWidget()  # the microscope's Column and Stage groups (or a placeholder)
        QtWidgets.QVBoxLayout(self.left_panel).setContentsMargins(0, 0, 0, 0)
        self.left_panel.setSizePolicy(QtWidgets.QSizePolicy.Preferred, QtWidgets.QSizePolicy.Maximum)
        self.monitor_box = QtWidgets.QGroupBox("Beam monitor")  # the height left under the panel
        QtWidgets.QVBoxLayout(self.monitor_box).setContentsMargins(*_BOX_MARGINS)
        self.monitor_box.layout().setSpacing(2)
        self.monitor_box.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Expanding)
        # above the scan monitor, two lines, the values as readouts (DRO): the global beam current
        # (picoammeter, live), then the one read last in the Faraday cup by the Lithography (litho.json)
        readings = QtWidgets.QGridLayout()
        readings.setHorizontalSpacing(6)
        readings.setVerticalSpacing(2)
        self.l_beam_current = self._dro("beam_current", "#7fd7ff")
        self.l_beam_current.setToolTip("absolute beam current read by the picoammeter (Hardware → Hardware Debug…)")
        self.l_cup_current = self._dro("cup_current", "#ffa040")
        self.l_cup_name = QtWidgets.QLabel("Last measured:")  # "Last measured (when):"
        for r, (lab, val) in enumerate(((QtWidgets.QLabel("Beam current:"), self.l_beam_current),
                                        (self.l_cup_name, self.l_cup_current))):
            lab.setStyleSheet("font-weight:bold")
            readings.addWidget(lab, r, 0)
            readings.addWidget(val, r, 1)
        readings.setColumnStretch(1, 1)
        self.monitor_box.layout().addLayout(readings)
        self._beam_timer = QtCore.QTimer(self)
        self._beam_timer.setInterval(200)
        self._beam_timer.timeout.connect(self.update_beam_current)
        self._beam_timer.start()
        # the Release Beam Blanker button: at the bottom of the Column group (without a microscope: under
        # the placeholder, above the beam monitor)
        from .hwdebug import BlankerReleaseButton

        self.b_release = BlankerReleaseButton(notify=self.notify)
        self.b_release.prepare = self._stop_sem_scan
        self.b_release.set_compact(True)
        self.b_release.setFixedHeight(self.RELEASE_HEIGHT)  # (low: Column and Stage is laid out without a scroll bar)
        self.b_release.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
        for lab in (self.b_release.l_main, self.b_release.l_hint):  # (its big text never widens the side bar)
            lab.setSizePolicy(QtWidgets.QSizePolicy.Ignored, lab.sizePolicy().verticalPolicy())
        lv.addWidget(self.left_panel)
        lv.addWidget(self.b_release)
        lv.addWidget(self.monitor_box, 1)
        self._left_fit = _MinimumWidth(self)  # the side bar: fixed at its minimum width
        self.left.installEventFilter(self._left_fit)
        self.left_dock.setWidget(self.left)
        # right: the active subsystem's settings
        self.right_stack = QtWidgets.QStackedWidget()
        self.right_dock.setWidget(self.right_stack)
        # bottom: messages | EDS live spectrum
        self.bottom_split = QtWidgets.QSplitter(QtCore.Qt.Horizontal)
        self.bottom_split.setChildrenCollapsible(False)
        self.log = MessageLog()  # every subsystem's messages
        self.messages_box = self._box("Messages", self.log)
        self.spectrum_box = QtWidgets.QWidget()  # the EDS live spectrum (its own titled box)
        QtWidgets.QVBoxLayout(self.spectrum_box).setContentsMargins(0, 0, 0, 0)
        for w in (self.messages_box, self.spectrum_box):
            self.bottom_split.addWidget(w)
        self.bottom_dock.setWidget(self.bottom_split)
        self.messages = self.log  # (older name)
        self.monitor = None

        # --- Esc, menus, status
        self.esc = QtGui.QShortcut(QtGui.QKeySequence("Esc"), self)
        self.esc.setContext(QtCore.Qt.WindowShortcut)
        self.esc.activated.connect(self.stop_everything)
        self._build_menus()
        self._build_status()

    # ------------------------------------------------------------------ construction
    @staticmethod
    def _dro(name: str, color: str) -> QtWidgets.QLabel:
        """A readout (DRO) value as the stage's: bold monospace on black, right-aligned."""
        val = QtWidgets.QLabel("—")
        val.setObjectName(name)
        val.setAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter)
        f = QtGui.QFont(val.font())
        f.setFamily("Consolas")
        f.setBold(True)
        f.setPointSizeF(f.pointSizeF() * 1.25)
        val.setFont(f)
        val.setProperty("keep_font", True)
        val.setStyleSheet(f"background:#111;color:{color};border:1px solid #333;padding:0px 4px")
        val.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
        return val

    @staticmethod
    def _box(title: str, widget) -> QtWidgets.QGroupBox:
        g = QtWidgets.QGroupBox(title)
        lay = QtWidgets.QVBoxLayout(g)
        lay.setContentsMargins(*_BOX_MARGINS)
        lay.addWidget(widget)
        return g

    def _dock(self, title: str, name: str, area) -> QtWidgets.QDockWidget:
        d = QtWidgets.QDockWidget(title)
        d.setObjectName(name)
        d.setFeatures(QtWidgets.QDockWidget.DockWidgetMovable | QtWidgets.QDockWidget.DockWidgetFloatable
                      | QtWidgets.QDockWidget.DockWidgetClosable)
        self.addDockWidget(area, d)
        return d

    def _build_menus(self):
        """File · Hardware · [the active tab's menus] · Panels · Help."""
        mb = self.menuBar()
        self.m_file = mb.addMenu("&File")
        self._file_end = self.m_file.addSeparator()  # the active tab's file actions go above
        a = self.m_file.addAction("Shut down easyEBL…", self.app.shutdown)
        a.setShortcut(QtGui.QKeySequence("Ctrl+Q"))
        self.a_shutdown = a
        m = mb.addMenu("&Hardware")
        m.addAction("Configure…", self.app.configure)
        rm = m.addMenu("Reconnect")
        rm.setToolTip("close a device and open it again – any time; nothing else is closed")
        self.reconnect_actions = {}
        for key in ("daq", "eds", "microscope", "stage", "picoammeter"):
            self.reconnect_actions[key] = rm.addAction(COMPONENTS[key], lambda k=key: self.app.reconnect(k))
        rm.addSeparator()
        self.a_reconnect_all = rm.addAction("All", lambda: self.app.reconnect())
        self._hw_mic_end = m.addSeparator()
        self.a_hw_debug = m.addAction("Hardware Debug…", self.hardware_debug)
        self.m_hardware = m
        self.m_panels = mb.addMenu("&Panels")
        for d in (self.left_dock, self.right_dock, self.bottom_dock):
            self.m_panels.addAction(d.toggleViewAction())
        self.m_panels.addSeparator()
        self.m_panels.addAction("Reset the layout", self.reset_layout)
        self.m_help = mb.addMenu("&Help")
        self.m_help.addAction("About easyEBL", self.about)
        self.hw_debug = None

    def _stop_sem_scan(self) -> bool:
        """Release Beam Blanker: a running SEM scan (or our auto function) is stopped first; True if
        one was.  EDS and a lithography schedule are not stopped (the release then says why)."""
        stopped = False
        for name, stop in self.beam_users():
            if name in ("SEM imaging", "SEM auto function"):
                stop()
                stopped = True
        if stopped:
            self.notify("Release Beam Blanker: SEM scan stopped")
        return stopped

    def beam_users(self) -> list:
        """What uses the scan DAQ now and can be stopped: [(name, stop function)]."""
        from ..imaging.engine import EngineState

        out = []
        sw = self.sem
        eng = sw.engine if sw is not None else self.app.backend.engine
        if eng is not None and eng.state not in (EngineState.IDLE, EngineState.FROZEN, EngineState.ERROR,
                                                 EngineState.DISCONNECTED):
            def stop_sem(sw=sw, eng=eng):
                if sw is not None:
                    sw.cancel_pick()
                    sw.cancel_abc_resume()
                eng.stop()
            out.append(("SEM imaging", stop_sem))
        tuner = getattr(sw, "autotune", None) if sw is not None else None
        if tuner is not None and getattr(tuner, "busy", False):
            out.insert(0, ("SEM auto function", tuner.cancel))
        ctrl = self.app.backend.eds
        if ctrl is not None and ctrl.busy:
            ew = self.eds
            out.append(("EDS acquisition", ew.stop if ew is not None else ctrl.stop))
        return out

    def free_daq(self, what: str, timeout: float = 15.0) -> bool:
        """Before *what* takes the scan DAQ: ask, then stop SEM imaging / EDS.  A running exposure
        schedule is never stopped (False).  True when the DAQ is free."""
        lw = self.litho
        if lw is not None and getattr(lw, "_running", lambda: False)():
            QtWidgets.QMessageBox.information(self, what, f"A lithography schedule is running: {what} waits "
                                              "until it has ended.")
            return False
        users = self.beam_users()
        if users:
            names = ", ".join(n for n, _ in users)
            if not self.app.confirm(what, f"{what} needs the scan DAQ.\n\nStop {names}?"):
                return False
            for name, stop in users:
                try:
                    stop()
                except Exception as e:  # noqa: BLE001
                    self.notify(f"{what}: cannot stop {name}: {e}")
            self.notify(f"{what}: stopped {names}")
        mgr = self.app.backend.manager
        if mgr is None:
            return False
        app = QtWidgets.QApplication.instance()
        t0 = time.perf_counter()
        while (mgr.active_owner is not None or mgr.lease is not None or self.beam_users()) \
                and time.perf_counter() - t0 < timeout:
            app.processEvents()
            time.sleep(0.01)
        if mgr.active_owner is not None or mgr.lease is not None:
            self.notify(f"{what}: the DAQ is still in use by '{mgr.active_owner or mgr.lease.owner}'")
            return False
        return True

    def hardware_debug(self):
        """Hardware → Hardware Debug…: the live DAQ / DP-5 readout (one, non-modal)."""
        from .hwdebug import HardwareDebugDialog

        if self.hw_debug is not None:
            self.hw_debug.raise_()
            self.hw_debug.activateWindow()
            return self.hw_debug
        d = HardwareDebugDialog(self.app.backend, self)
        d.setAttribute(QtCore.Qt.WA_DeleteOnClose)
        d.finished.connect(lambda _r: setattr(self, "hw_debug", None))
        self.hw_debug = d
        d.show()
        return d

    def about_text(self) -> str:
        from .. import __version__ as ver
        from .backend import COMPONENTS

        st = self.app.backend.status()
        rows = "".join(f"<br>{COMPONENTS[k]}: {s.text}" for k, s in st.items())
        return (f"<b>easyEBL {ver}</b><br>SEM imaging, EDS, microscope control and e-beam lithography."
                f"<br><br>Configuration: {self.app.config.path or '(not saved)'}{rows}")

    def about(self) -> None:
        QtWidgets.QMessageBox.about(self, "About easyEBL", self.about_text())

    def _build_status(self):
        sb = self.statusBar()
        self.status_labels: dict = {}
        self.status_lights: dict = {}
        self._down: dict = {}  # key: the device is not connected (its light: "– Reconnect")
        for key, name in COMPONENTS.items():
            box = QtWidgets.QWidget()
            h = QtWidgets.QHBoxLayout(box)
            h.setContentsMargins(6, 0, 8, 0)
            h.setSpacing(4)
            light = QtWidgets.QLabel()
            light.setFixedSize(11, 11)
            light.setStyleSheet(self._light_style("off"))
            lab = QtWidgets.QLabel(name)
            h.addWidget(light)
            h.addWidget(lab)
            # not connected: a click reconnects it
            box.mousePressEvent = (lambda ev, k=key: self.app.reconnect(k) if self._down.get(k) else None)
            setattr(self, f"status_box_{key}", box)
            sb.addPermanentWidget(box)
            self.status_labels[key] = lab
            self.status_lights[key] = light
        box = QtWidgets.QWidget()  # the chamber's vacuum (update_vacuum)
        h = QtWidgets.QHBoxLayout(box)
        h.setContentsMargins(6, 0, 8, 0)
        h.setSpacing(4)
        self.vacuum_light, self.vacuum_label = QtWidgets.QLabel(), QtWidgets.QLabel("Vacuum")
        self.vacuum_light.setFixedSize(11, 11)
        h.addWidget(self.vacuum_light)
        h.addWidget(self.vacuum_label)
        sb.addPermanentWidget(box)
        self._vacuum_shown = None
        self.update_vacuum()

    def update_vacuum(self) -> None:
        """The Vacuum light (the timer's): green – the chamber pressure is below 1 Pa; red – it is not (the
        pressure beside it); gray – not known."""
        from ..microscope.sem import pressure_text

        sem = getattr(getattr(self.app.backend, "microscope", None), "sem", None)
        good = getattr(sem, "vacuum_good", None)
        text = pressure_text(sem.state.get("pressure")) if good is not None else ""
        if (good, text) == self._vacuum_shown:
            return
        was = self._vacuum_shown[0] if self._vacuum_shown else None
        self._vacuum_shown = (good, text)
        state = "off" if good is None else "ok" if good else "error"
        self.vacuum_light.setStyleSheet(self._light_style(state))
        self.vacuum_light.setProperty("state", state)
        self.vacuum_label.setText(f"Vacuum {text}" if good is False else "Vacuum")
        tip = ("Chamber pressure: " + (text or "not known (SEM not connected, or it does not report it)")
               + "\nGreen: below 1 Pa (pumped for high vacuum); red: 1 Pa or more")
        for w in (self.vacuum_light, self.vacuum_label):
            w.setToolTip(tip)
        if good is False and was is True:
            self.notify(f"WARNING: chamber vacuum lost – {text}")
        elif good and was is False:
            self.notify(f"chamber vacuum is good again ({text})")

    def update_status(self, status: dict, config) -> None:
        for key, lab in self.status_labels.items():
            s = status.get(key)
            if s is None:
                continue
            light = self.status_lights[key]
            light.setStyleSheet(self._light_style(s.state))
            light.setProperty("state", s.state)
            for w in (lab, light):
                w.setToolTip(f"{COMPONENTS[key]}: {s.text}")
            down = s.state == "error"
            if down and not self._down.get(key) and key in self._down:  # it was connected: say so once
                self.notify(f"{COMPONENTS[key]} not connected: {s.text}")
            elif not down and self._down.get(key):  # back (reconnected by hand or by itself)
                self.notify(f"{COMPONENTS[key]} connected again")
            self._down[key] = down
            lab.setText(f"{COMPONENTS[key]} – Reconnect" if down else COMPONENTS[key])
            lab.setCursor(QtCore.Qt.PointingHandCursor if down else QtCore.Qt.ArrowCursor)
            a = getattr(self, "reconnect_actions", {}).get(key)
            if a is not None:
                a.setEnabled(s.state != "off")

    @staticmethod
    def _light_style(state: str) -> str:
        c = _STATE_COLORS.get(state, "#777")
        return f"background:{c};border:1px solid #111;border-radius:5px"

    def notify(self, msg: str) -> None:
        self.log.add("easyEBL", time.strftime("%H:%M:%S  ") + msg)

    # ------------------------------------------------------------------ subsystems
    def build(self) -> None:
        """Create the subsystems of the backend (a tab each; a placeholder where one is missing)."""
        app = self.app
        st = app.backend.status()
        for key, title in TABS:
            ok, why = app.available(key, st)
            win = None
            if ok:
                try:
                    win = app._create(key)
                except Exception as e:  # noqa: BLE001 - shown in the tab
                    why = f"{type(e).__name__}: {e}"
                    self.notify(f"{title}: cannot open – {why}")
            self._install(key, title, win, why)
        self._install_microscope(st)
        self._install_monitor()
        self._fit_left()
        if self.mic is not None and self.sem is not None:  # the column's AGA: the SEM tab's (scan handed back)
            self.mic.aga_handler = self.sem.auto_gun_alignment
        self._connect_run_lock()
        self.b_release.attach(getattr(app.backend, "manager", None))
        if self.spectrum_box.layout().count() == 0:
            self._fill(self.spectrum_box, _placeholder("EDS not available"))
        self._activate()
        self._uniform_font()

    def _connect_run_lock(self) -> None:
        """A running lithography schedule locks the column in the Microscope panel and the SEM tab
        (only brightness / contrast, ABC and zoom by beam free; focus and stigmation while the run
        asks for a focus by hand)."""
        lw = self.litho
        if self.sem is not None and lw is not None and hasattr(lw, "corrected_views"):
            self.sem.correction_provider = lw.corrected_views  # Corrected View: the chip / the stage
        panel = getattr(self.mic, "positions", None) if self.mic is not None else None
        if panel is not None and self.sem is not None and hasattr(self.sem, "align_rotation"):
            # Align Rotation is the SEM window's (its image, its progress window)
            panel.alignRotationRequested.connect(lambda: (self.show_tab("sem"), self.sem.align_rotation()))
        if self.mic is not None and self.sem is not None and hasattr(self.sem, "exchange_in"):
            self.mic.exchange_in_blocked = self._exchange_in_blocked
            self.mic.exchangedIn.connect(lambda: (self.show_tab("sem"), self.sem.exchange_in()))
        if lw is None or not hasattr(lw, "runLock"):
            return

        def lock(mode, self=self):
            for w in (self.mic, self.sem):
                if w is not None and hasattr(w, "set_run_lock"):
                    try:
                        w.set_run_lock(mode)
                    except Exception:  # noqa: BLE001 - a display only
                        pass

        lw.runLock.connect(lock)

    def _exchange_in_blocked(self) -> str:
        """Why the SEM is not free for Exchange In ("": it is)."""
        eds = getattr(self.app.backend, "eds", None)
        if eds is not None and eds.busy:
            return "an EDS acquisition is running"
        lw = self.litho
        if lw is not None and getattr(lw, "runner", None) is not None:
            return "the lithography is running"
        return self.sem.exchange_in_blocked() if self.sem is not None else "no SEM imaging"

    def _fill(self, box: QtWidgets.QWidget, widget) -> None:
        widget.setParent(None)
        box.layout().addWidget(widget)
        widget.show()  # (a page taken from a tab widget is hidden)
        self._filled.append(widget)

    @property
    def _filled(self) -> list:
        if not hasattr(self, "_filled_list"):
            self._filled_list = []
        return self._filled_list

    def _install(self, key: str, title: str, win, why: str) -> None:
        page = self._pages[key]
        host = ModuleHost(key, win)
        self.hosts[key] = host
        if win is None:
            lab = _placeholder(f"{title} is not available.\n\n{why}")
            page.layout().addWidget(lab)
            host.moved.append(lab)
            host.right = _placeholder(f"{title}: not available")
            self.right_stack.addWidget(host.right)
            host.moved.append(host.right)
            return
        win.setWindowFlags(QtCore.Qt.Widget)
        win.setAttribute(QtCore.Qt.WA_DeleteOnClose, False)
        host.take_menus()
        host.take_toolbars()
        getattr(self, f"_take_{key}")(host)
        host.collect_shortcuts()
        before = self.m_panels.menuAction()
        for m in host.menus:
            if m.title().replace("&", "") == "File":  # into the program's File menu
                host.file_actions = [a for a in m.actions() if a.isVisible()]
                for a in host.file_actions:
                    self.m_file.insertAction(self._file_end, a)
                sep = QtGui.QAction(self.m_file)
                sep.setSeparator(True)
                self.m_file.insertAction(self._file_end, sep)
                host.file_actions.append(sep)
                continue
            self.menuBar().insertAction(before, m.menuAction())
        if host.right is None:
            host.right = _placeholder("")
        self.right_stack.addWidget(host.right)
        host.moved.append(host.right)
        if host.log is not None:  # its messages: copied into the one list, its own box not shown
            boxes = [host.log] if isinstance(host.log, QtWidgets.QPlainTextEdit) else \
                host.log.findChildren(QtWidgets.QPlainTextEdit)
            for b in boxes[:1]:
                self.log.follow(title, b)
            host.log.setParent(self)
            host.log.hide()
            host.moved.append(host.log)
        page.layout().addWidget(win)
        win.show()

    def _take_sem(self, host: ModuleHost) -> None:
        w = host.window
        host.right = _take_dock(w, "controls")
        host.log = _take_dock(w, "messages")

    def _take_eds(self, host: ModuleHost) -> None:
        w = host.window
        side = _take_dock(w, "eds_controls")  # the tabs + the live MCA panel
        host.log = _take_dock(w, "eds_messages")
        live = side.layout().itemAt(1).widget() if side is not None and side.layout().count() > 1 else None
        right = QtWidgets.QSplitter(QtCore.Qt.Vertical)
        right.setChildrenCollapsible(False)
        if side is not None:
            right.addWidget(side)
        data = w.data_tabs  # the Data Manager: under the EDS settings
        data.setParent(None)
        right.addWidget(data)
        right.setStretchFactor(0, 3)
        right.setStretchFactor(1, 2)
        host.right = right
        host.moved.append(data)
        self.eds_right = right
        if live is not None:
            if isinstance(live, QtWidgets.QGroupBox):
                live.setTitle("EDS live spectrum")
            self._fill(self.spectrum_box, live)
            host.moved.append(live)
            self.live_spectrum = live

    def _take_litho(self, host: ModuleHost) -> None:
        w = host.window
        tabs = _take_dock(w, "litho-side")
        host.log = _take_dock(w, "litho-log")
        host.right = tabs

    def _install_microscope(self, st) -> None:
        b = self.app.backend
        ok, why = self.app.available("microscope", st)
        m = b.microscope
        if not ok or m is None or not m.connected:
            lab = _placeholder(f"Microscope not available.\n\n{why or 'not connected'}")
            self.left_panel.layout().addWidget(lab)
            return
        from ..microscope.gui import MicroscopeWindow

        try:
            mic = MicroscopeWindow(m.link, m.sem, m.stage, m.settings, owns_link=False)
        except Exception as e:  # noqa: BLE001
            self.left_panel.layout().addWidget(_placeholder(f"Microscope: {type(e).__name__}: {e}"))
            return
        self.mic = mic
        mic.setParent(self)
        mic.setWindowFlags(QtCore.Qt.Widget)
        mic.hide()  # never shown: its panels are here
        panel = _unscroll(mic.centralWidget())  # the Column and Stage groups: laid out to fit, no scroll bar
        panel.setParent(None)
        self.left_panel.layout().addWidget(panel)
        mic.column_box.layout().addWidget(self.b_release)  # Release Beam Blanker: the Column group's bottom
        # its toolbar is not taken (it stays in the hidden window; the link state: the status bar; Reconnect:
        # the Hardware menu; Beam presets: the Column group); the SEM and the stage are read by polling
        self._mic_actions = []
        mic_log = getattr(mic, "log", None)  # its messages (not the port log)
        if isinstance(mic_log, QtWidgets.QPlainTextEdit):
            self.log.follow("Microscope", mic_log)
        for s in mic.findChildren(QtGui.QShortcut):  # Esc: the main window's (stop everything)
            if s.key() == QtGui.QKeySequence("Esc"):
                s.setEnabled(False)
        self._mic_status = [mic.l_bus, mic.l_poll]
        for lab in self._mic_status:
            self.statusBar().addWidget(lab)
            lab.show()

    def update_beam_current(self) -> None:
        """The beam monitor's beam current readout (the timer's)."""
        from ..hal.picoammeter import format_current

        m = getattr(self.app.backend, "beam_current", None)
        if m is None:
            text, tip = "—", "no picoammeter configured (Hardware → Hardware…)"
        elif not m.connected:
            text, tip = "—", f"{m.description}: {m.error or 'not connected'}"
        else:
            r = m.last
            text = format_current(r.current_a)
            tip = r.error or f"{m.description} (absolute value)"
        if self.l_beam_current.text() != text:
            self.l_beam_current.setText(text)
        self.l_beam_current.setToolTip(tip)
        self.update_cup_current()

    def update_cup_current(self) -> None:
        """The beam monitor's "Last measured at Faraday cup" (the Lithography's Measure beam current, or a
        Map beam current's centre; kept in litho.json)."""
        import time as _time

        from ..hal.picoammeter import format_current
        from ..litho.settings import LithoSettings

        try:
            st = LithoSettings.shared()
            pa, when = st.cup_current_pa, st.cup_current_time
        except Exception:  # noqa: BLE001 - the settings cannot be read: shown as not measured
            pa = when = None
        if pa is None:
            text, at = "—", ""
            tip = "the beam current the Lithography's Measure beam current reads in the Faraday cup: not measured yet"
        else:
            t = _time.localtime(when) if when else None
            at = "" if t is None else f"{_time.strftime('%H:%M', t)}, {t.tm_mday} {_time.strftime('%b', t)}"
            text = format_current(pa * 1e-12)
            tip = ("the beam current the Lithography's Measure beam current (or a Map beam current's centre) read "
                   "with the beam parked in the Faraday cup" + ("" if t is None else
                                                               f", {_time.strftime('%Y-%m-%d %H:%M:%S', t)}"))
        name = f"Last measured ({at}):" if at else "Last measured:"
        if self.l_cup_current.text() != text or self.l_cup_name.text() != name:
            self.l_cup_current.setText(text)
            self.l_cup_name.setText(name)
            for lab in (self.l_cup_current, self.l_cup_name):
                lab.setToolTip(tip)

    def _fit_left(self) -> None:
        """The left side bar at its minimum width, fixed (the widest of Column, Stage and the beam monitor);
        again whenever its layout changes (_MinimumWidth)."""
        self._left_fit.fit(self.left)

    def _install_monitor(self) -> None:
        from ..gui.scanmonitor import ScanMonitorWidget

        app = self.app
        mc, d = app.config.monitor, app.config.daq
        self.monitor = ScanMonitorWidget(app.scan_tap, mc.resolution, mc.retention_s, mc.fade,
                                         on_settings=app.set_monitor_settings,
                                         orientation=(d.invert_x, d.invert_y, d.swap_xy))
        self.monitor_box.layout().addWidget(self.monitor)

    def _pick_started(self) -> None:
        """A marker pick (lithography alignment) waits: the SEM tab forward (the pick is there)."""
        if self.tabs.currentWidget() is not self._pages["sem"]:
            self.show_tab("sem")

    def teardown(self) -> bool:
        """Close the subsystems (False: one refused, e.g. unsaved data kept)."""
        for key in ("litho", "eds", "sem"):
            h = self.hosts.get(key)
            if h is not None and h.window is not None and not h.window.close():
                return False
        if self.hw_debug is not None:
            self.hw_debug.reject()
        self.b_release.detach()
        self.log.unfollow_all()
        for h in self.hosts.values():
            for m in h.menus:
                self.menuBar().removeAction(m.menuAction())
            for a in h.file_actions:
                self.m_file.removeAction(a)
            for w in h.moved:
                w.deleteLater()
            if h.window is not None:
                h.window.deleteLater()
        self.hosts.clear()
        for w in self._filled:
            w.setParent(None)
            w.deleteLater()
        self._filled.clear()
        for box in (self.spectrum_box,):
            while box.layout().count():
                box.layout().takeAt(0)
        self.live_spectrum = None
        if self.mic is not None:
            self.mic.close()
            self.mic.deleteLater()
            self.mic = None
        if self.monitor is not None:
            self.monitor.stop()
            self.monitor.deleteLater()
            self.monitor = None
        lv = self.left.layout()  # Release Beam Blanker back under the panel (it outlives the Column group)
        lv.insertWidget(lv.indexOf(self.left_panel) + 1, self.b_release)
        pl = self.left_panel.layout()
        while pl.count():
            w = pl.takeAt(0).widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        for lab in getattr(self, "_mic_status", []):
            self.statusBar().removeWidget(lab)
            lab.deleteLater()
        self._mic_status = []
        for a in getattr(self, "_mic_actions", []):
            self.m_hardware.removeAction(a)
        self._mic_actions = []
        return True

    def window_of(self, key: str):
        h = self.hosts.get(key)
        return None if h is None else h.window

    @property
    def sem(self):
        return self.window_of("sem")

    @property
    def eds(self):
        return self.window_of("eds")

    @property
    def litho(self):
        return self.window_of("litho")

    def show_tab(self, key: str):
        """Bring the tab of *key* forward (the window shown)."""
        for i, (k, _t) in enumerate(TABS):
            if k == key:
                self.tabs.setCurrentIndex(i)
        self.bring_up()
        return self.window_of(key)

    def show_microscope(self):
        self.left_dock.show()
        self.left_dock.raise_()
        self.bring_up()
        return self.mic

    def sem_for_litho(self):
        """The SEM window the lithography picks markers in: the SEM tab's, brought forward."""
        sem = self.sem
        if sem is None:
            return None
        self._pick_started()
        return sem

    def bring_up(self) -> None:
        self.show()
        self.setWindowState(self.windowState() & ~QtCore.Qt.WindowMinimized)
        self.raise_()
        self.activateWindow()

    def active_key(self) -> str:
        return TABS[max(0, self.tabs.currentIndex())][0]

    def _activate(self) -> None:
        key = self.active_key()
        for k, h in self.hosts.items():
            h.set_active(k == key)
        h = self.hosts.get(key)
        if h is not None and h.right is not None:
            self.right_stack.setCurrentWidget(h.right)
            self.right_dock.setWindowTitle(f"{dict(TABS)[key]} settings")

    # ------------------------------------------------------------------ emergency stop
    def stop_everything(self) -> list:
        """Esc: stop the stage (every axis), a running schedule, EDS acquisitions, the SEM scan;
        cancel marker picks.  Returns what was told to stop."""
        done = []

        def attempt(what, fn):
            try:
                fn()
                done.append(what)
            except Exception as e:  # noqa: BLE001 - the others still stop
                self.notify(f"STOP {what}: {type(e).__name__}: {e}")

        if self.mic is not None:
            attempt("stage", self.mic.stop_all)
        else:
            st = getattr(self.app.backend.microscope, "stage", None) if self.app.backend.microscope else None
            if st is not None:
                attempt("stage", st.stop)
        lw = self.litho
        if lw is not None:
            attempt("lithography", lambda: (lw.stop_pick(), lw.abort()))
        ew = self.eds
        if ew is not None:
            attempt("EDS", ew.stop)
        sw = self.sem
        tuner = getattr(sw, "autotune", None) if sw is not None else None
        if tuner is not None and tuner.busy:
            attempt("auto function", tuner.cancel)
        if sw is not None:
            attempt("SEM scan", lambda: (sw.cancel_pick(), sw.cancel_abc_resume(), sw.engine.stop()))
        elif self.app.backend.engine is not None:
            attempt("SEM scan", self.app.backend.engine.stop)
        self.notify("STOP (Esc): " + (", ".join(done) or "nothing to stop"))
        self.statusBar().showMessage("STOP: " + ", ".join(done), 5000)
        return done

    # ------------------------------------------------------------------ fonts / layout
    def _uniform_font(self) -> None:
        """One font size everywhere (the system's application font): explicit sizes of moved widgets go
        back to it – except widgets marked ``keep_font`` (the stage readouts, the big buttons)."""
        pt = QtWidgets.QApplication.instance().font().pointSizeF()
        for w in self.findChildren(QtWidgets.QWidget):
            if w.property("keep_font"):
                continue
            if w.testAttribute(QtCore.Qt.WA_SetFont):
                f = QtGui.QFont(w.font())
                if f.pointSizeF() != pt:
                    f.setPointSizeF(pt)
                    w.setFont(f)

    def _qsettings(self) -> QtCore.QSettings | None:
        if not self.settings_path:
            return None
        return QtCore.QSettings(self.settings_path, QtCore.QSettings.IniFormat)

    def save_layout(self) -> None:
        s = self._qsettings()
        if s is None:
            return
        s.setValue("geometry", self.saveGeometry())
        s.setValue("state", self.saveState(self.STATE_VERSION))
        s.setValue("tab", self.tabs.currentIndex())
        s.sync()

    def restore_layout(self) -> bool:
        s = self._qsettings()
        if s is None or not os.path.exists(self.settings_path):
            self.default_layout()
            return False
        ok = False
        g = s.value("geometry")
        if g is not None:
            ok = self.restoreGeometry(g)
        st = s.value("state")
        if st is not None:
            ok = self.restoreState(st, self.STATE_VERSION) and ok
        try:
            self.tabs.setCurrentIndex(int(s.value("tab", 0)))
        except (TypeError, ValueError):
            pass
        if not ok:
            self.default_layout()
        return ok

    def default_layout(self) -> None:
        """Left 340 px, right 420 px, bottom 230 px (messages | data | spectrum) on the available screen."""
        for d in (self.left_dock, self.right_dock, self.bottom_dock):
            d.setFloating(False)
            d.show()
        self.addDockWidget(QtCore.Qt.LeftDockWidgetArea, self.left_dock)
        self.addDockWidget(QtCore.Qt.RightDockWidgetArea, self.right_dock)
        self.addDockWidget(QtCore.Qt.BottomDockWidgetArea, self.bottom_dock)
        # the bottom bar under the centre only: the corners stay the side bars
        self.setCorner(QtCore.Qt.BottomLeftCorner, QtCore.Qt.LeftDockWidgetArea)
        self.setCorner(QtCore.Qt.BottomRightCorner, QtCore.Qt.RightDockWidgetArea)
        self.resizeDocks([self.left_dock, self.right_dock], [340, 420], QtCore.Qt.Horizontal)
        self.resizeDocks([self.bottom_dock], [230], QtCore.Qt.Vertical)
        w = max(900, self.width() - 760)
        self.bottom_split.setSizes([int(w * 0.55), int(w * 0.45)])

    def reset_layout(self) -> None:
        self.default_layout()

    # ------------------------------------------------------------------ closing
    def closeEvent(self, ev):  # noqa: N802
        """Closing shuts easyEBL down (it asks first; declined: the window stays)."""
        self.save_layout()
        if self.app.closing:
            return super().closeEvent(ev)
        ev.ignore()
        QtCore.QTimer.singleShot(0, self.app.shutdown)
