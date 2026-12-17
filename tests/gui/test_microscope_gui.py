"""Microscope window and its wiring into SEM imaging and EDS (simulator, offscreen Qt)."""
import json
import os
import time

import pytest

pytest.importorskip("PySide6")
pytestmark = pytest.mark.gui

from easyebl.core import FieldCalibration  # noqa: E402
from easyebl.hal import DAQConfig, DAQManager, SimParams, SimulatedBackend  # noqa: E402
from easyebl.imaging.engine import EngineOptions, ImagingEngine  # noqa: E402
from easyebl.microscope import MicroscopeLink, SEMControl, StageControl  # noqa: E402
from easyebl.microscope.bundle import MicroscopeBundle  # noqa: E402
from easyebl.microscope.s3000.focus_wd import focus_for_wd  # noqa: E402
from easyebl.microscope.settings import MicroscopeSettings  # noqa: E402
from PySide6 import QtCore, QtGui, QtWidgets  # noqa: E402
from easyebl.microscope.gui import MoveDialog  # noqa: E402


@pytest.fixture
def bundle(tmp_path):
    link = MicroscopeLink.simulated(command_delay_s=0.01)
    sem = SEMControl(link, polling=False)
    stage = StageControl(link, polling=False)
    sem.refresh().result(10)
    stage.refresh().result(10)
    b = MicroscopeBundle(link, sem, stage, MicroscopeSettings(path=str(tmp_path / "mic.json")))
    yield b
    b.close()


