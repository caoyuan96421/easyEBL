"""Hardware → Hardware Debug… and the menu bar's Release Beam Blanker button (offscreen Qt, simulators)."""
import pytest

pytest.importorskip("PySide6")
pytestmark = pytest.mark.gui

from PySide6 import QtWidgets  # noqa: E402

from easyebl.app.config import SystemConfig  # noqa: E402
from easyebl.imaging.engine import EngineState  # noqa: E402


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
            lw.modified = False
        app.shutdown(ask=False)
    qapp.setQuitOnLastWindowClosed(True)


def _table(t, col):
    return [t.item(r, col).text() if t.item(r, col) else "" for r in range(t.rowCount())]


def test_release_button_sits_at_the_bottom_of_the_column_group(qtbot, ui):
    mw = ui.main
    b, cl = mw.b_release, mw.mic.column_box.layout()
    qtbot.waitUntil(lambda: b.isVisible())
    assert b.parent() is mw.mic.column_box and b.isEnabled() and b.text() == "Release Beam Blanker"
    assert cl.itemAt(cl.count() - 1).widget() is b
    assert b.height() == mw.RELEASE_HEIGHT and b.width() >= mw.mic.column_box.width() - 16  # the group's full width
    assert b.compact and b.l_hint.isHidden() and "use SEM computer" in b.toolTip()  # one line: the hint in the tooltip
    assert b.font().pointSizeF() >= 18 or "font-size:20pt" in b.styleSheet()


def test_release_then_a_live_scan_engages_the_blanker_again(qtbot, ui):
    mw, mgr = ui.main, ui.backend.manager
    b, eng = mw.b_release, mw.sem.engine
    assert mgr.beam_state.blank
    b.click()
    qtbot.waitUntil(lambda: not b.isEnabled())
    assert mgr.blanker_released and not mgr.beam_state.blank and mgr.external_control is False
    assert b.text() == "Beam Blanker Released"
    mw.sem.scan.b_run.click()  # any beam use in easyEBL
    qtbot.waitUntil(lambda: eng.state == EngineState.LIVE, timeout=10000)
    qtbot.waitUntil(lambda: b.isEnabled())
    assert not mgr.blanker_released and b.text() == "Release Beam Blanker"
    b.click()  # while scanning: the scan is stopped first, then the blanker released
    qtbot.waitUntil(lambda: mgr.blanker_released, timeout=15000)
    assert eng.state in (EngineState.IDLE, EngineState.FROZEN) and not mgr.beam_state.blank
    assert "SEM scan stopped" in mw.log.toPlainText() and b.text() == "Beam Blanker Released"
    assert not b.isEnabled() and b.l_hint.isHidden()
    mw.sem.scan.b_run.click()  # easyEBL takes the beam again
    qtbot.waitUntil(lambda: eng.state == EngineState.LIVE, timeout=10000)
    eng.stop()
    qtbot.waitUntil(lambda: eng.state in (EngineState.IDLE, EngineState.FROZEN), timeout=10000)
    assert mgr.beam_state.blank


def test_hardware_debug_dialog_on_the_simulators(qtbot, ui):
    mw, mgr = ui.main, ui.backend.manager
    assert mw.a_hw_debug in mw.m_hardware.actions()
    mw.a_hw_debug.trigger()
    d = mw.hw_debug
    assert d is not None and d.isVisible()
    assert mw.hardware_debug() is d  # one dialog
    # AO: every DAC of the USB-6363, X / Y named, set and measured values
    assert _table(d.ao, 0) == ["ao0", "ao1", "ao2", "ao3"]
    assert _table(d.ao, 1)[:2] == ["X deflection", "Y deflection"]
    h = mgr.get_handle("test")
    h.park(2.0, -1.0, blank=True)
    d.refresh()
    assert float(_table(d.ao, 2)[0]) == pytest.approx(2.0) and float(_table(d.ao, 3)[0]) == pytest.approx(2.0, abs=0.01)
    assert float(_table(d.ao, 3)[1]) == pytest.approx(-1.0, abs=0.01)
    # AI: every input of the mode, the configured ones named
    assert len(_table(d.ai, 0)) == d.ai.rowCount() >= 16 and "video" in _table(d.ai, 1)
    assert all(v not in ("", "—", "busy") for v in _table(d.ai, 2))
    # digital lines: the blanker and the two SEM control wires, settable
    assert len(d.wire_labels) == len(mgr.config.external_control_map())
    assert d.c_blank.isChecked() and "blanked" in d.blank_state.text()
    d.c_blank.setChecked(False)
    assert not mgr.beam_state.blank and "beam on" in d.blank_state.text()
    d.c_ext.setChecked(True)
    assert mgr.external_control is True and mgr.beam_state.blank  # blanked before switching
    assert all("external" in lab.text() for lab in d.wire_labels.values())
    d.c_ext.setChecked(False)
    assert mgr.external_control is False
    # the released blanker shows, and the button follows the dialog's own switching too
    mw.b_release.click()
    d.refresh()
    assert "released" in d.blank_state.text() and "blanker released" in d.state.text()
    d.c_blank.setChecked(True)
    qtbot.waitUntil(lambda: mw.b_release.isEnabled())
    # DP-5 (mock): status fields and the raw diagnostic block
    d.read_dp5_status()
    assert d.dp5_fields.rowCount() > 10 and "serial_number" in _table(d.dp5_fields, 0)
    d.read_diagnostics()
    qtbot.waitUntil(lambda: d.diag_data is not None, timeout=5000)
    assert len(d.diag_data) == 192 and d.dp5_diag.toPlainText().startswith("192 bytes")
    d.reject()
    qtbot.waitUntil(lambda: mw.hw_debug is None)


