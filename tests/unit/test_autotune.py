"""Auto focus / stigmation (easyebl.imaging.autotune): the sharpness measure, the options and the
plumbing.  The searches themselves are verified on the instrument, not on the simulators."""
import time

import numpy as np
import pytest

from easyebl.hal.simulated import default_demo_sample
from easyebl.imaging.autotune import AutoTuner, fit_log_parabola, image_time_s, noise_sigma, sharpness


# ------------------------------------------------------------------ sharpness measure
def _blur(img, sa, sb, ang=0.0):
    ny, nx = img.shape
    fy = np.fft.fftfreq(ny)[:, None]
    fx = np.fft.rfftfreq(nx)[None, :]
    u = fx * np.cos(ang) + fy * np.sin(ang)
    v = -fx * np.sin(ang) + fy * np.cos(ang)
    g = np.exp(-2 * np.pi ** 2 * ((sa * u) ** 2 + (sb * v) ** 2))
    return np.fft.irfft2(np.fft.rfft2(img) * g, s=img.shape)


def _scene():
    """256² of the demo specimen at 0.2 µm pixels."""
    return default_demo_sample().image[::2, ::2][100:356, 100:356]


def test_gradient_sharpness_falls_with_blur_and_ignores_gain_and_noise():
    img = _scene()
    s = [sharpness(_blur(img, b, b)) for b in (0.0, 1.0, 2.0, 4.0)]
    assert s[0] > s[1] > s[2] > s[3] > 0
    assert sharpness(3.0 * img + 7.0) == pytest.approx(sharpness(img), rel=1e-6)  # gain / offset cancel
    rng = np.random.default_rng(1)
    for sigma in (0.02, 0.05):  # image rms ≈ 0.1
        noisy = [sharpness(_blur(img, b, b) + rng.normal(0, sigma, img.shape)) for b in (0.0, 1.0, 2.0, 4.0)]
        assert noisy[0] > noisy[1] > noisy[2] > noisy[3], sigma
    assert noise_sigma(img + rng.normal(0, 0.05, img.shape)) == pytest.approx(0.05, rel=0.05)


def test_noise_alone_has_no_detail():
    rng = np.random.default_rng(2)
    assert all(sharpness(rng.normal(0, 1, (256, 256))) == 0.0 for _ in range(5))
    assert sharpness(np.full((256, 256), 0.3)) == 0.0


def test_a_line_focus_scores_below_the_round_spot_between():
    """Astigmatism: sharp one way and blurred the other is worse than the circle of least confusion."""
    img = _scene()
    assert sharpness(_blur(img, 2.0, 2.0)) > sharpness(_blur(img, 0.3, 4.0, 0.4))


def test_log_parabola_vertex_of_a_gaussian():
    xs = np.array([-30.0, -5.0, 10.0, 40.0])
    ys = 3.0 * np.exp(-((xs - 7.0) ** 2) / (2 * 25.0 ** 2))
    assert fit_log_parabola(xs, ys) == pytest.approx(7.0, abs=1e-6)
    assert fit_log_parabola([0, 1, 2], [1.0, 0.5, 1.0]) is None


# ------------------------------------------------------------------ options and plumbing
class _Eng:
    state = None
    rate = 1e6


def test_options_and_test_image_time():
    from easyebl.microscope.control import StubMicroscope

    t = AutoTuner(_Eng(), StubMicroscope())
    o = t.options
    assert (o.focus_speed, o.focus_px, o.stig_speed, o.stig_px) == ("Slow 1", 256, "Slow 1", 256)
    assert (o.near_mm, o.range_mm, o.step_mm) == (0.3, 1.0, 0.1)
    with pytest.raises(ValueError):
        t.set_options(focus_speed="Warp 9")
    with pytest.raises(ValueError):
        t.set_options(stig_px=8)
    t.set_options(stig_speed="Slow 2", stig_px=384)
    assert t.options.stig_speed == "Slow 2" and t.options.stig_px == 384
    # Slow 1 (5 µs) at 256²: ≈ 0.35 s per image
    assert image_time_s("Slow 1", 256, 1e6) == pytest.approx(256 * (256 * 5e-6 + 60e-6), rel=0.05)
    assert t.image_time_s("stig") > t.image_time_s("focus")
    t.close()


