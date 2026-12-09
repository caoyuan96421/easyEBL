"""Packed patterns (:class:`~easyebl.litho.geometry.Shapes`): the same results as lists of elements, and
GDS files read straight into them."""
import threading

import numpy as np
import pytest

from easyebl.core.transforms import AffineTransform
from easyebl.litho.geometry import (Dot, Pattern, Polygon, Polyline, Shapes, as_shapes, clip_pattern, element_sizes,
                                    rectangle, regular_polygon, transform_elements)
from easyebl.litho.writer import ORDERS, ExposureParameters, build_table, element_bounds, order_elements, order_index, \
    shot_points


def _elements():
    rng = np.random.default_rng(1)
    els = []
    for k in range(40):
        x, y = rng.uniform(-50, 50, 2)
        if k % 7 == 3:
            els.append(Polyline(np.array([[x, y], [x + 3, y + 1], [x + 4, y - 2]]), 0.5 + k / 40, layer=2))
        elif k % 11 == 5:
            els.append(Dot(x, y, 1.5, layer=3))
        elif k % 2:
            els.append(regular_polygon(x, y, 1.0 + k / 20, 6 + k % 5, dose_factor=1 + (k % 3) / 4, layer=1,
                                       datatype=1000 + k % 3))
        else:
            els.append(rectangle(x, y, x + 2, y + 1 + k / 30, dose_factor=0.0 if k == 8 else 1.0, layer=1))
    return els


def _same(a, b):
    """Elements *a* and *b* alike (kind, points, dose, layer, datatype)."""
    assert len(a) == len(b)
    for e, f in zip(a, b):
        assert e.kind == f.kind and e.dose_factor == f.dose_factor and (e.layer, e.datatype) == (f.layer, f.datatype)
        np.testing.assert_allclose(e.points, f.points, atol=1e-12)


def test_packed_round_trip_and_take():
    els = _elements()
    s = Shapes.from_elements(els)
    assert len(s) == len(els) and isinstance(s[0], Polygon) and isinstance(s[3], Polyline)
    _same(list(s), els)
    _same(list(s.take([5, 2, 9])), [els[5], els[2], els[9]])
    mask = np.arange(len(els)) % 3 == 0
    _same(list(s[mask]), [e for e, m in zip(els, mask) if m])
    _same(list(Shapes.concat([s.take(np.arange(10)), s.take(np.arange(10, len(els)))])), els)
    assert s.take(np.arange(len(s))) is s and len(Shapes.empty()) == 0


def test_packed_sizes_bounds_transform():
    els = _elements()
    s = Shapes.from_elements(els)
    want = [e.area if isinstance(e, Polygon) else e.length if isinstance(e, Polyline) else 1.0 for e in els]
    np.testing.assert_allclose(s.sizes(), want)
    np.testing.assert_allclose(element_sizes(els), want)
    np.testing.assert_allclose(s.bounds(), [e.bbox for e in els])
    np.testing.assert_allclose(element_bounds(els), [e.bbox for e in els])
    t = AffineTransform.translation(3, -2) @ AffineTransform.rotation(0.3)
    _same(list(transform_elements(s, t)), transform_elements(els, t))
    p = Pattern(s)
    assert p.is_packed and p.bbox == pytest.approx(Pattern(els).bbox)
    a, b = p.summary(), Pattern(els).summary()
    assert {k: a[k] for k in ("polygons", "lines", "dots")} == {k: b[k] for k in ("polygons", "lines", "dots")}
    assert a["area_um2"] == pytest.approx(b["area_um2"]) and a["dose_factor_range"] == b["dose_factor_range"]
    assert p.total_area() == pytest.approx(Pattern(els).total_area())


def test_packed_clip_as_the_list():
    els = _elements()
    box = (-20.0, -25.0, 30.0, 20.0)
    a, na = clip_pattern(Pattern(els), box)
    b, nb = clip_pattern(Pattern(Shapes.from_elements(els)), box)
    assert na == nb and b.is_packed
    _same(list(b), list(a))