def test_microscope_window(qtbot, bundle):
    from easyebl.microscope.gui import MicroscopeWindow

    w = MicroscopeWindow(bundle.link, bundle.sem, bundle.stage, bundle.settings, owns_link=False)
    qtbot.addWidget(w)
    w.show()
    qtbot.waitUntil(lambda: w.mag_combo.currentText() == "×1k" and w.hv_set.value() == 20.0
                    and w.b_hv.text() == "HV OFF", timeout=3000)
    # one setting per line; the rarer ones in the Advanced window (floating, not modal)
    assert not w.adv.isVisible() and w.b_adv.text() == "Advanced…" and w.b_aga.text() == "AGA"
    w.b_adv.click()
    assert w.adv.isVisible() and not w.adv.isModal() and w.adv.isWindow()
    w.b_adv.click()  # again: brought to the front, still one
    assert w.adv.isVisible() and len(w.findChildren(QtWidgets.QDialog, options=QtCore.Qt.FindDirectChildrenOnly)) <= 1
    w.adv.close()
    assert not hasattr(w, "b_mag_up") and not hasattr(w, "l_hv")
    assert "CONNECTED" in w.l_link.text() and w.dro["X"].text() not in ("", "—")
    # SEM settings from the controls
    w.mag_combo.setCurrentIndex(w.mag_combo.findData(5000))
    w.mag_combo.activated.emit(w.mag_combo.currentIndex())
    w.cont.setValue(1234)
    qtbot.waitUntil(lambda: bundle.sem.magnification() == 5000 and bundle.sem.state["contrast"] == 1234, timeout=5000)
    qtbot.waitUntil(lambda: w.mag_combo.currentText() == "×5k", timeout=2000)
    # a magnification the SEM reports but the list lacks (unknown here) shows as its placeholder
    bundle.link.session.simulator.sem["MAG"] = "?"
    bundle.sem.refresh(("MAG",)).result(5)
    qtbot.waitUntil(lambda: w.mag_combo.currentIndex() == -1 and w.mag_combo.placeholderText() == "×—",
                    timeout=2000)
    bundle.link.session.simulator.sem["MAG"] = "5k"
    w.mag_combo.setCurrentIndex(w.mag_combo.findData(5000))
    w.mag_combo.activated.emit(w.mag_combo.currentIndex())
    qtbot.waitUntil(lambda: w.mag_combo.currentText() == "×5k", timeout=2000)
    w.hv_set.setValue(12.5)
    w.hv_set.editingFinished.emit()  # Enter: HV is on, sent
    qtbot.waitUntil(lambda: bundle.sem.state.get("hv_setpoint_kv") == 12.5, timeout=3000)
    # readbacks changed elsewhere (the SEM panel) appear without sending anything back
    n_sent = len(bundle.link.session.simulator.received)
    c22 = focus_for_wd(22, 12.5)[0]
    bundle.link.session.simulator.sem["FOCUS C"] = str(c22)  # focused at WD 22 on the SEM panel
    bundle.sem.refresh(("FOCUS C",)).result(5)
    qtbot.waitUntil(lambda: w.focus_c.value() == c22 and abs(w.wd.value() - 22.0) < 0.01, timeout=2000)
    time.sleep(0.3)
    assert len(bundle.link.session.simulator.received) == n_sent + 1  # only the R FOCUS C read
    # stage: on its own port; no enable button
    sim = bundle.link.session.simulator
    assert not [ln for ln in sim.received if ln.startswith("#STAGE")]
    assert not bundle.stage.busy and w.positions.b_add.isEnabled()
    assert not hasattr(w, "b_enable") and not hasattr(w, "g_jog") and not hasattr(w, "jog")
    x0 = bundle.stage.positions["X"]
    assert w.dro["X"].text() == f"{x0:,.1f}"
    w.move({"X": 100.0}, relative=True, confirm=False)
    qtbot.waitUntil(lambda: abs(bundle.stage.positions["X"] - (x0 + 100.0)) <= 1.0, timeout=10000)
    qtbot.waitUntil(lambda: not bundle.stage.busy and w.motion_enabled, timeout=5000)  # S2
    # double-click on the Y readout: move to a position
    qtbot.mouseDClick(w.dro["Y"], QtCore.Qt.LeftButton)
    d = w.findChild(MoveDialog)
    assert d is not None and not d.relative() and d.value() == pytest.approx(bundle.stage.positions["Y"], abs=0.1)
    d.val.setValue(30000.0)
    d.accept()
    qtbot.waitUntil(lambda: abs(bundle.stage.positions["Y"] - 30000.0) <= 1.0, timeout=15000)
    qtbot.waitUntil(lambda: w.dro["Y"].text() == f"{bundle.stage.positions['Y']:,.1f}", timeout=2000)
    qtbot.waitUntil(lambda: not bundle.stage.busy and w.move_dialog is None, timeout=5000)
    # STOP ALL during a long (relative) move
    d = w.open_move_dialog("X")
    d.rb_rel.setChecked(True)
    assert d.value() == 0.0
    d.val.setValue(20000.0)
    d.accept()
    qtbot.waitUntil(lambda: bundle.stage.moving, timeout=5000)
    w.b_stop.click()
    qtbot.waitUntil(lambda: not bundle.stage.moving, timeout=5000)
    qtbot.waitUntil(lambda: "halted" in w.log.toPlainText() or "Halted" in w.log.toPlainText(), timeout=5000)
    qtbot.waitUntil(lambda: not bundle.stage.busy and sim.sem["STAGE"] == "OFF", timeout=5000)
    # during a move: controls greyed out, a second move refused; afterwards the SEM PC has the stage
    d = w.open_move_dialog("X")
    d.rb_rel.setChecked(True)
    d.val.setValue(3000.0)
    d.accept()
    qtbot.waitUntil(lambda: bundle.stage.moving, timeout=5000)
    qtbot.waitUntil(lambda: not w.positions.b_add.isEnabled()
                    and not w.positions.rows["Faraday cup"]["goto"].isEnabled(), timeout=2000)
    assert w.move({"X": 10}, relative=True) is None and w.open_move_dialog("X") is None
    qtbot.waitUntil(lambda: not bundle.stage.busy and sim.sem["STAGE"] == "OFF", timeout=20000)
    qtbot.waitUntil(lambda: w.positions.b_add.isEnabled(), timeout=2000)
    # stage auto-read on / off (stored)
    w.cb_poll.setChecked(True)
    assert bundle.stage.polling and bundle.settings.stage_polling is True
    w.cb_poll.setChecked(False)
    assert not bundle.stage.polling and bundle.settings.stage_polling is False
    assert "off" in w._poll_text()
    # no Read buttons or SEM-polling switch: polling does it
    assert not hasattr(w, "sem_poll")
    assert not {"Read SEM", "Read stage"} & {a.text() for a in w.findChildren(QtGui.QAction)}
    assert not hasattr(w, "raw")  # the port traffic goes to a file when the link fails
    w.close()


