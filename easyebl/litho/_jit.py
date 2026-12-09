"""Compiled (numba) loops for litho (the beam calibration fit, the writing order); imported lazily —
numba takes a moment to load, and the first call of each loop compiles it (cached on disk afterwards).
:data:`AVAILABLE` is False without numba: the callers then fall back to numpy / Python."""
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


    @njit(cache=True, inline="always")
    def _scan_cell(c, cnt, start, items, left, ent, cx, cy, bd, best):  # pragma: no cover - compiled
        """The nearest unused point of cell *c* if nearer than *bd* (ties: the lower index)."""
        if cnt[c] > 0:
            for k in range(start[c], start[c + 1]):
                p = items[k]
                if left[p]:
                    dx, dy = ent[p, 0] - cx, ent[p, 1] - cy
                    d = dx * dx + dy * dy
                    if d < bd or (d == bd and p < best):
                        bd, best = d, p
        return bd, best

    @njit(cache=True)
    def greedy_order(ent, ext, sx, sy):  # pragma: no cover - compiled
        """Least travel: from (*sx*, *sy*), always the unused entry point *ent* nearest the beam (the last
        one's exit *ext*), ties to the lower index.  A uniform grid of the unused points (about 2 a cell),
        searched ring by ring outwards until no nearer cell can be; rebuilt over what is left when a
        quarter of it is."""
        n = ent.shape[0]
        out = np.empty(n, np.int64)
        left = np.ones(n, np.bool_)
        cell_of = np.zeros(n, np.int64)
        cx, cy = sx, sy
        t = 0
        while t < n:
            idx = np.nonzero(left)[0]
            m = idx.size
            x0, x1, y0, y1 = np.inf, -np.inf, np.inf, -np.inf
            for p in idx:
                x0 = min(x0, ent[p, 0])
                x1 = max(x1, ent[p, 0])
                y0 = min(y0, ent[p, 1])
                y1 = max(y1, ent[p, 1])
            w, h = x1 - x0, y1 - y0
            ext_max = max(w, h)
            cs = math.sqrt(2.0 * w * h / m) if w > 0 and h > 0 else 0.0
            cs = max(cs, 2.0 * ext_max / m, 1e-9)
            gx = min(int(w / cs) + 1, 4 * m + 1)
            gy = min(int(h / cs) + 1, 4 * m + 1)
            while gx * gy > 4 * m + 16:  # a degenerate spread: coarser cells
                cs *= 1.5
                gx, gy = int(w / cs) + 1, int(h / cs) + 1
            nc = gx * gy
            cnt = np.zeros(nc, np.int64)
            for p in idx:
                i = min(int((ent[p, 0] - x0) / cs), gx - 1)
                j = min(int((ent[p, 1] - y0) / cs), gy - 1)
                c = j * gx + i
                cell_of[p] = c
                cnt[c] += 1
            start = np.zeros(nc + 1, np.int64)
            for c in range(nc):
                start[c + 1] = start[c] + cnt[c]
            fill = start[:-1].copy()
            items = np.empty(m, np.int64)
            for p in idx:  # increasing p: the items of a cell in index order
                items[fill[cell_of[p]]] = p
                fill[cell_of[p]] += 1
            remaining = m
            while t < n and not (remaining * 4 < m and m > 64):
                ci = int(math.floor((cx - x0) / cs))
                cj = int(math.floor((cy - y0) / cs))
                r = max(0, ci - (gx - 1), -ci, cj - (gy - 1), -cj)  # the first ring touching the grid
                best, bd = -1, np.inf
                while True:
                    ilo, ihi = max(ci - r, 0), min(ci + r, gx - 1)
                    jlo, jhi = max(cj - r, 0), min(cj + r, gy - 1)
                    for j in range(jlo, jhi + 1):
                        if j == cj - r or j == cj + r:  # the ring's bottom / top row: all its cells
                            for i in range(ilo, ihi + 1):
                                bd, best = _scan_cell(j * gx + i, cnt, start, items, left, ent, cx, cy, bd, best)
                        else:  # in between: the ring's left and right cells
                            if ci - r >= 0:
                                bd, best = _scan_cell(j * gx + ci - r, cnt, start, items, left, ent, cx, cy, bd,
                                                      best)
                            if ci + r <= gx - 1:
                                bd, best = _scan_cell(j * gx + ci + r, cnt, start, items, left, ent, cx, cy, bd,
                                                      best)
                    covers = ci - r <= 0 and ci + r >= gx - 1 and cj - r <= 0 and cj + r >= gy - 1
                    if best >= 0 and (covers or bd <= (r * cs) * (r * cs)):
                        break
                    r += 1
                left[best] = False
                cnt[cell_of[best]] -= 1
                remaining -= 1
                out[t] = best
                t += 1
                cx, cy = ext[best, 0], ext[best, 1]
        return out
