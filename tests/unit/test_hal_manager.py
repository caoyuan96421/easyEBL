import threading
import time

import numpy as np
import pytest

from easyebl.core import OutputChunk
from easyebl.hal import (
    DAQConfig,
    DeviceBusyError,
    HALError,
    ResourceConflictError,
    VoltageRangeError,
    create_backend,
)


def chunks(n_chunks=3, n=1000, v=1.0, markers=None):
    for _ in range(n_chunks):
        yield OutputChunk(np.full(n, v), np.zeros(n), np.zeros(n, bool), dict(markers or {}))


def slow_chunks(started: threading.Event, release: threading.Event, n=100):
    started.set()
    for _ in range(10_000):
        if release.is_set():
            return
        time.sleep(0.001)
        yield OutputChunk(np.zeros(n), np.zeros(n), np.zeros(n, bool))


def run_in_thread(fn):
    out = {}

    def target():
        try:
            out["result"] = fn()
        except Exception as e:  # noqa: BLE001
            out["error"] = e

    t = threading.Thread(target=target)
    t.start()
    return t, out


class TestConfig:
    def test_validate(self):
        DAQConfig().validate()
        with pytest.raises(ValueError):
            DAQConfig(timed_lines={"sync": "port1/line0"}).validate()  # wrong port
        with pytest.raises(ValueError):
            DAQConfig(timed_lines={"sync": "port0/line0"}).validate()  # collides with blank
        with pytest.raises(ValueError):
            DAQConfig(park_x_v=20).validate()
        with pytest.raises(ValueError, match="hardware-timed port"):
            DAQConfig(static_lines={"relay": "port0/line5"}).validate()

    def test_json_roundtrip(self):
        c = DAQConfig(device="Dev3", timed_lines={"sync": "port0/line2"})
        assert DAQConfig.from_json(c.to_json()) == c

    def test_factory(self):
        assert create_backend("sim").capabilities().simulated
        with pytest.raises(ValueError):
            create_backend("nope")


