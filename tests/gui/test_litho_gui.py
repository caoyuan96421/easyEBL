"""Lithography window (offscreen Qt): tabs, chips, step editor, schedule file, simulated runs, beam and field
calibration windows, field sizes, the calibration sample (Z_cal, WD0), chip heights (WD2), SEM mark picking, the
program's backend."""
import math
import os
import threading

import numpy as np
import pytest

pytest.importorskip("PySide6")
pytest.importorskip("gdstk")
pytestmark = pytest.mark.gui

from PySide6 import QtCore, QtGui, QtWidgets  # noqa: E402

from easyebl.app.config import SystemConfig  # noqa: E402
from easyebl.litho.beamcal import BeamCalConfig, BeamCalibration  # noqa: E402
from easyebl.litho.coords import S3000_AXES, ChipTransform  # noqa: E402
from easyebl.litho.fieldcal import Condition  # noqa: E402
from easyebl.litho.height import ChipHeight  # noqa: E402
from easyebl.litho.runner import MarkRequest, SimulatedHardware  # noqa: E402
from easyebl.litho.schedule import Chip, ColumnSetting, Exposure, Schedule  # noqa: E402
from easyebl.litho.settings import FieldSize, LithoSettings, StagePosition  # noqa: E402

ORIGIN = (5000.0, 5000.0)
ZC = 11000.0  # Z_cal of the demo's field size "250 µm" (×500, nominal WD 11 mm) …
WD0 = 11.0  # … and its nominal WD (the simulator's Z and WD)
CAL_NAME = "Calibration sample"


def _focus(wd=WD0):
    """A chip in focus at *wd* (Single height) at Z_cal."""
    return ChipHeight("constant", wd, z_um=ZC)


def _rot(deg, s=1.0):
    t = math.radians(deg)
    return s * np.array([[math.cos(t), -math.sin(t)], [math.sin(t), math.cos(t)]])


@pytest.fixture
def demo(tmp_path):
    from easyebl.litho.demo import make_demo_files

    return make_demo_files(str(tmp_path / "demo"))


@pytest.fixture
def win(qtbot, tmp_path):
    from easyebl.litho.module import LithoWindow

    hw = SimulatedHardware(_rot(0.3, 1.001), stage_noise_um=0.3, pivot=ORIGIN, start=ORIGIN,
                           beam_linear=[[1.002, 0.0], [0.0, 0.999]], beam_k=1e-7, grid_at=((2000.0, 2000.0), 60.0),
                           start_z=ZC, magnification=500, wd_mm=WD0)
    settings = LithoSettings.load(str(tmp_path / "litho.json"))
    settings.set_position(CAL_NAME, 2000.0, 2000.0)  # the grid (Z_cal: 1000 × the nominal 11 mm)
    settings.set_position("Faraday cup", 4700.0, 5000.0)  # a texture there
    w = LithoWindow(hw, settings)
    w.ask_on_close = False
    w.schedule.field_size = "250 µm"  # the schedule's field size (Z_cal 11000 µm)
    w._update_status()
    qtbot.addWidget(w)
    w.show()
    return w


def _set_height(win, name, h):
    """Chip *name*'s focus (as its Focus group would set it)."""
    win.schedule.chip(name).height = h
    win.tab_schedule.refresh()
    win.replan()


def _chip_rows(tab):
    return [it.text(0) for it in tab._items if it.kind == "chip"]


def _waits(qtbot, get, timeout=30000):
    qtbot.waitUntil(lambda: get() is not None and get().awaiting, timeout=timeout)
    return get()


def _calibration_waits(win, qtbot, timeout=30000):
    return _waits(qtbot, lambda: win.fieldcal_window, timeout)


def _stored_beamcal(win, mag=500.0, fs="250 µm"):
    win.settings.set_beamcal(BeamCalibration(condition=Condition(mag, None, WD0, fs)))


def _typed_fieldcal(st, axes, mag=500.0, fs="250 µm", rotation_mrad=0.0):
    """A typed field calibration of field size *fs* (an Exposure needs one): the nominal rotation."""
    from easyebl.litho.fieldcal import FieldCalResult

    st.fieldcals[fs] = FieldCalResult.typed_rotation(rotation_mrad, axes, Condition(float(mag), None, None, fs))


def test_window_open_edit_save_run(win, tmp_path, demo, qtbot):
    tab = win.tab_schedule
    assert not hasattr(win, "tab_chips") and win.side_dock.widget() is tab  # no Chips tab: chips are in the tree
    assert win.axes == S3000_AXES and win.view.flipped == (True, False)
    assert isinstance(win.schedule[0], ColumnSetting) and [it.kind for it in tab._items] == ["field"]
    assert not tab.b_del.isEnabled()  # the only Field setting
    tab.select(1)  # a Field setting's step: its row – the steps in their groups
    assert not tab.b_del.isEnabled() and not tab.b_up.isEnabled() and tab.editor.title.text().startswith("Field setting")
    assert [b.title() for b in tab.editor.body.findChildren(QtWidgets.QGroupBox)][:4] == [
        "Beam setting", "Beam calibration", "Field calibration", "Beam current"]

    assert win.open_schedule(demo["schedule"])
    assert len(win.schedule) == 5 and "(9 fields)" in tab.row_text(4) and tab.row_text(0) == "Field setting: 250 µm"
    assert [it.kind for it in tab._items] == ["field", "chip", "exposure"] and _chip_rows(tab) == ["Demo chip"]
    assert tab.field_combo(win.schedule.fields[0]).currentData() == "250 µm"
    x, y = win.view._patterns.getData()
    assert np.nanmin(x) == pytest.approx(4760.0, abs=0.5) and np.nanmax(x) == pytest.approx(5040.0, abs=0.5)
    assert np.nanmax(y) == pytest.approx(5040.0, abs=0.5)  # the layout in SCS around the chip origin
    x, y = win.view._other.getData()  # every layer, gray: the alignment crosses (layer 2) too
    assert np.nanmin(x) == pytest.approx(4751.0, abs=0.5) and np.nanmax(x) == pytest.approx(5049.0, abs=0.5)

    # the step editor
    tab.select(4)
    assert tab.b_del.isEnabled()
    win.replan()
    ed = tab.editor
    assert isinstance(ed.op, Exposure) and "9 field(s) of 200 µm" in ed.info.text()
    assert "Global Align in FIELD_R1C1" in ed.info.text() and "8 field(s) with a Local marker" in ed.info.text()
    boxes = {b.title().split(" (")[0]: b for b in ed.findChildren(QtWidgets.QGroupBox)}
    boxes["Local markers"].setChecked(False)
    assert not win.schedule[4].local_align and win.modified
    qtbot.waitUntil(lambda: isinstance(tab.editor.op, Exposure) and not tab.editor.op.local_align)
    win.schedule[4].local_align = True
    tab.editor.set_op(win.schedule[4])
    win.schedule[4].local_markers = [(c[0] - 45.0, c[1] + 45.0) for c in tab.editor.field_centres(win.schedule[4])]
    tab.editor.set_op(win.schedule[4])
    assert len(win.schedule[4].local_markers) == 9 and tab.editor.local_table.rowCount() == 9
    t = tab.editor.local_table
    fields = [t.item(r, 2).text() for r in range(9)]  # the field each marker is assigned to
    assert t.horizontalHeaderItem(2).text() == "Field" and fields[0] == "—"  # FIELD_R1C1: the Global Align field
    assert fields[1:] == [f"FIELD_R{r}C{c} #{3 * (r - 1) + c}" for r in (1, 2, 3) for c in (1, 2, 3)][1:]
    tol = [sp for sp in tab.editor.findChildren(QtWidgets.QDoubleSpinBox) if "agree" in sp.toolTip()]
    assert len(tol) == 1 and tol[0].value() == 0.5
    tol[0].setValue(0.3)
    assert win.schedule[4].align_tolerance_um == 0.3
    win.view.stepClicked.emit(4)
    assert tab.selected() == 4

    # save / reopen
    p = str(tmp_path / "edited.ebls.json")
    assert win.save_to(p) and not win.modified
    before = win.schedule.to_dict(str(tmp_path))
    assert win.open_schedule(p) and win.schedule.to_dict(str(tmp_path)) == before

    # run the demo (a stored beam calibration): the field size, WD0; the Exposure with Global Align (confirmed) +
    # Local markers; the stage moves in X, Y only, the focus to the chip's WD2; parked at the Faraday cup
    assert win.open_schedule(demo["schedule"])
    win.schedule[1].mode = "stored"
    win.schedule[3].mode, win.schedule[3].current_pa = "typed", 100.0  # no Faraday cup here: the typed current
    _stored_beamcal(win)
    _typed_fieldcal(win.settings, win.axes)
    win.replan()
    _set_height(win, "Demo chip", ChipHeight("constant", wd_mm=11.3, z_um=ZC))
    win.hw.stage = win.hw.readback = np.array(ORIGIN)
    win.hw.stage_noise = 0.0
    win.hw.calls.clear()
    assert win.run(confirm=False), win.run_problems(0)
    assert win.wait(30)
    assert tab.states == ["done"] * 5, win.log_box.toPlainText()
    assert len(win.hw.exposures) == 9 and "9 of 9 field(s) exposed" in tab._item_of_step(4).toolTip(0)
    # the written pattern: every field filled solid
    v = win.view
    assert len(v.written) == 9 and all(f == 1.0 for f in v.written.values())
    win.replan()
    assert v.filled_count() > 0 and any(len(pl) for pl in v._fill_items.values())
    full = v.filled_count()
    k = next(iter(v.written))
    v.set_written(*k, 0.0)  # a field written to 0 %, then half: filled in the writing order
    v._update_fill()
    none = v.filled_count()
    v.set_written(*k, 0.5)
    v._update_fill()
    assert none < v.filled_count() < full
    # the table: the beam time in the step's row, the dose and dwell at 100 pA in the second column
    assert " – ≈ " in tab.row_text(4) and tab.tree.columnCount() == 2
    assert tab.tree.headerItem().text(1) == "Parameters"
    assert tab.row_text(4, 1) == "300 µC/cm² · 12 µs · 20 nm"  # 300 µC/cm² · (20 nm)² / 100 pA: 6 samples
    assert tab.row_text(3, 1) == tab.row_text(0, 1) == "100 pA"  # the Field setting's row: the typed current
    # 1 nA: a 1.2 µs dwell – below the minimal 5 samples: at the default 500 kS/s 5 samples (10 µs), the
    # step scaled to keep the dose (20 nm · √(10 / 1.2) = 57.7 nm, more than 2× the nominal: a warning);
    # at 2 MS/s 5 samples (2.5 µs), the step 28.9 nm
    win.schedule[3].current_pa = 1000.0
    win.replan()
    assert tab.row_text(4, 1) == "300 µC/cm² · 10 µs · 57.7 nm" and "whole samples at 0.5 MS/s, at least 5" in \
        tab._item_of_step(4).toolTip(1) and "more than 2×" in tab._item_of_step(4).toolTip(1)
    assert win.plans[4].samples == 5 and win.plans[4].step_um == pytest.approx(0.02 * math.sqrt(10 / 1.2))
    assert any("more than 2× off the nominal 20 nm" in w for w in win.plans[4].warnings)
    win.hw.output_rate = lambda: 2e6
    win.replan()
    assert tab.row_text(4, 1) == "300 µC/cm² · 2.5 µs · 28.9 nm"
    assert not any("more than 2×" in w for w in win.plans[4].warnings)
    del win.hw.output_rate
    win.schedule[3].current_pa = 100.0
    win.replan()
    win.replan()
    calls = win.hw.calls
    assert calls[0] == ("prepare",) and ("wd", 11.3) in calls  # ×500 already, Z_cal, WD
    assert ("move", 2000.0, 2000.0, ZC) not in calls and not any(c[0] == "focus" for c in calls)  # Use stored: not
    # at the calibration sample, no focus by hand
    assert all(len(c) == 3 or c[3] == ZC for c in calls if c[0] == "move") and win.hw.z == ZC  # Z stays at Z_cal
    assert calls[-1] == ("move", 4700.0, 5000.0, ZC)  # parked: the Faraday cup, at Z_cal (the focus stays)
    assert len(win.hw.measurements) == 4 + 8  # the Global Align markers twice, 8 Local markers
    assert win.chips["Demo chip"].measured and _detail(win, "Chip ").startswith("Chip Demo chip: rot")
    win.replan()
    tab.select(win.schedule.chip("Demo chip"))
    assert tab.chip_editor.l_align.text().startswith("Rot") and tab.chip_editor.b_reset.isEnabled()
    assert win.last_map is not None and "schedule finished" in win.log_box.toPlainText()
    win.reset_chip("Demo chip")
    assert "Demo chip" not in win.chips


def test_the_exchange_position_dialog(win, qtbot):
    from easyebl.litho.module.dialogs import ExchangePositionDialog

    default = {"X": 10000.0, "Y": 25000.0, "Z": 27000.0, "T": 0.0, "R": 0.0}
    assert "Exchange position…" in [a.text() for m in win.menuBar().actions() if m.text() == "St&age"
                                    for a in m.menu().actions()]
    d = win.exchange_position_dialog(exec_=False)
    assert d.value() == default and not d.b_current.isEnabled()  # (this hardware: no five axes)
    d.boxes["Z"].setValue(30000.0)
    d.reject()
    assert win.settings.exchange_position == default
    d = win.exchange_position_dialog(exec_=False)
    d.boxes["Z"].setValue(30000.0)
    d.accept()
    assert win.settings.exchange_position == dict(default, Z=30000.0)
    assert LithoSettings.load(win.settings.path).exchange_position["Z"] == 30000.0
    now = {"X": 1.0, "Y": 2.0, "Z": 3.0, "T": 4.0, "R": 365.0}
    d = ExchangePositionDialog(win.settings.exchange_position, now)
    qtbot.addWidget(d)
    d.b_current.click()
    assert d.value() == dict(now, R=5.0)
    d.b_defaults.click()
    assert d.value() == default


def test_the_stage_positions_are_drawn_and_follow_the_stage_tab(win, qtbot):
    """No Stage Positions tab here (the microscope's Stage tab edits them); a change there redraws them."""
    from easyebl.litho.module.tabs import PositionsHub

    assert not hasattr(win, "tab_positions") and not hasattr(win, "tabs")
    seen = []
    win.view.set_stage_positions = lambda ps: seen.append([p.name for p in ps])
    win.settings.add_position("Spot", 100.0, 200.0)
    PositionsHub.instance().changed.emit(win.settings)
    assert seen[-1] == [CAL_NAME, "Faraday cup", "Spot"]  # (the Stage center: the sample stage's circle)
    PositionsHub.instance().changed.emit(LithoSettings())  # another settings object: ignored
    assert len(seen) == 1


def test_editor_types_chips_and_warnings(win, demo):
    gds = Schedule.load(demo["schedule"]).exposures[0].path
    s = Schedule.from_ops([ColumnSetting(field_size="100 µm"), Exposure(chip="A", path=gds, field_placement="bbox")], chips=[Chip("A", ORIGIN, _focus())])
    win.set_schedule(s)
    assert [o.TYPE for o in win.schedule] == ["column", "beam_calibration", "field_calibration", "beam_current", "exposure"]
    ws = win.validate()
    assert any("outside the field" in w for i, w in ws if i == 4)  # 80 µm fields + crosses at ±49 in 83 µm
    assert not any("Microscope window" in w for i, w in ws if i == 0)  # a run switches to the schedule's
    assert "⚠" in win.tab_schedule.row_text(4)
    tab = win.tab_schedule
    # the field size: the combo in the Field setting's row
    tab.select(0)
    fs = tab.field_combo(win.schedule.fields[0])
    assert fs.currentData() == "100 µm" and fs.itemText(fs.findData("250 µm")) == "250 µm: ×500, WD 11 mm"
    fs.setCurrentIndex(fs.findData("250 µm"))
    assert win.schedule.field_size == "250 µm" and tab.row_text(0) == "Field setting: 250 µm"
    assert tab.editor.title.text() == "Field setting: 250 µm"
    # its Beam setting: a preset (on / off)
    col = tab.editor.subs["column"]
    combo = col.preset_combo
    assert combo.itemText(0) == "Keep as is" and combo.itemData(1) == "default"
    combo.setCurrentIndex(1)
    assert win.schedule[0].preset == "default" and win.schedule[0].beam() == "default"
    col.switch.setChecked(False)
    assert not win.schedule[0].set_beam and win.schedule[0].beam() == "" and not combo.isEnabled()
    col.switch.setChecked(True)
    # its Beam calibration (always on the calibration sample)
    ed = tab.editor.subs["beamcal"]
    assert not ed.findChildren(QtWidgets.QSpinBox)  # how it is measured: the field size's (Field sizes…)
    assert ed.auto_focus.isChecked() and ed.auto_focus.text() == "Use autofocus and auto stigmation"
    ed.auto_focus.click()
    assert win.schedule[1].auto_focus is False and win.modified
    ed.auto_focus.click()
    assert "Field sizes… → Beam calibration setting…" in " ".join(
        w.text() for w in ed.findChildren(QtWidgets.QLabel))
    assert "None stored for field size 250 µm: the step measures one" in ed.stored.text()
    # its mode: Off (identity) / Measure / Use stored
    mc = ed.mode_combo
    assert [mc.itemText(k) for k in range(mc.count())] == ["Off (identity)", "Measure", "Use stored"]
    assert mc.currentData() == "measure"
    mc.setCurrentIndex(mc.findData("stored"))
    assert win.schedule[1].mode == "stored"
    assert "the run will not start" in ed.stored.text()
    assert any("no beam calibration stored" in w for i, w in win.validate() if i == 1)
    _stored_beamcal(win)  # stored with its field size: the step uses it
    win.settings.set_beamcal(BeamCalibration(sx=1.01, condition=Condition(500.0, None, WD0, "500 µm")))  # not this
    win.replan()
    ed = tab.editor.subs["beamcal"]
    assert "Stored for field size 250 µm" in ed.stored.text() and "used, nothing measured" in ed.stored.text()
    assert not any("no beam calibration stored" in w for i, w in win.validate() if i == 1)
    ed.mode_combo.setCurrentIndex(ed.mode_combo.findData("off"))
    assert win.schedule[1].mode == "off" and "identity" in ed.stored.text()
    ed.mode_combo.setCurrentIndex(ed.mode_combo.findData("stored"))
    # its Field calibration: the same modes; a new Field setting measures, one without a step (older files) uses the stored
    fc = tab.editor.subs["fieldcal"]
    mc = fc.mode_combo
    assert [mc.itemText(k) for k in range(mc.count())] == ["Off (no rotation)", "Measure", "Use stored"]
    assert mc.currentData() == "stored" and "the run will not start" in fc.stored.text()
    assert not fc.auto_focus.isVisibleTo(fc)
    mc.setCurrentIndex(mc.findData("measure"))
    assert win.schedule[2].mode == "measure" and fc.auto_focus.isVisibleTo(fc) and fc.auto_focus.isChecked()
    fc.auto_focus.click()
    assert win.schedule[2].auto_focus is False and win.schedule[1].auto_focus is True
    win.replan()
    assert any("no stage position chosen for the field calibration" in w for i, w in win.validate() if i == 2)
    _typed_fieldcal(win.settings, win.axes, rotation_mrad=3.0)
    fc._stored_text()
    assert "rot +3.00 mrad" in fc.stored.text() and "not used: the step measures a new one" in fc.stored.text()
    mc.setCurrentIndex(mc.findData("stored"))
    assert "used, nothing measured" in fc.stored.text()
    # its Beam current: the typed value always shown; the cup's settings only when measuring
    cur = tab.editor.subs["current"]
    cur.mode_combo.setCurrentIndex(cur.mode_combo.findData("typed"))
    assert win.schedule[3].mode == "typed" and cur.current_field.isVisibleTo(cur)
    assert not cur.cup_width.isVisibleTo(cur)
    # every label of the settings starts with a capital
    texts = [w.text() for w in tab.editor.findChildren(QtWidgets.QLabel) if w.text()]
    texts += [w.text() for w in tab.editor.findChildren(QtWidgets.QCheckBox)]
    assert all(not t[0].islower() for t in texts), [t for t in texts if t[0].islower()]
    # Add: a Field setting (with its steps), a chip, an Exposure on the selected chip
    assert [a.text() for a in tab.add_menu.actions()] == ["Field setting", "Chip", "Exposure"]
    tab.select(win.schedule.exposures[0])
    tab.add_menu.actions()[2].trigger()  # Exposure, after the selected one on its chip
    assert [o.TYPE for o in win.schedule] == ["column", "beam_calibration", "field_calibration", "beam_current", "exposure", "exposure"]
    assert win.schedule[5].chip == "A" and win.schedule[5].alignment_only
    tab.add_menu.actions()[0].trigger()  # Field setting: after the selected one
    assert len(win.schedule.fields) == 2 and win.schedule.fields[1].field_size == "500 µm"
    assert [o.TYPE for o in win.schedule][6:] == ["column", "beam_calibration", "field_calibration", "beam_current"]
    assert tab.selected_obj() is win.schedule.fields[1] and tab.b_del.isEnabled()
    tab.add_menu.actions()[1].trigger()  # Chip: in the selected Field setting, at the stage, its WD not set
    c = win.schedule.fields[1].chips[0]
    assert c.name == "Chip 1" and c.origin == ORIGIN and c.height.wd_mm is None
    assert tab.chip_editor.wd_value.value() == 0.0 and tab.chip_editor.wd_value.text() == "0.0000 mm"
    assert tab.selected_obj() is c and not tab.chip_editor.isHidden() and tab.editor.isHidden()
    tab.add_menu.actions()[2].trigger()  # Exposure: on it
    assert win.schedule.exposures[-1].chip == "Chip 1" and [it.kind for it in tab._items] == [
        "field", "chip", "exposure", "exposure", "field", "chip", "exposure"]
    assert tab.row_text(10).startswith("3. Exposure")  # numbered through the schedule
    # move: an Exposure at the edge of its chip goes to the neighbouring chip
    tab.select(win.schedule.exposures[-1])
    tab.move(-1)
    assert [e.chip for e in win.schedule.exposures] == ["A", "A", "A"] and not win.schedule.fields[1].exposures
    tab.move(+1)
    assert [e.chip for e in win.schedule.exposures] == ["A", "A", "Chip 1"]
    # delete: an Exposure; a Field setting with its chips (asked first – not here); never the last one
    tab.select(win.schedule.fields[1])
    tab.delete()
    assert len(win.schedule.fields) == 1 and len(win.schedule) == 6
    tab.select(0)
    tab.delete()
    assert len(win.schedule.fields) == 1 and not tab.b_del.isEnabled()
    # chips: add, rename (the Exposures follow), move, delete (with its Exposures)
    name = win.add_chip(origin=(100.0, 100.0))
    assert name == "Chip 1" and win.schedule.chip("Chip 1").origin == (100.0, 100.0)
    tab.select(win.schedule.chip("A"))
    ce = tab.chip_editor
    ce.name.setText("B")
    ce.name.editingFinished.emit()
    assert win.schedule.exposures[0].chip == "B" and _chip_rows(tab) == ["B", "Chip 1"]
    win.move_chip("B", 10.0, -5.0)
    assert win.schedule.chip("B").origin == (5010.0, 4995.0) and "moved chip B" in win.log_box.toPlainText()
    # an Exposure of a GDS file goes to the selected chip
    tab.select(win.schedule.chip("B"))
    op = win.add_exposure_from_gds(next(e.path for e in win.schedule.exposures if e.path))
    assert op is not None and op.chip == "B" and "9 field(s)" in win.log_box.toPlainText()
    tab.select(win.schedule.chip("B"))
    tab.chip_editor.b_del.click()
    assert win.schedule.chip("B") is None and not win.schedule.exposures and _chip_rows(tab) == ["Chip 1"]
    # Schedule settings…: a dialog next to Clear Measured Current (no group in the panel)
    bar = next(lay for lay in tab.findChildren(QtWidgets.QHBoxLayout) if lay.indexOf(tab.b_clear_current) >= 0)
    assert bar.indexOf(tab.b_settings) == bar.indexOf(tab.b_clear_current) - 1
    assert tab.s_maxz.window() is tab.settings_dialog and not tab.settings_dialog.isVisible()
    assert "Schedule settings" not in [g.title() for g in tab.findChildren(QtWidgets.QGroupBox)]
    tab.s_maxz.setValue(1500.0)
    tab.s_policy.setCurrentIndex(tab.s_policy.findData("skip"))
    assert win.schedule.settings.max_z_change_um == 1500.0 and win.schedule.settings.on_out_of_field == "skip"
    assert tab.s_periodic.text() == "Use periodic error correction for XY stage" and tab.s_periodic.isChecked()
    tab.s_periodic.click()
    assert win.schedule.settings.periodic_correction is False


