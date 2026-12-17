"""SEM window smoke test on the simulator (offscreen Qt)."""
import time

import numpy as np
import pytest

pytest.importorskip("PySide6")
pytestmark = pytest.mark.gui

from PySide6 import QtCore  # noqa: E402
from easyebl.core import FieldCalibration  # noqa: E402
from easyebl.hal import DAQConfig, DAQManager, SimParams, SimulatedBackend  # noqa: E402
from easyebl.imaging.engine import EngineOptions, EngineState, ImagingEngine  # noqa: E402


@pytest.fixture
def sem(qtbot, tmp_path):
    from easyebl.imaging.sem.window import SEMWindow

    be = SimulatedBackend(DAQConfig(max_ao_rate=2e6, max_ai_aggregate_rate=2e6), SimParams(realtime=True))
    mgr = DAQManager(be).open()
    eng = ImagingEngine(mgr, FieldCalibration(100, 10), options=EngineOptions(rate=500e3))
    eng.update(nx=128, ny=96, dwell_s=2e-6)
    w = SEMWindow(eng, simulated=True)
    w.save_settings.folder = str(tmp_path)
    qtbot.addWidget(w)
    w.show()
    yield w
    w.close()
    assert not eng.thread_alive
    mgr.close()


def test_sem_window_live_controls_capture(qtbot, sem, tmp_path):
    w, eng = sem, sem.engine
    w.scan.b_run.click()
    qtbot.waitUntil(lambda: w.view.frame() is not None and w.view.frame().complete, timeout=15000)
    assert eng.state == EngineState.LIVE and w.scan.b_run.text() == "Freeze"
    # speed / resolution / beam shift / contrast
    w.scan.step_speed(+1)
    assert eng.config.dwell_s == pytest.approx(5e-6)
    w.scan.res.setCurrentIndex(w.scan.res.findData("256x256"))
    w.scan._res_chosen(w.scan.res.currentIndex())
    assert (eng.config.nx, eng.config.ny) == (256, 256)
    # field of view: the scan starts at the full field; the wheel zooms the swept range
    # (the widest scan whose pre-line overshoot still fits the AO range: at most the full field)
    full = eng.max_width_um()
    w_full = eng.config.width_um
    assert w_full <= full + 1e-9 and eng.zoom_factor >= 1.0
    w.view.zoomSteps.emit(3)  # three notches: ×2
    assert eng.config.width_um == pytest.approx(w_full / 2)
    w.fov.step(1, 0)
    assert eng.config.center_um[0] > 0
    w.view.centerRequested.emit(0.0, 0.0)
    assert eng.config.center_um == (0.0, 0.0)
    w.fov.py.setValue(10.0)
    assert eng.config.center_um[1] == pytest.approx(10.0)
    w.fov.rot.setValue(30.0)  # the rotated scan must stay inside the AO range: it may shrink
    assert eng.config.rotation_rad == pytest.approx(np.radians(30.0))
    w.view.zoomSteps.emit(-20)  # zooming out stops at the full field; the position recentres
    assert eng.config.width_um <= full + 1e-9
    w.fov.rot.setValue(0.0)
    w.fov._do(eng.full_field)
    assert w_full - 1e-9 <= eng.config.width_um <= full + 1e-9 and eng.config.center_um == (0.0, 0.0)
    w.fov.size.setValue(full / 4)
    assert eng.zoom_factor == pytest.approx(4.0)
    # the data bar: column magnification at the full field × zoom (no column: unknown); the inset
    w._update_status()
    assert w.view.info["field_um"] == eng.calibration.field_size_um and w.view.info["scan"][1] == eng.config.width_um
    from easyebl.imaging.sem.display import display_magnification, image_magnification
    assert display_magnification(image_magnification(1000, 100.0, 25.0)) == "×4k"
    assert display_magnification(image_magnification(None, 100.0, 25.0)) == "×—"
    # speed presets set the line timing (shown in the status bar, not adjustable)
    assert "pre-line 20 µs" in w.l_timing.text() and "flyback 40 µs" in w.l_timing.text()
    w.auto_contrast()
    lo, hi = w.levels()
    assert hi > lo
    w.image.s_con.setValue(800)
    assert w.levels()[1] - w.levels()[0] < hi - lo
    assert w.image.b_acb.text() == "Auto levels" and w.image.avg.value() == eng.options.averaging
    # the tools at the top: icon + text
    texts = [a.text() for a in w.tools.actions() if a.text()]
    assert texts[0] in ("Run", "Stop")  # Stop while scanning
    for t in ("Single", "Capture", "Full FoV", "A. F.", "A. Stig", "A. G. A.", "Auto C/B",
              "Crosshair", "Scan line", "Field inset", "Corrected View", "Advanced…"):
        assert t in texts, t
    assert w.a_af.toolTip().startswith("Autofocus") and w.a_as.toolTip().startswith("Auto stigmation")
    assert w.a_aga.toolTip().startswith("Auto gun alignment")
    assert not w.a_corr.isEnabled() and w.l_corr.text() == "Raw view (beam)"  # no field size (no provider)
    assert all(not a.icon().isNull() for a in w.tools.actions() if a.text())
    assert w.tools.toolButtonStyle() == QtCore.Qt.ToolButtonTextUnderIcon
    # console-style change from another thread is reflected in the panels
    import threading

    threading.Thread(target=lambda: eng.set_resolution(320, 240)).start()
    qtbot.waitUntil(lambda: w.scan.res.currentData() == "320x240", timeout=5000)
    # advanced dialog applies options
    w.open_advanced()
    w._adv.latency.setValue(150)
    w._adv.apply()
    assert eng.options.latency_s == pytest.approx(0.15) and "Applied" in w._adv.msg.text()
    w._adv.close()
    # capture → auto-saved files
    w.capture.res.setCurrentIndex(w.capture.res.findData("256x256"))
    w.capture.speed.setCurrentIndex(1)
    w.capture.request()
    qtbot.waitUntil(lambda: w._capture_future is None, timeout=30000)
    files = sorted(p.name for p in tmp_path.iterdir())
    assert any(f.endswith(".tif") for f in files) and any(f.endswith("_databar.png") for f in files)
    assert any(f.endswith(".json") for f in files)
    qtbot.waitUntil(lambda: eng.state == EngineState.FROZEN, timeout=5000)
    qtbot.waitUntil(lambda: w.scan.b_run.text() == "Run", timeout=5000)  # (shown at the window's next tick)
    assert not hasattr(w, "column")  # the column is the main window's side bar