def test_sem_window_with_microscope(qtbot, bundle, tmp_path):
    from easyebl.imaging.sem.window import SEMWindow

    be = SimulatedBackend(DAQConfig(max_ao_rate=2e6, max_ai_aggregate_rate=2e6),
                          SimParams(realtime=True, field_size_um=100.0))
    mgr = DAQManager(be).open()
    eng = ImagingEngine(mgr, FieldCalibration(100, 10), options=EngineOptions(rate=500e3))
    eng.update(nx=128, ny=96, dwell_s=2e-6)
    bundle.tie_field([eng], sim_backend=be)
    w = SEMWindow(eng, simulated=True, microscope_bundle=bundle)
    assert w.field_scale is bundle.field_scale
    w.save_settings.folder = str(tmp_path)
    qtbot.addWidget(w)
    w.show()
    try:
        # the data bar shows the microscope readbacks
        qtbot.waitUntil(lambda: w.view.info.get("kv") == "20 kV" and w.view.info.get("wd") == "WD 15.00 mm",
                        timeout=3000)
        assert not hasattr(w, "column")
        # the mouse wheel zooms the swept range only: the column magnification stays
        from easyebl.imaging.sem.display import image_magnification
        w._update_status()
        m0 = image_magnification(w.view.info["column_mag"], w.view.info["field_um"], eng.config.width_um)
        assert m0 == pytest.approx(1000 * 100.0 / eng.config.width_um)  # ×1k at the full field
        w0 = eng.config.width_um
        w.view.zoomSteps.emit(3)
        assert eng.config.width_um == pytest.approx(w0 / 2) and bundle.sem.magnification() == 1000
        w._update_status()
        m1 = image_magnification(w.view.info["column_mag"], w.view.info["field_um"], eng.config.width_um)
        assert m1 == pytest.approx(2 * m0)
        eng.full_field()
        # the column's own magnification; the field follows
        bundle.sem.step_magnification(1)
        qtbot.waitUntil(lambda: bundle.sem.magnification() == 1200, timeout=5000)
        qtbot.waitUntil(lambda: abs(eng.calibration.field_size_um - 100.0 / 1.2) < 1e-6, timeout=3000)
        assert be.params.field_size_um == pytest.approx(100.0 / 1.2)  # the simulated SEM zooms too
        f0 = bundle.sem.state["focus_fine"]
        bundle.sem.focus(+1)
        qtbot.waitUntil(lambda: bundle.sem.state["focus_fine"] == f0 + bundle.sem.focus_step, timeout=3000)
        # a capture saves the microscope state with the image
        w.scan.b_run.click()
        qtbot.waitUntil(lambda: w.view.frame() is not None, timeout=15000)
        w.save_frame(w.view.frame(), os.path.join(str(tmp_path), "cap"))
        meta = json.loads((tmp_path / "cap.json").read_text(encoding="utf-8"))
        assert meta["microscope"]["mag"] == 1200 and meta["microscope"]["hv_kv"] == 20.0
        assert "stage_x" in meta["microscope"]
        # no separate microscope window from the SEM (the main window has the column in its side bar)
        assert not [a for a in w.findChildren(type(w.menuBar().addAction("x"))) if a.text() == "Microscope…"]
    finally:
        w.close()
        mgr.close()


def test_beam_preset_dialog(qtbot, bundle, monkeypatch):
    from PySide6 import QtWidgets

    from easyebl.microscope.gui import MicroscopeWindow
    from easyebl.microscope.settings import MicroscopeSettings

    monkeypatch.setattr(QtWidgets.QMessageBox, "question", lambda *a, **k: QtWidgets.QMessageBox.Yes)
    sim = bundle.link.session.simulator
    w = MicroscopeWindow(bundle.link, bundle.sem, bundle.stage, bundle.settings, owns_link=False)
    qtbot.addWidget(w)
    d = w.open_presets()
    assert w.open_presets() is d  # one dialog
    # save two presets from the SEM's settings
    sim.sem.update({"BEAM C": "20", "BEAM F": "30", "STG X": "2000", "STG Y": "2100", "CONT": "1000", "BRT": "1100"})
    d.save_current("imaging")
    qtbot.waitUntil(lambda: d.table.rowCount() == 1, timeout=5000)
    sim.sem.update({"BEAM C": "70", "BEAM F": "5", "STG X": "2200", "STG Y": "1900", "CONT": "3000", "BRT": "900"})
    d.save_current("EDS high current")
    qtbot.waitUntil(lambda: d.table.rowCount() == 2, timeout=5000)
    assert [p["name"] for p in bundle.settings.beam_presets] == ["imaging", "EDS high current"]
    # saved to the settings file at once
    on_disk = MicroscopeSettings.load(bundle.settings.path).beam_presets
    assert on_disk[1] == {"name": "EDS high current", "beam_coarse": 70, "beam_fine": 5, "stig_x": 2200,
                          "stig_y": 1900, "contrast": 3000, "brightness": 900}
    # rename and edit in the table; out-of-range values are refused
    d.table.item(0, 0).setText("SE imaging")
    d.table.item(0, 5).setText("1234")
    d.table.item(0, 1).setText("150")
    qtbot.wait(50)
    p0 = bundle.settings.beam_presets[0]
    assert p0["name"] == "SE imaging" and p0["contrast"] == 1234 and p0["beam_coarse"] == 20
    assert d.table.item(0, 1).text() == "20" and "0…99" in d.l_msg.text()
    d.table.item(1, 0).setText("SE imaging")  # duplicate name refused
    qtbot.wait(50)
    assert bundle.settings.beam_presets[1]["name"] == "EDS high current"
    # recall the first preset: all six settings reach the SEM
    d.table.selectRow(0)
    d.recall().result(10)
    qtbot.waitUntil(lambda: "recalled" in d.l_msg.text(), timeout=3000)
    assert (sim.sem["BEAM C"], sim.sem["BEAM F"], sim.sem["STG X"], sim.sem["STG Y"], sim.sem["CONT"],
            sim.sem["BRT"]) == ("20", "30", "2000", "2100", "1234", "1100")
    qtbot.waitUntil(lambda: w.beam_c.value() == 20 and w.cont.value() == 1234, timeout=2000)
    # reorder, overwrite from the SEM, delete
    d.table.selectRow(1)
    d.move_selected(-1)
    assert [p["name"] for p in bundle.settings.beam_presets] == ["EDS high current", "SE imaging"]
    sim.sem["BEAM C"] = "75"
    d.table.selectRow(0)
    d.update_selected()
    qtbot.waitUntil(lambda: bundle.settings.beam_presets[0]["beam_coarse"] == 75, timeout=5000)
    d.table.selectRow(1)
    d.delete_selected()
    assert [p["name"] for p in bundle.settings.beam_presets] == ["EDS high current"]
    d.close()
    w.close()