def test_hardware_debug_shows_busy_while_scanning(qtbot, ui):
    mw = ui.main
    eng = mw.sem.engine
    d = mw.hardware_debug()
    mw.sem.scan.b_run.click()
    qtbot.waitUntil(lambda: eng.state == EngineState.LIVE, timeout=10000)
    d.refresh()
    assert "stream running" in d.state.text() and set(_table(d.ai, 2)) == {"busy"}
    assert not d.c_blank.isEnabled() and "(scan)" in _table(d.ao, 3)[0]
    eng.stop()
    qtbot.waitUntil(lambda: eng.state in (EngineState.IDLE, EngineState.FROZEN), timeout=10000)
    d.reject()


def _scope(qtbot, ui, answer):
    mw = ui.main
    asked = []
    ui.confirm = lambda title, text: asked.append(text) or answer
    d = mw.hardware_debug()
    d.ai.setCurrentCell(5, 0)  # ai5: not the video input
    sc = d.open_scope()
    assert d.open_scope() is sc and sc.channel.currentData() == "ai5"
    sc.points.setCurrentIndex(sc.points.findData(4096))
    sc.rate.setCurrentIndex(sc.rate.findData(20e3))
    return mw, d, sc, asked


def test_scope_stops_sem_imaging_after_asking(qtbot, ui):
    mw, d, sc, asked = _scope(qtbot, ui, True)
    eng, mgr = mw.sem.engine, ui.backend.manager
    mw.sem.scan.b_run.click()
    qtbot.waitUntil(lambda: eng.state == EngineState.LIVE, timeout=10000)
    sc.b_run.click()
    assert asked and "SEM imaging" in asked[0]
    assert eng.state in (EngineState.IDLE, EngineState.FROZEN) and sc.running
    qtbot.waitUntil(lambda: sc.spectrum is not None, timeout=10000)
    assert sc.peak_frequency() == pytest.approx(50.0, abs=6.0)
    assert mgr.active_owner == "oscilloscope" and mgr.lease.owner == "oscilloscope"
    assert "mV" in sc.stats.text() and sc.b_run.text() == "Stop"
    sc.range.setCurrentIndex(0)  # a setting change restarts the stream
    qtbot.waitUntil(lambda: sc.running and mgr.active_owner == "oscilloscope", timeout=5000)
    sc.b_run.click()
    assert not sc.running and mgr.active_owner is None and mgr.lease is None and mgr.beam_state.blank
    d.reject()  # closes the scope too
    qtbot.waitUntil(lambda: d.scope is None and mw.hw_debug is None)


def test_scope_does_nothing_when_the_stop_is_declined(qtbot, ui):
    mw, d, sc, asked = _scope(qtbot, ui, False)
    eng = mw.sem.engine
    mw.sem.scan.b_run.click()
    qtbot.waitUntil(lambda: eng.state == EngineState.LIVE, timeout=10000)
    sc.b_run.click()
    assert asked and not sc.running and not sc.b_run.isChecked() and eng.state == EngineState.LIVE
    eng.stop()
    qtbot.waitUntil(lambda: eng.state in (EngineState.IDLE, EngineState.FROZEN), timeout=10000)
    sc.b_run.click()  # nothing to stop now: no question
    assert len(asked) == 1 and sc.running
    sc.reject()
    assert ui.backend.manager.active_owner is None


def test_scope_rides_along_a_running_scan_on_the_video_input(qtbot, ui):
    mw, d, sc, asked = _scope(qtbot, ui, True)
    eng, mgr = mw.sem.engine, ui.backend.manager
    video = mgr.config.ai_channels["video"]
    sc.channel.setCurrentIndex(sc.channel.findData(video))
    mw.sem.scan.b_run.click()
    qtbot.waitUntil(lambda: eng.state == EngineState.LIVE, timeout=10000)
    sc.b_run.click()
    assert not asked and sc.mode == "tap" and sc.running  # no question: the scan goes on
    qtbot.waitUntil(lambda: sc.spectrum is not None, timeout=10000)
    assert eng.state == EngineState.LIVE and mgr.active_owner == "sem" and mgr.lease is None
    assert sc._factor == round(sc._src_rate / 20e3) and sc._eff_rate == pytest.approx(sc._src_rate / sc._factor)
    assert sc.spectrum[0][-1] == pytest.approx(sc._eff_rate / 2)  # the FFT at the downsampled rate
    assert "riding along" in sc.stats.text()
    sc.b_run.click()
    assert not sc.running and not mgr._ai_taps and eng.state == EngineState.LIVE
    eng.stop()
    qtbot.waitUntil(lambda: eng.state in (EngineState.IDLE, EngineState.FROZEN), timeout=10000)
    sc.b_run.click()  # no scan now: its own stream, nothing to ask
    assert sc.mode == "own" and not asked
    qtbot.waitUntil(lambda: sc.spectrum is not None, timeout=10000)
    sc.reject()