def test_sem_window_run_freeze_cycle(qtbot, sem):
    w, eng = sem, sem.engine
    for _ in range(3):
        w.scan.b_run.click()
        qtbot.waitUntil(lambda: eng.state == EngineState.LIVE, timeout=10000)
        w.scan.b_run.click()  # freeze at end of frame
        w.scan.b_run.click()  # … and immediately
        qtbot.waitUntil(lambda: eng.state in (EngineState.FROZEN, EngineState.IDLE), timeout=10000)
    assert eng.handle.manager.beam_state.blank


def test_external_scan_follows_scanning(qtbot, sem):
    """No manual switch: scanning claims the SEM's external scan, stopping gives it back."""
    w, eng = sem, sem.engine
    mgr = eng.handle.manager
    assert mgr.external_control is not True
    w.scan.b_run.click()
    qtbot.waitUntil(lambda: eng.state == EngineState.LIVE, timeout=10000)
    assert mgr.external_control is True and mgr.backend.external_control is True
    w._update_status()
    assert "EXT SCAN" in w.l_ext.text()
    eng.update(nx=160, ny=120)  # a restart of the stream keeps it
    qtbot.waitUntil(lambda: eng.state == EngineState.LIVE, timeout=10000)
    assert mgr.external_control is True
    eng.stop()
    qtbot.waitUntil(lambda: mgr.external_control is False, timeout=5000)
    assert mgr.backend.external_control is False
    eng.single()
    qtbot.waitUntil(lambda: mgr.external_control is True, timeout=5000)
    qtbot.waitUntil(lambda: eng.state == EngineState.FROZEN and mgr.external_control is False, timeout=15000)
    w.scan.b_run.click()
    qtbot.waitUntil(lambda: mgr.external_control is True, timeout=5000)
    w.close()  # closing the SEM window hands the scan back to the SEM
    qtbot.waitUntil(lambda: mgr.backend.external_control is False, timeout=5000)


