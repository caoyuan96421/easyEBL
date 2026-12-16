"""Stage analysis on a made-up stage whose play, creep and slips are known (the encoders see none of them)."""
import numpy as np
import pytest

from easyebl.imaging import stage_analysis as sa

B = np.array([[-1.01, 0.02], [0.015, 0.99]])  # the true stage → beam map
M0 = np.diag([-1.0, 1.0])  # the nominal one the analysis starts with
REF = (60000.0, 30000.0)


def _sample(x, y):
    """A hole with a torn rim and some dirt (one clear feature, like a Faraday cup)."""
    r, a = np.hypot(x, y), np.arctan2(y, x)
    out = 1.0 / (1.0 + np.exp(-(r - 150 - 12 * np.cos(3 * a) - 6 * np.sin(5 * a)) / 4.0))
    for px, py, s, h in ((260, 140, 18, .8), (-300, 60, 25, .6), (90, -290, 14, .9), (-180, -240, 20, .5), (330, -200, 10, .7)):
        out = out + h * np.exp(-((x - px) ** 2 + (y - py) ** 2) / (2 * s * s))
    return out


class Rig(sa.AnalysisRig):
    """X has *play* µm, Y half of it; a long move slips by *slip* when its number is in *slips*; releasing the
    motors lets X relax by *relax*."""

    def __init__(self, play=0.0, slips=(), slip=(0.0, 0.0), relax=0.0, noise=0.02, px=192, width=1400.0, sample=_sample):
        self.play = np.array([play, play / 2])
        self.slips, self.slip, self.relax, self.noise = set(slips), np.asarray(slip, float), relax, noise
        self.px, self.width, self.sample = px, width, sample
        self.enc = np.array(REF) + (7.0, -3.0)
        self.table = self.enc.copy()  # where the table is, behind the play
        self.extra = np.zeros(2)
        self.long = self.n = 0
        self.held = False
        self.t = 0.0
        self.rng = np.random.default_rng(3)
        self.fail_at = self.cancel_at = None
        self.approach = 100.0  # the stage's own
        self.xs = []

    def clock(self):
        return self.t

    def sleep(self, s):
        self.t += s

    def check(self):
        if self.cancel_at is not None and self.n >= self.cancel_at:
            raise sa.AnalysisCancelled("aborted")

    def read_xy(self):
        return tuple(self.enc)

    def move(self, x, y, hold):
        self.n += 1
        if self.fail_at is not None and self.n >= self.fail_at:
            raise RuntimeError("stage did not settle")
        to = np.array([self.enc[0] if x is None else x, self.enc[1] if y is None else y])
        d = to - self.enc
        self.t += 1.0 + np.abs(d).max() / 2000.0
        if np.hypot(*d) > 800:
            self.long += 1
            if self.long in self.slips:
                self.extra += self.slip
        self.enc = to
        self.table = np.clip(self.table, to - self.play / 2, to + self.play / 2)  # pushed along at either end
        self.xs.append(tuple(to))
        self.held = hold

    def go(self, x, y):
        self.move(x - self.approach, y - self.approach, True)
        self.move(x, y, False)

    def free(self):
        if self.held and self.relax:
            self.extra = self.extra + (self.relax, 0.0)
        self.held = False

    def image(self):
        self.t += 1.0
        true = self.table + self.extra - np.array(REF)
        u = (np.arange(self.px) - (self.px - 1) / 2) * self.width / self.px
        gx, gy = np.meshgrid(u, -u)  # rows run down
        o = B @ true
        img = self.sample(gx + o[0], gy + o[1])
        return img + self.noise * self.rng.standard_normal(img.shape), (self.width / self.px,) * 2


def _run(rig, tmp_path, **kw):
    cfg = sa.AnalysisConfig(**dict(dict(repeats=3, save_images=False, approach_um=100.0), **kw))
    a = sa.StageAnalysis(rig, cfg, REF, M0, str(tmp_path / "run"), toward=(-1, -1), field_um=rig.width)
    return a, a.run()


def test_a_good_stage_shows_nothing(tmp_path):
    a, s = _run(Rig(), tmp_path)
    assert max(s["noise"]["sigma_um"]) < 0.5 and not s["jumps"] and s["warning"] is None and not s["weak_images"]
    assert s["scale"]["x"] == pytest.approx(np.hypot(*(M0 @ B)[:, 0]), abs=0.005)
    assert s["scale"]["rms_um"] < 0.7
    for d in s["reversal"].values():
        assert abs(d["play_um"]) < 0.5
    assert max(d["rms_um"] for d in s["strategies"]) < 1.0
    assert "Jumps of more than 3.0 µm: none" in sa.summary_text(s)


