"""Beam calibration (scanner → beam map) from synthetic grid images."""
from __future__ import annotations

import json
import math

import numpy as np
import pytest

from easyebl.litho.beamcal import (BeamCalConfig, BeamCalError, BeamCalibration, fit_grid,
                                   measure_beam_calibration, synthetic_grid)

K_TEST = 0.8 / 50.0 ** 3  # 0.8 µm radial distortion at 50 µm
TRUE = dict(sx=1.003, sy=0.997, shear=0.002, k=K_TEST, rotation_rad=0.3, shift_um=(0.23, -0.31))


def _check(cal, sx, sy, shear, k, tol_s=2e-5, tol_sh=5e-5, tol_k=0.02):
    assert cal.sx == pytest.approx(sx, abs=tol_s)
    assert cal.sy == pytest.approx(sy, abs=tol_s)
    assert cal.shear == pytest.approx(shear, abs=tol_sh)
    if k == 0:
        assert abs(cal.k) < 1e-8
    else:
        assert cal.k == pytest.approx(k, rel=tol_k)


def test_identity_grid():
    img, px = synthetic_grid(1000, 100.0)
    cal = fit_grid(img, px)
    _check(cal, 1.0, 1.0, 0.0, 0.0)
    assert abs(cal.rotation_mrad) < 0.01
    assert cal.rms_um < 0.002
    assert cal.field_um == pytest.approx(100.0)
    assert cal.pixels == (1000, 1000)
    assert 0.3 < cal.used <= 1.0


def test_recovers_scale_shear_distortion_and_nuisance():
    img, px = synthetic_grid(1000, 100.0, **TRUE)
    cal = fit_grid(img, px)
    _check(cal, TRUE["sx"], TRUE["sy"], TRUE["shear"], TRUE["k"])
    assert cal.rotation_mrad == pytest.approx(300.0, abs=0.05)
    # the shift is known modulo the lattice: compare in the grid frame
    t = TRUE["rotation_rad"]
    rot = np.array([[math.cos(t), math.sin(t)], [-math.sin(t), math.cos(t)]])  # R(−θ)
    d = rot @ (np.array(cal.shift_um) - np.array(TRUE["shift_um"]))
    assert np.abs(d - np.round(d)).max() < 1e-3
    assert cal.rms_um < 0.005


def test_noisy_squares():
    img, px = synthetic_grid(1000, 100.0, kind="squares", noise=0.3, seed=3,
                             **{**TRUE, "rotation_rad": -0.2})
    cal = fit_grid(img, px)
    # with all third-order terms free, the shear trades with the x²y-like terms under noise: the
    # parameters scatter more, the map itself stays within a few nm
    _check(cal, TRUE["sx"], TRUE["sy"], TRUE["shear"], TRUE["k"], tol_s=5e-5, tol_sh=3e-4, tol_k=0.03)
    true = BeamCalibration(sx=TRUE["sx"], sy=TRUE["sy"], shear=TRUE["shear"], k=TRUE["k"])
    u = np.linspace(-45, 45, 19)
    x = np.column_stack([a.ravel() for a in np.meshgrid(u, u)])
    # (±45 µm lies outside the points fitted – ±38 µm –: with the second order free too, the corners
    # scatter a little more)
    assert np.abs(cal.to_bcs(x) - true.to_bcs(x)).max() < 0.015
    assert cal.rotation_mrad == pytest.approx(-200.0, abs=0.2)


def test_larger_image_tighter():
    img, px = synthetic_grid(2000, 200.0, sx=0.9995, sy=1.0012, shear=-0.0015, k=0.5 / 100.0 ** 3,
                             rotation_rad=0.6, noise=0.1)
    cal = fit_grid(img, px)
    _check(cal, 0.9995, 1.0012, -0.0015, 0.5 / 100.0 ** 3, tol_s=1e-5, tol_sh=2e-5, tol_k=0.01)
    assert cal.rotation_mrad == pytest.approx(600.0, abs=0.05)