def test_record_saves_mp4_or_avi_and_can_be_discarded(qtbot, sem, tmp_path):
    """Record: a video of the image as displayed (data bar included), saved where the dialog says
    (MP4 or AVI by its type); cancelling the dialog asks to discard it."""
    import os

    w = sem
    assert w.a_record.text() == "Record" and w.a_record.icon() is not None
    assert [a.text() for a in w.record_fps_menu.actions()] == ["5 frames/s", "10 frames/s", "25 frames/s"]
    w.record_fps_menu.actions()[2].trigger()
    assert w.record_fps == 25.0
    w.scan.b_run.click()
    qtbot.waitUntil(lambda: w.view.frame() is not None, timeout=15000)
    w.a_record.trigger()  # start
    assert w.recording and not w.record_fps_menu.isEnabled()
    qtbot.wait(700)
    w._update_status()
    assert w.a_record.text().startswith("REC 0:00")
    asked = []
    w.ask_record_path = lambda default: asked.append(default) or str(tmp_path / "clip.avi")
    w.a_record.trigger()  # stop: saved as AVI
    assert not w.recording and w.a_record.text() == "Record" and w.record_fps_menu.isEnabled()
    assert asked and asked[0].startswith(str(tmp_path)) and asked[0].endswith(".mp4")
    b = (tmp_path / "clip.avi").read_bytes()
    assert b[:4] == b"RIFF" and b[8:12] == b"AVI "
    n = int.from_bytes(b[b.index(b"dmlh") + 8:b.index(b"dmlh") + 12], "little")  # the frames
    assert 12 <= n <= 30  # ≈ 0.7 s at 25 frames/s
    i = b.index(b"strf") + 8
    width = int.from_bytes(b[i + 4:i + 8], "little")
    height = int.from_bytes(b[i + 8:i + 12], "little")
    assert width == 128 and height > 96  # the scan, with the data bar under it
    assert not [f for f in os.listdir(tmp_path) if f.endswith(".gray")]  # the temporary frames are gone
    # MP4 (a name without a type: MP4)
    w.start_record()
    qtbot.wait(400)
    w.ask_record_path = lambda default: str(tmp_path / "clip2")
    assert w.stop_record() == str(tmp_path / "clip2.mp4")
    assert (tmp_path / "clip2.mp4").read_bytes()[4:8] == b"ftyp"
    # cancel the dialog: discard? no -> asked again; yes -> nothing saved
    w.start_record()
    qtbot.wait(300)
    answers = iter([None, str(tmp_path / "late.mp4")])
    w.ask_record_path = lambda default: next(answers)
    w.ask_discard = lambda text: False
    assert w.stop_record() == str(tmp_path / "late.mp4")
    w.start_record()
    qtbot.wait(300)
    w.ask_record_path = lambda default: None
    w.ask_discard = lambda text: True
    assert w.stop_record() is None and not (tmp_path / "late2.mp4").exists()


def test_sem_view_annotated_render():
    from easyebl.imaging.engine import Frame
    from easyebl.imaging.raster import RasterConfig
    from easyebl.imaging.sem.view import render_annotated

    cfg = RasterConfig(nx=200, ny=150, width_um=50)
    f = Frame({"video": np.random.rand(150, 200).astype(np.float32)}, 1, 0, True, 150, None, cfg,
              FieldCalibration(100, 10), 0.0)
    img = render_annotated(f, (0.0, 1.0))
    assert img.width() == 200 and img.height() > 150
    _ = time.time()


def test_sem_window_shows_disconnect_and_resumes(qtbot, sem):
    w, eng = sem, sem.engine
    be = eng.handle.manager.backend
    w.scan.b_run.click()
    qtbot.waitUntil(lambda: eng.state == EngineState.LIVE, timeout=10000)
    be.unplug()
    qtbot.waitUntil(lambda: eng.state == EngineState.DISCONNECTED, timeout=5000)
    qtbot.waitUntil(lambda: "DISCONNECTED" in w.l_buf.text() and w.scan.b_run.text() == "Stop", timeout=3000)
    assert "lost" in w.log.toPlainText()
    be.replug()
    qtbot.waitUntil(lambda: eng.state == EngineState.LIVE, timeout=5000)
    qtbot.waitUntil(lambda: "DISCONNECTED" not in w.l_buf.text() and w.scan.b_run.text() == "Freeze", timeout=3000)
    assert "restored" in w.log.toPlainText()