@pytest.mark.parametrize("mode", list(ORDERS))
def test_packed_order_and_table_as_the_list(mode):
    els = _elements()
    s = Shapes.from_elements(els)
    o_list = [id(e) for e in order_elements(els, mode)]
    idx = order_index(s, mode)
    assert [id(els[i]) for i in idx] == o_list
    _same(list(order_elements(s, mode)), [els[i] for i in idx])
    assert mode == "as_is" or order_index(s, mode) is idx  # kept for the same packed shapes
    p = ExposureParameters(order=mode, area_step_um=0.25, line_step_um=0.1, sample_rate=1e6)
    ta, tb = build_table(Pattern(els), p), build_table(Pattern(s), p)
    for name in ("elem", "kind", "n", "dwell", "j", "i0", "flip", "step", "xoff", "xpts", "xdw"):
        np.testing.assert_array_equal(getattr(ta, name), getattr(tb, name), err_msg=name)
    w = (-30.0, -30.0, 10.0, 10.0)
    np.testing.assert_allclose(shot_points(els, p, w), shot_points(s, p, w))


def test_outline_and_snap_of_packed_as_list():
    from easyebl.litho.module.view import Outline

    els = _elements()
    a, b = Outline(els, centre=(1.0, 2.0)), Outline(Shapes.from_elements(els), centre=(1.0, 2.0))
    np.testing.assert_array_equal(a.off, b.off)
    np.testing.assert_array_equal(np.isnan(a.xy), np.isnan(b.xy))
    np.testing.assert_allclose(a.xy[~np.isnan(a.xy)], b.xy[~np.isnan(b.xy)])
    pts, n = b.rings([0, 4])
    assert list(n) == [len(b.shape(0)), len(b.shape(4))]
    np.testing.assert_allclose(pts, np.vstack([b.shape(0), b.shape(4)]))


# ---------------------------------------------------------------------------- GDS
gdstk = pytest.importorskip("gdstk")


@pytest.fixture
def nested_gds(tmp_path):
    """A cell placed in an array, in a cell placed rotated and mirrored; a closing vertex repeated, a
    degenerate polygon."""
    lib = gdstk.Library(unit=1e-6, precision=1e-9)
    leaf = lib.new_cell("LEAF")
    leaf.add(gdstk.rectangle((0, 0), (1, 2), layer=1, datatype=1200))
    leaf.add(gdstk.Polygon([(3, 0), (4, 0), (4, 1), (3, 0)], layer=1, datatype=800))  # closing vertex repeated
    leaf.add(gdstk.Polygon([(5, 0), (6, 0), (5, 0)], layer=1, datatype=800))  # degenerate
    mid = lib.new_cell("MID")
    mid.add(gdstk.Reference(leaf, (10, 0), columns=3, rows=2, spacing=(7, 5)))
    mid.add(gdstk.rectangle((-3, -3), (-2, -1), layer=2))
    top = lib.new_cell("TOP")
    top.add(gdstk.Reference(mid, (100, 50), rotation=0.5, x_reflection=True, magnification=1.5))
    top.add(gdstk.Reference(leaf, (-40, -40)))
    path = tmp_path / "nested.gds"
    lib.write_gds(str(path))
    return path


def test_gds_flattened_as_gdstk(nested_gds):
    from easyebl.litho.gds import load_library, read_gds

    gf = load_library(str(nested_gds))
    assert gf.tops == ["TOP"] and set(gf.names) == {"LEAF", "MID", "TOP"} and gf.encoded == frozenset({1})
    pat = read_gds(nested_gds)
    assert pat.is_packed
    lib = gdstk.read_gds(str(nested_gds), unit=1e-6)
    top = [c for c in lib.cells if c.name == "TOP"][0].copy("F", deep_copy=True)
    top.flatten()
    want = sorted((round(float(np.min(p.points[:, 0])), 6), round(float(np.min(p.points[:, 1])), 6), p.layer, p.datatype)
                  for p in top.polygons if len({tuple(q) for q in p.points}) >= 3)
    got = sorted((round(e.bbox[0], 6), round(e.bbox[1], 6), e.layer, e.datatype) for e in pat)
    assert got == want and len(pat) == 6 * 2 + 1 + 2  # MID: 6 LEAFs + its own; a LEAF in TOP
    tri = [e for e in pat if e.datatype == 800]
    assert all(len(e.points) == 3 for e in tri) and all(e.dose_factor == 0.8 for e in tri)
    assert [e.dose_factor for e in pat if e.layer == 2] == [1.0] * 1


