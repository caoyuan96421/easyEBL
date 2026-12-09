"""GDSII import (via ``gdstk``) with per-shape dose factors from the datatype.

The dose is decided **layer by layer** over the whole file: a layer whose shapes all have
datatype 0 is written at the plain dose (factor 1); a layer with any other datatype carries
its dose in it – factor = datatype / :data:`DOSE_SCALE` (2/500 → 0.500, 2/1000 → 1.000,
2/1250 → 1.250).  Datatype 0 on such a layer is factor 0 (not written; :func:`dose_summary`
reports it).

Coordinates are returned in µm.  Hierarchy and repetitions are flattened.  A file is read once
into a :class:`GdsFile` – each cell's own shapes packed, and its references – and the gdstk library
is let go (a fractured file of millions of shapes: a few hundred MB, not GBs).
Paths with non-zero width become polygons; zero-width paths become
single-pass lines (if the reader keeps them).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

import numpy as np

from ..core.transforms import AffineTransform
from .geometry import Pattern, Polygon, Polyline, Shapes

__all__ = ["DOSE_SCALE", "dose_factor", "dose_summary", "dose_text", "dose_warnings", "encoded_layers", "read_gds",
           "load_library", "pattern_from_cell", "pattern_from_file", "write_gds", "gds_info", "GDSError", "GdsFile",
           "CellRef", "reference_transform", "layer_mask"]

#: datatype / DOSE_SCALE = the dose factor on a dose-encoded layer
DOSE_SCALE = 1000
MAX_DATATYPE = 65535


class GDSError(RuntimeError):
    pass


def _gdstk():
    try:
        import gdstk
    except ImportError as e:  # pragma: no cover
        raise GDSError("gdstk is required for GDS support (pip install gdstk)") from e
    return gdstk


#: polygons read from gdstk per batch (their point arrays are made per polygon: a batch at a time)
_BATCH = 500_000


def reference_transform(ref) -> AffineTransform:
    """gdstk reference placement (x reflection, magnification, rotation, then origin) as a transform."""
    m = AffineTransform.translation(*ref.origin) @ AffineTransform.rotation(ref.rotation or 0.0) \
        @ AffineTransform.scaling(ref.magnification or 1.0)
    if ref.x_reflection:
        m = m @ AffineTransform.scaling(1.0, -1.0)
    return m


def _ref_offsets(ref) -> np.ndarray | None:
    """(K, 2) the offsets of an array reference's elements (None: a single placement)."""
    rep = ref.repetition
    if rep is None or rep.size <= 1:
        return None
    return np.asarray(rep.get_offsets(), float).reshape(-1, 2)


@dataclass
class CellRef:
    """A reference of a cell: *cell* placed through *transform*, then (an array) at each of *offsets*."""

    cell: str
    transform: AffineTransform
    offsets: np.ndarray | None = None

    def placements(self) -> list:
        """Cell → layout transform of every placement (arrays: one per element)."""
        if self.offsets is None:
            return [self.transform]
        return [AffineTransform.translation(float(x), float(y)) @ self.transform for x, y in self.offsets]


def _polygon_shapes(polys) -> Shapes:
    """gdstk polygons packed (a closing vertex repeated dropped; fewer than 3 vertices left out)."""
    n = len(polys)
    if not n:
        return Shapes.empty()
    parts = []
    for a in range(0, n, _BATCH):
        batch = polys[a:a + _BATCH]
        pts = [p.points for p in batch]
        cnt = np.fromiter(map(len, pts), np.int64, len(pts))
        xy = np.concatenate(pts) if pts else np.zeros((0, 2))
        del pts
        lay = np.fromiter((p.layer for p in batch), np.int32, len(batch))
        dt = np.fromiter((p.datatype for p in batch), np.int32, len(batch))
        off = np.r_[0, np.cumsum(cnt)]
        closing = (cnt > 1) & np.all(xy[off[:-1]] == xy[np.maximum(off[1:] - 1, 0)], axis=1)
        if closing.any():  # drop the repeated last vertex
            keep = np.ones(len(xy), bool)
            keep[(off[1:] - 1)[closing]] = False
            xy = xy[keep]
            cnt = cnt - closing
            off = np.r_[0, np.cumsum(cnt)]
        s = Shapes(xy, off, np.zeros(len(cnt), np.int8), np.ones(len(cnt)), lay, dt)
        if np.any(cnt < 3):
            s = s.take(cnt >= 3)
        parts.append(s)
    return Shapes.concat(parts)