def test_saturation_shown_and_input_mode_fix(qtbot):
    from easyebl.imaging.sem.window import SEMWindow

    cfg = DAQConfig.usb6363()
    cfg.ai_terminal = "DIFF"  # the faulty setup: DIFF with AI0− unconnected
    be = SimulatedBackend(cfg, SimParams(realtime=True, v_full_scale=5.0, ai_minus_floating=True))
    mgr = DAQManager(be).open()
    eng = ImagingEngine(mgr, FieldCalibration(100, 5.0), options=EngineOptions(rate=500e3))
    eng.update(nx=128, ny=96, width_um=60.0, dwell_s=4e-6)
    w = SEMWindow(eng, simulated=True)
    qtbot.addWidget(w)
    try:
        w.scan.b_run.click()
        qtbot.waitUntil(lambda: "VIDEO SATURATED" in w.l_buf.text(), timeout=10000)
        assert "saturated" in w.log.toPlainText() and "AI−" in w.log.toPlainText()
        assert "Hardware → Configure… → Wiring" in w.log.toPlainText()  # the input mode is hardware wiring
        w.open_advanced()
        d = w._adv
        assert not hasattr(d, "ai_mode") and not hasattr(d, "ai_range")  # no SEM-side copy of the setting
        d.close()
        eng.set_ai_terminal("RSE")  # what Apply & reconnect does with the Wiring tab's input mode
        qtbot.waitUntil(lambda: eng.state == EngineState.LIVE, timeout=10000)
        qtbot.waitUntil(lambda: "VIDEO SATURATED" not in w.l_buf.text(), timeout=10000)
    finally:
        w.close()
        mgr.close()


def test_measure_line_and_global_calibration(qtbot, sem):
    w, eng = sem, sem.engine
    fs = w.field_scale
    assert not fs.from_microscope and fs.magnification == 1000  # no column: the manual magnification
    assert fs.k_um == pytest.approx(100.0 * 1000)
    w.scan.b_run.click()
    qtbot.waitUntil(lambda: w.view.frame() is not None and w.view.frame().complete, timeout=15000)
    eng.freeze()
    # left drag: a line across the image, its length in field µm
    v = w.view
    r = v.image_rect()
    a, b = QtCore.QPoint(int(r.left() + 0.2 * r.width()), int(r.center().y())), \
        QtCore.QPoint(int(r.left() + 0.7 * r.width()), int(r.center().y()))
    c0 = eng.config.center_um
    qtbot.mousePress(v, QtCore.Qt.LeftButton, pos=a)
    qtbot.mouseMove(v, b)
    qtbot.mouseRelease(v, QtCore.Qt.LeftButton, pos=b)
    length = v.measure_length_um()
    assert length == pytest.approx(0.5 * v.frame().config.width_um, rel=0.03)
    assert eng.config.center_um == c0  # measuring does not drag the beam
    assert w.l_meas.text().startswith("line")
    # the calibration tab: global value, magnification, field; calibrate with the line
    w.open_advanced()
    d = w._adv
    d._refresh_cal()
    assert d.mag.isEnabled() and "enter" in d.l_mag_src.text()
    assert d.b_cal.isEnabled() and d.l_field.text().startswith("100 µm")
    d.true_len.setValue(round(length * 1.25, 4))
    d.calibrate_from_line()
    assert fs.k_um == pytest.approx(125000.0, rel=1e-4)
    assert eng.calibration.field_size_um == pytest.approx(125.0, rel=1e-4)
    assert v.measure_length_um() == pytest.approx(length * 1.25, rel=1e-6)  # the line keeps its feature
    # the frozen image was taken at the old field: no second calibration from it
    d._refresh_cal()
    assert not d.b_cal.isEnabled() and "new image" in d.l_line.text()
    # manual magnification and the global value, through Apply
    d.mag.setValue(500)
    d.k_field.setValue(100000.0)
    d.apply()
    assert eng.calibration.field_size_um == pytest.approx(200.0)
    d.close()
    v.clear_measure()
    assert v.measure_line() is None and w.l_meas.text() == ""


