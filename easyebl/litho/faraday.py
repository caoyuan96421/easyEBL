"""The Faraday cup's centre in an SEM image (for *Measure beam current*).

The cup is a hole: in the SE image a dark, roughly round blob.  :func:`find_cup_centre`
thresholds the (lightly smoothed) image between its dark and bright levels (Otsu; else halfway
from the darkest level to the median / the bright level), takes the largest dark blob that does
not touch the image border, checks its size and roundness and returns its centroid in the
scan's coordinates (µm from the image centre, x right, y up).
"""
from __future__ import annotations

import numpy as np

#: the cup's area, as a fraction of the image, must be within this range
CUP_MIN_AREA_FRAC = 0.002
CUP_MAX_AREA_FRAC = 0.6
#: area / (π r²) of the blob's bounding circle: below this it is not round enough
CUP_MIN_FILL = 0.45
#: the dark and bright levels must differ by at least this many noise σ
CUP_MIN_CONTRAST_SIGMA = 4.0
#: smoothing before thresholding (pixels)
CUP_SMOOTH_PX = 1.5


class FaradayCupError(RuntimeError):
    pass


def _otsu(v: np.ndarray, bins: int = 256) -> float:
    hist, edges = np.histogram(v, bins=bins)
    c = 0.5 * (edges[:-1] + edges[1:])
    w0 = np.cumsum(hist)
    w1 = w0[-1] - w0
    m0 = np.cumsum(hist * c)
    mu0 = m0 / np.maximum(w0, 1)
    mu1 = (m0[-1] - m0) / np.maximum(w1, 1)
    between = w0 * w1 * (mu0 - mu1) ** 2
    return float(c[int(np.argmax(between[:-1]))])


def find_cup_centre(image, pixel_um) -> tuple:
    """(x, y) µm of the Faraday cup's centre from the image centre (x right, y up) in *image*
    (rows run down) of pixel size *pixel_um* (a number or (px, py)).  Raises
    :class:`FaradayCupError` when no plausible cup is found."""
    from scipy import ndimage

    img = np.asarray(image, float)
    if img.ndim != 2 or min(img.shape) < 8:
        raise FaradayCupError("no image")
    px, py = (float(pixel_um), float(pixel_um)) if np.isscalar(pixel_um) else map(float, pixel_um)
    sm = ndimage.gaussian_filter(img, CUP_SMOOTH_PX)
    noise = float(np.std(img - sm)) or 1e-12
    p1, p50, p90 = np.percentile(sm, [1, 50, 90])
    if p90 - p1 < CUP_MIN_CONTRAST_SIGMA * noise:
        raise FaradayCupError("no dark hole in the image (too little contrast): is the cup in view?")
    # the hole is the darkest part: Otsu, else halfway from the darkest level to the median / the bright level
    why = "no dark hole in the image"
    for thr in (_otsu(sm.ravel()), p1 + 0.5 * (p50 - p1), p1 + 0.5 * (p90 - p1)):
        try:
            return _blob_centre(sm < thr, px, py)
        except FaradayCupError as e:
            why = str(e)
    raise FaradayCupError(why)


def _blob_centre(dark: np.ndarray, px: float, py: float) -> tuple:
    from scipy import ndimage

    lab, n = ndimage.label(dark)
    if n == 0:
        raise FaradayCupError("no dark hole in the image")
    ny, nx = dark.shape
    border = set(np.unique(np.concatenate([lab[0], lab[-1], lab[:, 0], lab[:, -1]]))) - {0}
    sizes = ndimage.sum(np.ones_like(lab), lab, index=np.arange(1, n + 1))
    best, best_size = None, 0
    for k, s in enumerate(sizes, start=1):
        if k not in border and s > best_size:
            best, best_size = k, s
    if best is None:
        raise FaradayCupError("the dark hole touches the image edge: the cup is not fully in view")
    frac = best_size / float(nx * ny)
    if not CUP_MIN_AREA_FRAC <= frac <= CUP_MAX_AREA_FRAC:
        raise FaradayCupError(f"the dark hole covers {100 * frac:.2g} % of the image: not the Faraday cup "
                              "(a wider or narrower view?)")
    rows, cols = np.nonzero(lab == best)
    r0, c0 = rows.mean(), cols.mean()
    rmax = float(np.max(np.hypot(rows - r0, cols - c0))) + 0.5
    fill = best_size / (np.pi * rmax ** 2)
    if fill < CUP_MIN_FILL:
        raise FaradayCupError(f"the dark blob is not round (fill {fill:.2f}): not the Faraday cup")
    x = (c0 + 0.5) * px - nx * px / 2
    y = -((r0 + 0.5) * py - ny * py / 2)
    return float(x), float(y)