def test_large_rotation_is_modulo_90_degrees():
    img, px = synthetic_grid(800, 100.0, rotation_rad=math.radians(70))
    cal = fit_grid(img, px)
    _check(cal, 1.0, 1.0, 0.0, 0.0)
    assert cal.rotation_mrad == pytest.approx(math.radians(70 - 90) * 1e3, abs=0.05)


def test_blank_and_noise_images_are_refused():
    rng = np.random.default_rng(1)
    with pytest.raises(BeamCalError):
        fit_grid(rng.standard_normal((800, 800)).astype(np.float32), 0.125)
    with pytest.raises(BeamCalError):
        fit_grid(np.zeros((800, 800), np.float32), 0.125)


def test_poor_fit_carries_result():
    img, px = synthetic_grid(800, 100.0, noise=1.0)
    with pytest.raises(BeamCalError) as e:
        fit_grid(img, px, max_rms_um=1e-6)
    assert isinstance(e.value.result, BeamCalibration)
    assert e.value.result.sx == pytest.approx(1.0, abs=1e-3)


S3 = 0.5 / 50.0 ** 3  # 0.5 µm at 50 µm
ALL_TERMS = (S3, -0.7 * S3, 0.3 * S3, 0.2 * S3, -0.4 * S3, 0.25 * S3, 0.15 * S3, -0.3 * S3)


@pytest.mark.parametrize("i", range(8))
def test_each_third_order_term_alone(i):
    """Every third-order term is fitted on equal footing: each alone (the spiral among them) is found,
    and nothing else."""
    c = [0.0] * 8
    c[i] = S3
    img, px = synthetic_grid(800, 100.0, sx=1.003, sy=0.997, shear=0.002, rotation_rad=0.3, cubic=c)
    cal = fit_grid(img, px)
    np.testing.assert_allclose(np.array(cal.cubic) / S3, np.array(c) / S3, atol=2e-3)
    _check(cal, 1.003, 0.997, 0.002, c[0] or 0.0, tol_k=2e-3)
    assert cal.rotation_mrad == pytest.approx(300.0, abs=0.05) and cal.rms_um < 0.005


def test_all_third_order_terms_and_the_residual():
    img, px = synthetic_grid(1000, 100.0, cubic=ALL_TERMS, **{**TRUE, "k": 0.0})
    cal = fit_grid(img, px)
    np.testing.assert_allclose(np.array(cal.cubic) / S3, np.array(ALL_TERMS) / S3, atol=2e-3)
    assert cal.shear == pytest.approx(TRUE["shear"], abs=5e-5)
    assert cal.residual_xy_um.shape == cal.residual_um.shape and len(cal.residual_um) > 100
    rms = float(np.sqrt(np.mean(np.sum(cal.residual_um ** 2, axis=1))))
    assert rms == pytest.approx(cal.rms_um, rel=0.2)
    names = [t[0] for t in cal.terms()]
    assert names[:2] == ["Radial", "Spiral"] and len(names) == 5
    assert cal.terms()[1][2] == pytest.approx(-0.7 * S3 * (100 / math.sqrt(2)) ** 3, abs=0.005)
    assert cal.max_distortion_um() > abs(cal.terms()[0][2])


def test_spiral_shows_as_residual_with_radial_only():
    """A spiral the radial-only model could not hold: now fitted, nothing left in the residual."""
    c = [0.0, S3] + [0.0] * 6
    img, px = synthetic_grid(800, 100.0, cubic=c)
    cal = fit_grid(img, px)
    assert cal.max_um < 0.01 and cal.cubic[1] == pytest.approx(S3, rel=2e-3)


