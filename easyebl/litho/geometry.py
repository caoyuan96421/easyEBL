"""Pattern primitives: filled polygons, single-pass lines, dots.

Coordinates are µm in design space.  ``dose_factor`` multiplies the base dose
of the element's kind (area / line / dot).

A large pattern (a GDS field of millions of shapes) is held packed – :class:`Shapes`, every vertex in
one array – rather than as one object per shape: a :class:`Pattern` holds either a list of elements or
a :class:`Shapes`, and the work on patterns (bounds, sizes, transforms, the fill, the outlines) runs on
the packed arrays (:func:`as_shapes`).  Iterating a packed pattern makes its elements one by one.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Iterable, Iterator

import numpy as np

from ..core.transforms import AffineTransform

__all__ = ["Polygon", "Polyline", "Dot", "Pattern", "points_in_polygon", "regular_polygon", "rectangle", "clip_pattern",
           "with_dose_factor", "transform_elements", "element_sizes", "Shapes", "as_shapes", "KIND_CODES"]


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

#: the kind of an element as a code (:attr:`Shapes.kind`)
KIND_CODES = {"area": 0, "line": 1, "dot": 2}
KIND_NAMES = ("area", "line", "dot")


def _make(cls, **kw):
    """An element of *cls* with the fields *kw*, not validated (packed shapes are valid already)."""
    e = object.__new__(cls)
    e.__dict__.update(kw)
    return e


class Shapes:
    """Packed elements: *xy* (V, 2) every element's points in turn (a polygon's ring not closed, a line's
    path, a dot's point), *off* (N + 1) where each starts in *xy*, *kind* (N,) :data:`KIND_CODES`,
    *dose* (N,) the dose factors, *layer* / *datatype* (N,) int (-1: none).  Treated as immutable
    (shared between the patterns made from it).  A sequence of elements: ``shapes[k]`` makes element
    *k* (its points a view into *xy*), ``shapes[idx]`` (an index array, a mask, a slice) the
    :class:`Shapes` of those."""

    __slots__ = ("xy", "off", "kind", "dose", "layer", "datatype", "_bounds", "__weakref__")

    def __init__(self, xy, off, kind, dose, layer=None, datatype=None):
        self.xy = np.asarray(xy, float).reshape(-1, 2)
        self.off = np.asarray(off, np.int64)
        n = len(self.off) - 1
        self.kind = np.asarray(kind, np.int8)
        self.dose = np.asarray(dose, float)
        self.layer = np.full(n, -1, np.int32) if layer is None else np.asarray(layer, np.int32)
        self.datatype = np.full(n, -1, np.int32) if datatype is None else np.asarray(datatype, np.int32)
        self._bounds = None

    # ------------------------------------------------------------ making
    @classmethod
    def empty(cls) -> "Shapes":
        return cls(np.zeros((0, 2)), np.zeros(1, np.int64), np.zeros(0, np.int8), np.zeros(0))

    @classmethod
    def from_elements(cls, elements) -> "Shapes":
        if isinstance(elements, Shapes):
            return elements
        els = elements if isinstance(elements, list) else list(elements)
        n = len(els)
        if not n:
            return cls.empty()
        pts = [np.array([[e.x, e.y]], float) if isinstance(e, Dot) else e.points for e in els]
        cnt = np.fromiter((len(p) for p in pts), np.int64, n)
        return cls(np.concatenate(pts), np.r_[0, np.cumsum(cnt)],
                   np.fromiter((KIND_CODES[e.kind] for e in els), np.int8, n),
                   np.fromiter((float(e.dose_factor) for e in els), float, n),
                   np.fromiter((-1 if e.layer is None else int(e.layer) for e in els), np.int32, n),
                   np.fromiter((-1 if e.datatype is None else int(e.datatype) for e in els), np.int32, n))

    @classmethod
    def concat(cls, parts) -> "Shapes":
        parts = [p for p in parts if len(p)]
        if not parts:
            return cls.empty()
        if len(parts) == 1:
            return parts[0]
        nv = np.cumsum([0] + [len(p.xy) for p in parts[:-1]])
        return cls(np.concatenate([p.xy for p in parts]),
                   np.r_[0, np.concatenate([p.off[1:] + k for p, k in zip(parts, nv)])],
                   np.concatenate([p.kind for p in parts]), np.concatenate([p.dose for p in parts]),
                   np.concatenate([p.layer for p in parts]), np.concatenate([p.datatype for p in parts]))

    # ------------------------------------------------------------ a sequence of elements
    def __len__(self) -> int:
        return len(self.off) - 1

    def __iter__(self) -> Iterator:
        for k in range(len(self)):
            yield self.element(k)

    def __getitem__(self, i):
        if isinstance(i, (int, np.integer)):
            k = int(i)
            if k < 0:
                k += len(self)
            if not 0 <= k < len(self):
                raise IndexError(i)
            return self.element(k)
        return self.take(i)

    def __repr__(self) -> str:
        return f"Shapes({len(self)} elements, {len(self.xy)} points)"

    def element(self, k: int):
        """Element *k* (its points a view into :attr:`xy`)."""
        kind = int(self.kind[k])
        lay, dt = int(self.layer[k]), int(self.datatype[k])
        kw = dict(dose_factor=float(self.dose[k]), layer=None if lay < 0 else lay, datatype=None if dt < 0 else dt,
                  name="")
        a, b = int(self.off[k]), int(self.off[k + 1])
        if kind == 2:
            return _make(Dot, x=float(self.xy[a, 0]), y=float(self.xy[a, 1]), **kw)
        return _make(Polygon if kind == 0 else Polyline, points=self.xy[a:b], **kw)

    @property
    def counts(self) -> np.ndarray:
        """(N,) how many points each element has."""
        return np.diff(self.off)

    def take(self, idx) -> "Shapes":
        """The elements *idx* (indices in any order, a boolean mask or a slice), in that order."""
        n = len(self)
        if isinstance(idx, slice):
            idx = np.arange(n)[idx]
        idx = np.asarray(idx)
        if idx.dtype == bool:
            idx = np.flatnonzero(idx)
        idx = idx.astype(np.int64, copy=False)
        if len(idx) == n and (n == 0 or np.array_equal(idx, np.arange(n))):
            return self
        cnt = self.off[idx + 1] - self.off[idx]
        noff = np.r_[0, np.cumsum(cnt)]
        rows = np.repeat(self.off[idx] - noff[:-1], cnt) + np.arange(int(noff[-1]))
        out = Shapes(self.xy[rows], noff, self.kind[idx], self.dose[idx], self.layer[idx], self.datatype[idx])
        if self._bounds is not None:
            out._bounds = self._bounds[idx]
        return out

    # ------------------------------------------------------------ derived
    def bounds(self) -> np.ndarray:
        """(N, 4) x0, y0, x1, y1 of each element (kept)."""
        if self._bounds is None:
            if not len(self):
                self._bounds = np.zeros((0, 4))
            else:
                st = self.off[:-1]
                x, y = self.xy[:, 0], self.xy[:, 1]
                self._bounds = np.column_stack([np.minimum.reduceat(x, st), np.minimum.reduceat(y, st),
                                                np.maximum.reduceat(x, st), np.maximum.reduceat(y, st)])
        return self._bounds

    @property
    def bbox(self) -> tuple | None:
        if not len(self):
            return None
        mn, mx = self.xy.min(0), self.xy.max(0)
        return (float(mn[0]), float(mn[1]), float(mx[0]), float(mx[1]))

    def sizes(self) -> np.ndarray:
        """Per element: a polygon's area (µm²), a line's length (µm), a dot 1."""
        n = len(self)
        out = np.ones(n)
        if not n:
            return out
        st, last = self.off[:-1], self.off[1:] - 1
        a = self.xy
        area, line = self.kind == 0, self.kind == 1
        if area.any():
            nxt = np.arange(1, len(a) + 1)
            nxt[last] = st  # each ring closed: its last point to its first
            cross = a[:, 0] * a[nxt, 1] - a[nxt, 0] * a[:, 1]
            out[area] = 0.5 * np.abs(np.add.reduceat(cross, st))[area]
        if line.any():
            nxt = np.arange(1, len(a) + 1)
            nxt[last] = last  # no closing segment
            seg = np.hypot(*(a[nxt] - a).T)
            out[line] = np.add.reduceat(seg, st)[line]
        return out

    def transformed(self, t) -> "Shapes":
        """Every point through *t* (anything with ``apply((N, 2))``)."""
        xy = np.asarray(t.apply(self.xy), float).reshape(-1, 2) if len(self.xy) else self.xy
        return Shapes(xy, self.off, self.kind, self.dose, self.layer, self.datatype)

    def with_dose(self, dose) -> "Shapes":
        """The same shapes with the dose factors *dose* (a number or one per element)."""
        return Shapes(self.xy, self.off, self.kind, np.broadcast_to(np.asarray(dose, float), (len(self),)).copy(),
                      self.layer, self.datatype)

    def kinds(self) -> np.ndarray:
        """(N,) each element's kind name ("area" / "line" / "dot")."""
        return np.asarray(KIND_NAMES, dtype=object)[self.kind] if len(self) else np.zeros(0, object)

    def first_last(self) -> tuple:
        """((N, 2) each element's first point, (N, 2) its last)."""
        return self.xy[self.off[:-1]], self.xy[self.off[1:] - 1]


