"""The easyEBL main window: tabs, side bars, bottom bar, menus / shortcuts per tab, Esc, fonts (offscreen Qt)."""
import numpy as np
import pytest

pytest.importorskip("PySide6")
pytestmark = pytest.mark.gui

from PySide6 import QtCore, QtGui, QtWidgets  # noqa: E402

from easyebl.app.config import SystemConfig  # noqa: E402


@pytest.fixture
def ui(qtbot, tmp_path, monkeypatch):
    from easyebl.app.gui import EasyEBLApp

    qapp = QtWidgets.QApplication.instance()
    monkeypatch.setattr(QtWidgets.QApplication, "quit", lambda *a: None)
    cfg = SystemConfig()
    cfg.path = str(tmp_path / "system.json")
    app = EasyEBLApp(cfg, eds_settings_path=str(tmp_path / "eds.json"), microscope_delay_s=0.01,
                     confirm=lambda title, text: True, layout_path=str(tmp_path / "main.ini"))
    app.start()
    yield app
    if not app.closing:
        lw = app.main.litho
        if lw is not None:
            lw.modified = False  # no "discard changes?" question at the end
        app.shutdown(ask=False)
    qapp.setQuitOnLastWindowClosed(True)


def _keys(action):
    return [k.toString() for k in action.shortcuts()]


def test_the_main_window_holds_every_subsystem(ui):
    mw = ui.main
    assert mw.isVisible() and not hasattr(ui, "menu") and not hasattr(ui, "tray")  # the one window
    assert [mw.tabs.tabText(i) for i in range(mw.tabs.count())] == ["SEM", "EDS", "Lithography"]
    assert mw.sem is not None and mw.eds is not None and mw.litho is not None and mw.mic is not None
    assert not mw.left.findChildren(QtWidgets.QTabWidget)  # no tab: the Column and Stage groups
    assert [mw.mic.column_box.title(), mw.mic.stage_box.title()] == ["Column", "Stage"]
    assert not {"Read SEM", "Read stage", "Read SEM in background"} & {a.text() for a in mw.m_hardware.actions()}
    assert mw.monitor is not None
    # bottom: messages | EDS live spectrum
    assert mw.bottom_split.count() == 2 and mw.bottom_split.widget(0) is mw.messages_box
    assert mw.bottom_split.widget(1) is mw.spectrum_box
    assert mw.live_spectrum is not None and mw.live_spectrum.parent() is mw.spectrum_box
    # left: the Column group (Release Beam Blanker at its bottom), the Stage group (with the stage
    # positions), the beam monitor; no toolbar; not in the Lithography's tabs
    lv = mw.left.layout()
    assert [lv.itemAt(i).widget() for i in range(lv.count())] == [mw.left_panel, mw.monitor_box]
    cl = mw.mic.column_box.layout()
    assert cl.itemAt(cl.count() - 1).widget() is mw.b_release
    # the beam monitor: the height left, the side bar's width; the two readouts above a square screen, at
    # least 256 px (1:1 at the default resolution), its status over the top-left corner, the controls in a
    # line under it
    box, mon = mw.monitor_box, mw.monitor
    QtWidgets.QApplication.processEvents()
    r = mon.screen.screen_rect()
    assert r.width() == r.height() >= mon.screen.SCREEN_PX
    assert box.width() >= mw.left.width() - 10
    assert mw.l_beam_current.geometry().bottom() < mon.geometry().top()
    assert mon.controls.geometry().top() > mon.screen.geometry().bottom()
    assert mon.l_stats.parent() is mon.screen and mon.l_stats.pos() == r.topLeft() + QtCore.QPoint(5, 4)
    assert {mon.res, mon.retention, mon.fade} <= set(mon.controls.findChildren(QtWidgets.QWidget))
    # the side bar: fixed at its minimum width
    assert mw.left.width() == mw.left.minimumWidth() == mw.left.maximumWidth()
    panel = mw.left_panel  # one panel, no scroll bar: the column, then the stage
    assert mw.mic.positions.isVisibleTo(panel) and mw.mic.mag_combo.isVisibleTo(panel)
    assert mw.mic.positions.custom_scroll.isVisibleTo(panel)  # (two lines kept for custom positions, none yet)
    assert not hasattr(mw.litho, "tab_positions")  # the stage positions are in the Stage tab only
    # the EDS Data Manager under the EDS settings (right)
    assert mw.eds.data_tabs.parent() is mw.eds_right
    # no toolbar of the main window: each tab has its own tools at its top
    assert not [tb for tb in mw.findChildren(QtWidgets.QToolBar) if tb.parent() is mw]
    assert not hasattr(mw, "b_stop")
    assert not mw.mic.isVisible()  # its panels are in the left side bar, the window itself is not shown
    # the subsystems share the backend
    assert mw.sem.engine is ui.backend.engine and mw.eds.ctrl is ui.backend.eds