def test_forward_inverse_round_trip():
    cal = BeamCalibration(sx=1.003, sy=0.997, shear=0.002, k=K_TEST, field_um=100.0)
    ang = np.linspace(0, 2 * np.pi, 37)
    full = BeamCalibration(sx=1.003, sy=0.997, shear=0.002, cubic=[4 * v for v in ALL_TERMS], field_um=100.0)
    for r in (1.0, 10.0, 50.0, 70.0):
        x = r * np.column_stack([np.cos(ang), np.sin(ang)])
        for c in (cal, full):
            back = c.to_xcs(c.to_bcs(x))
            assert np.linalg.norm(back - x, axis=1).max() < 1e-4  # < 0.1 nm
    assert cal.to_bcs([0.0, 0.0]).shape == (2,)
    np.testing.assert_allclose(cal.linear_to_xcs(cal.linear_to_bcs([3.0, -4.0])), [3.0, -4.0])
    assert cal.distortion_at(50.0) == pytest.approx(0.8)
    assert cal.edge_distortion_um() == pytest.approx(K_TEST * (100 / math.sqrt(2)) ** 3)
    assert "ppm" in cal.describe() and "spiral" in cal.describe()
    assert cal.cubic == (K_TEST,) + (0.0,) * 7  # k alone: the radial term


def test_identity():
    cal = BeamCalibration.identity()
    assert cal.is_identity
    np.testing.assert_array_equal(cal.L, np.eye(2))
    x = np.array([[12.0, -7.0], [0.5, 3.0]])
    np.testing.assert_array_equal(cal.to_bcs(x), x)
    np.testing.assert_array_equal(cal.to_xcs(x), x)
    assert not BeamCalibration(k=1e-9).is_identity
    assert not BeamCalibration(cubic=[0, 0, 0, 0, 0, 0, 0, 1e-9]).is_identity


class _Cond:
    def __init__(self, m):
        self.m = m

    def to_dict(self):
        return {"m": self.m}

    @classmethod
    def from_dict(cls, d):
        return cls(d["m"])


def test_dict_round_trip():
    cal = BeamCalibration(sx=1.001, sy=0.999, shear=1e-4, k=2e-7, rotation_mrad=12.0, shift_um=(0.1, 0.2),
                          rms_um=0.003, pitch_um=1.0, field_um=500.0, pixels=(5000, 5000), condition=_Cond(800),
                          position="grid", name="x800")
    d = json.loads(json.dumps(cal.to_dict()))
    back = BeamCalibration.from_dict(d, condition_from_dict=_Cond.from_dict)
    assert back.condition.m == 800
    for f in ("sx", "sy", "shear", "k", "shift_um", "pixels", "created", "position", "name", "field_um"):
        assert getattr(back, f) == getattr(cal, f)
    assert BeamCalibration.from_dict(d).condition == {"m": 800}
    # all terms and the residual; a calibration saved before the terms: k is radial, the id unchanged
    full = BeamCalibration(cubic=ALL_TERMS, residual_xy_um=[[1.0, 2.0]], residual_um=[[0.001, -0.002]])
    b2 = BeamCalibration.from_dict(json.loads(json.dumps(full.to_dict())))
    assert b2.cubic == pytest.approx(ALL_TERMS) and b2.residual_um.tolist() == [[0.001, -0.002]]
    old = {k: v for k, v in d.items() if k not in ("cubic", "residual_xy_um", "residual_um")}
    b3 = BeamCalibration.from_dict(old)
    assert b3.cubic == (2e-7,) + (0.0,) * 7 and b3.id == f"{cal.created}|1.001,0.999,0.0001,2e-07"
    cfg = BeamCalConfig(pitch_um=2.0, pixels=3000, position="cal")
    assert BeamCalConfig.from_dict(json.loads(json.dumps(cfg.to_dict()))) == cfg


class _FakeHw:
    def __init__(self, **kw):
        self.kw = kw
        self.calls = []

    def field_um(self):
        return 100.0

    def capture_image(self, width_um, px, frames, speed=None):
        self.calls.append((width_um, px, frames))
        return synthetic_grid(px, width_um, **self.kw)