def test_not_connected_reports_without_changing_anything():
    from easyebl.microscope.control import StubMicroscope

    r = AutoTuner(_Eng(), StubMicroscope()).run_focus()
    assert not r.ok and "not connected" in r.message


def test_the_engine_holds_the_sem_on_external_scan_between_captures(tmp_path, monkeypatch):
    """hold_external_scan(): a run of test images claims the SEM once, releases it at the end."""
    from easyebl.app.backend import SystemBackend
    from easyebl.app.config import SystemConfig

    b = SystemBackend(SystemConfig(), eds_settings_path=str(tmp_path / "eds.json"), microscope_delay_s=0.01).start()
    try:
        eng = b.engine
        eng.stop()
        time.sleep(0.6)
        calls = []
        h = eng.handle
        real_set, real_rel = h.set_external_control, h.release

        def on(v):
            calls.append(("on", v))
            return real_set(v)

        def rel(what):
            if what == "external_control":
                calls.append(("release",))
            return real_rel(what)

        monkeypatch.setattr(h, "set_external_control", on)
        monkeypatch.setattr(h, "release", rel)
        with eng.hold_external_scan():
            for _ in range(3):
                eng.capture(frames=1, nx=64, ny=64).result(20)
                time.sleep(0.3)  # stopped between images: still claimed
            assert calls == [("on", True)] and eng.external_scan_held
        deadline = time.time() + 3
        while len(calls) < 2 and time.time() < deadline:
            time.sleep(0.05)
        assert calls == [("on", True), ("release",)], calls
    finally:
        b.close()


@pytest.fixture
def sim_tuner(tmp_path):
    """The simulators: the SEM image blurs with the simulated focus and stigmator (best: FOCUS C
    10670, FOCUS F 2300 at 30 kV, stigmator X 2400, Y 1808)."""
    from easyebl.app.backend import SystemBackend
    from easyebl.app.config import SystemConfig

    b = SystemBackend(SystemConfig(), eds_settings_path=str(tmp_path / "eds.json"), microscope_delay_s=0.01).start()
    sem = b.microscope.sem
    deadline = time.time() + 10
    while not isinstance(sem.state.get("focus_fine"), int) and time.time() < deadline:
        time.sleep(0.05)
    b.engine.update(nx=640, ny=480)
    sem.set_stigmator("X", 2400).result(5)
    sem.set_stigmator("Y", 1808).result(5)
    sem.set_hv(30).result(5)
    sem.set_focus("C", 10670).result(5)
    events = []
    b.microscope.autotune.add_listener(lambda e: events.append(e.get("text", "")))
    yield b, sem, b.microscope.autotune, events
    b.close()


def test_the_depth_of_focus_sets_the_last_focus_step(sim_tuner):
    """Refining stops at the largest acceptable defocus: the blur 2·α·Δz below the larger of the live
    image's pixel and the diffraction-limited probe (λ of the kV), in FOCUS F counts (focus table)."""
    b, sem, t, _ = sim_tuner
    tol = t.focus_tolerance_counts()
    assert 1.0 <= tol < t.focus_step_counts() / 0.08155
    b.engine.update(nx=2560, ny=1920)  # smaller pixels: a smaller tolerance
    assert t.focus_tolerance_counts() < tol


def _wd(sem):
    return sem.working_distance_mm()


def _best(sem):
    """The WD in focus on the simulator (FOCUS C 10670, F 2300 at 30 kV)."""
    from easyebl.microscope.s3000.focus_wd import wd_from_focus

    return wd_from_focus(10670, 2300)