def test_the_right_bar_menus_and_shortcuts_follow_the_tab(ui):
    mw = ui.main
    lw, ew = mw.litho, mw.eds
    visible = lambda: [a.text().replace("&", "") for a in mw.menuBar().actions() if a.isVisible()]  # noqa: E731
    mw.show_tab("litho")
    assert mw.right_stack.currentWidget() is mw.hosts["litho"].right
    assert "Schedule" in visible() and visible().count("File") == 1
    assert _keys(lw.a_save) == ["Ctrl+S"] and _keys(lw.a_run) == ["F5"]
    eds_save = next(a for m in mw.hosts["eds"].menus for a in m.actions() if a.text().startswith("Save selected"))
    assert eds_save.shortcuts() == []  # Ctrl+S is the lithography's while its tab is shown
    sem_f5 = [s for s in mw.hosts["sem"].shortcuts if s.key().toString() == "F5"]
    assert sem_f5 and not sem_f5[0].isEnabled()
    file_texts = lambda: [a.text() for a in mw.m_file.actions() if a.isVisible() and a.text()]  # noqa: E731
    assert not any(t.startswith("Save selected") for t in file_texts())
    mw.show_tab("eds")
    assert "Schedule" not in visible() and visible().count("File") == 1  # its File items: in the program's
    assert any(t.startswith("Save selected") for t in file_texts()) and file_texts()[-1] == "Shut down easyEBL…"
    assert eds_save.shortcuts() and lw.a_save.shortcuts() == [] and lw.a_run.shortcuts() == []
    mw.show_tab("sem")
    assert sem_f5[0].isEnabled() and lw.a_run.shortcuts() == []
    assert mw.right_stack.currentWidget() is mw.hosts["sem"].right
    assert all(tb.isVisible() for tb in mw.hosts["sem"].toolbars)
    # the embedded windows' own Close is not offered
    texts = [a.text() for m in mw.hosts["eds"].menus for a in m.actions() if a.isVisible()]
    assert "Close" not in texts


def test_esc_stops_everything(ui, qtbot):
    mw = ui.main
    stops = []
    mw.mic.stage.stop = lambda *a, **k: stops.append("stage")
    sem = mw.sem
    sem.engine.run()
    qtbot.waitUntil(lambda: sem.engine.status().state.value != "idle", timeout=5000)
    picked = []
    sem.request_pick("a mark", picked.append, targets=[(1.0, 2.0)])
    # every Esc of the subsystems is off: the main window's is the only one
    for h in mw.hosts.values():
        assert all(s.key() != QtGui.QKeySequence("Esc") for s in h.shortcuts)
    assert all(not s.isEnabled() for s in mw.mic.findChildren(QtGui.QShortcut)
               if s.key() == QtGui.QKeySequence("Esc"))
    mw.esc.activated.emit()
    assert stops == ["stage"] and picked == [None]
    # stopped: "idle", or "frozen" once a frame was done (the last image kept) – whichever, by the timing
    qtbot.waitUntil(lambda: sem.engine.status().state.value in ("idle", "frozen"), timeout=5000)
    assert sem.engine.wait_idle(5.0)
    assert "STOP (Esc): stage, lithography, EDS, SEM scan" in mw.log.toPlainText()