def test_stage_move_wait_dialog(qtbot, bundle):
    """Programmed moves: a modal dialog until the move ends; STOP from the dialog; a second move refused."""
    from easyebl.microscope import StageBusy
    from easyebl.microscope.movewait import StageMoveDialog, run_blocking_move

    stage = bundle.stage
    x0 = stage.positions["X"]
    pos = run_blocking_move(stage, {"X": 200.0}, relative=True)
    assert pos["X"] == pytest.approx(x0 + 200.0, abs=1.0) and not stage.busy
    assert stage.settling is None  # the move ended after the simulated X correction (settle_tol 1 µm)
    # STOP from the dialog of a move started elsewhere (e.g. a worker thread)
    fut = stage.move({"X": 20000.0}, relative=True)
    d = StageMoveDialog(stage, fut, "X by +20000 µm")
    qtbot.addWidget(d)
    d.open()
    with pytest.raises(StageBusy):
        stage.move({"Y": 10.0}, relative=True)
    qtbot.waitUntil(lambda: stage.moving, timeout=5000)
    d.b_stop.click()
    qtbot.waitUntil(lambda: fut.done(), timeout=15000)
    qtbot.waitUntil(lambda: not d.isVisible(), timeout=2000)
    assert d.stopped and d.result() == 0 and not stage.busy


@pytest.mark.parametrize("answer", ["retry", "abort"])
def test_a_failed_move_is_asked_about_in_the_stage_moving_dialog(qtbot, bundle, monkeypatch, answer):
    """Retry in the dialog: to the same place (a relative move not by its distance again); Abort: the error goes to
    the caller.  A refused target is not asked about."""
    from PySide6 import QtCore, QtWidgets

    from easyebl.microscope.movewait import StageMoveDialog, run_blocking_move
    from easyebl.microscope.s3000 import MotionError

    stage = bundle.stage
    stage.refresh(("X", "Y")).result(10)
    x0, real, fails = stage.positions["X"], stage._settle, []

    def settle(setpoints, gen):
        real(setpoints, gen)
        if not fails:  # the stage is there, the move fails all the same
            fails.append(1)
            raise MotionError("did not settle")

    monkeypatch.setattr(stage, "_settle", settle)
    seen = []

    def click():
        d = QtWidgets.QApplication.activeModalWidget()
        if isinstance(d, StageMoveDialog) and d.problem is not None:
            seen.append((d.problem, d.b_retry.isVisible(), d.b_stop.isVisible()))
            (d.b_retry if answer == "retry" else d.b_abort).click()

    t = QtCore.QTimer(interval=50, timeout=click)
    t.start()
    if answer == "retry":
        pos = run_blocking_move(stage, {"X": 300.0}, relative=True)
        assert pos["X"] == pytest.approx(x0 + 300.0, abs=1.0) and len(seen) == 1  # (there already: not moved again)
    else:
        with pytest.raises(MotionError, match="did not settle"):
            run_blocking_move(stage, {"X": 300.0}, relative=True)
        assert len(seen) == 1
    assert seen[0] == ("MotionError: did not settle", True, False) and not stage.busy
    seen.clear()
    with pytest.raises(ValueError):
        run_blocking_move(stage, {"T": 80.0})
    t.stop()
    assert not seen



def test_sem_scan_mode_is_read_back(qtbot, bundle):
    """R SCAN (answered by the S-3000 though not in its manual): the window shows the SEM's own scan mode;
    nothing is set on connect."""
    from easyebl.microscope.gui import MicroscopeWindow

    sim = bundle.link.session.simulator
    assert sim.sem["SCAN"] == "F" and bundle.sem.state.get("scan") == "F"  # read on start, not changed
    assert not any(ln.startswith("SCAN") for ln in sim.received)
    sim.sem["SCAN"] = "1"  # set on the SEM's own panel
    bundle.sem.refresh(["SCAN"]).result(10)
    w = MicroscopeWindow(bundle.link, bundle.sem, bundle.stage, bundle.settings, owns_link=False)
    qtbot.addWidget(w)
    qtbot.waitUntil(lambda: w.scan_combo.currentText() == "Slow scan 1", timeout=5000)
    w.scan_combo.setCurrentIndex(w.scan_combo.findData("2"))
    w.scan_combo.activated.emit(w.scan_combo.currentIndex())
    qtbot.waitUntil(lambda: sim.sem["SCAN"] == "2", timeout=5000)
    w.close()


