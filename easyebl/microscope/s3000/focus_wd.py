"""Working distance from the objective focus values and the accelerating voltage (Hitachi S-3000).

``WD n`` and ``FOCUS C`` / ``FOCUS F`` drive the same objective lens: writing ``WD n`` sets the
coarse focus from the SEM's own table and centres the fine focus (≈ 2048), and the ``WD`` readback
is that table read backwards from the focus, rounded to whole millimetres.  The fine focus weighs
:data:`FINE_WEIGHT` of a coarse count, so the lens is set by one number,

    x = FOCUS C + FINE_WEIGHT × FOCUS F

(:func:`effective_focus` is the same number counted from the centred fine focus, x − 167.0).

**The accelerating voltage.**  A faster beam needs a stronger lens: x goes with the square root of the
relativistically corrected voltage V* = V (1 + e V / 2 m c²) (:func:`lens_scale`, s = 1 at 30 kV):

    above 15 kV:     x(V, WD) = s(V) × x30(WD)
    15 kV and below: x(V, WD) = s(V) × (x30(WD) + D(V, WD))

x30 is the 30 kV table (:data:`WD_TABLE`) and D a smooth correction the SEM adds at low voltage
(+35 … −500 counts), interpolated in the measured rows of :mod:`.focus_kv_data`.  With HV off the SEM
keeps using its voltage setpoint.  When the voltage changes the SEM sets the focus anew by itself, for
the same WD.

:func:`wd_from_focus` gives the working distance to a few µm (at 30 kV 1 coarse count is ≈1 µm at 5 mm,
≈4 µm at 15 mm, ≈27 µm at 60 mm – 1/s times that at a lower voltage; 1 fine count ≈ 1/12 of it).

Measured on the S-3000:

* 2026-11-23, 30 kV: the table, ``WD n`` for n = 4…60 (``WD 3`` saturates at C 16383 / F 4095 and is
  left out); the readback steps n → n+1 fall at the midpoint between two table values (11 of them to
  0.002 mm rms, 0.007 mm max); FINE_WEIGHT from the shift of those steps with the fine value at 5, 15
  and 30 mm (0.0817, 0.0816, 0.0814); the coarse value is clamped at 5174 (below WD 60) by the SEM;
* 2026-12-12, 0.5–30 kV: ``WD n`` at 15 voltages.  At 17, 20 and 25 kV the square-root law holds to
  0.2 counts – which also gives FINE_WEIGHT = 0.0815 again, from the 167 counts of the centred fine
  focus.  D interpolated to 14, 8, 4 and 1.2 kV (not in the table) is within 0.3 counts, 5 µm of WD.
  The correction starts between 15.0 and 15.5 kV (taken as: above 15.0 kV none).

The reference is the SEM's own calibration (what it calls ``WD n``), not a sample of known height.
Assumed, not measured: the clamp of the coarse focus goes with the voltage like the table; below 0.5 kV
D stays at its 0.5 kV value.
"""
from __future__ import annotations

import functools
import math

import numpy as np

from .focus_kv_data import MEASURED, WDS

__all__ = ["FINE_WEIGHT", "FINE_CENTRE", "WD_TABLE", "KV_REF", "LOW_KV_MAX", "effective_focus", "lens_scale",
           "wd_from_focus", "focus_for_wd", "counts_per_mm", "coarse_min", "focus_kv", "kv_from_wd_readback",
           "WD_RANGE_MM", "COARSE_MIN"]

#: the voltage (kV) of WD_TABLE
KV_REF = 30.0
#: at this voltage (kV) and below the SEM adds the low-voltage correction D
LOW_KV_MAX = 15.0

#: one fine count in coarse counts
FINE_WEIGHT = 0.08155
#: the fine value ``WD n`` centres on
FINE_CENTRE = 2048
#: the SEM's range for ``WD n``
WD_RANGE_MM = (3, 60)
#: the SEM clamps the coarse focus here at 30 kV (beyond WD 60); other voltages: :func:`coarse_min`
COARSE_MIN = 5174