def test_open_shows_tabs_and_the_menu_bar(ui):
    mw = ui.main
    assert ui.open("eds") is mw.eds and mw.tabs.currentIndex() == 1
    assert ui.open("litho") is mw.litho and mw.tabs.currentIndex() == 2
    assert ui.open("microscope") is mw.mic
    for gone in ("open_window", "windows", "show_classic_menu", "menu", "tray"):
        assert not hasattr(ui, gone), gone
    # File · Hardware · [the tab's menus] · Panels · Help
    bar = [a.text().replace("&", "") for a in mw.menuBar().actions() if a.isVisible()]
    assert bar[:2] == ["File", "Hardware"] and bar[-2:] == ["Panels", "Help"]
    assert bar[2:-2] == ["Schedule", "Step", "Calibration", "View", "Stage"]  # the Lithography tab's
    mw.show_tab("sem")
    bar = [a.text().replace("&", "") for a in mw.menuBar().actions() if a.isVisible()]
    assert "Windows" not in bar and "easyEBL" not in bar
    assert mw.a_shutdown.shortcut().toString() == "Ctrl+Q"
    assert "easyEBL" in mw.about_text() and "Scan DAQ" in mw.about_text()
    # no separate windows from inside the tabs either
    texts = [a.text() for a in mw.findChildren(QtGui.QAction)]
    assert "Microscope…" not in texts and not hasattr(ui.backend.microscope, "show_window")


def test_marker_picks_bring_the_sem_tab_forward(ui):
    """The lithography's SEM window is the SEM tab's: a marker pick brings it forward; no small SEM
    view, no Calibration / Alignment pages in the bottom bar."""
    mw = ui.main
    mw.show_tab("litho")
    sem = ui._sem_for_litho()
    assert sem is mw.sem and mw.tabs.currentWidget() is mw._pages["sem"]
    assert not hasattr(mw, "sem_mini") and not hasattr(mw, "calibration_view") and not hasattr(mw, "bottom")


def test_messages_of_every_subsystem_in_one_list(ui):
    mw = ui.main
    mw.sem.notify("hello from the SEM")
    mw.litho.log("error: something failed")
    mw.eds.notify("EDS says hi")
    mw.notify("the program")
    text = mw.log.toPlainText()
    for part in ("[SEM]", "hello from the SEM", "[Lithography]", "[EDS] ", "[easyEBL]"):
        assert part in text, part
    assert mw.log.kind("error: something failed") == "error" and mw.log.kind("WARNING: x") == "warning"
    assert "#ff6b6b" in mw.log.document().toHtml().lower()  # the error in red
    mw.mic.notify("column says hi")  # the microscope's messages – not its port log
    assert "[Microscope]" in mw.log.toPlainText()


def test_status_bar_lights(ui):
    mw = ui.main
    ui.refresh_status()
    assert set(mw.status_lights) == set(mw.status_labels)
    for light in mw.status_lights.values():
        assert light.property("state") in ("ok", "sim") and "border-radius" in light.styleSheet()


def test_one_hv_button(ui):
    mic = ui.main.mic
    assert not hasattr(mic, "b_hv_on") and not hasattr(mic, "b_hv_off")
    mic._hv_button(True)
    assert mic.b_hv.text() == "HV OFF"
    mic._hv_button(False)
    assert mic.b_hv.text() == "HV ON"
    asked = []
    mic._confirmed = lambda text, fn, what: asked.append(what)
    mic.sem.state["hv_on"] = True
    mic.toggle_hv()
    mic.sem.state["hv_on"] = False
    mic.toggle_hv()
    assert asked == ["HV OFF", "HV ON"]


