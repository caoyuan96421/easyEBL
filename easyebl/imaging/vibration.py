"""Vibration spectrum from one SEM image (X, the fast scan direction).

While a line is scanned a vibration – of the stage, the column, or the beam in a stray field – shifts the
sample under the beam, so every piece of a line shows its detail displaced along X by the vibration at the
moment it was scanned.  The scan's timing is known to the sample clock:

1. every line is cut into pieces of at most about 1 ms (fewer on a fast scan: a whole line);
2. the reference of a line is the (Hann-weighted) mean of the lines around it, each moved back by its own
   displacement found so far; a least-squares fit of a piece to it gives the piece's displacement and
   brightness.  A few rounds.  Noise makes this find less than there is: how much is measured by adding a
   known movement to the image itself, and corrected;
3. what changes only slowly from line to line at the same place of the line is the sample's own shape
   (a slanted edge): taken out;
4. the spectrum of the pieces at their true times (blocks of ≤ 10 s, averaged).

Steps 2 and 3 cannot tell the sample from a vibration that is the same in neighbouring lines – one near a
multiple of the line rate (and slower than about the block of lines averaged).  Their response is known
(:func:`VibrationSpectrum.response`): amplitudes are corrected by it, and where it is below one half the
spectrum is *blind*.  A vibration above ``f_max`` shows at a wrong (aliased) frequency.

A single image cannot tell a stray magnetic field from a moving stage.  Exact multiples of the mains
frequency speak for the former.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import math

import numpy as np
from scipy import ndimage

from .raster import RasterConfig

__all__ = ["VibrationError", "VibrationPeak", "VibrationSpectrum", "analyze_vibration", "analyze_frame",
           "line_timing", "blind_mains", "MAINS_HZ"]

MAINS_HZ = (50.0, 60.0)
#: a line is cut into pieces of at most this (s) – if they keep MIN_PIECE_PX pixels
PIECE_S = 1e-3
MIN_PIECE_PX = 16
#: the lowest frequency aimed at (Hz): sets how many lines make the reference of a fast scan
F_LOW_HZ = 20.0
MIN_LINES = 64
BLOCK_S = 10.0  # the spectrum's blocks (the mains frequency wanders)
#: the rounds of step 2: smoothing along X (times that of the last round) and the largest change of a
#: displacement (px)
ROUNDS = ((2.0, 3.0), (1.0, 1.5), (1.0, 1.0))
#: smoothing along X (px): the one of these that shows a known movement best (tried on TRIAL_LINES lines);
#: a piece has at least PIECE_SMOOTH times as many pixels
SMOOTH_PX = (1.0, 2.0, 4.0, 8.0)
PIECE_SMOOTH = 4
TRIAL_LINES = 192
#: the known movement (px) – and the least part of it that must be found
TRIAL_PX = 0.5
MIN_GAIN = 0.2
#: a peak: at least this many times the noise around it; at a harmonic of the mains (known beforehand) less
PEAK_SNR = 4.0
#: below this a peak is doubtful; the first mains harmonics (known beforehand): less
CLEAR_SNR = 7.0
CLEAR_SNR_MAINS = 5.0
#: movements smaller than this (px) are doubtful: what the method itself makes of a still image
MIN_MOVE_PX = 0.02
MAINS_SNR = 3.5
#: … and it is marked doubtful when it is smaller than this part of the strongest
DOUBTFUL_PART = 0.15
#: the correlation of a line with the lines around it, at least (else there is no detail to follow)
MIN_ALIKE = 0.25
#: below this response the spectrum is blind
MIN_RESPONSE = 0.5


class VibrationError(ValueError):
    """The image cannot be analysed (too few lines, no detail)."""


@dataclass
class VibrationPeak:
    freq_hz: float
    amplitude_nm: float  # zero-to-peak
    snr: float  # times the noise around it
    mains: int = 0  # the harmonic of the mains frequency it is (0: none)
    brightness: bool = False  # the brightness has a peak there too: pickup in the video signal
    doubtful: bool = False  # weak, very small, or much weaker than the strongest (maybe a product of it)


@dataclass
class VibrationSpectrum:
    freq_hz: np.ndarray
    amplitude_nm: np.ndarray  # zero-to-peak, X; NaN where blind
    brightness: np.ndarray  # the same of the brightness (% of the image's contrast)
    noise_nm: np.ndarray  # the level of the noise around each frequency
    peaks: list = field(default_factory=list)
    mains_hz: float = 0.0  # 50 / 60: the one whose harmonics were found (0: none)
    time_s: np.ndarray = field(default_factory=lambda: np.zeros(0))  # of the pieces, from the first line
    shift_nm: np.ndarray = field(default_factory=lambda: np.zeros(0))  # their displacements (NaN: no detail)
    line_period_s: float = 0.0
    piece_s: float = 0.0
    lines: int = 0
    n_ref: int = 0  # lines averaged to a reference
    resolution_hz: float = 0.0
    detail: float = 1.0  # part of the pieces with enough detail
    smooth_px: float = 1.0  # the smoothing along X used
    gain: float = 1.0  # the part of a known movement found (the amplitudes are corrected by it)

    @property
    def line_rate_hz(self) -> float:
        return 1.0 / self.line_period_s

    @property
    def f_max(self) -> float:
        return float(self.freq_hz[-1])

    @property
    def rms_nm(self) -> float:
        v = self.shift_nm[np.isfinite(self.shift_nm)]
        return float(v.std()) if v.size else float("nan")

    def response(self, f) -> np.ndarray:
        return _response(np.asarray(f, float) * self.line_period_s, self.n_ref)

    def blind(self, f) -> bool:
        return bool(self.response(f) < MIN_RESPONSE)


def _ref_lines(period_s: float, lines: int) -> int:
    """How many lines make the reference: more on a fast scan, for the slow vibrations."""
    return int(np.clip(2 * round(0.5 * 0.9 / (F_LOW_HZ * period_s)) + 1, 7, 2 * (lines // 6) + 1))


def blind_mains(period_s: float, lines: int, mains_hz: float, harmonics: int = 3) -> list:
    """The first multiples of the mains frequency (Hz) a scan with this line period cannot show."""
    f = mains_hz * np.arange(1, harmonics + 1)
    return [float(x) for x in f[_response(f * period_s, _ref_lines(period_s, lines)) < MIN_RESPONSE]]


def _hann(n: int) -> np.ndarray:
    w = np.hanning(n + 2)[1:-1]
    return w / w.sum()


def _others(n: int) -> np.ndarray:
    """:func:`_hann` without the line itself (its noise would hold it where it is)."""
    w = _hann(n)
    w[n // 2] = 0.0
    return w / w.sum()


def _response(phase, n_ref: int) -> np.ndarray:
    """What steps 2 and 3 leave of a vibration advancing by *phase* cycles per line."""
    k = np.arange(n_ref) - n_ref // 2
    p = np.asarray(phase, float)
    c = np.cos(2 * np.pi * np.multiply.outer(p - np.round(p), k))
    return (1.0 - (c @ _others(n_ref)) ** len(ROUNDS)) * (1.0 - c @ _hann(n_ref))


def line_timing(cfg: RasterConfig) -> tuple[float, float, float]:
    """(line period, time of the first pixel within it, pixel dwell), s – as the scan's plan lays it out."""
    spp = cfg.samples_per_pixel
    lead = cfg.n(cfg.flyback_s) + cfg.n(cfg.preline_s)
    return (lead + cfg.nx * spp) / cfg.rate, lead / cfg.rate, spp / cfg.rate


