"""The easyEBL program: the backend and its one window, hardware dialog, single instance (offscreen Qt)."""
import uuid

import pytest

pytest.importorskip("PySide6")
pytestmark = pytest.mark.gui

from PySide6 import QtCore, QtGui, QtWidgets  # noqa: E402

from easyebl.app.config import SystemConfig  # noqa: E402


def _flush(app):
    for _ in range(3):
        app.processEvents()
        QtCore.QCoreApplication.sendPostedEvents(None, QtCore.QEvent.DeferredDelete)


@pytest.fixture
def ui(qtbot, tmp_path, monkeypatch):
    from easyebl.app.gui import EasyEBLApp

    qapp = QtWidgets.QApplication.instance()
    monkeypatch.setattr(QtWidgets.QApplication, "quit", lambda *a: None)
    cfg = SystemConfig()
    cfg.path = str(tmp_path / "system.json")
    asked = []
    app = EasyEBLApp(cfg, eds_settings_path=str(tmp_path / "eds.json"), microscope_delay_s=0.01,
                     confirm=lambda title, text: asked.append(text) or True)
    app.asked = asked
    app.start()
    yield app
    if app.main.litho is not None:
        app.main.litho.modified = False
    if not app.closing:
        app.shutdown(ask=False)
    qapp.setQuitOnLastWindowClosed(True)


def test_the_window_shows_the_hardware(ui):
    mw = ui.main
    assert mw.isVisible()
    assert {k: l.property("state") for k, l in mw.status_lights.items()} == {"daq": "sim", "eds": "sim",
                                                                               "microscope": "sim", "stage": "sim",
                                                                               "picoammeter": "sim"}
    assert not QtWidgets.QApplication.instance().quitOnLastWindowClosed()  # the program ends with shutdown()


def test_the_vacuum_light(ui, qtbot):
    """Green below 1 Pa, red with the pressure otherwise, gray when it is not known; read by itself."""
    mw, m = ui.main, ui.backend.microscope
    sim = m.link.session.simulator

    def shows(state, text):
        qtbot.waitUntil(lambda: (mw.vacuum_light.property("state"), mw.vacuum_label.text()) == (state, text),
                        timeout=15000)

    shows("ok", "Vacuum")
    assert "< 1 Pa" in mw.vacuum_light.toolTip()
    for sent, text in (("10", "Vacuum 10 Pa"), (">270Pa", "Vacuum > 270 Pa"), ("1", "Vacuum 1 Pa")):
        sim.sem["VACD"] = sent
        shows("error", text)
    assert "chamber vacuum lost – 10 Pa" in mw.log.toPlainText()
    sim.sem["VACD"] = "<1Pa"
    shows("ok", "Vacuum")
    sim.options.reports_vacuum = False  # an SEM without it: gray
    shows("off", "Vacuum")


def test_the_subsystems_share_the_backend(ui, qtbot):
    mw = ui.main
    sem, eds = ui.open("sem"), ui.open("eds")
    assert sem is mw.sem and type(sem).__name__ == "SEMWindow" and sem.engine is ui.backend.engine
    assert eds is mw.eds and eds.ctrl is ui.backend.eds and mw.mic.link is ui.backend.microscope.link
    sem.scan.b_run.click()
    qtbot.waitUntil(lambda: sem.view.frame() is not None, timeout=15000)
    sem.engine.stop()


def test_reconfigure_reconnects(ui, tmp_path):
    app = QtWidgets.QApplication.instance()
    ui.open("sem")
    new = SystemConfig()
    new.path = ui.config.path
    new.microscope.port = "none"
    new.eds.mca = "none"
    old = ui.main.sem
    assert ui.restart_backend(new)
    _flush(app)
    assert ui.asked and ui.main.sem is not old  # asked first, the subsystems built again
    st = ui.backend.status()
    assert st["microscope"].state == "off" and st["stage"].state == "off" and st["eds"].state == "off"
    assert st["daq"].state == "sim"
    assert SystemConfig.load(new.path).microscope.port == "none"  # saved
    ok, why = ui.available("eds")
    assert not ok and "not used" in why
    ui.refresh_status()
    assert ui.main.eds is None and ui.main.status_lights["eds"].property("state") == "off"


def test_shutdown_disconnects_everything(ui):
    link = ui.backend.microscope.link
    daq = ui.backend.manager.backend
    cfg = daq.config
    assert ui.shutdown()
    assert ui.closing and not ui.backend.started and link.state == "closed" and not ui.main.isVisible()
    # the beam is left to the SEM: blanker released (beam on), at the park position, the SEM's scan
    assert daq.static_xyb == (cfg.park_x_v, cfg.park_y_v, False) and not daq.is_open
    assert not daq.external_control