def test_hv_voltage_box(ui, qtbot):
    """No Set button.  HV on: the box shows the SEM's voltage; Enter / leaving it sends a new one.
    HV off: the box keeps its value, changes are not sent, HV ON switches on at it."""
    mic = ui.main.mic
    sem = mic.sem
    mic.confirm = False
    assert not hasattr(mic, "b_hv_set")
    qtbot.waitUntil(lambda: mic.hv_set.value() == 20.0, timeout=5000)  # the simulator starts on at 20 kV
    # on: edit + Enter -> sent (in the SEM's 0.1 kV steps above 10 kV)
    mic.hv_set.setValue(12.34)
    mic.hv_set.editingFinished.emit()
    assert mic.hv_set.value() == 12.3
    qtbot.waitUntil(lambda: sem.accelerating_voltage_kv() == 12.3, timeout=5000)
    # off: a modal window until the SEM reports it off; the box keeps 12.3; a change is not sent
    mic.toggle_hv()
    dlg = mic.hv_busy
    assert dlg is not None and dlg.isModal() and dlg.windowTitle() == "HV OFF"
    qtbot.waitUntil(lambda: mic.hv_busy is None, timeout=10000)
    assert dlg.finished_ok and sem.state.get("hv_on") is False and mic.b_hv.text() == "HV ON"
    assert mic.hv_set.value() == 12.3
    n = len(sem.link.session.simulator.received)
    mic.hv_set.setValue(7.5)
    mic.hv_set.editingFinished.emit()
    qtbot.wait(300)
    assert not [c for c in sem.link.session.simulator.received[n:] if c.startswith("HV ")]
    # HV ON: at the box's value, the window until it reads on
    mic.toggle_hv()
    assert mic.hv_busy is not None and mic.hv_busy.windowTitle() == "HV ON"
    qtbot.waitUntil(lambda: mic.hv_busy is None, timeout=10000)
    assert sem.state.get("hv_on") is True
    assert sem.accelerating_voltage_kv() == 7.5 and mic.hv_set.value() == 7.5


def test_hv_window_waits_for_the_readback_and_times_out(ui, qtbot, monkeypatch):
    """The command answered but HV not yet reading on: HV is read again until it does; never: the
    window gives up after HV_TIMEOUT_S."""
    import concurrent.futures

    mic = ui.main.mic
    sem = mic.sem
    mic.confirm = False
    qtbot.waitUntil(lambda: sem.state.get("hv_on") is True and mic.b_hv.text() == "HV OFF", timeout=5000)
    sim = sem.link.session.simulator
    done = concurrent.futures.Future()
    done.set_result(None)
    monkeypatch.setattr(sem, "hv_off", lambda: done)  # "answered", HV still on
    monkeypatch.setattr(mic, "HV_POLL_S", 0.2)
    monkeypatch.setattr(mic, "HV_TIMEOUT_S", 30.0)
    mic.toggle_hv()
    qtbot.wait(600)
    assert mic.hv_busy is not None
    n = len(sim.received)
    sim.sem["HV_ON"] = False  # now it is off: the next read closes the window
    qtbot.waitUntil(lambda: mic.hv_busy is None, timeout=5000)
    assert any(c.startswith("R HV") for c in sim.received[n:]) and sem.state.get("hv_on") is False
    # never reaching it: given up after the time-out
    monkeypatch.setattr(sem, "hv_on", lambda kv=None: done)
    monkeypatch.setattr(mic, "HV_TIMEOUT_S", 0.5)
    mic.toggle_hv()
    dlg = mic.hv_busy
    qtbot.waitUntil(lambda: mic.hv_busy is None, timeout=5000)
    assert not dlg.finished_ok and sem.state.get("hv_on") is False


def test_hv_box_starts_at_30_kv_when_hv_is_off(qtbot):
    """At start: 30 kV in the box if HV is off; the SEM's voltage if it is on."""
    from easyebl.microscope import MicroscopeLink, SEMControl, StageControl
    from easyebl.microscope.gui import MicroscopeWindow

    for on, expect in ((False, 30.0), (True, 20.0)):
        link = MicroscopeLink.simulated(command_delay_s=0.0)
        sim = link.session.simulator
        sim.sem["HV_ON"] = on
        if not on:
            sim.sem["HV"] = "OFF"
        sem, stage = SEMControl(link, polling=False), StageControl(link, polling=False)
        sem.refresh().result(10)
        w = MicroscopeWindow(link, sem, stage, owns_link=True)
        qtbot.addWidget(w)
        w._sync_all()
        assert w.hv_set.value() == expect, on
        w.close()


def test_one_font_size_everywhere(ui):
    """The system's application font everywhere, except the widgets marked keep_font (the stage readouts,
    Read All, Release Beam Blanker)."""
    mw = ui.main
    pt = QtWidgets.QApplication.instance().font().pointSizeF()
    for w in mw.findChildren(QtWidgets.QWidget):
        if w.property("keep_font"):
            continue
        assert "font-size" not in w.styleSheet(), w
        if w.testAttribute(QtCore.Qt.WA_SetFont):
            assert w.font().pointSizeF() == pt, (w, w.font().pointSizeF())