def test_measure_beam_calibration():
    hw = _FakeHw(sx=1.002, sy=0.999, k=K_TEST)
    logs, images, checks = [], [], []
    cfg = BeamCalConfig(pixels=1000, frames=2, position="grid")
    cal = measure_beam_calibration(hw, cfg, condition="cond", log=logs.append, check=lambda: checks.append(1),
                                   on_image=lambda img, px: images.append(img.shape))
    assert hw.calls == [(100.0, 1000, 2)]
    assert images == [(1000, 1000)]
    assert cal.condition == "cond" and cal.position == "grid"
    _check(cal, 1.002, 0.999, 0.0, K_TEST)
    assert len(checks) >= 2 and any("beam calibration" in s for s in logs)


def test_measure_aborts_via_check():
    def stop():
        raise RuntimeError("stop")

    with pytest.raises(RuntimeError):
        measure_beam_calibration(_FakeHw(), BeamCalConfig(pixels=500), None, log=None, check=stop)


def test_second_order_terms_and_the_left_edge_left_out():
    """The second order (Δx, Δy ∝ x², x·y, y²) is fitted with the rest; the left 20 µm of the image (each line
    starts there, the deflection still settling) is left out of the fit and the residuals."""
    from easyebl.litho.beamcal import QUAD_TERMS, quad_displacement

    f, h = 100.0, 50.0
    quad = [-0.3 / h ** 2, 0.0, -0.04 / h ** 2, 0.0, -0.1 / h ** 2, 0.03 / h ** 2]  # nm at the edge: −300 … +30
    lin = dict(sx=1.002, sy=0.998, shear=0.01, k=0.2 / h ** 3)
    true = BeamCalibration(**lin, quad=quad, field_um=f)
    assert quad_displacement([[h, h]], quad)[0] == pytest.approx([-0.3 - 0.04, -0.1 + 0.03])
    u = np.linspace(-h + 20.0, h, 41)
    g = np.column_stack([a.ravel() for a in np.meshgrid(u, np.linspace(-h, h, 41))])

    def worst(cal):
        return float(np.max(np.hypot(*(cal.to_bcs(g) - true.to_bcs(g)).T)))

    img, px = synthetic_grid(1500, f, **lin, quad=quad, noise=0.05, seed=2)
    cal = fit_grid(img, px)
    assert [n for n, _ in cal.quad_terms()] == list(QUAD_TERMS)
    assert [d for _, d in cal.quad_terms()] == pytest.approx([d for _, d in true.quad_terms()], abs=0.003)
    assert worst(cal) < 0.003 and cal.rms_um < 0.001 and "second order" in cal.describe()
    assert np.abs(cal.to_bcs(cal.to_xcs(g)) - g).max() < 1e-6  # the writing direction: the exact inverse
    back = BeamCalibration.from_dict(json.loads(json.dumps(cal.to_dict())))
    assert back.quad == pytest.approx(cal.quad) and back.id == cal.id and np.allclose(back.to_bcs(g), cal.to_bcs(g))
    assert BeamCalibration.from_dict({"sx": 1.0}).quad == (0.0,) * 6  # saved before the second order

    # a line start that has not settled (the beam 2 µm behind at the left edge, settling over ≈ 2 µm)
    def lag(p):
        d = np.zeros_like(p)
        d[:, 0] = -2.0 * np.exp(-(p[:, 0] + h) / 2.0)
        return d

    img, px = synthetic_grid(1500, f, **lin, quad=quad, noise=0.05, seed=2, warp=lag)
    bent = fit_grid(img, px, skip_left_um=0.0)
    cal = fit_grid(img, px, skip_left_um=20.0)
    assert worst(bent) > 0.004 and worst(cal) < 0.003 and cal.rms_um < 0.001 < bent.max_um
    assert cal.skip_left_um == 20.0 and cal.residual_xy_um[:, 0].min() >= -h + 20.0
    assert cal.used < bent.used
    assert BeamCalConfig().skip_left_um == 20.0


def test_a_lattice_stretched_by_several_percent_is_fitted():
    """At low magnification the scan can be off by more than 5 % in one axis: still a grid, fitted."""
    img, px = synthetic_grid(1000, 100.0, sx=1.0, sy=0.94, rotation_rad=0.2)
    cal = fit_grid(img, px)
    _check(cal, 1.0, 0.94, 0.0, 0.0)
    img, px = synthetic_grid(1000, 100.0, sx=0.88, sy=1.0)
    _check(fit_grid(img, px), 0.88, 1.0, 0.0, 0.0)