def _path_shapes(paths) -> Shapes:
    """gdstk paths packed: zero width → a line along the spine per layer; else its polygons."""
    els = []
    for path_obj in paths:
        widths = np.atleast_2d(path_obj.widths())
        if bool(np.all(widths == 0)):
            spine = np.array(path_obj.spine(), float)
            if len(spine) < 2:
                continue
            for l, d in zip(path_obj.layers, path_obj.datatypes):
                els.append(Polyline(spine, 1.0, int(l), int(d)))
        else:
            for poly in path_obj.to_polygons():
                try:
                    els.append(Polygon(np.array(poly.points), 1.0, poly.layer, poly.datatype))
                except ValueError:
                    continue  # degenerate
    return Shapes.from_elements(els)


def _with_dose(s: Shapes, encoded) -> Shapes:
    """*s* with each shape's dose factor from its layer / datatype (*encoded*: the dose-encoded layers)."""
    if not len(s):
        return s
    enc = np.isin(s.layer, np.fromiter(encoded, np.int32, len(encoded))) if encoded else np.zeros(len(s), bool)
    return s.with_dose(np.where(enc, s.datatype / DOSE_SCALE, 1.0))


def layer_mask(s: Shapes, layers) -> np.ndarray:
    """(N,) which shapes of *s* the layer selection *layers* keeps (numbers or (layer, datatype) pairs;
    None: all)."""
    if layers is None:
        return np.ones(len(s), bool)
    keep = np.zeros(len(s), bool)
    for sel in layers:
        if isinstance(sel, (tuple, list)):
            keep |= (s.layer == int(sel[0])) & (s.datatype == int(sel[1]))
        else:
            keep |= s.layer == int(sel)
    return keep


class GdsFile:
    """A GDS file read once and held packed: per cell its own shapes (:class:`~.geometry.Shapes`, µm, each
    with its dose factor) and its references; the gdstk library is not kept.  :meth:`flat` gives a cell
    flattened."""

    def __init__(self, cells: dict, refs: dict, tops: list, encoded: frozenset):
        self.cells = cells  # name -> Shapes (the cell's own shapes, file order)
        self.refs = refs  # name -> [CellRef]
        self.names = list(cells)  # file order
        self.tops = list(tops)
        self.encoded = encoded

    @classmethod
    def read(cls, path) -> "GdsFile":
        lib = _gdstk().read_gds(str(path), unit=1e-6)
        try:
            return cls.from_cells(lib.cells, [c.name for c in lib.top_level()])
        finally:
            del lib

    @classmethod
    def from_cells(cls, cells, tops: list) -> "GdsFile":
        """From gdstk cells (of a library read in µm) – every cell referenced among them included."""
        own, refs, seen = {}, {}, set()
        todo = list(cells)
        while todo:
            c = todo.pop(0)
            if c.name in seen:
                continue
            seen.add(c.name)
            own[c.name] = Shapes.concat([_polygon_shapes(c.polygons), _path_shapes(c.paths)])
            rl = []
            for r in c.references:
                if hasattr(r.cell, "name"):
                    rl.append(CellRef(r.cell.name, reference_transform(r), _ref_offsets(r)))
                    todo.append(r.cell)
            refs[c.name] = rl
        lay = np.concatenate([s.layer for s in own.values()]) if own else np.zeros(0, np.int32)
        dt = np.concatenate([s.datatype for s in own.values()]) if own else np.zeros(0, np.int32)
        encoded = frozenset(int(v) for v in np.unique(lay[dt != 0]))
        own = {k: _with_dose(s, encoded) for k, s in own.items()}
        gf = cls(own, refs, tops, encoded)
        gf.pair_counts()  # (counted while reading – a background read: not on the GUI thread later)
        return gf

    def flat(self, name: str, layers=None) -> Shapes:
        """Cell *name* flattened (its own shapes, then every reference's in turn), the layers *layers*
        kept (None: all)."""
        if name not in self.cells:
            raise GDSError(f"cell '{name}' not found")
        memo: dict = {}

        def go(n, depth=0):
            if depth > 64:
                raise GDSError("cell references nested too deep (a reference loop?)")
            hit = memo.get(n)
            if hit is not None:
                return hit
            s = self.cells[n]
            parts = [s if layers is None else s.take(layer_mask(s, layers))]
            for r in self.refs.get(n, []):
                c = go(r.cell, depth + 1)
                if not len(c):
                    continue
                c = c.transformed(r.transform)
                if r.offsets is not None:
                    c = _tiled(c, r.offsets)
                parts.append(c)
            memo[n] = out = Shapes.concat(parts)
            return out

        return go(name)

    def pairs(self) -> tuple:
        """(layer, datatype) arrays of every shape of every cell (not flattened)."""
        if not self.cells:
            return np.zeros(0, np.int32), np.zeros(0, np.int32)
        return (np.concatenate([s.layer for s in self.cells.values()]),
                np.concatenate([s.datatype for s in self.cells.values()]))

    def pair_counts(self) -> tuple:
        """((P, 2) the (layer, datatype) pairs of the file, (P,) how many shapes each – per cell
        definition), counted once and kept."""
        hit = getattr(self, "_pair_counts", None)
        if hit is None:
            hit = self._pair_counts = _count_pairs(*self.pairs())
        return hit


