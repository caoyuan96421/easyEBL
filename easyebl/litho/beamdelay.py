"""The beam delay: how much later than the blanker the deflection follows the stream.

X, Y and the blanker leave the DAQ on one sample clock; the beam moves some µs after X / Y change,
the blanker acts almost at once.  Measured on a pattern in focus (the calibration grid):

1. **The detector**: the beam held still while the blanker switches on and off gives the detector's step
   response (with the blanker's own ≈ 0.1 µs).
2. **The deflection**: lines scanned forwards and straight back over the same
   place, the beam on throughout.  The delay shifts the two traces apart by ``2·v·τ``; the shift is
   found from the summed cross-spectrum of the line pairs, the detector's phase (from its response,
   frequency by frequency) taken out: what is left is the deflection's delay (no model of the pattern; on a grid it is
   unambiguous within about half a pitch, so the slowest speed comes first and predicts the next).
   At several speeds ``shift = 2·τ·v + h``: the slope is the delay, *h* a constant offset
   (hysteresis).  Along the beam's X, then its Y.

So the delay is the deflection's relative to the blanker, what an exposure needs.  The AI converter's
latency and the half sample of the output's staircase are in both measurements and cancel.

It belongs to the SEM's scan speed setting (measured at Slow scan 2, as the runs use it), not to the
magnification: that only scales the deflection.

A pure delay and a first-order lag of the same time constant give the same number (a ramp followed
late by τ); a slow tail after long jumps is not seen here.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import threading
import time
from typing import Callable

import numpy as np

from ..core.waveform import OutputChunk

__all__ = ["BeamDelayConfig", "BeamDelayResult", "AxisDelay", "BeamDelayError", "BeamDelayAborted",
           "measure_beam_delay", "pair_lag", "step_delay", "DELAY_MODES", "beam_delay_us", "image_lag_us",
           "chosen_us"]

#: the schedule settings' choices for both corrections
DELAY_MODES = {"off": "Off", "calibrated": "Calibrated", "typed": "Typed value"}


def beam_delay_us(cal: dict | None) -> float | None:
    """The calibrated beam delay (µs; :meth:`BeamDelayResult.summary`, None: not calibrated)."""
    return None if not cal else 0.5 * (cal["x_us"] + cal["y_us"])


def image_lag_us(cal: dict | None) -> float | None:
    """How late the detector signal of an image is (µs): beam + detector, without the AI converter's own
    sample (the images allow for that one already)."""
    return None if not cal else beam_delay_us(cal) + cal["detector_us"] - cal.get("sample_us", 0.5)


def chosen_us(mode: str, typed_us: float, calibrated_us: float | None) -> float:
    """The correction (µs) of *mode* (:data:`DELAY_MODES`); calibrated but never measured: 0."""
    if mode not in DELAY_MODES:
        raise ValueError(f"unknown delay correction {mode!r}")
    return float(typed_us) if mode == "typed" else float(calibrated_us or 0.0) if mode == "calibrated" else 0.0


class BeamDelayError(RuntimeError):
    """The delay could not be measured (no pattern, no signal, …)."""


class BeamDelayAborted(BeamDelayError):
    pass


@dataclass
class BeamDelayConfig:
    pitch_um: float = 1.0  # the grid's pitch: shifts are looked for within ± 0.45 of it
    width_um: float = 20.0  # length of line used (narrower in a small field)
    overscan_um: float = 3.0  # beyond it at both ends: the turn-round settles there
    lines: int = 100  # line pairs per speed and axis, spread over half the width
    speeds_um_per_us: tuple = (0.004, 0.01, 0.02)  # as 20 nm pixels at 5, 2 and 1 µs
    settle_s: float = 5e-3  # blanked, before each scan
    points: int = 64  # places the blanker is switched at …
    cycles: int = 24  # … so many times each
    half_s: float = 200e-6  # on for this long, off for this long


@dataclass
class AxisDelay:
    """One axis: per speed the lag (µs, with its error) and the fit ``shift = 2·τ·v + h``."""

    speeds: list  # µm/µs
    lags_us: list
    errors_us: list
    coherence: list
    delay_us: float
    error_us: float
    offset_um: float  # h
    misfit_us: float  # the largest deviation from the fit

    @property
    def shifts_um(self) -> list:
        return [2 * v * t for v, t in zip(self.speeds, self.lags_us)]


@dataclass
class BeamDelayResult:
    x: AxisDelay
    y: AxisDelay
    detector_us: float  # its mean delay, with the AI converter's sample
    detector_error_us: float
    sample_us: float  # one output sample
    step_t_us: np.ndarray = field(default_factory=lambda: np.zeros(0))
    step: np.ndarray = field(default_factory=lambda: np.zeros(0))  # the detector's response, 0 … 1
    warnings: list = field(default_factory=list)
    time: float = field(default_factory=time.time)

    @property
    def x_us(self) -> float:
        return self.x.delay_us

    @property
    def y_us(self) -> float:
        return self.y.delay_us

    @property
    def delay_us(self) -> float:
        return 0.5 * (self.x_us + self.y_us)

    def summary(self) -> dict:
        """The numbers alone (kept in the settings)."""
        return {"x_us": self.x_us, "y_us": self.y_us, "detector_us": self.detector_us, "sample_us": self.sample_us,
                "time": self.time}


# ====================================================================== analysis
def _cross(F, B, n0, n1, e, step_um, band):
    """(per-line cross-spectra, frequencies per sample, the two powers) of the window ``n0:n1`` moved by
    ± *e* samples – what is left of the lag is then small."""
    f = F[:, n0 + e:n1 + e]
    b = B[:, n0 - e:n1 - e]
    w = np.hanning(n1 - n0)
    f = (f - f.mean(axis=1, keepdims=True)) * w
    b = (b - b.mean(axis=1, keepdims=True)) * w
    nu = np.fft.rfftfreq(n1 - n0)
    ok = (nu / step_um >= band[0]) & (nu / step_um <= band[1])
    Ff, Bf = np.fft.rfft(f, axis=1)[:, ok], np.fft.rfft(b, axis=1)[:, ok]
    return Ff * np.conj(Bf), nu[ok], float((np.abs(Ff) ** 2).sum()), float((np.abs(Bf) ** 2).sum())


def _peak(c, nu, d0, reach):
    """The shift *d* (samples) near *d0* (± *reach*) where ``Re Σ c·exp(2πi·ν·d)`` is largest, and that."""
    d = np.linspace(d0 - reach, d0 + reach, max(9, int(4 * reach) | 1))
    for _ in range(4):
        g = (np.exp(2j * np.pi * np.outer(d, nu)) @ c).real
        k = int(np.argmax(g))
        h = d[1] - d[0]
        best = d[k]
        if 0 < k < len(d) - 1:
            den = g[k - 1] - 2 * g[k] + g[k + 1]
            if den < 0:
                best = d[k] + 0.5 * h * (g[k - 1] - g[k + 1]) / den
        top = float(g[k])
        d = np.linspace(best - h, best + h, 21)
    return float(best), top


def pair_lag(fwd: np.ndarray, bwd: np.ndarray, step_um: float, margin: int, expect: float = 0.0,
             reach_um: float = 0.45, response: np.ndarray | None = None) -> tuple:
    """The lag (samples) of line pairs: *fwd* (M, N) the detector during ramps of *step_um* a sample,
    *bwd* during the ramps straight back over them; the outer *margin* samples are the overscan.
    *expect*: the lag predicted; the traces' shift (twice the lag) is looked for within ± *reach_um*.
    *response*: the detector's step response (a sample each), its part of the lag taken out.
    Returns (lag, its standard error, coherence 0 … 1)."""
    imp = None if response is None else np.diff(np.asarray(response, float), prepend=0.0)
    F, B = np.asarray(fwd, float), np.asarray(bwd, float)[:, ::-1]
    n = F.shape[1]
    n0, n1 = margin, n - margin
    if n1 - n0 < 16:
        raise ValueError("the lines are too short")
    band = (2.0 / ((n1 - n0) * step_um), 8.0)  # features from half the line down to 0.125 µm
    lag, reach = float(expect), reach_um / step_um
    for _ in range(3):
        e = int(np.clip(round(lag), -margin, margin))
        C, nu, pf, pb = _cross(F, B, n0, n1, e, step_um, band)
        if imp is not None:  # both traces carry the detector's phase, the same way in time
            H = np.exp(-2j * np.pi * np.outer(nu, np.arange(len(imp)))) @ imp
            C = C * np.exp(-2j * np.angle(H))
        d, top = _peak(C.sum(axis=0), nu, 2 * (lag - e), reach)
        lag = e + d / 2
        reach = min(reach, 0.1 / step_um)
    coh = top / max(np.sqrt(pf * pb), 1e-300)
    # jackknife over ten groups of lines
    k = min(10, len(C))
    err = 0.0
    if k > 1:
        parts = np.array([c.sum(axis=0) for c in np.array_split(C, k)])
        tot = parts.sum(axis=0)
        est = np.array([_peak(tot - p, nu, d, 0.05 / step_um)[0] for p in parts]) / 2
        err = float(np.sqrt((k - 1) / k * ((est - est.mean()) ** 2).sum()))
    return float(lag), err, float(coh)


def step_delay(video: np.ndarray, half: int) -> tuple:
    """The detector's mean delay (samples) after the blanker's edges.  *video* (P, C, 2·half): per place
    and cycle *half* samples from unblanking, then *half* from blanking.  Returns (delay, its standard
    error, response 0 … 1, held at 1 once settled)."""
    v = np.asarray(video, float)
    q = half // 2  # the second half of each: settled

    def one(a):
        on, off = a[:half], a[half:]
        hi, lo = on[q:].mean(), off[q:].mean()
        s = 0.5 * ((on - lo) + (hi - off)) / (hi - lo)
        return float((1 - s[:q]).sum()), s

    m = v.mean(axis=(0, 1))
    hi, lo = m[q:half].mean(), m[half + q:].mean()
    noise = v.mean(axis=0).std(axis=0).mean() / np.sqrt(v.shape[1]) if v.shape[1] > 1 else 0.0
    if not abs(hi - lo) > max(5 * noise, 1e-3):
        raise BeamDelayError("the detector signal does not follow the blanker: check the brightness / contrast, "
                             "that the beam is on and the blanker works")
    d, s = one(m)
    k = min(8, len(v))
    est = np.array([one((v.sum(axis=0) - p.sum(axis=0)).mean(axis=0) / max(1, len(v) - len(p)))[0]
                    for p in np.array_split(v, k)]) if k > 1 else np.array([d])
    err = float(np.sqrt((len(est) - 1) / len(est) * ((est - est.mean()) ** 2).sum()))
    return d, err, np.r_[s[:q], np.ones(half - q)]


def fit_axis(speeds, lags_us, errors_us, coherence) -> AxisDelay:
    """``lag = τ + h / (2·v)``: the delay τ and the constant offset h of one axis."""
    v, t = np.asarray(speeds, float), np.asarray(lags_us, float)
    sh = 2 * v * t
    sig = np.hypot(2 * v * np.asarray(errors_us, float), 1e-3)  # (no better than a nanometre)
    A = np.column_stack([2 * v, np.ones(len(v))]) / sig[:, None]
    cov = np.linalg.inv(A.T @ A)
    tau, h = cov @ (A.T @ (sh / sig))
    return AxisDelay([float(x) for x in v], [float(x) for x in t], [float(x) for x in errors_us],
                     [float(x) for x in coherence], float(tau), float(np.sqrt(cov[0, 0])), float(h),
                     float(np.max(np.abs(sh - 2 * v * tau - h) / (2 * v))))


# ====================================================================== the streams
def _pieces(x, y, blank, cal, size: int = 65536):
    v = cal.um_to_volts(np.column_stack([x, y]), check=True)
    for a in range(0, len(v), size):
        yield OutputChunk(v[a:a + size, 0], v[a:a + size, 1], blank[a:a + size])


def _line_scan(axis: int, n: int, step: float, rows: np.ndarray, n_settle: int, n_tail: int) -> tuple:
    """(x, y, blank) µm: a triangle of *n* samples each way per row along *axis*, the beam on."""
    ramp = (np.arange(n) - (n - 1) / 2) * step
    u = np.concatenate([np.full(n_settle, ramp[0]), np.tile(np.r_[ramp, ramp[::-1]], len(rows)),
                        np.full(n_tail, ramp[0])])
    w = np.concatenate([np.full(n_settle, rows[0]), np.repeat(rows, 2 * n), np.full(n_tail, rows[-1])])
    b = np.ones(len(u), bool)
    b[n_settle:len(u) - n_tail] = False
    return (u, w, b) if axis == 0 else (w, u, b)


def measure_beam_delay(handle, calibration, config: BeamDelayConfig | None = None, rate: float | None = None,
                       channel: str = "video", ai_range_v: float | None = None,
                       progress: Callable[[float, str], None] | None = None,
                       abort: threading.Event | None = None) -> BeamDelayResult:
    """Measure the beam delay at the field centre, on the pattern there (in focus).  *handle*: a
    :class:`~easyebl.hal.manager.DAQHandle` (it takes the DAQ for itself meanwhile, the SEM on external
    scan); *calibration*: the field's µm ↔ volts; *rate* S/s (None: the fastest with one input).
    *abort*: set it, and call ``handle.abort()``, to stop (:class:`BeamDelayAborted`)."""
    c = config or BeamDelayConfig()
    cfg = handle.config
    rate = float(rate or cfg.max_scan_rate(1))
    lim = cfg.ai_range_v if ai_range_v is None else float(ai_range_v)
    width = min(c.width_um, 0.7 * float(calibration.field_size_um) - 2 * c.overscan_um)
    if width < 4 * c.pitch_um:
        raise BeamDelayError(f"the field ({calibration.field_size_um:.4g} µm) is too small for this measurement")
    speeds = sorted(c.speeds_um_per_us)
    n_settle, n_tail = int(c.settle_s * rate), max(8, int(200e-6 * rate))
    rows = (np.arange(c.lines) + 0.5) / c.lines * (width / 2) - width / 4
    half = max(16, int(round(c.half_s * rate)))
    total = 2 * sum(2 * c.lines * (width + 2 * c.overscan_um) / v * 1e-6 for v in speeds) \
        + c.points * (c.settle_s / 2 + 2 * c.cycles * c.half_s)
    done = 0.0
    clipped = False

    def stopped():
        return abort is not None and abort.is_set()

    def run(x, y, blank, text) -> np.ndarray:
        nonlocal done, clipped
        if stopped():
            raise BeamDelayAborted("aborted")
        got = []
        t = len(x) / rate
        if progress is not None:
            progress(min(1.0, done / total), text)
        cb = (lambda k: progress(min(1.0, (done + k / rate) / total), text)) if progress is not None else None
        res = handle.run_stream(rate, _pieces(x, y, blank, calibration), (channel,),
                                on_ai=lambda b: got.append(np.array(b[0])), progress=cb, timeout=5.0,
                                ai_range_v=ai_range_v)
        if res.aborted or stopped():
            raise BeamDelayAborted("aborted")
        done += t
        v = np.concatenate(got) if got else np.zeros(0)
        if len(v) < len(x):
            raise BeamDelayError(f"the detector signal is incomplete ({len(v)} of {len(x)} samples)")
        clipped |= bool(np.mean(np.abs(v[:len(x)]) > 0.99 * lim) > 1e-3)
        return v[:len(x)]

    warnings = []
    with handle.exclusive("beam delay", timeout=15.0, external_control=True):
        # the detector first: without a signal there is nothing more to do
        g = int(np.ceil(np.sqrt(c.points)))
        p = (np.arange(g) + 0.5) / g * (width / 2) - width / 4
        pts = np.array([(a, b) for b in p for a in p])[:c.points]
        n_hold = n_settle // 2
        cyc = np.r_[np.zeros(half, bool), np.ones(half, bool)]
        bl = np.tile(np.r_[np.ones(n_hold, bool), np.tile(cyc, c.cycles)], len(pts))
        each = n_hold + 2 * half * c.cycles
        v = run(np.repeat(pts[:, 0], each), np.repeat(pts[:, 1], each), bl, "Detector delay: blanker on and off")
        det, det_err, resp = step_delay(v.reshape(len(pts), each)[:, n_hold:].reshape(len(pts), c.cycles, 2 * half),
                                        half)
        axes = []
        for axis, name in enumerate("XY"):
            lag, lags, errs, cohs = 0.0, [], [], []
            for k, sp in enumerate(speeds):
                step = sp * 1e6 / rate  # µm a sample
                margin = int(round(c.overscan_um / step))
                n = int(round(width / step)) + 2 * margin
                v = run(*_line_scan(axis, n, step, rows, n_settle, n_tail),
                        f"{name} delay: scan {k + 1} of {len(speeds)} ({sp * 1e3:g} nm/µs)")
                tr = v[n_settle:n_settle + 2 * n * len(rows)].reshape(len(rows), 2, n)
                lag, err, coh = pair_lag(tr[:, 0], tr[:, 1], step, margin, lag, 0.45 * c.pitch_um, resp)
                if coh < 0.08:
                    raise BeamDelayError(f"no pattern found along {name}: bring the calibration grid under the beam, "
                                         "focus on it and set the contrast")
                lags.append(lag / rate * 1e6)
                errs.append(err / rate * 1e6)
                cohs.append(coh)
            axes.append(fit_axis(speeds, lags, errs, cohs))
    res = BeamDelayResult(axes[0], axes[1], det / rate * 1e6, det_err / rate * 1e6, 1e6 / rate,
                          np.arange(half) / rate * 1e6, resp, warnings)
    for name, a in zip("XY", axes):
        if a.misfit_us > 1.0:
            warnings.append(f"{name}: the shift is not proportional to the speed (off by {a.misfit_us:.2f} µs): "
                            "not a plain delay, or a wrong match on the grid")
        if a.error_us > 1.0:
            warnings.append(f"{name}: noisy (± {a.error_us:.2f} µs): raise the contrast or the beam current")
    if abs(res.x_us - res.y_us) > 1.0:
        warnings.append(f"X and Y differ by {abs(res.x_us - res.y_us):.2f} µs: one value cannot fit both")
    if clipped:
        warnings.append("the detector signal reaches the input range: lower the brightness / contrast")
    if min(res.x_us, res.y_us) < -0.5:
        warnings.append("negative: the deflection seems to act before the blanker")
    if progress is not None:
        progress(1.0, "done")
    return res