def test_row_cubic_model_matches_the_full_model():
    """The demodulation fills each row from its cubic: the same values as the full model."""
    from easyebl.litho import beamcal as bc

    rng = np.random.default_rng(1)
    p = rng.normal(0, 1e-3, 20)
    p[0], p[1], p[2] = 0.3, 1.003, 0.997
    p[4:12] = rng.normal(0, 0.3, 8)
    p[12:14] = 0.3, -0.2
    p[14:20] = rng.normal(0, 0.3, 6)
    xs = (np.arange(3000) - 1499.5) * 0.1
    ys = (1499.5 - np.arange(0, 3000, 7))[:, None] * 0.1
    full = bc._model_cycles(p, xs[None, :], ys, 1.0, 212.0)
    rows = bc._model_rows(p, xs, ys, 1.0, 212.0)
    for a, b in zip(full, rows):
        assert np.abs(a - b).max() < 1e-9


def test_threaded_demodulation_gives_the_serial_fit(monkeypatch):
    from easyebl.litho import beamcal as bc

    img, px = synthetic_grid(600, 60.0, **TRUE, noise=0.05)
    monkeypatch.setattr(bc, "USE_JIT", False)  # the numpy fallback
    monkeypatch.setattr(bc, "DEMOD_THREADS", 1)
    serial = fit_grid(img, px)
    monkeypatch.setattr(bc, "DEMOD_THREADS", 8)
    monkeypatch.setattr(bc, "DEMOD_BLOCK", 600 * 16)  # many blocks
    threaded = fit_grid(img, px)
    for name in ("sx", "sy", "shear", "rotation_mrad", "rms_um"):
        assert getattr(threaded, name) == pytest.approx(getattr(serial, name), rel=1e-6, abs=1e-9)
    assert threaded.cubic == pytest.approx(serial.cubic, rel=1e-4, abs=1e-12)


def test_compiled_demodulation_gives_the_numpy_fit(monkeypatch):
    from easyebl.litho import _jit, beamcal as bc

    if not _jit.AVAILABLE:
        pytest.skip("numba not installed")
    img, px = synthetic_grid(600, 60.0, **TRUE, noise=0.05)
    monkeypatch.setattr(bc, "USE_JIT", False)
    plain = fit_grid(img, px)
    monkeypatch.setattr(bc, "USE_JIT", True)
    fast = fit_grid(img, px)
    for name in ("sx", "sy", "shear", "rotation_mrad", "rms_um"):
        assert getattr(fast, name) == pytest.approx(getattr(plain, name), rel=1e-6, abs=1e-9)
    assert fast.shift_um == pytest.approx(plain.shift_um, abs=1e-7)
    assert fast.cubic == pytest.approx(plain.cubic, rel=1e-4, abs=1e-12)


def test_model_jacobian_matches_finite_differences():
    from easyebl.litho import beamcal as bc

    rng = np.random.default_rng(2)
    p = rng.normal(0, 0.05, 20)
    p[0], p[1], p[2], p[3] = 0.3, 1.003, 0.997, 0.002
    x, y = rng.uniform(-250, 250, 300), rng.uniform(-250, 250, 300)
    jac = bc._model_jacobian(p, x, y, 1.0, 353.0)

    def f(q):
        return np.concatenate(bc._model_cycles(q, x, y, 1.0, 353.0))

    num = np.empty_like(jac)
    for j in range(p.size):
        h = 1e-6 * max(1.0, abs(p[j]))
        hi, lo = p.copy(), p.copy()
        hi[j] += h
        lo[j] -= h
        num[:, j] = (f(hi) - f(lo)) / (2 * h)
    assert np.abs(jac - num).max(axis=0) / np.abs(num).max(axis=0) == pytest.approx(0, abs=1e-6)
