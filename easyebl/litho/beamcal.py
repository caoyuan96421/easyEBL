"""Beam calibration: the scanner → beam map from one image of a square calibration grid (no Qt).

Coordinates
-----------
* **XCS** – scanner coordinates: the nominal µm of the scan (deflection volts ÷ V/µm), i.e. the
  coordinates of the image pixels.  Origin at the field centre, +x along the image columns, +y
  *up*: image rows run down, so row 0 is the top.  Pixel ``(r, c)`` of an ``ny × nx`` image with
  pixel size ``(px, py)`` sits at ``x = (c − (nx−1)/2)·px``, ``y = ((ny−1)/2 − r)·py``.
* **BCS** – true µm of the beam on the sample, along the scan axes, same origin.

Model
-----
::

    bcs = D(L · xcs),   D(q) = q + C(q),   L = [[sx, sh], [0, sy]]   (sx, sy > 0)

``L`` holds the scale of each scan axis and the shear (non-orthogonality) – a rotation is not part
of it (BCS is along the scan axes by definition).  ``C`` is the **general third-order distortion**:
every cubic term of both components, 8 coefficients (1/µm²).  With ``z = q_x + i·q_y``::

    C(z) = c₁·z·|z|² + c₂·z̄·|z|² + c₃·z³ + c₄·z̄³      (c₁ … c₄ complex)

* ``Re c₁`` = ``k``: **radial** (pincushion for k > 0, barrel for k < 0);
* ``Im c₁``: **spiral** – a rotation growing with r² (anisotropic distortion);
* ``c₂``, ``c₃``: the two **2-fold** terms (the field stretched differently along two axes, ∝ r²);
* ``c₄``: the **4-fold** term (square-symmetric).

Only ``c₁`` is the same in any rotated frame; the others are along the scan axes.  :attr:`cubic`
stores ``(Re c₁, Im c₁, Re c₂, Im c₂, Re c₃, Im c₃, Re c₄, Im c₄)``.

``Q`` is the **second order** along the scan axes (an even error a symmetric deflection would not
have – amplifier non-linearity, a lag that bends the line), 6 coefficients (1/µm)::

    Q(q) = (e₁·x² + e₂·x·y + e₃·y²,  f₁·x² + f₂·x·y + f₃·y²)

stored in :attr:`BeamCalibration.quad` as ``(e₁, e₂, e₃, f₁, f₂, f₃)``.  So ``D(q) = q + Q(q) +
C(q)``.  The writing direction inverts ``D`` by fixed-point iteration (``q ← b − Q(q) − C(q)``, until it moves less than 10⁻⁷ µm, at most 30
steps: the error shrinks by ≈ 3|c|r² per step, a few steps for a percent of distortion)::

    xcs = L⁻¹ · D⁻¹(b)

Measurement
-----------
One ultra-high-resolution image (e.g. 5000² px over the full field) of a grid with a known square
pitch (lines or squares: only a 2-D periodic square lattice is assumed).  The grid lies at an
unknown rotation θ and shift ``s``: in the grid's own frame ``u = R(−θ)·(bcs − s)`` the lattice
sites are at ``u = pitch·(n, m)`` (for the synthetic "lines": the line centres).  θ and ``s`` are
nuisance parameters, fitted and reported only as info (θ modulo 90°, in (−45°, 45°]; ``s``
modulo the lattice).

1. the two fundamental lattice peaks from a windowed FFT of the central part (g1 ≈ +x, g2 ≈ +y);
2. per fundamental, complex demodulation ``img·exp(−2πi·Φ(x))`` with a carrier phase Φ, a
   Gaussian low-pass of ``filter_periods`` periods and subsampling on a coarse grid (done as two
   small matrix products per row chunk, float32/complex64), giving the lattice phase there;
3. least-squares fit of ``Φ_i/2π = e_iᵀ·R(−θ)·D(L·x)/pitch + c_i`` – θ, sx, sy, shear, all 8
   third-order and 6 second-order coefficients (scaled alike by the image half-diagonal) and the two
   offsets – started
   from the coarse lattice ``W = R(−θ)·L`` (QR);
4. two more passes with the fitted (non-linear) model as carrier: the remaining phase is then
   small and flat, so the low-pass does not bias it (a chirped carrier would bias the scale by
   ≈ 4·k·σ²) and no unwrapping is needed.

The first *skip_left_um* (20 µm) from the image's left edge are left out of the fit and of
everything reported (rms, worst residual, the residual map): every line starts there right after
the flyback, while the deflection is still settling – an error of the image, not of the beam.

The fit's residual at each point (measured − fitted, µm in BCS) is kept with the result
(:attr:`BeamCalibration.residual_xy_um` / :attr:`~BeamCalibration.residual_um`).
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields
from datetime import datetime
import math
from typing import Callable

import numpy as np

__all__ = ["BeamCalError", "BeamCalibration", "BeamCalConfig", "fit_grid", "synthetic_grid",
           "measure_beam_calibration", "cubic_displacement", "quad_displacement", "CUBIC_TERMS",
           "QUAD_TERMS"]

_FFT_CROP = 2048  # px: the central part used for the coarse lattice
_PEAK_SNR = 12.0  # fundamental / median spectrum in the search annulus
_SQUARE_TOL = 0.25  # |g2| / |g1| within ±25 % (as far as the peak search looks: 0.75 … 1.33 × the pitch)
_ORTHO_TOL = 0.08  # rad: angle between g1 and g2 within 90° ± this
_REFINE_PASSES = 2
_INVERSE_STEPS = 30
_INVERSE_TOL_UM = 1e-7
_RESIDUAL_POINTS = 2500  # at most this many fit residuals are kept with a result

#: the third-order terms: (name, what it is, indices into :attr:`BeamCalibration.cubic`)
CUBIC_TERMS = (
    ("Radial", "pincushion (+) / barrel (−)", (0,)),
    ("Spiral", "rotation ∝ r² (+: anticlockwise)", (1,)),
    ("2-fold z̄·|z|²", "anisotropic stretch ∝ r²", (2, 3)),
    ("2-fold z³", "anisotropic stretch ∝ r²", (4, 5)),
    ("4-fold z̄³", "square-symmetric", (6, 7)),
)


#: the second-order terms, in the order of :attr:`BeamCalibration.quad`
QUAD_TERMS = ("Δx ∝ x²", "Δx ∝ x·y", "Δx ∝ y²", "Δy ∝ x²", "Δy ∝ x·y", "Δy ∝ y²")


def quad_displacement(q, quad) -> np.ndarray:
    """``Q(q)``: the second-order displacement (µm) at *q* (…, 2) µm for the 6 coefficients *quad*
    (1/µm, see the module docstring)."""
    q = np.asarray(q, float)
    e = np.asarray(quad, float)
    x, y = q[..., 0], q[..., 1]
    xx, xy, yy = x * x, x * y, y * y
    return np.stack([e[0] * xx + e[1] * xy + e[2] * yy, e[3] * xx + e[4] * xy + e[5] * yy], axis=-1)


def cubic_displacement(q, cubic) -> np.ndarray:
    """``C(q)``: the third-order displacement (µm) at *q* (…, 2) µm for the 8 coefficients *cubic*
    (see the module docstring)."""
    q = np.asarray(q, float)
    c = np.asarray(cubic, float)
    z = q[..., 0] + 1j * q[..., 1]
    zc = np.conj(z)
    r2 = (z * zc).real
    d = (complex(c[0], c[1]) * z + complex(c[2], c[3]) * zc) * r2 + complex(c[4], c[5]) * z ** 3 \
        + complex(c[6], c[7]) * zc ** 3
    return np.stack([d.real, d.imag], axis=-1)


class BeamCalError(RuntimeError):
    """A calibration that failed; *result* holds what was measured when the fit was refused."""

    def __init__(self, message: str, result: "BeamCalibration | None" = None):
        super().__init__(message)
        self.result = result


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


@dataclass
class BeamCalibration:
    """``bcs = D(L·xcs)`` with ``L = [[sx, shear], [0, sy]]``, ``D(q) = q + Q(q) + C(q)`` (the
    second-order terms, :attr:`quad` – zeros in calibrations saved before them; all third-order terms,
    :attr:`cubic`; ``k`` is its radial part – given alone, as in calibrations saved before the other
    terms, it is the whole third order)."""

    sx: float = 1.0
    sy: float = 1.0
    shear: float = 0.0
    k: float = 0.0  # 1/µm²: the radial term (= cubic[0])
    cubic: tuple | None = None  # (Re c1, Im c1, Re c2, Im c2, Re c3, Im c3, Re c4, Im c4), 1/µm² (None: k only)
    quad: tuple | None = None  # second order (e1, e2, e3, f1, f2, f3), 1/µm (None: zeros)
    skip_left_um: float = 0.0  # the strip at the image's left edge left out of the fit
    # info
    rotation_mrad: float = 0.0  # grid rotation (nuisance, modulo 90°)
    shift_um: tuple = (0.0, 0.0)  # grid shift in BCS (nuisance, modulo the lattice)
    rms_um: float = 0.0  # fit residual
    max_um: float = 0.0
    pitch_um: float = 0.0
    field_um: float = 0.0  # image width (XCS µm)
    pixels: tuple = (0, 0)  # (nx, ny)
    used: float = 0.0  # fraction of the image area that went into the fit
    condition: object = None  # set by the caller
    created: str = field(default_factory=_now)
    position: object = None
    name: str = ""
    typed: bool = False  # typed or edited in Field sizes… (not as measured)
    #: the fit's residual (measured − fitted beam position, BCS µm) at XCS points (N, 2) each; None: not known
    residual_xy_um: object = field(default=None, repr=False, compare=False)
    residual_um: object = field(default=None, repr=False, compare=False)

    def __post_init__(self):
        if self.cubic is None:
            c = [float(self.k)] + [0.0] * 7
        else:
            c = [float(v) for v in self.cubic][:8]
            c += [0.0] * (8 - len(c))
        self.cubic = tuple(c)
        self.k = c[0]
        e = [float(v) for v in (self.quad or ())][:6]
        self.quad = tuple(e + [0.0] * (6 - len(e)))
        for name in ("residual_xy_um", "residual_um"):
            v = getattr(self, name)
            if v is not None:
                setattr(self, name, np.asarray(v, float).reshape(-1, 2))

    # ------------------------------------------------------------------ the map
    @property
    def L(self) -> np.ndarray:
        return np.array([[self.sx, self.shear], [0.0, self.sy]], float)

    @property
    def id(self) -> str:
        """Identifies this calibration (a field calibration records the one it was measured through)."""
        s = f"{self.created}|{self.sx:.9g},{self.sy:.9g},{self.shear:.9g},{self.k:.6g}"
        if any(self.cubic[1:]):
            s += "," + ",".join(f"{v:.6g}" for v in self.cubic[1:])
        if any(self.quad):
            s += "|q" + ",".join(f"{v:.6g}" for v in self.quad)
        return s

    @classmethod
    def identity(cls) -> "BeamCalibration":
        return cls()

    @property
    def is_identity(self) -> bool:
        return (self.sx == 1.0 and self.sy == 1.0 and self.shear == 0.0 and not any(self.cubic)
                and not any(self.quad))

    @property
    def _distorted(self) -> bool:
        return any(self.cubic) or any(self.quad)

    def _displacement(self, q) -> np.ndarray:
        """``Q(q) + C(q)`` (µm)."""
        d = cubic_displacement(q, self.cubic)
        return d + quad_displacement(q, self.quad) if any(self.quad) else d

    def to_bcs(self, xcs) -> np.ndarray:
        """Exact forward map, (2,) or (N, 2) µm."""
        x = np.asarray(xcs, float)
        q = x @ self.L.T
        if not self._distorted:
            return q
        return q + self._displacement(q)

    def to_xcs(self, bcs) -> np.ndarray:
        """Inverse: ``L⁻¹·D⁻¹(b)``, ``D⁻¹`` by fixed-point iteration ``q ← b − Q(q) − C(q)``, (2,) or
        (N, 2) µm."""
        b = np.asarray(bcs, float)
        q = b
        if self._distorted:
            for _ in range(_INVERSE_STEPS):
                nq = b - self._displacement(q)
                done = not nq.size or float(np.max(np.abs(nq - q))) < _INVERSE_TOL_UM
                q = nq
                if done:
                    break
        return q @ np.linalg.inv(self.L).T

    def distortion(self, xcs) -> np.ndarray:
        """The distortion only: ``Q(L·xcs) + C(L·xcs)`` (µm), (2,) or (N, 2)."""
        q = np.asarray(xcs, float) @ self.L.T
        return self._displacement(q)

    def linear_to_bcs(self, v) -> np.ndarray:
        """``L·v`` only (shift vectors)."""
        return np.asarray(v, float) @ self.L.T

    def linear_to_xcs(self, v) -> np.ndarray:
        """``L⁻¹·v`` only (shift vectors)."""
        return np.asarray(v, float) @ np.linalg.inv(self.L).T

    def distortion_at(self, r_um) -> np.ndarray | float:
        """Radial displacement ``k·r³`` (µm) at radius *r_um*."""
        r = np.asarray(r_um, float)
        out = self.k * r ** 3
        return float(out) if out.ndim == 0 else out

    def edge_distortion_um(self) -> float:
        """The radial distortion at the field corner (radius field/√2)."""
        return float(self.distortion_at(self.field_um / math.sqrt(2.0)))

    def max_distortion_um(self, field_um: float | None = None) -> float:
        """The largest distortion (second and third order) over the field (*field_um* square, default
        the calibration's), µm (0 without a field)."""
        f = float(self.field_um if field_um is None else field_um)
        if f <= 0 or not self._distorted:
            return 0.0
        u = np.linspace(-f / 2, f / 2, 41)
        gx, gy = np.meshgrid(u, u)
        d = self.distortion(np.column_stack([gx.ravel(), gy.ravel()]))
        return float(np.max(np.hypot(d[:, 0], d[:, 1])))

    def terms(self, field_um: float | None = None) -> list:
        """[(name, note, displacement at the field corner µm, direction °)] of each third-order term
        (:data:`CUBIC_TERMS`): radial and spiral signed (direction None), the others their size and
        coefficient angle."""
        f = float(self.field_um if field_um is None else field_um)
        r3 = (f / math.sqrt(2.0)) ** 3 if f > 0 else 1.0
        out = []
        for name, note, idx in CUBIC_TERMS:
            if len(idx) == 1:
                out.append((name, note, self.cubic[idx[0]] * r3, None))
            else:
                re, im = self.cubic[idx[0]], self.cubic[idx[1]]
                out.append((name, note, math.hypot(re, im) * r3, math.degrees(math.atan2(im, re))))
        return out

    def quad_terms(self, field_um: float | None = None) -> list:
        """[(name, displacement µm at the field's edge)] of each second-order term (:data:`QUAD_TERMS`; the
        edge: half the field from the centre – x·y at the corner)."""
        f = float(self.field_um if field_um is None else field_um)
        h2 = (f / 2.0) ** 2 if f > 0 else 1.0
        return [(n, v * h2) for n, v in zip(QUAD_TERMS, self.quad)]

    def describe(self) -> str:
        if self.is_identity and not self.typed:
            return "identity (no beam calibration)"
        text = (f"sx {(self.sx - 1) * 1e6:+.0f} ppm, sy {(self.sy - 1) * 1e6:+.0f} ppm, "
                f"shear {self.shear * 1e3:+.3f} mrad, ")
        if self.field_um:
            t = self.terms()
            q2 = max((abs(d) for _, d in self.quad_terms()), default=0.0)
            text += (f"distortion ≤ {self.max_distortion_um() * 1e3:.0f} nm (radial {t[0][2] * 1e3:+.0f}, "
                     f"spiral {t[1][2] * 1e3:+.0f} nm at the corner"
                     + (f"; second order ≤ {q2 * 1e3:.0f} nm at the edge" if q2 else "") + ")")
        else:
            text += f"k {self.k:.3g} µm⁻²" + (", other third-order terms" if any(self.cubic[1:]) else "")
        if self.typed:
            return text + " (typed)"
        if self.rms_um:
            text += f", rms {self.rms_um * 1e3:.1f} nm"
        return text

    # ------------------------------------------------------------------ storage
    def to_dict(self) -> dict:
        d = {f.name: getattr(self, f.name) for f in fields(self)}
        d["shift_um"] = [float(v) for v in self.shift_um]
        d["pixels"] = [int(v) for v in self.pixels]
        d["cubic"] = [float(v) for v in self.cubic]
        d["quad"] = [float(v) for v in self.quad]
        for key in ("residual_xy_um", "residual_um"):
            v = d[key]
            d[key] = None if v is None else np.round(np.asarray(v, float), 5).tolist()
        for key in ("condition", "position"):
            v = d[key]
            if hasattr(v, "to_dict"):
                d[key] = v.to_dict()
            elif isinstance(v, tuple):
                d[key] = list(v)
        return d

    @classmethod
    def from_dict(cls, d: dict | None, condition_from_dict: Callable | None = None) -> "BeamCalibration":
        d = dict(d or {})
        known = {f.name for f in fields(cls)}
        d = {k: v for k, v in d.items() if k in known}
        if "shift_um" in d:
            d["shift_um"] = tuple(float(v) for v in d["shift_um"])
        if "pixels" in d:
            d["pixels"] = tuple(int(v) for v in d["pixels"])
        if condition_from_dict is not None and d.get("condition") is not None:
            d["condition"] = condition_from_dict(d["condition"])
        return cls(**d)


@dataclass
class BeamCalConfig:
    """How to calibrate (kept per field size: Field sizes… → Beam calibration setting…)."""

    pitch_um: float = 1.0
    pixels: int = 5000  # image: pixels × pixels
    #: the image's width ÷ the field's: below 1 when the grid sample is smaller than the field (the fit is
    #: extrapolated to the rest of the field)
    image_fraction: float = 1.0
    frames: int = 1
    speed: str = "Fast 2"  # the image's scan speed (easyEBL's presets: BEAMCAL_SPEEDS)
    max_rms_um: float = 0.05  # a fit worse than this (rms) is refused
    position: str = ""  # named stage position of the calibration grid
    filter_periods: float = 3.0  # low-pass sigma, in grid periods
    #: before the image: zoom to *focus_magnification* at the grid, auto focus and auto stigmation; then Z moved
    #: until the focus is at the chips' WD, focused again at every try by auto focus near the present WD.
    #: By hand when they fail, or without *auto_focus*; after *focus_iterations* tries the user is asked
    focus_magnification: int = 10000
    focus_iterations: int = 6
    auto_focus: bool = True
    #: the strip at the image's left edge left out of the fit (each line starts there, the deflection
    #: still settling after the flyback)
    skip_left_um: float = 20.0

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict | None) -> "BeamCalConfig":
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in (d or {}).items() if k in known})