def test_auto_gun_alignment_button(qtbot, bundle, monkeypatch):
    from PySide6 import QtWidgets

    from easyebl.microscope.gui import MicroscopeWindow

    sim = bundle.link.session.simulator
    w = MicroscopeWindow(bundle.link, bundle.sem, bundle.stage, bundle.settings, owns_link=False)
    qtbot.addWidget(w)
    w.confirm = True
    monkeypatch.setattr(QtWidgets.QMessageBox, "question", lambda *a, **k: QtWidgets.QMessageBox.No)
    w.b_aga.click()  # declined: nothing sent
    assert "AGA ON" not in sim.received
    monkeypatch.setattr(QtWidgets.QMessageBox, "question", lambda *a, **k: QtWidgets.QMessageBox.Yes)
    w.b_aga.click()
    qtbot.waitUntil(lambda: "AGA ON" in sim.received, timeout=5000)
    w.close()


def test_stage_positions_in_the_microscope_window(qtbot, bundle, monkeypatch):
    """The stage positions, one per line: the calibration sample and the Faraday cup (Set, Goto), then
    the user's own (Set, Goto, Rename, Delete).  X, Y only; saved at once in the shared settings."""
    from PySide6 import QtWidgets

    from easyebl.litho.module.tabs import PositionsHub
    from easyebl.litho.settings import LithoSettings
    from easyebl.microscope.gui import MicroscopeWindow

    w = MicroscopeWindow(bundle.link, bundle.sem, bundle.stage, bundle.settings, owns_link=False, confirm=False)
    qtbot.addWidget(w)
    shared = LithoSettings.shared()
    pp = w.positions
    assert pp.settings is shared
    assert [r["label"].text() for r in pp.rows.values()] == ["Calibration Position:", "Faraday Cup:",
                                                             "Stage Center:"]
    assert set(pp.rows["Faraday cup"]) == {"label", "value", "set", "goto"}  # no Rename / Delete
    assert set(pp.rows["Stage center"]) == {"label", "value", "set", "goto"}
    assert pp.rows["Stage center"]["value"].text() == "(60000.0, 25000.0)"  # to start with
    asked = []
    pp.alignRotationRequested.connect(lambda: asked.append(1))
    pp.b_align.click()  # beside Add Custom Location
    assert asked == [1] and pp.b_align.text() == "Align Rotation using Faraday Cup"
    assert pp.add_row.indexOf(pp.b_align) == pp.add_row.indexOf(pp.b_add) + 1
    x, y = bundle.stage.positions["X"], bundle.stage.positions["Y"]
    hub = []
    PositionsHub.instance().changed.connect(lambda st: hub.append(st))
    # Set: the stage's X, Y
    pp.rows["Faraday cup"]["set"].click()
    assert (shared.faraday.x, shared.faraday.y) == pytest.approx((x, y)) and hub[-1] is shared
    assert pp.rows["Faraday cup"]["value"].text() == f"({x:.1f}, {y:.1f})"
    assert LithoSettings.load(shared.path).faraday == shared.faraday  # saved
    # the custom positions' list: two lines high, also while empty
    sc = pp.custom_scroll
    h = sc.height()
    assert pp.CUSTOM_SHOWN == 2 and sc.isVisibleTo(pp) and h > 0
    # Add Custom Location: Custom1, Custom2, Custom3 at the stage's X, Y, with Rename / Delete
    pp.b_add.click()
    pp.b_add.click()
    assert sc.height() == h and sc.verticalScrollBarPolicy() == QtCore.Qt.ScrollBarAlwaysOff
    pp.b_add.click()
    assert list(pp.rows)[3:] == ["Custom1", "Custom2", "Custom3"] and set(pp.rows["Custom1"]) >= {"rename", "delete"}
    # the fixed positions always shown; the custom ones (a line each) in their own list, scrolled past
    # CUSTOM_SHOWN (2)
    assert sc.isAncestorOf(pp.rows["Custom1"]["label"]) and sc.height() == h
    assert not sc.isAncestorOf(pp.rows["Stage center"]["label"])
    assert sc.verticalScrollBarPolicy() == QtCore.Qt.ScrollBarAlwaysOn
    g = pp.custom_grid
    assert g.getItemPosition(g.indexOf(pp.rows["Custom1"]["goto"]))[:2] == (0, 3)  # one line, Goto as the fixed ones'
    assert pp.rows["Custom1"]["delete"].isVisibleTo(pp) and pp.rows["Custom1"]["delete"].text() == "✕"
    pp.delete("Custom3")
    assert sc.verticalScrollBarPolicy() == QtCore.Qt.ScrollBarAlwaysOff and sc.height() == h
    pp.rename("Custom1", "Grid")
    assert list(pp.rows)[3:] == ["Grid", "Custom2"] and pp.rows["Grid"]["label"].text() == "Grid:"
    pp.rename("Grid", "Custom2")  # taken
    assert "exists already" in pp.msg.text() and "Grid" in shared.positions()
    monkeypatch.setattr(QtWidgets.QInputDialog, "getText", lambda *a, **k: ("Spot", True))
    pp.rows["Custom2"]["rename"].click()
    assert "Spot" in shared.positions()
    # Goto: X, Y only (Z and the focus stay)
    moves = []
    w.move = lambda targets, relative=False, confirm=None: moves.append((targets, relative)) or object()
    pp.rows["Spot"]["goto"].click()
    assert moves == [({"X": pytest.approx(x), "Y": pytest.approx(y)}, False)]
    pp.rows["Spot"]["delete"].click()
    pp.delete("Grid")
    assert list(pp.rows) == ["Calibration sample", "Faraday cup", "Stage center"]
    assert [p.name for p in LithoSettings.load(shared.path).stage_positions] == ["Calibration sample", "Faraday cup",
                                                                                  "Stage center"]


