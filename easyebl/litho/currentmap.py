"""The beam current across the field (*Map beam current*) and the dwell correction from it (no Qt).

A Measure beam current step with *Map beam current* reads the current in the Faraday cup at a grid
of points of the field (the cup moved there by the stage).  :class:`CurrentMap` holds those points
(scan µm from the field centre, XCS) and the current there against the step's reading at the field
centre.  The writer corrects each exposure point's dwell by it **after** compiling – the dwell in
whole samples from the dose, dose factor, nominal step and the measured (centre) current, the point
step scaled – as ``n' = max(1, round(n · I_centre / I(x, y)))``: whole samples (no fraction), the
point step and positions unchanged; fewer than the usual minimum of samples is accepted.

Between the points the map is interpolated linearly (a triangulation of the points); outside them
the nearest point's value is used.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

__all__ = ["CurrentMap"]


@dataclass
class CurrentMap:
    points_um: np.ndarray  # (N, 2) scan µm from the field centre (XCS)
    ratio: np.ndarray  # (N,) the current there ÷ the reference (the centre reading)
    reference_pa: float = 0.0  # the reference current (pA)
    field_um: float = 0.0  # the field it was measured in (µm; 0: not known)
    measured: str = ""  # when (ISO date and time)
    _interp: object = field(default=None, repr=False, compare=False)

    def __post_init__(self):
        self.points_um = np.atleast_2d(np.asarray(self.points_um, float)).reshape(-1, 2)
        self.ratio = np.asarray(self.ratio, float).ravel()
        if len(self.points_um) != len(self.ratio) or len(self.ratio) < 1:
            raise ValueError("a current map needs one ratio per point")
        if np.any(~np.isfinite(self.ratio)) or np.any(self.ratio <= 0):
            raise ValueError("a current map's currents must be positive")

    def at(self, pts) -> np.ndarray:
        """The current ÷ reference at the scan points *pts* (N, 2) µm."""
        from scipy.interpolate import LinearNDInterpolator, NearestNDInterpolator

        q = np.atleast_2d(np.asarray(pts, float)).reshape(-1, 2)
        if len(self.ratio) < 3:
            return np.full(len(q), float(np.mean(self.ratio)))
        if self._interp is None:
            try:
                lin = LinearNDInterpolator(self.points_um, self.ratio)
            except Exception:  # noqa: BLE001 - points on a line: nearest only
                lin = None
            self._interp = (lin, NearestNDInterpolator(self.points_um, self.ratio))
        lin, near = self._interp
        out = lin(q) if lin is not None else np.full(len(q), np.nan)
        bad = ~np.isfinite(out)
        if np.any(bad):
            out[bad] = near(q[bad])
        return out

    def covers(self, x: float, y: float) -> bool:
        """(x, y) lies between the measured points (outside: the nearest point's current is used)."""
        from scipy.spatial import Delaunay

        try:
            return bool(Delaunay(self.points_um).find_simplex([[float(x), float(y)]])[0] >= 0)
        except Exception:  # noqa: BLE001 - fewer than 3 points, or on a line
            return False

    def reference_from(self, current_pa: float, x: float, y: float) -> float:
        """The reference current (pA, where the map is 0 %) when *current_pa* was measured at (x, y): the map
        scaled so that it is *current_pa* there."""
        return float(current_pa) / float(self.at([[x, y]])[0])

    def correct_samples(self, pts, samples) -> np.ndarray:
        """Whole samples per point after the correction: ``max(1, round(n · I_ref / I(x, y)))`` (points
        with 0 samples stay 0)."""
        n = np.asarray(samples, np.int64)
        if not len(n):
            return n
        f = 1.0 / self.at(pts)
        return np.where(n > 0, np.maximum(1, np.rint(n * f)).astype(np.int64), 0)

    def spread(self) -> tuple:
        """(lowest, highest) current against the reference − 1 (e.g. (−0.06, 0.04))."""
        return float(np.min(self.ratio) - 1.0), float(np.max(self.ratio) - 1.0)

    def describe(self) -> str:
        lo, hi = self.spread()
        return f"map {100 * lo:+.1f} … {100 * hi:+.1f} % ({len(self.ratio)} points)"

    def to_dict(self) -> dict:
        """The relative map: the points and the current there in % against the reference (saved per field
        size in litho.json)."""
        return {"points_um": self.points_um.tolist(), "percent": [round(100.0 * (r - 1.0), 6) for r in self.ratio],
                "reference_pa": self.reference_pa, "field_um": self.field_um, "measured": self.measured}

    @classmethod
    def from_dict(cls, d: dict) -> "CurrentMap":
        ratio = ([1.0 + float(v) / 100.0 for v in d["percent"]] if "percent" in d else d["ratio"])
        return cls(d["points_um"], ratio, float(d.get("reference_pa", 0.0)), float(d.get("field_um", 0.0)),
                   str(d.get("measured", "")))
