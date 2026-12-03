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
