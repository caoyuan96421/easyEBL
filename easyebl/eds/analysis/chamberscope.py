"""Chamberscope check: is the live spectrum swamped by light from the chamber camera / IR LED?

When the chamberscope is left on, its photons pile up in the detector into one large peak that
starts right at the low-energy cut-off (the processor's min. energy) and reaches out to higher
energies. Depending on the shaping time, that peak is broad (≥ 200 eV at the fastest speed,
up to a few keV at slow speeds) or, when narrower, huge (hundreds of counts per second).
X-ray lines near the cut-off – C Kα at 0.277 keV with ~100 eV linewidth – rise from the cut-off
to their maximum and fall off within ~0.1 keV, so they fail at least one of the tests below.

The test is a few numpy operations on one spectrum and runs on every live update.
"""
from __future__ import annotations

import numpy as np

#: light smoothing of the counts before judging the peak shape (keV)
CS_SMOOTH_KEV = 0.03
#: "starts at the min. energy": within this distance above it, the (smoothed) counts rise to at
#: most CS_MAX_RISE × their value at the min. energy (C Kα from a 0.22 keV cut-off rises ~3–5×)
CS_RISE_WINDOW_KEV = 0.20
CS_MAX_RISE = 1.5
#: from the min. energy, the peak stays above half its starting height for at least this long: "broad" (keV)
CS_MIN_WIDTH_KEV = 0.20
#: …or the counts in that peak arrive at least this fast: "huge" (counts / s of real time)
CS_MIN_RATE_CPS = 100.0
#: fewer counts in that peak than this: no judgement (a live update of 0.25 s at 200 cps has 50)
CS_MIN_COUNTS = 50


def chamberscope_suspected(counts, energies, real_time_s: float, min_energy_kev: float) -> bool:
    """True when *counts* (per channel, at channel-centre *energies* in keV, collected over
    *real_time_s*) look like chamberscope light: a peak that starts at *min_energy_kev* – the
    counts are (near) their highest right at the cut-off – and that is either broad or very
    high-rate (see the module constants). X-ray signal elsewhere in the spectrum (HV on) does
    not matter."""
    c = np.asarray(counts, dtype=float)
    e = np.asarray(energies, dtype=float)
    n = min(len(c), len(e))
    if n < 3:
        return False
    c, e = c[:n], e[:n]
    sel = e >= float(min_energy_kev)
    if sel.sum() < 3:
        return False
    c, e = c[sel], e[sel]
    de = float(e[-1] - e[0]) / (len(e) - 1)
    if de <= 0:
        return False
    k = max(1, int(round(CS_SMOOTH_KEV / de)))
    if k > 1:
        pad = np.pad(c, (k // 2, k - 1 - k // 2), mode="edge")
        s = np.convolve(pad, np.full(k, 1.0 / k), mode="valid")
    else:
        s = c
    s0 = float(s[0])
    if s0 <= 0:
        return False
    d = e - e[0]
    if float(s[d <= CS_RISE_WINDOW_KEV].max()) > CS_MAX_RISE * s0:
        return False  # rises after the cut-off: a line (C Kα …) or the continuum, not light
    below = np.flatnonzero(s < s0 / 2)
    j = int(below[0]) if below.size else len(s)
    peak = float(c[:j].sum())
    if peak < CS_MIN_COUNTS:
        return False
    if float(d[j - 1]) + de >= CS_MIN_WIDTH_KEV:
        return True
    return real_time_s > 0 and peak / float(real_time_s) >= CS_MIN_RATE_CPS
