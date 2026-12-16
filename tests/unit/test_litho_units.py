import numpy as np
import pytest

from easyebl.core import AffineTransform, FieldCalibration, OutOfFieldError
from easyebl.litho import (
    Dot,
    DoseCalculator,
    ExposureParameters,
    ExposureRun,
    Pattern,
    Polygon,
    Polyline,
    VectorScanCompiler,
    VectorScanSettings,
    build_runs,
    line_points,
    order_elements,
    points_in_polygon,
    raster_fill,
    rectangle,
    regular_polygon,
)
from easyebl.core.waveform import concat_chunks
from easyebl.litho import dose as D

CAL = FieldCalibration(100.0, 10.0)


# ------------------------------------------------------------------------ dose
class TestDose:
    def test_reference_values(self):
        # 300 µC/cm², 20 nm step, 100 pA -> 12 µs
        assert D.area_dwell_s(300, 0.02, 100e-12) == pytest.approx(12e-6)
        # 1000 pC/cm, 10 nm step, 100 pA -> 10 µs
        assert D.line_dwell_s(1000, 0.01, 100e-12) == pytest.approx(10e-6)
        assert D.dot_dwell_s(10, 100e-12) == pytest.approx(100e-6)

    def test_inverses(self):
        dw = D.area_dwell_s(250, 0.05, 1e-9)
        assert D.area_dose_uC_cm2(dw, 0.05, 1e-9) == pytest.approx(250)
        dw = D.line_dwell_s(700, 0.02, 50e-12)
        assert D.line_dose_pC_cm(dw, 0.02, 50e-12) == pytest.approx(700)
        assert D.dot_dose_fC(D.dot_dwell_s(3, 2e-12), 2e-12) == pytest.approx(3)

    def test_helpers(self):
        assert D.step_from_points(100, 5000) == pytest.approx(0.02)
        assert D.dac_step_um(100, 16) == pytest.approx(100 / 65536)
        n, actual, err = D.quantize_dwell(12e-6, 400e3)
        assert n == 5 and actual == pytest.approx(12.5e-6) and err == pytest.approx(1 / 24)
        assert D.quantize_dwell(1e-9, 400e3)[0] == 1
        assert D.area_write_time_s(100, 300, 100e-12) == pytest.approx(3.0)
        I = D.max_current_for_dwell(300, 0.02, 5e-6)
        assert D.area_dwell_s(300, 0.02, I) == pytest.approx(5e-6)
        for bad in (0, -1, float("nan")):
            with pytest.raises(ValueError):
                D.area_dwell_s(bad, 0.02, 1e-10)
        with pytest.raises(ValueError):
            D.step_from_points(100, 0)

    def test_calculator_warnings(self):
        ok = DoseCalculator(rate_hz=500e3).report()
        assert ok.area_dwell_samples == 6 and not ok.warnings
        bad = DoseCalculator(current_pA=5000, points=2**20, rate_hz=400e3).report()
        text = " ".join(bad.warnings)
        assert "below the DAC resolution" in text and "minimum" in text
        assert set(bad.as_dict()) >= {"area_dwell_s", "warnings"}

    def test_calculator_write_times(self):
        # 300 µC/cm² = 3e-12 C/µm²; at 100 pA: 30 ms/µm², 3 s per 10×10 µm, 300 s per 100×100 µm field
        r = DoseCalculator(field_um=100, points=5000, current_pA=100, area_dose_uC_cm2=300, rate_hz=500e3).report()
        assert r.time_per_um2_s == pytest.approx(0.03)
        assert r.time_per_100um2_s == pytest.approx(3.0)
        assert r.time_full_field_s == pytest.approx(300.0)
        # brute force: points² × dwell
        assert r.points**2 * r.area_dwell_s == pytest.approx(r.time_full_field_s)
        assert r.time_full_field_quantised_s == pytest.approx(5000**2 * 6 / 500e3)


# -------------------------------------------------------------------- geometry
class TestGeometry:
    def test_polygon_basics(self):
        p = Polygon([[0, 0], [2, 0], [2, 1], [0, 1], [0, 0]])
        assert len(p.points) == 4 and p.area == pytest.approx(2) and p.bbox == (0, 0, 2, 1)
        np.testing.assert_array_equal(p.contains([[1, 0.5], [3, 0.5]]), [True, False])
        q = p.transformed(AffineTransform.translation(1, 1))
        assert q.bbox == (1, 1, 3, 2) and q.dose_factor == 1.0
        with pytest.raises(ValueError):
            Polygon([[0, 0], [1, 1]])
        with pytest.raises(ValueError):
            Polygon([[0, 0], [1, 0], [0, 1]], dose_factor=-1)

    def test_a_close_last_vertex_is_kept_far_from_the_origin(self):
        # GDS polygons do not repeat the first vertex: one only nm away from the last is a real vertex,
        # wherever the polygon is placed (a relative tolerance dropped it at ~5 mm)
        tri = Polygon([[10.8, 133.959], [11.69, 134.0], [10.801, 133.959]])
        sliver = Polygon([[0, 0], [3.5, 0], [3.5, 0.06], [0, 0.06]])
        far = AffineTransform.translation(-5330.25, 4835.35)
        assert len(tri.transformed(far).points) == 3 and len(sliver.transformed(far).points) == 4
        assert sliver.transformed(far).area == pytest.approx(0.21)

    def test_line_dot_pattern(self):
        l = Polyline([[0, 0], [3, 4], [3, 0]])
        assert l.length == pytest.approx(9)
        with pytest.raises(ValueError):
            Polyline([[0, 0]])
        d = Dot(1, 2, 2.0)
        assert d.transformed(AffineTransform.scaling(2)).x == 2
        pat = Pattern([rectangle(0, 0, 2, 2, dose_factor=1.5), l, d])
        s = pat.summary()
        assert (s["polygons"], s["lines"], s["dots"]) == (1, 1, 1)
        assert s["area_um2"] == pytest.approx(4) and s["dose_factor_range"] == (1.0, 2.0)
        c = pat.centered()
        b = c.bbox
        assert (b[0] + b[2]) / 2 == pytest.approx(0) and (b[1] + b[3]) / 2 == pytest.approx(0)
        assert Pattern().bbox is None
        assert len(Pattern.concat([pat, pat])) == 6

    def test_points_in_polygon_even_odd(self):
        sq = np.array([[0, 0], [4, 0], [4, 4], [0, 4.0]])
        assert points_in_polygon(np.array([[2, 2]]), sq)[0]
        assert regular_polygon(0, 0, 1, 64).area == pytest.approx(np.pi, rel=2e-3)


