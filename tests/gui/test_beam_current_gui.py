"""The global beam current (simulated picoammeter): the beam monitor's readout, the Hardware Debug
group and the Hardware dialog's settings (offscreen Qt, simulators)."""
import pytest

pytest.importorskip("PySide6")
pytestmark = pytest.mark.gui

from PySide6 import QtWidgets  # noqa: E402

from easyebl.app.config import PicoammeterSection, SystemConfig  # noqa: E402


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


def test_config_of_the_picoammeter(tmp_path):
    c = SystemConfig()
    assert c.picoammeter == PicoammeterSection("sim", "GPIB0::22::INSTR") and c.simulated
    hw = SystemConfig.hardware()
    assert hw.picoammeter.kind == "keithley486" and not hw.simulated
    assert hw.as_simulated().picoammeter.kind == "sim"
    c.picoammeter = PicoammeterSection("keithley486", "GPIB0::7::INSTR")
    p = c.save(str(tmp_path / "s.json"))
    assert SystemConfig.load(p).picoammeter == c.picoammeter


def test_beam_current_in_the_beam_monitor_and_hardware_debug(qtbot, ui):
    mw, b = ui.main, ui.backend
    m = b.beam_current
    assert m is not None and m.connected and b.status()["picoammeter"].state == "sim"
    assert "picoammeter" in mw.status_lights
    lab = mw.l_beam_current
    assert lab.parent() is mw.monitor_box
    # blanked: (almost) nothing; the beam on: the simulator's 100 pA, shown as an absolute value
    h = b.manager.get_handle("test")
    h.park(0.0, 0.0, blank=False)
    try:
        qtbot.waitUntil(lambda: m.current_a is not None and m.current_a > 90e-12, timeout=5000)
        mw.update_beam_current()
        num, unit = lab.text().removeprefix("Beam current ").split()
        assert unit == "pA" and float(num) == pytest.approx(100.0, abs=1.0)
        mw.a_hw_debug.trigger()
        d = mw.hw_debug
        d.refresh()
        assert "Simulated picoammeter" in d.pico_state.text() and d.pico_value.text().endswith("pA")
        assert d.b_pico_zero.isEnabled()
        n = m.meter.zero_corrections
        d.b_pico_zero.click()
        qtbot.waitUntil(lambda: m.meter.zero_corrections == n + 1, timeout=3000)
    finally:
        h.park()
    qtbot.waitUntil(lambda: m.current_a is not None and m.current_a < 1e-12, timeout=5000)


def test_hardware_dialog_picoammeter_settings(qtbot):
    from easyebl.app.gui import HardwareDialog

    c = SystemConfig()
    d = HardwareDialog(c, persistent=False)
    qtbot.addWidget(d)
    assert d.pico_kind.currentData() == "sim"
    d.pico_kind.setCurrentIndex(d.pico_kind.findData("keithley486"))
    d.pico_resource.setText("GPIB0::9::INSTR")
    out = d.config()
    assert out.picoammeter == PicoammeterSection("keithley486", "GPIB0::9::INSTR")
    d.set_config(SystemConfig())
    assert d.pico_kind.currentData() == "sim"