#: WD (mm) -> (FOCUS C, FOCUS F) the SEM sets for ``WD n`` at 30 kV (S-3000, measured 2026-11-23)
WD_TABLE: dict[int, tuple[int, int]] = {
    4: (16129, 2051), 5: (15221, 2044), 6: (14458, 2043), 7: (13805, 2050), 8: (13239, 2052),
    9: (12743, 2045), 10: (12302, 2052), 11: (11909, 2043), 12: (11554, 2045), 13: (11232, 2047),
    14: (10939, 2042), 15: (10670, 2042), 16: (10422, 2046), 17: (10193, 2047), 18: (9980, 2052),
    19: (9783, 2043), 20: (9598, 2046), 21: (9425, 2046), 22: (9262, 2052), 23: (9110, 2042),
    24: (8965, 2051), 25: (8829, 2048), 26: (8700, 2048), 27: (8578, 2044), 28: (8461, 2052),
    29: (8351, 2045), 30: (8245, 2051), 31: (8145, 2045), 32: (8049, 2043), 33: (7957, 2044),
    34: (7869, 2043), 35: (7784, 2049), 36: (7703, 2048), 37: (7625, 2050), 38: (7550, 2051),
    39: (7478, 2050), 40: (7409, 2046), 41: (7342, 2047), 42: (7277, 2051), 43: (7215, 2047),
    44: (7155, 2045), 45: (7097, 2042), 46: (7040, 2049), 47: (6986, 2043), 48: (6933, 2045),
    49: (6882, 2042), 50: (6832, 2046), 51: (6784, 2044), 52: (6737, 2046), 53: (6691, 2052),
    54: (6647, 2050), 55: (6604, 2050), 56: (6562, 2053), 57: (6522, 2046), 58: (6482, 2050),
    59: (6444, 2044), 60: (6406, 2049),
}


def effective_focus(coarse: float, fine: float) -> float:
    """The one number the lens is set by, in coarse counts (the fine focus counted from its centre)."""
    return float(coarse) + FINE_WEIGHT * (float(fine) - FINE_CENTRE)


_WD = np.array(sorted(WD_TABLE), float)
_EFF = np.array([effective_focus(*WD_TABLE[int(w)]) for w in _WD])  # 30 kV; falls as WD rises
#: the centred fine focus in coarse counts: x = effective focus + this
_FINE_OFFSET = FINE_WEIGHT * FINE_CENTRE


def _v_star(kv: float) -> float:
    """The relativistically corrected accelerating voltage (kV): V (1 + e V / 2 m c²)."""
    return kv * (1.0 + 0.978476e-3 * kv)


def _kv(kv) -> float:
    """A usable voltage (kV, to 0.01): *kv*, or 30 kV when it is not known."""
    try:
        v = float(kv)
    except (TypeError, ValueError):
        return KV_REF
    return round(min(max(v, 0.3), KV_REF), 2) if math.isfinite(v) and v > 0 else KV_REF


def lens_scale(kv) -> float:
    """The lens setting at *kv* relative to 30 kV: √(V* / V*(30 kV))."""
    v = _kv(kv)
    return 1.0 if v == KV_REF else math.sqrt(_v_star(v) / _v_star(KV_REF))


@functools.lru_cache(maxsize=1)
def _low_kv_correction():
    """D (30 kV counts) at each of _WD as a function of :func:`lens_scale` (cubic spline through the
    measured voltages up to LOW_KV_MAX)."""
    from scipy.interpolate import CubicSpline, PchipInterpolator

    x = {v: np.array([effective_focus(*cf) for cf in row]) + _FINE_OFFSET for v, row in MEASURED.items()}
    kvs = sorted(v for v in MEASURED if v <= LOW_KV_MAX)
    d = [PchipInterpolator(WDS, x[v] / lens_scale(v) - x[KV_REF])(_WD) for v in kvs]
    s = [lens_scale(v) for v in kvs]
    return CubicSpline(s, np.array(d)), s[0]