# ------------------------------------------------------------------------ fill
class TestFill:
    def test_rectangle_count_and_grid(self):
        r = rectangle(0, 0, 1.0, 0.5)
        f = raster_fill(r, 0.1)
        pts = f.all_points()
        assert f.n_points == 50 and len(f.runs) == 5
        np.testing.assert_allclose(np.sort(np.unique(pts[:, 0])), np.arange(10) * 0.1 + 0.05)
        assert np.all(r.contains(pts))

    def test_tiling_has_no_gaps_or_overlaps(self):
        a = raster_fill(rectangle(0, 0, 1.0, 1.0), 0.1).all_points()
        b = raster_fill(rectangle(1.0, 0, 2.0, 1.0), 0.1).all_points()
        both = np.vstack([a, b])
        assert len(np.unique(np.round(both, 9), axis=0)) == len(both) == 200

    def test_area_accuracy_on_arbitrary_shapes(self):
        for poly in (regular_polygon(0.013, -0.02, 3, 50), Polygon([[0, 0], [5, 0.3], [2, 4]])):
            f = raster_fill(poly, 0.02)
            assert f.n_points * 0.02**2 == pytest.approx(poly.area, rel=0.01)
            assert np.all(poly.contains(f.all_points()))

    def test_serpentine_and_direction(self):
        r = rectangle(0, 0, 0.5, 0.3)
        f = raster_fill(r, 0.1, serpentine=True)
        assert f.runs[0][0, 0] < f.runs[0][-1, 0] and f.runs[1][0, 0] > f.runs[1][-1, 0]
        fr = raster_fill(r, 0.1, reverse=True)
        assert all(run[0, 0] > run[-1, 0] for run in fr.runs)
        fy = raster_fill(r, 0.1, direction="y")
        assert len(fy.runs) == 5 and np.allclose(fy.runs[0][:, 0], fy.runs[0][0, 0])
        with pytest.raises(ValueError):
            raster_fill(r, 0)
        with pytest.raises(ValueError):
            raster_fill(r, 0.1, direction="z")

    def test_concave_and_hole(self):
        u = Polygon([[0, 0], [3, 0], [3, 3], [2, 3], [2, 1], [1, 1], [1, 3], [0, 3]])
        f = raster_fill(u, 0.1)
        top_row = [r for r in f.runs if r[0, 1] > 2]
        assert len(top_row) == 2 * 10  # two separate spans per row in the upper part
        from easyebl.litho.geometry import regular_polygon

        o = regular_polygon(0, 0, 6, 64).points
        i = regular_polygon(0, 0, 3, 64).points
        ring = Polygon(np.vstack([o, o[:1], i[:1], i[1:][::-1], i[:1]]))  # annulus as one keyhole polygon
        pts = raster_fill(ring, 0.1).all_points()
        r = np.hypot(*pts.T)
        assert r.min() > 2.9 and r.max() < 6.0
        assert len(pts) * 0.01 == pytest.approx(ring.area, rel=0.02)

    def test_line_points(self):
        lp = line_points(Polyline([[0, 0], [1, 0], [1, 0.5]]), 0.1)
        assert len(lp.points) == 15 and lp.spacing_um.sum() == pytest.approx(1.5)
        np.testing.assert_allclose(lp.points[0], [0.05, 0])
        lp2 = line_points(Polyline([[0, 0], [1, 0]]), 0.3)  # 1/0.3 -> 3 points of 1/3
        np.testing.assert_allclose(lp2.spacing_um, [1 / 3] * 3)
        with pytest.raises(ValueError):
            line_points(Polyline([[0, 0], [0, 0]]), 0.1)


    def test_all_polygons_at_once_match_one_by_one(self):
        from easyebl.litho.fill import raster_spans, span_points

        rng = np.random.default_rng(7)
        polys = [Polygon(rng.uniform(-2, 2, (int(rng.integers(3, 9)), 2)) + rng.uniform(-20, 20, 2))
                 for _ in range(60)] + [rectangle(0, 0, 1, 1), regular_polygon(1, 2, 1.3, 40)]
        steps = rng.choice([0.1, 0.07], len(polys))
        for kw in (dict(), dict(serpentine=True), dict(direction="y"), dict(direction="y", origin_um=(0.013, -0.2))):
            sp = raster_spans(polys, steps, **kw)
            got = span_points(sp, steps, kw.get("origin_um", (0.0, 0.0)), kw.get("direction", "x"))
            want = [raster_fill(p, s_, **kw).runs for p, s_ in zip(polys, steps)]
            want = np.vstack([r for runs in want for r in runs])
            np.testing.assert_array_equal(got, want)  # the same points, bit for bit, in the same order
            assert len(sp) == sum(len(raster_fill(p, s_, **kw).runs) for p, s_ in zip(polys, steps))


    def test_the_shots_in_a_window_are_the_compiled_points_there(self):
        from easyebl.litho.writer import build_table, shot_points

        pad = rectangle(-250, -250, 250, 250)  # 500 µm: 625 million points at 20 nm – only the window filled
        p = ExposureParameters(beam_current_a=1e-10, area_step_um=0.02, sample_rate=2e6, min_samples=2)
        line = Polyline([[-1, 0.05], [1, 0.05]])
        got = shot_points([pad, Dot(0.1, 0.1), line], p, (0.0, 0.0, 0.2, 0.2))
        s_ = p.area_point(1.0)[0]
        k = np.arange(-50, 50)
        grid = (k + 0.5) * s_
        grid = grid[(grid >= 0) & (grid <= 0.2)]  # the pad's grid points in the window, each way
        lp = line_points(line, p.line_point(1.0)[0]).points
        n_line = int(np.count_nonzero((lp[:, 0] >= 0) & (lp[:, 0] <= 0.2)))
        assert len(got) == len(grid) ** 2 + 1 + n_line
        assert set(np.round(grid, 9)) <= set(np.round(got[:, 0], 9))  # on the pad's grid
        rng = np.random.default_rng(3)
        els = [Polygon(rng.uniform(-2, 2, (5, 2)) + rng.uniform(-10, 10, 2), dose_factor=float(f))
               for f in rng.choice([0.0, 0.7, 1.3], 80)]
        tab = build_table(Pattern(els), p)
        every = VectorScanCompiler(None, VectorScanSettings(rate=2e6)).compile(tab, check=False).exposed_points()
        w = (-3.3, 1.1, 4.7, 6.2)
        want = every[(every[:, 0] >= w[0]) & (every[:, 0] <= w[2]) & (every[:, 1] >= w[1]) & (every[:, 1] <= w[3])]
        srt = (lambda a: a[np.lexsort((a[:, 1], a[:, 0]))])
        np.testing.assert_array_equal(srt(shot_points(els, p, w)), srt(want))