def _watch(t):
    """The scores of a search: [(WD, score)] of each focus image."""
    seen = []
    t.add_listener(lambda e: seen.append(float(e["text"].split("WD ")[1].split(" mm")[0]))
                   if e.get("key", "").startswith("focus") else None)
    return seen


class _Bench:
    """A _Ctx with a made-up sharpness curve instead of the SEM."""

    def __init__(self, curve):
        from types import SimpleNamespace

        from easyebl.imaging import autotune

        self.curve, self.asked = curve, []
        self.ctx = autotune._Ctx.__new__(autotune._Ctx)
        self.ctx.t = SimpleNamespace(options=autotune.AutoTuneOptions())
        self.ctx.why = ""

    def at(self, x):
        self.asked.append(x)
        return x, self.curve(x)

    def seek(self, steps=(1, 2, 4, 8, 16), ratio=1.5, reaches=None):
        return self.ctx.seek(self.at, 0, [-d for d in steps], list(steps), ratio, reaches)


def test_the_search_goes_outwards_to_both_sides_until_a_peak_is_bracketed():
    peak = lambda c, w: lambda x: 10.0 / (1.0 + ((x - c) / w) ** 2)  # noqa: E731
    b = _Bench(peak(0, 2.0))
    assert b.seek() and b.asked == [0, -1, 1, -2, 2]  # (±2: half as sharp) – no farther
    b = _Bench(peak(5, 2.0))  # the lower side is not followed further: −1 is enough (its points: clearly lower)
    assert b.seek() and b.asked[:3] == [0, -1, 1] and min(b.asked) >= -2 and max(b.asked) == 8
    b = _Bench(lambda x: 0.0 if abs(x - 13) > 5 else 10.0 - abs(x - 13))  # nothing to see near the start
    assert b.seek((1, 2, 4, 8, 12, 16, 20)) and b.asked[:9] == [0, -1, 1, -2, 2, -4, 4, -8, 8]
    # no peak within the bound
    for curve, why in ((lambda x: 0.0, "no visible detail"), (lambda x: 5.0 + 0.01 * x, "does not change"),
                       (lambda x: 2.0 ** x, "at the end")):
        b = _Bench(curve)
        assert b.seek() is None and why in b.ctx.why and {-16, 16} <= set(b.asked)
    # a wrong bump first: the side left is finished when the other one ends without a peak
    b = _Bench(lambda x: {0: 1.0, 1: 2.0, 2: 2.5, 4: 2.6, 8: 2.7, 16: 2.8}.get(x, 9.0 if x == -8 else 1.0))
    assert b.seek() and max(b.asked, key=b.curve) == -8
    # beyond FOCUS F's reach the sides are not alternated
    b = _Bench(lambda x: 0.0)
    b.seek(reaches=lambda x: abs(x) <= 2)
    assert b.asked == [0, -1, 1, -2, 2, 4, 8, 16, -4, -8, -16]


def test_the_peak_is_refined_by_halving():
    b = _Bench(lambda x: 10.0 / (1.0 + ((x - 37.0) / 60.0) ** 2))
    pts = b.seek((32, 64, 128, 256))
    n = len(b.asked)
    b.ctx.refine(b.at, pts, 4.0)
    assert abs(b.asked[-1] - 37.0) < 4 and len(b.asked) - n <= 11


@pytest.mark.parametrize("off, images", [(0.0, 18), (0.06, 20), (-0.2, 24)])
def test_auto_focus_close_to_the_focus_needs_few_images(sim_tuner, off, images):
    b, sem, t, events = sim_tuner
    sem.set_magnification(5000).result(5)
    sem.set_working_distance(_best(sem) + off).result(5)
    c, wds = sem.state["focus_coarse"], _watch(t)
    r = t.run_focus()
    assert r.ok and r.kind == "focus", r.message
    assert _wd(sem) == pytest.approx(_best(sem), abs=0.012)
    assert sem.state["focus_coarse"] == c and r.steps <= images
    assert max(abs(w - _best(sem) - off) for w in wds) < 0.6


