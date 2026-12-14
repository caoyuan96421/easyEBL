"""The X vibration spectrum of one SEM image (easyebl.imaging.vibration) on synthetic images."""
import numpy as np
import pytest
from scipy import ndimage

from easyebl.core import FieldCalibration
from easyebl.imaging.raster import RasterConfig, RasterPlan
from easyebl.imaging.vibration import VibrationError, analyze_vibration, blind_mains, line_timing

PX = 10.0  # nm
LEAD = 60e-6  # flyback and pre-line


def image(dwell, vib=(), nx=640, ny=480, noise=0.1, seed=1, shake_y=0.0, period=None):
    """A sample of random islands under a vibration along X ((Hz, nm), …): (image, line period)."""
    rng = np.random.default_rng(seed)
    s = ndimage.gaussian_filter(rng.normal(size=(ny + 60, nx + 60)), 4)
    s = ndimage.gaussian_filter((s > 0).astype(float), 1.2)
    L = period or nx * dwell + LEAD
    x = np.arange(nx)
    t = np.arange(ny)[:, None] * L + LEAD + x * dwell
    dx = sum((a / PX * np.sin(2 * np.pi * f * t + 0.7) for f, a in vib), np.zeros((ny, nx)))
    dy = shake_y / PX * np.sin(2 * np.pi * 23.0 * t)
    im = ndimage.map_coordinates(s, [np.arange(ny)[:, None] + 30 + dy, x + 30 + dx], order=1)
    return im + rng.normal(size=(ny, nx)) * noise, L


def analyze(dwell, vib=(), **kw):
    im, L = image(dwell, vib, **kw)
    return analyze_vibration(im, L, PX, dwell, LEAD)


def clear(s):
    return [p for p in s.peaks if not p.doubtful]


@pytest.mark.parametrize("dwell", [2e-6, 5e-6, 40e-6])  # mains: many lines per cycle … several cycles per line
def test_known_vibrations_are_measured(dwell):
    s = analyze(dwell, ((60.0, 10.0), (180.0, 4.0)))
    assert s.mains_hz == 60.0
    by = {p.mains: p for p in s.peaks if p.mains}
    assert by[1].freq_hz == pytest.approx(60.0, abs=0.3) and by[1].amplitude_nm == pytest.approx(10.0, rel=0.1)
    assert by[3].freq_hz == pytest.approx(180.0, abs=0.3) and by[3].amplitude_nm == pytest.approx(4.0, rel=0.15)
    assert len(clear(s)) == 2  # nothing made up


def test_a_vibration_off_the_mains_and_50_hz():
    s = analyze(5e-6, ((50.0, 6.0), (33.3, 5.0)))
    assert s.mains_hz == 50.0 and len(clear(s)) == 2
    other = next(p for p in clear(s) if not p.mains)
    assert other.freq_hz == pytest.approx(33.3, abs=0.4) and other.amplitude_nm == pytest.approx(5.0, rel=0.15)


@pytest.mark.parametrize("dwell", [2e-6, 5e-6, 40e-6])
def test_a_still_image_has_no_clear_peak(dwell):
    assert clear(analyze(dwell)) == []
    assert clear(analyze(dwell, shake_y=10.0)) == []  # a movement along Y is not taken for one along X


def test_amplitudes_hold_for_large_movements_and_noisy_images():
    s = analyze(40e-6, ((60.0, 50.0),))  # 5 pixels
    assert max(s.peaks, key=lambda p: p.amplitude_nm).amplitude_nm == pytest.approx(50.0, rel=0.1)
    s = analyze(5e-6, ((60.0, 10.0),), noise=1.0)  # noise above the contrast: found less, corrected
    assert s.gain < 0.95 and s.peaks[0].mains == 1
    assert s.peaks[0].amplitude_nm == pytest.approx(10.0, rel=0.2)


def test_images_that_cannot_be_analyzed():
    noise = np.random.default_rng(0).normal(size=(480, 640))
    with pytest.raises(VibrationError, match="only noise"):
        analyze_vibration(noise, 3.26e-3, PX, 5e-6)
    with pytest.raises(VibrationError, match="too small"):
        analyze_vibration(noise[:30], 3.26e-3, PX, 5e-6)
    with pytest.raises(VibrationError, match="blank"):
        analyze_vibration(np.ones((480, 640)), 3.26e-3, PX, 5e-6)


def test_mains_at_a_multiple_of_the_line_rate_is_blind():
    """60 Hz with exactly two cycles per line: every line is bent the same – said so, not shown as zero."""
    L = 2 / 60.0
    im, _ = image(50e-6, ((60.0, 10.0),), period=L)
    s = analyze_vibration(im, L, PX, 50e-6, LEAD)
    assert s.blind(60.0) and np.isnan(s.amplitude_nm[np.argmin(np.abs(s.freq_hz - 60.0))])
    assert 60.0 in blind_mains(L, 480, 60.0) and blind_mains(3.26e-3, 480, 60.0) == []


def test_the_line_timing_is_the_scans():
    cfg = RasterConfig(nx=320, ny=240, rate=2e6, dwell_s=5e-6, width_um=20.0)
    plan = RasterPlan(cfg, FieldCalibration(100, 10))
    period, first, dwell = line_timing(cfg)
    assert period * cfg.rate == pytest.approx(plan.line_len)
    assert first * cfg.rate == pytest.approx(plan.n_fb + plan.n_pre) and dwell * cfg.rate == plan.spp
