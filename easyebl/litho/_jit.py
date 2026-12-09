"""Compiled (numba) loops for the litho fits; imported lazily — numba takes a moment to load, and the
first call of each loop compiles it (cached on disk afterwards).  :data:`AVAILABLE` is False without
numba: the callers then fall back to numpy."""
from __future__ import annotations

import math

import numpy as np

try:
    from numba import njit, prange

    AVAILABLE = True
except ImportError:  # pragma: no cover - numba is a dependency
    AVAILABLE = False

#: image columns per parallel task of :func:`demod_accumulate`
DEMOD_COLUMNS = 64

if AVAILABLE:

    @njit(parallel=True, cache=True)
    def demod_accumulate(img, mean, coef, t, gr, s_lo, s_hi, out):  # pragma: no cover - compiled
        """``out[2k + (0|1), s, col] += Σ_r gr[s, r]·(img[r, col] − mean)·(cos|sin)(−2π·frac Φ_k)``
        where ``Φ_k(r, col) = Σ_j coef[k, r, j]·t[col]^j`` (the row's cubic in *t*).  Only the rows
        ``s_lo[r] ≤ s < s_hi[r]`` (where ``gr[:, r]`` is not zero) are touched; the columns are split
        in blocks among the threads, so no two threads write the same element."""
        ny, nx = img.shape
        bw = DEMOD_COLUMNS
        nb = (nx + bw - 1) // bw
        two_pi = 2.0 * math.pi
        for b in prange(nb):
            c0 = b * bw
            w = min(nx, c0 + bw) - c0
            v = np.empty((4, bw))
            for r in range(ny):
                lo, hi = s_lo[r], s_hi[r]
                if hi <= lo:
                    continue
                for k in range(2):
                    a0, a1, a2, a3 = coef[k, r, 0], coef[k, r, 1], coef[k, r, 2], coef[k, r, 3]
                    for j in range(w):
                        tt = t[c0 + j]
                        m = ((a3 * tt + a2) * tt + a1) * tt + a0
                        ang = -two_pi * (m - math.floor(m))
                        val = img[r, c0 + j] - mean
                        v[2 * k, j] = math.cos(ang) * val
                        v[2 * k + 1, j] = math.sin(ang) * val
                for s in range(lo, hi):
                    g = gr[s, r]
                    for q in range(4):
                        for j in range(w):
                            out[q, s, c0 + j] += g * v[q, j]