def as_shapes(x) -> Shapes:
    """*x* packed: a :class:`Shapes` itself, a :class:`Pattern`'s shapes, or a list of elements packed."""
    if isinstance(x, Shapes):
        return x
    if isinstance(x, Pattern):
        return x.packed()
    return Shapes.from_elements(x)


@dataclass
class Pattern:
    """An ordered collection of exposure elements: a list of them, or a :class:`Shapes` (packed: a large
    pattern – iterating it makes the elements one by one)."""

    elements: list = field(default_factory=list)
    name: str = ""
    source: str = ""

    def __iter__(self) -> Iterator:
        return iter(self.elements)

    def __len__(self) -> int:
        return len(self.elements)

    def __getitem__(self, i):
        return self.elements[i]

    @property
    def is_packed(self) -> bool:
        return isinstance(self.elements, Shapes)

    def packed(self) -> Shapes:
        """The elements as a :class:`Shapes` (a list of them packed)."""
        return self.elements if isinstance(self.elements, Shapes) else Shapes.from_elements(self.elements)

    def add(self, *els) -> "Pattern":
        if isinstance(self.elements, Shapes):
            self.elements = list(self.elements)
        self.elements.extend(els)
        return self

    def by_kind(self, kind: str) -> list:
        return [e for e in self.elements if e.kind == kind]

    @property
    def bbox(self) -> tuple | None:
        if not len(self.elements):
            return None
        if isinstance(self.elements, Shapes):
            return self.elements.bbox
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
        if isinstance(self.elements, Shapes):
            return self.elements.dose.copy()
        return np.array([e.dose_factor for e in self.elements])

    def total_area(self) -> float:
        s = self.packed()
        return float(s.sizes()[s.kind == 0].sum())

    def summary(self) -> dict:
        s = self.packed()
        df = s.dose
        return {
            "polygons": int(np.count_nonzero(s.kind == 0)),
            "lines": int(np.count_nonzero(s.kind == 1)),
            "dots": int(np.count_nonzero(s.kind == 2)),
            "area_um2": float(s.sizes()[s.kind == 0].sum()),
            "bbox": s.bbox,
            "dose_factor_range": (float(df.min()), float(df.max())) if len(df) else None,
        }

    @classmethod
    def concat(cls, patterns: Iterable["Pattern"]) -> "Pattern":
        patterns = list(patterns)
        if any(isinstance(p.elements, Shapes) for p in patterns):
            return cls(Shapes.concat([p.packed() for p in patterns]))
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
    if isinstance(pattern.elements, Shapes):  # packed: only the shapes across the edge cut one by one
        s = pattern.elements
        b = s.bounds()
        inside = (b[:, 0] >= x0) & (b[:, 1] >= y0) & (b[:, 2] <= x1) & (b[:, 3] <= y1)
        if inside.all():
            return pattern, 0
        outside = (b[:, 2] < x0) | (b[:, 0] > x1) | (b[:, 3] < y0) | (b[:, 1] > y1)
        across = np.flatnonzero(~inside & ~outside)
        pieces, src_p = [], []
        for k in across:
            got = clip_pattern(Pattern([s.element(int(k))]), box)[0].elements
            pieces.extend(got)
            src_p.extend([int(k)] * len(got))
        src = np.r_[np.flatnonzero(inside), np.asarray(src_p, np.int64)]  # the file order kept
        both = Shapes.concat([s.take(inside), Shapes.from_elements(pieces)])
        return Pattern(both.take(np.argsort(src, kind="stable")), pattern.name, pattern.source), \
            int(len(s) - np.count_nonzero(inside))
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
    GDS field holds tens of thousands of shapes.  A :class:`Shapes`: its :meth:`Shapes.transformed`."""
    if isinstance(elements, Shapes):
        return elements.transformed(t)
    if not elements:
        return []
    pts = [np.array([[e.x, e.y]], float) if isinstance(e, Dot) else e.points for e in elements]
    n = np.fromiter((len(p) for p in pts), int, len(pts))
    moved = np.asarray(t.apply(np.concatenate(pts)), float)
    ends = np.cumsum(n)
    return [_moved(e, moved[b - k:b]) for e, k, b in zip(elements, n, ends)]


def element_sizes(elements) -> np.ndarray:
    """Per element: a polygon's area (µm²), a line's length (µm), a dot 1 – in one numpy pass."""
    return as_shapes(elements).sizes()