# -------------------------------------------------------------------- compiler
def compile_runs(runs, **kw):
    kw.setdefault("quantization", "round")
    kw.setdefault("min_samples_per_point", 1)  # the compiler's mechanics (the writer's floor is 5)
    s = VectorScanSettings(rate=100e3, settle_base_s=50e-6, settle_per_um_s=10e-6, settle_max_s=1e-3,
                           blank_lead_s=20e-6, park_um=(0, 0), park_samples=3, chunk_samples=37, **kw)
    return VectorScanCompiler(CAL, s).compile(runs)


class TestCompiler:
    def test_stream_structure(self):
        run1 = ExposureRun([[0, 0], [0.1, 0]], [30e-6, 50e-6])
        run2 = ExposureRun([[10, 0]], 20e-6)
        job = compile_runs([run1, run2])
        w = job.preview_arrays()
        st = job.stats
        assert len(w) == st.total_samples
        assert st.exposure_samples == 3 + 5 + 2 and st.n_jumps == 2 and st.n_runs == 2
        assert np.count_nonzero(~w.blank) == 10
        x = w.x / CAL.volts_per_um
        on = ~w.blank
        np.testing.assert_allclose(x[on], [0, 0, 0, 0.1, 0.1, 0.1, 0.1, 0.1, 10, 10], atol=1e-12)
        # jump to run2: lead (2 samples at 0.1) + settle 50 µs + 10 µs/µm * 9.9 µm = 149 µs -> 15 samples
        i_end1 = np.nonzero(on)[0][7]
        blanked = w.blank[i_end1 + 1 : i_end1 + 1 + 17]
        assert blanked.all() and np.all(x[i_end1 + 1 : i_end1 + 3] == pytest.approx(0.1))
        assert np.all(x[i_end1 + 3 : i_end1 + 18] == pytest.approx(10))
        assert w.blank[-3:].all() and x[-1] == 0  # parked

    def test_chunks_respect_size(self):
        job = compile_runs([ExposureRun(np.random.default_rng(0).uniform(-5, 5, (40, 2)), 30e-6)])
        sizes = [len(c) for c in job.chunks()]
        assert all(s == 37 for s in sizes[:-1]) and sum(sizes) == job.stats.total_samples

    def test_quantisation_stats(self):
        job = compile_runs([ExposureRun([[0, 0], [1, 1]], [25e-6, 1e-6])])
        st = job.stats
        assert st.clamped_points == 1 and st.dose_error_max == pytest.approx(9.0)
        assert st.requested_exposure_s == pytest.approx(26e-6)
        z = compile_runs([ExposureRun([[0, 0], [1, 1]], [0.0, 10e-6])])
        assert z.stats.zero_dose_points == 1 and z.stats.exposure_samples == 1

    def test_diffusion_of_one_dwell_runs_is_exact(self):
        from easyebl.litho.compiler import _diffuse

        rng = np.random.default_rng(2)
        n = rng.integers(1, 300, 400)
        off = np.r_[0, np.cumsum(n)]
        req = np.repeat(rng.choice([2.5, 3.3, 7.0000001], len(n)), n)  # one request per run
        want = np.concatenate([np.diff(np.rint(np.cumsum(req[a:b])), prepend=0.0) for a, b in zip(off[:-1], off[1:])])
        np.testing.assert_array_equal(_diffuse(req, off, np.ones(len(n), bool)), want)
        req2 = req * rng.uniform(0.9, 1.1, len(req))  # varying along the runs: padded side by side
        want2 = np.concatenate([np.diff(np.rint(np.cumsum(req2[a:b])), prepend=0.0) for a, b in zip(off[:-1], off[1:])])
        np.testing.assert_array_equal(_diffuse(req2, off), want2)

    def test_a_large_job_on_the_worker_processes_is_the_same(self, monkeypatch):
        from easyebl.litho import compiler as C
        from easyebl.litho.writer import LithoWriter

        rng = np.random.default_rng(5)
        els = [Polygon(rng.uniform(-1.5, 1.5, (5, 2)) + rng.uniform(-30, 30, 2), dose_factor=float(f))
               for f in rng.choice([0.5, 1.0, 1.7], 300)] + [Polyline([[0, 0], [3, 2], [4, -1]]), Dot(1, 1)]
        p = ExposureParameters(beam_current_a=1e-10, area_step_um=0.05, line_step_um=0.05, serpentine=True,
                               sample_rate=2e6, min_samples=2)
        t = AffineTransform(np.array([[1.001, 0.002, 0.3], [-0.001, 0.999, -0.2], [0, 0, 1]]))
        w = LithoWriter(None, CAL, VectorScanSettings(rate=2e6, max_unblanked_step_um=0.2, chunk_samples=4093))
        here = w.compile(Pattern(els), p, t)
        monkeypatch.setattr(C, "PARALLEL_POINTS", 1000)
        monkeypatch.setattr(C, "SUB_BLOCK_POINTS", 500)
        far = w.compile(Pattern(els), p, t)
        assert far._shared is not None and len(far._blocks) > 1  # compiled by the worker processes
        a, b = here.preview_arrays(10**8), far.preview_arrays(10**8)
        np.testing.assert_array_equal(a.blank, b.blank)
        np.testing.assert_array_equal(a.x, b.x)
        np.testing.assert_array_equal(a.y, b.y)
        assert here.stats.total_samples == far.stats.total_samples and here.stats.n_jumps == far.stats.n_jumps
        assert len(far.runs) == len(here.runs) and all(np.array_equal(x, y) for x, y in zip(far.samples, here.samples))

    def test_split_and_merge(self):
        run = ExposureRun([[0, 0], [0.1, 0], [5, 0], [5.1, 0]], 10e-6)
        assert compile_runs([run], max_unblanked_step_um=1.0).stats.n_jumps == 2
        a, b = ExposureRun([[0, 0]], 10e-6), ExposureRun([[0.05, 0]], 10e-6)
        assert compile_runs([a, b]).stats.n_jumps == 2
        assert compile_runs([a, b], merge_runs_within_um=0.1).stats.n_jumps == 1

    def test_blank_between_points(self):
        job = compile_runs([ExposureRun([[0, 0], [1, 0]], 20e-6)], blank_between_points=True, point_settle_s=30e-6)
        w = job.preview_arrays()
        on = np.nonzero(~w.blank)[0]
        assert len(on) == 4 and on[2] - on[1] == 4  # 3 blanked settle samples between points

    def test_a_slow_blanker_shifts_xy(self):
        runs = [ExposureRun([[0, 0]], 20e-6), ExposureRun([[5, 0]], 20e-6)]
        w0 = compile_runs(runs).preview_arrays()
        w2 = compile_runs(runs, beam_delay_s=-20e-6).preview_arrays()
        assert len(w2) == len(w0) + 2
        np.testing.assert_array_equal(w2.blank[: len(w0)], w0.blank)
        np.testing.assert_allclose(w2.x[2:], w0.x)  # XY delayed by 2 samples

    def test_beam_delay_shifts_the_blank_edges_by_whole_samples(self):
        runs = [ExposureRun([[0, 0]], 20e-6), ExposureRun([[5, 0]], 20e-6)]  # dots: no run-in
        w0 = compile_runs(runs).preview_arrays()
        job = compile_runs(runs, beam_delay_s=17e-6)  # 1.7 samples: 2
        w2 = job.preview_arrays()
        assert len(w2) == len(w0) + 2 == job.stats.total_samples
        np.testing.assert_array_equal(w2.blank[2:], w0.blank)
        assert w2.blank[:2].all()
        np.testing.assert_array_equal(w2.x[: len(w0)], w0.x)
        np.testing.assert_array_equal(compile_runs(runs, beam_delay_s=4e-6).preview_arrays().blank, w0.blank)  # none

    def test_the_hold_at_a_runs_end_is_as_long_as_the_delay(self):
        runs = [ExposureRun([[0, 0]], 20e-6), ExposureRun([[5, 0]], 20e-6)]
        job = compile_runs(runs, beam_delay_s=50e-6)  # 5 samples, the hold set to 2
        w = job.preview_arrays()
        assert len(w) == job.stats.total_samples
        on = np.flatnonzero(~w.blank)
        assert len(on) == 4
        assert w.x[on[1]] == pytest.approx(0.0) and w.x[on[1] + 1] > 0  # X leaves when the blanker has closed

    def test_lines_have_a_run_in_and_a_run_out(self):
        line = ExposureRun(np.column_stack([np.arange(8) * 0.1, np.zeros(8)]), 20e-6)  # 2 samples a point
        runs = [line, ExposureRun([[5, 0]], 20e-6)]
        w0 = compile_runs(runs).preview_arrays()
        job = compile_runs(runs, beam_delay_s=20e-6)  # 2 samples: 6 of run-in, 2 of run-out
        w = job.preview_arrays()
        assert len(w) == job.stats.total_samples == len(w0) + 2 + 1  # (the settle here 5 samples: now 6)
        short = compile_runs(runs, beam_delay_s=10e-6)  # a run-in of 3: out of the settle, no time added
        assert len(short.preview_arrays()) == short.stats.total_samples == len(w0) + 1
        x = w.x / CAL.volts_per_um
        i = np.flatnonzero(~w.blank)[0] - 2  # the first sample at the line's first point
        np.testing.assert_allclose(x[i - 6: i + 18], np.repeat(np.arange(-3, 9) * 0.1, 2), atol=1e-12)
        assert np.all(w.blank[i - 6: i + 2]) and not np.any(w.blank[i + 2: i + 18]) and w.blank[i + 18]
        dot = np.flatnonzero(~w.blank)[-2:]
        np.testing.assert_allclose(x[dot[0] - 2 - 5: dot[-1] + 1], 5)  # a dot: the beam stands still

    def test_a_long_run_in_waits_at_least_as_long(self):
        line = ExposureRun([[0, 0], [0.1, 0], [0.2, 0]], 30e-6)
        job = compile_runs([line], beam_delay_s=50e-6)  # run-in 15 samples, the settle 5
        w = job.preview_arrays()
        assert len(w) == job.stats.total_samples
        i = np.flatnonzero(~w.blank)[0] - 5
        np.testing.assert_allclose(w.x[i - 15: i] / CAL.volts_per_um, np.repeat(np.arange(-5, 0) * 0.1, 3), atol=1e-12)

    def test_no_run_in_when_the_points_are_blanked_between_or_the_blanker_is_the_slow_one(self):
        line = ExposureRun([[0, 0], [1, 0]], 20e-6)
        for kw in (dict(blank_between_points=True, point_settle_s=30e-6, beam_delay_s=20e-6), dict(beam_delay_s=-20e-6)):
            x = compile_runs([line], **kw).preview_arrays().x / CAL.volts_per_um
            assert x.min() == 0 and x.max() == pytest.approx(1)

    @pytest.mark.parametrize("angle", [0.0, 30.0, 90.0, 217.0])
    def test_the_stream_stays_in_the_dac_range(self, angle):
        half = CAL.field_size_um / 2
        c, s = np.cos(np.radians(angle)), np.sin(np.radians(angle))
        u = np.arange(-400, 401) * 0.5 * half / 100
        runs = []
        for off in np.linspace(-half, half, 41):  # lines across the whole field, edge to edge, both ways
            p = np.column_stack([c * u - s * off, s * u + c * off])
            p = p[np.all(np.abs(p) <= half, axis=1)]
            if len(p) > 1:
                runs += [ExposureRun(p, 20e-6), ExposureRun(p[::-1], 20e-6)]
        corner = np.array([[half, half], [half - 0.3, half - 0.3]]) * (1 + 5e-10)  # (within the check's rounding)
        runs += [ExposureRun(corner, 20e-6), ExposureRun(corner[::-1], 20e-6)]
        for d in (0.0, 20e-6, 200e-6):
            job = compile_runs(runs, beam_delay_s=d)
            w = job.preview_arrays()
            assert len(w) == job.stats.total_samples
            assert w.max_abs_voltage() <= CAL.v_full_scale
        near = ExposureRun([[-half + 0.25 + 0.1 * k, 0] for k in range(5)], 20e-6)  # room for 2 steps of 3
        w = compile_runs([near], beam_delay_s=20e-6).preview_arrays()
        assert w.x.min() / CAL.volts_per_um == pytest.approx(-half + 0.05)

    def test_error_diffusion(self):
        run = ExposureRun(np.zeros((8, 2)), np.full(8, 25e-6))  # 2.5 samples each
        r = compile_runs([run])
        d = compile_runs([run], quantization="diffuse")
        assert r.stats.exposure_samples == 16 and r.stats.dose_error_total == pytest.approx(-0.2)
        assert d.stats.exposure_samples == 20 and d.stats.dose_error_total == pytest.approx(0)
        assert set(d.samples[0]) <= {2, 3}
        with pytest.raises(ValueError):
            VectorScanSettings(quantization="dither")

    def test_diffusion_respects_min_samples(self):
        run = ExposureRun(np.zeros((1000, 2)), np.full(1000, 6e-6))  # 0.6 samples each at 100 kS/s
        job = compile_runs([run], quantization="diffuse")
        assert job.stats.exposure_samples == 1000 and np.all(job.samples[0] == 1)
        assert job.stats.clamped_points == 1000

    def test_out_of_field(self):
        with pytest.raises(OutOfFieldError):
            compile_runs([ExposureRun([[60, 0]], 10e-6)])
        VectorScanCompiler(CAL).compile([ExposureRun([[60, 0]], 10e-6)], check=False)

    def test_run_validation(self):
        with pytest.raises(ValueError):
            ExposureRun([[0, 0], [1, 1]], [1e-6])
        with pytest.raises(ValueError):
            ExposureRun([[0, 0]], -1e-6)
        with pytest.raises(ValueError):
            compile_runs([ExposureRun(np.zeros((3, 2)), 1e-5)]).preview_arrays(max_samples=1)