def test_layout_is_saved_and_restored(ui, tmp_path):
    mw = ui.main
    mw.tabs.setCurrentIndex(2)
    mw.save_layout()
    assert (tmp_path / "main.ini").exists()
    mw.tabs.setCurrentIndex(0)
    assert mw.restore_layout() and mw.tabs.currentIndex() == 2


def test_reconnect_rebuilds_the_subsystems(ui):
    mw = ui.main
    old = mw.sem
    assert ui.restart_backend(ask=False)
    assert mw.sem is not None and mw.sem is not old and mw.sem.engine is ui.backend.engine
    assert mw.tabs.count() == 3 and mw.left_panel.layout().count() == 1 and mw.bottom_split.count() == 2
    assert mw.mic.positions is not None and mw.live_spectrum.parent() is mw.spectrum_box
    assert sum(1 for a in mw.menuBar().actions() if a.text() == "&Schedule") == 1


def test_closing_the_window_shuts_easyebl_down(ui, qtbot):
    """easyEBL runs in the foreground: closing the window shuts it down (it asks first: declined,
    the window stays)."""
    mw = ui.main
    ui.confirm = lambda title, text: False  # "Shut down easyEBL?" – no
    mw.close()
    qtbot.wait(100)
    assert mw.isVisible() and not ui.closing
    ui.confirm = lambda title, text: True
    mw.close()
    qtbot.waitUntil(lambda: ui.closing, timeout=5000)
    assert not ui.backend.started


def test_auto_cb_is_the_sems_abc_with_the_scan_handed_back(ui, qtbot):
    """Auto C/B (SEM toolbar): a modal window; our scan stops – the SEM gets its scan
    back – the SEM's ABC runs (its reply ends it), the live scan resumes and Auto levels runs."""
    sem = ui.main.sem
    eng, mic = sem.engine, sem.mic
    calls = []
    real = mic.auto_brightness_contrast

    def abc():
        calls.append(eng.state.value)  # the scan when ABC is sent
        return real()

    mic.auto_brightness_contrast = abc
    eng.run()
    qtbot.waitUntil(lambda: eng.state.value == "live", timeout=10000)
    assert sem.a_acb.isEnabled()
    t = sem.auto_contrast_brightness()
    assert t is not None and sem.abc_running and not sem.abc_available
    dlg = sem.busy
    assert dlg is not None and dlg.isModal() and dlg.b_cancel is None and dlg.isVisible()
    assert sem.auto_contrast_brightness() is None  # one at a time
    qtbot.waitUntil(lambda: not sem.abc_running, timeout=30000)
    assert dlg.is_done and not dlg.isVisible() and sem.busy is None
    assert calls and calls[0] in ("idle", "frozen")  # not scanning while the SEM does ABC
    qtbot.waitUntil(lambda: eng.state.value == "live", timeout=10000)  # resumed
    qtbot.waitUntil(lambda: "auto contrast/brightness" in sem.log.toPlainText(), timeout=10000)  # Auto levels
    assert "Auto C/B: done" in ui.main.log.toPlainText()
    # Esc in its window: ABC ends, the scan stays stopped, no Auto levels
    sem.log.clear()
    sem.auto_contrast_brightness()
    qtbot.keyClick(sem.busy, QtCore.Qt.Key_Escape)
    assert sem.busy is not None and sem.busy.isVisible()  # the SEM's ABC cannot be interrupted
    qtbot.waitUntil(lambda: not sem.abc_running, timeout=30000)
    qtbot.wait(500)
    assert eng.state.value != "live" and "auto contrast/brightness" not in sem.log.toPlainText()