def test_a_reconnect_keeps_the_beam_blanked(ui):
    daq = ui.backend.manager.backend
    assert ui.restart_backend(ask=False)
    assert daq.static_xyb[2] is True and not daq.is_open  # the old device: blanked, easyEBL takes it again


def test_hardware_dialog_roundtrip(qtbot):
    from easyebl.app.gui import HardwareDialog

    c = SystemConfig.hardware(device="Dev3", port="COM9")
    c.daq.rate, c.daq.ai_terminal, c.microscope.baudrate = 2e6, "RSE", 19200
    d = HardwareDialog(c)
    qtbot.addWidget(d)
    out = d.config()
    assert out == c
    d.set_config(c.as_simulated())
    sim = d.config()
    assert (sim.daq.backend, sim.eds.mca, sim.microscope.port) == ("sim", "mock", "sim")
    d.mic_port.setEditText("COM12")
    assert d.port() == "COM12"


def _pick(combo, data):
    i = combo.findData(data)
    assert i >= 0, data
    combo.setCurrentIndex(i)


def test_hardware_dialog_wiring_tab(ui, qtbot):
    """Wiring tab: USB-6363 dropdowns, conflicts block Apply, the wiring is saved and used by the (simulated) DAQ."""
    from easyebl.app.gui import HardwareDialog

    d = HardwareDialog(ui.config)
    qtbot.addWidget(d)
    w = d.wiring
    assert [d.tabs.tabText(i) for i in range(d.tabs.count())] == ["Devices", "Wiring"]
    assert d.config().wiring is None  # untouched: still the preset's wiring (no section written)
    assert [w.ao_x.itemData(i) for i in range(w.ao_x.count())] == ["ao0", "ao1", "ao2", "ao3"]
    assert w.blank.count() == 32 and w.blank.currentData() == "port0/line23"
    assert [n for n, ch, _ in w.ext.items()] == [None, None] and [ch for _, ch, _ in w.ext.items()] == ["PFI6", "PFI7"]
    ai = w.ai.rows[0]["combo"]
    assert ai.count() == 32 and ai.currentData() == "ai0"
    # DIFF: only the AI+ channels of the pairs are offered
    _pick(w.ai_terminal, "DIFF")
    assert ai.count() == 16 and ai.findData("ai8") < 0 and ai.findData("ai16") >= 0
    _pick(w.ai_terminal, "RSE")
    # the video input range lives here too (not in the SEM window)
    assert w.ai_range.currentData() is None and "±10 V" in w.ai_range.itemText(0)
    _pick(w.ai_range, 2.0)

    # a conflict: two signals on one output
    _pick(w.ao_y, "ao0")
    assert not d._ok.isEnabled() and d.tabs.tabText(1).startswith("Wiring ⚠")
    assert "share the analog output ao0" in w.issues_label.text() and "#f55" in w.ao_y.styleSheet()
    _pick(w.ao_y, "ao1")
    assert d._ok.isEnabled() and d.tabs.tabText(1) == "Wiring" and w.ao_y.styleSheet() == ""
    # PFI6 is port1/line6: a static line there clashes with the relay line
    r = w.static.add_row("relay", "PFI6")
    assert not d._ok.isEnabled() and "#f55" in r["combo"].styleSheet()
    _pick(r["combo"], "PFI9")
    assert d._ok.isEnabled()

    # a second SE input, used by EDS; clock export; X/Y on other outputs
    _pick(w.ao_x, "ao2")
    _pick(w.aux0, "ao0")
    r = w.ai.add_row("bse", "ai4")
    _pick(w.eds_video, "bse")
    _pick(w.clock_out, "PFI12")
    out = d.config()
    assert out.wiring.ai_channels == {"video": "ai0", "bse": "ai4"} and out.wiring.eds_video == "bse"
    assert (out.wiring.ao_x, out.wiring.aux0, out.wiring.sample_clock_out) == ("ao2", "ao0", "PFI12")
    assert out.wiring.static_lines == {"relay": "PFI9"} and out.daq.ai_terminal == "RSE" and out.daq.ai_range_v == 2.0

    # Apply & reconnect: saved with the system config and used by the HAL and its consumers
    assert ui.restart_backend(out, ask=False)
    back = SystemConfig.load(ui.config.path)
    assert back.wiring == out.wiring
    cfg = ui.backend.manager.config
    assert (cfg.ao_x, cfg.aux_physical("aux0"), cfg.sample_clock_out) == ("ao2", "ao0", "PFI12")
    assert cfg.ai_channels == {"video": "ai0", "bse": "ai4"} and cfg.static_lines == {"relay": "PFI9"}
    assert ui.backend.eds.options.video_channel == "bse" and cfg.ai_range_v == 2.0
    assert ui.backend.engine.options.ai_range_v is None  # the SEM uses the hardware range

    # reopened, the dialog shows the saved wiring; Reset to preset brings back today's defaults
    d2 = HardwareDialog(ui.config)
    qtbot.addWidget(d2)
    assert d2.wiring.wiring() == out.wiring and d2.config().wiring == out.wiring
    d2.reset_wiring()
    assert d2.wiring.wiring() == d2.preset_wiring() and d2.wiring.ao_x.currentData() == "ao0"
    _pick(d2.daq_preset, "default")  # another preset loads its wiring
    assert d2.wiring.blank.currentData() == "port0/line0"


