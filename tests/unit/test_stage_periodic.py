"""Stage periodic error: measured on a made-up stage whose encoders are wrong in a known way."""
import json

import numpy as np
import pytest

from easyebl.imaging import periodic as pe
from easyebl.imaging import stage_analysis as sa
from easyebl.microscope.correction import AxisCorrection, StageCorrection

REF = (60000.0, 30000.0)
B = np.array([[-1.01, 0.02], [0.015, 0.99]])  # the true stage → beam map
M0 = np.diag([-1.0, 1.0])
#: as on the S-3000: X with harmonics, Y one wave
REAL = StageCorrection({"X": AxisCorrection(((1000.0, 4.24, 3.74), (500.0, -3.46, -0.28), (1000 / 3, -0.78, -0.18), (250.0, 0.2, 0.6))),
                        "Y": AxisCorrection(((1000.0, 3.12, 1.12),))})


class Rig(sa.AnalysisRig):
    """*phase*: the screws turned by this much (µm) with the controller off; *distort*: the beam's; *drift* µm / image."""

    def __init__(self, real=REAL, phase=0.0, distort=0.0, drift=0.0, jitter=0.0, blank=False, px=256, width=1400.0, b=B):
        self.real, self.phase, self.distort, self.drift, self.jitter, self.blank = real, phase, distort, drift, jitter, blank
        self.px, self.width, self.b = px, width, np.asarray(b)
        self.enc = np.array(REF) + (40.0, 60.0)
        self.rng = np.random.default_rng(4)
        self.n = 0
        self.moves, self.cancel_at = [], None
        u = np.random.default_rng(9)
        self.spots = np.column_stack([u.uniform(-2000, 2000, (900, 2)), u.uniform(9, 22, 900), u.uniform(0.3, 1.0, 900)])

    def check(self):
        if self.cancel_at is not None and self.n >= self.cancel_at:
            raise sa.AnalysisCancelled("aborted")

    def read_xy(self):
        return tuple(self.enc)

    def move(self, x, y, hold):
        self.moves.append((x, y, hold))
        to = np.array([self.enc[0] if x is None else x, self.enc[1] if y is None else y])
        self.enc = to + self.rng.uniform(-0.4, 0.4, 2)  # (it settles within 1 µm)

    def go(self, x, y):
        self.move(x - 200.0, y - 200.0, True)
        self.move(x, y, False)

    def image(self):
        self.check()
        self.n += 1
        true = np.array([e + self.real.axes[a].error(e + self.phase) for a, e in zip("XY", self.enc)]) - REF
        true += self.drift * self.n + self.jitter * self.rng.standard_normal(2)
        o = self.b @ true
        u = (np.arange(self.px) - (self.px - 1) / 2) * self.width / self.px
        gx, gy = np.meshgrid(u, -u)
        h = self.width / 2
        x, y = gx + self.distort * (gx / h) ** 3, gy + self.distort * (gy / h) ** 2 * (gx / h)
        img = np.zeros(gx.shape)
        for sx, sy, s, a in () if self.blank else self.spots:
            if abs(sx - o[0]) < h + 60 and abs(sy - o[1]) < h + 60:
                i = (np.abs(x[0] + o[0] - sx) < 5 * s + 20)
                j = (np.abs(y[:, 0] + o[1] - sy) < 5 * s + 20)
                k = np.ix_(j, i)
                img[k] += a * np.exp(-((x[k] + o[0] - sx) ** 2 + (y[k] + o[1] - sy) ** 2) / (2 * s * s))
        return img + 0.02 * self.rng.standard_normal(img.shape), (self.width / self.px,) * 2


def _measure(rig, tmp_path, **kw):
    m = pe.PeriodicMeasurement(rig, pe.PeriodicConfig(save_images=False), REF, M0, str(tmp_path / "run"), **kw)
    return m, m.run()


def _worst(c, real=REAL, phase=0.0):
    return {a: max(abs(c.axes[a].error(v) - real.axes[a].error(v + phase)) for v in range(0, 1000, 10)) for a in "XY"}