#: the scan speeds the beam calibration image can be taken at
BEAMCAL_SPEEDS = ("Fast 1", "Fast 2", "Slow 1", "Slow 2", "Slow 3")


def image_time_s(pixels: int, frames: int, speed: str) -> float:
    """About how long a pixels × pixels image takes at scan speed *speed* (s)."""
    from ..imaging.engine.settings import speed_by_name

    sp = speed_by_name(speed)
    n = int(pixels)
    return int(frames) * (n * (n * sp.dwell_s + sp.preline_s + sp.flyback_s) + sp.frame_settle_s)


# ====================================================================== helpers
def _pixel_pair(pixel_um) -> tuple[float, float]:
    p = np.atleast_1d(np.asarray(pixel_um, float)).ravel()
    px, py = (float(p[0]), float(p[0])) if p.size == 1 else (float(p[0]), float(p[1]))
    if px <= 0 or py <= 0:
        raise BeamCalError("the pixel size must be positive")
    return px, py


# fit parameters: θ, sx, sy, shear, the 8 third-order coefficients × r0², the 2 offsets (cycles), the 6
# second-order coefficients × r0
_P_CUBIC = slice(4, 12)
_P_OFFSET = slice(12, 14)
_P_QUAD = slice(14, 20)


def _model_cycles(params, x, y, pitch: float, r0: float):
    """Lattice phase (cycles) of both fundamentals at XCS points *x*, *y* (broadcastable):
    ``R(−θ)·D(L·x)/pitch + c``; the third-order coefficients scaled by *r0*."""
    th, sx, sy, sh = params[0], params[1], params[2], params[3]
    p = params[_P_CUBIC]
    z = (sx * x + sh * y) + 1j * (sy * y + 0.0 * x)
    zn = z / r0
    znc = np.conj(zn)
    r2 = (zn * znc).real
    d = ((complex(p[0], p[1]) * zn + complex(p[2], p[3]) * znc) * r2 + complex(p[4], p[5]) * zn ** 3
         + complex(p[6], p[7]) * znc ** 3)
    e = params[_P_QUAD]
    xn, yn = zn.real, zn.imag
    xx, xy, yy = xn * xn, xn * yn, yn * yn
    d = d + (e[0] * xx + e[1] * xy + e[2] * yy) + 1j * (e[3] * xx + e[4] * xy + e[5] * yy)
    u = (z + d * r0) * complex(math.cos(th), -math.sin(th))
    return u.real / pitch + params[12], u.imag / pitch + params[13]