# ---------------------------------------------------------------------- writer
class TestBuildRuns:
    def test_dwell_per_kind(self):
        p = ExposureParameters(beam_current_a=100e-12, area_dose_uC_cm2=300, area_step_um=0.02,
                               line_dose_pC_cm=1000, line_step_um=0.01, dot_dose_fC=10)
        pat = Pattern([rectangle(0, 0, 0.1, 0.1, dose_factor=2.0), Polyline([[0, 0], [0.1, 0]], 0.5), Dot(0, 0, 3.0),
                       Dot(1, 1, 0.0)])
        runs = build_runs(pat, p)
        area = [r for r in runs if r.kind == "area"]
        assert sum(len(r) for r in area) == 25
        assert area[0].dwell_s[0] == pytest.approx(24e-6)
        line = [r for r in runs if r.kind == "line"][0]
        assert len(line) == 10 and line.dwell_s[0] == pytest.approx(5e-6)
        dots = [r for r in runs if r.kind == "dot"]
        assert len(dots) == 1 and dots[0].dwell_s[0] == pytest.approx(300e-6)  # zero-dose dot skipped

    def test_whole_samples_scale_the_step(self):
        """With a sample rate every dwell is a whole number of samples and the step is scaled so the
        dose stays exact: area step ∝ √dwell, line step ∝ dwell; a dot's dwell (dose) is rounded."""
        p = ExposureParameters(beam_current_a=100e-12, area_dose_uC_cm2=300, area_step_um=0.02,
                               line_dose_pC_cm=1000, line_step_um=0.01, dot_dose_fC=10, sample_rate=1e6)
        for f in (1.0, 1.3, 0.37):
            st, dw, n = p.area_point(f)
            assert dw == pytest.approx(n / 1e6) and n == round(p.area_dwell(f) * 1e6)
            assert dw * p.beam_current_a / (st * 1e-4) ** 2 * 1e6 == pytest.approx(300 * f)  # dose exact, µC/cm²
            lst, ldw, ln = p.line_point(f)
            assert ldw == pytest.approx(ln / 1e6)
            assert ldw * p.beam_current_a / (lst * 1e-4) * 1e12 == pytest.approx(1000 * f)  # pC/cm exact
        p.sample_rate = 0.3e6  # 12 µs · 0.3 MS/s = 3.6 samples → 4
        st, dw, n = p.area_point()
        assert n == 4 and st == pytest.approx(0.02 * np.sqrt(4 / 3.6))
        runs = build_runs(Pattern([rectangle(0, 0, 1, 1, dose_factor=1.3), Dot(0, 0, 1.0)]), p)
        area = np.concatenate([r.dwell_s for r in runs if r.kind == "area"])
        assert np.allclose(area * 0.3e6, 5)  # 12 µs × 1.3 × 0.3 MS/s = 4.68  # one constant whole-sample dwell
        assert [r for r in runs if r.kind == "dot"][0].dwell_s[0] == pytest.approx(30 / 0.3e6)  # 100 µs: 30 samples
        p.sample_rate, p.min_samples = 1e6, 1
        p.beam_current_a = 100e-9  # 0.012 samples: 1 sample, the step 9× the nominal
        assert p.area_point()[2] == 1 and p.step_ratios([1.0])[0] > 2

    def test_minimal_dwell(self):
        """No point shorter than 5 samples, at any rate: a shorter dwell widens the step instead."""
        from easyebl.litho import VectorScanSettings
        from easyebl.litho.schedule import written_point

        assert VectorScanSettings(rate=2e6).min_point_samples == 5
        assert VectorScanSettings(rate=0.5e6).min_point_samples == 5
        assert VectorScanSettings(rate=2e6, min_samples_per_point=1).min_point_samples == 1
        st, dw, n = written_point(300, 20, 1000, 2e6, VectorScanSettings(rate=2e6).min_point_samples)  # 1.2 µs
        assert n == 5 and dw == pytest.approx(2.5e-6) and st == pytest.approx(0.02 * np.sqrt(2.5 / 1.2))

    def test_step_problem(self):
        from easyebl.litho.schedule import step_problem, written_point

        st, dw, n = written_point(300, 20, 100, 1e6)
        assert n == 12 and st == pytest.approx(0.02)
        assert step_problem(300, 20, 100, 1e6, factors={1.0, 2.0}) is None
        w = step_problem(300, 20, 100e3, 1e6)  # 100 nA: 0.012 samples → 1, the step 183 nm
        assert w and "more than 2× off the nominal 20 nm" in w and "dose factor 1" in w

    def test_transform_applied_after_fill(self):
        p = ExposureParameters(area_step_um=0.1)
        t = AffineTransform.translation(0.033, 0)
        a = build_runs(Pattern([rectangle(0, 0, 1, 1)]), p)
        b = build_runs(Pattern([rectangle(0, 0, 1, 1)]), p, transform=t)
        np.testing.assert_allclose(np.vstack([r.points_um for r in b]), np.vstack([r.points_um for r in a]) + [0.033, 0])

    def test_ordering(self):
        from easyebl.litho.writer import ORDERS, entry_exit

        els = [Dot(10, 0), Polyline([[0, 0], [1, 0]]), Dot(1.2, 0), rectangle(5, 5, 6, 6)]
        assert [e.kind for e in order_elements(els, "kind")] == ["dot", "dot", "line", "area"]  # = "size"
        near = order_elements(els, "nearest")  # = "least_travel"
        assert near[0] is els[1] and near[1] is els[2]
        assert order_elements(els, "least_travel") == near and ExposureParameters().order == "serpentine"
        with pytest.raises(ValueError):
            order_elements(els, "random")

        def travel(o):
            ent, ext = entry_exit(o)
            return float(np.hypot(*(ent - np.vstack([[0.0, 0.0], ext[:-1]])).T).sum())

        rng = np.random.default_rng(3)
        many = [rectangle(x, y, x + w, y + w, dose_factor=d, layer=int(lay))
                for (x, y), w, d, lay in zip(rng.uniform(-50, 50, (300, 2)), rng.choice([0.5, 1.0, 2.0], 300),
                                             rng.choice([0.5, 1.0, 1.5], 300), rng.integers(1, 4, 300))]
        many += [Dot(*xy) for xy in rng.uniform(-50, 50, (20, 2))] + [Polyline([[0, 0], [3, 1]])]
        for m in ORDERS:  # every order: the same shapes
            o = order_elements(many, m)
            assert sorted(map(id, o)) == sorted(map(id, many)), m
        assert order_elements(many, "as_is") == many
        assert travel(order_elements(many, "least_travel")) < 0.2 * travel(many)
        assert travel(order_elements(many, "serpentine")) < 0.5 * travel(many)  # sparse: rows mostly empty
        # by size: dots, lines, then areas from small to large
        o = order_elements(many, "size")
        rank = [{"dot": 0, "line": 1, "area": 2}[e.kind] * 10 + round(e.area if e.kind == "area" else 0, 6) for e in o]
        assert rank == sorted(rank)
        df = [e.dose_factor for e in order_elements(many, "dose")]
        assert df == sorted(df)
        lay = [-1 if e.layer is None else e.layer for e in order_elements(many, "layer")]
        assert lay == sorted(lay)
        # by Y: rows from bottom to top (a row: the typical shape height), back and forth
        grid = [rectangle(x, y, x + 1, y + 1) for y in (0, 4, 2) for x in (0, 2, 4)]
        o = order_elements(grid, "y")
        assert [(e.points[:, 0].min(), e.points[:, 1].min()) for e in o] == [
            (0, 0), (2, 0), (4, 0), (4, 2), (2, 2), (0, 2), (0, 4), (2, 4), (4, 4)]


