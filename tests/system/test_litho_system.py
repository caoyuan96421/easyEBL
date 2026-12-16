"""Vector-scan lithography end-to-end: compile → stream → simulated dose map."""
import threading

import numpy as np
import pytest
from scipy import ndimage

from easyebl.core import AffineTransform
from easyebl.hal import SimParams
from easyebl.litho import (
    Dot,
    ExposureParameters,
    LithoWriter,
    Pattern,
    Polygon,
    Polyline,
    VectorScanSettings,
    rectangle,
    regular_polygon,
)

pytestmark = pytest.mark.system

I = 0.25e-9  # 300 µC/cm² at 50 nm -> 30 µs = exactly 15 samples at 500 kS/s
PARAMS = ExposureParameters(beam_current_a=I, area_dose_uC_cm2=300, area_step_um=0.05,
                            line_dose_pC_cm=2000, line_step_um=0.02, dot_dose_fC=20)


def setup(make_manager, calibration, **sim):
    kw = dict(beam_current_a=I, lag_tau_s=4e-6, dose_pixel_um=0.1, noise_sigma=0)
    kw.update(sim)
    p = SimParams(**kw)
    m = make_manager(p)
    w = LithoWriter(m.get_handle("litho"), calibration, VectorScanSettings(rate=500e3))
    return m, w


def masks(sim, poly, grow=3):
    xs, ys = sim.dose.coords()
    X, Y = np.meshgrid(xs, ys)
    inside = poly.contains(np.column_stack([X.ravel(), Y.ravel()])).reshape(X.shape)
    core = ndimage.binary_erosion(inside, iterations=grow)
    outside = ~ndimage.binary_dilation(inside, iterations=grow)
    return core, outside


@pytest.mark.parametrize(
    "poly",
    [
        Polygon([[-5, -5], [5, -5], [5, 2], [0, 5], [-5, 5]]),
        regular_polygon(10, -10, 4, 48),
        Polygon([[-20, 10], [-5, 10], [-5, 12], [-18, 12], [-18, 20], [-20, 20]]),  # concave L
    ],
)
def test_polygon_dose_uniform_and_contained(make_manager, calibration, poly):
    m, w = setup(make_manager, calibration)
    rep = w.write_polygon(poly, PARAMS)
    assert not rep.aborted and rep.samples_written == rep.stats.total_samples
    sim = m.backend
    dose = sim.dose.dose_uC_cm2()
    core, outside = masks(sim, poly)
    assert np.median(dose[core]) == pytest.approx(300, rel=0.02)
    assert np.std(dose[core]) / 300 < 0.05
    assert dose[outside].max() == 0  # blanker hides every jump
    # total charge = exposed points × charge per point (quantised dwell)
    n = rep.stats.exposure_samples
    assert sim.dose.total_charge() == pytest.approx(n / 500e3 * I, rel=1e-9)
    assert sim.dose.total_charge() == pytest.approx(poly.area * 300 * 1e-14, rel=0.03)


def test_dose_factors_scale_dose(make_manager, calibration):
    m, w = setup(make_manager, calibration)
    a = rectangle(-10, -2, -4, 2, dose_factor=1.0)
    b = rectangle(4, -2, 10, 2, dose_factor=1.6)
    w.expose(Pattern([a, b]), PARAMS)
    d = m.backend.dose.dose_uC_cm2()
    ca, _ = masks(m.backend, a)
    cb, _ = masks(m.backend, b)
    assert np.median(d[cb]) / np.median(d[ca]) == pytest.approx(1.6, rel=0.03)