def _count_pairs(lay, dt) -> tuple:
    """((P, 2) distinct (layer, datatype) pairs in order, (P,) their counts): one 1-D unique of a
    combined key (a row-wise unique of millions of shapes takes seconds)."""
    if not len(lay):
        return np.zeros((0, 2), np.int64), np.zeros(0, np.int64)
    key = (np.asarray(lay, np.int64) << 32) + (np.asarray(dt, np.int64) + 2 ** 31)  # (sorts as the pairs)
    u, c = np.unique(key, return_counts=True)
    return np.column_stack([u >> 32, (u & 0xFFFFFFFF) - 2 ** 31]), c


def _tiled(s: Shapes, offsets: np.ndarray) -> Shapes:
    """*s* repeated at each of *offsets* (K, 2), copy after copy."""
    k, nv = len(offsets), len(s.xy)
    xy = (s.xy[None, :, :] + offsets[:, None, :]).reshape(-1, 2)
    off = np.r_[0, (s.off[None, 1:] + (np.arange(k) * nv)[:, None]).ravel()]
    return Shapes(xy, off, np.tile(s.kind, k), np.tile(s.dose, k), np.tile(s.layer, k), np.tile(s.datatype, k))


def _shapes_ld(lib):
    """(layer, datatype) arrays of every shape of every cell of a library (a :class:`GdsFile` or a gdstk
    library; not flattened)."""
    if isinstance(lib, GdsFile):
        return lib.pairs()
    ld = []
    for c in lib.cells:
        for p in c.polygons:
            ld.append((p.layer, p.datatype))
        for p in c.paths:
            ld.extend(zip(p.layers, p.datatypes))
    a = np.asarray(ld, np.int64).reshape(-1, 2)
    return a[:, 0], a[:, 1]


def encoded_layers(lib) -> frozenset:
    """The layers of *lib* that carry the dose in the datatype (any datatype other than 0)."""
    if isinstance(lib, GdsFile):
        return lib.encoded
    lay, dt = _shapes_ld(lib)
    return frozenset(int(v) for v in np.unique(lay[dt != 0]))


def dose_factor(layer: int, datatype: int, encoded) -> float:
    """The dose factor of a shape on *layer* / *datatype* (*encoded*: :func:`encoded_layers`)."""
    return datatype / DOSE_SCALE if layer in encoded else 1.0


def dose_summary(lib, layers: Iterable | None = None) -> dict:
    """{layer: {"levels": sorted dose factors, "uniform": bool, "zero": shapes with datatype 0 on an
    encoded layer}} of the layers kept by *layers* (None: all) – counted per cell definition."""
    layers = list(layers) if layers is not None else None
    enc = encoded_layers(lib)
    pairs, counts = lib.pair_counts() if isinstance(lib, GdsFile) else _count_pairs(*_shapes_ld(lib))
    out: dict = {}
    for (l, d), c in zip(pairs.tolist(), counts.tolist()):
        if not _layer_ok(l, d, layers):
            continue
        e = out.setdefault(l, {"levels": set(), "uniform": l not in enc, "zero": 0})
        e["levels"].add(dose_factor(l, d, enc))
        if l in enc and d == 0:
            e["zero"] += c
    for e in out.values():
        e["levels"] = sorted(e["levels"])
    return dict(sorted(out.items()))


def dose_warnings(summary: dict) -> list:
    """The warnings of a :func:`dose_summary`: datatype 0 among dose-encoded datatypes."""
    return [f"layer {l}: {e['zero']} shape(s) with datatype 0 among dose-encoded datatypes → dose 0, not written"
            for l, e in summary.items() if e["zero"]]


def dose_text(summary: dict) -> str:
    """One line per layer: "layer 1: uniform (datatype 0)", "layer 2: dose factor 0.500 … 1.000 (2 levels)"."""
    parts = []
    for l, e in summary.items():
        lv = [v for v in e["levels"] if v > 0]
        if e["uniform"]:
            t = "uniform (datatype 0)"
        elif len(lv) == 1:
            t = f"dose factor {lv[0]:.3f}"
        elif lv:
            t = f"dose factor {lv[0]:.3f} … {lv[-1]:.3f} ({len(lv)} levels)"
        else:
            t = "dose 0"
        if e["zero"]:
            t += f"; {e['zero']} shape(s) datatype 0 → dose 0 ⚠"
        parts.append(f"layer {l}: {t}")
    return "\n".join(parts) or "no shapes on the selected layers"