class TestRaster:
    """The frame buffer's numpy drawing (easyebl.litho.module.raster)."""

    def test_outline_fill_and_wide_pen(self):
        from easyebl.litho.module.raster import Polys, rasterize, rgba32, segments

        x = np.array([2, 10, 10, 2, 2, np.nan, 5, 5]), np.array([2, 2, 8, 8, 2, np.nan, -20, 1])
        img = rasterize([("lines", segments(*x), (255, 0, 0), 1.0)], 14, 12, (1, 0, 0, 1, 0, 0), parallel=False)
        on = img > 0
        assert on[2, 2:11].all() and on[8, 2:11].all() and on[2:9, 2].all() and on[2:9, 10].all()
        assert not on[3:8, 3:10].any()  # the inside empty
        assert on[0:2, 5].all()  # clipped at the top edge: the part inside drawn
        assert (img[on] == rgba32((255, 0, 0))).all()
        wide = rasterize([("lines", segments(*x), (255, 0, 0), 2.6)], 14, 12, (1, 0, 0, 1, 0, 0), parallel=False)
        assert (wide > 0).sum() > 2 * on.sum()  # 3 px wide
        sq = np.array([[2, 2], [10, 2], [10, 8], [2, 8]], float)
        f = rasterize([("fill", Polys(np.vstack([sq, sq + 1]), [4, 4]), (0, 0, 255, 200))], 14, 12,
                      (1, 0, 0, 1, 0, 0), parallel=False)
        assert (f > 0).sum() == 8 * 6 + 2 * 7 - 1  # the union of the two, each pixel once
        assert (f[f > 0] >> 24 == 200).all()

    def test_chunks_and_threads_draw_the_same(self, monkeypatch):
        import easyebl.litho.module.raster as R

        monkeypatch.setattr(R, "CHUNK", 500)
        rng = np.random.default_rng(1)
        c = rng.uniform(0, 100, (2000, 2))
        sq = np.array([[0, 0], [1.5, 0], [1.5, 1.5], [0, 1.5], [0, 0], [np.nan, np.nan]])
        pts = (c[:, None] + sq).reshape(-1, 2)
        fill = R.Polys((c[:, None] + sq[:4]).reshape(-1, 2), np.full(len(c), 4))
        layers = [("fill", fill, (0, 0, 255, 200)), ("lines", R.segments(pts[:, 0], pts[:, 1]), (255, 0, 0), 1.0)]
        assert len(layers[1][1].parts) > 4 and len(fill.parts) > 4
        for m in ((4, 0, 0, -4, 0, 400), (12, 0, 0, -12, -300, 900)):  # all of it; a part (chunks left out)
            a = R.rasterize(layers, 400, 400, m, parallel=True)
            one = [("fill", R.Polys(fill.pts, fill.nv), (0, 0, 255, 200)),
                   ("lines", R.Segs(layers[1][1].seg, layers[1][1].end), (255, 0, 0), 1.0)]
            monkeypatch.setattr(R, "CHUNK", 10 ** 9)
            b = R.rasterize(one, 400, 400, m, parallel=False)
            monkeypatch.setattr(R, "CHUNK", 500)
            assert (a == b).all() and (a > 0).sum() > 1000


