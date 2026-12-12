"""The beam delay measurement (easyebl.litho.beamdelay) on the simulated SEM."""
import threading

import numpy as np
import pytest

from easyebl.hal import SimParams
from easyebl.hal.simulated import FunctionSample
from easyebl.litho.beamdelay import (BeamDelayAborted, BeamDelayConfig, BeamDelayError, fit_axis, measure_beam_delay,
                                     pair_lag, step_delay)

RATE = 500e3


def grid(x, y, deg=2.0):
    """A 1 µm lattice of bright squares, turned a little against the scan."""
    t = np.radians(deg)
    u, v = x * np.cos(t) + y * np.sin(t), -x * np.sin(t) + y * np.cos(t)
    return 0.3 + 0.5 * ((np.abs(u - np.round(u)) < 0.25) & (np.abs(v - np.round(v)) < 0.25))


def lagged(tau):
    """A first-order lag's delay on a ramp, as the simulator's discrete filter makes it (µs)."""
    a = 1 - np.exp(-1 / RATE / tau)
    return (1 - a) / a / RATE * 1e6


def measure(make_manager, calibration, sample=grid, config=None, **p):
    m = make_manager(SimParams(**p), FunctionSample(sample))
    h = m.get_handle("litho")
    return measure_beam_delay(h, calibration, config or BeamDelayConfig(lines=40), rate=RATE), m


@pytest.mark.parametrize("tau, video", [(4e-6, 1e-6), (10e-6, 4e-6), (25e-6, 0.0)])
def test_the_beam_delay_without_the_detectors(make_manager, calibration, tau, video):
    r, m = measure(make_manager, calibration, lag_tau_s=tau, video_delay_s=video, noise_sigma=0.3)
    assert r.x_us == pytest.approx(lagged(tau), abs=0.3) and r.y_us == pytest.approx(lagged(tau), abs=0.3)
    assert r.detector_us == pytest.approx(round(video * RATE) * 2 + 2, abs=0.2)  # with the converter's sample
    assert not r.warnings and abs(r.x.offset_um) < 0.01
    assert m.beam_state.blank and not m.is_busy


def test_a_slow_detector_and_a_late_blanker(make_manager, calibration):
    r, _ = measure(make_manager, calibration, lag_tau_s=8e-6, video_delay_s=2e-6, video_tau_s=3e-6)
    assert r.delay_us == pytest.approx(lagged(8e-6), abs=0.2)
    r, _ = measure(make_manager, calibration, lag_tau_s=8e-6, blank_delay_s=4e-6)
    assert r.delay_us == pytest.approx(lagged(8e-6) - 4, abs=0.4)  # relative to the blanker


def test_a_single_edge_will_do(make_manager, calibration):
    r, _ = measure(make_manager, calibration, sample=lambda x, y: 0.3 + 0.4 * (x + y > 0), lag_tau_s=8e-6)
    assert r.delay_us == pytest.approx(lagged(8e-6), abs=0.4)


def test_refused_without_a_pattern_or_a_signal(make_manager, calibration):
    with pytest.raises(BeamDelayError, match="no pattern"):
        measure(make_manager, calibration, sample=lambda x, y: 0.5 + 0 * x)
    with pytest.raises(BeamDelayError, match="does not follow the blanker"):
        measure(make_manager, calibration, sample=lambda x, y: 0 * x)


def test_abort(make_manager, calibration):
    m = make_manager(SimParams(), FunctionSample(grid))
    h, stop, seen = m.get_handle("litho"), threading.Event(), []

    def progress(f, text):
        seen.append(text)
        if text.startswith("X"):
            stop.set()
            h.abort()

    with pytest.raises(BeamDelayAborted):
        measure_beam_delay(h, calibration, BeamDelayConfig(lines=10), rate=RATE, progress=progress, abort=stop)
    assert not any(t.startswith("Y") for t in seen) and m.lease is None and m.beam_state.blank


def test_hysteresis_is_told_from_the_delay():
    v = np.array([0.004, 0.01, 0.02])
    a = fit_axis(v, 10 + 0.03 / (2 * v), [0.05] * 3, [1] * 3)  # 30 nm between the two directions
    assert a.delay_us == pytest.approx(10) and a.offset_um == pytest.approx(0.03) and a.misfit_us < 1e-6


def test_pair_lag_is_exact_below_a_sample():
    n, margin, s = 2600, 300, 0.01
    x = (np.arange(n) - n / 2) * s
    img = lambda q, y: np.cos(2 * np.pi * q + y) + 0.5 * np.cos(4 * np.pi * q + 2 * y)  # noqa: E731
    f = np.array([img(x - 12.34 * s, y) for y in range(8)])
    b = np.array([img(x[::-1] + 12.34 * s, y) for y in range(8)])
    lag, err, coh = pair_lag(f, b, s, margin)
    assert lag == pytest.approx(12.34, abs=0.01) and err < 0.01 and coh > 0.99


def test_step_delay():
    k = np.arange(100)
    on = 1 - np.exp(-k / 5.0)
    v = np.broadcast_to(np.r_[on, 1 - on], (4, 3, 200))
    d, err, s = step_delay(-2 * v + 1, 100)  # an inverted signal too
    assert d == pytest.approx(1 / (1 - np.exp(-1 / 5.0)), rel=1e-3) and err < 1e-6 and s[-1] == pytest.approx(1)