@pytest.mark.parametrize("mode", ["diffuse", "round"])
def test_coarse_dwell_quantisation(make_manager, calibration, mode):
    """1 nA / 50 nm / 300 µC/cm² is 3.75 samples per point: the dwell is rounded to 4 samples and the
    point step scaled (50 → 51.6 nm) so the dose stays exact – every point the same dwell (no pattern
    of 3s and 4s that could alias with the rows), in either quantization mode."""
    m, w = setup(make_manager, calibration, beam_current_a=1e-9)
    w.settings = VectorScanSettings(rate=500e3, quantization=mode, min_samples_per_point=1)  # (default floor: 5)
    sq = rectangle(-5, -5, 5, 5)
    params = ExposureParameters(beam_current_a=1e-9, area_dose_uC_cm2=300, area_step_um=0.05)
    rep = w.write_polygon(sq, params)
    job = w.compile(Pattern([sq]), params)
    assert all(np.all(ns == 4) for ns in job.samples)  # one constant dwell
    assert rep.stats.dose_error_max == pytest.approx(0.0, abs=1e-9)
    step = np.diff(np.unique(np.round(np.vstack([r.points_um for r in job.runs])[:, 0], 6)))
    assert step.mean() == pytest.approx(0.05 * np.sqrt(4 / 3.75), rel=1e-6)
    total = m.backend.dose.total_charge() / (sq.area * 1e-14)  # mean dose, µC/cm²
    assert total == pytest.approx(300, rel=0.01)  # (the edges: a whole number of rows / columns)
    core, _ = masks(m.backend, sq)
    # (the simulator's 0.1 µm dose pixels hold 3 or 4 points of a 51.6 nm grid: compare their mean)
    assert np.mean(m.backend.dose.dose_uC_cm2()[core]) == pytest.approx(300, rel=0.02)


def test_lines_and_dots_charge(make_manager, calibration):
    m, w = setup(make_manager, calibration)
    pat = Pattern([Polyline([[-20, 0], [20, 0]], 1.0), Polyline([[-20, 5], [0, 15]], 0.5),
                   Dot(10, 10, 2.0), Dot(-10, -10)])
    rep = w.expose(pat, PARAMS)
    L1, L2 = 40.0, float(np.hypot(20, 10))
    expect = (L1 + 0.5 * L2) * 2000 * 1e-16 + (2 + 1) * 20e-15
    assert m.backend.dose.total_charge() == pytest.approx(expect, rel=0.01)
    assert rep.stats.n_runs == 4
    # dot charge lands where it should
    dm = m.backend.dose
    col = int((10 + dm.n * dm.pixel_um / 2) / dm.pixel_um)
    row = int((dm.n * dm.pixel_um / 2 - 10) / dm.pixel_um)
    assert dm.charge_c[row, col] == pytest.approx(40e-15, rel=0.01)


def test_alignment_transform_moves_exposure(make_manager, calibration):
    m, w = setup(make_manager, calibration, lag_tau_s=0.0)
    sq = rectangle(-3, -3, 3, 3)
    t = AffineTransform.translation(2.0, -1.0)
    w.expose(Pattern([sq]), PARAMS, transform=t)
    core, outside = masks(m.backend, sq.transformed(t))
    d = m.backend.dose.dose_uC_cm2()
    assert np.median(d[core]) == pytest.approx(300, rel=0.02) and d[outside].max() == 0


def test_true_field_distortion_is_corrected_by_calibration(make_manager, calibration):
    distortion = AffineTransform.from_params(0.7, -0.4, 0.003, 1.004, 1.004)
    m, w = setup(make_manager, calibration, distortion=distortion, lag_tau_s=0.0)
    w.calibration = calibration.with_correction(distortion.inverse())
    sq = rectangle(5, 5, 15, 12)
    w.write_polygon(sq, PARAMS)
    core, outside = masks(m.backend, sq)
    d = m.backend.dose.dose_uC_cm2()
    assert np.median(d[core]) == pytest.approx(300, rel=0.03) and d[outside].max() == 0