def _gauss_matrix(n: int, centres: np.ndarray, sigma: float) -> np.ndarray:
    """(len(centres), n) normalised Gaussian weights, truncated at 4σ."""
    idx = np.arange(n, dtype=float)
    d = idx[None, :] - centres[:, None]
    g = np.exp(-0.5 * (d / sigma) ** 2)
    g[np.abs(d) > 4.0 * sigma] = 0.0
    g /= g.sum(axis=1, keepdims=True)
    return g.astype(np.float32)


#: the demodulation's row blocks run on this many threads at most (numpy lets go of the GIL on them)
DEMOD_THREADS = 8
#: pixels per row block (small enough that the temporaries stay in the cache)
DEMOD_BLOCK = 1 << 16
# Chebyshev nodes of degree 3 on [−1, 1] and the matrix taking a cubic's values there to its coefficients
_CHEB_T = np.cos((2 * np.arange(4) + 1) * np.pi / 8)
_CHEB_INV = np.linalg.inv(np.vander(_CHEB_T, 4, increasing=True))


def _model_rows(params, xs, ys, pitch, r0):
    """:func:`_model_cycles` on the grid ``xs × ys`` (``ys`` a column): along a row the model is exactly
    a cubic in x, so each row's cubic comes from 4 points (Chebyshev nodes) and the whole row is
    filled in by Horner's rule — the same values, a fraction of the work."""
    mid, half = 0.5 * (xs[0] + xs[-1]), 0.5 * (xs[-1] - xs[0])
    if not half > 0:
        return _model_cycles(params, xs[None, :], ys, pitch, r0)
    t = (xs - mid) / half
    out = []
    for m in _model_cycles(params, (mid + half * _CHEB_T)[None, :], ys, pitch, r0):
        c = np.asarray(m, float) @ _CHEB_INV.T  # (rows, 4): c0 + c1·t + c2·t² + c3·t³
        v = c[:, 3:4] * t
        v += c[:, 2:3]
        v *= t
        v += c[:, 1:2]
        v *= t
        v += c[:, 0:1]
        out.append(v)
    return out