def test_menu_bar(win):
    menus = [a.text().replace("&", "") for a in win.menuBar().actions()]
    assert menus == ["Schedule", "Step", "Calibration", "View", "Stage"]
    cal = [a.text() for a in win.menuBar().actions()[2].menu().actions() if a.text()]
    assert cal == ["Field sizes…", "Beam delay…"]
    step = [a.text() for a in win.menuBar().actions()[1].menu().actions() if a.text()]
    assert "Add Beam calibration" not in step and "Add Chip" in step and "Add Field setting" in step
    assert not win.a_abort.isEnabled() and win.a_run.isEnabled()
    assert _detail(win, "Field size ") == "Field size 250 µm (selected): ×500, Z 11000 µm"
    win.schedule.field_size = ""
    win._update_status()
    assert _detail(win, "Field size ") == "Field size none (selected)"


def test_move_chip(win, demo, qtbot, monkeypatch):
    from easyebl.litho.module.dialogs import MoveFieldsDialog

    assert win.open_schedule(demo["schedule"])
    a = win.anchors("Demo chip")
    assert a["origin"][1] == ORIGIN and a["first"][1] == ORIGIN
    assert a["bbox"][1] == pytest.approx((4900.0, 4900.0))  # 3 × 3 fields, first at the top left in CCS; X mirrored
    assert a["bbox"][0] == "Pattern centre" and a["marker"][0] == "Selected marker"
    marks = a["marker"][1]  # every Global and Local marker of the chip
    assert marks[0][0].startswith("Step ") and " Global 1 " in marks[0][0]
    assert marks[0][1] == pytest.approx((5045.0, 4955.0))  # Global marker 1 = CCS (−45, −45)
    win.hw.stage = win.hw.readback = np.array([7000.0, 6000.0])
    d = MoveFieldsDialog(a, win.hw.stage_position(), click=(100.0, 200.0))
    qtbot.addWidget(d)
    assert d.from_buttons["origin"].isChecked() and d.to_buttons["click"].isChecked()
    assert d.value() == (-4900.0, -4800.0)
    assert d.marker.count() == len(marks) and d.from_buttons["marker"].isEnabled()
    if len(marks) > 1:  # choosing in the dropdown selects "Selected marker"
        d.marker.setCurrentIndex(1)
        assert d.from_buttons["marker"].isChecked() and d.source() == pytest.approx(marks[1][1])
        assert d.state()["marker"] == 1

    def fake_exec(dlg):
        dlg.from_buttons["bbox"].setChecked(True)
        dlg.to_buttons["stage"].setChecked(True)
        return QtWidgets.QDialog.Accepted

    monkeypatch.setattr(MoveFieldsDialog, "exec", fake_exec)
    assert win.move_chip_dialog(click=(1.0, 2.0))
    assert win.anchors("Demo chip")["bbox"][1] == pytest.approx((7000.0, 6000.0))
    assert win.schedule.chips[0].origin == pytest.approx((7100.0, 6100.0))
    win.view.contextRequested.emit(5.0, 6.0, win.mapToGlobal(win.rect().center()))
    assert [x.text() for x in win._last_menu.actions() if x.text()][:2] == ["Move stage…", "Move pattern…"]
    win._last_menu.close()


def test_move_pattern_reference_selected_on_screen(win, demo, qtbot, monkeypatch):
    """Move pattern's Select on screen: the dialog closes, a click on the plot snaps to the chip's
    polygons (Shift-click: the point itself; Esc: back as it was), then the dialog again with it."""
    from easyebl.litho.module.dialogs import MoveFieldsDialog

    assert win.open_schedule(demo["schedule"])
    win.hw.stage = win.hw.readback = np.array([7000.0, 6000.0])
    shown = []
    steps = iter(["pick", "pick", "pick", "accept"])

    def fake_exec(dlg):
        shown.append((dlg.picked, dlg.state()))
        if next(steps) == "accept":
            return QtWidgets.QDialog.Accepted
        dlg.to_buttons["stage"].setChecked(True)
        dlg.from_buttons["screen"].click()  # closes the dialog: pick on screen (also when chosen already)
        return dlg.result()

    monkeypatch.setattr(MoveFieldsDialog, "exec", fake_exec)
    assert not win.move_chip_dialog("Demo chip") and win.view.picking
    # a click near a polygon corner snaps to it (the targets: the chip's polygons, stage µm)
    k_scs = win.view._pick["scs"]
    assert len(k_scs)
    target = k_scs[0]
    px, py = win.view.getPlotItem().getViewBox().viewPixelSize()
    assert win.view.pick_at(target[0] + 2 * px, target[1] - 2 * py)
    qtbot.waitUntil(lambda: len(shown) == 2)
    assert shown[1][0] == pytest.approx(tuple(target))  # snapped (the 2nd dialog picks again at once)
    # 2nd dialog: chosen again → pick again; Shift-click takes the point itself
    qtbot.waitUntil(lambda: win.view.picking)
    assert win.view.pick_at(6000.0, 5000.0, free=True)
    qtbot.waitUntil(lambda: len(shown) == 3)
    assert shown[2][0] == (6000.0, 5000.0)
    # 3rd: pick again, then Esc: back with the last point
    qtbot.waitUntil(lambda: win.view.picking)
    win.view.pickCancelled.emit()
    qtbot.waitUntil(lambda: len(shown) == 4)
    assert shown[3][0] == (6000.0, 5000.0) and not win.view.picking
    assert shown[3][1]["from"] == "screen" and shown[3][1]["to"] == "stage"
    # accepted (fake exec): the chip moved by the stage − the picked point
    assert win.schedule.chips[0].origin == pytest.approx((ORIGIN[0] + 1000.0, ORIGIN[1] + 1000.0))


def test_move_dialog_select_on_screen_state(qtbot):
    from easyebl.litho.module.dialogs import MoveFieldsDialog

    a = {"origin": ("the chip origin", (0.0, 0.0)), "first": ("first", (10.0, 10.0))}
    d = MoveFieldsDialog(a, (100.0, 50.0))
    qtbot.addWidget(d)
    assert d.from_buttons["origin"].isChecked() and "click a point" in d.from_buttons["screen"].text()
    d.to_buttons["abs"].setChecked(True)
    d.ax.setValue(3.0)
    st = d.state()
    d.from_buttons["screen"].click()
    assert d.result() == MoveFieldsDialog.PICK
    d2 = MoveFieldsDialog(a, (100.0, 50.0), picked=(1.0, 2.0), state=st)
    qtbot.addWidget(d2)
    assert d2.from_buttons["screen"].isChecked() and "(1.00, 2.00)" in d2.from_buttons["screen"].text()
    assert d2.to_buttons["abs"].isChecked() and d2.value() == (2.0, -2.0)
    d3 = MoveFieldsDialog(a, (100.0, 50.0), state=st)  # Esc before any pick: as it was
    qtbot.addWidget(d3)
    assert d3.from_buttons["origin"].isChecked() and d3.to_buttons["abs"].isChecked()


def test_move_dialog_selected_marker_dropdown(qtbot):
    from easyebl.litho.module.dialogs import MoveFieldsDialog

    marks = [("Step 4 Global 1", (1.0, 1.0)), ("Step 4 Local 2", (5.0, 7.0))]
    a = {"origin": ("Chip origin", (0.0, 0.0)), "marker": ("Selected marker", marks)}
    d = MoveFieldsDialog(a, (10.0, 10.0))
    qtbot.addWidget(d)
    d.to_buttons["stage"].setChecked(True)
    assert d.from_buttons["origin"].isChecked() and d.marker.count() == 2
    d.marker.setCurrentIndex(1)
    assert d.from_buttons["marker"].isChecked() and d.value() == (5.0, 3.0)
    d2 = MoveFieldsDialog(a, (10.0, 10.0), state=d.state())  # reopened (Select on screen, Esc): as it was
    qtbot.addWidget(d2)
    assert d2.from_buttons["marker"].isChecked() and d2.marker.currentIndex() == 1
    empty = MoveFieldsDialog({"origin": ("Chip origin", (0.0, 0.0)), "marker": ("Selected marker", [])}, (1.0, 1.0))
    qtbot.addWidget(empty)
    assert not empty.from_buttons["marker"].isEnabled() and "(none)" in empty.from_buttons["marker"].text()


def _beam_schedule(win):
    """The fixed steps at field size "100 µm" (×1200: 83 µm on the simulator), 800 px."""
    s = Schedule.from_ops([ColumnSetting(field_size="100 µm")])
    s[3].mode = "typed"  # no Faraday cup on the simulator here
    st = win.settings
    st.set_field_sizes([FieldSize("100 µm", 1200, WD0, 0, BeamCalConfig(pixels=800))] + [f for f in st.field_sizes if f.name != "100 µm"])
    win.set_schedule(s)  # Z_cal = ZC
    return s


def _forget_beamcal(win):
    """As NaN in Field sizes… does."""
    assert win.settings.forget_beamcal(win.beamcal().condition)
    win._sizes_stored()


def test_the_fixed_steps_and_the_beam_calibration(win, qtbot):
    assert _detail(win, "Beam calibration").startswith("Beam calibration: none for 250 µm ×500")
    _beam_schedule(win)
    win.hw.stage_noise = 0.0
    assert win.run(0, stop=4)
    bw = _waits(qtbot, lambda: win.beamcal_window)
    assert bw.isVisible() and "X scale" in bw.numbers.text() and "+2" in bw.numbers.text()
    assert bw._img.image.shape == (800, 800)  # the full image, not binned
    assert "Spiral" in bw.numbers.text() and "4-fold" in bw.numbers.text()  # every third-order term
    assert bw.maps.isTabEnabled(1) and bw.maps.residual_max_um is not None  # the fit residual map
    assert win.hw.z == ZC and win.beamcal() is None  # on the calibration sample; not before Accept
    assert ("move", 2000.0, 2000.0, ZC) in win.hw.calls and ("autofocus far", 10000) in win.hw.calls
    bw.b_accept.click()
    assert not bw.isVisible()  # decided: the window closes by itself
    assert win.wait(30)
    bc = win.beamcal()
    assert bc is not None and bc.sx == pytest.approx(1.002, abs=3e-5) and bc.sy == pytest.approx(0.999, abs=3e-5)
    assert bc.condition.field_size == "100 µm" and len(LithoSettings.load(win.settings.path).beamcals) == 1  # saved
    assert win.tab_schedule.states == ["done"] * 4, win.log_box.toPlainText()
    win._update_status()
    assert _detail(win, "Beam calibration").startswith("Beam calibration: sx") and _detail(win, "WD") == "WD 11.000 mm"
    # now the schedule may run from a step after the fixed ones
    win.schedule.add_chip("A", ORIGIN, height=_focus())
    win.schedule.add(Exposure(chip="A", global_align=True, global_markers=[(0.0, 0.0), (10.0, 0.0)]))
    win.tab_schedule.refresh()
    assert win.run_problems(4) == []
    win.hw.z, win.hw.mag = ZC + 5.0, 1000.0  # Z and × moved: a run from step 4 sets them again (no problem)
    assert win.run_from_problem(4) is None
    win.hw.z, win.hw.mag = ZC, 1200.0
    _forget_beamcal(win)
    assert win.beamcal() is None and "no beam calibration" in win.run_from_problem(4)
    assert not win.run(4, confirm=False) and "cannot run from step 5" in win.log_box.toPlainText()
    # no Exposure enabled: Run does the Field setting's steps only
    win.schedule[1].mode, win.schedule[4].enabled = "off", False
    n = len(win.hw.exposures)
    assert win.run(0, confirm=False), win.run_problems(0)
    assert win.wait(30) and win.tab_schedule.states[:4] == ["done"] * 4 and len(win.hw.exposures) == n, win.log_box.toPlainText()
    win.schedule[1].mode, win.schedule[4].enabled = "measure", True
    # Discard, and Abort while it waits
    assert win.run(0, stop=4)
    _waits(qtbot, lambda: win.beamcal_window).b_discard.click()
    assert not win.beamcal_window.isVisible()
    assert win.wait(30) and win.beamcal() is None and "discarded" in win.log_box.toPlainText()
    assert win.run(0, stop=4)
    _waits(qtbot, lambda: win.beamcal_window)
    win.abort()
    assert win.wait(30) and not win.beamcal_window.awaiting


def test_the_focus_by_hand_is_not_kept(win, qtbot):
    """No WD1: the WD focused by hand stays where the user left it – nothing is recorded or saved."""
    _beam_schedule(win)
    win.hw.refocus_wd = 11.08
    win.hw.stage_noise = 0.0
    assert win.run(0, stop=4)
    _waits(qtbot, lambda: win.beamcal_window).b_accept.click()
    assert win.wait(30)
    assert win.hw.wd == pytest.approx(11.08) and not hasattr(win.settings.calibration, "wd_mm")
    assert "WD1" not in _detail(win, "WD")


def test_a_run_sets_the_schedules_field_size(win, demo, monkeypatch):
    """No field size is selected anywhere: Run asks when the magnification or Z will change, then step 1 sets
    the schedule's (×, Z; the WD only when more than 2 mm off), then focuses (or asks for it); declined: it does not
    run.  A chip height recorded at another Z is no run problem (the Height dialog warns)."""
    assert win.open_schedule(demo["schedule"])  # field size 250 µm: ×500, Z_cal 11000 µm
    assert not any("Microscope window" in p or "selected" in p for p in win.run_problems())
    asked = []

    def answer(yes):
        def q(title, text):
            asked.append(text)
            return yes
        return q

    monkeypatch.setattr(win, "_question", answer(False))
    assert win._confirm_column(True) and not asked  # at ×500 and Z_cal already: not asked
    win.hw.mag, win.hw.z = 1200, ZC + 300.0
    assert not win._confirm_column(True)
    assert "250 µm" in asked[0] and "×500" in asked[0] and f"{ZC:.0f} µm" in asked[0] and "then focuses" in asked[0]
    win.schedule.fields[0].beamcal.auto_focus = False
    assert not win._confirm_column(True) and "asks you to focus by hand" in asked.pop()
    win.schedule.fields[0].beamcal.mode = "stored"
    assert not win._confirm_column(True) and "focus" not in asked.pop().split("µm")[-1]
    monkeypatch.setattr(win, "_question", answer(True))
    assert win._confirm_column(True) and len(asked) == 2
    # a chip height recorded at another Z than Z_cal: no run problem
    _set_height(win, "Demo chip", ChipHeight("constant", wd_mm=11.3, z_um=ZC + 40.0))
    assert not any("chip Demo chip" in p for p in win.run_problems())


def test_a_run_is_refused_while_a_chip_has_no_wd(win, demo):
    """A new chip's WD is 0 (not the field size's nominal WD): forgotten, nothing starts."""
    assert win.open_schedule(demo["schedule"])
    tab, ce = win.tab_schedule, win.tab_schedule.chip_editor
    chip = win.schedule.chip("Demo chip")
    tab.select(chip)
    ce.wd_value.setValue(0.0)
    assert chip.height.wd_mm is None and tab.item_of(chip).text(1) == "No focus (WD) set"
    assert "chip Demo chip: no focus (WD) set" in win.run_problems()
    assert not win.run(0, confirm=False) and win.runner is None and not win.hw.calls
    ce.wd_value.setValue(2.0)
    assert any("2 mm is outside 4–60 mm" in p for p in win.run_problems())
    ce.wd_value.setValue(11.2)
    assert chip.height.wd_mm == 11.2 and not any("Demo chip" in p for p in win.run_problems())
    # a map without points switched to Single height: still not set, whatever the box showed for another chip
    chip.height = ChipHeight("map")
    ce.refresh()
    ce.rb_single.setChecked(True)
    assert chip.height.wd_mm is None and ce.wd_value.value() == 0.0


def test_the_field_calibration_is_in_the_field_sizes_dialog(win, qtbot, monkeypatch):
    """Field sizes… → Field calibration setting…: kept with the field size (Save), and measured now (Save and measure)
    at its nominal WD; the result in the table and as Field calibration result…."""
    from easyebl.litho.module.dialogs import FieldCalSettingsDialog

    assert not any("Field calibration setting…" in a.text() for a in win.findChildren(QtGui.QAction))
    sizes = win.field_sizes_dialog()
    assert sizes.isVisible() and not sizes.isModal() and win.field_sizes_dialog() is sizes
    assert sizes.table.selectionModel().selectedRows()[0].row() == 1  # the schedule's: 250 µm
    assert sizes.b_fcal.isEnabled() and not sizes.b_fres.isEnabled()
    d = sizes.show_field_calibration(exec_=False)
    qtbot.addWidget(d)
    assert "Field size 250 µm" in d.findChildren(QtWidgets.QLabel)[0].text()
    assert not d.b_measure.isEnabled()  # no position chosen
    d.position.setCurrentIndex(d.position.findData("Faraday cup"))
    assert d.b_measure.isEnabled() and d.value().position == "Faraday cup"
    # the focus, as in Beam calibration setting…
    assert d.focus_mag.currentData() == 10000 and d.focus_tries.value() == 6 and d.auto_focus.isChecked()
    d.focus_tries.setValue(3)
    d.auto_focus.click()
    assert d.value().focus_iterations == 3 and d.value().auto_focus is False
    assert win.settings.field_sizes[1].fieldcal_config.focus_iterations == 6  # not saved

    def fake_exec(dlg):
        dlg.position.setCurrentIndex(dlg.position.findData("Faraday cup"))
        dlg.cfg.settle_s = 0.0
        return answer

    monkeypatch.setattr(FieldCalSettingsDialog, "exec", fake_exec)
    answer = QtWidgets.QDialog.Accepted  # Save: kept, nothing measured
    sizes.b_fcal.click()
    assert LithoSettings.load(win.settings.path).field_sizes[1].fieldcal_config.position == "Faraday cup"
    assert not win._running()
    answer = FieldCalSettingsDialog.MEASURE
    win.hw.cup_at = ((4702.0, 5001.0), 15.0)  # the cup's hole
    win.hw.stage_noise = 0.0
    _stored_beamcal(win)
    sizes.table.item(0, 2).setText("7.5")  # an edit: stored before measuring
    sizes.b_fcal.click()
    assert win.settings.field_sizes[0].wd_mm == 7.5 and sizes.running
    ok = sizes.bb.button(QtWidgets.QDialogButtonBox.Ok)
    assert not ok.isEnabled() and not sizes.b_fcal.isEnabled() and not sizes.b_bset.isEnabled()
    cw = _calibration_waits(win, qtbot)
    assert ("move", 4700.0, 5000.0, ZC) in win.hw.calls  # X, Y at Z_cal
    assert ("autofocus far", 10000) in win.hw.calls and cw.result.condition.wd_mm == pytest.approx(11.0)
    assert cw.result.position == pytest.approx((4702.0, 5001.0), abs=1.0)  # the hole at the field's center
    assert cw.banner.isHidden()
    cw.b_accept.click()
    assert win.wait(30) and win.calibration is not None
    qtbot.waitUntil(lambda: not sizes.running)
    assert ok.isEnabled() and sizes.table.item(1, sizes.C_FROM).text().startswith("Measured 20")
    assert sizes.table.item(1, sizes.C_ROT).text() == f"{win.calibration.rotation_mrad(win.axes):.4f}"
    res = sizes.show_field_result(exec_=False)
    qtbot.addWidget(res)
    assert "Scale X" in res.results.numbers.text() and res.results.table.rowCount() == 9
    assert not res.results.plot.isHidden()
    t = LithoSettings.load(win.settings.path)
    assert t.fieldcal("250 µm") is not None  # kept across sessions, the settings with the field size
    assert [f.fieldcal_config.position for f in t.field_sizes] == ["", "Faraday cup", ""]
    # typed: said so, in the table and the result
    keep = win.calibration
    sizes.table.item(1, sizes.C_ROT).setText("2")
    assert sizes.table.item(1, sizes.C_FROM).text() == "Typed"
    sizes.accept()
    assert win._open_sizes() is None and win.calibration.typed
    sizes = win.field_sizes_dialog(show=False)
    qtbot.addWidget(sizes)
    res = sizes.show_field_result(1, exec_=False)
    qtbot.addWidget(res)
    assert "Typed, not measured" in res.results.numbers.text() and res.results.plot.isHidden()
    win.settings.fieldcals["250 µm"] = keep
    win._update_status()
    assert _detail(win, "Field calibration").startswith("Field calibration: rot")
    # a wrong mirror setting: pointed to the hardware settings; Discard keeps the one in force
    keep = win.calibration
    win.hw.B = np.eye(2)
    assert win.run_field_calibration()
    cw = _calibration_waits(win, qtbot)
    assert not cw.banner.isHidden() and "Hardware → Configure" in cw.banner_text.text()
    cw.b_discard.click()
    assert win.wait(30) and win.calibration is keep
    # refused (nothing to match): Use anyway overrides
    win.hw.B = win.axes.matrix
    win.settings.find_field_size("250 µm").fieldcal_config.position = CAL_NAME  # (no cup to find in noise)
    hw = win.hw
    hw.capture_image = lambda w, px, frames=1, **kw: (np.random.default_rng(len(hw.calls)).normal(size=(px, px)),
                                                (w / px, w / px))
    assert win.run_field_calibration()
    cw = _calibration_waits(win, qtbot)
    assert cw.result.problem and cw.b_accept.text() == "Use anyway"
    cw.b_accept.click()
    assert win.wait(30) and win.calibration is cw.result and "override" in win.log_box.toPlainText()
    win.settings.fieldcals.pop("250 µm")
    win.settings.save()
    assert win.calibration is None and LithoSettings.load(win.settings.path).fieldcal("250 µm") is None
    # at another magnification: the field size's set first, then measured
    win.hw.mag = 1000.0
    assert win.run_field_calibration()
    qtbot.waitUntil(lambda: win.fieldcal_window.awaiting, timeout=30000)
    assert win.hw.mag == 500 and ("mag", 500) in win.hw.calls
    win.abort()
    assert win.wait(30)