def test_the_exchange_position_button(qtbot, bundle, monkeypatch):
    from easyebl.litho.module.tabs import PositionsHub
    from easyebl.litho.settings import LithoSettings
    from easyebl.microscope.gui import MicroscopeWindow

    w = MicroscopeWindow(bundle.link, bundle.sem, bundle.stage, bundle.settings, owns_link=False)
    qtbot.addWidget(w)
    w.show()
    w.confirm = True  # (as on the instrument; the simulator does not ask)
    shared, stage, b = LithoSettings.shared(), bundle.stage, w.b_exchange
    assert b.text() == "Exchange Out" and b.height() == w.b_stop.height() == w.b_stop.width()
    assert w.b_stop.text() == "" and not w.b_stop.icon().isNull() and "Esc" in w.b_stop.toolTip()
    assert w.b_exchange_in.x() > b.x() > w.b_stop.x() and abs(w.b_exchange_in.width() - b.width()) <= 1
    assert "Z 27000 µm" in b.toolTip() and not any("xchange" in n for n in w.positions.rows)
    old = dict(shared.exchange_position)
    to = {"X": 10500.0, "Y": 25500.0, "Z": 27100.0, "T": 0.0, "R": 0.0}
    try:
        shared.set_exchange_position(to)
        PositionsHub.instance().changed.emit(shared)
        assert "Z 27100 µm" in b.toolTip()
        asked = []
        monkeypatch.setattr(QtWidgets.QMessageBox, "question",
                            lambda *a, **k: asked.append(a[2]) or QtWidgets.QMessageBox.No)
        b.click()
        assert "exchange position" in asked[0] and "Z 27100 µm" in asked[0] and not stage.busy
        for mode in ("run", "focus"):  # a schedule runs
            w.set_run_lock(mode)
            assert not b.isEnabled() and w.goto_exchange() is None and len(asked) == 1
        w.set_run_lock("")
        assert b.isEnabled()
        monkeypatch.setattr(QtWidgets.QMessageBox, "question", lambda *a, **k: QtWidgets.QMessageBox.Yes)
        b.click()
        assert w.move_dialog is not None and w.move_dialog.isModal()
        qtbot.waitUntil(lambda: not b.isEnabled(), timeout=5000)
        qtbot.waitUntil(lambda: not stage.busy and w.move_dialog is None and b.isEnabled(), timeout=60000)
        assert all(stage.positions[a] == pytest.approx(v, abs=1.0) for a, v in to.items() if a != "R")
    finally:
        shared.set_exchange_position(old)
    w.close()