class TestFieldColours:
    """Color by Field: a distinct palette, each field the colour furthest from its neighbours'."""

    @staticmethod
    def _rings(pts, c, lo, hi):
        from easyebl.litho.module.view import _FIELD_D

        d = np.linalg.norm(pts[:, None] - pts[None], axis=2)
        i, j = np.nonzero((d > lo) & (d < hi))
        return c[i] == c[j], _FIELD_D[c[i], c[j]]

    def test_the_palette_is_far_apart(self):
        from easyebl.litho.module.view import _FIELD_D, C_SELECTED, C_WARN, FIELD_COLORS, colour_distance

        k = len(FIELD_COLORS)
        assert k == 10 and (_FIELD_D + np.eye(k) * 9).min() > 0.12
        for c in (C_WARN, C_SELECTED):
            assert colour_distance(np.asarray(FIELD_COLORS), np.asarray(c)).min() > 0.09

    @pytest.mark.parametrize("layout", ["serpentine", "staggered", "two sizes"])
    def test_touching_fields_never_share_a_colour(self, layout):
        from easyebl.litho.module.view import field_color_indices

        if layout == "serpentine":
            pts = [(x * 100.0, y * 100.0) for y in range(8) for x in (range(8) if y % 2 == 0 else range(7, -1, -1))]
            sizes = 100.0
        elif layout == "staggered":
            pts = [(x * 100.0 + (50.0 if y % 2 else 0.0), y * 100.0) for y in range(8) for x in range(8)]
            sizes = 100.0
        else:  # a 250 µm grid and, touching it on the right, a 100 µm one (two Exposures)
            pts = [(x * 250.0, y * 250.0) for y in range(4) for x in range(4)] +                   [(925.0 + x * 100.0, -75.0 + y * 100.0) for y in range(9) for x in range(4)]
            sizes = [250.0] * 16 + [100.0] * 36
        pts = np.asarray(pts)
        c = field_color_indices(pts, sizes)
        sz = np.broadcast_to(np.asarray(sizes, float), (len(pts),))
        d = np.linalg.norm(pts[:, None] - pts[None], axis=2) / np.maximum(sz[:, None], sz[None])
        i, j = np.nonzero((d > 0) & (d < 1.5))  # touching, diagonals too
        from easyebl.litho.module.view import _FIELD_D

        same, dist = c[i] == c[j], _FIELD_D[c[i], c[j]]
        assert not same.any() and dist.min() > 0.12  # far apart, not just different entries

    def test_better_than_cycling_in_run_order(self):
        """The old way (field n: colour n mod 10) put the same or near colours next to each other."""
        from easyebl.litho.module.view import _FIELD_D, field_color_indices

        pts = np.asarray([(x * 100.0, y * 100.0) for y in range(10) for x in range(10)])  # raster, 10 a row
        new = self._rings(pts, field_color_indices(pts, 100.0), 0.0, 150.0)
        old = self._rings(pts, np.arange(len(pts)) % 10, 0.0, 150.0)
        assert not new[0].any() and old[0].any()
        assert new[1].min() > 2 * min(old[1].min(), 0.06)