def test_the_play_is_measured_and_how_far_an_approach_takes_it_up(tmp_path):
    a, s = _run(Rig(play=15.0), tmp_path, tests=("noise", "scale", "reversal", "small"))
    assert s["reversal"]["X"]["play_um"] == pytest.approx(15.0, abs=0.7)
    assert s["reversal"]["Y"]["play_um"] == pytest.approx(7.5, abs=0.7)
    left = s["reversal"]["X"]["after_approach_um"]
    assert left["0"] == pytest.approx(15.0, abs=0.7) and left["10"] == pytest.approx(5.0, abs=0.7)
    assert abs(left["20"]) < 0.7 and abs(left["100"]) < 0.7
    small = {(d["axis"], d["step"]): d["error_um"] for d in s["small_steps"]}
    assert abs(small["X", "+10"]) < 0.7
    assert small["X", "reversed -2"] == pytest.approx(2.0, abs=0.7)  # the encoder went back 2 µm, the table stayed


def test_slips_are_found_and_the_best_way_of_arriving_comes_first(tmp_path):
    """Play: arriving straight after a trip is worse than any approach.  One 40 µm slip on a long move: found once,
    lasting."""
    rig = Rig(play=15.0, slips=(6,), slip=(40.0, -20.0), relax=0.0)
    a, s = _run(rig, tmp_path, tests=("noise", "scale", "returns", "strategies"), repeats=4)
    big = [j for j in s["jumps"] if np.hypot(*j["change_um"]) > 30]
    assert len(big) == 1 and big[0]["change_um"] == pytest.approx([40.0, -20.0], abs=1.5) and big[0]["test"] == "returns"
    assert s["start_to_end_um"] == pytest.approx([40.0, -20.0], abs=1.5)
    names = [d["name"] for d in s["strategies"]]
    by = {d["name"]: d for d in s["strategies"]}
    assert len(names) == len(sa.strategies(100.0)) and names[-1].startswith("direct")
    assert by["approach 100 µm in +"]["rms_um"] < 1.0 and by["direct"]["trials"] == 4
    assert all(d["arrive_s"] > 0 for d in s["strategies"])


def test_what_releasing_the_motors_does(tmp_path):
    a, s = _run(Rig(relax=4.0), tmp_path, tests=("noise", "scale", "creep"))
    assert s["release_um"] == pytest.approx([4.0, 0.0], abs=0.5)
    assert s["creep"]["held 20"] == pytest.approx([0.0, 0.0], abs=0.5)
    assert any(j["test"] == "creep" for j in s["jumps"]) and not a.rig.held


def test_the_log_is_read_back_to_the_same_results(tmp_path):
    a, s = _run(Rig(play=10.0), tmp_path, repeats=2)
    folder = a.folder
    head, moves, records = sa.load(folder)
    assert head["config"]["repeats"] == 2 and head["reference"] == list(REF) and len(records) == s["images"]
    assert moves and all(m["error"] is None and len(m["encoder"]) == 2 for m in moves)
    again = sa.analyze(records, head["stage_move"])
    assert again["strategies"] == s["strategies"] and again["reversal"] == s["reversal"]
    import csv
    import os

    with open(os.path.join(folder, "moves.csv"), encoding="utf-8-sig") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == len(records) and float(rows[-1]["offset_x"]) == pytest.approx(records[-1]["offset"][0], abs=1e-3)
    assert sa.summary_text(s) in open(os.path.join(folder, "summary.txt"), encoding="utf-8").read()


def test_aborted_or_failing_keeps_what_was_measured(tmp_path):
    rig = Rig()
    rig.cancel_at = 30
    with pytest.raises(sa.AnalysisCancelled) as e:
        _run(rig, tmp_path)
    assert e.value.summary["images"] > 5 and "NOT FINISHED" in sa.summary_text(e.value.summary)
    rig = Rig()
    rig.fail_at = 25
    with pytest.raises(sa.AnalysisError, match="3 stage moves in a row failed"):
        _run(rig, tmp_path / "b")
    assert rig.n == 27 and sa.load(str(tmp_path / "b" / "run"))[1][-1]["error"]


def test_a_repeating_sample_is_warned_about():
    u = np.linspace(-700, 700, 256)
    gx, gy = np.meshgrid(u, u)
    grid = ((gx % 100) < 15) | ((gy % 100) < 15)
    why = sa.repeat_warning(grid.astype(float), (1400 / 256,) * 2)
    assert why and "repeats about every" in why and "Faraday" in why
    assert sa.repeat_warning(_sample(gx, gy), (1400 / 256,) * 2) is None
    assert "nothing" in sa.repeat_warning(np.ones((64, 64)), (1.0, 1.0))


