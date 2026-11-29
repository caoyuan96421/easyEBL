"""Chamberscope check of the live spectrum: light pile-up at the min. energy vs real X-ray spectra."""
import numpy as np
import pytest

from easyebl.eds import Spectrum
from easyebl.eds.analysis import chamberscope as cs
from easyebl.eds.analysis import chamberscope_suspected

from .eds_synth import spectrum_of

EMIN = 0.22  # default min. energy (DP5 slow threshold), just below C Kα


def _light(sp: Spectrum, cps: float, shape, emin: float = EMIN, seed: int = 7) -> Spectrum:
    """*sp* plus a chamberscope peak of *cps* counts/s starting at *emin* with profile *shape*(e − emin),
    cut off below *emin* like the slow threshold does."""
    e = sp.energies
    prof = np.where(e >= emin, shape(np.maximum(e - emin, 0.0)), 0.0)
    lam = prof / prof.sum() * cps * sp.real_time
    counts = np.where(e >= emin, sp.counts + np.random.default_rng(seed).poisson(lam), 0)
    return Spectrum(counts, sp.calibration, sp.real_time, sp.live_time, beam_kv=sp.beam_kv)


def _cut(sp: Spectrum, emin: float = EMIN) -> Spectrum:
    return Spectrum(np.where(sp.energies >= emin, sp.counts, 0), sp.calibration, sp.real_time, sp.live_time,
                    beam_kv=sp.beam_kv)


def _check(sp: Spectrum, emin: float = EMIN) -> bool:
    return chamberscope_suspected(sp.counts, sp.energies, sp.real_time, emin)


def _empty(seconds: float = 1.0) -> Spectrum:
    sp = spectrum_of({"Si": 1.0}, seconds=seconds, cps=1.0)
    return Spectrum(np.zeros_like(sp.counts), sp.calibration, seconds, seconds)


@pytest.mark.parametrize("width_kev", [0.4, 1.0, 3.0])
def test_broad_light_peak_with_beam_on_is_flagged(width_kev):
    """Slow speed: a broad pile-up hump from the cut-off on top of a real 20 kV spectrum (with HV on,
    the X-ray signal reaches E0 as well)."""
    sp = spectrum_of({"Fe": 0.7, "Cr": 0.2, "Ni": 0.1}, seconds=1.0, cps=5e3)
    lit = _light(sp, 30e3, lambda d: np.exp(-d / width_kev))
    assert lit.counts[lit.energies > 5.0].sum() > 0.1 * sp.counts.sum()  # bremsstrahlung up to E0 is there
    assert _check(lit)


def test_sharp_but_huge_light_peak_is_flagged():
    """Fast speed: the pile-up peak is only ~0.1 keV wide but arrives at hundreds of counts/s."""
    lit = _light(_empty(0.5), 500.0, lambda d: np.exp(-0.5 * (d / 0.04) ** 2))
    assert _check(lit)
    reach_ok = lit.counts[(lit.energies > EMIN + cs.CS_MIN_WIDTH_KEV)].sum() < 0.05 * lit.counts.sum()
    assert reach_ok  # it really is narrow: flagged by the rate alone


def test_weak_narrow_peak_at_the_cut_off_is_not_flagged():
    lit = _light(_empty(10.0), 40.0, lambda d: np.exp(-0.5 * (d / 0.04) ** 2))
    assert lit.counts.sum() > cs.CS_MIN_COUNTS and not _check(lit)


@pytest.mark.parametrize("comp,kv", [({"Fe": 0.7, "Cr": 0.2, "Ni": 0.1}, 20.0), ({"Si": 0.47, "O": 0.53}, 10.0),
                                     ({"C": 0.9, "O": 0.1}, 20.0), ({"C": 1.0}, 5.0)])
def test_normal_spectra_are_not_flagged(comp, kv):
    """Real spectra, including a carbon-rich one whose strong C Kα sits just above the cut-off."""
    sp = _cut(spectrum_of(comp, seconds=2.0, cps=20e3, beam_kv=kv))
    assert not _check(sp)


def test_too_few_counts_and_degenerate_input():
    lit = _light(_empty(1.0), cs.CS_MIN_COUNTS / 2, lambda d: np.exp(-d / 1.0))
    assert not _check(lit)
    assert not chamberscope_suspected([], [], 1.0, EMIN)
    assert not chamberscope_suspected([5, 5], [0.3, 0.31], 1.0, EMIN)
    # rate test needs a real time; a broad peak does not
    sharp = _light(_empty(0.5), 500.0, lambda d: np.exp(-0.5 * (d / 0.04) ** 2))
    assert not chamberscope_suspected(sharp.counts, sharp.energies, 0.0, EMIN)


def test_follows_the_min_energy():
    """The peak must start at the cut-off in use: the same light hump checked against a lower
    min. energy (with nothing below where the threshold really is) is not 'at the edge'."""
    lit = _light(_empty(1.0), 30e3, lambda d: np.exp(-d / 1.0), emin=0.5)
    assert _check(lit, emin=0.5)
    assert not _check(lit, emin=0.22)


@pytest.mark.parametrize("seed", range(8))
def test_short_noisy_live_updates_are_not_flagged(seed):
    """Live MCA deltas are short (0.25 s): Poisson noise near the cut-off must not look like light."""
    for comp, cps in (({"Fe": 1.0}, 2e3), ({"C": 0.9, "O": 0.1}, 20e3), ({"Si": 1.0}, 300.0)):
        assert not _check(_cut(spectrum_of(comp, seconds=0.25, cps=cps, seed=seed)))


def test_sharp_light_peak_in_one_short_live_update():
    lit = _light(_empty(0.25), 300.0, lambda d: np.exp(-0.5 * (d / 0.04) ** 2))
    assert _check(lit)