def test_blanker_delay_compensation(make_manager, calibration):
    """A late blanker leaves dose trails along every jump unless the XY stream is delayed to match."""
    dots = Pattern([Dot(-20 + 4 * i + 0.05, 0.05) for i in range(11)])  # dose-pixel centres
    m, w = setup(make_manager, calibration, blank_delay_s=6e-6, lag_tau_s=4e-6)
    base = dict(rate=500e3, blank_lead_s=0.0, settle_base_s=60e-6, settle_per_um_s=0.0)
    w.settings = VectorScanSettings(**base)
    w.expose(dots, PARAMS)
    smeared = m.backend.dose.charge_c.copy()
    m.backend.dose.reset()
    w.settings = VectorScanSettings(**base, beam_delay_s=-6e-6)
    w.expose(dots, PARAMS)
    fixed = m.backend.dose.charge_c
    hot = lambda q: np.count_nonzero(q > 1e-3 * q.max())  # noqa: E731
    assert hot(fixed) == 11  # every dot lands in one dose pixel
    assert hot(smeared) >= 11 + 2 * 10  # ≥2 trail pixels on each of the 10 jumps
    assert fixed.sum() == pytest.approx(smeared.sum(), rel=1e-9)  # same total charge, misplaced


def test_the_calibrated_beam_delay_puts_the_line_ends_right(make_manager, calibration):
    """The deflection later than the blanker: lines start too heavy and end short; with the measured delay they
    do not."""
    from easyebl.hal.simulated import FunctionSample
    from easyebl.litho.beamdelay import BeamDelayConfig, beam_delay_us, measure_beam_delay

    m, w = setup(make_manager, calibration, lag_tau_s=10e-6)
    m.backend.sample = FunctionSample(lambda x, y: 0.3 + 0.4 * (np.cos(2 * np.pi * x) * np.cos(2 * np.pi * y) > 0))
    cal = measure_beam_delay(w.handle, calibration, BeamDelayConfig(lines=40), rate=500e3).summary()
    sq = rectangle(-5, -5, 5, 5)
    params = ExposureParameters(beam_current_a=100e-12, area_dose_uC_cm2=10, area_step_um=0.1)  # 10 µs a point
    ends = {}
    for d in (0.0, beam_delay_us(cal)):
        m.backend.dose.reset()
        w.settings = VectorScanSettings(rate=500e3, beam_delay_s=d * 1e-6, settle_base_s=60e-6)
        w.write_polygon(sq, params)
        q = m.backend.dose.dose_uC_cm2()
        x, y = m.backend.dose.coords()
        row = q[np.abs(y) < 4].mean(axis=0) * 100e-12 / I  # (the simulated current is I)
        ends[d] = row[np.argmin(np.abs(x + 4.95))], row[np.argmin(np.abs(x - 4.95))], float((row * x).sum() / row.sum())
    (first0, last0, c0), (first, last, c) = ends.values()
    assert first0 > 14 and last0 == 0 and c0 < -0.08  # the last point of each line lost, the first overdosed
    assert first == pytest.approx(10, abs=2.1) and last == pytest.approx(10, abs=2.1) and abs(c) < 0.03  # (± a sample)


def test_abort_mid_exposure(make_manager, calibration):
    m, w = setup(make_manager, calibration, realtime=True)
    big = rectangle(-20, -20, 20, 20)
    seen = []

    def progress(f):
        seen.append(f)
        if len(seen) == 3:
            threading.Thread(target=w.handle.abort).start()

    w.settings = VectorScanSettings(rate=500e3, chunk_samples=20_000)
    rep = w.write_polygon(big, PARAMS, progress=progress)
    assert rep.aborted and rep.samples_written < rep.stats.total_samples
    assert m.beam_state.blank and not m.is_busy


def test_the_writer_streams_with_a_long_buffer_from_a_high_priority_thread(make_manager, calibration):
    """Lithography: the output buffer is the DAQ's litho_buffer_s (host stalls ridden out); while it streams
    the feeding thread runs at high priority with a short GIL switch interval – both restored after."""
    import sys

    from easyebl.hal.priority import thread_priority
    from easyebl.litho.runner import stream_summary

    m, w = setup(make_manager, calibration)
    seen = {}
    gil0 = sys.getswitchinterval()

    def progress(f):
        seen.setdefault("gil", sys.getswitchinterval())
        seen.setdefault("pri", thread_priority())

    rep = w.expose(Pattern([rectangle(-2, -2, 2, 2)]), PARAMS, progress=progress)
    assert rep.info["buffer_samples"] == int(m.config.litho_buffer_s * 500e3) and not rep.aborted
    assert seen["gil"] <= 0.001 and sys.getswitchinterval() == gil0
    if sys.platform == "win32":
        assert seen["pri"] == 2 and thread_priority() == 0
    assert stream_summary(rep.info, 500e3).startswith("stream: output buffer 10 s")
    assert stream_summary({"buffer_samples": 500_000, "out_fill_min": 250_000, "max_write_gap_s": 0.042,
                           "hard_stop": True}, 500e3) == (
        "stream: output buffer 1 s, least queued 0.5 s, longest host gap 42 ms, aborted: output stopped at once")
    assert stream_summary({}, 500e3) == ""