def test_auto_gun_alignment_and_auto_focus_wait_in_a_modal_window(ui, qtbot):
    sem = ui.main.sem
    eng, mic = sem.engine, sem.mic
    calls = []
    real = mic.alignment
    mic.alignment = lambda kind: (calls.append((kind, eng.state.value)), real(kind))[1]
    eng.run()
    qtbot.waitUntil(lambda: eng.state.value == "live", timeout=10000)
    t = ui.main.mic.b_aga  # the column's button: the same routine (no question)
    t.click()
    dlg = sem.busy
    assert dlg is not None and dlg.isModal() and dlg.b_cancel is None and sem.abc_running
    assert not sem.abc_available  # one SEM routine at a time (ABC waits)
    qtbot.waitUntil(lambda: dlg.is_done, timeout=30000)
    assert calls and calls[0][0] == "gun" and calls[0][1] in ("idle", "frozen")  # the SEM had its scan
    assert sem.busy is None and "Auto gun alignment: done" in sem.log.toPlainText()
    qtbot.waitUntil(lambda: eng.state.value == "live", timeout=10000)  # our scan again
    eng.stop()
    # our auto focus: progress, Cancel (the start values again)
    qtbot.waitUntil(lambda: sem.autotune is not None and sem.autotune.available, timeout=10000)
    fut = sem.auto_focus("fine")
    dlg = sem.busy
    assert fut is not None and dlg.b_cancel is not None and dlg.isModal()
    qtbot.keyClick(dlg, QtCore.Qt.Key_Escape)  # Esc = Cancel
    qtbot.waitUntil(lambda: fut.done(), timeout=60000)
    qtbot.waitUntil(lambda: dlg.is_done, timeout=5000)
    assert not fut.result().ok and sem.busy is None


def test_the_sems_routines_run_with_the_blanker_released(ui, qtbot):
    """ABC / AGA image with the beam: the blanker is released before the request goes out; afterwards
    our scan takes the beam again, or (no resume) the beam is blanked again."""
    sem = ui.main.sem
    eng, mic = sem.engine, sem.mic
    mgr = eng.handle.manager
    seen = []
    real_abc, real_aga = mic.auto_brightness_contrast, mic.alignment
    mic.auto_brightness_contrast = lambda: (seen.append(("abc", mgr.blanker_released)), real_abc())[1]
    mic.alignment = lambda kind: (seen.append(("aga", mgr.blanker_released)), real_aga(kind))[1]
    # AGA from a stopped scan: released for it, blanked again afterwards
    assert not mgr.blanker_released
    sem.auto_gun_alignment()
    qtbot.waitUntil(lambda: not sem.abc_running, timeout=30000)
    assert seen == [("aga", True)]
    assert not mgr.blanker_released and mgr.beam_state.blank
    # ABC from a live scan: released for it, the live scan takes the beam back
    eng.run()
    qtbot.waitUntil(lambda: eng.state.value == "live", timeout=10000)
    sem.auto_contrast_brightness()
    qtbot.waitUntil(lambda: not sem.abc_running, timeout=30000)
    assert seen[-1] == ("abc", True)
    qtbot.waitUntil(lambda: eng.state.value == "live", timeout=10000)
    assert not mgr.blanker_released
    eng.stop()
    qtbot.waitUntil(lambda: eng.state.value in ("idle", "frozen"), timeout=10000)
    # released by the user before: left released afterwards
    mgr.release_blanker()
    sem.auto_gun_alignment()
    qtbot.waitUntil(lambda: not sem.abc_running, timeout=30000)
    assert seen[-1] == ("aga", True) and mgr.blanker_released
    eng.handle.set_blank(True)  # easyEBL takes the beam again
    assert not mgr.blanker_released
    # the release fails: the routine is not sent
    n = len(seen)

    def refuse():
        raise RuntimeError("busy elsewhere")

    mgr.release_blanker = refuse
    sem.auto_contrast_brightness()
    qtbot.waitUntil(lambda: not sem.abc_running, timeout=30000)
    assert len(seen) == n
    assert "Auto C/B failed: the beam blanker could not be released – busy elsewhere" in ui.main.log.toPlainText()


def test_auto_cb_from_a_live_scan_waits_for_the_scan_to_hand_over(ui, qtbot):
    """On the real DAQ the stopped scan gives the external-scan switch back a moment after the
    stream ends: the blanker release waits for it instead of failing."""
    import time as _time

    sem = ui.main.sem
    eng, mic = sem.engine, sem.mic
    mgr = eng.handle.manager
    if not mgr.has_external_control:
        pytest.skip("no external-scan lines configured")
    real_release = eng.handle.release

    def slow_release(*res):
        if "external_control" in res:
            _time.sleep(1.0)  # the scan thread hands the switch back late
        return real_release(*res)

    eng.handle.release = slow_release
    seen = []
    real_abc = mic.auto_brightness_contrast
    mic.auto_brightness_contrast = lambda: (seen.append(mgr.blanker_released), real_abc())[1]
    eng.run()
    qtbot.waitUntil(lambda: eng.state.value == "live", timeout=10000)
    sem.auto_contrast_brightness()
    qtbot.waitUntil(lambda: not sem.abc_running, timeout=30000)
    assert seen == [True], ui.main.log.toPlainText()[-500:]
    assert "Auto C/B: done" in ui.main.log.toPlainText()
    qtbot.waitUntil(lambda: eng.state.value == "live", timeout=10000)  # our scan again
    eng.stop()