def test_exchange_in_moves_to_the_cup_and_says_why_not(qtbot, bundle):
    """Enabled with the beam on, the SEM free and the stage still; X, Y of the Faraday cup, Z 27000, T 0, R stays; on
    arrival exchangedIn – not after STOP."""
    from easyebl.litho.settings import LithoSettings
    from easyebl.microscope.gui import MicroscopeWindow

    w = MicroscopeWindow(bundle.link, bundle.sem, bundle.stage, bundle.settings, owns_link=False, confirm=False)
    qtbot.addWidget(w)
    w.show()
    st, shared, b, why = bundle.stage, LithoSettings.shared(), w.b_exchange_in, [""]
    st.refresh().result(10)
    old = (shared.faraday.x, shared.faraday.y)
    here = []
    w.exchangedIn.connect(lambda: here.append(dict(st.positions)))
    try:
        shared.set_position("Faraday cup", st.positions["X"] + 800.0, st.positions["Y"] + 300.0)
        assert "no SEM imaging" in w.exchange_in_problem()
        w.exchange_in_blocked = lambda: why[0]
        bundle.sem.state["hv_on"] = False
        assert "beam is off" in w.exchange_in_problem()
        bundle.sem.state["hv_on"] = True
        qtbot.waitUntil(b.isEnabled, timeout=3000)
        why[0] = "an EDS acquisition is running"
        qtbot.waitUntil(lambda: not b.isEnabled() and "EDS" in b.toolTip(), timeout=3000)
        assert w.exchange_in() is None
        why[0] = ""
        w.set_run_lock("run")
        assert not b.isEnabled()
        w.set_run_lock("")
        r = st.positions["R"]
        w.exchange_in()
        assert w.move_dialog is not None and w.move_dialog.isModal()
        qtbot.waitUntil(lambda: not b.isEnabled(), timeout=5000)
        qtbot.waitUntil(lambda: bool(here), timeout=60000)
        assert w.move_dialog is None and not st.busy
        p = here[0]
        assert (p["X"], p["Y"]) == pytest.approx((shared.faraday.x, shared.faraday.y), abs=1.0)
        assert p["Z"] == pytest.approx(27000.0, abs=1.0) and p["T"] == pytest.approx(0.0, abs=0.02)
        assert p["R"] == pytest.approx(r, abs=0.02)
        shared.set_position("Faraday cup", p["X"] + 20000.0, p["Y"])
        w.exchange_in()
        qtbot.waitUntil(lambda: st.moving, timeout=10000)
        w.stop_all()
        qtbot.waitUntil(lambda: w.move_dialog is None and not st.busy, timeout=30000)
        qtbot.wait(300)
        assert len(here) == 1
    finally:
        shared.set_position("Faraday cup", *old)
    w.close()


def test_read_all_the_r_row_and_the_move_window(qtbot, bundle):
    """Read All reads every SEM setting but the focus; Stigmation is under Advanced; R is a
    readout like the others, Auto-read and Advanced… beside it; every move from the window shows the modal Stage moving window."""
    from easyebl.microscope.gui import DRO_AXES, MicroscopeWindow

    w = MicroscopeWindow(bundle.link, bundle.sem, bundle.stage, bundle.settings, owns_link=False, confirm=False)
    qtbot.addWidget(w)
    w.show()
    assert w.stig_x.parent() is not None and w.adv.isAncestorOf(w.stig_x) and w.adv.isAncestorOf(w.b_read_all)
    assert set(w.dro) == set(DRO_AXES) == set("XYZRT")
    y = {a: w.dro[a].geometry().center().y() for a in DRO_AXES}
    assert y["X"] == y["Z"] < y["Y"] == y["T"] < y["R"] and w.dro["R"].x() == w.dro["X"].x()
    for x in (w.cb_poll, w.b_advanced):
        assert abs(x.geometry().center().y() - y["R"]) <= 2 and x.x() > w.dro["R"].geometry().right()
    sim = bundle.link.session.simulator
    n = len(sim.received)
    w.b_read_all.click()
    qtbot.waitUntil(lambda: any(t == "R SCAN" for t in sim.received[n:]), timeout=5000)
    qtbot.waitUntil(lambda: "R ROTATION" in sim.received[n:], timeout=5000)
    sent = sim.received[n:]
    assert "R HV" in sent and "R STG X" in sent and not any(t.startswith("R FOCUS") for t in sent)
    # chamber pressure and vacuum mode: under Advanced, read by Read All and while the window is open
    assert w.adv.isAncestorOf(w.pressure) and w.adv.isAncestorOf(w.vacuum)
    qtbot.waitUntil(lambda: w.pressure.text() == "< 1 Pa" and w.vacuum.text() == "High vacuum", timeout=5000)
    assert not bundle.sem.watch_vacuum
    w.b_adv.click()
    qtbot.waitUntil(lambda: bundle.sem.watch_vacuum, timeout=2000)
    for sent, shown in (("1", "1 Pa"), ("10", "10 Pa"), ("270", "270 Pa"), (">270Pa", "> 270 Pa")):
        sim.sem["VACD"] = sent
        bundle.sem.read_vacuum().result(5)
        qtbot.waitUntil(lambda: w.pressure.text() == shown, timeout=2000)
    sim.options.reports_vacuum = False  # an SEM that refuses them: said so, everything else goes on
    w.b_read_all.click()
    qtbot.waitUntil(lambda: w.pressure.text() == w.vacuum.text() == "not available", timeout=5000)
    assert "E8" in w.pressure.toolTip()
    assert bundle.link.connected and bundle.sem.refresh(("MAG",)).result(5)["mag"] == 1000
    w.adv.close()
    qtbot.waitUntil(lambda: not bundle.sem.watch_vacuum, timeout=2000)
    # Scan rotation: under Advanced, set as typed (Off: 0), locked while a schedule runs
    assert w.adv.isAncestorOf(w.rotation) and w.rotation.value() == 0 and w.rotation.minimum() == -180
    w.rotation.setValue(15)
    qtbot.waitUntil(lambda: bundle.sem.state.get("rotation") == 15, timeout=5000)
    assert sim.sem["ROTATION"] == "ON" and sim.sem["ROTATION_SET"] == "15"
    w.rotation.setValue(-5)  # negative: sent as 355°, read back as 355°, shown as −5°
    qtbot.waitUntil(lambda: bundle.sem.state.get("rotation") == 355, timeout=5000)
    assert sim.sem["ROTATION_SET"] == "355"
    bundle.sem.refresh(("ROTATION",)).result(10)
    qtbot.waitUntil(lambda: w.rotation.value() == -5, timeout=2000)
    assert w.rotation in w.column_controls()
    w.rotation.setValue(0)
    qtbot.waitUntil(lambda: sim.sem["ROTATION"] == "OFF", timeout=5000)
    # R: read in the background, moved by the same dialog, behind the Stage moving window
    bundle.stage.refresh(("R",)).result(10)
    qtbot.waitUntil(lambda: w.dro["R"].text() == f"{bundle.stage.positions['R']:.3f}", timeout=5000)
    target = round(bundle.stage.positions["R"] + 5.0, 3) % 360
    d = w.open_move_dialog("R")
    assert d.windowTitle() == "Move R" and not d.relative()
    d.val.setValue(target)
    d.accept()
    qtbot.waitUntil(lambda: w.move_dialog is not None, timeout=2000)
    assert w.move_dialog.isModal() and w.move_dialog.windowModality() == QtCore.Qt.ApplicationModal
    qtbot.waitUntil(lambda: w.move_dialog is None and not bundle.stage.busy, timeout=20000)
    assert bundle.stage.positions["R"] == pytest.approx(target, abs=0.02)
    # Goto a stage position: the same window
    x, y = bundle.stage.positions["X"], bundle.stage.positions["Y"]
    w.positions.settings.set_position("Faraday cup", x + 2000.0, y)
    w.positions.refresh()
    qtbot.waitUntil(lambda: w.positions.rows["Faraday cup"]["goto"].isEnabled(), timeout=2000)
    w.positions.rows["Faraday cup"]["goto"].click()
    qtbot.waitUntil(lambda: w.move_dialog is not None, timeout=2000)
    qtbot.waitUntil(lambda: w.move_dialog is None and not bundle.stage.busy, timeout=30000)
    w.close()