def test_out_of_field_pattern_rejected_before_streaming(make_manager, calibration):
    m, w = setup(make_manager, calibration)
    from easyebl.core import OutOfFieldError

    with pytest.raises(OutOfFieldError):
        w.write_polygon(rectangle(40, 40, 55, 45), PARAMS)
    assert m.backend.dose.total_charge() == 0


def test_the_writer_streams_with_the_sem_on_external_scan(make_manager, calibration):
    """Every exposure (the Vector / GDS tools as the litho schedule) claims the SEM's external scan for
    the stream and gives it back afterwards, also when the stream fails."""
    m, w = setup(make_manager, calibration)
    h = w.handle
    assert h.has_external_control and h.external_control is not True
    seen = []
    real = h.run_stream

    def stream(*a, **kw):
        seen.append((h.external_control, "external_control" in h.claimed))
        return real(*a, **kw)

    h.run_stream = stream
    rep = w.write_polygon(rectangle(-2, -2, 2, 2), PARAMS)
    assert not rep.aborted and seen == [(True, True)]
    assert h.external_control is not True and "external_control" not in h.claimed

    def broken(*a, **kw):
        raise RuntimeError("stream failed")

    h.run_stream = broken
    with pytest.raises(RuntimeError, match="stream failed"):
        w.write_polygon(rectangle(-2, -2, 2, 2), PARAMS)
    assert h.external_control is not True and "external_control" not in h.claimed
    # the SEM on external scan already (another handle holds the switch): streamed, the switch left alone
    other = m.get_handle("imaging")
    other.set_external_control(True)
    seen.clear()
    h.run_stream = stream
    w.write_polygon(rectangle(-2, -2, 2, 2), PARAMS)
    assert seen == [(True, False)] and h.external_control is True and "external_control" in other.claimed


def test_an_exposure_that_ran_dry_is_resumed(make_manager, calibration):
    """Stopped twice part way and resumed: the pattern's samples are each written once."""
    from easyebl.hal import StreamMonitor, StreamUnderflowError

    m, w = setup(make_manager, calibration)
    job = w.compile(Pattern([rectangle(-2, -2, 2, 2)]), PARAMS)
    n = job.stats.total_samples
    m.backend.record = True
    m.backend.recorded.clear()
    m.backend.underflow_at = n // 3
    with pytest.raises(StreamUnderflowError) as e:
        w.expose_job(job)
    p = e.value.resume_point
    assert p.start == n // 3 and p.uncertain == 0 and "stopped after" in p.describe()
    m.backend.underflow_at = n // 3
    with pytest.raises(StreamUnderflowError) as e:
        p.writer.expose_job(p.job, start=p.start)
    q = e.value.resume_point
    assert q.start == p.start + n // 3 - sum(job.resume_lead(p.start))
    mon = StreamMonitor()
    rep = q.writer.expose_job(q.job, start=q.start, monitor=mon)
    assert rep.samples_written == n and not rep.aborted and mon.job_done == n and mon.job_queued
    lit = np.concatenate([np.column_stack([c.x, c.y])[~np.asarray(c.blank, bool)] for c in m.backend.recorded])
    whole = job.preview_arrays(10**8)
    on = ~np.asarray(whole.blank, bool)
    np.testing.assert_array_equal(lit, np.column_stack([whole.x, whole.y])[on])