def test_sem_mouse_shift_pan_zoom_digital_zoom_and_menu(qtbot, sem):
    from PySide6 import QtGui

    w, eng = sem, sem.engine
    w.scan.b_run.click()
    qtbot.waitUntil(lambda: w.view.frame() is not None and w.view.frame().complete, timeout=15000)
    eng.freeze()
    v = w.view
    r = v.image_rect()
    c = r.center().toPoint()

    def wheel(steps, mods=QtCore.Qt.NoModifier, pos=c):
        ev = QtGui.QWheelEvent(QtCore.QPointF(pos), QtCore.QPointF(v.mapToGlobal(pos)), QtCore.QPoint(0, 0),
                               QtCore.QPoint(0, 120 * steps), QtCore.Qt.NoButton, mods, QtCore.Qt.NoScrollPhase,
                               False)
        v.wheelEvent(ev)

    # plain wheel: digital zoom only (the scan is untouched); about the cursor
    w0, c0 = eng.config.width_um, eng.config.center_um
    corner = QtCore.QPoint(int(r.left() + 0.25 * r.width()), int(r.top() + 0.25 * r.height()))
    before = v._to_pixel(QtCore.QPointF(corner))
    wheel(3, pos=corner)
    assert v.digital_zoom == pytest.approx(2.0) and eng.config.width_um == w0 and eng.config.center_um == c0
    after = v._to_pixel(QtCore.QPointF(corner))
    assert after == pytest.approx(before, abs=0.6)  # the point under the cursor stays put
    assert v.image_rect().width() == pytest.approx(2 * r.width())
    for _ in range(40):
        wheel(3)
    assert v.digital_zoom == pytest.approx(v._max_zoom())
    v.grab()  # paints only the visible part
    v.reset_digital_zoom()
    # Shift + wheel: the scanned region zooms
    wheel(3, QtCore.Qt.ShiftModifier)
    assert eng.config.width_um == pytest.approx(w0 / 2) and v.digital_zoom == 1.0
    # Shift + left drag: beam shift; a plain drag measures instead
    r = v.image_rect()
    a, b = QtCore.QPoint(int(r.center().x()), int(r.center().y())), QtCore.QPoint(int(r.center().x() + 60),
                                                                                 int(r.center().y()))
    c1 = eng.config.center_um
    qtbot.mousePress(v, QtCore.Qt.LeftButton, QtCore.Qt.ShiftModifier, a)
    qtbot.mouseMove(v, b)
    qtbot.mouseRelease(v, QtCore.Qt.LeftButton, QtCore.Qt.ShiftModifier, b)
    assert eng.config.center_um[0] < c1[0] and v.measure_line() is None  # the image followed the mouse
    # right click: the menu
    got = []
    v.contextRequested.connect(lambda xy, pos: got.append(xy))
    qtbot.mousePress(v, QtCore.Qt.RightButton, pos=a)
    assert got and got[0] is not None
    acts = {x.text(): x for x in w._last_menu.actions() if x.text()}
    assert list(acts) == ["Center with beam", "Center with stage", "Clear measurement", "Reset to Full FoV"]
    assert not acts["Center with stage"].isEnabled()  # no microscope here
    w._last_menu.close()
    w._center_at(*got[0])
    assert eng.config.center_um == pytest.approx(got[0])
    wheel(3)
    w.reset_full_fov()
    assert v.digital_zoom == 1.0 and eng.config.center_um == (0.0, 0.0)
    # Center with stage: the stage moves the clicked point to the image centre (S-3000 mirror: X)
    assert w.stage_move_for(eng.config.center_um[0] + 5.0, 3.0) == pytest.approx((-5.0, 3.0))
    w.stage_mirror = (False, False)
    assert w.stage_move_for(5.0, 3.0) == pytest.approx((5.0, 3.0))


def test_custom_ultrahigh_resolution_scan_and_capture(qtbot, sem, monkeypatch):
    from PySide6 import QtWidgets

    from easyebl.imaging.sem.panels import CustomSizeDialog

    w, eng = sem, sem.engine

    def fake_exec(dlg):
        dlg.set_size(8000, 8000)
        assert "64 Mpixel" in dlg.info.text() and "256 MB" in dlg.info.text() and "frame" in dlg.info.text()
        return QtWidgets.QDialog.Accepted

    monkeypatch.setattr(CustomSizeDialog, "exec", fake_exec)
    res = w.scan.res
    i = res.findData(None)
    assert res.itemText(i) == "Custom…"
    res.setCurrentIndex(i)
    w.scan._res_chosen(i)
    assert (eng.config.nx, eng.config.ny) == (8000, 8000)
    assert res.currentText() == "8000 × 8000 (custom)"  # kept in the list
    w.scan._res_chosen(res.findData("640x480"))
    res.setCurrentIndex(res.findData("640x480"))
    w.scan._res_chosen(res.currentIndex())
    assert (eng.config.nx, eng.config.ny) == (640, 480)
    # the capture size too
    cres = w.capture.res
    j = cres.findData(None)
    cres.setCurrentIndex(j)
    w.capture._res_chosen(j)
    assert cres.currentData() == "8000x8000"
    got = []
    w.capture.captureRequested.connect(got.append)
    w.capture.request()
    assert got[0]["nx"] == 8000 and got[0]["ny"] == 8000
    monkeypatch.setattr(CustomSizeDialog, "exec", lambda dlg: QtWidgets.QDialog.Rejected)
    cres.setCurrentIndex(cres.findData(None))
    w.capture._res_chosen(cres.currentIndex())
    assert cres.currentData() == "8000x8000"  # cancelled: back to the previous size


