"""The periodic error of the stage's X and Y drives (no Qt).

The encoders of the S-3000's X / Y read wrong by a few µm, the same way at every turn of the lead screw (1 mm):
*true − encoder* is a sum of waves of that period and its harmonics, measured in the SEM image (*Tool → Stage
periodic error…*, :mod:`easyebl.imaging.periodic`).  :class:`StageCorrection` converts between the encoder's
reading and the true position; :class:`~easyebl.microscope.stage.StageControl` applies it to every reading and every
target, so all positions in easyEBL are true ones.

It holds for positions reached as easyEBL ends every X / Y move – in +, by the approach distance: arriving in −
the play of the drive (about 10 – 25 µm) comes on top.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import math

__all__ = ["AxisCorrection", "StageCorrection", "CORRECTED_AXES"]

CORRECTED_AXES = ("X", "Y")
#: waves larger than this (µm, together) are refused: a mistake, not a drive's error
MAX_ERROR_UM = 50.0


@dataclass(frozen=True)
class AxisCorrection:
    """``true = encoder + Σ cos_k·cos(2π·encoder / period_k) + sin_k·sin(…)`` (µm)."""

    waves: tuple = ()  # ((period µm, cos µm, sin µm), …)

    def __post_init__(self):
        w = tuple((float(p), float(c), float(s)) for p, c, s in self.waves)
        if any(not all(math.isfinite(v) for v in k) or k[0] <= 0 for k in w):
            raise ValueError("the stage correction is not valid (a period must be positive)")
        if self._size(w) > MAX_ERROR_UM or sum(2 * math.pi * math.hypot(c, s) / p for p, c, s in w) > 0.5:
            raise ValueError("the stage correction is not valid (its waves are too large)")
        object.__setattr__(self, "waves", w)

    @staticmethod
    def _size(w) -> float:
        return sum(math.hypot(c, s) for _, c, s in w)

    def error(self, encoder: float) -> float:
        """True − encoder position (µm) where the encoder reads *encoder*."""
        e = 0.0
        for p, c, s in self.waves:
            a = 2.0 * math.pi * math.fmod(float(encoder), p) / p
            e += c * math.cos(a) + s * math.sin(a)
        return e

    def true(self, encoder: float) -> float:
        return float(encoder) + self.error(encoder)

    def encoder(self, true: float) -> float:
        """What the encoder reads at the true position *true*."""
        e = float(true)
        for _ in range(60):  # (the error changes slowly: each step leaves a few % of the last one)
            d = float(true) - self.true(e)
            e += d
            if abs(d) < 1e-6:
                break
        return e

    def largest_um(self) -> float:
        """The largest error over a period of the longest wave."""
        if not self.waves:
            return 0.0
        p = max(w[0] for w in self.waves)
        return max(abs(self.error(p * k / 400.0)) for k in range(400))


@dataclass(frozen=True)
class StageCorrection:
    """The corrections of X and Y; *measured*: when, *note*: from what."""

    axes: dict = field(default_factory=dict)  # {"X": AxisCorrection, "Y": …}
    measured: str = ""
    note: str = ""

    def __post_init__(self):
        if any(a not in CORRECTED_AXES for a in self.axes):
            raise ValueError("only X and Y are corrected")

    def __bool__(self) -> bool:
        return any(c.waves for c in self.axes.values())

    def true(self, axis: str, encoder: float) -> float:
        c = self.axes.get(axis)
        return float(encoder) if c is None else c.true(encoder)

    def encoder(self, axis: str, true: float) -> float:
        c = self.axes.get(axis)
        return float(true) if c is None else c.encoder(true)

    def describe(self) -> str:
        return ", ".join(f"{a} up to ±{c.largest_um():.1f} µm" for a, c in sorted(self.axes.items()) if c.waves) or "none"

    def to_dict(self) -> dict:
        return {"axes": {a: [list(w) for w in c.waves] for a, c in self.axes.items()}, "measured": self.measured,
                "note": self.note}

    @classmethod
    def from_dict(cls, d: dict | None) -> "StageCorrection":
        d = d or {}
        return cls({str(a): AxisCorrection(tuple(tuple(w) for w in v)) for a, v in (d.get("axes") or {}).items()},
                   str(d.get("measured") or ""), str(d.get("note") or ""))


def convert(axis: str, position: float, old: StageCorrection | None, new: StageCorrection | None) -> float:
    """A position noted with the correction *old* in use (None: none) as it reads with *new*: the same place."""
    e = position if old is None else old.encoder(axis, position)
    return float(e) if new is None else new.true(axis, e)