def _pieces(nx: int, dwell: float, smooth: float) -> np.ndarray:
    """The pieces' edges (pixels)."""
    n = max(1, min(int(nx // max(MIN_PIECE_PX, PIECE_SMOOTH * smooth)), math.ceil(nx * dwell / PIECE_S - 1e-9)))
    return np.round(np.linspace(0, nx, n + 1)).astype(int)


def _displacements(im: np.ndarray, edges: np.ndarray, n_ref: int, smooth: float):
    """(shift px, brightness, weight) per line and piece."""
    ny, nx = im.shape
    h = _others(n_ref)
    centre = (edges[1:] + edges[:-1] - 1) / 2.0
    cols, rows = np.arange(nx, dtype=float), np.repeat(np.arange(ny, dtype=float)[:, None], nx, axis=1)
    d = np.zeros((ny, len(centre)))
    starts, n = edges[:-1], np.diff(edges).astype(float)
    norm = ndimage.convolve1d(np.ones(ny), h, mode="constant")[:, None]  # the first and last lines: fewer lines

    def shifted(a, by):  # cubic: a linear interpolation beats with the detail (a slanted line)
        return ndimage.map_coordinates(a, [rows, cols + by], order=3, mode="nearest")

    for factor, limit in ROUNDS:
        base = ndimage.gaussian_filter1d(im, factor * smooth, axis=1)
        if len(centre) > 1:
            shift = np.array([np.interp(cols, centre, r) for r in d])
        else:
            shift = np.repeat(d, nx, axis=1)
        ref = ndimage.convolve1d(shifted(base, -shift), h, axis=0, mode="constant") / norm  # moved back
        seen = shifted(ref, shift)  # as the line should look
        grad = np.gradient(seen, axis=1)
        # the reference is smoother than a line: its contrast fitted per line
        s0, b0 = seen - seen.mean(1, keepdims=True), base - base.mean(1, keepdims=True)
        gain = np.clip((s0 * b0).sum(1) / np.maximum((s0 * s0).sum(1), 1e-12), 0.3, 3.0)[:, None]
        res, grad = b0 - gain * s0, gain * grad
        sg = np.add.reduceat(grad, starts, axis=1)
        sr = np.add.reduceat(res, starts, axis=1)
        sgg = np.add.reduceat(grad * grad, starts, axis=1) - sg * sg / n
        sgr = np.add.reduceat(grad * res, starts, axis=1) - sg * sr / n
        step = sgr / (sgg + 0.02 * np.median(sgg) + 1e-12)
        d = d + np.clip(step, -limit, limit)
    level = (sr - step * sg) / n + base.mean(1, keepdims=True)  # the brightness of each piece beyond its detail
    rr = np.maximum(np.add.reduceat(res * res, starts, axis=1) - sr * sr / n - step * sgr, 0.0)
    var = np.median(rr / n) / np.maximum(sgg, 1e-12)  # of the displacement, from the misfit
    good = (sgg > 0.1 * np.median(sgg)) & np.isfinite(d)
    floor = np.median(var[good]) if good.any() else 1.0
    return d, level, np.where(good, 1.0 / (var + floor), 0.0)


def _calibrate(im: np.ndarray, dwell: float, n_ref: int) -> tuple[float, float]:
    """(smoothing px, the part of a movement found with it): a movement of TRIAL_PX, to and fro from line to
    line, is added to the middle lines of the image; the smoothing with the best found part / noise."""
    s = max(0, (len(im) - TRIAL_LINES) // 2)
    part = im[s:s + TRIAL_LINES]
    ny, nx = part.shape
    sign = np.where(np.arange(ny) % 2, -1.0, 1.0)[:, None]
    rows, cols = np.repeat(np.arange(ny, dtype=float)[:, None], nx, axis=1), np.arange(nx, dtype=float)
    moved = ndimage.map_coordinates(part, [rows, cols + TRIAL_PX * sign], order=3, mode="nearest")
    expected = TRIAL_PX * float(_response(0.5, n_ref))
    best = (-1.0, SMOOTH_PX[0], 0.0)
    for px in SMOOTH_PX:
        edges = _pieces(nx, dwell, px)
        d0, _l, w0 = _displacements(part, edges, n_ref, px)
        d1, _l, w1 = _displacements(moved, edges, n_ref, px)
        w = np.minimum(w0, w1)
        if not (w > 0).any():
            continue
        d0, d1 = _detrend(d0, w, n_ref), _detrend(d1, w, n_ref)
        gain = float((w * (d1 - d0) * sign).sum() / w.sum() / expected)
        # (per pixel of line: wider pieces are fewer)
        noise = math.sqrt(float((w * d0 * d0).sum() / w.sum()) / (len(edges) - 1))
        if gain / max(noise, 1e-9) > best[0]:
            best = (gain / max(noise, 1e-9), px, gain)
    return best[1], best[2]


def _alike(im: np.ndarray) -> float:
    """The correlation of neighbouring lines (median)."""
    b = ndimage.gaussian_filter1d(im, 3.0, axis=1)
    b = b - b.mean(1, keepdims=True)
    e = np.sqrt((b * b).sum(1))
    return float(np.median((b[1:] * b[:-1]).sum(1) / np.maximum(e[1:] * e[:-1], 1e-12)))


def _detrend(v: np.ndarray, w: np.ndarray, n_ref: int) -> np.ndarray:
    """*v* less its weighted mean over the lines around, at the same piece."""
    h = _hann(n_ref)
    num = ndimage.convolve1d(v * w, h, axis=0, mode="constant")
    return np.where(w > 0, v - num / np.maximum(ndimage.convolve1d(w, h, axis=0, mode="constant"), 1e-30), 0.0)


class _Blocks:
    """The pieces' values in overlapping blocks of lines, and their spectrum on the grid ``k / (pad·period)``."""

    def __init__(self, v, w, t_piece, period, block, pad, n_f):
        ny = v.shape[0]
        starts = [0] if ny <= block else list(range(0, ny - block + 1, max(1, block // 2)))
        taper = np.hanning(min(block, ny) + 2)[1:-1, None]
        self.v = [v[s:s + block].copy() for s in starts]
        self.w = [w[s:s + block] * taper for s in starts]
        self.t = np.arange(min(block, ny))[:, None] * period + t_piece
        self.pad, self.k = pad, np.arange(n_f)
        self.phase = np.exp(-2j * np.pi * np.multiply.outer(self.k / (pad * period), t_piece))

    def amplitude(self) -> np.ndarray:
        """RMS over the blocks of the amplitude at every frequency."""
        power, used = np.zeros(len(self.k)), 0
        for v, w in zip(self.v, self.w):
            total = w.sum()
            if total > 0:  # along the lines, then over the pieces of a line
                spec = np.fft.fft(v * w, n=self.pad, axis=0)
                power += np.abs(2.0 * (spec[self.k % self.pad] * self.phase).sum(1) / total) ** 2
                used += 1
        return np.sqrt(power / max(used, 1))

    def take_out(self, f: float) -> float:
        """Fit a sine at *f* to each block and subtract it; its (RMS) amplitude."""
        c, s = np.cos(2 * np.pi * f * self.t), np.sin(2 * np.pi * f * self.t)
        power = 0.0
        for v, w in zip(self.v, self.w):
            cc, ss, cs = (w * c * c).sum(), (w * s * s).sum(), (w * c * s).sum()
            m = np.array([[cc, cs], [cs, ss]]) + 1e-9 * (cc + ss + 1e-30) * np.eye(2)
            a, b = np.linalg.solve(m, [(w * c * v).sum(), (w * s * v).sum()])
            v -= a * c + b * s
            power += a * a + b * b
        return math.sqrt(power / len(self.v))


def _noise(a: np.ndarray, width: int) -> np.ndarray:
    """The median of *a* (NaN left out) over *width* bins around each."""
    good = np.isfinite(a)
    if good.sum() < 5:
        return np.full(a.shape, np.nan)
    v = a[good]
    m = ndimage.median_filter(v, size=min(width | 1, (len(v) - 1) | 1), mode="nearest")
    return np.interp(np.arange(len(a)), np.flatnonzero(good), m)


def _find_peaks(blocks: _Blocks, f, seen, width: int, res_hz: float) -> list:
    """The peaks ``[(Hz, amplitude, times the noise)]``, the strongest first, each taken out before the next
    is looked for: the gaps between the pieces (the flyback, the other direction of a two-way scan) echo a
    vibration at ± multiples of the line rate."""
    out = []
    while len(out) < 24:
        a = np.where(seen, blocks.amplitude(), np.nan)
        noise = _noise(a, width)
        snr = a / np.maximum(noise, 1e-12)
        for q in out:  # what is left of those found (a line that is not quite a sine)
            snr[np.abs(f - q[0]) <= 2 * res_hz] = 0.0
        top = np.where(snr >= PEAK_SNR, a, 0.0)  # the largest, not the one standing out most: an echo is smaller
        i = int(np.argmax(top))
        if not top[i] > 0:
            break
        out.append((float(f[i]), blocks.take_out(f[i]), float(a[i] / max(noise[i], 1e-12))))
    return out


def analyze_vibration(image, line_period_s: float, pixel_nm: float, dwell_s: float, first_pixel_s: float = 0.0,
                      direction: int = 1, f_max: float | None = None) -> VibrationSpectrum:
    """The spectrum of the X displacement in *image*: its rows in the order they were scanned, *line_period_s*
    apart, each from its left end (*direction* −1: from its right end)."""
    im = np.asarray(image, float)
    if im.ndim != 2 or im.shape[0] < MIN_LINES or im.shape[1] < 2 * MIN_PIECE_PX:
        raise VibrationError(f"the image is too small: at least {MIN_LINES} complete lines of {2 * MIN_PIECE_PX} pixels")
    if not np.isfinite(im).all() or im.std() <= 0:
        raise VibrationError("the image is blank")
    ny, nx = im.shape
    im = (im - im.mean()) / im.std()
    L = float(line_period_s)
    n_ref = _ref_lines(L, ny)
    if _alike(im) < MIN_ALIKE:
        raise VibrationError("neighbouring lines have nothing in common: the image shows only noise (or is far out of "
                             "focus)")
    smooth, gain = _calibrate(im, dwell_s, n_ref)
    if gain < MIN_GAIN:
        raise VibrationError("the image has too little sharp detail along X for its noise")
    edges = _pieces(nx, dwell_s, smooth)
    n_piece = len(edges) - 1
    d, level, w = _displacements(im, edges, n_ref, smooth)
    detail = float((w > 0).mean())
    if detail < 0.2:
        raise VibrationError("the image has too little detail along X")
    d, level = _detrend(d, w, n_ref), _detrend(level, w, n_ref)
    mid = (edges[1:] + edges[:-1]) / 2.0 * dwell_s
    t_fwd, t_rev = first_pixel_s + mid, first_pixel_s + nx * dwell_s - mid
    t_piece = t_fwd if direction > 0 else t_rev
    piece_s = nx * dwell_s / n_piece
    top = 0.5 / (L if n_piece == 1 else max(piece_s, L / n_piece))
    top = min(top, f_max) if f_max else top
    block = int(np.clip(round(BLOCK_S / L), MIN_LINES, ny))
    pad = 4 * int(2 ** math.ceil(math.log2(block)))
    n_f = int(top * pad * L)
    f = np.arange(n_f) / (pad * L)
    d = d / gain
    moved = _Blocks(d * pixel_nm, w, t_piece, L, block, pad, n_f)
    bright = _Blocks(level * 100.0, w, t_piece, L, block, pad, n_f)
    res = 2.0 / (block * L)  # of the Hann window
    r = _response(f * L, n_ref)
    seen = r >= MIN_RESPONSE
    true = np.maximum(r, MIN_RESPONSE) * np.sinc(f * piece_s)  # (a piece shows the mean over its duration)
    width = max(31, int(20.0 * pad * L))  # ± 10 Hz
    raw, bri = np.where(seen, moved.amplitude(), np.nan), np.where(seen, bright.amplitude(), np.nan)
    found = _find_peaks(moved, f, seen, width, res)
    floor = _noise(np.where(seen, moved.amplitude(), np.nan), width)  # without the peaks
    noise_b = _noise(bri, width)

    def at(x):
        return int(np.argmin(np.abs(f - x)))

    peaks = [VibrationPeak(x, a / true[at(x)], s) for x, a, s in found]
    out = VibrationSpectrum(f, raw / true, bri / true, floor / true, peaks, line_period_s=L, piece_s=piece_s,
                            lines=ny, n_ref=n_ref, resolution_hz=res, detail=detail, smooth_px=smooth, gain=gain)
    _name_mains(out, raw / np.maximum(floor, 1e-12))
    strongest = max((p.amplitude_nm for p in peaks), default=0.0)
    for p in peaks:
        p.doubtful = bool(
            p.amplitude_nm < MIN_MOVE_PX * pixel_nm or p.snr < (CLEAR_SNR_MAINS if 1 <= p.mains <= 3 else CLEAR_SNR)
            or not p.mains and (p.amplitude_nm < DOUBTFUL_PART * strongest
                                or p.snr < 2 * CLEAR_SNR and out.response(p.freq_hz) < 1.4 * MIN_RESPONSE))
        near = np.abs(f - p.freq_hz) <= res
        p.brightness = bool(np.nanmax(bri[near] / np.maximum(noise_b[near], 1e-12)) >= PEAK_SNR)
    out.time_s = (np.arange(ny)[:, None] * L + t_piece)[:, ::direction].ravel()
    out.shift_nm = np.where(w > 0, d * pixel_nm, np.nan)[:, ::direction].ravel()
    return out


def _name_mains(s: VibrationSpectrum, snr: np.ndarray) -> None:
    """Name the peaks at the harmonics of 50 or 60 Hz – of the one with the stronger ones; weaker peaks
    there (MAINS_SNR) are added."""
    best = (0.0, 0.0, {})
    for m in MAINS_HZ:
        hits = {}
        for k in range(1, int(s.f_max / m) + 1):
            near = np.flatnonzero(np.abs(s.freq_hz - k * m) <= max(0.5 * s.resolution_hz, 0.001 * k * m))
            if len(near) and np.isfinite(snr[near]).any():
                i = near[np.nanargmax(snr[near])]
                peak = any(abs(p.freq_hz - s.freq_hz[i]) <= s.resolution_hz for p in s.peaks)
                # (a weaker one: a top, not the side or the echo of another peak)
                if peak or (snr[i] >= MAINS_SNR and near[0] < i < near[-1]
                            and s.amplitude_nm[i] > DOUBTFUL_PART * max((p.amplitude_nm for p in s.peaks), default=0.0)):
                    hits[k] = i
        score = sum(snr[i] ** 2 for i in hits.values())
        # one harmonic alone: a low one and a clear peak
        if (len(hits) > 1 and min(hits) <= 3 or min(hits, default=9) <= 3 and score >= CLEAR_SNR_MAINS ** 2) and score > best[0]:
            best = (score, m, hits)
    s.mains_hz = best[1]
    for k, i in best[2].items():
        p = next((p for p in s.peaks if abs(p.freq_hz - s.freq_hz[i]) <= s.resolution_hz), None)
        if p is None:
            p = VibrationPeak(float(s.freq_hz[i]), float(s.amplitude_nm[i]), float(snr[i]))
            s.peaks.append(p)
        p.mains = k


def analyze_frame(frame, rows: int | None = None) -> VibrationSpectrum:
    """:func:`analyze_vibration` of an engine :class:`~easyebl.imaging.engine.frames.Frame`; *rows*: only the
    lines scanned so far of an unfinished one.  Of a two-way scan the lines of one direction are used (the
    others are scanned at other times)."""
    cfg = frame.config
    period, first, dwell = line_timing(cfg)
    im = np.asarray(frame.image, float)
    if cfg.y_direction == "up":
        im = im[::-1]
    im = im[:cfg.ny if rows is None else int(rows)]
    if cfg.bidirectional:
        im, period = im[::2], 2.0 * period
    return analyze_vibration(im, period, cfg.pixel_size_um[0] * 1e3, dwell, first, cfg.x_direction)