@pytest.mark.parametrize("phase", [0.0, 310.0])
def test_the_error_is_measured_whatever_its_phase(tmp_path, phase):
    """Under a distorted beam, a wrong scale and a drift.  The screws turned by hand: the same shape, shifted."""
    events = []
    rig = Rig(phase=phase, distort=12.0, drift=0.1)
    m, c = _measure(rig, tmp_path, on_event=lambda k, d: events.append(k))
    assert max(_worst(c, phase=phase).values()) < 0.6, _worst(c, phase=phase)
    assert all(f.good and f.scatter_um < 0.4 for f in m.fits.values()) and c.measured
    assert rig.n == 2 * (pe.STEPS + 1) == events.count("image") == events.count("fit")
    d = json.load(open(tmp_path / "run" / "result.json", encoding="utf-8"))
    assert d["problem"] == "" and len(d["axes"]["X"]["encoder_um"]) == 18
    if phase:
        assert _worst(c)["X"] > 5.0  # the old curve would be wrong by this
    # every step in +, by the same distance; only one axis moves within a run
    steps = np.diff(pe.targets())
    assert np.allclose(steps, 2000 / 17) and all((x is None) != (y is None) for x, y, h in rig.moves if x is None or y is None)
    lo, hi = pe.travel(200.0)
    xs = [x for x, _, _ in rig.moves if x is not None]
    assert min(xs) == pytest.approx(REF[0] + lo) and max(xs) == pytest.approx(REF[0] + hi)


def test_a_scan_far_from_its_nominal_scale(tmp_path):
    """As on the S-3000: the image moves 19 % farther in Y than its scale says.  Still measured, and the curve is not 19 % too large."""
    m, c = _measure(Rig(b=np.diag([1.03, 1.19]) @ B), tmp_path)
    assert max(_worst(c).values()) < 0.6, _worst(c)
    assert m.fits["Y"].scale == pytest.approx(1.19 * 0.99, abs=0.01) and m.fits["X"].scale == pytest.approx(1.03 * 1.01, abs=0.01)
    a = np.hypot(*c.axes["Y"].waves[0][1:])
    assert a == pytest.approx(np.hypot(3.12, 1.12), abs=0.15)


def test_the_stops_of_the_second_turn_lie_between_those_of_the_first():
    """So the fourth harmonic is measured in both its parts – with 8 a turn its sine would be zero everywhere."""
    p = np.sort(np.mod(pe.targets()[:-1], 1000.0))
    assert len(np.unique(p.round(3))) == 17 and np.allclose(np.diff(p), 1000 / 17)
    x = 31234.5 + pe.targets()
    for c, s in ((1.0, 0.0), (0.0, 1.0)):
        f = pe.fit_error(x, 5.0 + 0.004 * (x - x[0]) + np.array(
            [AxisCorrection(((250.0, c, s),)).error(v) for v in x]))
        assert f.waves[3] == pytest.approx((250.0, c, s), abs=1e-6) and f.scatter_um < 1e-6
    assert pe.fit_error(x[:8], x[:8]).waves == () and not pe.fit_error(x[:8], x[:8]).good


def test_a_poor_measurement_gives_no_curve(tmp_path):
    with pytest.raises(sa.AnalysisError, match="do not follow a curve"):
        _measure(Rig(jitter=2.5), tmp_path)
    with pytest.raises(sa.AnalysisError, match="too little detail"):
        _measure(Rig(blank=True), tmp_path)
    rig = Rig()
    rig.cancel_at = 7
    with pytest.raises(sa.AnalysisCancelled):
        _measure(rig, tmp_path)
    assert json.load(open(tmp_path / "run" / "result.json", encoding="utf-8"))["problem"] == "aborted"
    with pytest.raises(ValueError, match="lower magnification"):
        pe.PeriodicConfig().validate(700.0)
    pe.PeriodicConfig().validate(1400.0)


def test_one_wrong_match_is_left_out():
    e = np.tile(np.linspace(-1, 1, 17)[:, None], 9) + np.arange(9) * 0.3
    e[4, 2] += 9.0
    e[6, :3] = np.nan
    path, noise, lost, scale = pe.true_path(117.6 + e, np.full(17, 117.6))
    assert scale == pytest.approx(1.0, abs=0.02)
    assert noise < 0.01 and not lost and np.allclose(np.diff(path) - np.diff(path).mean(), np.linspace(-1, 1, 17), atol=0.02)


def test_curves_in_a_file(tmp_path):
    p = str(tmp_path / "c.json")
    pe.save_curve(p, REAL)
    assert pe.load_curve(p) == REAL
    for text in ("{}", "no", "[]", json.dumps({"kind": pe.KIND, "axes": {"X": [[0, 1, 1]]}}), json.dumps({"kind": pe.KIND})):
        (tmp_path / "bad.json").write_text(text)
        with pytest.raises(ValueError):
            pe.load_curve(str(tmp_path / "bad.json"))
