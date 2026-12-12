"""Pulse-processor HAL: the DP5 adapter (on the driver's mock device)."""
import threading
import time

import numpy as np
import pytest

from easyebl.hal.mca import (
    DP5PulseProcessor,
    MCABusyError,
    MCAError,
    MCAReading,
    create_pulse_processor,
)


# ------------------------------------------------------------------ DP5 (mock transport)
@pytest.fixture
def dp5():
    p = DP5PulseProcessor(mock=True, mock_cps=20e3).open()
    yield p
    p.close()


def test_dp5_open_info_and_config(dp5):
    assert dp5.is_open and dp5.channels > 0
    info = dp5.info()
    assert info["mock"] is True and info["serial"]
    dp5.configure({"MCAC": 2048})
    assert dp5.channels == 2048
    assert dp5.get_settings(["MCAC"])["MCAC"].startswith("2048")


def test_dp5_preset_real_time_stops_the_mca(dp5):
    dp5.set_preset_real_time(0.05)
    assert dp5.preset_real_time == 0.05
    dp5.clear()
    dp5.enable()
    st = dp5.wait_done(timeout=3.0, expected_s=0.05)
    assert st.preset_done  # like the real DP5, PRER leaves "MCA enabled" set …
    assert not dp5.status().mca_enabled  # … so wait_done disabled it
    r = dp5.read(clear=True)
    assert r.real_time == pytest.approx(0.05, abs=2e-3)
    assert r.counts.size == dp5.channels and r.total > 0
    after = dp5.status()
    assert after.real_time == 0 and not after.preset_done


def test_dp5_acquire_with_updates_and_cancel(dp5):
    seen = []
    r = dp5.acquire(0.2, on_update=seen.append, update_s=0.05)
    assert r.real_time == pytest.approx(0.2, abs=5e-3) and seen and seen[-1] is r
    cancel = threading.Event()
    threading.Timer(0.1, cancel.set).start()
    r = dp5.acquire(5.0, cancel=cancel)
    assert r.real_time < 2.0


def test_session_is_exclusive(dp5):
    with dp5.session("eds"):
        with dp5.session("eds"):  # re-entrant
            assert dp5.owner == "eds"
        with pytest.raises(MCABusyError):
            with dp5.session("other"):
                pass
    assert dp5.owner is None


def test_reading_rates():
    r = MCAReading(np.zeros(4, np.int64), real_time=2.0, acc_time=1.9, fast_count=2000, slow_count=1500,
                   mca_enabled=False, preset_done=True)
    assert r.icr == 1000 and r.ocr == 750 and r.dead_fraction == pytest.approx(0.25)
    assert r.live_time == pytest.approx(1.5)


# ------------------------------------------------------------------ factory
def test_create_pulse_processor():
    p = create_pulse_processor("mock").open()
    try:
        assert isinstance(p, DP5PulseProcessor) and p.info()["mock"] is True
    finally:
        p.close()
    with pytest.raises(ValueError):
        create_pulse_processor("sim")


def test_speed_presets_leave_the_slow_threshold_alone(dp5):
    """THSL follows the EDS minimum energy only: no speed preset writes it."""
    from easyebl.hal.dp5.presets import SHAPING_KEYS, SPEEDS

    assert "THSL" not in SHAPING_KEYS and all("THSL" not in s["config"] for s in SPEEDS.values())
    dp5.configure({"THSL": "3.000"})
    for speed in (1, 5, 3):
        dp5.apply_speed(speed)
        assert float(dp5.get_settings(["THSL"])["THSL"]) == pytest.approx(3.0, abs=0.01)


def test_speed_preset_table():
    from easyebl.hal.dp5.presets import SPEEDS

    assert SPEEDS[1]["config"]["TPFA"] == "100"  # 50 ns did not work reliably
    assert {s["config"]["BLRU"] for s in SPEEDS.values()} == {"0"}  # one baseline restorer setting


# ------------------------------------------------------------------ connection (open / loss / reopen)
def test_dp5_driver_opens_again_after_a_failed_open():
    from easyebl.hal.dp5 import DP5
    from easyebl.hal.dp5.mock import MockTransport

    t = MockTransport(seed=1)
    t.present = False
    dev = DP5(t, call_timeout=2.0)
    with pytest.raises(IOError):
        dev.open()
    assert not dev.is_open
    t.plug()
    try:
        assert dev.open().is_open and dev.status().serial_number  # no early return on the dead worker
    finally:
        dev.close()


def test_processor_unopened_then_failed_open_then_open():
    p = DP5PulseProcessor(mock=True, call_timeout=2.0)
    seen = []
    p.add_connection_listener(lambda on, why: seen.append(on))
    assert not p.connected and p.channels == DP5PulseProcessor.DEFAULT_CHANNELS and p.info() == {}
    with pytest.raises(MCAError, match="not connected"):
        p.status()
    p.mock_transport.unplug()
    t0 = time.monotonic()
    with pytest.raises(MCAError, match="cannot open"):
        p.open()
    assert time.monotonic() - t0 < 1.0 and not p.connected and "cannot open" in p.last_error
    p.mock_transport.plug()
    try:
        assert p.open().connected and p.info()["serial"] and p.status().real_time >= 0
        assert seen == [True] and p.last_error == ""
    finally:
        p.close()
    assert seen == [True, False] and not p.connected
    assert p.reconnect().connected  # the same object opens again after close
    p.close()


def test_unplugged_dp5_is_detected_and_reconnects():
    p = DP5PulseProcessor(mock=True, call_timeout=2.0, heartbeat_s=0.1).open()
    seen = []
    p.add_connection_listener(lambda on, why: seen.append((on, why)))
    try:
        p.mock_transport.unplug()
        deadline = time.monotonic() + 3.0
        while p.connected and time.monotonic() < deadline:  # nobody uses it: the heartbeat notices
            time.sleep(0.02)
        assert not p.connected and seen and seen[0][0] is False and "lost" in seen[0][1]
        with pytest.raises(MCAError, match="not connected"):
            p.read()
        with pytest.raises(MCAError):  # still unplugged
            p.reconnect()
        p.mock_transport.plug()
        assert p.reconnect().connected and seen[-1] == (True, "")
        r = p.read(clear=True)
        assert r.counts.size == p.channels
    finally:
        p.close()


def test_dp5_lost_on_transport_errors_while_in_use():
    p = DP5PulseProcessor(mock=True, call_timeout=2.0, heartbeat_s=None).open()
    try:
        p.mock_transport.unplug()
        with pytest.raises(Exception):
            p.status()  # ENODEV: lost at once
        assert not p.connected and p.device.lost is not None
    finally:
        p.close()


def test_dp5_lost_after_repeated_call_timeouts():
    from easyebl.hal.dp5 import DP5
    from easyebl.hal.dp5.mock import MockTransport

    class Hanging(MockTransport):
        hang = False

        def transact(self, *a, **kw):
            if self.hang:
                time.sleep(0.6)
            return super().transact(*a, **kw)

    t = Hanging(seed=1)
    dev = DP5(t, call_timeout=0.2)
    events = []
    dev.add_listener(lambda ev, payload: events.append(ev))
    dev.open()
    try:
        t.hang = True
        for _ in range(DP5.max_call_timeouts):
            with pytest.raises(TimeoutError):
                dev.status()
        assert not dev.is_open and "lost" in events
        t.hang = False
        assert dev.open().is_open and dev.status() is not None
    finally:
        dev.close()