@pytest.mark.parametrize("kv", [30, 5])
@pytest.mark.parametrize("off", [0.4, -0.75])
def test_auto_focus_finds_the_focus_within_a_millimetre(sim_tuner, off, kv):
    b, sem, t, events = sim_tuner
    sem.set_magnification(5000).result(5)
    sem.set_hv(kv).result(5)
    sem.set_working_distance(_best(sem) + off).result(5)
    wds = _watch(t)
    r = t.run_focus()
    assert r.ok, r.message
    assert _wd(sem) == pytest.approx(_best(sem), abs=0.012)
    assert max(abs(w - _best(sem) - off) for w in wds) <= 1.005


def test_the_focus_farther_than_a_millimetre_is_not_found(sim_tuner):
    b, sem, t, _ = sim_tuner
    sem.set_magnification(10000).result(5)
    sem.set_working_distance(_best(sem) + 1.6).result(5)
    start = sem.state["focus_coarse"], sem.state["focus_fine"]
    r = t.run_focus()
    assert not r.ok and "within ±1 mm of WD" in r.message
    assert (sem.state["focus_coarse"], sem.state["focus_fine"]) == start


def test_auto_focus_at_a_low_magnification(sim_tuner):
    b, sem, t, _ = sim_tuner
    sem.set_magnification(300).result(5)
    sem.set_working_distance(_best(sem) + 0.35).result(5)
    r = t.run_focus()
    assert r.ok, r.message
    assert _wd(sem) == pytest.approx(_best(sem), abs=0.1)


def test_a_fine_focus_near_its_end(sim_tuner):
    """FOCUS F has no room on one side: FOCUS C is moved for it, at most ≈ 0.1 mm of WD per setting."""
    b, sem, t, _ = sim_tuner
    sem.set_magnification(5000).result(5)
    sem.set_focus("F", 60).result(5)
    sem.set_focus("C", round(10670 + (2300 - 60) * 0.08155)).result(5)
    assert _wd(sem) == pytest.approx(_best(sem), abs=0.01)
    sent, real = [sem.state["focus_coarse"]], sem.set_focus

    def set_focus(stage, n):
        if stage == "C":
            sent.append(n)
        return real(stage, n)

    sem.set_focus = set_focus
    r = t.run_focus()
    assert r.ok, r.message
    assert _wd(sem) == pytest.approx(_best(sem), abs=0.012)
    assert len(sent) > 1 and np.max(np.abs(np.diff(sent))) <= 0.13 * t.counts_per_mm()


def test_auto_stigmation_searches_near_the_present_value_first(sim_tuner):
    b, sem, t, events = sim_tuner
    sem.set_focus("F", 2300).result(5)
    sem.set_stigmator("X", 2448).result(5)
    sem.set_stigmator("Y", 1728).result(5)
    r = t.run_stigmate()
    assert r.ok, r.message
    assert abs(r.final["stig_x"] - 2400) <= 32 and abs(r.final["stig_y"] - 1808) <= 32
    assert r.final["stig_x"] % 16 == 0 and r.final["stig_y"] % 16 == 0
    sem.set_stigmator("X", 800).result(5)  # far off: the whole range
    r = t.run_stigmate()
    assert r.ok, r.message
    assert abs(r.final["stig_x"] - 2400) <= 64