#: demodulate with the compiled loop (numba) when it is there
USE_JIT = True


def _row_cubics(params, nx, ny, pitch, r0, px, py):
    """Each row's model cubic in ``t`` (−1 at the first column, +1 at the last): (2, ny, 4) and t (nx)."""
    xs = (np.arange(nx) - (nx - 1) / 2.0) * px
    mid, half = 0.5 * (xs[0] + xs[-1]), 0.5 * (xs[-1] - xs[0])
    ys = ((ny - 1) / 2.0 - np.arange(ny))[:, None] * py
    ms = _model_cycles(params, (mid + half * _CHEB_T)[None, :], ys, pitch, r0)
    coef = np.stack([np.asarray(m, float) @ _CHEB_INV.T for m in ms])
    return np.ascontiguousarray(coef), (xs - mid) / half


def _gauss_rows(gr):
    """For each image row r the samples ``s_lo[r] ≤ s < s_hi[r]`` whose weight ``gr[s, r]`` is not zero."""
    nz = gr != 0
    has = nz.any(axis=0)
    lo = np.where(has, np.argmax(nz, axis=0), 0)
    hi = np.where(has, gr.shape[0] - np.argmax(nz[::-1], axis=0), 0)
    return lo.astype(np.int64), hi.astype(np.int64)