def test_single_instance(qtbot):
    """A second start (another process) hands its request to the running program."""
    import subprocess
    import sys

    from easyebl.app import _listen, _send_to_running

    name = "easyebl-test-" + uuid.uuid4().hex[:8]
    assert not _send_to_running(name, "show")  # nothing running yet
    got = []

    class Target(QtCore.QObject):
        def handle_command(self, cmd):
            got.append(cmd)

    t = Target()
    server = _listen(name, t)
    code = (f"from easyebl.app import _send_to_running; "
            f"raise SystemExit(0 if _send_to_running({name!r}, 'open sem,eds') else 3)")
    p = subprocess.Popen([sys.executable, "-c", code])
    try:
        qtbot.waitUntil(lambda: got == ["open sem,eds"], timeout=15000)
        qtbot.waitUntil(lambda: p.poll() is not None, timeout=10000)
        assert p.returncode == 0
    finally:
        if p.poll() is None:
            p.kill()
        server.close()


def test_scan_monitor_in_the_window(ui, qtbot):
    import numpy as np

    from easyebl.core import OutputChunk

    mon = ui.main.monitor
    assert ui.main.monitor_box.isVisible() and mon.worker.running and ui.scan_tap.enabled
    assert ui.backend.manager.backend.output_tap is ui.scan_tap
    mon.retention.setValue(0)  # keep everything: the test must not race the persistence
    # unblanked at (+5 V, +5 V), blanked at (−5 V, −5 V)
    n = 20000
    c = OutputChunk(np.r_[np.full(n, 5.0), np.full(n, -5.0)], np.r_[np.full(n, 5.0), np.full(n, -5.0)],
                    np.r_[np.zeros(n, bool), np.ones(n, bool)])
    h = ui.backend.manager.get_handle("monitor-test")
    h.run_stream(500e3, [c])
    h.close()
    qtbot.waitUntil(lambda: mon.stats.total >= n, timeout=5000)
    img = mon.screen.image
    res = mon.settings()[0]
    assert img.width() == img.height() == res == 256

    def lit(xv, yv):
        col = int((xv + 10) / 20 * res)
        row = res - 1 - int((yv + 10) / 20 * res)
        return img.pixelIndex(col, row)

    assert lit(5, 5) == 255 and lit(-5, -5) == 0 and lit(0, 0) == 0
    # the beam spot is always shown: parked and blanked after the stream (hollow) …
    cfg = ui.backend.manager.config
    qtbot.waitUntil(lambda: mon.screen.spot == (cfg.park_x_v, cfg.park_y_v, True), timeout=5000)
    # … and solid where the beam is switched on
    h = ui.backend.manager.get_handle("monitor-test-2")
    h.park(-3.0, 7.0, blank=False)
    qtbot.waitUntil(lambda: mon.screen.spot == (-3.0, 7.0, False), timeout=5000)
    h.park()
    h.close()
    pt = mon.screen.spot_point()
    r = mon.screen.screen_rect()
    assert r.contains(pt.toPoint())
    mon.grab()  # paints offscreen
    # settings are saved with the configuration
    mon.res.setCurrentIndex(mon.res.findData(128))
    mon.retention.setValue(3.5)
    saved = SystemConfig.load(ui.config.path).monitor
    assert (saved.resolution, saved.retention_s) == (128, 3.5)
    qtbot.waitUntil(lambda: mon.screen.image.width() == 128, timeout=5000)


