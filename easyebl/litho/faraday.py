"""The Faraday cup's centre in an SEM image (for *Measure beam current*).

The cup is a hole: in the SE image the darkest feature, and round.  :func:`find_cup_centre` finds
it wherever it is and whatever else is in view (lines, squares, particles, a brightness gradient):

1. the image is lightly smoothed and its noise estimated;
2. it is thresholded at several levels between the darkest level and the median; every dark blob
   that does not touch the image edge is a candidate;
3. each candidate is scored by its contrast against a ring around it (in noise σ), its roundness
   (the blob's area against its bounding circle) and its compactness (the axis ratio of its second
   moments): lines, edges, squares and specks score low;
4. the best candidate's centre is refined: the blob at the level halfway between its inside and
   the ring around it, its centroid – in the scan's coordinates (µm from the image centre, x right,
   y up).
"""
from __future__ import annotations

import numpy as np

#: the cup's area: at least this many pixels and at most this fraction of the image
CUP_MIN_PIXELS = 20
CUP_MAX_AREA_FRAC = 0.6
#: area / (π r²) of the blob's bounding circle: below this it is not round enough
CUP_MIN_FILL = 0.55
#: the blob's long / short axis (second moments): above this it is not round enough
CUP_MAX_AXIS_RATIO = 1.6
#: the blob must be darker than the ring around it by at least this many noise σ
CUP_MIN_CONTRAST_SIGMA = 4.0
#: smoothing before thresholding (pixels)
CUP_SMOOTH_PX = 1.5
#: the levels tried, as a fraction of the way from the darkest level to the median
CUP_LEVELS = (0.15, 0.3, 0.45, 0.6, 0.75)


class FaradayCupError(RuntimeError):
    pass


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
    resid = img - sm
    noise = 1.4826 * float(np.median(np.abs(resid - np.median(resid)))) or float(np.std(resid)) or 1e-12
    noise_sm = noise / (2.0 * np.sqrt(np.pi) * CUP_SMOOTH_PX)  # the smoothed image's noise
    lo, med = (float(v) for v in np.percentile(sm, [0.1, 50]))
    if med - lo < CUP_MIN_CONTRAST_SIGMA * noise:
        raise FaradayCupError("no dark hole in the image (too little contrast, the image is uniform): is the cup in "
                              "view?")
    best, why, edge = None, "no dark round hole in the image", False
    for f in CUP_LEVELS:
        lab, n = ndimage.label(sm < lo + f * (med - lo))
        if n == 0:
            continue
        border = set(np.unique(np.concatenate([lab[0], lab[-1], lab[:, 0], lab[:, -1]]))) - {0}
        sizes = np.bincount(lab.ravel(), minlength=n + 1)
        for k, sl in enumerate(ndimage.find_objects(lab), start=1):
            if sl is None or sizes[k] < CUP_MIN_PIXELS:
                continue
            if sizes[k] > CUP_MAX_AREA_FRAC * img.size:
                why = "the dark area covers most of the image: not the Faraday cup (a wider view?)"
                continue
            if k in border:
                edge = edge or _round(lab[sl] == k)[0] >= 0.3  # (a cup cut by the edge: part of a disc)
                continue
            c = _candidate(sm, lab, k, sl, noise_sm)
            if c is not None and (best is None or c[0] > best[0]):
                best = c
    if best is None:
        if edge:
            raise FaradayCupError("the dark hole touches the image edge: the cup is not fully in view")
        raise FaradayCupError(why)
    _, inside, ring, sl, mid = best
    r0, c0 = _refine(sm, sl, 0.5 * (inside + ring), mid)
    ny, nx = img.shape
    x = (c0 + 0.5) * px - nx * px / 2
    y = -((r0 + 0.5) * py - ny * py / 2)
    return float(x), float(y)