class TestHandles:
    def test_stream_and_safe_state(self, manager):
        h = manager.get_handle("a")
        r = h.run_stream(100e3, chunks(), ai_channels=["video"])
        assert r.samples_written == 3000 and r.ai.shape == (1, 3000) and not r.aborted
        st = manager.beam_state
        assert st.blank and st.x_v == manager.config.park_x_v
        assert not manager.is_busy and manager.active_owner is None

    def test_on_ai_consumer_receives_all_samples(self, manager):
        h = manager.get_handle("a")
        got = []
        r = h.run_stream(100e3, chunks(), ai_channels=["video"], on_ai=got.append)
        assert r.ai is None and sum(b.shape[1] for b in got) == 3000

    def test_busy_and_timeout(self, manager):
        a, b = manager.get_handle("a"), manager.get_handle("b")
        started, release = threading.Event(), threading.Event()
        t, out = run_in_thread(lambda: a.run_stream(100e3, slow_chunks(started, release)))
        assert started.wait(2)
        time.sleep(0.02)
        assert manager.active_owner == "a" and a.is_active
        with pytest.raises(DeviceBusyError):
            b.run_stream(100e3, chunks())
        with pytest.raises(DeviceBusyError):
            b.park(0, 0)
        with pytest.raises(DeviceBusyError):
            b.run_stream(100e3, chunks(), timeout=0.05)
        # waiting caller succeeds once the first stream ends
        t2, out2 = run_in_thread(lambda: b.run_stream(100e3, chunks(), timeout=5))
        time.sleep(0.05)
        release.set()
        t.join(5)
        t2.join(5)
        assert "error" not in out and "error" not in out2
        assert out2["result"].samples_written == 3000

    def test_abort_own_stream(self, manager):
        a = manager.get_handle("a")
        started, release = threading.Event(), threading.Event()
        t, out = run_in_thread(lambda: a.run_stream(100e3, slow_chunks(started, release)))
        assert started.wait(2)
        time.sleep(0.02)
        assert manager.get_handle("other").abort() is False
        assert a.abort() is True
        t.join(5)
        assert out["result"].aborted
        assert manager.beam_state.blank

    def test_abort_all(self, manager):
        a = manager.get_handle("a")
        started, release = threading.Event(), threading.Event()
        t, out = run_in_thread(lambda: a.run_stream(100e3, slow_chunks(started, release)))
        assert started.wait(2)
        time.sleep(0.02)
        manager.abort_all()
        t.join(5)
        assert out["result"].aborted

    def test_claims(self, manager):
        a, b = manager.get_handle("a"), manager.get_handle("b")
        with pytest.raises(ResourceConflictError):
            a.set_line("aux", True)  # not claimed
        a.claim("aux", "stage")
        assert a.claimed == {"aux", "stage"}
        with pytest.raises(ResourceConflictError):
            b.claim("stage")
        with pytest.raises(ResourceConflictError):
            b.set_line("aux", True)
        a.set_line("aux", True)
        assert manager.line_state == {"aux": True}
        assert manager.backend.static_lines["aux"] is True
        assert manager.beam_state.blank  # switching a line blanks first
        with pytest.raises(HALError):
            a.set_line("nonexistent", True)
        a.release("stage")
        b.claim("stage")
        a.close()
        assert "aux" not in manager.claims()
        with pytest.raises(HALError):
            a.park()

    def test_static_limits(self, manager):
        h = manager.get_handle("a")
        h.park(1.0, -2.0, blank=False)
        st = manager.beam_state
        assert (st.x_v, st.y_v, st.blank) == (1.0, -2.0, False)
        h.set_blank(True)
        assert manager.beam_state.blank and manager.beam_state.x_v == 1.0
        with pytest.raises(VoltageRangeError):
            h.park(10.5, 0)

    def test_stream_validation(self, manager):
        h = manager.get_handle("a")
        with pytest.raises(HALError):
            h.run_stream(5e6, chunks())
        with pytest.raises(HALError):
            h.run_stream(100e3, chunks(), ai_channels=["nope"])
        with pytest.raises(HALError):
            h.run_stream(600e3, chunks(), ai_channels=["video"])  # AI aggregate
        with pytest.raises(VoltageRangeError):
            h.run_stream(100e3, chunks(v=11.0))
        with pytest.raises(VoltageRangeError):
            h.run_stream(100e3, chunks(v=float("nan")))
        with pytest.raises(VoltageRangeError):
            h.park(float("nan"), 0)
        assert manager.beam_state.blank and not manager.is_busy
        with pytest.raises(HALError):
            h.run_stream(100e3, chunks(markers={"sync": np.zeros(1000, bool)}))

    def test_generator_exception_restores_safe_state(self, manager):
        h = manager.get_handle("a")

        def bad():
            yield OutputChunk(np.ones(10), np.ones(10), np.zeros(10, bool))
            raise RuntimeError("boom")

        with pytest.raises(RuntimeError):
            h.run_stream(100e3, bad())
        assert manager.beam_state.blank and not manager.is_busy
        h.run_stream(100e3, chunks())  # device usable again

    def test_reentrant_call_rejected(self, manager):
        h = manager.get_handle("a")

        def nested():
            yield OutputChunk(np.zeros(5), np.zeros(5), np.ones(5, bool))
            h.run_stream(100e3, chunks())

        with pytest.raises(DeviceBusyError):
            h.run_stream(100e3, nested())

    def test_listeners(self, manager):
        events = []
        manager.add_listener(lambda e, d: events.append(e))
        manager.add_listener(lambda e, d: 1 / 0)  # faulty listener must not break anything
        h = manager.get_handle("x")
        h.run_stream(100e3, chunks(1))
        h.claim("aux")
        assert {"handle_created", "stream_started", "stream_finished", "claim"} <= set(events)
        assert [x.owner for x in manager.handles()].count("x") == 1

    def test_markers_allowed_when_configured(self, make_manager):
        m = make_manager(config=DAQConfig(timed_lines={"sync": "port0/line1"}), record=True)
        h = m.get_handle("a")
        h.run_stream(100e3, chunks(1, markers={"sync": np.ones(1000, bool)}))
        assert m.backend.recorded[0].markers["sync"].all()