def _demodulate(img, mean, params, pitch, r0, px, py, gr, gc, rows_s, sigma_r):
    """Low-passed, subsampled ``img·exp(−2πi·Φ_i)`` for both fundamentals: (2, my, mx) complex — by
    the compiled loop (all cores) when numba is there, else :func:`_demodulate_numpy`."""
    from . import _jit

    if not (USE_JIT and _jit.AVAILABLE) or img.shape[1] < 2:
        return _demodulate_numpy(img, mean, params, pitch, r0, px, py, gr, gc, rows_s, sigma_r)
    ny, nx = img.shape
    coef, t = _row_cubics(params, nx, ny, pitch, r0, px, py)
    lo, hi = _gauss_rows(gr)
    out = np.zeros((4, gr.shape[0], nx))
    _jit.demod_accumulate(np.ascontiguousarray(img, np.float32), np.float32(mean), coef, t,
                          np.ascontiguousarray(gr, np.float32), lo, hi, out)
    g = gc.T.astype(float)
    return np.stack([(out[0] @ g) + 1j * (out[1] @ g), (out[2] @ g) + 1j * (out[3] @ g)]).astype(np.complex64)


def _demodulate_numpy(img, mean, params, pitch, r0, px, py, gr, gc, rows_s, sigma_r):
    """:func:`_demodulate` in numpy: the row blocks run in parallel (:data:`DEMOD_THREADS`); their
    sums are added in block order."""
    from concurrent.futures import ThreadPoolExecutor
    import os

    ny, nx = img.shape
    xs = (np.arange(nx) - (nx - 1) / 2.0) * px
    my = gr.shape[0]
    acc = np.zeros((2, my, nx), np.complex64)
    chunk = max(4, DEMOD_BLOCK // nx)
    reach = 4.0 * sigma_r + 1

    def block_sum(r0_):
        r1 = min(ny, r0_ + chunk)
        sel = np.nonzero((rows_s >= r0_ - reach) & (rows_s <= r1 - 1 + reach))[0]
        if sel.size == 0:
            return sel, ()
        ys = ((ny - 1) / 2.0 - np.arange(r0_, r1))[:, None] * py
        block = img[r0_:r1].astype(np.float32) - np.float32(mean)
        weights = gr[sel, r0_:r1]
        parts = []
        for m in _model_rows(params, xs, ys, pitch, r0):
            m -= np.floor(m)
            frac = m.astype(np.float32)
            frac *= np.float32(-2.0 * np.pi)
            # real and imaginary parts apart: two real matrix products (BLAS, free of the GIL)
            re = np.cos(frac)
            re *= block
            im = np.sin(frac, out=frac)
            im *= block
            part = np.empty((sel.size, nx), np.complex64)
            part.real = weights @ re
            part.imag = weights @ im
            parts.append(part)
        return sel, parts

    starts = range(0, ny, chunk)
    workers = max(1, min(DEMOD_THREADS, os.cpu_count() or 1, len(starts)))
    if workers == 1:
        results = map(block_sum, starts)
    else:
        pool = ThreadPoolExecutor(workers, thread_name_prefix="beamcal")
        results = pool.map(block_sum, starts)
    try:
        for sel, parts in results:
            for i, part in enumerate(parts):
                acc[i, sel] += part
    finally:
        if workers > 1:
            pool.shutdown(cancel_futures=True)
    return np.stack([a @ gc.T for a in acc])


def _mag_at(mag, r, c):
    cy = mag.shape[0]
    if c < 0:
        r, c = -r, -c
    if c >= mag.shape[1]:
        return np.nan
    return mag[r % cy, c]


def _refine_peak(mag, r, c) -> tuple[float, float]:
    """Sub-bin peak position: parabola through log magnitudes along each axis."""
    out = []
    for dr, dc in ((1, 0), (0, 1)):
        a = _mag_at(mag, r - dr, c - dc)
        b = _mag_at(mag, r, c)
        e = _mag_at(mag, r + dr, c + dc)
        if not (np.isfinite(a) and np.isfinite(e)) or min(a, b, e) <= 0:
            out.append(0.0)
            continue
        la, lb, le = np.log(a), np.log(b), np.log(e)
        den = la - 2 * lb + le
        out.append(float(np.clip(0.5 * (la - le) / den, -0.5, 0.5)) if den < 0 else 0.0)
    return r + out[0], c + out[1]


def _coarse_lattice(img, px, py, pitch) -> tuple[np.ndarray, np.ndarray]:
    """The two fundamentals (cycles/µm, XCS) from the FFT of the central part: g1 ≈ +x, g2 ≈ +y."""
    from scipy import fft as sfft

    ny, nx = img.shape
    cy, cx = min(ny, _FFT_CROP), min(nx, _FFT_CROP)
    r0, c0 = (ny - cy) // 2, (nx - cx) // 2
    a = img[r0:r0 + cy, c0:c0 + cx].astype(np.float32)
    a -= a.mean()
    a *= np.outer(np.hanning(cy), np.hanning(cx)).astype(np.float32)
    mag = np.abs(sfft.rfft2(a, workers=-1))
    fr = sfft.fftfreq(cy)  # cycles / row
    fc = sfft.rfftfreq(cx)  # cycles / column
    fx = (fc / px)[None, :]
    fy = (-fr / py)[:, None]  # rows run down, y up
    fmag = np.hypot(fx, fy)
    ann = (fmag > 0.75 / pitch) & (fmag < 1.33 / pitch)
    if ann.sum() < 16:
        raise BeamCalError("the grid pitch is not resolved by the image (too few pixels per period)")
    ang = np.arctan2(np.broadcast_to(fy, mag.shape), np.broadcast_to(fx, mag.shape))
    peaks = []
    mask = ann.copy()
    for _ in range(2):
        m = np.where(mask, mag, 0.0)
        r, c = np.unravel_index(int(np.argmax(m)), m.shape)
        med = float(np.median(mag[ann]))
        if not med > 0 or mag[r, c] < _PEAK_SNR * med:
            raise BeamCalError(f"no grid found in the image (lattice peak {mag[r, c] / max(med, 1e-30):.1f} × "
                               f"the background, need {_PEAK_SNR:g})")
        rr, cc = _refine_peak(mag, r, c)
        g = np.array([cc / cx / px, -(rr if rr <= cy / 2 else rr - cy) / cy / py])
        peaks.append(g)
        a0 = math.atan2(g[1], g[0])
        d = np.angle(np.exp(2j * (ang - a0))) / 2  # angle difference modulo 180°
        mask &= np.abs(d) > math.radians(30)
    ga, gb = peaks
    ratio = np.linalg.norm(gb) / np.linalg.norm(ga)
    cosang = abs(float(ga @ gb)) / (np.linalg.norm(ga) * np.linalg.norm(gb))
    if abs(ratio - 1) > _SQUARE_TOL or math.asin(min(1.0, cosang)) > _ORTHO_TOL:
        raise BeamCalError(f"the lattice is not square (period ratio {ratio:.3f}, angle "
                           f"{math.degrees(math.acos(min(1.0, cosang))):.1f}°)")
    cands = [ga, -ga, gb, -gb]
    angs = [math.atan2(g[1], g[0]) for g in cands]
    i1 = int(np.argmin([abs(a) for a in angs]))
    target = angs[i1] + math.pi / 2
    i2 = int(np.argmin([abs(math.remainder(a - target, 2 * math.pi)) for a in angs]))
    return cands[i1], cands[i2]


def _unwrap2d(phase: np.ndarray) -> np.ndarray:
    """Smooth-field unwrap: along each row, then the first column aligns the rows."""
    u = np.unwrap(phase, axis=1)
    col = np.unwrap(phase[:, 0])
    return u + (col - u[:, 0])[:, None]


#: give the least-squares fit the exact Jacobian of :func:`_model_cycles` (else finite differences)
ANALYTIC_JACOBIAN = True


def _model_jacobian(params, x, y, pitch: float, r0: float) -> np.ndarray:
    """∂(:func:`_model_cycles`)/∂params at the points *x*, *y* (1-D): (2·N, 20), the first N rows the
    first fundamental — the same model, differentiated by hand."""
    th, sx, sy, sh = params[0], params[1], params[2], params[3]
    p = params[_P_CUBIC]
    e = params[_P_QUAD]
    z = (sx * x + sh * y) + 1j * (sy * y)
    zn = z / r0
    znc = np.conj(zn)
    r2 = (zn * znc).real
    xn, yn = zn.real, zn.imag
    A, B, C, E = complex(p[0], p[1]), complex(p[2], p[3]), complex(p[4], p[5]), complex(p[6], p[7])
    d = ((A * zn + B * znc) * r2 + C * zn ** 3 + E * znc ** 3
         + (e[0] * xn * xn + e[1] * xn * yn + e[2] * yn * yn) + 1j * (e[3] * xn * xn + e[4] * xn * yn + e[5] * yn * yn))
    rot = complex(math.cos(th), -math.sin(th))
    # d as a function of xn, yn: Wirtinger parts of the cubic, then ∂/∂xn = D1 + D2, ∂/∂yn = i(D1 − D2)
    d1 = 2 * A * zn * znc + B * znc * znc + 3 * C * zn * zn
    d2 = A * zn * zn + 2 * B * zn * znc + 3 * E * znc * znc
    dx = d1 + d2 + (2 * e[0] * xn + e[1] * yn) + 1j * (2 * e[3] * xn + e[4] * yn)
    dy = 1j * (d1 - d2) + (e[1] * xn + 2 * e[2] * yn) + 1j * (e[4] * xn + 2 * e[5] * yn)
    cols = [
        -1j * (z + d * r0) * rot,  # θ
        x * (1 + dx) * rot,  # sx
        y * (1j + dy) * rot,  # sy
        y * (1 + dx) * rot,  # shear
    ]
    k = r0 * rot
    for basis in (zn * r2, znc * r2, zn ** 3, znc ** 3):  # the 8 third-order coefficients
        cols += [basis * k, 1j * basis * k]
    quad = (xn * xn, xn * yn, yn * yn)
    n = x.size
    jac = np.zeros((2 * n, _P_QUAD.stop))
    for j, c in enumerate(cols):
        jac[:n, j], jac[n:, j] = c.real / pitch, c.imag / pitch
    jac[:n, 12] = 1.0
    jac[n:, 13] = 1.0
    for j, q in enumerate(quad):
        jac[:n, 14 + j], jac[n:, 14 + j] = (q * k).real / pitch, (q * k).imag / pitch
        jac[:n, 17 + j], jac[n:, 17 + j] = (1j * q * k).real / pitch, (1j * q * k).imag / pitch
    return jac


def _fit(params0, xs, ys, meas, keep, pitch, r0):
    from scipy.optimize import least_squares

    def resid(p, x, y, m):
        a, b = _model_cycles(p, x, y, pitch, r0)
        return np.concatenate([a - m[0], b - m[1]])

    def jac(p, x, y, m):
        return _model_jacobian(p, x, y, pitch, r0)

    x, y = xs[keep], ys[keep]
    m = (meas[0][keep], meas[1][keep])
    p = np.asarray(params0, float)
    for _ in range(3):  # fit, drop outliers (unwrap slips, defects), refit
        sol = least_squares(resid, p, jac=jac if ANALYTIC_JACOBIAN else "2-point", args=(x, y, m),
                            x_scale="jac", method="lm")
        p = sol.x
        r = sol.fun.reshape(2, -1)
        e = np.hypot(r[0], r[1])
        mad = 1.4826 * np.median(np.abs(r))
        bad = e > max(6.0 * mad * math.sqrt(2), 0.02)
        if not bad.any():
            break
        x, y, m = x[~bad], y[~bad], (m[0][~bad], m[1][~bad])
        if x.size < 20:
            raise BeamCalError("too few usable points in the image")
    return p, r, x, y


# ====================================================================== fit
def fit_grid(img, pixel_um, pitch_um: float = 1.0, max_rms_um: float = 0.05,
             on_progress: Callable[[float, str], None] | None = None,
             filter_periods: float = 3.0, skip_left_um: float = 0.0) -> BeamCalibration:
    """Fit the beam calibration to an image of a square grid of pitch *pitch_um* (see the module
    docstring for the conventions); the points within *skip_left_um* of the image's left edge are left
    out.  *pixel_um*: scalar or (px, py).  ``on_progress(fraction,
    text)`` reports the stages.  Raises :class:`BeamCalError` (with the result when the fit was
    refused for its residual)."""
    progress = on_progress or (lambda f, t: None)
    img = np.asarray(img)
    if img.ndim != 2:
        raise BeamCalError("the image must be 2-D")
    ny, nx = img.shape
    px, py = _pixel_pair(pixel_um)
    pitch = float(pitch_um)
    if pitch / max(px, py) < 3.0:
        raise BeamCalError(f"{pitch / max(px, py):.1f} px per grid period: need at least 3")
    if not np.isfinite(img).all() or float(img.max()) == float(img.min()):
        raise BeamCalError("the image is blank")
    progress(0.0, "lattice")
    g1, g2 = _coarse_lattice(img, px, py, pitch)
    r0 = 0.5 * math.hypot(nx * px, ny * py)  # scale for k

    # subsample grid, away from where the filter runs off the image
    sig_r = filter_periods * pitch / py
    sig_c = filter_periods * pitch / px
    mr, mc = int(math.ceil(4 * sig_r)), int(math.ceil(4 * sig_c))
    step_r = max(1, int(round(0.75 * sig_r)))
    step_c = max(1, int(round(0.75 * sig_c)))
    rows_s = np.arange(mr, ny - mr, step_r, dtype=float)
    cols_s = np.arange(mc, nx - mc, step_c, dtype=float)
    if rows_s.size < 8 or cols_s.size < 8:
        raise BeamCalError("the image is too small for the grid pitch and filter")
    gr = _gauss_matrix(ny, rows_s, sig_r)
    gc = _gauss_matrix(nx, cols_s, sig_c)
    xs = np.broadcast_to(((cols_s - (nx - 1) / 2.0) * px)[None, :], (rows_s.size, cols_s.size))
    ys = np.broadcast_to((((ny - 1) / 2.0 - rows_s) * py)[:, None], (rows_s.size, cols_s.size))
    mean = float(np.mean(img, dtype=np.float64))
    left = -nx / 2.0 * px  # the image's left edge (XCS)
    in_fit = xs >= left + max(0.0, float(skip_left_um))  # the left strip left out
    if in_fit.sum() < 64:
        raise BeamCalError(f"nothing left to fit beyond the left {skip_left_um:g} µm")

    w0 = pitch * np.array([g1, g2])  # rows: the fundamentals → W = R(−θ)·L
    q, u = np.linalg.qr(w0)
    sgn = np.sign(np.diag(u))
    q, u = q * sgn[None, :], u * sgn[:, None]
    params = np.zeros(_P_QUAD.stop)
    params[0] = -math.atan2(q[1, 0], q[0, 0])
    params[1:4] = u[0, 0], u[1, 1], u[0, 1]
    npass = 1 + _REFINE_PASSES
    resid = None
    fx = fy = None
    for k in range(npass):
        progress(0.05 + 0.9 * k / npass, f"demodulation {k + 1}/{npass}")
        s = _demodulate(img, mean, params, pitch, r0, px, py, gr, gc, rows_s, sig_r)
        amp = np.abs(s).min(axis=0)
        keep = (amp > 0.3 * np.median(amp[in_fit])) & in_fit
        phase = np.angle(s)
        if k == 0:
            phase = np.stack([_unwrap2d(p) for p in phase])
        base = _model_cycles(params, xs, ys, pitch, r0)
        meas = (base[0] + phase[0] / (2 * np.pi), base[1] + phase[1] / (2 * np.pi))
        if k == 0:  # pull the integer cycles of the unwrap into the offsets
            med = [np.median(meas[i][keep] - base[i][keep]) for i in range(2)]
            params[_P_OFFSET] += med
        params, resid, fx, fy = _fit(params, xs, ys, meas, keep, pitch, r0)
    progress(0.97, "decomposition")

    theta = math.remainder(float(params[0]), math.pi / 2)  # the grid's rotation, modulo 90°
    c = (params[_P_OFFSET] + 0.5) % 1.0 - 0.5
    rot = np.array([[math.cos(theta), -math.sin(theta)], [math.sin(theta), math.cos(theta)]])
    shift = -pitch * (rot @ c)
    e = np.hypot(resid[0], resid[1]) * pitch
    rms = float(np.sqrt(np.mean(e ** 2)))
    area = (rows_s.size * step_r * int(in_fit[0].sum()) * step_c) / float(nx * ny)
    # residual (measured − fitted) back in BCS: R(θ)·(−r)·pitch
    th = float(params[0])
    rot_fit = np.array([[math.cos(th), -math.sin(th)], [math.sin(th), math.cos(th)]])
    res_bcs = -pitch * (np.asarray(resid).T @ rot_fit.T)
    res_xy = np.column_stack([fx, fy])
    if len(res_xy) > _RESIDUAL_POINTS:
        pick = np.linspace(0, len(res_xy) - 1, _RESIDUAL_POINTS).round().astype(int)
        res_xy, res_bcs = res_xy[pick], res_bcs[pick]
    out = BeamCalibration(sx=float(params[1]), sy=float(params[2]), shear=float(params[3]),
                          cubic=tuple(float(v) for v in params[_P_CUBIC] / r0 ** 2), rotation_mrad=theta * 1e3,
                          shift_um=(float(shift[0]), float(shift[1])), rms_um=rms, max_um=float(e.max()),
                          pitch_um=pitch, field_um=float(nx * px), pixels=(int(nx), int(ny)),
                          used=float(min(1.0, area) * len(fx) / int(in_fit.sum())),
                          quad=tuple(float(v) for v in params[_P_QUAD] / r0), skip_left_um=float(skip_left_um),
                          residual_xy_um=res_xy, residual_um=res_bcs)
    progress(1.0, "done")
    if not np.isfinite([out.sx, out.sy, out.shear, *out.cubic, *out.quad]).all() or out.sx <= 0 or out.sy <= 0:
        raise BeamCalError("the fit did not converge", out)
    if rms > max_rms_um:
        raise BeamCalError(f"the grid does not fit well (rms {rms * 1e3:.0f} nm > {max_rms_um * 1e3:.0f} nm)", out)
    return out


# ====================================================================== synthetic
def synthetic_grid(n_px: int, field_um: float, pitch_um: float = 1.0, sx: float = 1.0, sy: float = 1.0,
                   shear: float = 0.0, k: float = 0.0, rotation_rad: float = 0.0, shift_um=(0.0, 0.0),
                   line_width_um: float = 0.2, noise: float = 0.0, seed: int = 0, kind: str = "lines",
                   cubic=None, quad=None, warp=None) -> tuple[np.ndarray, tuple[float, float]]:
    """An ``n_px × n_px`` image of a square grid over *field_um* (XCS) as the scanner records it:
    each pixel's XCS → ``bcs = D(L·xcs)`` → grid frame ``u = R(−rotation)·(bcs − shift)``
    (*cubic*: all 8 third-order coefficients, see :class:`BeamCalibration`; None: *k* only; *quad*: the 6
    second-order ones; *warp*: an extra ``(N, 2) xcs → (N, 2) µm`` displacement added to the XCS first,
    e.g. a scan that has not settled at the line start).

    ``kind="lines"``: bright lines of *line_width_um* centred at ``u_x = n·pitch`` and
    ``u_y = m·pitch``; ``"squares"``: bright squares of side ``pitch − line_width_um`` between
    those lines (centred at ``(n + ½, m + ½)·pitch``).  Edges blurred by a Gaussian of 0.7 px,
    contrast 0…1, plus Gaussian noise of sd *noise*.  Returns ``(image float32, (px, py))``."""
    from scipy.special import erf

    if kind not in ("lines", "squares"):
        raise ValueError(f"unknown grid kind {kind!r}")
    n = int(n_px)
    px = float(field_um) / n
    blur = 0.7 * px
    cal = BeamCalibration(sx=sx, sy=sy, shear=shear, k=k, cubic=cubic, quad=quad)
    ct, st = math.cos(rotation_rad), math.sin(rotation_rad)
    s0, s1 = float(shift_um[0]), float(shift_um[1])
    xs = (np.arange(n) - (n - 1) / 2.0) * px
    img = np.empty((n, n), np.float32)
    hw = 0.5 * line_width_um
    sq2 = math.sqrt(2.0) * blur

    def line(u):
        d = np.abs(u - pitch_um * np.round(u / pitch_um)).astype(np.float32)
        return 0.5 * (erf((hw - d) / sq2) + erf((hw + d) / sq2))

    chunk = max(1, (1 << 19) // n)
    for r0 in range(0, n, chunk):
        r1 = min(n, r0 + chunk)
        y = ((n - 1) / 2.0 - np.arange(r0, r1))[:, None] * px
        pts = np.stack(np.broadcast_arrays(xs[None, :], y), axis=-1)
        if warp is not None:
            pts = pts + np.asarray(warp(pts.reshape(-1, 2)), float).reshape(pts.shape)
        b = cal.to_bcs(pts)
        d0, d1 = b[..., 0] - s0, b[..., 1] - s1
        a, b = line(ct * d0 + st * d1), line(-st * d0 + ct * d1)
        img[r0:r1] = np.maximum(a, b) if kind == "lines" else (1 - a) * (1 - b)
    if noise > 0:
        rng = np.random.default_rng(seed)
        img += (noise * rng.standard_normal(img.shape, dtype=np.float32)).astype(np.float32)
    return img, (px, px)


# ====================================================================== procedure
def measure_beam_calibration(hw, config: BeamCalConfig, condition, log: Callable[[str], None] = print,
                             check: Callable[[], None] = lambda: None,
                             on_image: Callable | None = None,
                             on_progress: Callable[[float, str], None] | None = None) -> BeamCalibration:
    """Image the field, or its middle ``config.image_fraction`` (``hw.capture_image(width_um, px, frames, speed)`` → ``(image,
    (px_um, py_um))``, centred) at ``config.pixels`` and ``config.speed`` and fit the grid.  *check()* raises to abort
    between stages; ``on_image(image, pixel_um)`` after the capture; ``on_progress(fraction, text)``
    while the grid is fitted (:func:`fit_grid`).  A refused fit raises
    :class:`BeamCalError` with the result attached (its condition set)."""
    log = log or (lambda text: None)
    check = check or (lambda: None)
    full = float(hw.field_um())
    if not 0.0 < config.image_fraction <= 1.0:
        raise BeamCalError(f"the image width must be 0 … 100 % of the field (got {config.image_fraction * 100:g} %)")
    field_um = full * float(config.image_fraction)
    check()
    log(f"beam calibration: imaging {field_um:.4g} µm "
        + (f"({config.image_fraction * 100:.0f} % of the field) " if config.image_fraction < 1.0 else "") + "at"
        f" {config.pixels} px "
        f"({field_um / config.pixels * 1e3:.0f} nm pixels), {config.speed} "
        f"(≈ {image_time_s(config.pixels, config.frames, config.speed) / 60:.1f} min), "
        f"grid pitch {config.pitch_um:g} µm")
    img, pixel = hw.capture_image(field_um, int(config.pixels), int(config.frames), speed=config.speed)
    if on_image is not None:
        on_image(img, pixel)
    check()
    try:
        out = fit_grid(img, pixel, config.pitch_um, config.max_rms_um, on_progress=on_progress,
                       filter_periods=config.filter_periods, skip_left_um=config.skip_left_um)
    except BeamCalError as e:
        if e.result is not None:
            e.result.condition = condition
            e.result.position = config.position or None
        raise
    out.condition = condition
    out.position = config.position or None
    check()
    log(f"beam calibration: {out.describe()} (grid rotation {out.rotation_mrad:+.1f} mrad, "
        f"{out.used * 100:.0f} % of the image used)")
    return out
