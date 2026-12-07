"""Pattern primitives: filled polygons, single-pass lines, dots.

Coordinates are µm in design space.  ``dose_factor`` multiplies the base dose
of the element's kind (area / line / dot).
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Iterable, Iterator

import numpy as np

from ..core.transforms import AffineTransform

__all__ = ["Polygon", "Polyline", "Dot", "Pattern", "points_in_polygon", "regular_polygon", "rectangle", "clip_pattern",
           "with_dose_factor", "transform_elements", "element_sizes"]


def _as_points(p) -> np.ndarray:
    a = np.asarray(p, dtype=float)
    if a.ndim != 2 or a.shape[1] != 2:
        raise ValueError("points must be an (N, 2) array")
    return a


@dataclass
class Polygon:
    """Closed polygon (even–odd fill; keyhole polygons from GDS are fine)."""

    points: np.ndarray
    dose_factor: float = 1.0
    layer: int | None = None
    datatype: int | None = None
    name: str = ""

    def __post_init__(self):
        p = _as_points(self.points)
        if len(p) > 1 and np.array_equal(p[0], p[-1]):  # a repeated closing vertex: only if exactly equal
            p = p[:-1]
        if len(p) < 3:
            raise ValueError("a polygon needs at least 3 distinct vertices")
        self.points = p
        if not self.dose_factor >= 0:
            raise ValueError("dose_factor must be ≥ 0")

    kind = "area"

    @property
    def signed_area(self) -> float:
        x, y = self.points[:, 0], self.points[:, 1]
        return 0.5 * float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1)))

    @property
    def area(self) -> float:
        return abs(self.signed_area)

    @property
    def bbox(self) -> tuple:
        mn, mx = self.points.min(0), self.points.max(0)
        return (float(mn[0]), float(mn[1]), float(mx[0]), float(mx[1]))

    def contains(self, xy) -> np.ndarray:
        return points_in_polygon(np.atleast_2d(xy), self.points)

    def transformed(self, t: AffineTransform) -> "Polygon":
        return replace(self, points=t.apply(self.points))

    def edges(self) -> tuple[np.ndarray, np.ndarray]:
        return self.points, np.roll(self.points, -1, axis=0)


@dataclass
class Polyline:
    """Open path exposed as a single-pass line (no width)."""

    points: np.ndarray
    dose_factor: float = 1.0
    layer: int | None = None
    datatype: int | None = None
    name: str = ""

    kind = "line"

    def __post_init__(self):
        p = _as_points(self.points)
        if len(p) < 2:
            raise ValueError("a polyline needs at least 2 points")
        self.points = p
        if not self.dose_factor >= 0:
            raise ValueError("dose_factor must be ≥ 0")

    @property
    def length(self) -> float:
        return float(np.sum(np.hypot(*np.diff(self.points, axis=0).T)))

    @property
    def bbox(self) -> tuple:
        mn, mx = self.points.min(0), self.points.max(0)
        return (float(mn[0]), float(mn[1]), float(mx[0]), float(mx[1]))

    def transformed(self, t: AffineTransform) -> "Polyline":
        return replace(self, points=t.apply(self.points))


@dataclass
class Dot:
    x: float
    y: float
    dose_factor: float = 1.0
    layer: int | None = None
    datatype: int | None = None
    name: str = ""

    kind = "dot"

    @property
    def points(self) -> np.ndarray:
        return np.array([[self.x, self.y]], float)

    @property
    def bbox(self) -> tuple:
        return (self.x, self.y, self.x, self.y)

    def transformed(self, t: AffineTransform) -> "Dot":
        x, y = t.apply(np.array([self.x, self.y]))
        return replace(self, x=float(x), y=float(y))


Element = Polygon | Polyline | Dot


@dataclass
class Pattern:
    """An ordered collection of exposure elements."""

    elements: list = field(default_factory=list)
    name: str = ""
    source: str = ""

    def __iter__(self) -> Iterator:
        return iter(self.elements)

    def __len__(self) -> int:
        return len(self.elements)

    def __getitem__(self, i):
        return self.elements[i]

    def add(self, *els) -> "Pattern":
        self.elements.extend(els)
        return self

    def by_kind(self, kind: str) -> list:
        return [e for e in self.elements if e.kind == kind]

    @property
    def bbox(self) -> tuple | None:
        if not self.elements:
            return None
        b = np.array([e.bbox for e in self.elements])
        return (float(b[:, 0].min()), float(b[:, 1].min()), float(b[:, 2].max()), float(b[:, 3].max()))

    def transformed(self, t: AffineTransform) -> "Pattern":
        """Every element through *t* (anything with ``apply((N, 2))``), all points in one call."""
        return Pattern(transform_elements(self.elements, t), self.name, self.source)

    def centered(self) -> "Pattern":
        """Translate so the bounding-box centre is at the origin."""
        b = self.bbox
        if b is None:
            return self
        return self.transformed(AffineTransform.translation(-(b[0] + b[2]) / 2, -(b[1] + b[3]) / 2))

    def dose_factors(self) -> np.ndarray:
        return np.array([e.dose_factor for e in self.elements])

    def total_area(self) -> float:
        return float(sum(e.area for e in self.by_kind("area")))

    def summary(self) -> dict:
        df = self.dose_factors()
        return {
            "polygons": len(self.by_kind("area")),
            "lines": len(self.by_kind("line")),
            "dots": len(self.by_kind("dot")),
            "area_um2": self.total_area(),
            "bbox": self.bbox,
            "dose_factor_range": (float(df.min()), float(df.max())) if len(df) else None,
        }

    @classmethod
    def concat(cls, patterns: Iterable["Pattern"]) -> "Pattern":
        els = []
        for p in patterns:
            els.extend(p.elements)
        return cls(els)


# ------------------------------------------------------------------ helpers
def points_in_polygon(xy: np.ndarray, poly: np.ndarray) -> np.ndarray:
    """Even–odd point-in-polygon test, vectorised over points."""
    xy = np.atleast_2d(np.asarray(xy, float))
    px, py = xy[:, 0][:, None], xy[:, 1][:, None]
    x0, y0 = poly[:, 0][None, :], poly[:, 1][None, :]
    x1, y1 = np.roll(poly[:, 0], -1)[None, :], np.roll(poly[:, 1], -1)[None, :]
    cond = (y0 > py) != (y1 > py)
    with np.errstate(divide="ignore", invalid="ignore"):
        xint = x0 + (py - y0) * (x1 - x0) / (y1 - y0)
    cross = cond & (px < xint)
    return (np.count_nonzero(cross, axis=1) % 2) == 1


def rectangle(x0: float, y0: float, x1: float, y1: float, **kw) -> Polygon:
    return Polygon(np.array([[x0, y0], [x1, y0], [x1, y1], [x0, y1]], float), **kw)


def regular_polygon(cx: float, cy: float, r: float, n: int = 64, **kw) -> Polygon:
    a = np.linspace(0, 2 * np.pi, n, endpoint=False)
    return Polygon(np.column_stack([cx + r * np.cos(a), cy + r * np.sin(a)]), **kw)


# ------------------------------------------------------------------ clipping to a rectangle
def _clip_ring(p: np.ndarray, box: tuple) -> np.ndarray:
    """Sutherland–Hodgman: closed ring *p* clipped to the rectangle *box* (x0, y0, x1, y1).  A
    concave ring may come out as one ring with zero-width bridges along the box edge – the same
    area under the even–odd (and nonzero) rule."""
    x0, y0, x1, y1 = box
    for axis, lim, keep_lt in ((0, x0, False), (0, x1, True), (1, y0, False), (1, y1, True)):
        if not len(p):
            break
        c = p[:, axis]
        inside = c <= lim if keep_lt else c >= lim
        if inside.all():
            continue
        out = []
        n = len(p)
        for k in range(n):
            a, b = p[k - 1], p[k]
            ia, ib = inside[k - 1], inside[k]
            if ib:
                if not ia:
                    t = (lim - a[axis]) / (b[axis] - a[axis])
                    out.append(a + t * (b - a))
                out.append(b)
            elif ia:
                t = (lim - a[axis]) / (b[axis] - a[axis])
                out.append(a + t * (b - a))
        p = np.asarray(out, float).reshape(-1, 2)
        if len(p):
            p[:, axis] = np.where(np.isclose(p[:, axis], lim, rtol=0, atol=1e-12), lim, p[:, axis])
    if len(p):
        keep = np.any(np.abs(p - np.roll(p, 1, axis=0)) > 1e-12, axis=1)  # consecutive duplicates
        p = p[keep]
    return p


def _clip_segments(p: np.ndarray, box: tuple) -> list:
    """Liang–Barsky on every segment of the open path *p*: the pieces inside *box*, as point arrays."""
    x0, y0, x1, y1 = box
    runs, cur = [], []
    for a, b in zip(p[:-1], p[1:]):
        d = b - a
        t0, t1 = 0.0, 1.0
        ok = True
        for q, r in ((-d[0], a[0] - x0), (d[0], x1 - a[0]), (-d[1], a[1] - y0), (d[1], y1 - a[1])):
            if q == 0:
                if r < 0:
                    ok = False
                    break
                continue
            t = r / q
            if q < 0:
                t0 = max(t0, t)
            else:
                t1 = min(t1, t)
        if not ok or t0 > t1:
            if cur:
                runs.append(cur)
                cur = []
            continue
        pa, pb = a + t0 * d, a + t1 * d
        if cur and np.allclose(cur[-1], pa, rtol=0, atol=1e-12):
            cur.append(pb)
        else:
            if cur:
                runs.append(cur)
            cur = [pa, pb]
        if t1 < 1.0:  # leaves the box
            runs.append(cur)
            cur = []
    if cur:
        runs.append(cur)
    return [np.asarray(r, float) for r in runs]


def clip_pattern(pattern: "Pattern", box: tuple) -> tuple:
    """*pattern* cut at the rectangle *box* (x0, y0, x1, y1): polygons clipped to it, lines cut
    (a line leaving and re-entering becomes several), dots outside dropped.  Returns (pattern, the
    number of elements that were cut or dropped)."""
    x0, y0, x1, y1 = box
    out, cut = [], 0
    for e in pattern:
        b = e.bbox
        if b[0] >= x0 and b[1] >= y0 and b[2] <= x1 and b[3] <= y1:
            out.append(e)
            continue
        cut += 1
        if b[2] < x0 or b[0] > x1 or b[3] < y0 or b[1] > y1:
            continue  # wholly outside
        if e.kind == "area":
            p = _clip_ring(e.points, box)
            if len(p) >= 3 and abs(0.5 * float(np.dot(p[:, 0], np.roll(p[:, 1], -1))
                                               - np.dot(p[:, 1], np.roll(p[:, 0], -1)))) > 1e-12:
                out.append(replace(e, points=p))
        elif e.kind == "line":
            for r in _clip_segments(e.points, box):
                if len(r) >= 2 and np.hypot(*(r[-1] - r[0])) + np.sum(np.hypot(*np.diff(r, axis=0).T)) > 0:
                    out.append(replace(e, points=r))
        elif x0 <= e.x <= x1 and y0 <= e.y <= y1:
            out.append(e)
    return Pattern(out, pattern.name, pattern.source), cut


def with_dose_factor(e, factor: float):
    """Element *e* with its dose factor × *factor*."""
    return replace(e, dose_factor=float(e.dose_factor) * float(factor))


def _moved(e, pts):
    """A copy of element *e* at *pts* – not validated again (a transform keeps a valid shape valid)."""
    new = object.__new__(type(e))
    new.__dict__.update(e.__dict__)
    if isinstance(e, Dot):
        new.x, new.y = float(pts[0, 0]), float(pts[0, 1])
    else:
        new.points = pts
    return new


def transform_elements(elements: list, t) -> list:
    """*elements* through *t* (``t.apply`` on (N, 2) points), with one ``apply`` for all of them – a large
    GDS field holds tens of thousands of shapes."""
    if not elements:
        return []
    pts = [np.array([[e.x, e.y]], float) if isinstance(e, Dot) else e.points for e in elements]
    n = np.fromiter((len(p) for p in pts), int, len(pts))
    moved = np.asarray(t.apply(np.concatenate(pts)), float)
    ends = np.cumsum(n)
    return [_moved(e, moved[b - k:b]) for e, k, b in zip(elements, n, ends)]


def element_sizes(elements: list) -> np.ndarray:
    """Per element: a polygon's area (µm²), a line's length (µm), a dot 1 – in one numpy pass."""
    out = np.ones(len(elements))
    polys = [i for i, e in enumerate(elements) if isinstance(e, Polygon)]
    lines = [i for i, e in enumerate(elements) if isinstance(e, Polyline)]
    for idx, closed in ((polys, True), (lines, False)):
        if not idx:
            continue
        pts = [elements[i].points for i in idx]
        n = np.fromiter((len(p) for p in pts), int, len(pts))
        a = np.concatenate(pts)
        starts = np.r_[0, np.cumsum(n)[:-1]]
        nxt = np.arange(1, len(a) + 1)
        if closed:
            nxt[starts + n - 1] = starts  # the last vertex to the first
            cross = a[:, 0] * a[nxt, 1] - a[nxt, 0] * a[:, 1]
            out[idx] = 0.5 * np.abs(np.add.reduceat(cross, starts))
        else:
            nxt[starts + n - 1] = starts + n - 1  # no closing segment
            seg = np.hypot(*(a[nxt] - a).T)
            out[idx] = np.add.reduceat(seg, starts)
    return out