def test_the_switch_of_the_stage_correction(qtbot, bundle):
    from easyebl.microscope.correction import AxisCorrection, StageCorrection
    from easyebl.microscope.gui import MicroscopeWindow

    w = MicroscopeWindow(bundle.link, bundle.sem, bundle.stage, bundle.settings, owns_link=False)
    qtbot.addWidget(w)
    assert not w.cb_correct.isEnabled() and "not measured" in w.cb_correct.toolTip()
    bundle.stage.set_correction(StageCorrection({"X": AxisCorrection(((1000.0, 5.0, 0.0),))}))
    w = MicroscopeWindow(bundle.link, bundle.sem, bundle.stage, bundle.settings, owns_link=False)
    qtbot.addWidget(w)
    assert w.cb_correct.isEnabled() and not w.cb_correct.isChecked()  # off until switched on
    w.cb_correct.click()
    assert bundle.stage.correcting and MicroscopeSettings.load(bundle.settings.path).stage_correcting
    assert bundle.stage.positions["X"] != bundle.stage.encoder["X"]
    w.cb_correct.click()
    assert not bundle.stage.correcting and bundle.stage.positions["X"] == bundle.stage.encoder["X"]

def test_the_stage_groups_advanced_dialog(qtbot, bundle):
    from easyebl.microscope.gui import MicroscopeWindow

    w = MicroscopeWindow(bundle.link, bundle.sem, bundle.stage, bundle.settings, owns_link=False)
    qtbot.addWidget(w)
    w.show()
    d = w.advanced_dialog
    assert not d.isVisible() and not d.isModal()
    assert all(x.window() is d for x in (w.backlash, w.z_backlash, w.r_backlash, w.cb_correct)) and w.cb_poll.window() is w
    assert (w.backlash.value(), w.z_backlash.value(), w.r_backlash.value()) == (50.0, 50.0, 1.0)
    w.b_advanced.click()
    assert d.isVisible()
    w.z_backlash.setValue(80.0)
    w.backlash.setValue(200.0)
    s = MicroscopeSettings.load(bundle.settings.path)
    assert (bundle.stage.z_backlash_um, s.stage_z_backlash_um) == (80.0, 80.0)
    assert (bundle.stage.backlash_um, s.stage_backlash_um) == (200.0, 200.0)
    w.close()
    assert not d.isVisible()