def _layer_ok(layer: int, datatype: int, layers) -> bool:
    if layers is None:
        return True
    for sel in layers:
        if isinstance(sel, (tuple, list)):
            if (layer, datatype) == tuple(sel):
                return True
        elif layer == sel:
            return True
    return False


def gds_info(path: str) -> dict:
    """Cells, top cells and (layer, datatype) pairs present in a file."""
    gdstk = _gdstk()
    lib = gdstk.read_gds(str(path), unit=1e-6)
    pairs = set()
    for c in lib.cells:
        for p in c.polygons:
            pairs.add((p.layer, p.datatype))
        for p in c.paths:
            for l, d in zip(p.layers, p.datatypes):
                pairs.add((l, d))
    return {
        "cells": [c.name for c in lib.cells],
        "top": [c.name for c in lib.top_level()],
        "layers": sorted(pairs),
        "unit_um": 1.0,
    }


def read_gds(
    path: str,
    cell: str | None = None,
    layers: Iterable | None = None,
    stats: dict | None = None,
) -> Pattern:
    """Load a GDS file into a :class:`Pattern` (µm, flattened, packed).

    ``layers``: iterable of layer numbers or (layer, datatype) tuples to keep.
    ``stats``: optional dict filled with counts per dose source ("uniform" / "datatype").
    """
    gf = load_library(path)
    if cell is None:
        if len(gf.tops) != 1:
            raise GDSError(f"file has {len(gf.tops)} top cells {gf.tops}; specify one")
        cell = gf.tops[0]
    pat = pattern_from_file(gf, cell, layers, stats)
    pat.source = str(path)
    return pat


def load_library(path: str) -> GdsFile:
    """A GDS file read once (:class:`GdsFile`, µm), then :func:`pattern_from_file` per cell."""
    return GdsFile.read(path)


def _stats(s: Shapes, encoded, stats: dict | None) -> None:
    if stats is None or not len(s):
        return
    enc = np.isin(s.layer, np.fromiter(encoded, np.int32, len(encoded))) if encoded else np.zeros(len(s), bool)
    n = int(np.count_nonzero(enc))
    stats.update({k: v for k, v in (("datatype", n), ("uniform", len(s) - n)) if v})


def pattern_from_file(gf: GdsFile, cell: str, layers: Iterable | None = None, stats: dict | None = None) -> Pattern:
    """Cell *cell* of *gf* flattened into a packed :class:`Pattern` (the layers *layers* kept)."""
    s = gf.flat(cell, list(layers) if layers is not None else None)
    _stats(s, gf.encoded, stats)
    return Pattern(s, name=cell)


def pattern_from_cell(
    src,
    layers: Iterable | None = None,
    encoded=None,
    stats: dict | None = None,
) -> Pattern:
    """Flatten a gdstk cell (of a library read in µm) into a packed :class:`Pattern`; *src* is not
    modified.  *encoded*: the dose-encoded layers of the file (:func:`encoded_layers`; None: those of
    *src* and the cells it places)."""
    gf = GdsFile.from_cells([src], [src.name])
    s = gf.flat(src.name, list(layers) if layers is not None else None)
    enc = gf.encoded if encoded is None else frozenset(encoded)
    if encoded is not None:
        s = _with_dose(s, enc)
    _stats(s, enc, stats)
    return Pattern(s, name=src.name)


def write_gds(pattern: Pattern, path: str, cell_name: str = "TOP", layer: int | None = None) -> None:
    """Write a pattern's polygons to GDS (lines are skipped), each with its dose factor as the
    datatype (factor × :data:`DOSE_SCALE`: the file reads back with the same doses)."""
    gdstk = _gdstk()
    lib = gdstk.Library(unit=1e-6, precision=1e-9)
    c = lib.new_cell(cell_name)
    for e in pattern:
        if not isinstance(e, Polygon):
            continue
        dt = int(round(e.dose_factor * DOSE_SCALE))
        if not 0 <= dt <= MAX_DATATYPE:
            raise GDSError(f"dose factor {e.dose_factor:g} does not fit a datatype (0 … {MAX_DATATYPE / DOSE_SCALE:g})")
        lay = e.layer if layer is None and e.layer is not None else (layer or 0)
        c.add(gdstk.Polygon(e.points, layer=lay, datatype=dt))
    lib.write_gds(str(path))