def test_the_plan_stays_where_it_says():
    """Long trips only towards the side with room; every move within travel(); the same trips for every strategy."""
    cfg = sa.AnalysisConfig(max_travel_um=5000.0)
    t = sa.plan(cfg, toward=(-1, 1), field_um=1398.0)
    x0, x1, y0, y1 = sa.travel(t)
    assert x0 == -5000.0 and y1 == 5000.0 and x1 <= 700.0 and y0 >= -700.0
    by = {}
    for k in t:
        if k.test == "strategies":
            by.setdefault(k.label, []).append(k.meta["trip"])
    assert len({tuple(v) for v in by.values()}) == 1 and all(len(v) == 5 for v in by.values())
    assert sa.estimate_s(t, 2.5) > 300
    for st in sa.strategies(100.0):  # the motors on between the legs, at the end only when held
        legs = [k for k in st.arrive() if k[0] == "move"]
        assert all(k[3] for k in legs[:-1]) and legs[-1][3] == st.hold == ("held" in st.name)
    for bad in (dict(tests=()), dict(tests=("x",)), dict(repeats=0), dict(max_travel_um=1.0)):
        with pytest.raises(ValueError):
            sa.plan(sa.AnalysisConfig(**bad))


def _check(rig, tmp_path, **kw):
    cfg = sa.CheckConfig(save_images=False, approach_um=rig.approach, **kw)
    a = sa.StageAnalysis(rig, cfg, REF, M0, str(tmp_path / "check"), field_um=rig.width)
    return a, a.run()


def test_the_backlash_check_passes_when_the_approach_is_long_enough(tmp_path):
    rig = Rig(play=15.0)
    a, s = _check(rig, tmp_path)
    assert s["ok"] == [True, True] and max(s["worst_um"]) < 1.0 and s["arrivals"] == 17
    assert len(s["from"]) == 8 and all(d["n"] == 2 for d in s["from"].values())
    text = sa.summary_text(s)
    assert text.startswith("PASSED: 17 arrivals") and "approach 100 µm" in text
    assert open(tmp_path / "check" / "summary.txt", encoding="utf-8").read().startswith("PASSED")
    head, moves, records = sa.load(a.folder)  # the stage's own moves only
    assert all(m["own_approach"] for m in moves) and head["config"]["target_um"] == 2.0
    assert sa.check_results(records, head["stage_move"])["worst_um"] == pytest.approx(s["worst_um"], abs=1e-3)


def test_the_backlash_check_tells_a_short_approach_from_slips(tmp_path):
    """Approach 5 µm against 15 µm of play in X, 7.5 in Y: fails in both, by the direction.  A slip: not by it."""
    rig = Rig(play=15.0)
    rig.approach = 5.0
    a, s = _check(rig, tmp_path)
    assert s["ok"][0] is False and s["by_direction"][0] and "the approach is too short" in sa.summary_text(s)
    assert sa.summary_text(s).startswith("NOT PASSED")
    rig = Rig()
    real, n = rig.go, [0]

    def go(x, y):
        real(x, y)
        n[0] += 1
        if n[0] in (9, 19, 27):  # now and then
            rig.extra = rig.extra + (0.0, 12.0 if n[0] != 19 else -24.0)

    rig.go = go
    a, s = _check(rig, tmp_path / "b")
    assert s["ok"] == [True, False] and not s["by_direction"][1] and "slips" in sa.summary_text(s)


def test_a_steady_drift_does_not_fail_the_check(tmp_path):
    rig = Rig()
    real = rig.image

    def image():
        rig.extra = np.array([2.0, -1.5]) * rig.t / 60.0  # µm/min
        return real()

    rig.image = image
    a, s = _check(rig, tmp_path)
    assert s["ok"] == [True, True] and s["drift_um_per_min"] == pytest.approx([2.0, -1.5], abs=0.3)


def test_the_check_stays_within_its_range():
    t = sa.check_plan(sa.CheckConfig(max_travel_um=500.0))
    assert sa.travel(t, 100.0) == (-600.0, 500.0, -600.0, 500.0)
    assert 60 < sa.estimate_s(t, 3.5) < 400


def test_a_strategy_that_is_off_by_the_same_before_and_after_a_trip_is_not_the_best():
    """As on the S-3000 (2026-12-16): approach 100 µm: Y 6.5 µm off before and after one trip, right in another."""
    rec, t = [], 0
    for trial, (name, y) in enumerate((("short", 0.3), ("long", -0.4), ("short", 6.5), ("long", 0.2), ("short", 6.6), ("long", 0.0))):
        for tag in ("before", "after"):
            rec.append({"n": t, "t": 10.0 * t, "trial": trial, "test": "strategies", "label": name, "tag": tag,
                        "meta": {"trip": (-1000.0, 0.0)}, "target": [0, 0], "encoder": [0, 0], "rel": [0.0, 0.0],
                        "since_stop_s": 0, "arrive_s": 4.0, "shift": [0.0, -y - 0.1 * (tag == "after")], "quality": 100.0})
            t += 1
    s = sa.analyze(rec, M0)
    best, worst = s["strategies"]
    assert best["name"] == "long" and best["rms_um"] < 0.5 and worst["rms_um"] > 2.5
    assert worst["trip_rms_um"] < 0.2 and worst["trials"] == 3
    assert "Strategies, best first" in sa.summary_text(s)