def test_library_extent_reads_once_and_in_parallel(nested_gds):
    from easyebl.litho.schedule import PatternLibrary, PatternSpec

    lib = PatternLibrary()
    assert not lib.is_loaded(str(nested_gds))
    got = []
    ts = [threading.Thread(target=lambda: got.append(lib.library(str(nested_gds)))) for _ in range(4)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert lib.is_loaded(str(nested_gds)) and all(g is got[0] for g in got)
    t = AffineTransform.translation(5, 7) @ AffineTransform.rotation(0.2)
    spec = PatternSpec("gds", str(nested_gds), "TOP", None, t)
    n, bbox = lib.extent(spec)
    pat = lib.get(spec)
    assert n == len(pat) and bbox == pytest.approx(pat.bbox)
    assert lib.get(spec).elements is pat.elements  # the placed copy kept and shared
    cp = lib.get(PatternSpec("gds", str(nested_gds), "LEAF", None, copies=((0, 0, 1.0), (100, 0, 0.5))))
    assert len(cp) == 4 and sorted(e.dose_factor for e in cp)[:2] == [0.4, 0.6]


# ---------------------------------------------------------------------------- very many shapes
def _lattice(n=40, pitch=1.0, r=0.3):
    """n × n holes (hexagons) at *pitch*, the dose rising along x."""
    els = [regular_polygon(i * pitch, j * pitch, r, 6, dose_factor=1.0 + 0.01 * i) for j in range(n) for i in range(n)]
    return Shapes.from_elements(els)


def test_fill_in_chunks_is_the_same(monkeypatch):
    from easyebl.litho import fill

    s = _lattice(12)
    st = np.linspace(0.05, 0.08, len(s))
    whole = fill.raster_spans_arrays(s.xy, s.counts, st, (0.0, 0.0), "x", True)
    monkeypatch.setattr(fill, "SPAN_CHUNK", 7)
    parts = fill.raster_spans_arrays(s.xy, s.counts, st, (0.0, 0.0), "x", True)
    for f in ("poly", "j", "i0", "n", "flip"):
        np.testing.assert_array_equal(getattr(whole, f), getattr(parts, f), err_msg=f)


@pytest.mark.parametrize("how", ["serpentine", "least_travel without numba"])
def test_serpentine_and_least_travel_of_very_many_without_numba_are_back_and_forth_rows(monkeypatch, how):
    from easyebl.litho import writer

    s = _lattice(20)
    monkeypatch.setattr(writer, "USE_JIT", False)
    monkeypatch.setattr(writer, "LEAST_TRAVEL_MAX", 100)
    o = order_index(s, how.split()[0], start=(-5.0, -5.0))
    assert sorted(o) == list(range(len(s)))
    c = s.bounds()[o]
    cx, cy = (c[:, 0] + c[:, 2]) / 2, (c[:, 1] + c[:, 3]) / 2
    assert np.all(np.diff(np.round(cy)) >= 0)  # the rows from the bottom (start below)
    np.testing.assert_allclose(cx[:20], np.arange(20), atol=1e-9)  # the first row from the left
    np.testing.assert_allclose(cx[20:40], np.arange(20)[::-1], atol=1e-9)  # the next back
    jumps = np.hypot(np.diff(cx), np.diff(cy))
    assert jumps.max() <= 1.0 + 1e-9  # never further than the pitch


def test_lod_outline_coverage_and_shapes_in_view(monkeypatch):
    from easyebl.litho.module import view as vmod

    s = _lattice(40)
    lod = vmod.LodOutline(s, None, (100.0, 0.0))
    full = vmod.Outline(s, None, (100.0, 0.0))
    monkeypatch.setattr(vmod, "LOD_VIEW_POINTS", 2000)
    monkeypatch.setattr(vmod, "LOD_GRID", 16)  # cells wider than the pitch: the lattice one block
    assert lod.key(None) == ("cover",)
    cov = lod.view(None)
    xy = cov.xy[~np.isnan(cov.xy[:, 0])]
    # the coverage's outline: the four sides around the lattice
    assert xy[:, 0].min() == pytest.approx(100 - 0.3, abs=1e-6) and xy[:, 0].max() == pytest.approx(100 + 39.3, abs=1e-6)
    assert len(cov.xy) == 4 * 3 and len(full.xy) > 10000 and len(cov.by_dose()) == 40
    assert lod.written_bounds() == pytest.approx(full.written_bounds())
    pc = lod.view((104.5, 4.5, 107.5, 7.5))  # the 3 × 3 holes at 105 … 107, 5 … 7
    assert lod.key((104.5, 4.5, 107.5, 7.5))[0] == "in"
    assert np.count_nonzero(np.isnan(pc.xy[:, 0])) == 3 * 3
    assert lod.view((104.5, 4.5, 107.5, 7.5)) is pc  # the same view: kept


def test_boundary_of_occupied_cells():
    from easyebl.litho.module.view import _boundary

    occ = np.zeros((4, 5), bool)
    occ[1:3, 1:4] = True  # a 3 × 2 block
    xy = _boundary(occ, 10.0, 20.0, 2.0)
    seg = xy.reshape(-1, 3, 2)[:, :2]
    assert len(seg) == 4  # each side one segment
    assert sorted(map(tuple, np.round(seg.reshape(-1, 2), 9))) == sorted(
        [(12, 22), (18, 22), (12, 26), (18, 26), (12, 22), (12, 26), (18, 22), (18, 26)])


def test_pairs_counted_once_and_as_a_row_unique():
    from easyebl.litho.gds import _count_pairs

    rng = np.random.default_rng(3)
    lay = rng.integers(0, 5, 2000)
    dt = rng.integers(-3, 70000, 2000) % 7 * 1000
    pairs, counts = _count_pairs(lay, dt)
    want, wc = np.unique(np.column_stack([lay, dt]), axis=0, return_counts=True)
    np.testing.assert_array_equal(pairs, want)
    np.testing.assert_array_equal(counts, wc)
    p, c = _count_pairs(np.array([1, 1]), np.array([-5, 3]))
    assert p.tolist() == [[1, -5], [1, 3]] and c.tolist() == [1, 1]


def test_field_checks_kept_for_the_same_shapes():
    from easyebl.litho.coords import FieldMap
    from easyebl.litho.schedule import PatternLibrary, _field_checks

    lib = PatternLibrary()
    pat = Pattern(_lattice(10))
    fm = FieldMap()
    a = _field_checks(lib, pat, fm, 50.0, 0.02)
    assert _field_checks(lib, Pattern(pat.elements), fm, 50.0, 0.02) is a  # the same shapes: kept
    assert _field_checks(lib, pat, FieldMap(shift=(1.0, 0.0)), 50.0, 0.02) is not a  # another map
    b = _field_checks(lib, pat, fm, 50.0, 0.04)
    assert b[1] == pytest.approx(a[1] / 4) and b[2] == a[2] and b[3] == a[3] == (100, 0, 0)


def test_compiled_least_travel_is_the_greedy_order():
    """numba's grid search: the nearest unused entry each time (ties: the lower index), as brute force."""
    from easyebl.litho import _jit, writer

    if not _jit.AVAILABLE:
        pytest.skip("numba not installed")

    def brute(ent, ext, start):
        left, cur, out = np.ones(len(ent), bool), np.asarray(start, float), []
        for _ in range(len(ent)):
            d = ((ent - cur) ** 2).sum(axis=1)
            d[~left] = np.inf
            i = int(np.argmin(d))
            out.append(i)
            left[i] = False
            cur = ext[i]
        return np.array(out)

    rng = np.random.default_rng(5)
    e = rng.uniform(-10, 10, (1500, 2))
    g = np.stack(np.meshgrid(np.arange(30.0), np.arange(20.0)), -1).reshape(-1, 2)[rng.permutation(600)]
    line = np.column_stack([np.arange(300.0), np.zeros(300)])
    clusters = np.vstack([rng.normal(0, 0.1, (300, 2)), rng.normal(50, 0.1, (300, 2)), [[1e4, 1e4]]])
    for ent, ext, start in ((e, e + rng.uniform(0, 0.3, e.shape), (0.0, 0.0)), (g, g + [0.5, 0.2], (100.0, 50.0)),
                            (line, line, (150.3, 7.0)), (clusters, clusters, (0.0, 0.0)), (e[:1], e[:1], (0, 0))):
        np.testing.assert_array_equal(writer._least_travel(ent, ext, start), brute(ent, ext, start))