def test_corrected_view(qtbot, sem):
    """Corrected View: greyed out without a field size; on by itself (Stage) when one is selected; a
    menu with the stage and the chips; forced to the chip while a schedule runs; the image turned and
    cropped, clicks and overlays mapped back to the field as scanned."""
    import math

    w, eng = sem, sem.engine
    state = {"options": [], "forced": None}
    w.correction_provider = lambda: state
    w.sync_corrected_view()
    assert not w.a_corr.isEnabled() and w.view.correction is None
    a = math.radians(30.0)
    rot = np.array([[math.cos(a), -math.sin(a)], [math.sin(a), math.cos(a)]])
    state["options"] = [("stage", "Stage", rot), ("chip:Chip 1", "Chip 1", rot @ np.diag([1.0, 1.0]))]
    w.sync_corrected_view()  # a field size selected: on, the stage
    assert w.corrected_view() == "stage" and w.a_corr.isChecked() and w.a_corr.text() == "Corrected View (Stage)"
    assert w.l_corr.text() == "Corrected View: Stage (STS)"
    # a click: a menu with both and Off
    w._corrected_clicked()
    assert [x.text() for x in w.corrected_menu.actions() if x.text()] == ["Stage (STS)", "Chip 1 (CCS)",
                                                                           "Off (the image as scanned)"]
    w.corrected_menu.close()
    w.set_corrected_view("chip:Chip 1")
    assert w.a_corr.text() == "Corrected View (Chip 1)" and w.l_corr.text() == "Corrected View: Chip 1 (CCS)"
    # a schedule runs: its chip when it starts – the user can still turn it off (or pick another)
    # for the run; after it: the user's choice from before the run
    w.set_corrected_view("stage")
    state["forced"] = "chip:Chip 1"
    w.sync_corrected_view()
    assert w.corrected_view() == "chip:Chip 1" and w.a_corr.isEnabled() and "schedule" in w.l_corr.text()
    w.set_corrected_view(None)  # the image as scanned, during the run
    w.sync_corrected_view()
    assert w.corrected_view() is None and w.l_corr.text() == "Raw view (beam)" and w.view.correction is None
    state["forced"] = None
    w.sync_corrected_view()
    assert w.corrected_view() == "stage" and w.a_corr.isEnabled()
    # Center with stage: the provider's field → stage map when it gives one
    w.engine.config.center_um  # noqa: B018
    c0 = np.asarray(w.engine.config.center_um, float)
    assert w.stage_move_for(c0[0] + 1.0, c0[1]) == pytest.approx((-1.0, 0.0))  # the mirror: X opposite
    state["stage_move"] = rot
    assert w.stage_move_for(c0[0] + 1.0, c0[1]) == pytest.approx((rot[0, 0], rot[1, 0]))
    del state["stage_move"]
    # the image: field points shown turned by 30°, cropped; a click maps back to the field point
    w.scan.b_run.click()
    qtbot.waitUntil(lambda: w.view.frame() is not None and w.view.frame().complete, timeout=15000)
    eng.freeze()
    v = w.view
    cfg = v.frame().config
    c = np.asarray(cfg.center_um)
    d = v.display_transform()
    assert d is not None and v.display_scale() > 1.0  # cropped: enlarged
    p0, px = v._widget_point(*c), v._widget_point(*(c + (cfg.width_um / 8, 0.0)))
    ang = math.degrees(math.atan2(-(px.y() - p0.y()), px.x() - p0.x()))
    assert ang == pytest.approx(30.0, abs=0.5)  # field +x shown at 30° (counter-clockwise)
    q = v._widget_point(*(c + (3.0, -2.0)))
    assert v._field_at(q) == pytest.approx(tuple(c + (3.0, -2.0)), abs=0.05 * cfg.pixel_size_um[0] + 1e-6)
    r = v.image_rect()
    for corner in (r.topLeft(), r.bottomRight()):  # every shown pixel is a scanned one: no empty corners
        inner = QtCore.QPointF(corner.x() + (1 if corner.x() < r.center().x() else -1),
                               corner.y() + (1 if corner.y() < r.center().y() else -1))
        assert v._field_at(inner) is not None
    w.set_corrected_view(None)
    assert v.display_transform() is None and w.l_corr.text() == "Raw view (beam)"