@pytest.mark.parametrize("kw", [{}, {"blank_between_points": True, "point_settle_s": 30e-6}, {"beam_delay_s": 60e-6},
                                {"beam_delay_s": -60e-6}])
def test_a_job_resumed_anywhere_is_the_rest_of_it(kw, monkeypatch):
    """chunks(start): a blanked lead, then exactly the job's samples from *start* on."""
    from easyebl.litho import compiler as C

    monkeypatch.setattr(C, "PIECE_SAMPLES", 100)
    rng = np.random.default_rng(3)
    job = compile_runs([ExposureRun(rng.uniform(-5, 5, (int(n), 2)), 30e-6) for n in rng.integers(1, 30, 40)], **kw)
    whole = job.preview_arrays()
    n = job.stats.total_samples
    for start in [0, 1, 2, 5, 99, 100, 101, 777, n // 2, n - 20, n - 1]:
        got = concat_chunks(job.chunks(start))
        hold, back = job.resume_lead(start)
        assert len(got) == hold + back + n - start
        lead = got.slice(0, hold + back)
        assert lead.blank.all()
        np.testing.assert_array_equal(lead.x[:hold], whole.x[start - back])
        np.testing.assert_array_equal(lead.x[hold:], whole.x[start - back:start])
        for k in ("x", "y", "blank"):
            np.testing.assert_array_equal(getattr(got, k)[hold + back:], getattr(whole, k)[start:])