def test_a_running_schedule_locks_the_column(ui, qtbot):
    """While a schedule runs: HV, field size, magnification, focus, stigmation, beam current, presets,
    AGA and our auto focus / stigma locked (Microscope panel and SEM tab); brightness / contrast free.
    While the run asks for a focus by hand: focus and stigmation free."""
    import threading

    mw = ui.main
    lw, mic, sem = mw.litho, mw.mic, mw.sem
    qtbot.waitUntil(lambda: sem.autotune is not None and sem.autotune.available, timeout=10000)
    sem._sync_tools(sem.engine.state)
    assert not hasattr(sem, "column")  # the column is the side bar's Column tab only
    locked = mic.column_controls()
    focus = mic.focus_controls()
    free = [mic.cont, mic.bri] if hasattr(mic, "bri") else [mic.cont]
    assert all(w.isEnabled() for w in locked + focus + free) and sem.a_af.isEnabled() and sem.a_aga.isEnabled()
    lw._set_running_ui(True)
    try:
        assert lw.run_lock == "run" and mic.run_lock == "run" and sem.run_lock == "run"
        assert not any(w.isEnabled() for w in locked + focus)
        assert all(w.isEnabled() for w in free) and not mic.l_lock.isHidden()
        assert not sem.a_af.isEnabled() and not sem.a_as.isEnabled() and not sem.a_aga.isEnabled()
        sem._sync_tools(sem.engine.state)  # a later refresh keeps them locked
        assert not sem.a_af.isEnabled() and not sem.a_aga.isEnabled()
        out = {}
        threading.Thread(target=lambda: out.setdefault("ok", lw.hw.ask_focus("focus here")), daemon=True).start()
        qtbot.waitUntil(lambda: lw.hw.focus_prompt is not None, timeout=10000)
        assert mic.run_lock == "focus" and all(w.isEnabled() for w in focus)
        assert not any(w.isEnabled() for w in locked) and "focus and stigmate by hand" in mic.l_lock.text()
        lw.hw.focus_prompt.b_continue.click()
        qtbot.waitUntil(lambda: "ok" in out, timeout=10000)
        assert mic.run_lock == "run" and not any(w.isEnabled() for w in focus)
    finally:
        lw._set_running_ui(False)
    assert mic.run_lock == "" and all(w.isEnabled() for w in locked + focus) and mic.l_lock.isHidden()
    assert sem.a_af.isEnabled() and sem.a_aga.isEnabled()


def test_corrected_view_follows_the_lithography(ui):
    """The SEM tab's Corrected View: from the Lithography – greyed out when the schedule has no field size,
    the stage (STS) on by itself once it has one, each chip of the schedule (CCS) to choose from."""
    mw = ui.main
    sem, lw = mw.sem, mw.litho
    fs = lw.schedule.field_size
    lw.schedule.field_size = ""
    sem.sync_corrected_view()
    assert not sem.a_corr.isEnabled() and sem.corrected_view() is None
    lw.schedule.field_size = fs or "250 µm"
    sem.sync_corrected_view()
    assert sem.corrected_view() == "stage" and sem.a_corr.text() == "Corrected View (Stage)"
    keys = [k for k, _, _ in lw.corrected_views()["options"]]
    assert keys == ["stage"] + [f"chip:{c.name}" for c in lw.schedule.chips]
    # no field calibration: the stage axes – the S-3000's mirror turned back: no rotation shown
    m = lw.corrected_views()["options"][0][2]
    assert np.allclose(m, np.eye(2))
    # with a beam calibration the deflection's own scale / shear is taken out first (bcs = L·xcs):
    # else a turned image looks sheared; Center with stage moves by inv(B)·L·d
    from easyebl.litho.beamcal import BeamCalibration

    bc = BeamCalibration(sx=1.02, sy=0.97, shear=0.03)
    lw.beamcal = lambda condition=None: bc
    info = lw.corrected_views()
    assert np.allclose(info["options"][0][2], bc.L)
    assert np.allclose(info["stage_move"], np.diag([-1.0, 1.0]) @ bc.L)
    del lw.beamcal


