"""DAQManager.release_blanker (the main window's Release Beam Blanker) and the diagnostic reads."""
import threading

import numpy as np
import pytest

from easyebl.core import OutputChunk
from easyebl.hal import DAQConfig, DAQManager, DeviceBusyError, LeaseHeldError, ResourceConflictError, SimulatedBackend


@pytest.fixture
def mgr():
    cfg = DAQConfig(external_control_lines={"PFI6": True, "PFI7": False}, aux_outputs={"aux0": "ao2", "aux1": None})
    m = DAQManager(SimulatedBackend(cfg)).open()
    events = []
    m.add_listener(lambda ev, d: events.append(d["released"]) if ev == "blanker" else None)
    m.events = events
    yield m
    m.close()


def _chunks(n=500):
    yield OutputChunk(np.zeros(n), np.zeros(n), np.zeros(n, bool))


def test_release_unblanks_and_hands_the_scan_to_the_sem(mgr):
    mgr.backend.set_external_control(True)  # external scan left on, nobody holds the switch
    mgr._external = True
    mgr.release_blanker()
    be = mgr.backend
    assert mgr.blanker_released and mgr.events == [True]
    assert mgr.beam_state.blank is False and be.static_xyb[2] is False
    assert mgr.external_control is False and be.external_wires == {"PFI6": False, "PFI7": True}


@pytest.mark.parametrize("use", ["park", "stream", "external", "blank"])
def test_any_beam_use_engages_the_blanker_again(mgr, use):
    h = mgr.get_handle("user")
    mgr.release_blanker()
    if use == "park":
        h.park()
    elif use == "stream":
        h.run_stream(100e3, _chunks())
    elif use == "external":
        h.set_external_control(True)
    else:
        h.set_blank(True)
    assert not mgr.blanker_released and mgr.events == [True, False]
    assert mgr.beam_state.blank is True


def test_release_is_refused_while_the_beam_is_in_use(mgr):
    other = mgr.get_handle("eds")
    other.set_external_control(True)
    with pytest.raises(ResourceConflictError):
        mgr.release_blanker()
    other.set_external_control(False)
    other.release()
    with other.exclusive("map"):
        with pytest.raises(LeaseHeldError):
            mgr.release_blanker()
    started, stop = threading.Event(), threading.Event()

    def slow():
        started.set()
        while not stop.is_set():
            yield OutputChunk(np.zeros(100), np.zeros(100), np.zeros(100, bool))

    t = threading.Thread(target=lambda: other.run_stream(100e3, slow()))
    t.start()
    try:
        started.wait(2)
        with pytest.raises(DeviceBusyError):
            mgr.release_blanker()
    finally:
        stop.set()
        t.join(5)
    assert not mgr.blanker_released and mgr.events == []
    mgr.release_blanker()
    assert mgr.blanker_released


def test_diagnostic_reads(mgr):
    h = mgr.get_handle("debug")
    h.park(1.5, -2.0, blank=True)
    h.set_aux_output("aux0", 3.0)
    rb = h.read_ao_readback(["ao0", "ao1", "ao2", "ao3"])
    assert rb["ao0"] == pytest.approx(1.5, abs=0.01) and rb["ao1"] == pytest.approx(-2.0, abs=0.01)
    assert rb["ao2"] == pytest.approx(3.0, abs=0.01) and rb["ao3"] == pytest.approx(0.0, abs=0.01)
    data = h.read_ai_physical([f"ai{i}" for i in range(32)], samples=100)
    assert data.shape == (32, 100) and np.all(np.abs(data[1:]) < 0.1)  # open inputs ≈ 0 V


def test_ai_only_stream_for_the_oscilloscope(mgr):
    from easyebl.app.scope import amplitude_spectrum

    h = mgr.get_handle("scope")
    mgr.release_blanker()
    blocks = []

    def on_block(v):
        blocks.append(v.copy())
        assert mgr.active_owner == "scope" and mgr.beam_state.blank  # held, the beam blanked
        if len(blocks) == 5:
            h.abort()

    n = h.run_ai_stream("ai7", 10e3, 2000, on_block)
    assert n == 10_000 and [b.size for b in blocks] == [2000] * 5
    assert mgr.active_owner is None and not mgr.blanker_released and mgr.events == [True, False]
    f, a = amplitude_spectrum(np.concatenate(blocks), 10e3)
    assert f[int(np.argmax(a[1:])) + 1] == pytest.approx(50.0, abs=1.5)  # the simulated mains hum
    assert a.max() == pytest.approx(0.005 / np.sqrt(2), rel=0.1)  # 5 mV peak → 3.5 mV RMS
    with pytest.raises(ValueError):
        h.run_ai_stream("ai7", 1e9, 100, on_block)


def test_ai_tap_watches_a_running_stream(mgr):
    h = mgr.get_handle("sem")
    seen, own = [], []
    k = mgr.add_ai_tap("video", lambda v, rate: seen.append((v.copy(), rate)))
    with pytest.raises(ValueError):
        mgr.add_ai_tap("nope", print)
    chunks = (OutputChunk(np.full(1000, 1.0), np.zeros(1000), np.zeros(1000, bool)) for _ in range(3))
    h.run_stream(100e3, chunks, ai_channels=["video"], on_ai=lambda b: own.append(b[0].copy()))
    assert seen and {r for _, r in seen} == {100e3}
    assert np.array_equal(np.concatenate([v for v, _ in seen]), np.concatenate(own))  # the scan's own samples
    mgr.remove_ai_tap(k)
    seen.clear()
    h.run_stream(100e3, _chunks(), ai_channels=["video"], on_ai=lambda b: None)
    assert not seen