class TestExternalControl:
    """The HAL's SEM internal/external scan switch."""

    def mk(self, make_manager, lines=None, **kw):
        if lines is None:
            lines = {"port1/line0": True, "port2/line1": False}
        return make_manager(config=DAQConfig(external_control_lines=lines, **kw))

    def test_defaults_high_active_and_internal_after_open(self, make_manager):
        m = make_manager()
        assert DAQConfig().external_control_map() == {"port1/line0": True}
        assert DAQConfig.usb6363().external_control_map() == {"PFI6": True, "PFI7": True}
        assert m.has_external_control and m.external_control is False
        assert m.backend.external_wires == {"port1/line0": False}  # LOW = internal

    def test_wires_and_polarity(self, make_manager):
        m = self.mk(make_manager)
        h = m.get_handle("sem")
        h.set_external_control(True)
        assert m.backend.external_wires == {"port1/line0": True, "port2/line1": False}
        h.set_external_control(False)
        assert m.backend.external_wires == {"port1/line0": False, "port2/line1": True}
        lst = DAQConfig(external_control_lines=["port1/line0", "port1/line2"], external_control_active_high=False)
        lst.validate()
        assert lst.external_control_lines == {"port1/line0": False, "port1/line2": False}
        assert DAQConfig.from_json(lst.to_json()).external_control_map() == lst.external_control_lines

    def test_config_validation(self):
        with pytest.raises(ValueError, match="hardware-timed"):
            DAQConfig(external_control_lines={"port0/line3": True}).validate()
        with pytest.raises(ValueError, match="also configured"):
            DAQConfig(external_control_lines={"port1/line1": True}).validate()  # = default "aux"

    def test_exclusive_and_returned_on_close(self, make_manager):
        m = self.mk(make_manager)
        a, b = m.get_handle("a"), m.get_handle("b")
        a.set_external_control(True)
        assert m.claims()["external_control"] == "a"
        with pytest.raises(ResourceConflictError):
            b.set_external_control(True)
        with pytest.raises(ResourceConflictError):
            b.set_external_control(False)
        assert m.beam_state.blank  # switching blanks first
        a.close()
        assert m.external_control is False and "external_control" not in m.claims()
        b.set_external_control(True)
        b.release("external_control")
        assert m.external_control is False

    def test_refused_while_streaming(self, make_manager):
        m = self.mk(make_manager)
        a, b = m.get_handle("a"), m.get_handle("b")
        started, release = threading.Event(), threading.Event()
        t, out = run_in_thread(lambda: a.run_stream(100e3, slow_chunks(started, release)))
        assert started.wait(2)
        with pytest.raises(DeviceBusyError):
            b.set_external_control(True)
        release.set()
        t.join(5)
        assert m.external_control is False

    def test_manager_close_and_exit_hook_return_to_internal(self, make_manager):
        m = self.mk(make_manager)
        m.get_handle("a").set_external_control(True)
        m._atexit()  # what atexit runs if the program ends without close()
        assert m.backend.external_control is False and not m.backend.is_open
        # ... and the beam is left to the SEM (blanker released), as at a normal shutdown
        cfg = m.config
        assert m.backend.static_xyb == (cfg.park_x_v, cfg.park_y_v, False) and m.blanker_released

    def test_close_blanks_or_releases_the_blanker(self, make_manager):
        m = self.mk(make_manager)
        m.get_handle("a").set_external_control(True)
        m.close()  # e.g. a reconnect: the beam stays blanked
        cfg = m.config
        assert m.backend.static_xyb == (cfg.park_x_v, cfg.park_y_v, True) and not m.blanker_released
        assert m.backend.external_control is False
        m2 = self.mk(make_manager)
        m2.get_handle("a").set_external_control(True)
        events = []
        m2.add_listener(lambda kind, data: events.append((kind, data)))
        m2.close(release_blanker=True)  # shutting down: the SEM's scan, the beam on at the park position
        assert m2.backend.static_xyb == (cfg.park_x_v, cfg.park_y_v, False) and m2.blanker_released
        assert m2.backend.external_control is False and not m2.backend.is_open
        assert ("blanker", {"released": True}) in events

    def test_no_lines_configured(self, make_manager):
        m = make_manager(config=DAQConfig(external_control_lines={}))
        assert not m.has_external_control and m.external_control is None
        with pytest.raises(HALError):
            m.get_handle("a").set_external_control(True)