def test_the_beam_calibration_settings_of_a_field_size(win, qtbot, monkeypatch):
    """Field sizes… → Beam calibration setting…: kept with the field size (Save), and measured now (Save and
    measure) at its nominal WD – nothing of the schedule changes."""
    from easyebl.litho.module.dialogs import BeamCalSettingsDialog

    _beam_schedule(win)
    win.hw.stage_noise = 0.0
    sizes = win.field_sizes_dialog()
    assert sizes.table.item(0, 0).text() == "100 µm" and sizes.b_bset.isEnabled()
    d = sizes.show_beam_settings(exec_=False)
    qtbot.addWidget(d)
    assert d.pixels.value() == 800 and d.image_time.text() == "≈ 1 s" and d.skip_left.value() == 20.0
    d.pixels.setValue(1000)
    assert d.image_time.text() == "≈ 2 s" and win.settings.field_sizes[0].beamcal_config.pixels == 800  # not yet
    sc = d.speed_combo
    assert [sc.itemData(k) for k in range(sc.count())] == ["Fast 1", "Fast 2", "Slow 1", "Slow 2", "Slow 3"]
    assert d.image_width.value() == 100.0
    d.image_width.setValue(80.0)
    assert d.value().image_fraction == pytest.approx(0.8)
    d.pitch.setValue(10.0)
    d.max_rms.setValue(5000.0)
    d.focus_tries.setValue(4)
    d.auto_focus.click()
    assert (d.value().pitch_um, d.value().max_rms_um, d.value().focus_iterations) == (10.0, 5.0, 4)
    assert d.value().auto_focus is False

    def fake(answer):
        def ex(dlg):
            dlg.frames.setValue(dlg.frames.value() + 1)
            return answer
        return ex

    monkeypatch.setattr(BeamCalSettingsDialog, "exec", fake(QtWidgets.QDialog.Rejected))
    sizes.b_bset.click()
    assert win.settings.field_sizes[0].beamcal_config.frames == 1
    monkeypatch.setattr(BeamCalSettingsDialog, "exec", fake(QtWidgets.QDialog.Accepted))
    sizes.b_bset.click()
    assert LithoSettings.load(win.settings.path).field_sizes[0].beamcal_config.frames == 2 and not win._running()
    before, states = win.schedule.to_dict(), list(win.tab_schedule.states)
    monkeypatch.setattr(BeamCalSettingsDialog, "exec", fake(BeamCalSettingsDialog.MEASURE))
    sizes.b_bset.click()
    bw = _waits(qtbot, lambda: win.beamcal_window)
    assert ("move", 2000.0, 2000.0, ZC) in win.hw.calls and sizes.isVisible()
    bw.b_accept.click()
    assert win.wait(30), win.log_box.toPlainText()
    qtbot.waitUntil(lambda: not sizes.running)
    assert win.beamcal() is not None and win.settings.field_sizes[0].beamcal_config.frames == 3
    assert sizes.table.item(0, sizes.C_SX).text() == f"{win.beamcal().sx:.7f}"
    assert win.schedule.to_dict() == before and win.tab_schedule.states == states
    assert "beam calibration finished" in win.log_box.toPlainText()
    # a calibration forgotten meanwhile: shown, an edit kept
    sizes.table.item(1, 2).setText("12.5")
    _forget_beamcal(win)
    assert sizes.table.item(0, sizes.C_SX).text() == "NaN" and sizes.table.item(1, 2).text() == "12.5"
    # a new field size's settings: kept with it on OK
    sizes._add_row("new", 1000, 15.0)
    sizes._set_config(3, "beam", BeamCalConfig(pixels=300))
    sizes.accept()
    assert win.settings.find_field_size("new").beamcal_config.pixels == 300


def test_the_field_sizes_dialog(win, qtbot):
    from easyebl.litho.module.tabs import PositionsHub

    d = win.field_sizes_dialog(show=False)
    qtbot.addWidget(d)
    assert d.table.rowCount() == 3 and d.table.item(1, d.C_FIELD).text() == "200"  # 100 mm at ×1 / 500
    ok = d.bb.button(QtWidgets.QDialogButtonBox.Ok)
    d.table.item(0, 1).setText("1234")  # not a magnification the SEM accepts
    assert not ok.isEnabled() and "×1234" in d.msg.text()
    d.table.item(0, 1).setText("1000")
    assert ok.isEnabled() and d.table.item(0, d.C_FIELD).text() == "100"
    d.table.item(2, 0).setText("100 µm")
    assert not ok.isEnabled() and "same name" in d.msg.text()
    d.table.item(2, 0).setText("500 µm")
    seen = []
    PositionsHub.instance().changed.connect(lambda st: seen.append(st))
    win.set_field_sizes(d.value())
    assert seen and win.settings.field_sizes[0] == FieldSize("100 µm", 1000, 7.0)
    assert LithoSettings.load(win.settings.path).field_sizes[0].magnification == 1000


def test_the_beam_current_map_is_saved_per_field_size_and_shown(win, qtbot):
    """A measured map is saved for the schedule's field size (litho.json, in %); Field sizes… shows it in
    a column and as a plot (Beam current map…); Forget drops it."""
    from easyebl.litho.currentmap import CurrentMap
    from easyebl.litho.module.dialogs import CurrentMapDialog

    fs = win.schedule.field_size
    m = CurrentMap([[0, 0], [-80, 80], [80, 80], [-80, -80], [80, -80]], [1.0, 0.95, 1.0, 1.02, 1.04], 200.0, 200.0,
                   "2026-12-04T10:00:00")
    win.sig.event.emit("beam_current_map", {"index": 2, "current_map": m})
    qtbot.waitUntil(lambda: win.settings.current_map(fs) is m)
    saved = LithoSettings.load(win.settings.path).current_map(fs)
    assert saved is not None and list(saved.ratio) == pytest.approx([1.0, 0.95, 1.0, 1.02, 1.04])
    assert saved.measured == "2026-12-04T10:00:00" and saved.field_um == 200.0
    import json

    with open(win.settings.path, encoding="utf-8") as fh:
        assert json.load(fh)["current_maps"][fs]["percent"] == pytest.approx([0.0, -5.0, 0.0, 2.0, 4.0])
    d = win.field_sizes_dialog(show=False)
    qtbot.addWidget(d)
    r = next(i for i in range(d.table.rowCount()) if d.table.item(i, 0).text() == fs)
    other = next(i for i in range(d.table.rowCount()) if i != r)
    assert d.table.item(r, d.C_MAP).text() == "-5.0 … +4.0 %" and d.table.item(other, d.C_MAP).text() == "—"
    d.table.selectRow(other)
    assert not d.b_map.isEnabled()
    d.table.selectRow(r)
    assert d.b_map.isEnabled()
    v = d.show_map(exec_=False)
    qtbot.addWidget(v)
    assert isinstance(v, CurrentMapDialog) and len(v.labels) == 5 and v.labels[1].toPlainText() == "-5.0 %"
    assert v.values.shape == (121, 121) and v.values.min() == pytest.approx(-5.0, abs=0.01)
    assert "200 pA" in v.findChildren(QtWidgets.QLabel)[0].text()
    # the colours lie where the points are, whatever pyqtgraph's default axis order is (the EDS views change it)
    import pyqtgraph as pg

    before = pg.getConfigOption("imageAxisOrder")
    try:
        for order in ("row-major", "col-major"):
            pg.setConfigOption("imageAxisOrder", order)
            w = CurrentMapDialog(m, fs)
            qtbot.addWidget(w)
            img = w.image
            for (x, y), ratio in zip(m.points_um, m.ratio):
                q = img.mapFromParent(QtCore.QPointF(float(x), float(y)))
                i, j = int(q.x()), int(q.y())
                got = img.image[j, i] if img.axisOrder == "row-major" else img.image[i, j]
                assert got == pytest.approx(100 * (ratio - 1), abs=0.2)
    finally:
        pg.setConfigOption("imageAxisOrder", before)
    d.forget_map(r)
    assert d.table.item(r, d.C_MAP).text() == "—" and fs not in d.current_maps()
    win.settings.current_maps = d.current_maps()
    assert win.settings.current_map(fs) is None


def test_the_field_placement_combo_box(win, tmp_path):
    """Exposure editor: where the field lies on the cell; the plan's stage target and the info line follow."""
    gdstk = pytest.importorskip("gdstk")
    lib = gdstk.Library(unit=1e-6, precision=1e-9)
    cell = lib.new_cell("Field_0001")
    cell.add(gdstk.rectangle((40, 60), (60, 80), layer=1), gdstk.rectangle((0, 0), (240, 200), layer=2))
    path = str(tmp_path / "small.gds")
    lib.write_gds(path)
    s = Schedule.from_ops([ColumnSetting(field_size="250 µm"), Exposure(chip="A", path=path, layers=[1])],
                          chips=[Chip("A", ORIGIN, _focus())])
    win.set_schedule(s)
    win.tab_schedule.select(4)
    fp = win.tab_schedule.editor.field_placement
    assert [fp.itemText(k) for k in range(fp.count())] == [
        "Cell center, all layers (BEAMER export)", "Cell origin as center", "Bounding-box center as center"]
    want = {"lower_left": (120.0, 100.0), "centre": (0.0, 0.0), "bbox": (50.0, 70.0)}
    for mode in ("lower_left", "centre", "bbox", "lower_left"):
        fp.setCurrentIndex(fp.findData(mode))
        assert s.exposures[0].field_placement == mode
        win.replan()
        assert win.plans[4].fields[0].centre_ccs == pytest.approx(want[mode])
        assert win._field_centres(s.exposures[0]) == [pytest.approx(want[mode])]
        assert ("centred on each cell" in win._fields_info(s.exposures[0])) is (mode == "lower_left")


def test_chip_focus_in_the_chip_editor(win, qtbot, demo):
    """A chip row opens the chip editor: Placement and Focus (Single height / Height map)."""
    assert win.open_schedule(demo["schedule"])
    tab = win.tab_schedule
    chip = win.schedule.chip("Demo chip")
    tab.select(chip)
    ce = tab.chip_editor
    assert not ce.isHidden() and tab.editor.isHidden() and tab.selected() == -1
    assert [g.title() for g in (ce.g_place, ce.g_focus)] == ["Placement", "Focus"]
    assert not [w for w in ce.findChildren(QtWidgets.QLabel) if len(w.text()) > 150]  # no long explanation
    assert ce.rb_single.isChecked() and ce.wd_value.value() == 11.0  # the demo chip: the nominal WD
    texts = [w.text() for k in (QtWidgets.QLabel, QtWidgets.QRadioButton) for w in ce.findChildren(k) if w.text()]
    assert all(not t[0].islower() for t in texts), texts
    # Single height: focused on a feature with the stage at Z_cal, Set takes the WD
    win.hw.wd = 11.3
    ce.b_set.click()
    h = chip.height
    assert h.mode == "constant" and h.wd_mm == 11.3 and h.z_um == ZC and win.modified
    assert tab.item_of(chip).text(1) == "WD 11.300 mm"
    win.replan()
    assert {f.wd for f in win.plans[4].fields} == {11.3}
    ce.wd_value.setValue(11.25)  # typed
    assert h.wd_mm == 11.25
    # Height map: three points at three stage positions (recorded in CCS), each with its WD
    ce.rb_map.setChecked(True)
    assert h.mode == "map" and ce.w_single.isHidden() and not ce.w_map.isHidden()
    for (x, y), wd in (((5000.0, 5000.0), 11.3), ((4900.0, 5000.0), 11.31), ((5000.0, 5100.0), 11.29)):
        win.hw.readback = np.array([x, y])
        win.hw.wd = wd
        ce.b_record.click()
    assert len(h.points) == 3 and h.points[1][:2] == pytest.approx((100.0, 0.0))  # X mirrored
    assert h.wd_at((0.0, 0.0)) == pytest.approx(11.3) and h.wd_at((100.0, 0.0)) == pytest.approx(11.31)
    assert tab.item_of(chip).text(1).startswith("Map 3 pts")
    wds = [f.wd for f in win._plan()[4].fields]
    assert len(set(wds)) > 1 and min(wds) > 11.0
    # Record here at the selected point: its WD again (no new point)
    ce.table.selectRow(1)
    win.hw.readback = np.array([4900.0, 5000.0])
    win.hw.wd = 11.32
    ce.b_record.click()
    assert len(h.points) == 3 and h.points[1][2] == 11.32
    # not at Z_cal (the field size's Z): recorded, with a warning (the one Z check)
    win.hw.z = ZC + 10.0
    win.hw.readback = np.array([4950.0, 5050.0])
    ce.b_record.click()
    assert len(h.points) == 4 and "not at the field size's Z 11000.0 µm" in ce.info.text() and "⚠" in ce.info.text()
    ce.table.selectRow(3)
    ce.b_pdel.click()
    win.hw.z = ZC
    ce.table.selectRow(0)
    win.hw.readback = np.array([5000.0, 5000.0])
    ce.b_record.click()
    assert len(h.points) == 3 and h.z_um == ZC and "⚠" not in ce.info.text()
    # Click & Select: a click on the plot adds a point there, at the WD in focus now
    win.hw.wd = 11.28
    ce.b_pick.click()
    assert win._picking["kind"] == "height"
    assert win.view.pick_at(4870.0, 4930.0)
    assert len(h.points) == 4 and h.points[-1][2] == 11.28 and win._picking is None
    # Go to a point: X, Y at Z_cal, the focus to its WD
    ce.table.selectRow(1)
    ce.b_go.click()
    qtbot.waitUntil(lambda: win.hw.calls[-1] == ("wd", 11.32))
    assert win.hw.calls[-2] == ("move", pytest.approx(4900.0), pytest.approx(5000.0), ZC)
    # two points are not a map: the plan warns and the exposure is refused
    _set_height(win, "Demo chip", ChipHeight("map", points=h.points[:2], z_um=ZC))
    assert any("at least 3" in w for i, w in win.validate() if i == 4)
    win.save_to(demo["schedule"])
    assert Schedule.load(demo["schedule"]).chips[0].height.points == [tuple(q) for q in h.points[:2]]
    # no WD1: a WD far from the nominal WD is no warning
    _set_height(win, "Demo chip", ChipHeight("constant", wd_mm=12.5, z_um=ZC))
    assert not any("WD2" in w or "WD1" in w for i, w in win.validate() if i == 4)
    tab.select(win.schedule.chip("Demo chip"))
    assert "WD1" not in ce.info.text() and "⚠" not in ce.info.text()


def test_every_gds_layer_is_drawn_gray(win, tmp_path):
    """The layers the Exposure does not write are drawn gray – also shapes outside its fields (in the top cell
    itself, or in cells without an exposed layer)."""
    import gdstk

    lib = gdstk.Library(unit=1e-6, precision=1e-9)
    f = lib.new_cell("F")
    f.add(gdstk.rectangle((-10, -10), (10, 10), layer=1))
    m = lib.new_cell("MARKS")  # no layer 1 in it: not a field of the Exposure
    m.add(gdstk.rectangle((300, 0), (310, 10), layer=2))
    top = lib.new_cell("TOP")
    top.add(gdstk.Reference(f, (0, 0)), gdstk.Reference(m, (0, 0)))
    top.add(gdstk.rectangle((-200, -200), (-190, -190), layer=3))  # in the top cell itself
    path = str(tmp_path / "layers.gds")
    lib.write_gds(path)
    s = Schedule.from_ops([ColumnSetting(field_size="250 µm"), Exposure(chip="A", path=path, field_placement="bbox", layers=[(1, 0)])],
                 chips=[Chip("A", ORIGIN, _focus())])
    win.set_schedule(s)
    win.replan()
    x, _ = win.view._patterns.getData()
    assert np.nanmin(x) == pytest.approx(4990.0) and np.nanmax(x) == pytest.approx(5010.0)  # layer 1: the field
    x, y = win.view._other.getData()
    assert np.nanmin(x) == pytest.approx(5000.0 - 310.0) and np.nanmax(x) == pytest.approx(5000.0 + 200.0)  # X mirrored
    assert np.nanmin(y) == pytest.approx(4800.0)
    s.exposures[0].layers = None  # every layer written: what is in no field (the top cell's own shapes) still gray
    win.replan()
    x, y = win.view._other.getData()
    assert np.nanmax(x) == pytest.approx(5000.0 + 200.0) and np.nanmin(y) == pytest.approx(4800.0)


def _detail(win, prefix: str) -> str:
    """The status bar's tooltip line starting with *prefix* (chip, field size, WD, calibrations …)."""
    return next((t for t in win.status_details if t.startswith(prefix)), "")


def _dose_gds(tmp_path, zero=False):
    """Two fields (cells A, B) of squares on layer 1 with dose factors 1.0, 1.5, 2.0 in the datatype
    (1000, 1500, 2000); *zero*: one more square of datatype 0 in A (dose 0)."""
    import gdstk

    lib = gdstk.Library(unit=1e-6, precision=1e-9)
    top = lib.new_cell("TOP")
    for k, (name, x) in enumerate((("A", 0.0), ("B", 120.0))):
        c = lib.new_cell(name)
        for j, d in enumerate((1.0, 1.5, 2.0)):
            c.add(gdstk.rectangle((-30 + 20 * j, -5), (-20 + 20 * j, 5), layer=1, datatype=int(d * 1000)))
        if zero and name == "A":
            c.add(gdstk.rectangle((-30, 20), (-20, 30), layer=1, datatype=0))
        top.add(gdstk.Reference(c, (x, 0)))
    path = str(tmp_path / "dose.gds")
    lib.write_gds(path)
    return path


def test_simulate_write_leaves_only_the_unexposed_layers_gray(win, tmp_path, qtbot):
    """The gray GDS: every layer under the coloured patterns; while Simulate write plays only the layers
    the Exposure does not write (what it writes appears as it is written, not gray beforehand)."""
    import gdstk

    lib = gdstk.Library(unit=1e-6, precision=1e-9)
    top = lib.new_cell("TOP")
    c = lib.new_cell("A")
    c.add(gdstk.rectangle((-30, -20), (30, 20), layer=1))  # written
    c.add(gdstk.rectangle((50, 50), (60, 60), layer=2))  # a mark, not written
    top.add(gdstk.Reference(c, (0, 0)))
    path = str(tmp_path / "two_layers.gds")
    lib.write_gds(path)
    s = Schedule.from_ops([ColumnSetting(field_size="250 µm"),
                           Exposure(chip="A", path=path, field_placement="bbox", step_nm=500.0, layers=[1])],
                          chips=[Chip("A", ORIGIN, _focus())])
    win.set_schedule(s)
    win.replan()
    v = win.view

    def gray():
        return [l[1] for l in v._raster_sources() if l[0] == "lines" and l[2][:3] == v._other.opts["pen"].color().getRgb()[:3]]

    assert len(gray()) == 1 and len(gray()[0]) == 8  # both rectangles
    v.sim_freeze()
    try:
        g = gray()
        assert len(g) == 1 and len(g[0]) == 4  # the mark only
    finally:
        v.sim_release()
    assert len(gray()[0]) == 8


def test_the_outlines_are_drawn_by_the_frame_buffer(win, tmp_path, qtbot):
    """The GDS outlines and patterns: drawn by the frame buffer (their items keep the data, paint
    nothing) – an image of the view; a pan shows the last image moved at once, the new one follows."""
    import gdstk
    from easyebl.litho.module.raster import RasterLayer

    lib = gdstk.Library(unit=1e-6, precision=1e-9)
    top = lib.new_cell("TOP")
    c = lib.new_cell("A")
    c.add(gdstk.rectangle((-30, -20), (30, 20), layer=1, datatype=1000))
    top.add(gdstk.Reference(c, (0, 0)))
    path = str(tmp_path / "fb.gds")
    lib.write_gds(path)
    s = Schedule.from_ops([ColumnSetting(field_size="250 µm"), Exposure(chip="A", path=path, field_placement="bbox", step_nm=500.0)],
                          chips=[Chip("A", ORIGIN, _focus())])
    win.set_schedule(s)
    win.replan()
    v = win.view
    assert isinstance(v.raster, RasterLayer)
    for it in (v._other, v._patterns, v._warn, v._selected, v._selected_warn):
        assert it.curve.flags() & QtWidgets.QGraphicsItem.ItemHasNoContents  # drawn by the frame buffer
    assert any(l[0] == "lines" and len(l[1]) for l in v._raster_sources())
    v.zoom_pattern()
    v.raster.render_now()
    qtbot.waitUntil(lambda: not v.raster.pending(), timeout=3000)
    img = v.raster._img
    assert img is not None and img.width() >= v.viewport().width()
    lit = sum(1 for y in range(0, img.height(), 2) for x in range(0, img.width(), 2) if img.pixel(x, y) >> 24)
    assert lit > 50  # the rectangle's outline in it
    # a pan: a new image of the view follows (in the background)
    n = v.raster.renders
    vb = v.getPlotItem().getViewBox()
    (x0, x1), _ = vb.viewRange()
    vb.translateBy(x=(x1 - x0) * 0.2)
    assert v.raster.pending()
    qtbot.waitUntil(lambda: v.raster.renders > n and not v.raster.pending(), timeout=3000)
    # a zoom with no paint yet (pyqtgraph sets its matrix before the next paint): the new view drawn
    before = v.raster._target()[2]
    vb.scaleBy(x=0.5, y=0.5)
    after = v.raster._target()[2]
    assert abs(after.m11()) > 1.5 * abs(before.m11())  # zoomed in (the locked aspect trims it)
    qtbot.waitUntil(lambda: not v.raster.pending(), timeout=3000)
    assert v.raster._t.m11() == pytest.approx(v.raster._target()[2].m11(), rel=1e-6)  # of the view now
    # deep in (a few µm across): the item covers just its image – huge bounds overflow Qt's int pixel
    # rectangles there, and update() repainted nothing (the old image stayed, blown up)
    (x0, x1), (y0, y1) = vb.viewRange()
    vb.setRange(xRange=(x0, x0 + 3.0), yRange=(y0, y0 + 3.0), padding=0)
    qtbot.waitUntil(lambda: not v.raster.pending(), timeout=3000)
    on_screen = v.raster._t.mapRect(v.raster.boundingRect())
    img = v.raster._img
    assert on_screen.left() == pytest.approx(0, abs=1) and on_screen.width() == pytest.approx(img.width(), abs=1)
    assert on_screen.top() == pytest.approx(0, abs=1) and on_screen.height() == pytest.approx(img.height(), abs=1)
    # hidden (Simulate write): out of the frame buffer
    v._patterns.setVisible(False)
    assert not any(l[0] == "lines" and l[2][:3] == v._patterns.opts["pen"].color().getRgb()[:3]
                   for l in v._raster_sources() if l[1] is v._segs(v._patterns))
    v._patterns.setVisible(True)


def test_zoom_to_pattern_fits_what_is_written_and_the_markers(win, tmp_path):
    """Zoom to pattern: the shapes with a dose and the alignment markers – not a dose-0 shape, not the
    GDS outside the fields, not the stage positions."""
    import gdstk

    lib = gdstk.Library(unit=1e-6, precision=1e-9)
    top = lib.new_cell("TOP")
    c = lib.new_cell("A")
    c.add(gdstk.rectangle((-30, -5), (10, 5), layer=1, datatype=1000))
    c.add(gdstk.rectangle((-30, 20), (-20, 60), layer=1, datatype=0))  # dose 0: not written
    top.add(gdstk.Reference(c, (0, 0)))
    top.add(gdstk.rectangle((900, 900), (950, 950), layer=1, datatype=1000))  # in no field
    path = str(tmp_path / "zoom.gds")
    lib.write_gds(path)
    s = Schedule.from_ops([ColumnSetting(field_size="250 µm"),
                           Exposure(chip="A", path=path, field_placement="bbox", step_nm=500.0, global_align=True,
                                    global_markers=[(-60.0, 0.0), (0.0, -40.0)])],
                          chips=[Chip("A", ORIGIN, _focus())])
    win.set_schedule(s)
    win.replan()
    v = win.view
    x, y = v._other.getData()
    assert np.nanmax(x) > ORIGIN[0] + 500 or np.nanmin(x) < ORIGIN[0] - 500  # the far shape: drawn gray
    assert len(v._pattern_points) == 2 + 2  # the written shapes' corners, the two markers
    v.zoom_pattern()
    g = s.chips[0].nominal(win.axes)
    want = g.to_scs(np.array([[-60.0, -40.0], [10.0, 5.0], [-60.0, 5.0], [10.0, -40.0]]))
    (x0, x1), (y0, y1) = v.getPlotItem().getViewBox().viewRange()
    lo, hi = want.min(axis=0), want.max(axis=0)
    assert x0 <= lo[0] and x1 >= hi[0] and y0 <= lo[1] and y1 >= hi[1]  # all of it in view
    span = hi - lo
    assert min((x1 - x0) / span[0], (y1 - y0) / span[1]) < 1.3  # fitted (the aspect kept: one axis wider)
    assert not (x0 <= 2000.0 <= x1 and y0 <= 2000.0 <= y1)  # no stage position (the calibration sample)
    far = g.to_scs(np.array([[-30.0, 60.0], [925.0, 925.0]]))
    for px, py in far:
        assert not (x0 <= px <= x1 and y0 <= py <= y1)  # neither the dose-0 shape nor the one in no field