def test_reconnect_from_the_hardware_menu(ui, monkeypatch):
    """Hardware → Reconnect ▸ one device or All, in place (nothing rebuilt); a light that is not connected
    reads "– Reconnect" and a click on it reconnects that device."""
    from easyebl.app.backend import ComponentStatus

    mw = ui.main
    sem_window, link = mw.sem, ui.backend.microscope.link
    assert set(mw.reconnect_actions) == {"daq", "eds", "microscope", "stage", "picoammeter"}
    calls = []
    monkeypatch.setattr(ui.backend, "reconnect", lambda k: calls.append(k) or _done())
    mw.reconnect_actions["stage"].trigger()
    assert calls == ["stage"]
    mw.a_reconnect_all.trigger()
    assert calls[1:] == ["daq", "eds", "microscope", "stage", "picoammeter"]
    st = dict(ui.backend.status())
    st["stage"] = ComponentStatus("error", "stage (COM7): not connected – Reconnect (Hardware menu)")
    mw.update_status(st, ui.config)
    assert mw.status_labels["stage"].text() == "Stage – Reconnect" and mw.status_labels["microscope"].text() == "SEM"
    mw.status_box_stage.mousePressEvent(None)
    assert calls[-1] == "stage"
    mw.status_box_microscope.mousePressEvent(None)  # connected: a click does nothing
    assert calls[-1] == "stage"
    mw.update_status(ui.backend.status(), ui.config)
    assert mw.status_labels["stage"].text() == "Stage"
    assert mw.sem is sem_window and ui.backend.microscope.link is link  # nothing rebuilt


def test_a_real_reconnect_keeps_every_window(ui, qtbot):
    mw = ui.main
    sem_window, mic = mw.sem, mw.mic
    futs = ui.reconnect()
    for k, f in futs.items():
        assert not isinstance(f, str), (k, f)
        assert f.result(30) is True, k
    qtbot.waitUntil(lambda: all(s.state in ("sim", "ok") for k, s in ui.backend.status().items()
                                if k != "eds" or s.state != "off"), timeout=10000)
    assert mw.sem is sem_window and mw.mic is mic


def _done():
    import concurrent.futures

    f = concurrent.futures.Future()
    f.set_result(True)
    return f


def test_align_rotation_in_the_stage_tab_runs_in_the_sem_tab(ui):
    """The Stage group's Align Rotation using Faraday Cup brings the SEM tab forward and starts it there (the SEM
    window's)."""
    mw = ui.main
    ui.open("litho")
    ui.open("sem")
    sem = mw.sem
    mw.show_tab("litho")
    calls = []
    sem.align_rotation = lambda: calls.append(1) or True
    pp = mw.mic.positions
    pp.b_align.click()
    assert calls == [1] and mw.tabs.currentWidget() is mw._pages["sem"]


def test_the_beam_monitor_shows_the_last_faraday_cup_reading(ui):
    """The beam monitor's orange "Last measured at Faraday cup": the Lithography's last reading in the cup
    (litho.json), with when; — before any."""
    import time as _time

    from easyebl.litho.settings import LithoSettings

    mw = ui.main
    st = LithoSettings.shared()
    st.cup_current_pa = st.cup_current_time = None
    mw.update_beam_current()
    assert mw.l_cup_current.text() == "—" and mw.l_cup_name.text() == "Last measured:"
    assert "#ffa040" in mw.l_cup_current.styleSheet()
    when = _time.mktime((2026, 12, 8, 21, 42, 0, 0, 0, -1))
    st.set_cup_current(205.0, when=when)
    mw.update_beam_current()
    assert mw.l_cup_current.text() == "205 pA" and mw.l_cup_name.text() == "Last measured (21:42, 8 Dec):"
    assert "2026-12-08 21:42:00" in mw.l_cup_current.toolTip()
    assert mw.l_cup_current.parent() is mw.monitor_box  # (a readout above the screen)