def test_the_touch_up_near_the_present_settings(sim_tuner):
    """run_near(): the focus within ±0.3 mm of WD only, the stigmator untouched.  In focus already: a
    success; the peak farther: a failure."""
    b, sem, t, events = sim_tuner
    sem.set_magnification(5000).result(5)
    seen = []
    t.add_listener(seen.append)

    sem.set_stigmator("X", 2448).result(5)
    sem.set_stigmator("Y", 1728).result(5)

    def at(off):
        sem.set_working_distance(_best(sem) + off).result(5)
        events.clear()
        seen.clear()
        return t.run_near()

    r = at(0.05)
    assert r.ok, r.message
    assert _wd(sem) == pytest.approx(_best(sem), abs=0.012)
    assert (sem.state["stig_x"], sem.state["stig_y"]) == (2448, 1728)
    # what the plot gets: every point measured, the first one included
    pts = [(e["key"], e["value"], e["score"]) for e in seen if "key" in e]
    assert pts == r.samples and {p[0] for p in pts} == {"focus_fine"}
    for _ in range(2):  # (noise alone must not make it a failure)
        r = t.run_near()
        assert r.ok, r.message
    r = at(-0.22)
    assert r.ok and _wd(sem) == pytest.approx(_best(sem), abs=0.012), r.message
    wds = _watch(t)
    r = at(0.6)
    assert not r.ok and "within ±0.3 mm" in r.message
    assert _wd(sem) == pytest.approx(_best(sem) + 0.6, abs=0.005) and max(abs(w - _best(sem) - 0.6) for w in wds) < 0.305


def test_the_touch_up_stigmates_when_less_sharp_than_the_first_focus(sim_tuner):
    b, sem, t, _ = sim_tuner
    sem.set_magnification(5000).result(5)
    sem.set_working_distance(_best(sem) + 0.05).result(5)
    first = t.run_near()
    assert first.ok and first.sharpness == max(s for _, _, s in first.samples)
    r = t.run_near(first.sharpness)  # as sharp: the focus only
    assert r.ok and {k for k, *_ in r.samples} == {"focus_fine"} and r.message == "peak found"
    sem.set_stigmator("X", 2400 + 160).result(5)
    r = t.run_near(first.sharpness)
    assert r.ok and "stigmated" in r.message, r.message
    assert {k for k, *_ in r.samples} == {"focus_fine", "stig_x", "stig_y"} and r.samples[-1][0] == "focus_fine"
    assert abs(sem.state["stig_x"] - 2400) <= 64 and r.sharpness > 0.9 * first.sharpness
    assert _wd(sem) == pytest.approx(_best(sem), abs=0.012)


@pytest.mark.parametrize("off, x, y, mag", [(0.0, 2400, 1808, 5000), (0.6, 2000, 2200, 5000),
                                            (0.6, 2000, 2200, 10000), (-0.7, 2700, 1500, 10000)])
def test_focus_and_stigmation_from_far(sim_tuner, off, x, y, mag):
    """run_far(): the focus within ±1 mm, then the stigmation and the focus in turn while each improves the
    image (by hand: AF, AS, AF, … – no step after one that changed nothing)."""
    b, sem, t, _ = sim_tuner
    sem.set_magnification(mag).result(5)
    sem.set_stigmator("X", x).result(5)
    sem.set_stigmator("Y", y).result(5)
    sem.set_working_distance(_best(sem) + off).result(5)
    r = t.run_far()
    assert r.ok and r.kind == "focus + stigmation", r.message
    hard = off != 0.0 and mag >= 10000  # strong astigmatism far off: may stop near a line focus (fast first)
    if not hard:
        assert _wd(sem) == pytest.approx(_best(sem), abs=0.012)
        assert abs(r.final["stig_x"] - 2400) <= 64 and abs(r.final["stig_y"] - 1808) <= 64
    else:
        assert abs(_wd(sem) - _best(sem)) < 0.3
    keys = [k for i, (k, *_) in enumerate(r.samples) if i == 0 or k != r.samples[i - 1][0]]
    steps = ["AF" if k == "focus_fine" else "AS" for i, k in enumerate(keys) if k != "stig_y"]
    assert keys == [k for s in steps for k in (["focus_fine"] if s == "AF" else ["stig_x", "stig_y"])]
    assert steps == ["AF", "AS", "AF", "AS", "AF", "AS", "AF", "AS", "AF", "AS", "AF", "AS", "AF"][:len(steps)]
    assert "settled" in r.message
    if off == 0.0:  # in focus and stigmated: the stigmation changes nothing, and nothing follows
        assert steps == ["AF", "AS"]
    else:
        assert 2 <= len(steps) <= 13