def test_the_toolbar_and_the_drawing_modes(win, tmp_path, qtbot):
    path = _dose_gds(tmp_path)
    s = Schedule.from_ops([ColumnSetting(field_size="250 µm"), Exposure(chip="A", path=path, field_placement="bbox", step_nm=500.0)],
                 chips=[Chip("A", ORIGIN, _focus())])
    win.set_schedule(s)
    win.tab_schedule.select(0)
    win.replan()
    texts = [a.text() for a in win.tools.actions() if a.text()]
    assert texts == ["Zoom to pattern", "Move pattern", "Move stage", "Show Stage", "Color by Field",
                     "Color by Dose", "Simulate write", "Show dots"]
    assert win.tools.toolButtonStyle() == QtCore.Qt.ToolButtonTextUnderIcon
    v = win.view
    # by field: each field its colour
    win.a_color_field.setChecked(True)
    filled = [it for it in v._colored if it.xData is not None and len(it.xData)]
    assert v.color_mode == "field" and len(filled) == 2 and not len(v._patterns.xData or [])
    # … picked by the fields' neighbours (field_color_indices), the same in the fills
    from easyebl.litho.module.view import FIELD_COLORS, field_color_indices

    assert len(v._field_colors) == 2 and v._field_colors[0] != v._field_colors[1]
    centres = [np.asarray(fp.target, float) for fp in win.plans[-1].fields if fp.index < 2]
    assert list(v._field_colors) == list(field_color_indices(centres, 250.0))
    assert {it.opts["pen"].color().getRgb()[:3] for it in filled} == {FIELD_COLORS[k] for k in v._field_colors}
    assert v._fill_color(("field", 1)) == FIELD_COLORS[v._field_colors[1]]
    # by dose (exclusive with by field): the dose factors of the datatypes, a colour bar on the plot
    win.a_color_dose.setChecked(True)
    assert not win.a_color_field.isChecked() and v.color_mode == "dose"
    assert v.dose_range == pytest.approx((1.0, 2.0)) and v.colorbar.isVisibleTo(v)
    assert v.colorbar.labels() == ["1.000", "1.250", "1.500", "1.750", "2.000"] and not v.colorbar.zero
    filled = [it for it in v._colored if it.xData is not None and len(it.xData)]
    assert len(filled) == 3  # the lowest, middle and highest colours
    assert v.colorbar.x() + v.colorbar.width() <= v.width()
    win.a_color_dose.setChecked(False)
    assert v.color_mode == "plain" and len(v._patterns.xData) and not v.colorbar.isVisibleTo(v)
    # the shots (3 squares of 10 µm at 0.5 µm per field): only zoomed in to 10 × 10 µm or less
    vb = v.getPlotItem().getViewBox()
    vb.setRange(xRange=(4800, 5200), yRange=(4800, 5200), padding=0)
    win.a_dots.setChecked(True)  # nothing worked out up front: the shots only zoomed in
    assert not v.dots_zoomed_in() and (v._dots.xData is None or not len(v._dots.xData))
    assert "zoom in to 10 × 10 µm" in v.dots_note and v.legend.isVisibleTo(v)
    assert not hasattr(v, "_shots")  # no shots of the whole GDS kept
    box, pat, params, g, c, vector = v._dot_fields[0]
    from easyebl.litho.compiler import VectorScanCompiler, scan_settings
    from easyebl.litho.writer import build_table

    job = VectorScanCompiler(None, scan_settings(vector, params.sample_rate)).compile(
        build_table(pat, params), start_um=(0.0, 0.0), check=False)
    every = job.exposed_points()
    assert len(every) == 3 * 20 * 20  # the compiled job's shots: every point of the 3 squares gets beam time
    srt = (lambda a: a[np.lexsort((a[:, 1], a[:, 0]))])
    big = (-1e3, -1e3, 1e3, 1e3)
    np.testing.assert_array_equal(srt(v._field_shots(pat, params, big)), srt(every))  # the same points
    p0 = g.to_scs(every[len(every) // 2] + c)  # a shot: the view around it, 0.4 µm
    vb.setRange(xRange=(p0[0] - 0.2, p0[0] + 0.2), yRange=(p0[1] - 0.2, p0[1] + 0.2), padding=0)
    assert v.dots_zoomed_in()  # (the aspect is kept: Y a bit taller, still under 10 µm)
    qtbot.waitUntil(lambda: v._dots.xData is not None and len(v._dots.xData) > 0, timeout=3000)  # shown by itself
    (x0, x1), (y0, y1) = vb.viewRange()
    xs, ys = v._dots.xData, v._dots.yData
    assert np.all((xs >= min(x0, x1)) & (xs <= max(x0, x1)) & (ys >= min(y0, y1)) & (ys <= max(y0, y1)))
    assert 0 < len(xs) <= 9 and v.dots_note.endswith("shots shown")  # only those in view
    scs_all = np.asarray(g.to_scs(every + c))
    inside = scs_all[(scs_all[:, 0] >= min(x0, x1)) & (scs_all[:, 0] <= max(x0, x1))
                     & (scs_all[:, 1] >= min(y0, y1)) & (scs_all[:, 1] <= max(y0, y1))]
    assert len(xs) == len(inside)  # all of the field's shots there
    assert v._dots.opts["symbolSize"] == pytest.approx(0.01) and not v._dots.opts["pxMode"]  # 10 nm circles
    vb.setRange(xRange=(p0[0] - 15, p0[0] + 15), yRange=(p0[1] - 15, p0[1] + 15), padding=0)  # 30 µm: hidden
    qtbot.waitUntil(lambda: v._dots.xData is None or not len(v._dots.xData), timeout=3000)
    assert "zoom in to 10 × 10 µm" in v.dots_note
    vb.setRange(xRange=(p0[0] - 0.2, p0[0] + 0.2), yRange=(p0[1] - 0.2, p0[1] + 0.2), padding=0)  # in again
    qtbot.waitUntil(lambda: v._dots.xData is not None and len(v._dots.xData) > 0, timeout=3000)
    win.a_color_field.setChecked(True)
    win.a_color_field.setChecked(False)  # a redraw: the shots in view again
    assert v._dots.xData is not None and len(v._dots.xData) == len(xs)
    win.a_dots.setChecked(False)
    assert v._dots.xData is None or len(v._dots.xData) == 0
    # Move pattern (was Move the chip): menu, toolbar and the plot's right-click menu
    assert win.a_move.text() == "Move pattern…"


def test_status_bar_chip_shapes_beam_time_and_exposing_progress(win, tmp_path):
    """One line: the selected chip · field size (the details in its tooltip), its fields and shapes, its
    beam time; while a field of it is written: shapes exposed / total, the chip's progress, the time
    left; a message needing the user instead, until the run goes on."""
    from easyebl.litho.schedule import format_duration

    path = _dose_gds(tmp_path)
    s = Schedule.from_ops([ColumnSetting(field_size="250 µm"), Exposure(chip="A", path=path, field_placement="bbox", step_nm=500.0)],
                          chips=[Chip("A", ORIGIN, _focus())])
    win.set_schedule(s)
    win.replan()
    i = len(s.operations) - 1
    win.tab_schedule.select(i)
    win._update_status()
    assert win.l_chip.text().split(" ⚠")[0] == "A · 250 µm"
    assert "Chip A: nominal (no Global Align)" in win.l_chip.toolTip() and "WD 11.000 mm" in win.l_chip.toolTip()
    assert win.l_counts.text() == "2 fields · 6 polygons, 0 lines, 0 dots"
    p = win.plans[i]
    assert win.l_time.text() == ("beam time ?" if p.beam_time_s is None else
                                 f"≈ {format_duration(p.beam_time_s)} beam time")
    assert win.progress.isHidden()
    # exposing (the run's events played by hand): field 1 half written, then done; a focus request
    f0, f1 = [fp.index for fp in p.fields if sum(fp.counts)]
    win._running_ui = True
    try:
        win._on_event("field", dict(index=i, field=f0, state="running", k=0, n=2, name="A #1"))
        win._write_progress(0.5)
        win._update_status()
        assert "/ 6 shapes · " in win.l_run.text() and not win.progress.isHidden()
        win._on_event("field", dict(index=i, field=f0, state="done", k=0, n=2, name="A #1"))
        win._on_event("field", dict(index=i, field=f1, state="running", k=1, n=2, name="B #2"))
        assert win.l_run.text().startswith("3 / 6 shapes · ")
        if p.beam_time_s:
            assert win.progress.value() == pytest.approx(500, abs=1) and win.l_run.text().endswith(" left")
        win._on_event("focus_request", dict(magnification=20000))
        assert win.l_run.text() == "focus and stigmate by hand at ×20,000"
        win._on_event("field", dict(index=i, field=f1, state="done", k=1, n=2, name="B #2"))
        assert win.l_run.text().startswith("6 / 6 shapes")
    finally:
        win._running_ui = False
    win._update_status()
    assert win.progress.isHidden()


def test_a_large_gds_is_read_in_the_background(win, tmp_path, qtbot, monkeypatch):
    """A GDS of BACKGROUND_GDS_BYTES or more: set_schedule returns at once, the file is read on a thread
    (the window stays live) and the plan follows; a file read already is planned on the spot."""
    from easyebl.litho.module import window as wmod

    monkeypatch.setattr(wmod, "BACKGROUND_GDS_BYTES", 1)
    path = _dose_gds(tmp_path)
    s = Schedule.from_ops([ColumnSetting(field_size="250 µm"), Exposure(chip="A", path=path, field_placement="bbox", step_nm=500.0)],
                          chips=[Chip("A", ORIGIN, _focus())])
    win.set_schedule(s)
    assert win.loading or win.library.is_loaded(path)
    qtbot.waitUntil(lambda: bool(not win.loading and win.plans and win.plans[-1].fields), timeout=20000)
    assert win.library.is_loaded(path) and "read in" in win.log_box.toPlainText()
    assert len(win.view.sim_fields) == 2
    win.plans = None
    win.set_schedule(s)  # read already: planned at once
    assert not win.loading and win.plans


def test_simulate_write_plays_shape_by_shape_in_order(win, tmp_path, qtbot):
    """Simulate write: the fields in the run's order, each field's shapes in the writer's order, each
    taking its writing time, painted into a frame buffer over the frozen plot; the one being written
    outlined red; pressing again stops it (the painting stays until the plot is clicked); at the end the
    button goes off by itself."""
    from easyebl.litho.module.simulate import element_times, field_track

    path = _dose_gds(tmp_path)
    s = Schedule.from_ops([ColumnSetting(field_size="250 µm"), Exposure(chip="A", path=path, field_placement="bbox", step_nm=500.0)],
                          chips=[Chip("A", ORIGIN, _focus())])
    win.set_schedule(s)
    win.replan()
    v, sim = win.view, win.view.simulator
    fields = v.sim_fields
    assert len(fields) == 2 and {f.step for f in fields} == {fields[0].step}
    plan = win.plans[fields[0].step]  # the plan's writing order (the dummy Field 0: nothing to write)
    assert [f.index for f in fields] == [fp.index for fp in plan.fields if fp.index < 2]
    # a field's track: its shapes in the writer's order, each its own writing time
    f = fields[0]
    p = f.params()
    tr = field_track(f)
    assert p.order == "serpentine" and [(e.bbox, e.dose_factor) for e in tr.elements] == \
        [(e.bbox, e.dose_factor) for e in p.ordered(f.pattern) if e.dose_factor > 0]
    sq = tr.elements[0]  # a 10 µm square at dose factor d: its points × the dwell × d
    t0 = 100.0 / p.area_step_um ** 2 * p.area_dwell(1.0) * sq.dose_factor
    assert t0 == pytest.approx(100e-8 * 300e-6 * sq.dose_factor / 100e-12)  # (= area × dose / 100 pA)
    assert element_times([sq], p)[0] == pytest.approx(t0, rel=1e-9) and tr.t_end[0] == pytest.approx(t0)
    assert tr.duration == pytest.approx(element_times(tr.elements, p).sum()) and tr.n == 3
    assert np.allclose(tr.shape(0)[:-1], f.chip.to_scs(sq.points + f.centre))
    # played slowly: the plot frozen (zoomed to the pattern, the shapes to be written off, a frame
    # buffer over it that takes the mouse); the first shape outlined red, nothing painted yet; stopped
    sim.speed = 1
    vb = v.getPlotItem().getViewBox()
    vb.setRange(xRange=(0, 20000), yRange=(0, 20000), padding=0)
    win.a_simulate.setChecked(True)
    layer = v.sim_layer
    assert sim.running and "Simulate write" in win.l_run.text() and "shape 1/3" in win.l_run.text()
    assert layer is not None and layer.isVisible() and layer.live and layer.geometry() == v.viewport().rect()
    assert not v._patterns.isVisible() and not v._selected.isVisible() and v._other.isVisible()  # the gray stays
    (x0, x1), _ = vb.viewRange()
    assert abs(x1 - x0) < 2000  # zoomed to the pattern
    assert not layer._current.isEmpty() and sim.filled_count == 0 and layer.painted == 0
    centre = layer.to_px(f.chip.to_scs(np.mean(sq.points, axis=0) + f.centre))[0]
    dpr = layer.img.devicePixelRatio()
    pix = (lambda: layer.img.pixel(int(centre[0] * dpr), int(centre[1] * dpr)))
    blank = pix()  # the shape to be written: not in the buffer
    before = vb.viewRange()
    from PySide6.QtTest import QTest

    QTest.mouseClick(layer, QtCore.Qt.LeftButton, pos=QtCore.QPoint(10, 10))  # playing: the mouse does nothing
    assert v.sim_layer is layer and vb.viewRange() == before
    win.a_simulate.setChecked(False)
    assert not sim.running and "stopped" in win.l_run.text() and layer._current.isEmpty()
    assert v.sim_layer is layer and not layer.live  # what is painted stays …
    QTest.mouseClick(layer, QtCore.Qt.LeftButton, pos=QtCore.QPoint(10, 10))  # … until the plot is clicked
    assert v.sim_layer is None and v._patterns.isVisible()  # the plot back
    # fast: to the end, every square painted into the buffer, the button off by itself
    sim.speed = 1000
    win.a_simulate.setChecked(True)
    layer = v.sim_layer
    qtbot.waitUntil(lambda: not sim.running, timeout=20000)
    assert not win.a_simulate.isChecked() and "done – 2 field(s)" in win.l_run.text()
    assert sim.field_number == 2 and sim.filled_count == 6 and layer.painted == 6
    assert pix() != blank  # the square: painted in
    assert sim.writing_time_s == pytest.approx(sum(field_track(x).duration for x in fields))
    v.resize(v.width() + 40, v.height())  # finished: a change of the plot brings it back
    qtbot.waitUntil(lambda: v.sim_layer is None, timeout=3000)
    assert v._patterns.isVisible()
    # a real run disables it
    win._set_running_ui(True)
    assert not win.a_simulate.isEnabled()
    win._set_running_ui(False)


def test_a_large_pattern_plans_and_redraws_fast(win, tmp_path):
    """A field of 20 000 squares: planned in well under a second, a step selected without planning
    again, the outlines kept between redraws."""
    import time

    import gdstk

    lib = gdstk.Library(unit=1e-6, precision=1e-9)
    top = lib.new_cell("TOP")
    c = lib.new_cell("Field_1")
    for k in range(20000):
        x, y = (k % 141) * 1.5 - 105.0, (k // 141) * 1.5 - 105.0
        c.add(gdstk.rectangle((x, y), (x + 1.0, y + 1.0), layer=1, datatype=1000 + (k % 5) * 100))
    top.add(gdstk.Reference(c, (0, 0)))
    path = str(tmp_path / "big.gds")
    lib.write_gds(path)
    s = Schedule.from_ops([ColumnSetting(field_size="250 µm"), Exposure(chip="A", path=path, field_placement="bbox", step_nm=20.0)],
                          chips=[Chip("A", ORIGIN, _focus())])
    win.set_schedule(s)
    win.replan()  # the GDS read
    t = time.perf_counter()
    win.replan()
    assert time.perf_counter() - t < 1.5
    v = win.view
    drawn = sum(len(it.xData) for it in (v._patterns, v._warn, v._selected, v._selected_warn)
                if it.xData is not None)
    assert drawn >= 20000 * 6  # every square: 4 corners, closed, a separator
    win._replan_timer.stop()  # (one pending from loading the schedule)
    planned = []
    real = win._plan
    win._plan = lambda *a, **k: planned.append(1) or real(*a, **k)
    win.tab_schedule.select(0)
    win.tab_schedule.select(1)
    QtWidgets.QApplication.processEvents()
    assert not planned and not win._replan_timer.isActive()  # a selection: no planning
    memo = dict(v._outline_memo)
    win.a_color_dose.setChecked(True)  # a redraw: the same outlines, from memory
    assert dict(v._outline_memo).keys() == memo.keys()
    win.a_color_dose.setChecked(False)
    win._plan = real


def test_the_dose_is_read_from_the_datatypes_per_layer(win, tmp_path):
    """No dose setting: the editor shows the doses per layer; datatype 0 on a dose-encoded layer is
    dose 0 – a warning, drawn gray (the colour bar says so)."""
    path = _dose_gds(tmp_path, zero=True)
    s = Schedule.from_ops([ColumnSetting(field_size="250 µm"), Exposure(chip="A", path=path, field_placement="bbox")], chips=[Chip("A", ORIGIN, _focus())])
    win.set_schedule(s)
    i = s.operations.index(s.exposures[0])
    win.tab_schedule.select(i)
    ed = win.tab_schedule.editor
    assert not hasattr(ed, "dose_box")
    assert ed.dose_label.text() == ("Layer 1: dose factor 1.000 … 2.000 (3 levels); 1 shape(s) datatype 0 → dose 0 ⚠")
    win.replan()
    assert any("datatype 0 among dose-encoded datatypes" in w for _, w in win.warnings())
    win.tab_schedule.select(0)
    win.replan()
    win.a_color_dose.setChecked(True)
    v = win.view
    assert v.dose_range == pytest.approx((1.0, 2.0)) and v.colorbar.zero
    assert len(v._colored[64].xData)  # the gray dose-0 level


def _marks_gds(tmp_path):
    """F: layer 1 square ±10 µm (exposed); in the top cell itself a layer-2 mark: a 10 µm square at
    (−200 … −190, −200 … −190)."""
    import gdstk

    lib = gdstk.Library(unit=1e-6, precision=1e-9)
    f = lib.new_cell("F")
    f.add(gdstk.rectangle((-10, -10), (10, 10), layer=1))
    top = lib.new_cell("TOP")
    top.add(gdstk.Reference(f, (0, 0)))
    top.add(gdstk.rectangle((-200, -200), (-190, -190), layer=2))
    path = str(tmp_path / "marks.gds")
    lib.write_gds(path)
    return path


def test_markers_are_picked_on_polygon_corners_and_centres(win, tmp_path, qtbot):
    from easyebl.litho.module.view import snap_targets

    op = Exposure(chip="A", path=_marks_gds(tmp_path), layers=[(1, 0)], offset=(5.0, 0.0), global_align=True,
                  global_markers=[(0.0, 0.0), (1.0, 1.0)], local_align=True)
    s = Schedule.from_ops([ColumnSetting(field_size="250 µm"), op], chips=[Chip("A", ORIGIN, _focus())])
    win.set_schedule(s)
    ccs, kinds = snap_targets(op, win.library)
    assert len(ccs) == 10 and kinds.count("centre") == 2  # 4 corners + the centre of each square (CCS = GDS + 5, 0)
    assert any(np.allclose(c, (-190.0, -195.0)) for c in ccs) and any(np.allclose(c, (5.0, 0.0)) for c in ccs)
    tab = win.tab_schedule
    tab.select(4)
    ed = tab.editor
    v = win.view
    g = s.chips[0].nominal(win.axes)

    def click(ccs_pt, free=False, off=(0.0, 0.0)):
        x, y = g.to_scs(np.asarray(ccs_pt, float)) + np.asarray(off)
        return v.pick_at(float(x), float(y), free=free)

    v.getPlotItem().getViewBox().setRange(xRange=(4700, 5300), yRange=(4700, 5300), padding=0)
    # one Global marker: the corner of the gray (layer 2, top-cell) square
    [b for b in ed.findChildren(QtWidgets.QPushButton) if b.text() == "Pick"][1].click()
    assert v.picking and "Global marker 2 of 2" in v.pick_banner.text()
    assert click((-185.0, -190.0), off=(0.3, 0.0))  # 0.3 µm off: snaps (well within 12 px)
    assert op.global_markers[1] == (-185.0, -190.0) and not v.picking and win.modified
    # all in turn: the exposed square's centre, then a corner
    ed = tab.editor
    ed.b_pick_global.click()
    assert click((5.0, 0.0)) and v.picking and "Global marker 2 of 2" in v.pick_banner.text()
    assert not click((100.0, 100.0))  # nothing near: nothing taken
    assert click((15.0, 10.0)) and not v.picking
    assert op.global_markers == [(5.0, 0.0), (15.0, 10.0)]
    # Local markers: each click adds one; Shift-click takes the point itself; Esc ends
    tab.editor.b_pick_local.click()
    assert click((-190.0, -195.0))  # the gray square's centre
    assert click((50.0, 60.0), free=True)
    assert "2 added" in v.pick_banner.text()
    v.pickCancelled.emit()
    assert not v.picking and op.local_markers == [(-190.0, -195.0), pytest.approx((50.0, 60.0))]
    assert tab.editor.local_table.rowCount() == 2
    # the Local marker buttons: Add manually, Pick & Add, Pick & Replace, Remove (no "One per field")
    ed = tab.editor
    texts = [b.text() for b in ed.findChildren(QtWidgets.QPushButton)]
    assert [ed.b_local_add.text(), ed.b_pick_local.text(), ed.b_local_replace.text(), ed.b_local_remove.text()]         == ["Add manually", "Pick && Add", "Pick && Replace", "Remove"] and not any("per field" in t for t in texts)
    ed.local_table.clearSelection()
    ed.local_table.setCurrentCell(-1, -1)
    assert not ed.b_local_remove.isEnabled() and not ed.b_local_replace.isEnabled()
    # Pick & Replace: the selected marker moves to the click
    ed.local_table.selectRow(1)
    assert ed.b_local_replace.isEnabled()
    ed.b_local_replace.click()
    assert v.picking and "Local marker 2: click its new position" in v.pick_banner.text()
    assert click((15.0, 10.0)) and not v.picking
    assert op.local_markers == [(-190.0, -195.0), (15.0, 10.0)]
    # Remove: the selected row
    tab.editor.local_table.selectRow(0)
    tab.editor.b_local_remove.click()
    assert op.local_markers == [(15.0, 10.0)] and tab.editor.local_table.rowCount() == 1
    # Add manually: a row (0, 0), its X open for typing
    tab.editor.b_local_add.click()
    assert op.local_markers == [(15.0, 10.0), (0.0, 0.0)] and tab.editor.local_table.currentRow() == 1
    tab.editor.local_table.item(1, 0).setText("7.5")
    assert op.local_markers[1] == (7.5, 0.0)
    # snapping is in screen pixels: zoomed far out a 30 µm miss still snaps, zoomed in it does not
    win.pick_markers("global", 0)
    v.getPlotItem().getViewBox().setRange(xRange=(4990, 5010), yRange=(4990, 5010), padding=0)
    assert not click((5.0, 0.0), off=(3.0, 0.0))
    v.getPlotItem().getViewBox().setRange(xRange=(0, 10000), yRange=(0, 10000), padding=0)
    assert click((5.0, 0.0), off=(3.0, 0.0)) and op.global_markers[0] == (5.0, 0.0)
    # hovering rings the target a click would take
    from PySide6 import QtCore

    win.pick_markers("local")
    vb = v.getPlotItem().getViewBox()
    x, y = g.to_scs(np.array([5.0, 0.0]))
    v._moved(vb.mapViewToScene(QtCore.QPointF(float(x), float(y))))
    assert np.allclose(v._snap.getData()[0], [x]) and np.allclose(v._snap.getData()[1], [y])
    v._moved(vb.mapViewToScene(QtCore.QPointF(2000.0, 2000.0)))
    assert len(v._snap.getData()[0]) == 0
    v.pickCancelled.emit()
    # in pick mode a click does not select a field, a right click cancels
    win.pick_markers("local")
    v.pickCancelled.emit()
    assert not v.picking


def test_the_full_fov_and_a_reduced_imaging_scan(win):
    """Green: the full field at the stage; red: the SEM imaging scan, only when reduced or shifted."""
    win.hw.stage = win.hw.readback = np.array(ORIGIN)
    win._tick()
    x, _ = win.view._fov.getData()
    assert np.nanmax(x) - np.nanmin(x) == pytest.approx(200.0) and win.view._scan.getData()[0] is None or \
        len(win.view._scan.getData()[0]) == 0
    win.hw.scan = ((0.0, 0.0), 200.0, 200.0, 0.0)  # the whole field: nothing more
    win._tick()
    assert not win.view._scan_label.isVisible()
    win.hw.scan = ((20.0, -10.0), 40.0, 30.0, 0.0)  # zoomed and shifted
    win._tick()
    x, y = win.view._scan.getData()
    assert win.view._scan_label.isVisible()
    assert np.nanmax(x) - np.nanmin(x) == pytest.approx(40.0) and np.nanmax(y) - np.nanmin(y) == pytest.approx(30.0)
    assert np.mean(x[:4]) == pytest.approx(5000.0 - 20.0) and np.mean(y[:4]) == pytest.approx(5000.0 - 10.0)  # X mirrored
    win.hw.scan = None
    win._tick()
    assert not win.view._scan_label.isVisible()


def test_the_field_sizes_dialog_shows_and_types_the_calibrations(win, qtbot):
    """The field calibration's rotation and the beam calibration's sx / sy / shear per field size: NaN
    until measured or typed; typed values are stored (marked typed), NaN removes them."""
    from easyebl.litho.schedule import find_beamcal

    st = win.settings
    st.fieldcals, st.beamcals = {}, []
    d = win.field_sizes_dialog(show=False)
    qtbot.addWidget(d)
    cols = (d.C_ROT, d.C_SX, d.C_SY, d.C_SHEAR)
    assert all(d.table.item(r, c).text() == "NaN" for r in range(3) for c in cols)
    ok = d.bb.button(QtWidgets.QDialogButtonBox.Ok)
    assert d.table.item(1, 0).text() == "250 µm"
    d.table.item(1, d.C_ROT).setText("12.5")
    d.table.item(1, d.C_SX).setText("1.001")
    assert not ok.isEnabled() and "together" in d.msg.text()
    d.table.item(1, d.C_SY).setText("0.999")
    d.table.item(1, d.C_SHEAR).setText("0.5")
    assert ok.isEnabled()
    win.set_field_sizes(d.value(), d.calibrations())
    fc = st.fieldcals["250 µm"]
    assert fc.typed and fc.rotation_mrad(win.axes) == pytest.approx(12.5) and fc.valid_for(Condition(500.0))
    bc = find_beamcal(st.beamcals, Condition(500.0, None, None, "250 µm"))
    assert bc.typed and (bc.sx, bc.sy, bc.shear) == pytest.approx((1.001, 0.999, 0.5e-3))
    assert win.calibration is fc and win.beamcal() is bc and "(typed)" in _detail(win, "Field calibration") + _detail(win, "Beam calibration")
    back = LithoSettings.load(st.path)
    assert back.fieldcals["250 µm"].typed and back.beamcals[-1].typed
    assert set(st.fieldcals) == {"250 µm"}  # the others stay NaN
    # shown again; a rename keeps them; a new rotation turns the stored one; NaN removes the beam's
    d = win.field_sizes_dialog(show=False)
    qtbot.addWidget(d)
    assert d.table.item(1, d.C_ROT).text() == "12.5000" and d.table.item(1, d.C_SX).text() == "1.0010000"
    d.table.item(1, 0).setText("250um")
    d.table.item(1, d.C_ROT).setText("10")
    for c in (d.C_SX, d.C_SY, d.C_SHEAR):
        d.table.item(1, c).setText("NaN")
    win.set_field_sizes(d.value(), d.calibrations())
    assert set(st.fieldcals) == {"250um"} and st.fieldcals["250um"].rotation_mrad(win.axes) == pytest.approx(10.0)
    assert st.fieldcals["250um"].condition.field_size == "250um"
    assert find_beamcal(st.beamcals, Condition(500.0, None, None, "250um")) is None
    # another magnification: its calibrations (none: NaN); Cancel stores nothing
    d = win.field_sizes_dialog(show=False)
    qtbot.addWidget(d)
    d.table.item(1, 1).setText("1000")
    assert d.table.item(1, d.C_ROT).text() == "NaN"
    d.table.item(1, 1).setText("500")
    assert d.table.item(1, d.C_ROT).text() == "10.0000"


def test_the_field_sizes_dialog_shows_the_beam_distortion(win, qtbot):
    """The Beam distortion column: the largest third-order displacement over the field (the terms in the
    tooltip); Beam distortion… shows the terms, the beam position error and the fit residual."""
    from easyebl.litho.beamcal import BeamCalibration

    s = 0.2 / (250.0 / np.sqrt(2)) ** 3  # radial 200, spiral 100 nm at the corner
    st = win.settings
    xy = np.array([[-50.0, -50.0], [50.0, 50.0], [0.0, 0.0]])
    bc = BeamCalibration(sx=1.001, sy=0.999, cubic=(s, 0.5 * s, 0, 0, 0, 0, 0, 0), rms_um=0.002,
                         condition=Condition(500.0, None, None, "250 µm"), field_um=250.0,
                         residual_xy_um=xy, residual_um=np.full((3, 2), 0.001))
    st.beamcals = [bc]
    d = win.field_sizes_dialog(show=False)
    qtbot.addWidget(d)
    cell = d.table.item(1, d.C_DIST)
    f = d._field_of(1)  # the row's field (from its magnification)
    spiral = bc.terms(f)[1][2] * 1e3
    assert cell.text() == f"≤ {bc.max_distortion_um(f) * 1e3:.0f} nm" and f"Spiral: {spiral:+.1f} nm" in cell.toolTip()
    assert d.table.item(0, d.C_DIST).text() == "—"
    d.table.selectRow(0)
    assert not d.b_dist.isEnabled()
    d.table.selectRow(1)
    assert d.b_dist.isEnabled()
    dd = d.show_distortion(exec_=False)
    qtbot.addWidget(dd)
    assert "Spiral" in dd.numbers.text() and "+100.0 nm" in dd.numbers.text() and "Fit rms" in dd.numbers.text()
    assert dd.cal.field_um == 250.0  # the calibration's own field
    assert dd.maps.isTabEnabled(1) and dd.maps.residual_max_um == pytest.approx(0.001 * np.sqrt(2))
    # saved with the calibration
    win._save_settings()
    back = LithoSettings.load(st.path).beamcals[-1]
    assert back.cubic == pytest.approx(bc.cubic) and back.residual_um.shape == (3, 2)


def test_the_imaging_box_is_where_the_beam_scans(win):
    """The red imaging scan and the green field go through the beam calibration: a scan centred where a marker is
    predicted is drawn on that marker (before: off by the calibration's scale × the distance from the centre)."""
    from easyebl.litho.coords import stage_rotation

    st = win.settings
    bc = BeamCalibration(sx=0.96, sy=0.88, shear=-0.013, cubic=(4e-7, 0, 0, 0, 0, 0, 0, 0), field_um=200.0,
                         condition=Condition(500.0, None, WD0, "250 µm"))
    st.beamcals = [bc]
    _typed_fieldcal(st, win.axes, rotation_mrad=14.0)
    stage = win.hw.stage = win.hw.readback = np.array(ORIGIN)
    marker = stage + (48.0, 51.0)  # on the stage
    b = stage_rotation(st.fieldcals["250 µm"].stage_to_beam, win.axes)
    xcs = np.ravel(bc.to_xcs(b @ (marker - stage)))  # the runner's prediction: where the scan is centred
    win.hw.scan = (tuple(xcs), 4.0, 4.0, 0.0)
    win._tick()
    x, y = win.view._scan.getData()
    assert (np.mean(x[:4]), np.mean(y[:4])) == pytest.approx(tuple(marker), abs=0.1)
    assert np.hypot(*(np.linalg.inv(b) @ xcs + stage - marker)) > 4.0  # (without it: outside the box)
    fx, fy = win.view._fov.getData()
    assert 0.5 * np.ptp(fx[:4]) == pytest.approx(0.5 * 200.0 * 0.96, rel=0.05)
    assert 0.5 * np.ptp(fy[:4]) == pytest.approx(0.5 * 200.0 * 0.88, rel=0.05)


def test_the_fov_is_inferred_without_a_field_calibration_at_this_magnification(win):
    """Solid with the field calibration of this magnification; else dashed, "FoV (inferred)", turned
    by the closest magnification's field calibration (the stage axes when there is none)."""
    from easyebl.litho.fieldcal import FieldCalResult

    st = win.settings
    st.fieldcals = {}
    win.hw.stage = win.hw.readback = np.array(ORIGIN)
    win.hw.scan = ((20.0, -10.0), 40.0, 30.0, 0.0)

    def drawn():
        win._tick()
        style = win.view._fov.opts["pen"].style()
        return style, win.view._fov_label.textItem.toPlainText(), win.view._scan_label.textItem.toPlainText()

    assert drawn() == (QtCore.Qt.DashLine, "FoV (inferred)", "imaging (inferred)")
    b, exact = win.fov_stage_to_beam()
    assert not exact and np.allclose(b, win.axes.matrix)
    # only at other magnifications: the closest one's rotation (×250 is closer to ×500 than ×1200)
    st.fieldcals = {"100 µm": FieldCalResult.typed_rotation(20.0, win.axes, Condition(1200.0, None, None, "100 µm")),
                    "500 µm": FieldCalResult.typed_rotation(5.0, win.axes, Condition(250.0, None, None, "500 µm"))}
    b, exact = win.fov_stage_to_beam()
    assert not exact and np.allclose(b @ win.axes.matrix, _rot(math.degrees(5e-3)))
    assert drawn()[0] == QtCore.Qt.DashLine
    # at this magnification (the schedule's field size's): solid
    st.fieldcals["250 µm"] = FieldCalResult.typed_rotation(2.0, win.axes, Condition(500.0, None, None, "250 µm"))
    assert drawn() == (QtCore.Qt.SolidLine, "FoV", "imaging")
    assert np.allclose(win.fov_stage_to_beam()[0] @ win.axes.matrix, _rot(math.degrees(2e-3)))


def test_stage_settings_dialog_shows_the_axes(win, monkeypatch):
    from easyebl.litho.module.dialogs import StageAxesDialog

    def fake_exec(dlg):
        assert "mirror X on" in dlg.findChildren(QtWidgets.QLabel)[0].text()
        dlg.tol.setValue(0.7)
        return QtWidgets.QDialog.Accepted

    monkeypatch.setattr(StageAxesDialog, "exec", fake_exec)
    win.edit_axes()
    s = LithoSettings.load(win.settings.path)
    assert s.stage_tolerance_um == 0.7 and win.axes == S3000_AXES


def test_move_stage_dialog(win, demo, qtbot, monkeypatch):
    from easyebl.litho.module.dialogs import MoveStageDialog

    assert win.open_schedule(demo["schedule"])
    _set_height(win, "Demo chip", ChipHeight("constant", wd_mm=11.3, z_um=ZC))
    click, markers, positions = win.stage_targets((4980.0, 5010.0))
    assert click == ("Clicked position (chip Demo chip)", (4980.0, 5010.0))  # X / Y only
    assert win.stage_targets((100.0, 100.0))[0] == ("Clicked position", (100.0, 100.0))  # off the chip
    ms = markers["Demo chip"]
    assert len(ms) == 2 + 9 and ms[0][1] == pytest.approx((5045.0, 4955.0)) and len(ms[0]) == 2  # X mirrored
    assert [p[0] for p in positions] == [CAL_NAME, "Faraday cup", "Stage center"] and positions[1][1] == (4700.0, 5000.0)
    d = win.move_stage_dialog(click=(4980.0, 5010.0), exec_=False)
    qtbot.addWidget(d)
    assert d.b_click.isChecked() and d.value() == (4980.0, 5010.0) and "Z and the focus stay" in d.info.text()
    d.marker.setCurrentIndex(1)  # → the marker option
    assert d.b_marker.isChecked() and d.value() == (pytest.approx(ms[1][1][0]), pytest.approx(ms[1][1][1]))
    d.position.setCurrentIndex(1)
    assert d.b_position.isChecked() and d.value() == (4700.0, 5000.0)
    # typed coordinates, of the chip (origin (5000, 5000), X mirrored) or of the stage
    ok = d.bb.button(QtWidgets.QDialogButtonBox.Ok)
    assert d.to_coord.currentText() == d.by_coord.currentText() == "Chip coordinate"
    sx, sy = win.hw.stage_position()
    assert (d.to_x.value(), d.to_y.value()) == pytest.approx((5000.0 - sx, sy - 5000.0))  # To: where it is
    d.to_x.setValue(30.0)
    d.to_y.setValue(-20.0)
    assert d.b_to.isChecked() and d.value() == pytest.approx((4970.0, 4980.0))
    d.to_coord.setCurrentIndex(1)  # the typed numbers stay
    assert d.to_coord.currentText() == "Stage coordinate" and d.value() == (30.0, -20.0)
    d.by_x.setValue(100.0)
    d.by_y.setValue(7.0)
    assert d.b_by.isChecked() and d.value() == pytest.approx((sx - 100.0, sy + 7.0)) and ok.isEnabled()
    d.by_coord.setCurrentIndex(1)
    assert d.value() == pytest.approx((sx + 100.0, sy + 7.0))
    # an aligned chip: To with its rotation and shift, By with the rotation only
    a = 0.01
    rot = np.array([[np.cos(a), -np.sin(a)], [np.sin(a), np.cos(a)]]) @ win.axes.matrix
    win.chips["Demo chip"] = ChipTransform(rot, (5003.0, 4998.0), measured=True)
    d = win.move_stage_dialog(exec_=False)  # from the toolbar: By, nothing typed yet
    qtbot.addWidget(d)
    ok = d.bb.button(QtWidgets.QDialogButtonBox.Ok)
    assert d.b_by.isChecked() and not d.b_click.isEnabled() and d.value() is None and not ok.isEnabled()
    d.by_x.setValue(1000.0)
    assert d.value() == pytest.approx((sx - 1000.0 * np.cos(a), sy - 1000.0 * np.sin(a)))
    d.to_x.setValue(0.0)
    d.to_y.setValue(0.0)
    assert d.value() == pytest.approx((5003.0, 4998.0))
    win.chips.pop("Demo chip")
    # no chip: By still has the plot's directions (X mirrored), To only the stage's coordinates
    d = MoveStageDialog(stage=win.hw.stage_position, axes=win.axes)
    qtbot.addWidget(d)
    assert d.b_by.isChecked() and d.by_coord.currentText() == "Chip coordinate" and not d.chip.isEnabled()
    assert [d.to_coord.itemText(i) for i in range(d.to_coord.count())] == ["Stage coordinate"]
    d.by_x.setValue(100.0)
    d.by_y.setValue(7.0)
    assert d.value() == pytest.approx((sx - 100.0, sy + 7.0))
    # from the plot's context menu: the stage goes there
    picked = {}

    def fake_exec(dlg):
        dlg.b_position.setChecked(True)
        dlg.position.setCurrentIndex(0)
        picked["v"] = dlg.value()
        return QtWidgets.QDialog.Accepted

    monkeypatch.setattr(MoveStageDialog, "exec", fake_exec)
    win.hw.wd = 12.0
    win.view.contextRequested.emit(5.0, 6.0, win.mapToGlobal(win.rect().center()))
    win._last_menu.actions()[0].trigger()
    win._last_menu.close()
    assert picked["v"] == (2000.0, 2000.0)
    qtbot.waitUntil(lambda: win.hw.calls and win.hw.calls[-1] == ("move", 2000.0, 2000.0))  # Z and the focus stay
    assert ("wd", WD0) not in win.hw.calls


# ====================================================================== in the easyEBL program
@pytest.fixture
def ui(qtbot, tmp_path, monkeypatch):
    from easyebl.app.gui import EasyEBLApp

    qapp = QtWidgets.QApplication.instance()
    monkeypatch.setattr(QtWidgets.QApplication, "quit", lambda *a: None)
    cfg = SystemConfig()
    cfg.path = str(tmp_path / "system.json")
    app = EasyEBLApp(cfg, eds_settings_path=str(tmp_path / "eds.json"), microscope_delay_s=0.01,
                     confirm=lambda title, text: True)
    app.start()
    yield app
    lw = app.main.litho
    if lw is not None:
        lw.ask_on_close = False
        lw.modified = False
    if not app.closing:
        app.shutdown(ask=False)
    qapp.setQuitOnLastWindowClosed(True)


def test_litho_in_the_program_marks_are_clicked_in_the_sem_window(ui, qtbot):
    from easyebl.litho.module.hardware import BackendHardware

    w = ui.open("litho")
    w.ask_on_close = False
    assert type(w).__name__ == "LithoWindow" and isinstance(w.hw, BackendHardware)
    assert w.axes == S3000_AXES  # from Hardware → Configure… (the default: mirror X)
    assert w.hw.field_um() == pytest.approx(ui.backend.engine.calibration.field_size_um)
    assert w.hw.field_at_1x_um() == pytest.approx(ui.backend.microscope.field_scale.k_um)
    assert w.hw.working_distance_mm() == pytest.approx(ui.backend.microscope.sem.working_distance_mm())
    # a calibration image of the whole field: narrowed to what the ±10 V range takes (line start, flyback)
    field = w.hw.field_um()
    img, (pxx, pxy) = w.hw.capture_image(field, 64)
    assert img.shape == (64, 64) and 0.6 * field < 64 * pxx < field and pxx == pytest.approx(pxy)
    img, (pxx, _) = w.hw.capture_image(0.5 * field, 64)
    assert 64 * pxx == pytest.approx(0.5 * field)  # fits: as asked

    req = MarkRequest("mark 1", (3.0, -2.0), (1003.0, 998.0), (3.0, -2.0), 10.0)
    out = {}
    threading.Thread(target=lambda: out.setdefault("xy", w.hw.measure_marks([req])), daemon=True).start()
    sem = ui.main.sem  # the SEM tab
    qtbot.waitUntil(lambda: sem.view.pick_mode, timeout=10000)
    assert not ui.backend.engine.is_scanning  # not started: the user takes a Single image or Loops
    assert sem.view.frame() is None  # the last image (of another place) is gone
    cfg = ui.backend.engine.config
    assert cfg.width_um == pytest.approx(10.0) and cfg.center_um == pytest.approx((3.0, -2.0))  # zoomed on the mark
    assert sem.view._pick_targets == [(3.0, -2.0)] and sem.view._pick_centre_cross and sem.pick_bar.isVisibleTo(sem)
    assert w.hw.scan_area()[:2] == (pytest.approx((3.0, -2.0)), pytest.approx(10.0))
    w.hw.bundle.stage.refresh(("X", "Y")).result(30)
    w._tick()
    assert w.view._scan_label.isVisible()  # the zoomed imaging scan, red, inside the green field
    # each click centres the scan there; nothing is answered until Confirm
    eng = ui.backend.engine
    sem.view.pointPicked.emit(3.4, -1.7)
    assert eng.config.center_um == pytest.approx((3.4, -1.7)) and "1 click(s)" in sem.l_pick.text()
    sem.view.pointPicked.emit(3.5, -1.6)
    assert eng.config.center_um == pytest.approx((3.5, -1.6)) and "(+0.500, +0.400)" in sem.l_pick.text()
    sem.reset_pick()
    assert eng.config.center_um == pytest.approx((3.0, -2.0))
    sem.view.pointPicked.emit(1e4, 0.0)  # beyond the field: the centre at the edge, the scan narrowed to fit
    half = eng.calibration.field_size_um / 2.0
    assert half * 0.99 < eng.config.center_um[0] <= half and "narrowed" in sem.l_pick.text()
    sem.view.pointPicked.emit(3.45, -1.65)
    assert "xy" not in out and sem.view.pick_mode
    sem.b_pick_confirm.click()
    qtbot.waitUntil(lambda: "xy" in out, timeout=10000)
    assert out["xy"] == [pytest.approx((3.45, -1.65))] and not sem.view.pick_mode and not sem.pick_bar.isVisible()
    qtbot.waitUntil(lambda: not ui.backend.engine.is_scanning, timeout=10000)

    out.clear()
    threading.Thread(target=lambda: out.setdefault("xy", w.hw.measure_marks([req])), daemon=True).start()
    qtbot.waitUntil(lambda: sem.view.pick_mode, timeout=10000)
    sem.cancel_pick()
    qtbot.waitUntil(lambda: "xy" in out, timeout=10000)
    assert out["xy"] is None


def _program_setup(w, mag=1000):
    """On the program's simulators: a field size "t" at ×*mag* (Z_cal: the stage Z now, nominal WD = Z / 1000),
    the calibration sample where the stage is now, a stored (identity) beam calibration, the column at ×*mag*;
    the focus prompts answered at once."""
    mic = w.hw.bundle
    mic.stage.refresh(("X", "Y", "Z")).result(30)
    x, y, z = (float(mic.stage.positions[k]) for k in ("X", "Y", "Z"))
    wd = float(mic.sem.working_distance_mm())
    st = w.settings
    st.set_field_sizes(st.field_sizes + [FieldSize("t", mag, z / 1000.0)])  # Z_cal: the stage Z now
    st.set_position(CAL_NAME, x, y)
    w.schedule.field_size = "t"  # the field size of the window's schedule (a field calibration's too)
    w.hw.ask_focus = lambda text: True  # step 1's focus by hand: "done"
    if "tex" not in st.positions():
        st.add_position("tex", 300.0, 300.0)
    st.set_beamcal(BeamCalibration(condition=Condition(float(mag), None, wd, "t")))
    _typed_fieldcal(st, w.axes, mag, "t")
    mic.sem.set_magnification(mag).result(30)
    return x, y, z, wd


@pytest.mark.parametrize("found", [True, False])
def test_exchange_in_the_program(ui, qtbot, found):
    """The stage to the cup, the lowest magnification, one image; the cup there: Align Rotation, else it ends at once –
    both then live, the full field."""
    from easyebl.imaging.align_rotation import CupNotFound
    from easyebl.imaging.engine import EngineState
    from easyebl.imaging.sem.align import SEMAlignRig
    from easyebl.litho.settings import LithoSettings
    from easyebl.microscope.sem import MAGNIFICATIONS

    mic, sem, b = ui.main.mic, ui.main.sem, ui.backend.microscope
    b.stage.refresh().result(30)
    s = LithoSettings.shared()
    s.set_position("Faraday cup", b.stage.positions["X"] + 700.0, b.stage.positions["Y"])
    looked, done = [], []

    class Rig(SEMAlignRig):  # (the simulated sample has no cup)
        def find_cup(self, label, click):
            image, pix, w = self._capture()
            looked.append((label, click, b.sem.magnification(), image.shape[0], w))
            if not found:
                raise CupNotFound("no dark round hole in the image")
            return 5.0, 0.0

        def read_current(self):
            return None

    sem.align_rig_factory = Rig
    sem.alignRotationDone.connect(done.append)
    assert "beam is off" in mic.exchange_in_problem() or b.sem.state.get("hv_on")
    b.sem.state["hv_on"] = True
    mic.confirm = False
    assert mic.exchange_in_problem() == ""
    ui.backend.engine.run()  # running imaging is fine
    assert mic.exchange_in_problem() == ""
    sem.run_lock = "run"
    assert mic.exchange_in_problem()
    sem.run_lock = ""
    b.sem.set_magnification(1000).result(10)
    mic.exchange_in()
    qtbot.waitUntil(lambda: bool(done), timeout=120000)
    assert ui.main.sem.isVisible() and b.sem.magnification() == MAGNIFICATIONS[0]
    label, click, mag, n, width = looked[0]
    assert "recorded position" in label and click is False and mag == MAGNIFICATIONS[0]
    assert n > 512 and width > 1000.0  # the field at it, in more pixels
    if found:
        assert isinstance(done[0], dict) and len(looked) == 2, done
    else:
        assert isinstance(done[0], CupNotFound) and len(looked) == 1
        assert "Exchange In failed: no Faraday cup" in sem.log.toPlainText()
    qtbot.waitUntil(lambda: ui.backend.engine.state == EngineState.LIVE, timeout=20000)
    assert sem.busy is None and mic.exchange_in_problem() == ""
    ui.backend.engine.stop()


def test_litho_runs_on_the_simulated_backend(ui, qtbot, demo):
    """Beam preset, magnification, stage moves and a real (simulated-DAQ) exposure through BackendHardware."""
    from easyebl.microscope.sem import PRESET_KEYS

    mic = ui.backend.microscope
    mic.settings.beam_presets.append(dict({k: 10 for k in PRESET_KEYS}, name="test"))
    w = ui.open("litho")
    w.ask_on_close = False
    gds = Schedule.load(demo["schedule"]).exposures[0].path
    x, y, z, wd = _program_setup(w, mag=900)
    s = Schedule.from_ops([ColumnSetting(preset="test", field_size="t"),
                  Exposure(chip="A", path=gds, field_placement="bbox", layers=[1], dose_uC_cm2=0.08, step_nm=500.0)],
                 chips=[Chip("A", (300.0, 400.0), ChipHeight("constant", wd, z_um=z))])  # 0.08 µC/cm² · (0.5 µm)² / 200 pA = 1 µs
    s[1].mode = "stored"
    s[3].mode, s[3].current_pa = "typed", 200.0  # the typed 200 pA
    w.settings.set_position("Faraday cup", x + 500.0, y)  # parked there when the run is done
    w.set_schedule(s)
    assert w.run(confirm=False)
    qtbot.waitUntil(lambda: w.runner is None, timeout=180000)
    assert w.tab_schedule.states == ["done"] * 5, w.log_box.toPlainText()
    assert mic.sem.magnification() == 900
    assert w.hw.stage_position() == pytest.approx((x + 500.0, y), abs=1.0)  # parked at the Faraday cup
    assert w.hw.move_dialogs >= 9 and w.hw.move_dialog is None
    # a move in progress (e.g. the user's) is waited for; Z moves too
    z0 = mic.stage.positions["Z"]
    fut = mic.stage.move({"X": 310.0})
    assert mic.stage.busy
    w.hw.move_stage(320.0, 400.0, z0 + 5.0)
    assert fut.done() and w.hw.stage_position() == pytest.approx((320.0, 400.0), abs=1.0)
    assert w.hw.stage_z() == pytest.approx(z0 + 5.0, abs=1.0)


def test_an_exposure_holds_the_daq_with_the_sem_on_external_scan(ui):
    """BackendHardware.expose: the pattern streams with the SEM on external scan (DAQ X / Y) and the DAQ
    reserved; afterwards the SEM is back on its internal scan and the lease is free – also on failure."""
    from easyebl.litho.compiler import VectorScanSettings
    from easyebl.litho.coords import FieldMap
    from easyebl.litho.geometry import Pattern, rectangle
    from easyebl.litho.runner import params_for_dwell

    w = ui.open("litho")
    w.ask_on_close = False
    h = w.hw.handle
    assert h.has_external_control
    seen = []
    real = h.run_stream

    def stream(*a, **kw):
        seen.append((h.external_control, h.holds_lease))
        return real(*a, **kw)

    h.run_stream = stream
    pat = Pattern([rectangle(-2.0, -2.0, 2.0, 2.0)])
    rep = w.hw.expose(pat, params_for_dwell(0.5e-6, 0.5), FieldMap(), VectorScanSettings())
    assert seen == [(True, True)] and not rep.aborted
    assert h.external_control is not True and not h.holds_lease and ui.backend.manager.lease is None

    def broken(*a, **kw):
        raise RuntimeError("stream failed")

    h.run_stream = broken
    with pytest.raises(RuntimeError, match="stream failed"):
        w.hw.expose(pat, params_for_dwell(0.5e-6, 0.5), FieldMap(), VectorScanSettings())
    assert h.external_control is not True and ui.backend.manager.lease is None


def test_delay_corrections_in_the_schedule_settings(win, tmp_path):
    tab, st = win.tab_schedule, win.schedule.settings
    assert (st.beam_delay, st.image_lag) == ("calibrated", "calibrated")  # the default
    tab._show_delays()
    assert "never calibrated" in tab.l_delay.text() and "never calibrated" in tab.l_lag.text()
    tab.s_delay.setCurrentIndex(tab.s_delay.findData("typed"))
    tab.s_delay_us.setValue(2.5)
    tab.s_lag.setCurrentIndex(tab.s_lag.findData("off"))
    assert (st.beam_delay, st.beam_delay_us, st.image_lag) == ("typed", 2.5, "off")
    assert not tab.s_delay_us.isHidden() and tab.s_lag_us.isHidden() and tab.l_lag.text() == ""
    back = Schedule.load(win.schedule.save(str(tmp_path / "s.ebls.json")))
    tab.set_schedule(Schedule())
    assert tab.s_delay.currentData() == tab.s_lag.currentData() == "calibrated"
    tab.set_schedule(back)
    assert tab.s_delay.currentData() == "typed" and tab.s_delay_us.value() == 2.5 and tab.s_lag.currentData() == "off"


def test_beam_delay_measured_and_saved(ui, qtbot, tmp_path):
    """Calibration → Beam delay…: measured on the pattern under the beam (the SEM at Slow 2), saved on Save only;
    Abort and a missing pattern end it with the beam blanked and the DAQ free."""
    from easyebl.hal.simulated import FunctionSample
    from easyebl.litho.beamdelay import beam_delay_us, image_lag_us

    w = ui.open("litho")
    w.ask_on_close = False
    be = ui.backend.manager.backend
    be.params.stage_offset, be.params.sample_period_um, be.params.beam_blur = None, 0.0, None
    be.params.lag_tau_s, be.params.video_delay_s = 10e-6, 2e-6
    be.sample = FunctionSample(lambda x, y: 0.3 + 0.4 * (np.cos(2 * np.pi * (x + 0.03 * y))
                                                         * np.cos(2 * np.pi * (y - 0.03 * x)) > 0))
    w.a_beamdelay.trigger()
    d = w.beamdelay_window
    assert d.isVisible() and "never" in d.stored.text() and not d.b_save.isEnabled() and not d.b_abort.isVisible()
    d.b_measure.click()
    assert d.measuring and w._running_ui and not w.measure_beam_delay()  # one at a time
    qtbot.waitUntil(lambda: not d.measuring, timeout=60000)
    assert d.result is not None, d.step.text()
    assert d.result.delay_us == pytest.approx(9.0, abs=0.5), d.step.text()  # (the simulator's discrete lag)
    assert ui.backend.microscope.sem.state["scan"] == "2"
    assert not w._running() and not w._running_ui and w.settings.beam_delay_measured is None
    assert ui.backend.manager.lease is None and ui.backend.manager.beam_state.blank
    shot = os.environ.get("EASYEBL_SHOTS")
    if shot:
        d.grab().save(os.path.join(shot, "beam_delay.png"))
    d.b_save.click()
    kept = LithoSettings.load(w.settings.path).beam_delay_measured
    assert beam_delay_us(kept) == pytest.approx(d.result.delay_us) and not d.b_save.isEnabled()
    assert image_lag_us(kept) == pytest.approx(d.result.delay_us + 2, abs=0.2)  # + the detector, not the converter
    assert "never" not in d.stored.text()
    # the schedule settings use it
    tab = w.tab_schedule
    tab._show_delays()
    n = round(beam_delay_us(kept) / 2)
    assert f"→ {n} samples ({2 * n} µs)" in tab.l_delay.text() and tab.l_lag.text() == f"{image_lag_us(kept):.2f} µs"
    if shot:
        tab.s_lag.setCurrentIndex(tab.s_lag.findData("typed"))
        tab.settings_dialog.show()
        qtbot.wait(100)
        tab.settings_dialog.grab().save(os.path.join(shot, "schedule_settings.png"))
        tab.settings_dialog.hide()
        tab.s_lag.setCurrentIndex(0)
    # a run's images: corrected, then the SEM window's own setting again
    eng = w.hw.engine
    eng.update(lag_comp_s=1e-6)
    w.hw.set_image_lag(7.3)
    w.hw.set_image_lag(7.3)
    assert eng.config.lag_comp_s == pytest.approx(7.3e-6)
    w.hw.set_image_lag(None)
    assert eng.config.lag_comp_s == pytest.approx(1e-6)
    w.hw.set_image_lag(None)
    be.sample = FunctionSample(lambda x, y: 0.5 + 0 * x)
    d.b_measure.click()
    qtbot.waitUntil(lambda: not d.measuring, timeout=60000)
    assert "no pattern" in d.step.text() and w.settings.beam_delay_measured == kept
    be.params.realtime = True
    d.b_measure.click()
    qtbot.wait(300)
    d.b_abort.click()
    qtbot.waitUntil(lambda: not d.measuring, timeout=20000)
    assert "aborted" in d.step.text() and not w._running_ui and ui.backend.manager.lease is None


def test_field_calibration_in_the_program(ui, qtbot):
    """BackendHardware on the simulators: real stage moves, SEM captures and the simulated image following
    the stage – the standalone field calibration finds the simulators' hidden map (an identity beam calibration:
    as measured)."""
    from easyebl.app.backend import SIM_STAGE_TO_BEAM

    mic = ui.backend.microscope
    w = ui.open("litho")
    w.ask_on_close = False
    _program_setup(w)
    cfg = w.settings.find_field_size(w._field_size()).fieldcal_config
    cfg.position, cfg.settle_s, cfg.pattern = "tex", 0.1, "cross"
    cfg.auto_focus = False  # (the simulated SEM's auto focus takes minutes; _program_setup answers the prompts)
    assert w.run_field_calibration()
    cw = _calibration_waits(w, qtbot, timeout=180000)
    assert cw.banner.isHidden(), cw.banner_text.text()
    cw.b_accept.click()
    qtbot.waitUntil(lambda: w.runner is None, timeout=30000)
    assert w.calibration is not None, w.log_box.toPlainText()
    assert np.allclose(w.calibration.stage_to_beam, np.asarray(SIM_STAGE_TO_BEAM), atol=5e-3)
    assert w.calibration.position == (300.0, 300.0)
    cup = w.settings.faraday  # parked there
    assert mic.stage.positions["X"] == pytest.approx(cup.x, abs=1.0)  # (a move ends within 1 µm)
    assert LithoSettings.load(w.settings.path).fieldcal("t") is not None  # kept for the field size


def test_sem_center_with_stage_in_the_program(ui, qtbot):
    """Right click → Center with stage: the stage moves by the click's offset through the configured mirror."""
    sem = ui.open("sem")
    st = ui.backend.microscope.stage
    assert sem.stage_mirror == (True, False) and sem._stage() is st
    st.refresh(("X", "Y")).result(30)
    x0, y0 = st.positions["X"], st.positions["Y"]
    c = sem.engine.config.center_um
    sem.center_with_stage(c[0] + 4.0, c[1] - 3.0)  # behind the modal stage dialog, which closes itself
    assert st.positions["X"] == pytest.approx(x0 - 4.0, abs=1.0)  # (a move ends within 1 µm)
    assert st.positions["Y"] == pytest.approx(y0 - 3.0, abs=1.0)


def test_the_stage_motors_stay_on_while_a_field_is_held(ui, qtbot):
    """BackendHardware: a field's move leaves the X / Y motors on (also when the stage was there already), hold_stage(False)
    releases them; other moves release them at once."""
    import threading

    w = ui.open("litho")
    w.ask_on_close = False
    hw, st = w.hw, ui.backend.microscope.stage
    st.refresh(("X", "Y")).result(30)
    x, y = st.positions["X"], st.positions["Y"]

    def do(fn):
        t = threading.Thread(target=fn, daemon=True)
        t.start()
        qtbot.waitUntil(lambda: not t.is_alive(), timeout=60000)

    do(lambda: hw.move_stage(x + 100.0, y + 50.0))
    assert not st.held
    hw.hold_stage(True)
    do(lambda: hw.move_stage(x + 100.0, y + 50.0))  # there already
    assert st.held == {0}
    do(lambda: hw.hold_stage(False))
    assert not st.held and not hw.stage_held


def test_a_programmed_move_that_misses_is_asked_about_in_its_dialog(ui, qtbot, monkeypatch):
    """A lithography move that ends beyond the tolerance: Retry in the Stage moving dialog moves again, the caller sees
    nothing of it; Abort hands it on."""
    import threading

    w = ui.open("litho")
    w.ask_on_close = False
    hw, st = w.hw, ui.backend.microscope.stage
    st.refresh(("X", "Y")).result(30)
    x, y = st.positions["X"] + 200.0, st.positions["Y"] + 200.0
    real, misses = st._run_move, []

    def run_move(*a, **kw):
        end = dict(real(*a, **kw))
        if misses:
            end["Y"] -= misses.pop(0)
        return end

    monkeypatch.setattr(st, "_run_move", run_move)

    def move(answer):
        out, asked = {}, []

        def job():
            try:
                out["pos"] = hw.move_stage(x, y)
            except Exception as e:  # noqa: BLE001
                out["error"] = e

        t = threading.Thread(target=job, daemon=True)
        t.start()

        def step():
            d = hw.move_dialog
            if d is not None and d.problem is not None:
                asked.append(d.problem)
                (d.b_retry if answer == "retry" else d.b_abort).click()
            return not t.is_alive()

        timer = QtCore.QTimer(interval=50, timeout=step)
        timer.start()
        qtbot.waitUntil(lambda: not t.is_alive(), timeout=60000)
        timer.stop()
        return out, asked

    misses[:] = [2.5]
    out, asked = move("retry")
    assert out["pos"] == pytest.approx((x, y), abs=1.0) and len(asked) == 1 and "tolerance 1 µm" in asked[0]
    assert [n.split(":")[0] for n in hw.move_notes()] == ["stage move failed", "stage move"] and not hw.move_notes()
    misses[:] = [2.5]
    out, asked = move("abort")
    assert len(asked) == 1 and abs(out["pos"][1] - y) > 1.0  # (the runner refuses that position: StageError)


@pytest.mark.parametrize("how", ["finish", "abort"])
def test_stage_analysis_in_the_program(ui, qtbot, monkeypatch, how):
    """SEM → Tool → Stage analysis on the simulators: the stage moves, images are matched, the results written; after it
    the stage is back, the motors released and the magnification as before.  Abort: what was measured is kept."""
    import json
    import os

    from easyebl.imaging import stage_analysis as sa

    sem, b = ui.open("sem"), ui.backend.microscope
    st = b.stage
    st.refresh(("X", "Y")).result(30)
    b.sem.refresh(("MAG",)).result(30)
    mag = b.sem.magnification()
    other = 300 if mag != 300 else 500
    x0, y0 = st.positions["X"], st.positions["Y"]
    freed, real = [], st.free_motors
    monkeypatch.setattr(st, "free_motors", lambda *a: (freed.append(1), real(*a)))
    monkeypatch.setattr(sa, "STEPS_UM", (5.0, 20.0))
    monkeypatch.setattr(sa, "HELD_S", (0.0, 0.3))
    monkeypatch.setattr(sa, "FREE_S", (0.0, 0.3))
    d = sem.stage_analysis()
    assert d.isVisible() and d.sample.findText("Where the stage is now") >= 0 and d.mag.currentData() == 100
    d.sample.setCurrentIndex(d.sample.findText("Where the stage is now"))
    d.mag.setCurrentIndex(d.mag.findData(other))
    d.pixels.setItemData(0, 256)
    d.pixels.setCurrentIndex(0)
    d.repeats.setValue(1)
    d.longest.setValue(0.2)
    for k in ("reversal", "returns", "strategies") if how == "finish" else ():
        d.tests[k].setChecked(False)
    assert "images" in d.info.text() and "Z, T and R stay" in d.info.text()
    assert d.start(confirm=False), d.status.text()
    assert d.isModal() and not d.b_start.isEnabled() and d.b_abort.isEnabled()
    d.reject()  # Esc: not while it runs
    assert d.isVisible()
    if how == "abort":
        qtbot.waitUntil(lambda: len(d.points) >= 4 or d.run is None, timeout=60000)
        assert d.run is not None, d.status.text()
        d.b_abort.click()
    qtbot.waitUntil(lambda: d.run is None, timeout=240000)
    assert not d.isModal() and d.isVisible() and d.b_start.isEnabled() and freed
    assert b.sem.magnification() == mag and not st.busy
    s = d.summary
    files = set(os.listdir(d.folder))
    assert {"log.jsonl", "moves.csv", "summary.json", "summary.txt", "images"} <= files
    head, moves, records = sa.load(d.folder)
    assert len(records) == s["images"] == len(os.listdir(os.path.join(d.folder, "images")))
    assert head["info"]["stage"]["backlash_um"] == st.backlash_um and json.load(open(os.path.join(d.folder, "summary.json"), encoding="utf-8"))
    if how == "abort":
        assert "Stopped: aborted" in d.status.text() and "NOT FINISHED" in d.text.toPlainText()
    else:
        assert d.status.text().startswith("Finished."), d.status.text()
        assert (st.positions["X"], st.positions["Y"]) == pytest.approx((x0, y0), abs=1.0)
        # the simulated stage is as good as its encoders; its beam map is 0.6 % off (SIM_STAGE_TO_BEAM)
        assert s["scale"]["x"] == pytest.approx(1.006, abs=0.01) and max(s["noise"]["sigma_um"]) < 1.0
        assert all(abs(k["error_um"]) < 2.0 for k in s["small_steps"]) and "release_um" in s
        assert not any(abs(v) > 2.0 for v in s["start_to_end_um"])
    d.close()
    assert not d.isVisible()


def test_stage_backlash_check_in_the_program(ui, qtbot):
    """SEM → Tool → Stage backlash check on the simulators: the stage's own moves; the simulated stage passes."""
    from easyebl.imaging import stage_analysis as sa

    sem, b = ui.open("sem"), ui.backend.microscope
    st = b.stage
    st.refresh(("X", "Y")).result(30)
    b.sem.refresh(("MAG",)).result(30)
    mag = b.sem.magnification()
    d = sem.stage_check()
    assert d.windowTitle() == "Stage backlash check" and d.tests_box.isHidden()
    assert f"approach {st.backlash_um:g} µm" in d.info.text() and d.target.value() == 2.0
    d.sample.setCurrentIndex(d.sample.findText("Where the stage is now"))
    d.mag.setCurrentIndex(d.mag.findData(300))
    d.pixels.setItemData(0, 256)
    d.pixels.setCurrentIndex(0)
    d.repeats.setValue(1)
    d.longest.setValue(0.1)
    assert d.start(confirm=False), d.status.text()
    qtbot.waitUntil(lambda: d.run is None, timeout=240000)
    assert "Passed" in d.status.text(), (d.status.text(), d.text.toPlainText())
    assert d.summary["arrivals"] == 9 and d.text.toPlainText().startswith("PASSED") and "stage check" in d.folder
    assert all(m["own_approach"] for m in sa.load(d.folder)[1]) and b.sem.magnification() == mag
    d.close()


def test_stage_periodic_error_in_the_program(ui, qtbot, tmp_path, monkeypatch):
    """SEM → Tool → Stage periodic error on the simulators with wrong encoders: measured, in use at once, kept in the
    settings; Stop keeps the old curves; Clear, Save and Load; nothing is changed while a schedule runs."""
    import os

    from easyebl.app.backend import SIM_STAGE_TO_BEAM
    from easyebl.microscope.correction import AxisCorrection, StageCorrection
    from easyebl.microscope.settings import MicroscopeSettings

    sem, b = ui.open("sem"), ui.backend.microscope
    st = b.stage
    real = StageCorrection({"X": AxisCorrection(((1000.0, 4.2, 3.7), (500.0, -3.4, -0.3))), "Y": AxisCorrection(((1000.0, 3.1, 1.1),))})
    st.refresh(("X", "Y")).result(30)
    b.sem.refresh(("MAG",)).result(30)
    mag = b.sem.magnification()
    x0 = np.array([st.encoder[a] for a in "XY"])
    sem.engine.handle.manager.backend.params.stage_offset = lambda: tuple(np.asarray(SIM_STAGE_TO_BEAM) @ (
        np.array([real.true(a, st.encoder[a]) for a in "XY"]) - x0))
    d = sem.stage_periodic_error()
    assert d.windowTitle() == "Stage periodic error" and "no curve" in d.axes["X"].text.text()
    assert not d.cb_correct.isEnabled() and not d.b_clear.isEnabled() and not d.b_save.isEnabled() and d.b_load.isEnabled()
    d.sample.setCurrentIndex(d.sample.findText("Where the stage is now"))
    d.mag.setCurrentIndex(d.mag.findData(500))
    assert "too small" in d.info.text() and not d.start(confirm=False)
    d.mag.setCurrentIndex(d.mag.findData(100))
    d.pixels.setItemData(0, 384)
    d.pixels.setCurrentIndex(0)
    assert "18 images along X, then Y" in d.info.text()
    assert d.start(confirm=False), d.status.text()
    assert d.isModal() and not d.b_start.isEnabled() and not d.b_load.isEnabled()
    qtbot.waitUntil(lambda: d.run is None, timeout=400000)
    assert "New curves in use" in d.status.text(), d.status.text()
    assert st.correcting and b.sem.magnification() == mag and not d.isModal()
    for a in "XY":
        assert max(abs(st.correction.axes[a].error(v) - real.axes[a].error(v)) for v in range(0, 1000, 20)) < 1.0
        n = [len(k.getData()[0]) for k in d.axes[a].dots]
        assert sum(n) == 18 and min(n) >= 8 and len(d.axes[a].c_used.getData()[0]) > 100
    assert d.cb_correct.isChecked() and "18 of 18 points" in d.axes["Y"].text.text()
    s = MicroscopeSettings.load(b.settings.path)
    assert s.stage_correcting and StageCorrection.from_dict(s.stage_correction) == st.correction
    assert os.path.isfile(os.path.join(d.folder, "result.json")) and len(os.listdir(os.path.join(d.folder, "images"))) == 36
    # stopped: the old curves stay, switched as before
    old = st.correction
    d.cb_correct.click()
    assert not st.correcting and "switched off" in d.axes["X"].text.text()
    d.cb_correct.click()
    assert st.correcting and d.start(confirm=False), d.status.text()
    qtbot.waitUntil(lambda: len(d._fits) > 0 or d.run is None, timeout=60000)
    d.b_abort.click()
    qtbot.waitUntil(lambda: d.run is None, timeout=120000)
    assert "Stopped" in d.status.text() and st.correction is old and st.correcting, d.status.text()
    # saved, cleared, loaded
    path = str(tmp_path / "curve.json")
    assert d.save(path) and d.clear(confirm=False) and st.correction is None and not st.correcting
    assert MicroscopeSettings.load(b.settings.path).stage_correction is None and "no curve" in d.axes["X"].text.text()
    (tmp_path / "bad.json").write_text("{}")
    assert not d.load(str(tmp_path / "bad.json"), confirm=False) and "Not loaded" in d.status.text()
    assert d.load(path, confirm=False) and st.correction == old and st.correcting
    monkeypatch.setattr(sem, "run_lock", "run")
    assert not d.clear(confirm=False) and st.correction == old and "schedule is running" in d.status.text()
    d.cb_correct.click()
    assert st.correcting and d.cb_correct.isChecked()
    d.close()


def test_a_schedule_switches_the_stage_correction(ui, qtbot):
    """Schedule settings: on (the default) or off while it runs, the Stage panel's switch as before afterwards."""
    from easyebl.microscope import StageBusy
    from easyebl.microscope.correction import AxisCorrection, StageCorrection

    hw, st = ui.open("litho").hw, ui.backend.microscope.stage
    st.refresh(("X", "Y")).result(30)
    assert "WARNING" in hw.correct_stage(True) and not st.correcting and hw.correct_stage(None) == ""
    st.set_correction(StageCorrection({"X": AxisCorrection(((1000.0, 5.0, 0.0),))}))
    assert "corrected" in hw.correct_stage(True) and st.correcting
    with pytest.raises(StageBusy, match="schedule"):
        st.set_correcting(False)
    assert hw.correct_stage(True) and "off again" in hw.correct_stage(None) and not st.correcting  # (Retry of the start: twice)
    st.set_correcting(True)
    assert "not corrected" in hw.correct_stage(False) and not st.correcting
    assert "on again" in hw.correct_stage(None) and st.correcting


def test_a_click_right_after_the_magnification_was_turned(ui, qtbot):
    """The magnification turned on the SEM itself and not polled yet: Center with stage / beam read it and
    move by the clicked share of the field now."""
    sem, b = ui.open("sem"), ui.backend.microscope
    b.sem.set_polling(False)
    b.sem.refresh(("MAG", "ROTATION")).result(30)
    sem.engine.update(width_um=0.5 * sem.engine.calibration.field_size_um)  # room for a beam shift
    last = sem._last_seq
    sem.engine.single()
    qtbot.waitUntil(lambda: sem._last_seq != last and sem.view.frame().complete, timeout=30000)
    said = []
    sem.notify = said.append
    b.stage.refresh(("X", "Y")).result(30)
    before, mag = dict(b.stage.positions), b.sem.magnification()
    dev = ui.backend.microscope.link.session.sem
    dev.set_magnification(800 if mag != 800 else 1200)  # past easyEBL's own reading
    assert b.sem.magnification() == mag
    new = 800 if mag != 800 else 1200
    c, field = sem.engine.config.center_um, sem.view.frame().calibration.field_size_um
    dx, dy = 0.2 * field, -0.15 * field
    sem.center_with_stage(c[0] + dx, c[1] + dy)
    assert b.sem.magnification() == new and "asked for" in said[-1]
    r = mag / new  # the field now / the field the image is labelled with
    assert abs(dx * r - dx) > 2.5  # (more than the stage's tolerance)
    assert b.stage.positions["X"] == pytest.approx(before["X"] - dx * r, abs=1.0)
    assert b.stage.positions["Y"] == pytest.approx(before["Y"] + dy * r, abs=1.0)
    # Center with beam: turned once more, the image still labelled with the field it was scanned at
    dev.set_magnification(mag * 2)
    assert b.sem.magnification() == new
    sem._center_at(0.1 * field, -0.05 * field)
    assert b.sem.magnification() == mag * 2
    assert sem.engine.config.center_um == pytest.approx((0.05 * field, -0.025 * field), rel=1e-3)
    b.sem.set_polling(True)


@pytest.mark.parametrize("what", ["stage", "rotation"])
def test_a_click_after_the_stage_or_the_rotation_changed_moves(ui, qtbot, what):
    """The stage moved, or the scan rotation turned on the SEM, since the last completed scan: Center with
    stage / beam move all the same."""
    sem, b = ui.open("sem"), ui.backend.microscope
    b.sem.refresh(("MAG", "ROTATION")).result(30)
    b.stage.refresh(("X", "Y")).result(30)
    said = []
    sem.notify = said.append

    def scan():
        last = sem._last_seq
        sem.engine.single()
        qtbot.waitUntil(lambda: sem._last_seq != last and sem.view.frame().complete, timeout=30000)

    sem.engine.update(width_um=0.5 * sem.engine.calibration.field_size_um)  # room for a beam shift
    scan()
    if what == "stage":
        b.stage.move({"X": 40.0}, relative=True).result(60)
    else:
        b.link.session.sem.command("ROTATION 5")
        b.link.session.sem.command("ROTATION ON")
    c, before = sem.engine.config.center_um, dict(b.stage.positions)
    sem.center_with_stage(c[0] + 10.0, c[1])
    assert "asked for" in said[-1] and abs(b.stage.positions["X"] - before["X"]) > 5.0
    sem._center_at(c[0] + 4.0, c[1] - 3.0)
    assert sem.engine.config.center_um == pytest.approx((c[0] + 4.0, c[1] - 3.0))


def test_the_wd_on_the_calibration_sample_is_noted(win, monkeypatch):
    p, st, hw = win.settings.calibration, win.settings, win.hw
    saves = []
    monkeypatch.setattr(win, "_save_settings_quietly", lambda: saves.append(st.grid_focus))
    st.grid_focus = None

    def at(dx, wd, z=ZC):
        hw.readback, hw.wd, hw.z = np.array([p.x + dx, p.y]), wd, z
        win._tick()
        return st.grid_focus

    assert at(3100.0, 11.2) is None  # not on the sample
    assert at(2900.0, 11.9) == {"wd_mm": 11.9, "z_um": ZC} and at(0.0, 11.95, ZC - 50)["z_um"] == ZC - 50
    assert not saves
    assert at(5000.0, 11.1)["wd_mm"] == 11.95 and saves == [st.grid_focus]  # left: written once, kept
    monkeypatch.setattr(hw, "stage_busy", lambda: True, raising=False)
    assert at(0.0, 11.1)["wd_mm"] == 11.95  # passing by
    monkeypatch.setattr(hw, "stage_busy", lambda: False)
    # a run leaves a chip's WD there: not a focus on the sample, until it is changed
    monkeypatch.setattr(win, "_running", lambda: True)
    assert at(0.0, 11.3)["wd_mm"] == 11.95
    win._on_event("grid_focus", {"focus": {"wd_mm": 11.97, "z_um": ZC}})
    monkeypatch.setattr(win, "_running", lambda: False)
    assert at(0.0, 11.3)["wd_mm"] == 11.97 and at(0.0, 11.3)["wd_mm"] == 11.97
    assert at(0.0, 11.96)["wd_mm"] == 11.96
    assert win._make_runner().grid_focus == st.grid_focus
    assert LithoSettings.load(st.save(str(st.path) + ".x")).grid_focus == st.grid_focus


def test_center_with_stage_uses_the_calibration_of_the_magnification_now(win):
    from easyebl.litho.coords import S3000_AXES
    from easyebl.litho.fieldcal import Condition, FieldCalResult

    sizes = {f.name: f for f in win.settings.field_sizes}
    for name, mrad in (("250 µm", 10.0), ("500 µm", 30.0)):
        win.settings.fieldcals[name] = FieldCalResult.typed_rotation(
            mrad, win.axes, Condition(float(sizes[name].magnification), None, None, name), 100.0)
    win.settings.beamcals.clear()
    win.schedule.field_size = "250 µm"

    def turn(m):  # mrad of the move against the stage axes
        r = np.linalg.inv(m) @ np.linalg.inv(S3000_AXES.matrix)
        return 1e3 * np.arctan2(r[1, 0], r[0, 0])

    win.hw.rotation = sizes["250 µm"].rotation_deg
    win.hw.mag = 500
    m = win._stage_move_map()
    assert turn(m) == pytest.approx(10.0, abs=0.01)
    win.hw.mag = 250  # the column is at another field size than the schedule's
    assert turn(win._stage_move_map()) == pytest.approx(30.0, abs=0.01)
    win.hw.mag = 200  # none has it: the closest
    assert turn(win._stage_move_map()) == pytest.approx(30.0, abs=0.01)
    # the scan rotation is not the field size's: positive turns the field rotation negative
    ref, deg = sizes["250 µm"].rotation_deg, 1e3 * np.radians(1.0)
    win.hw.mag = 500
    for d in (4, -3):
        win.hw.rotation = (ref + d) % 360
        assert turn(win._stage_move_map()) == pytest.approx(10.0 - d * deg, abs=0.01)


def test_focus_prompt_in_the_program(ui, qtbot):
    """Before a beam calibration: the SEM window scans live, a prompt that does not block it waits for Continue /
    Abort; the scan stops after.  A run starts with the SEM in RUN mode on Slow scan 2."""
    w = ui.open("litho")
    w.ask_on_close = False
    eng = ui.backend.engine
    for answer in (True, False):
        out = {}
        threading.Thread(target=lambda: out.setdefault("ok", w.hw.ask_focus("focus here")), daemon=True).start()
        qtbot.waitUntil(lambda: w.hw.focus_prompt is not None and w.hw.focus_prompt.isVisible(), timeout=10000)
        d = w.hw.focus_prompt
        assert not d.isModal() and "focus here" in d.text.text()
        qtbot.waitUntil(lambda: eng.is_scanning, timeout=10000)
        (d.b_continue if answer else d.b_abort).click()
        qtbot.waitUntil(lambda: "ok" in out, timeout=10000)
        assert out["ok"] is answer and w.hw.focus_prompt is None
        qtbot.waitUntil(lambda: not eng.is_scanning, timeout=10000)
    sem = ui.backend.microscope.sem
    sem.set_running(False).result(10)
    sem.set_scan("F").result(10)
    w.hw.prepare_run()
    assert sem.state["running"] is True and sem.state["scan"] == "2"
    # already so: nothing is sent (the SEM refuses RUN ON when running, E2)
    sim = ui.backend.microscope.link.session.simulator
    n = len(sim.received)
    w.hw.prepare_run()
    assert not [x for x in sim.received[n:] if x.startswith(("#RUN", "#SCAN", "RUN ", "SCAN "))], sim.received[n:]


def test_auto_focus_at_and_after_the_focus_prompt_in_the_program(ui, qtbot):
    """While the run waits for a focus by hand A. F. works (the whole search); focus_near() from the run's
    thread shows the same window over the full field, and Abort cancels it."""
    w, sem = ui.open("litho"), ui.open("sem")
    w.ask_on_close = False
    b = ui.backend.microscope
    b.sem.set_magnification(500).result(10)  # (the simulated sample has detail at this scale)
    b.sem.set_hv(30).result(5)
    b.sem.set_focus("C", 10670).result(5)
    b.sem.set_focus("F", 2450).result(5)
    b.sem.set_stigmator("X", 2400).result(5)
    b.sem.set_stigmator("Y", 1808).result(5)
    w._set_running_ui(True)
    assert not sem.a_af.isEnabled()
    out = {}
    threading.Thread(target=lambda: out.setdefault("ok", w.hw.ask_focus("focus here")), daemon=True).start()
    qtbot.waitUntil(lambda: w.hw.focus_prompt is not None and w.hw.focus_prompt.isVisible(), timeout=10000)
    qtbot.waitUntil(lambda: ui.backend.engine.is_scanning and sem.a_af.isEnabled(), timeout=10000)
    sem.a_af.trigger()
    qtbot.waitUntil(lambda: b.autotune.last_result is not None and sem.busy is None, timeout=90000)
    assert b.autotune.last_result.ok and b.autotune.last_result.kind == "focus"
    w.hw.focus_prompt.b_continue.click()
    qtbot.waitUntil(lambda: "ok" in out, timeout=10000)
    assert out["ok"] and w.run_lock == "run" and not sem.a_af.isEnabled()
    threading.Thread(target=lambda: out.setdefault("r", w.hw.focus_near()), daemon=True).start()
    qtbot.waitUntil(lambda: sem.busy is not None and sem.busy.kind == "tune" and bool(sem.busy.plot.points), timeout=20000)
    w.hw.abort()
    qtbot.waitUntil(lambda: "r" in out and sem.busy is None, timeout=30000)
    assert not out["r"].ok and "cancelled" in out["r"].message
    w._set_running_ui(False)


def test_the_alignment_prompt_in_the_program(ui, qtbot):
    """The Global Align passes disagree: Repeat / Continue anyway / Abort."""
    w = ui.open("litho")
    w.ask_on_close = False
    for k, want in enumerate(("repeat", "continue", "abort")):
        out = {}
        threading.Thread(target=lambda: out.setdefault("a", w.hw.ask_alignment("passes differ")), daemon=True).start()
        qtbot.waitUntil(lambda: getattr(w.hw, "alignment_box", None) is not None
                        and w.hw.alignment_box.isVisible(), timeout=10000)
        box = w.hw.alignment_box
        assert "passes differ" in box.text()
        # on top and not modal, the Lithography tab forward: the Litho view stays usable
        assert box.windowModality() == QtCore.Qt.NonModal and QtWidgets.QApplication.activeModalWidget() is None
        assert box.windowFlags() & QtCore.Qt.WindowStaysOnTopHint and ui.main.active_key() == "litho"
        ui.main.show_tab("sem")  # (the next one brings it forward again)
        box.buttons()[[b.text() for b in box.buttons()].index(("Repeat", "Continue anyway", "Abort")[k])].click()
        qtbot.waitUntil(lambda: "a" in out, timeout=10000)
        assert out["a"] == want


def test_choosing_or_reloading_a_gds_file_reads_it_again(win, tmp_path):
    """The same GDS file chosen again – or the ⟳ button – reads it from disk: a changed file updates the fields."""
    import gdstk

    path = str(tmp_path / "pat.gds")

    def write(n, top="TOP"):
        lib = gdstk.Library(unit=1e-6, precision=1e-9)
        t = lib.new_cell(top)
        for k in range(n):
            c = lib.new_cell(f"F{k}")
            c.add(gdstk.rectangle((-10, -10), (10, 10), layer=1))
            t.add(gdstk.Reference(c, (300.0 * k, 0)))
        lib.write_gds(path)

    write(2)
    s = Schedule.from_ops([ColumnSetting(field_size="250 µm"), Exposure(chip="A", path=path, field_placement="bbox")], chips=[Chip("A", ORIGIN, _focus())])
    win.set_schedule(s)
    i = s.operations.index(s.exposures[0])
    win.tab_schedule.select(i)
    win.replan()
    assert len(win._plan_of(s.exposures[0]).fields) == 2
    write(3)
    win.set_pattern_file(i, path)  # the same file, chosen again
    win.replan()
    assert len(win._plan_of(s.exposures[0]).fields) == 3
    # ⟳ in the editor: reloaded; a top cell no longer in the file falls back to the only top cell
    s.exposures[0].top = "TOP"
    write(4, top="NEW")
    win.tab_schedule.editor.b_reload.click()
    assert s.exposures[0].top == "" and len(win._plan_of(s.exposures[0]).fields) == 4
    # the Writing order combo box (Pattern group): Serpentine first and chosen; a choice is the Exposure's
    from easyebl.litho.writer import ORDERS

    combo = win.tab_schedule.editor.order
    assert [combo.itemText(k) for k in range(combo.count())] == list(ORDERS.values())
    assert combo.itemText(0) == "Serpentine" and combo.currentData() == "serpentine"
    combo.setCurrentIndex(combo.findData("y"))
    assert s.exposures[0].order == "y" and combo.currentText() == "By Y position (CCS)"
    assert win.view.sim_fields[0].params().order == "y"
    assert "reloaded pat.gds: 4 field(s)" in win.log_box.toPlainText()
    os.remove(path)
    assert not win.reload_pattern_file(i) and "ERROR reloading" in win.log_box.toPlainText()
    assert s.exposures[0].path  # unchanged


def test_the_selected_exposure_is_thicker_in_its_own_colour(win, tmp_path):
    """Selected: the outlines thicker – the colour stays plain / by Field / by Dose (the toolbar's choice)."""
    from easyebl.litho.module.view import C_PATTERN, SEL_WIDTH

    path = _dose_gds(tmp_path)
    s = Schedule.from_ops([ColumnSetting(field_size="250 µm"), Exposure(chip="A", path=path, field_placement="bbox")], chips=[Chip("A", ORIGIN, _focus())])
    win.set_schedule(s)
    win.tab_schedule.select(s.operations.index(s.exposures[0]))
    win.replan()
    v = win.view

    def drawn(items):
        return [it for it in items if it.xData is not None and len(it.xData)]

    assert drawn([v._selected]) and not drawn([v._patterns])
    pen = v._selected.opts["pen"]
    assert pen.widthF() == SEL_WIDTH and pen.color().getRgb()[:3] == C_PATTERN
    win.a_color_field.setChecked(True)
    assert not drawn([v._selected]) and not drawn(v._colored) and len(drawn(v._colored_sel)) == 2
    assert all(it.opts["pen"].widthF() == SEL_WIDTH for it in drawn(v._colored_sel))
    win.a_color_dose.setChecked(True)
    n = len(drawn(v._colored_sel))
    assert n >= 1 and not drawn([v._selected]) and not drawn(v._colored)
    win.tab_schedule.select(0)  # another step: the same colours, thin
    win.replan()
    assert not drawn(v._colored_sel) and len(drawn(v._colored)) == n


def test_measure_beam_current_step_dose_and_the_column_current(win, demo, qtbot):
    """The fixed Measure beam current step (skippable, and one can be added): its typed current
    (100 pA by default) is used when skipped, else it is the reference the plan uses until the step
    has measured one; the Column setting has no current; the Exposure's
    dose in µC/cm², its dwell from the current; no current with the step skipped: an error on the
    Exposure."""
    from easyebl.litho.schedule import BeamCurrentStep

    gds = Schedule.load(demo["schedule"]).exposures[0].path
    s = Schedule.from_ops([ColumnSetting(field_size="250 µm"), Exposure(chip="A", path=gds, field_placement="bbox", dose_uC_cm2=300.0, step_nm=20.0)],
                 chips=[Chip("A", ORIGIN, _focus())])
    win.set_schedule(s)
    assert [o.TYPE for o in win.schedule] == ["column", "beam_calibration", "field_calibration", "beam_current", "exposure"]
    tab = win.tab_schedule
    tab.select(0)
    assert not [sp for sp in tab.editor.subs["column"].findChildren(QtWidgets.QDoubleSpinBox) if "pA" in sp.suffix()]
    tab.select(3)  # (the Field setting's row)
    cur = tab.editor.subs["current"]
    cs = cur.current_field
    assert cs.isEnabled() and cs.value() == 100.0  # measured: the typed current is the reference
    tab.select(4)
    text = tab.editor.readout.text()
    assert "Dwell 12 µs/point at 100 pA" in text and "measured beam current" in text
    win.replan()
    assert tab.row_text(4, 1) == "300 µC/cm² · 12 µs · 20 nm" and tab.row_text(3, 1) == "100 pA (ref.)"  # not measured yet
    # measured (the run's event): the list and the editor show the dwell and beam time at that current
    win.sig.event.emit("beam_current", {"current_pa": 200.0, "index": 2, "centre_um": (0.0, 0.0)})
    qtbot.waitUntil(lambda: tab.row_text(4, 1) == "300 µC/cm² · 10 µs · 25.8 nm")  # 300 µC/cm² · (20 nm)² / 200 pA
    # kept for the Beam monitor's "Last measured at Faraday cup" (litho.json); a map's centre reading too
    assert win.settings.cup_current_pa == 200.0 and LithoSettings.load(win.settings.path).cup_current_pa == 200.0
    win.sig.event.emit("cup_current", {"current_pa": 198.0, "index": 2, "where": "map centre"})
    qtbot.waitUntil(lambda: LithoSettings.load(win.settings.path).cup_current_pa == 198.0)
    assert win.measured_pa == 200.0  # (the dwell still from the step's reading)
    assert tab.row_text(3, 1) == tab.row_text(0, 1) == "200 pA" and " – ≈ " in tab.row_text(4)
    p = win.plans[4]
    # (the dwell written: 6 µs is 3 samples at 0.5 MS/s, below 5: 10 µs, the step wider; the beam time: the dose's)
    assert p.dwell_s == pytest.approx(10e-6) and p.beam_time_s == pytest.approx(p.points * 6e-6) and p.points > 0
    tab.select(4)
    assert "Dwell 6 µs/point at 200 pA" in tab.editor.readout.text() and "beam time ≈" in tab.editor.readout.text()
    # Clear Measured Current (top right of the tree): back to the typed reference current
    assert tab.b_clear_current.isEnabled()
    tab.b_clear_current.click()
    assert win.measured_pa is None and win.measured_map is None and not tab.b_clear_current.isEnabled()
    assert tab.row_text(3, 1) == "100 pA (ref.)" and tab.row_text(4, 1) == "300 µC/cm² · 12 µs · 20 nm"
    assert not any("no beam current" in w for i, w in win.validate() if i == 4)
    # the Field setting's Beam current group
    tab.select(3)
    assert tab.editor.title.text() == "Field setting: 250 µm"
    cur = tab.editor.subs["current"]
    cw = cur.cup_width
    assert win.schedule[3].view_um is None and cw.value() == 0 and cw.text() == "Full field"
    cw.setValue(40.0)
    assert win.schedule[3].view_um == 40.0
    cw.setValue(0.0)
    assert win.schedule[3].view_um is None
    # the mode: Measure at centre by default; Measure beam current map shows the map's settings (a 4 × 4 grid
    # over 80 % of the field)
    from easyebl.litho.schedule import CURRENT_MODES

    mg, mc = cur.map_group, cur.mode_combo
    assert [mc.itemText(k) for k in range(mc.count())] == list(CURRENT_MODES.values())
    assert mc.itemText(3) == "Use saved map and measure at centre"
    assert mc.currentData() == "centre" and not mg.isVisibleTo(cur) and cw.isVisibleTo(cur)
    mc.setCurrentIndex(mc.findData("map"))
    assert mg.isVisibleTo(cur)
    cur.map_nx.setValue(5)
    cur.map_extent.setValue(60.0)
    op = win.schedule[3]
    assert op.mode == "map" and op.map_n == (5, 4) and op.map_extent == pytest.approx(0.6) and "mapped 5×4" in op.summary()
    assert Schedule.from_dict(win.schedule.to_dict())[3].map_n == (5, 4)
    from easyebl.litho.currentmap import CurrentMap

    win.sig.event.emit("beam_current", {"current_pa": 200.0, "index": 2, "centre_um": (0.0, 0.0)})
    win.sig.event.emit("beam_current_map", {"index": 2, "current_map": CurrentMap([[0, 0], [40, 0]], [1.0, 0.95], 200.0)})
    qtbot.waitUntil(lambda: tab.row_text(3, 1) == "200 pA, map -5.0…+0.0 %")
    mc.setCurrentIndex(mc.findData("centre"))
    assert not mg.isVisibleTo(cur)
    win.measured_pa = win.measured_map = None
    # Use saved map and measure at centre: none saved for the field size – an error in the plan; saved – fine
    win.settings.current_maps.pop(win.schedule.field_size, None)
    mc.setCurrentIndex(mc.findData("saved_map"))
    assert win.schedule[3].mode == "saved_map" and "the saved current map" in win.schedule[3].summary()
    assert any("no beam current map saved" in w for i, w in win.validate() if i == 3)
    win.settings.current_maps[win.schedule.field_size] = CurrentMap([[0, 0]], [1.0])
    assert not any("no beam current map saved" in w for i, w in win.validate() if i == 3)
    win.settings.current_maps.pop(win.schedule.field_size, None)
    # Use typed value: the typed current; none → the Exposure cannot run
    mc.setCurrentIndex(mc.findData("typed"))
    assert win.schedule[3].mode == "typed" and cur.current_field.isVisibleTo(cur) and not cw.isVisibleTo(cur)
    assert not any("no beam current" in w for i, w in win.validate() if i == 4)  # the typed 100 pA
    assert tab.row_text(3, 1) == "100 pA"
    cur.current_field.setValue(0.0)
    assert any("no beam current" in w for i, w in win.validate() if i == 4)
    assert tab.row_text(3, 1) == "– pA"
    tab.select(4)
    assert "0 pA" in tab.editor.readout.text()
    tab.select(3)
    cs = tab.editor.subs["current"].current_field
    assert isinstance(cs, QtWidgets.QDoubleSpinBox) and cs.isEnabled()
    cs.setValue(100.0)
    assert win.schedule[3].current_pa == 100.0
    tab.select(4)
    assert "Dwell 12 µs/point at 100 pA" in tab.editor.readout.text()  # 300 µC/cm² · (20 nm)² / 100 pA
    dose = [sp for sp in tab.editor.findChildren(QtWidgets.QDoubleSpinBox) if "µC/cm²" in sp.suffix()][0]
    dose.setValue(150.0)
    assert win.schedule[4].dose_uC_cm2 == 150.0 and "Dwell 6 µs/point" in tab.editor.readout.text()
    assert not any("no beam current" in w for i, w in win.validate() if i == 4)
    # another Field setting has a Beam current of its own (Measure at centre, 100 pA the reference)
    tab.add_field()
    f2 = win.schedule.fields[1]
    assert isinstance(f2.current, BeamCurrentStep) and f2.current.mode == "centre" and f2.current.current_pa == 100.0


def test_the_exposure_array(win, tmp_path, qtbot):
    """The Exposure's optional Array group: copies × dose factor increment; the table's dose · dwell
    column shows the range; Color by Dose shows the copies' factors and the cut at the field edge;
    each copy its own field when not in the same field."""
    import gdstk

    lib = gdstk.Library(unit=1e-6, precision=1e-9)
    c = lib.new_cell("A")
    c.add(gdstk.rectangle((-20, -20), (20, 20), layer=1))
    top = lib.new_cell("TOP")
    top.add(gdstk.Reference(c, (0, 0)))
    path = str(tmp_path / "one.gds")
    lib.write_gds(path)
    s = Schedule.from_ops([ColumnSetting(field_size="250 µm"),
                  Exposure(chip="A", path=path, field_placement="bbox", dose_uC_cm2=300.0, step_nm=20.0)], chips=[Chip("A", ORIGIN, _focus())])
    s[3].mode, s[3].current_pa = "typed", 100.0
    win.set_schedule(s)
    tab = win.tab_schedule
    tab.select(4)
    win.replan()
    ed = tab.editor
    assert not ed.array_group.isChecked() and tab.row_text(4, 1) == "300 µC/cm² · 12 µs · 20 nm"
    ed.array_group.setChecked(True)
    qtbot.waitUntil(lambda: getattr(ed, "array_info", None) is not None and ed.op.array)
    ed.array_ny.setValue(1)
    ed.array_nx.setValue(3)
    ed.array_step.setValue(0.5)
    op = win.schedule[4]
    assert op.array_n == (3, 1) and op.array_dose_step == 0.5 and "1.000 … 2.000" in ed.array_info.text()
    assert op.array_same_field and not op.array_centered
    win.replan()
    assert tab.row_text(4, 1) == "300–600 µC/cm² · 12–24 µs · 20 nm" and "array 3×1" in tab.row_text(4)
    # 3 copies 50 µm apart in the 200 µm field: the third (x 80 … 120) cut at the field's edge
    op.array_pitch = (50.0, 0.0)
    win.replan()
    p = win.plans[4]
    assert len(p.fields) == 1 and p.fields[0].fov_check.ok and not p.fields[0].warnings
    assert p.fields[0].fov_check.bbox_xcs[2] == pytest.approx(100.0, abs=0.01)
    v = win.view
    tab.select(0)  # not drawn as selected
    win.replan()
    win.a_color_dose.setChecked(True)
    assert v.dose_range == pytest.approx((1.0, 2.0)) and v.colorbar.isVisibleTo(v)
    filled = [it for it in v._colored if it.xData is not None and len(it.xData)]
    assert len(filled) == 3  # 1.0, 1.5, 2.0
    reach = max(np.nanmax(np.abs(it.xData - ORIGIN[0])) for it in filled)
    assert reach == pytest.approx(100.0, abs=0.01)  # drawn cut at the field's edge (the stage's X is mirrored)
    # the beam time: the first two copies whole, the third 20 µm wide
    assert p.points == pytest.approx((1600 + 1.5 * 1600 + 2.0 * 20 * 40) / 0.02 ** 2, rel=1e-3)
    # a field per copy
    op.array_same_field = False
    win.replan()
    assert [f.name for f in win.plans[4].fields] == ["A #1 [0,0]", "A #1 [1,0]", "A #1 [2,0]"]
    assert win.plans[4].points == pytest.approx((1 + 1.5 + 2) * 1600 / 0.02 ** 2, rel=1e-3)


def test_chip_rotation_scale_and_shear(win, demo, qtbot):
    """The chip editor's Rotation / Scale / Shear: typed, they are the chip's nominal map – the plot and the
    field targets follow; measured (Global Align) they show green and editing one replaces the map."""
    from easyebl.litho.coords import ChipTransform, linear_params

    assert win.open_schedule(demo["schedule"])
    win.replan()
    tab = win.tab_schedule
    chip = win.schedule.chips[0]
    tab.select(chip)
    ce = tab.chip_editor
    before = [np.asarray(f.target) for f in win.plans[4].fields]
    ce.rot.setValue(10.0)
    ce.scale.setValue(1.002)
    assert (chip.rotation_mrad, chip.scale) == (10.0, 1.002)
    win.replan()
    after = [np.asarray(f.target) for f in win.plans[4].fields]
    c = np.asarray(chip.origin)
    # every field target turned 10 mrad and scaled 1.002 about the origin (in the stage's mirrored frame)
    p = linear_params(chip.nominal(win.axes).correction(win.axes))
    assert p["rotation_mrad"] == pytest.approx(10.0) and p["scale"] == pytest.approx(1.002)
    far = max(range(len(before)), key=lambda k: np.hypot(*(before[k] - c)))
    assert np.hypot(*(after[far] - c)) == pytest.approx(1.002 * np.hypot(*(before[far] - c)), rel=1e-6)
    assert not np.allclose(after[far], before[far])
    assert Schedule.from_dict(win.schedule.to_dict()).chips[0].rotation_mrad == 10.0  # saved with the schedule
    # the origin: typed, or the stage position
    ce.origin.spins[0].setValue(c[0] + 1.0)
    assert chip.origin == pytest.approx((c[0] + 1.0, c[1]))
    ce.b_here.click()
    assert chip.origin == pytest.approx(tuple(win.hw.stage_position()))
    chip.origin = tuple(c)
    # measured: shown green; an edit (confirmed) starts from the measured map and replaces it
    m = ChipTransform.nominal((c[0] + 3.0, c[1]), win.axes)
    m.measured = True
    win.chips[chip.name] = m
    ce.refresh()
    assert ce.rot.value() == 0.0 and "#5d5" in ce.rot.styleSheet() and ce.b_reset.isEnabled()
    ce.shear.setValue(2.0)
    assert chip.name not in win.chips and chip.shear_mrad == 2.0 and chip.rotation_mrad == pytest.approx(0.0)
    assert chip.origin == pytest.approx((c[0] + 3.0, c[1]))


def test_show_stage_outlines_the_sample_stage(win, qtbot, monkeypatch):
    """Show Stage: a click opens its menu (No stage, the configured stages, Sample stages…); the chosen
    mount is a thin grey circle centred at stage (60, 25) mm and the button looks pressed; Stage →
    Sample stages… configures the list; kept in the settings; display only."""
    from easyebl.litho.module.dialogs import SampleStagesDialog

    item = win.view._sample_stage
    button = win.tools.widgetForAction(win.a_show_stage)

    def circle():
        x, y = item.xData, item.yData
        if x is None or not len(x):
            return None
        cx, cy = (x.max() + x.min()) / 2, (y.max() + y.min()) / 2
        return cx, cy, x.max() - x.min()

    def menu():
        win.stage_menu.aboutToShow.emit()
        return {a.text(): a for a in win.stage_menu.actions() if a.text()}

    assert not hasattr(win, "stage_combo")  # no list on the toolbar: only in Show Stage's menu
    assert button.popupMode() == QtWidgets.QToolButton.InstantPopup and button.defaultAction().menu() is win.stage_menu
    assert list(win.settings.sample_stages) == ["15mm Hitachi mount", "40mm Hitachi mount", "150mm Wafer mount"]
    m = menu()
    assert list(m) == ["No stage", "15mm Hitachi mount  (⌀ 15 mm)", "40mm Hitachi mount  (⌀ 40 mm)",
                       "150mm Wafer mount  (⌀ 150 mm)", "Sample stages…"]
    assert m["15mm Hitachi mount  (⌀ 15 mm)"].isChecked() and win.a_show_stage.isChecked()
    assert circle() == pytest.approx((60000.0, 25000.0, 15000.0))
    plan_before = [p.fields for p in (win.plans or win.replan())]
    m["150mm Wafer mount  (⌀ 150 mm)"].trigger()
    assert win.settings.sample_stage == "150mm Wafer mount"
    assert circle() == pytest.approx((60000.0, 25000.0, 150000.0))
    # drawn around the Stage center (the Stage tab's): a change there moves it
    from easyebl.litho.module.tabs import PositionsHub

    win.settings.set_position("Stage center", 61000.0, 24000.0)
    PositionsHub.instance().changed.emit(win.settings)
    assert circle() == pytest.approx((61000.0, 24000.0, 150000.0))
    win.settings.set_position("Stage center", 60000.0, 25000.0)
    PositionsHub.instance().changed.emit(win.settings)
    assert [p.fields for p in win.replan()] == plan_before  # no effect on exposure
    menu()["No stage"].trigger()
    assert win.settings.sample_stage == "" and circle() is None and not win.a_show_stage.isChecked()
    assert menu()["No stage"].isChecked()
    menu()["150mm Wafer mount  (⌀ 150 mm)"].trigger()
    assert win.a_show_stage.isChecked()
    # Stage → Sample stages…: add one, delete the chosen one (→ none), a bad row disables OK
    d = win.sample_stages_dialog(exec_=False)
    qtbot.addWidget(d)
    assert d.value() == win.settings.sample_stages
    d.table.item(2, 1).setText("-3")
    assert not d.bb.button(QtWidgets.QDialogButtonBox.Ok).isEnabled() and "above 0" in d.msg.text()

    def edit(dlg):
        dlg.table.selectRow(2)
        dlg._delete()
        dlg._add_row("100mm Wafer mount", 100.0)
        return QtWidgets.QDialog.Accepted

    monkeypatch.setattr(SampleStagesDialog, "exec", edit)
    menu()["Sample stages…"].trigger()  # also from Show Stage's menu
    assert list(win.settings.sample_stages) == ["15mm Hitachi mount", "40mm Hitachi mount", "100mm Wafer mount"]
    assert win.settings.sample_stage == "" and circle() is None
    assert "100mm Wafer mount  (⌀ 100 mm)" in menu()
    win.set_sample_stage("100mm Wafer mount")
    assert menu()["100mm Wafer mount  (⌀ 100 mm)"].isChecked() and circle()[2] == pytest.approx(100000.0)
    # kept in the settings file
    again = LithoSettings.load(win.settings.path)
    assert again.sample_stages == win.settings.sample_stages and again.sample_stage == "100mm Wafer mount"


def test_the_run_error_dialog(qtbot):
    """An error during a run: Retry ("Reconnect and retry" with the link not connected) / Ignore / Abort; the
    run's Abort answers an open question with Abort."""
    from easyebl.litho.module.hardware import BackendHardware, GuiBridge
    from easyebl.litho.runner import RunError

    hw = BackendHardware(None, None, None, GuiBridge())
    rep = RunError(3, "Exposure", "field F2 (2/4)", "StageError: stuck", link="the SEM link not connected (no response)",
                   link_log="C:/logs/link_1.log", written=True)
    out = []
    threading.Thread(target=lambda: out.append(hw.ask_error(rep)), daemon=True).start()
    qtbot.waitUntil(lambda: getattr(hw, "error_box", None) is not None)
    box = hw.error_box
    assert {b.text() for b in box.buttons()} == {"Reconnect and retry", "Ignore and continue", "Abort the run"}
    assert "MAY BE ALREADY WRITTEN" in box.text() and "link_1.log" in box.text()
    assert box.defaultButton().text() == "Abort the run"  # part written: no Retry by default
    next(b for b in box.buttons() if b.text() == "Ignore and continue").click()
    qtbot.waitUntil(lambda: out == ["ignore"])
    # retry / abort only (the link check); the run's Abort answers it
    rep = RunError(-1, "before the steps", "", "LinkProblem: the SEM link is not connected",
                   choices=("retry", "abort"), link="the SEM link not connected")
    threading.Thread(target=lambda: out.append(hw.ask_error(rep)), daemon=True).start()
    qtbot.waitUntil(lambda: getattr(hw, "error_box", None) is not None)
    assert {b.text() for b in hw.error_box.buttons()} == {"Reconnect and retry", "Abort the run"}
    hw.abort()
    qtbot.waitUntil(lambda: len(out) == 2)
    assert out[1] == "abort"


def test_backend_link_problem_reconnect_and_held_reads():
    import contextlib

    from easyebl.litho.module.hardware import BackendHardware, GuiBridge

    class _Poller:
        held_n = 0

        @contextlib.contextmanager
        def held(self):
            self.held_n += 1
            yield self

    class _Link:
        state, error, saved_logs = "disconnected", "no response to '#00R3'", ["a.log", "b.log"]
        _poller = _Poller()

        def reconnect(self):
            import concurrent.futures

            self.state, self.error = "connected", None
            f = concurrent.futures.Future()
            f.set_result(True)
            return f

    class _Stage:
        positions = {"X": 1.0, "Y": 2.0, "Z": 15000.0}

        def refresh(self, axes):
            import concurrent.futures

            f = concurrent.futures.Future()
            f.set_result(None)
            return f

    class _Bundle:
        link, stage = _Link(), _Stage()

    hw = BackendHardware(None, None, _Bundle(), GuiBridge())
    assert hw.link_problem() == "the SEM link not connected (no response to '#00R3')" and hw.link_log() == "b.log"
    assert hw.resync_link() == "stage reads X 1.0, Y 2.0, Z 15000.0 µm" and hw.link_problem() is None
    with hw._reads_held():
        assert _Link._poller.held_n == 1
    assert BackendHardware(None, None, None, GuiBridge()).link_problem() is None


def test_a_runs_calculations_show_a_progress_dialog_with_abort(win, demo, monkeypatch):
    """Reading the GDS, preparing and compiling a field: a progress dialog (what it calculates, a
    percentage while compiling) that closes by itself; its Abort run stops the run."""
    from easyebl.litho.module import window as wmod

    monkeypatch.setattr(wmod, "BUSY_DELAY_MS", 0)
    assert win.open_schedule(demo["schedule"])
    win.schedule[1].mode = "stored"
    win.schedule[3].mode, win.schedule[3].current_pa = "typed", 100.0
    _stored_beamcal(win)
    _typed_fieldcal(win.settings, win.axes)
    _set_height(win, "Demo chip", ChipHeight("constant", wd_mm=11.3, z_um=ZC))
    win.hw.stage = win.hw.readback = np.array(ORIGIN)
    win.hw.stage_noise = 0.0
    win.hw.compile_jobs = True
    seen, show = [], win._show_busy

    def record():
        show()
        d = win.busy_dialog
        if d is not None:
            seen.append((d.isVisible(), d.l_text.text(), d.l_progress.text(), d.bar.maximum(), d.bar.value()))

    monkeypatch.setattr(win, "_show_busy", record)
    assert win.run(confirm=False), win.run_problems(0)
    assert win.wait(30) and win.tab_schedule.states[4] == "done"
    assert win.busy_dialog is None  # closed by itself
    assert seen and all(v for v, *_ in seen)  # (preparing a small field: over before the dialog opens)
    comp = [s for s in seen if s[1].startswith("Compiling field ")]
    assert comp and comp[0][1].endswith(" shapes")
    assert any(s[3] == 1000 for s in comp) and {s[2] for s in comp} & {"Writing order", "Filling areas",
                                                                       "Compiling samples"}
    # Abort run in the dialog while a field compiles: the run stops, nothing more written
    n0 = len(win.hw.exposures)
    seen.clear()

    def abort_in_dialog():
        show()
        d = win.busy_dialog
        if d is not None and d.l_text.text().startswith("Compiling field ") and d.b_cancel.isEnabled():
            d.b_cancel.click()

    monkeypatch.setattr(win, "_show_busy", abort_in_dialog)
    win.hw.stage = win.hw.readback = np.array(ORIGIN)
    assert win.run(4, confirm=False), win.run_problems(4)
    assert win.wait(30) and win.tab_schedule.states[4] == "aborted" and len(win.hw.exposures) == n0
    assert win.busy_dialog is None


def test_a_runs_notice_is_an_information_box_that_does_not_block(win, qtbot):
    """A run's "notice" (e.g. the stage Z moved to the field size's Z): an information box, not modal."""
    text = "Step 4: the stage Z was 11120.0 µm, not the field size's Z 11000.0 µm – moved it to 11000.0 µm"
    win.sig.event.emit("notice", {"title": "Stage Z", "text": text})
    qtbot.waitUntil(lambda: len(win.notices) == 1 and win.notices[0].isVisible())
    box = win.notices[0]
    assert box.windowTitle() == "Stage Z" and box.text() == text
    assert box.windowModality() == QtCore.Qt.NonModal
    box.button(QtWidgets.QMessageBox.Ok).click()
    qtbot.waitUntil(lambda: not win.notices)


def test_the_resume_button_of_the_error_dialog(qtbot):
    from easyebl.litho.module.hardware import BackendHardware, GuiBridge
    from easyebl.litho.runner import ERROR_CHOICES, RunError

    hw = BackendHardware(None, None, None, GuiBridge())
    rep = RunError(3, "Exposure", "field F2 (2/4)", "StreamUnderflowError: dry", ("resume",) + ERROR_CHOICES,
                   written=True, resume="stopped after 1 s of 4 s")
    out = []
    threading.Thread(target=lambda: out.append(hw.ask_error(rep)), daemon=True).start()
    qtbot.waitUntil(lambda: getattr(hw, "error_box", None) is not None)
    b = hw.error_box.defaultButton()
    assert b.text() == "Resume from the break point" and "stopped after 1 s" in hw.error_box.text()
    b.click()
    qtbot.waitUntil(lambda: out == ["resume"])


def test_the_output_buffer_in_the_status_bar_and_the_saved_run_log(qtbot, tmp_path):
    from easyebl.hal import StreamMonitor
    from easyebl.litho.module.window import LithoWindow

    win = LithoWindow(SimulatedHardware(), LithoSettings(path=str(tmp_path / "litho.json")))
    qtbot.addWidget(win)
    win.ask_on_close = False
    win.show()
    m = StreamMonitor(rate=2e6, buffer_samples=20_000_000, job_samples=80_000_000)
    win.hw.stream_monitor = lambda: m
    m.written = 10_000_000
    win._stream_tick()
    assert win.buffer_bar.isVisible() and win.buffer_bar.value() == 500 and win.buffer_bar.text() == "Filling 5.0 / 10 s"
    m.running, m.written, m.generated = True, 40_000_000, 20_000_000
    win._stream_tick()
    assert win.buffer_bar.text() == "Buffer 10.0 / 10 s" and win._write_frac == pytest.approx(0.25)
    green = win.buffer_bar.styleSheet()
    m.generated = 38_000_000  # 1 s left: low
    win._stream_tick()
    assert win.buffer_bar.value() == 100 and win.buffer_bar.styleSheet() != green
    m.written, m.generated = 80_000_000, 78_000_000  # all queued: it only runs empty
    win._stream_tick()
    assert win.buffer_bar.text() == "Last 1.0 / 10 s" and win.buffer_bar.styleSheet() == green
    m = None
    win._stream_tick()
    assert not win.buffer_bar.isVisible()
    # the run's log
    win._open_run_log()
    win.log("hello")
    win._close_run_log()
    win.log("after")
    (f,) = (tmp_path / "litho logs").iterdir()
    text = f.read_text(encoding="utf-8")
    assert "hello" in text and "after" not in text


def test_the_backend_resumes_an_exposure():
    """BackendHardware on the simulated DAQ: the output dry part way, the rest written by resume_exposure."""
    import types

    from easyebl.core import FieldCalibration
    from easyebl.hal import DAQConfig, DAQManager, SimulatedBackend, StreamUnderflowError
    from easyebl.litho import ExposureParameters, Pattern, VectorScanSettings, rectangle
    from easyebl.litho.module.hardware import BackendHardware, GuiBridge

    mgr = DAQManager(SimulatedBackend(DAQConfig())).open()
    try:
        eng = types.SimpleNamespace(calibration=FieldCalibration(100.0), stop=lambda: None, wait_idle=lambda t: None)
        hw = BackendHardware(eng, mgr, None, GuiBridge())
        checked = []
        hw.before_stream, hw.compile_progress = (lambda: checked.append(1)), None
        mgr.backend.underflow_at = 5000
        with pytest.raises(StreamUnderflowError) as e:
            hw.expose(Pattern([rectangle(-2, -2, 2, 2)]), ExposureParameters(beam_current_a=1e-9, area_step_um=0.05), None,
                      VectorScanSettings(rate=500e3))
        p = e.value.resume_point
        assert p.start == 5000 and hw.stream_monitor() is None and not getattr(e.value, "nothing_written", False)
        rep = hw.resume_exposure(p)
        assert not rep.aborted and rep.samples_written == rep.stats.total_samples and len(checked) == 2
    finally:
        mgr.close()


def test_runs_questions_do_not_block_the_window(win, demo, qtbot):
    """Run's question is not modal; Run again only shows it again; the schedule edited meanwhile: not run."""
    assert win.open_schedule(demo["schedule"])
    win.hw.mag = 1200  # (Run asks: the magnification changes)
    seen = []

    def press(button, edit=False):
        def go():
            box = win._question_box
            seen.append((box.isModal(), bool(box.windowFlags() & QtCore.Qt.WindowStaysOnTopHint), win.run(confirm=True)))
            if edit:
                win.schedule.settings.max_z_change_um += 1.0
            box.button(button).click()
        QtCore.QTimer.singleShot(50, go)

    press(QtWidgets.QMessageBox.No)
    assert not win.run(confirm=True) and win._question_box is None and win.runner is None
    win.run_problems = lambda *a: []
    win.validate = lambda *a: []
    press(QtWidgets.QMessageBox.Yes, edit=True)
    assert not win.run(confirm=True) and win.runner is None
    assert "the schedule was changed while the question was open" in win.log_box.toPlainText()
    assert seen == [(False, True, False)] * 2


def test_the_out_of_field_dialog(qtbot):
    from easyebl.litho.module.hardware import BackendHardware, GuiBridge

    hw = BackendHardware(None, None, None, GuiBridge())
    out = []

    def ask(retry):
        threading.Thread(target=lambda: out.append(hw.ask_out_of_field("outside", retry)), daemon=True).start()
        qtbot.waitUntil(lambda: getattr(hw, "field_box", None) is not None)
        return {b.text().split()[0]: b for b in hw.field_box.buttons()}

    b = ask(True)
    assert not hw.field_box.isModal() and hw.field_box.windowFlags() & QtCore.Qt.WindowStaysOnTopHint
    assert set(b) == {"Retry", "Skip", "Abort"} and hw.field_box.defaultButton() is b["Retry"]
    b["Retry"].click()
    qtbot.waitUntil(lambda: out == ["retry"])
    b = ask(False)
    assert not b["Retry"].isEnabled()
    b["Skip"].click()
    qtbot.waitUntil(lambda: out == ["retry", "skip"])
    ask(True)
    hw.abort()  # the run's Abort
    qtbot.waitUntil(lambda: out == ["retry", "skip", "abort"])


def test_the_vertices_outside_the_field_are_red_dots(win, tmp_path):
    gdstk = pytest.importorskip("gdstk")
    lib = gdstk.Library(unit=1e-6, precision=1e-9)
    lib.new_cell("F").add(gdstk.rectangle((-10, -10), (10, 10), layer=1))
    path = str(tmp_path / "f.gds")
    lib.write_gds(path)
    s = Schedule.from_ops([ColumnSetting(field_size="250 µm"), Exposure(chip="A", path=path)],
                          chips=[Chip("A", (5000.0, 5000.0))])
    win.set_schedule(s)
    k = len(s) - 1
    dots = win.view._outside_dots
    win._on_event("out_of_field", {"index": k, "field": 0, "points": np.array([[10.0, 20.0], [0.0, 0.0]])})
    want = s.chips[0].nominal(win.axes).to_scs(np.array([[10.0, 20.0], [0.0, 0.0]]))
    assert np.allclose(np.column_stack(dots.getData()), want)
    win.replan()
    assert len(dots.getData()[0]) == 2  # kept as the view is drawn again
    win._on_event("out_of_field", {"index": k, "field": 0, "points": None})
    assert len(dots.getData()[0]) == 0
    win._on_event("out_of_field", {"index": k, "field": 0, "points": np.zeros((20_001, 2))})
    assert 0 < len(dots.getData()[0]) <= 5000
    win.set_schedule(Schedule.from_ops([ColumnSetting(field_size="250 µm")]))
    assert len(dots.getData()[0]) == 0