def cup_radius(image, pixel_um, centre_um) -> tuple | None:
    """(radius µm, the grey level halfway between the hole and around it) of the hole at *centre_um* (µm from the
    image centre, x right, y up): along rays from there, how far it is to the edge – the 90th percentile, so a hole
    a little off-centre or not quite round lies inside.  None: no edge found (no contrast, or the hole runs out of
    the image on more than half of the sides)."""
    from scipy import ndimage

    img = np.asarray(image, float)
    if img.ndim != 2 or min(img.shape) < 8:
        return None
    px, py = (float(pixel_um), float(pixel_um)) if np.isscalar(pixel_um) else map(float, pixel_um)
    ny, nx = img.shape
    sm = ndimage.gaussian_filter(img, CUP_SMOOTH_PX)
    c0, r0 = centre_um[0] / px + nx / 2 - 0.5, -centre_um[1] / py + ny / 2 - 0.5
    if not (0 <= c0 <= nx - 1 and 0 <= r0 <= ny - 1):
        return None
    rows, cols = np.ogrid[:ny, :nx]
    inside = float(np.median(sm[np.hypot(rows - r0, cols - c0) <= 2.5]))
    around = float(np.percentile(sm, 75))
    resid = img - sm
    noise = 1.4826 * float(np.median(np.abs(resid - np.median(resid)))) / (2.0 * np.sqrt(np.pi) * CUP_SMOOTH_PX)
    if around - inside < CUP_MIN_CONTRAST_SIGMA * max(noise, 1e-12):
        return None
    level = 0.5 * (inside + around)
    p = min(px, py)
    d = np.arange(0.0, np.hypot(nx * px, ny * py), 0.5 * p)
    edges = []
    for a in np.linspace(0.0, 2 * np.pi, 72, endpoint=False):
        c, r = c0 + d * np.cos(a) / px, r0 - d * np.sin(a) / py
        ok = (c >= 0) & (c <= nx - 1) & (r >= 0) & (r <= ny - 1)
        hit = np.flatnonzero(ndimage.map_coordinates(sm, [r[ok], c[ok]], order=1) > level)
        if len(hit):
            edges.append(d[hit[0]])
    if len(edges) < 36:
        return None
    return float(np.percentile(edges, 90)), level


def clear_of_cup(image, pixel_um, radius_um: float, level: float) -> bool:
    """Nothing of the hole (darker than *level*, :func:`cup_radius`) within *radius_um* of the image's centre."""
    from scipy import ndimage

    img = np.asarray(image, float)
    px, py = (float(pixel_um), float(pixel_um)) if np.isscalar(pixel_um) else map(float, pixel_um)
    ny, nx = img.shape
    sm = ndimage.gaussian_filter(img, CUP_SMOOTH_PX)
    rows, cols = np.ogrid[:ny, :nx]
    near = np.hypot((rows - (ny - 1) / 2) * py, (cols - (nx - 1) / 2) * px) <= max(float(radius_um), 1.5 * max(px, py))
    return float(np.mean(sm[near] < level)) < 0.05


def _round(mask: np.ndarray) -> tuple:
    """(bounding-circle fill, axis ratio) of the blob *mask*."""
    rows, cols = np.nonzero(mask)
    r0, c0 = rows.mean(), cols.mean()
    rmax = float(np.max(np.hypot(rows - r0, cols - c0))) + 0.5
    fill = len(rows) / (np.pi * rmax ** 2)
    cov = np.cov(np.vstack([rows, cols])) if len(rows) > 2 else np.eye(2)
    ev = np.sort(np.linalg.eigvalsh(cov))
    ratio = float(np.sqrt(ev[1] / max(ev[0], 1e-9)))
    return fill, ratio


def _candidate(sm, lab, k, sl, noise):
    """(score, inside level, ring level, slice) of blob *k*, or None when it is not cup-like."""
    blob = lab[sl] == k
    fill, ratio = _round(blob)
    if fill < CUP_MIN_FILL or ratio > CUP_MAX_AXIS_RATIO:
        return None
    # a ring around the blob, about its radius wide
    h, w = blob.shape
    rad = max(2, int(round(0.5 * max(h, w))))
    y0, y1 = max(0, sl[0].start - rad), min(sm.shape[0], sl[0].stop + rad)
    x0, x1 = max(0, sl[1].start - rad), min(sm.shape[1], sl[1].stop + rad)
    big = np.zeros((y1 - y0, x1 - x0), bool)
    big[sl[0].start - y0:sl[0].stop - y0, sl[1].start - x0:sl[1].stop - x0] = blob
    from scipy import ndimage

    grown = ndimage.binary_dilation(big, iterations=rad)
    ringmask = grown & ~ndimage.binary_dilation(big, iterations=max(1, rad // 3))
    win = sm[y0:y1, x0:x1]
    if not ringmask.any():
        return None
    inside = float(np.mean(win[big]))
    ring = float(np.median(win[ringmask]))
    contrast = (ring - inside) / noise
    if contrast < CUP_MIN_CONTRAST_SIGMA:
        return None
    score = contrast * fill ** 2 / ratio
    rows, cols = np.nonzero(big)
    return score, inside, ring, (slice(y0, y1), slice(x0, x1)), (int(round(rows.mean())), int(round(cols.mean())))


def _refine(sm, win, level, mid) -> tuple:
    """(row, column) centroid of the dark blob below *level* holding the candidate's centre *mid*
    (window coordinates; else the largest)."""
    from scipy import ndimage

    sub = sm[win]
    lab, n = ndimage.label(sub < level)
    if n == 0:
        rows, cols = np.nonzero(sub <= sub.min())
    else:
        k = int(lab[mid])
        if k == 0:
            sizes = np.bincount(lab.ravel(), minlength=n + 1)
            sizes[0] = 0
            k = int(np.argmax(sizes))
        rows, cols = np.nonzero(lab == k)
    return rows.mean() + win[0].start, cols.mean() + win[1].start