def test_scan_monitor_follows_the_scan_orientation(ui):
    new = SystemConfig()
    new.path = ui.config.path
    new.daq.invert_x, new.daq.swap_xy = True, True
    assert ui.restart_backend(new, ask=False)
    mon = ui.main.monitor
    mon.worker.step()  # the worker applies the setting
    assert mon.worker.acc.orientation == (True, False, True)
    assert ui.backend.engine.calibration.swap_xy and ui.backend.engine.calibration.invert_x


def test_only_the_four_subsystems():
    """The old debug / tool windows (vector, GDS, dose, alignment, raster, HAL) are gone."""
    from easyebl.app.gui import SUBSYSTEMS

    assert [s.key for s in SUBSYSTEMS] == ["sem", "eds", "microscope", "litho"]


def test_the_splash_screen(qtbot):
    """The logo and one line per step of the start, closed when the main window shows."""
    from easyebl.gui.splash import Splash, logo_pixmap

    pm = logo_pixmap()
    assert (pm.width(), pm.height()) == (480, 280) and not pm.toImage().isNull()
    s = Splash()
    qtbot.addWidget(s)
    s.show()
    s.step("Opening the DAQ (simulated)…")
    s.step("Building the windows…")
    assert s.messages == ["Opening the DAQ (simulated)…", "Building the windows…"]
    assert s.message().strip() == "Building the windows…"  # the last step on screen
    w = QtWidgets.QWidget()
    qtbot.addWidget(w)
    w.show()
    s.finish(w)
    qtbot.waitUntil(lambda: not s.isVisible())


def test_a_new_dp5_is_offered_the_set_up(ui, qtbot, monkeypatch):
    """Once until it is plugged in again or Reconnect; not while something runs; a result is reported."""
    from easyebl.hal.dp5 import winsetup as ws

    dev = ws.DP5Device(ws.HARDWARE_ID + r"\1")
    now, yes, asked, ran, result = [dev], [False], [], [], [ws.SetupDeclined("no permission")]
    busy = []

    def run(instance, hwnd):
        ran.append(instance)
        if isinstance(result[0], Exception):
            raise result[0]
        return result[0]

    ui.timer.stop()
    ui.DP5_SETTLE_S = 0.0
    ui.confirm_dp5 = lambda title, text: asked.append(text) or yes[0]
    shown, again = [], []
    monkeypatch.setattr(ui, "_message", lambda title, text, warning=False: shown.append(text))
    monkeypatch.setattr(ws, "run_elevated", run)
    monkeypatch.setattr(type(ui.backend), "busy", property(lambda self: busy))
    monkeypatch.setattr(ui.backend, "dp5_to_set_up", lambda: now[0])
    monkeypatch.setattr(ui.backend, "reconnect", lambda key: again.append(key) or (_ for _ in ()).throw(
        RuntimeError("test")))

    busy.append("SEM scanning")
    ui.refresh_status()
    assert not asked
    busy.clear()
    ui.refresh_status()
    ui.refresh_status()
    assert len(asked) == 1 and "Windows has no driver" in asked[0] and not ran  # Not now

    yes[0] = True
    ui.reconnect("eds")  # asks again; the permission is refused: no message box, not asked again
    ui.refresh_status()
    qtbot.waitUntil(lambda: ran and not ui._dp5_busy)
    ui.refresh_status()
    assert len(asked) == 2 and len(ran) == 1 and not shown

    result[0] = ws.SetupError("selecting WinUSB failed")
    now[0] = None  # unplugged …
    ui.refresh_status()
    now[0] = ws.DP5Device(dev.instance, "libusbK")  # … and plugged in again
    ui.refresh_status()
    qtbot.waitUntil(lambda: len(ran) == 2 and not ui._dp5_busy)
    assert "replaces" in asked[2] and "selecting WinUSB failed" in shown[0]

    result[0] = ""
    ui.reconnect("eds")
    again.clear()
    ui.refresh_status()
    qtbot.waitUntil(lambda: len(ran) == 3 and not ui._dp5_busy)
    assert again == ["eds"] and len(shown) == 1


def test_a_dp5_is_given_time_to_settle(ui, monkeypatch):
    from easyebl.hal.dp5 import winsetup as ws

    asked = []
    ui.timer.stop()
    ui.confirm_dp5 = lambda title, text: asked.append(text)
    monkeypatch.setattr(ui.backend, "dp5_to_set_up", lambda: ws.DP5Device(ws.HARDWARE_ID + r"\1"))
    ui.refresh_status()
    assert not asked
    ui._dp5_seen = (ui._dp5_seen[0], ui._dp5_seen[1] - 10)
    ui.refresh_status()
    assert len(asked) == 1