def test_the_noise_does_not_keep_the_stigmation_going(sim_tuner):
    """×500: the sharpness hardly changes with the stigmator, its best setting wanders from round to round."""
    b, sem, t, _ = sim_tuner
    sem.set_magnification(500).result(5)
    sem.set_stigmator("X", 2448).result(5)
    sem.set_stigmator("Y", 1728).result(5)
    sem.set_focus("F", 2450).result(5)
    r = t.run_far()
    assert r.ok and r.steps < 120, r.message


def test_a_stigmation_that_does_not_settle_fails_and_keeps_the_best(sim_tuner):
    b, sem, t, _ = sim_tuner
    t.set_options(stig_rounds=1, focus_gain=1.0, focus_settled=0.0)  # every focus improves it
    sem.set_magnification(5000).result(5)
    sem.set_stigmator("X", 2100).result(5)
    sem.set_working_distance(_best(sem) + 0.1).result(5)
    r = t.run_far()
    assert not r.ok and "not settled after 1 stigmations" in r.message
    assert abs(sem.state["stig_x"] - 2400) < 300 and abs(_wd(sem) - _best(sem)) < 0.1


def test_too_far_from_the_focus_sets_everything_back(sim_tuner):
    b, sem, t, _ = sim_tuner
    sem.set_magnification(10000).result(5)
    sem.set_working_distance(_best(sem) + 1.6).result(5)
    start = {k: sem.state[k] for k in ("focus_coarse", "focus_fine", "stig_x", "stig_y")}
    r = t.run_far()
    assert not r.ok and "within ±1 mm of WD" in r.message
    assert {k: sem.state[k] for k in start} == start


def test_what_was_found_is_kept_when_the_second_focus_fails(sim_tuner, monkeypatch):
    from easyebl.imaging import autotune

    b, sem, t, _ = sim_tuner
    real = autotune.AutoTuner._focus

    def focus(self, ctx, near=False):
        if near:
            ctx.focus_at(ctx.focus_x() + 200)
            raise autotune.AutoTuneFailed("focus: no peak")
        return real(self, ctx)

    monkeypatch.setattr(autotune.AutoTuner, "_focus", focus)
    sem.set_magnification(5000).result(5)
    sem.set_working_distance(_best(sem) + 0.3).result(5)
    sem.set_stigmator("X", 2100).result(5)
    r = t.run_far()
    assert not r.ok and _wd(sem) == pytest.approx(_best(sem), abs=0.03)
    assert abs(sem.state["stig_x"] - 2400) <= 64


def test_the_focus_is_kept_when_the_stigmation_fails(sim_tuner, monkeypatch):
    b, sem, t, _ = sim_tuner
    from easyebl.imaging import autotune

    real = autotune._Ctx.evaluate

    def evaluate(self, key, value):
        got, s = real(self, key, value)
        return (got, 1.0) if key == "stig_y" else (got, s)  # Y changes nothing

    monkeypatch.setattr(autotune._Ctx, "evaluate", evaluate)
    sem.set_magnification(5000).result(5)
    sem.set_working_distance(_best(sem) + 0.05).result(5)
    sem.set_stigmator("X", 2448).result(5)
    r = t.run_far()
    assert not r.ok and "stigmation Y: the sharpness does not change clearly over the whole range" in r.message
    assert _wd(sem) == pytest.approx(_best(sem), abs=0.012) and sem.state["stig_x"] == 2448