# ------------------------------------------------------------ connect / reopen (long-lived manager)
class TestConnectionLifecycle:
    @staticmethod
    def _mgr(**kw):
        from easyebl.hal import DAQManager, SimulatedBackend

        be = SimulatedBackend(DAQConfig())
        return DAQManager(be, reconnect_interval_s=0.01, **kw), be

    @staticmethod
    def _events(m):
        ev = []
        m.add_listener(lambda e, d: ev.append((e, dict(d))))
        return ev

    def test_busy_device_with_allow_missing_opens_not_connected(self):
        m, be = self._mgr(busy_retry_interval_s=0.3)
        be.held_by = "PID 4242"
        try:
            m.open(allow_missing=True)
            assert m.is_open and not m.connected and "PID 4242" in m.lost_reason
            time.sleep(0.15)
            assert be.open_count == 0  # not hammered: the slow retry interval has not passed
            be.held_by = None
            assert m.wait_connected(3) and m.lost_reason is None
        finally:
            m.close()

    def test_busy_device_without_allow_missing_still_raises(self):
        m, be = self._mgr()
        be.held_by = "someone"
        with pytest.raises(DeviceBusyError):
            m.open()
        assert not m.is_open

    def test_reconnect_skips_the_slow_retry_wait(self):
        m, be = self._mgr(busy_retry_interval_s=60.0)
        be.held_by = "someone"
        try:
            m.open(allow_missing=True)
            be.held_by = None
            assert m.reconnect(timeout=3) and m.connected
        finally:
            m.close()

    def test_reopen_connected_same_object_and_events(self):
        m, be = self._mgr()
        m.open()
        try:
            ev = self._events(m)
            h = m.get_handle("img")
            n = be.open_count
            assert m.reopen() is True and m.connected and be.open_count == n + 1
            names = [e for e, _ in ev]
            assert names == ["handle_created", "device_lost", "device_restored"]
            assert ev[1][1] == {"reason": "reopening", "reopen": True}
            assert m.beam_state.blank and m.external_control is False
            h.park(0.1, 0.2, True)  # the same handle keeps working
            assert m.reconnect(force=True) is True
        finally:
            m.close()

    def test_reopen_reapplies_external_control(self):
        m, be = self._mgr()
        m.open()
        try:
            h = m.get_handle("ext")
            h.set_external_control(True)
            assert m.reopen() and m.external_control is True and be.external_control is True
        finally:
            m.close()

    def test_reopen_absent_device_ends_not_connected_then_recovers(self):
        m, be = self._mgr()
        m.open()
        try:
            ev = self._events(m)
            be.unplug()
            assert m.reopen() is False
            assert not m.connected and m.lost_reason and m.reconnecting
            assert [e for e, _ in ev] == ["device_lost", "device_lost"]
            be.replug()
            assert m.wait_connected(3)
        finally:
            m.close()

    def test_reopen_when_not_connected_connects(self):
        m, be = self._mgr()
        be.unplug()
        m.open(allow_missing=True)
        try:
            m.auto_reconnect = False
            be.replug()
            assert m.reopen() is True and m.connected
        finally:
            m.close()

    def test_reopen_busy_device_is_slow_retried(self):
        m, be = self._mgr(busy_retry_interval_s=60.0)
        m.open()
        try:
            be.held_by = "other program"
            assert m.reopen() is False and "other program" in m.lost_reason
            be.held_by = None
            assert m.reopen() is True
        finally:
            m.close()

    def test_reopen_refused_while_streaming_or_leased(self):
        m, be = self._mgr()
        m.open()
        try:
            h = m.get_handle("expo")
            started, release = threading.Event(), threading.Event()
            t, out = run_in_thread(lambda: h.run_stream(100e3, slow_chunks(started, release)))
            assert started.wait(2)
            time.sleep(0.05)
            assert m.busy and "expo" in m.busy_reason
            with pytest.raises(DeviceBusyError):
                m.reopen()
            release.set()
            t.join(5)
            assert "error" not in out and not m.busy
            with h.exclusive("EDS map"):
                assert m.busy and "EDS map" in m.busy_reason
                with pytest.raises(HALError):
                    m.reopen()
            assert m.reopen() and m.connected
        finally:
            m.close()

    def test_reopen_requires_open(self):
        m, _be = self._mgr()
        with pytest.raises(HALError):
            m.reopen()
