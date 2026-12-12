"""easyEBL system configuration and backend (simulators, no Qt)."""
import json

from easyebl.app.backend import SystemBackend
from easyebl.app.config import SystemConfig


def test_config_roundtrip_and_presets(tmp_path):
    c = SystemConfig.hardware(device="Dev2", port="COM7")
    c.daq.rate = 1e6
    c.microscope.baudrate = 19200
    p = c.save(str(tmp_path / "system.json"))
    back = SystemConfig.load(p)
    assert back == c and back.daq.rate == 1e6 and back.microscope.port == "COM7"
    assert not back.simulated and back.as_simulated().simulated
    s = back.as_simulated()
    assert (s.daq.backend, s.eds.mca, s.microscope.port) == ("sim", "mock", "sim")
    assert s.daq.device == "Dev2" and s.microscope.baudrate == 19200  # addresses are kept
    # unknown keys and a broken file are tolerated
    (tmp_path / "odd.json").write_text(json.dumps({"daq": {"backend": "sim", "bogus": 1}, "x": {}}))
    assert SystemConfig.load(str(tmp_path / "odd.json")).daq.backend == "sim"
    (tmp_path / "bad.json").write_text("{not json")
    assert SystemConfig.load(str(tmp_path / "bad.json")) == SystemConfig()
    # the default is safe: everything simulated
    assert SystemConfig().simulated


def test_backend_on_simulators(tmp_path):
    b = SystemBackend(SystemConfig(), eds_settings_path=str(tmp_path / "eds.json"), microscope_delay_s=0.01).start()
    try:
        st = b.status()
        assert {k: s.state for k, s in st.items()} == {"daq": "sim", "eds": "sim", "microscope": "sim", "stage": "sim",
                                                       "picoammeter": "sim"}
        assert b.engine.handle.manager is b.manager and b.eds.handle.manager is b.manager  # one DAQ for every subsystem
        assert b.microscope.field_scale is not None and b.busy == []
        b.microscope.sem.set_magnification(2000).result(10)  # the field follows the magnification
        assert b.engine.calibration.field_size_um == 50.0
    finally:
        b.close()
    assert b.manager is None and b.microscope.link.state == "closed"


def test_a_failing_device_does_not_stop_the_others(tmp_path):
    c = SystemConfig()
    c.microscope.port = "COM_DOES_NOT_EXIST"
    c.microscope.stage_port = "none"  # (never the real stage controller from a test)
    c.eds.mca = "none"
    b = SystemBackend(c, eds_settings_path=str(tmp_path / "eds.json")).start()
    try:
        st = b.status()
        assert st["daq"].state == "sim" and st["eds"].state == "off"
        assert st["microscope"].state == "error" and "COM_DOES_NOT_EXIST" in st["microscope"].text
        assert b.microscope.link is not None and not b.microscope.link.connected and b.engine is not None
    finally:
        b.close()


def test_start_reports_each_step(tmp_path):
    """The splash screen's text: one line per component the configuration opens, in order; a failure
    is reported after its step."""
    c = SystemConfig()
    c.microscope.port = "COM_DOES_NOT_EXIST"
    c.microscope.stage_port = "none"  # (never the real stage controller from a test)
    c.picoammeter.kind = "none"
    seen = []
    b = SystemBackend(c, eds_settings_path=str(tmp_path / "eds.json")).start(progress=seen.append)
    try:
        assert seen[:3] == ["Opening the DAQ (simulated)…", "Opening the EDS (simulated)…",
                            "Connecting to the microscope (COM_DOES_NOT_EXIST)…"]
        assert seen[3].startswith("Microscope: failed – ") and len(seen) == 4  # no picoammeter configured
    finally:
        b.close()
    hw = SystemBackend(SystemConfig.hardware(device="Dev2", port="COM7"))
    texts = [t for _, _, t, _ in hw.start_steps()]
    assert texts[0] == "Opening the DAQ (Dev2)…" and texts[2] == "Connecting to the microscope (COM7)…"


def test_devices_that_drop_reconnect_by_themselves(tmp_path):
    """The SEM, the stage and the EDS are tried again every AUTO_RECONNECT_S while not connected."""
    import time

    c = SystemConfig()
    b = SystemBackend(c, eds_settings_path=str(tmp_path / "eds.json"), microscope_delay_s=0.01)
    b.AUTO_RECONNECT_S = 0.3
    b.start()
    try:
        link = b.microscope.link
        for k in (link, link.stage_link):
            k._set_state("disconnected", "test: a reply was lost")
        assert b.status()["microscope"].state == "error" and b.status()["stage"].state == "error"
        t0 = time.monotonic()
        while (link.state != "connected" or link.stage_link.state != "connected") and time.monotonic() - t0 < 10:
            time.sleep(0.05)
        assert link.state == "connected" and link.stage_link.state == "connected"
        assert b.status()["microscope"].state == "sim" and b.status()["stage"].state == "sim"
    finally:
        b.close()
    assert b._auto_thread is None


def test_an_unplugged_dp5_comes_back_by_itself(tmp_path):
    import time

    b = SystemBackend(SystemConfig(), eds_settings_path=str(tmp_path / "eds.json"), microscope_delay_s=0.01)
    b.AUTO_RECONNECT_S = 0.3
    b.start()
    try:
        assert b.eds.connected
        b.mca.mock_transport.unplug()
        t0 = time.monotonic()
        while b.eds.connected and time.monotonic() - t0 < 15:
            time.sleep(0.05)
        assert not b.eds.connected and b.status()["eds"].state == "error"
        b.mca.mock_transport.plug()
        t0 = time.monotonic()
        while not b.eds.connected and time.monotonic() - t0 < 15:
            time.sleep(0.05)
        assert b.eds.connected and b.status()["eds"].state == "sim"
    finally:
        b.close()