def test_a_pick_near_the_field_edge_centres_there_and_narrows_the_scan(qtbot, sem):
    """Centring pick (marker alignment): a click near the field edge moves the scan centre right there
    and narrows the scan to fit – it does not stop short; away from the edge the asked width is back."""
    eng = sem.engine
    half = eng.calibration.field_size_um / 2.0
    cfg = eng.center_and_fit((half - 1.0, 0.0), 20.0)  # a predicted mark near the edge
    assert cfg.center_um == pytest.approx((half - 1.0, 0.0)) and cfg.width_um <= 2.0 + 1e-6
    picked = []
    sem.request_pick("a mark", picked.append, targets=[(half - 1.0, 0.0)], width_um=20.0)
    assert sem._pick_clamped and "narrowed" in sem.l_pick.text()
    sem._picked(half - 2.0, 0.0)
    c = eng.config
    assert c.center_um == pytest.approx((half - 2.0, 0.0)) and 2.5 < c.width_um <= 4.0 + 1e-6  # (the overscan)
    sem._picked(0.0, 5.0)  # away from the edge: the asked width again
    c = eng.config
    assert c.center_um == pytest.approx((0.0, 5.0)) and c.width_um == pytest.approx(20.0)
    assert not sem._pick_clamped and "narrowed" not in sem.l_pick.text()
    sem._picked(half, half)  # the very corner: the smallest scan, just inside
    c = eng.config
    assert c.width_um == pytest.approx(eng.min_width_um()) and half - 0.2 < c.center_um[0] < half
    sem.reset_pick()
    assert eng.config.center_um == pytest.approx((half - 1.0, 0.0))
    sem.confirm_pick()
    assert picked == [pytest.approx((half - 1.0, 0.0))]


def test_the_centring_pick_shows_a_crosshair_across_the_whole_image(qtbot, sem):
    """Marker alignment: a green crosshair through the image centre reaches every edge of the image, open
    for PICK_CROSS_GAP px at the centre (the mark shows there)."""
    from easyebl.imaging.sem.view import PICK_CROSS_GAP

    w, v = sem, sem.view
    w.scan.b_run.click()
    qtbot.waitUntil(lambda: v.frame() is not None and v.frame().complete, timeout=15000)
    w.engine.freeze()
    w.request_pick("a mark", lambda p: None, targets=[], width_um=20.0)
    img = v.grab().toImage()
    r = v.image_rect().intersected(QtCore.QRectF(v.rect()))
    cx, cy = int(r.center().x()), int(r.center().y())

    def green(x, y):
        c = img.pixelColor(int(x), int(y))
        return c.green() > 200 and c.red() < 150 and c.blue() < 180

    for x, y in ((r.left() + 2, cy), (r.right() - 3, cy), (cx, r.top() + 2), (cx, r.bottom() - 3),
                 (r.left() + 0.25 * r.width(), cy), (cx, r.top() + 0.75 * r.height())):
        assert green(x, y), (x, y)
    assert not green(cx, cy) and PICK_CROSS_GAP >= 4  # open at the centre
    w.cancel_pick()
    assert not v._pick_centre_cross