@functools.lru_cache(maxsize=64)
def _table(kv: float):
    """``(effective focus at _WD, focus -> WD, WD -> focus)`` at the voltage *kv* (from :func:`_kv`)."""
    from scipy.interpolate import PchipInterpolator

    if kv == KV_REF:
        eff = _EFF
    else:
        x = _EFF + _FINE_OFFSET
        if kv <= LOW_KV_MAX:
            d, s_min = _low_kv_correction()
            x = x + d(max(lens_scale(kv), s_min))
        eff = lens_scale(kv) * x - _FINE_OFFSET
    return eff, PchipInterpolator(eff[::-1], _WD[::-1]), PchipInterpolator(_WD, eff)


def wd_from_focus(coarse: float, fine: float, kv: float | None = None) -> float:
    """Working distance (mm) for the focus values at the accelerating voltage *kv* (None: 30 kV),
    within :data:`WD_RANGE_MM`.

    Monotone cubic interpolation of the table; beyond it (WD < 4 or > 60) the end slope
    is extended and the result held to the SEM's 3–60 mm."""
    eff, to_wd, _ = _table(_kv(kv))
    e = effective_focus(coarse, fine)
    if eff[-1] <= e <= eff[0]:
        wd = float(to_wd(e))
    elif e > eff[0]:  # nearer than WD 4
        wd = _WD[0] + (e - eff[0]) * (_WD[1] - _WD[0]) / (eff[1] - eff[0])
    else:  # farther than WD 60
        wd = _WD[-1] + (e - eff[-1]) * (_WD[-1] - _WD[-2]) / (eff[-1] - eff[-2])
    return float(min(max(wd, WD_RANGE_MM[0]), WD_RANGE_MM[1]))


def focus_for_wd(wd_mm: float, kv: float | None = None) -> tuple[int, int]:
    """(FOCUS C, FOCUS F) for a working distance within the table (4–60 mm) at the accelerating voltage
    *kv* (None: 30 kV): the coarse value the SEM would use, the remainder in fine counts."""
    wd = float(min(max(wd_mm, _WD[0]), _WD[-1]))
    e = float(_table(_kv(kv))[2](wd))
    c = int(round(e))
    f = int(round(FINE_CENTRE + (e - c) / FINE_WEIGHT))
    return c, f


def counts_per_mm(wd_mm: float, kv: float | None = None) -> float:
    """Coarse focus counts per mm of WD at *wd_mm* and *kv* (the table's slope, > 0)."""
    wd = min(max(float(wd_mm), _WD[0] + 0.05), _WD[-1] - 0.05)
    to_focus = _table(_kv(kv))[2]
    return float(abs(to_focus(wd - 0.05) - to_focus(wd + 0.05)) / 0.1)


def coarse_min(kv: float | None = None) -> int:
    """The lowest coarse focus at *kv*: the SEM's clamp at 30 kV, scaled like the lens (the scaling
    of the clamp is an assumption: it is always beyond WD 60)."""
    return max(0, int(lens_scale(kv) * (COARSE_MIN + _FINE_OFFSET) - _FINE_OFFSET))


def focus_kv(sem) -> float:
    """The accelerating voltage the focus of *sem* (a SEM control) belongs to: HV's, the setpoint while
    it is off; 30 kV when neither is known."""
    st = getattr(sem, "state", None) or {}
    return _kv(st.get("hv_setpoint_kv") or st.get("hv_kv"))


def kv_from_wd_readback(coarse: float, fine: float, wd_mm: float) -> float | None:
    """The voltage setpoint from the SEM's own ``WD`` readback (whole mm) and its focus – with HV off
    ``R HV`` says only OFF.  Several voltages fit a rounded WD: 30 kV if it does, else a multiple of 5,
    else whole kV, else the closest 0.1 kV; the WD computed with it agrees with the SEM's.  None: none
    does (a readback at the ends of the range says nothing)."""
    if not WD_RANGE_MM[0] < wd_mm < WD_RANGE_MM[1]:
        return None

    def off(v):
        return abs(wd_from_focus(coarse, fine, v) - wd_mm)

    for grid in ([KV_REF], [25.0, 20.0, 15.0, 10.0, 5.0], [float(v) for v in range(1, 30)],
                 [v / 10.0 for v in range(5, 300)]):
        v = min(grid, key=off)
        if off(v) <= 0.55:  # the SEM rounds
            return v
    return None
