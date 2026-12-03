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


def test_release_button_sits_in_the_middle_of_the_menu_bar(qtbot, ui):
    mw = ui.main
    b, mb = mw.b_release, mw.menuBar()
    qtbot.waitUntil(lambda: b.isVisible() and b.width() >= 240)
    assert b.parent() is mb and b.isEnabled() and b.text() == "Release Beam Blanker"
    menus_end = max(mb.actionGeometry(a).right() for a in mb.actions() if a.isVisible())
    assert b.geometry().left() > menus_end
    assert abs(b.geometry().center().x() - mb.width() // 2) <= 2 or b.geometry().left() == menus_end + 12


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
    b.click()  # refused while scanning: stays enabled, says why
    assert b.isEnabled() and not mgr.blanker_released
    assert "Release Beam Blanker" in mw.log.toPlainText()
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