def test_align_rotation_in_the_sem_window(qtbot, sem):
    """Align Rotation (SEM window, also the Stage tab's Faraday cup row): in the modal progress window, the cup
    not found in the first image is clicked, then R turned until the cup is where recorded; the R direction
    found is kept in litho.json.  One at a time; refused without the stage or a recorded cup."""
    from easyebl.imaging.align_rotation import CupNotFound, SimulatedRig
    from easyebl.imaging.sem.align import SEMAlignRig
    from easyebl.litho.settings import LithoSettings

    assert sem.align_rotation() is None and "needs the stage" in sem.log.toPlainText()
    c, f = (60000.0, 25000.0), (62000.0, 31000.0)
    st = LithoSettings.shared()
    st.set_position("Faraday cup", *f)
    st.set_position("Stage center", *c)
    assert st.r_direction == 1
    t = np.radians(-1.5)  # + R turns the sample clockwise here; turned by 1.5°
    rot = np.array([[np.cos(t), -np.sin(t)], [np.sin(t), np.cos(t)]])
    now = np.asarray(c) + rot @ (np.asarray(f) - c)
    sim = SimulatedRig(f, axis=c, stage_xy=now + np.array([30.0, 0.0]), r_deg=1.5, r_sign=-1, view_um=10.0)

    class Rig(SEMAlignRig):  # the window's rig, the hardware simulated
        def read_xy(self):
            return sim.read_xy()

        def move_xy(self, x, y):
            sim.move_xy(x, y)

        def read_r(self):
            return sim.read_r()

        def turn_r(self, r):
            sim.turn_r(r)

        def read_current(self):
            return sim.read_current()

        def find_cup(self, label, click):
            try:
                return sim.find_cup(label, False)
            except CupNotFound:
                if not click:
                    raise
            p = self._pick("click the cup", 20.0)
            d = self.m @ np.asarray(p)
            return float(d[0]), float(d[1])

    sem._stage = lambda: object()
    sem.align_rig_factory = Rig
    done = []
    sem.alignRotationDone.connect(done.append)
    assert sem.align_rotation() is not None and sem.busy is not None
    assert sem.align_rotation() is None and "already running" in sem.log.toPlainText()
    qtbot.waitUntil(lambda: getattr(sem, "_pick_cb", None) is not None, timeout=5000)  # not found: click it
    click = np.linalg.inv(sem.stage_move_matrix()) @ (sim.cup_now() - sim.stage)
    sem._picked(float(click[0]), float(click[1]))
    sem.confirm_pick()
    qtbot.waitUntil(lambda: bool(done), timeout=10000)
    out = done[0]
    assert isinstance(out, dict), out
    assert out["r_direction"] == -1 and abs(out["left_deg"]) < 0.01 and abs(np.remainder(sim.r_deg + 180, 360) - 180) < 0.01
    assert np.hypot(*(sim.stage - f)) < 1.0 and sem.busy is None and sem.align_run is None
    assert "Align Rotation: turned" in sem.log.toPlainText()
    assert LithoSettings.load(st.path).r_direction == -1
    st.set_position("Faraday cup", 0.0, 0.0)
    assert sem.align_rotation() is None and "not recorded" in sem.log.toPlainText()


def test_analyze_vibration_pattern(qtbot, sem, tmp_path):
    """Tool → Analyze vibration pattern: the simulated sample shakes at 60 Hz; found in the latest image."""
    from easyebl.imaging.vibration import line_timing

    w, eng = sem, sem.engine
    menu = next(a.menu() for a in w.menuBar().actions() if a.text().replace("&", "") == "Tool")
    assert [a.text().replace("&", "") for a in menu.actions()] == ["Analyze vibration pattern…", "Stage analysis…",
                                                                  "Stage backlash check…", "Stage periodic error…"]
    w.a_vibration.trigger()  # no image yet
    d = w.vibration
    qtbot.waitUntil(lambda: not d.busy, timeout=5000)
    assert d.isVisible() and d.result is None and "no SEM image yet" in d.info.text()

    backend = eng.handle.manager.backend
    backend.params.vibration = ((60.0, 0.05),)
    eng.update(nx=320, ny=240, dwell_s=6e-6, width_um=20.0)
    eng.single()
    qtbot.waitUntil(lambda: (f := eng.frames.latest_complete()) is not None and f.config.nx == 320, timeout=20000)
    for bidirectional in (False, True):
        eng.update(bidirectional=bidirectional)
        eng.single()
        qtbot.waitUntil(lambda: eng.frames.latest_complete().config.bidirectional is bidirectional, timeout=20000)
        d.b_again.click()
        qtbot.waitUntil(lambda: not d.busy, timeout=30000)
        r = d.result
        assert r is not None, d.info.text()
        top = max(r.peaks, key=lambda p: p.amplitude_nm)
        assert r.mains_hz == 60.0 and top.mains == 1 and top.amplitude_nm == pytest.approx(50.0, rel=0.2)
        assert r.line_period_s == pytest.approx(line_timing(eng.config)[0] * (2 if bidirectional else 1))
        assert "1 × 60 Hz" in d.table.item(0, 3).text()
    d.c_log.setChecked(True)
    path = d.save(str(tmp_path / "v.csv"))
    text = open(path, encoding="utf-8-sig").read()
    assert "frequency_hz" in text and "mains: 1 × 60 Hz" in text

    # an averaged image: one new frame is taken, and the live scan goes on
    eng.update(bidirectional=False)
    eng.set_options(averaging=4)
    eng.run()
    qtbot.waitUntil(lambda: eng.frames.latest().frames_averaged > 1, timeout=30000)
    d.b_again.click()
    qtbot.waitUntil(lambda: not d.busy, timeout=30000)
    assert d.result is not None and d.frame.frames_averaged == 1 and d.result.mains_hz == 60.0
    qtbot.waitUntil(lambda: eng.state == EngineState.LIVE, timeout=10000)
