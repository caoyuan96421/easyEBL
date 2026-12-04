"""Make dose_test.gds: one cell, one write field, everything inside 100 × 100 µm (centred on 0, 0).

Four rows, each shape at the narrowest dimension 0.5, 1, 2, 5, 10, 20 µm (left → right):

    rectangles   width w, height min(4 w, 20 µm)          (0.5 × 2 … 5 × 20, 10 × 20, 20 × 20)
    circles      diameter d
    crosses      arm width a = 0.5 … 10 µm, span min(4 a, 20 µm) (a 20 µm arm would need a ≥ 60 µm span)
    polygons     equilateral triangles of height h = 0.5 … 20 µm, then regular hexagons of width
                 across flats h = 0.5 … 5 µm (the row has no room for larger ones)

All shapes are on layer 1, datatype 0 (plain dose): set the dose steps with the Exposure's Array
group (copies in X / Y and a dose factor increment) to make the dose matrix.

    python examples/litho/make_dose_test.py [out.gds]
"""
from __future__ import annotations

import math
import sys
from pathlib import Path

import gdstk

SIZES = (0.5, 1.0, 2.0, 5.0, 10.0, 20.0)  # narrowest dimension, µm
LAYER, DATATYPE = 1, 0
GAP = 3.0  # µm between neighbouring shapes in a row
ROW_GAP = 4.0  # µm between rows
FIELD = 100.0  # µm


def rect(cx, cy, w, h):
    return [gdstk.rectangle((cx - w / 2, cy - h / 2), (cx + w / 2, cy + h / 2), layer=LAYER, datatype=DATATYPE)]


def circle(cx, cy, d):
    return [gdstk.ellipse((cx, cy), d / 2, tolerance=min(0.005, d / 200), layer=LAYER, datatype=DATATYPE)]


def cross(cx, cy, a, span):
    """A plus of arm width *a* and overall span *span* (one polygon, 12 corners)."""
    s, t = span / 2, a / 2
    pts = [(t, t), (t, s), (-t, s), (-t, t), (-s, t), (-s, -t), (-t, -t), (-t, -s), (t, -s), (t, -t), (s, -t), (s, t)]
    return [gdstk.Polygon([(cx + x, cy + y) for x, y in pts], layer=LAYER, datatype=DATATYPE)]


def triangle(cx, cy, h):
    """Equilateral, point up, height *h* (its narrowest dimension), centred on its bounding box."""
    b = 2 * h / math.sqrt(3)
    pts = [(-b / 2, -h / 2), (b / 2, -h / 2), (0.0, h / 2)]
    return [gdstk.Polygon([(cx + x, cy + y) for x, y in pts], layer=LAYER, datatype=DATATYPE)]


def hexagon(cx, cy, h):
    """Regular, flat top and bottom, width across flats *h* (its narrowest dimension)."""
    r = h / math.sqrt(3)  # circumradius
    pts = [(r * math.cos(math.radians(60 * k)), r * math.sin(math.radians(60 * k))) for k in range(6)]
    return [gdstk.Polygon([(cx + x, cy + y) for x, y in pts], layer=LAYER, datatype=DATATYPE)]


def cross_span(a):
    return min(4 * a, 20.0)


# each row: [(width, height, maker(cx, cy) -> [polygons])] left to right
ROWS = {
    "rectangles": [(w, min(4 * w, 20.0), lambda cx, cy, w=w: rect(cx, cy, w, min(4 * w, 20.0))) for w in SIZES],
    "circles": [(d, d, lambda cx, cy, d=d: circle(cx, cy, d)) for d in SIZES],
    "crosses": [(cross_span(a), cross_span(a), lambda cx, cy, a=a: cross(cx, cy, a, cross_span(a))) for a in SIZES if a <= 10],
    "polygons": [(2 * h / math.sqrt(3), h, lambda cx, cy, h=h: triangle(cx, cy, h)) for h in SIZES]
    + [(2 * h / math.sqrt(3), h, lambda cx, cy, h=h: hexagon(cx, cy, h)) for h in SIZES if h <= 5],
}


def build() -> gdstk.Cell:
    cell = gdstk.Cell("DOSE_TEST")
    rows = list(ROWS.values())
    heights = [max(h for _, h, _ in r) for r in rows]
    widths = [sum(w for w, _, _ in r) + GAP * (len(r) - 1) for r in rows]
    total_h = sum(heights) + ROW_GAP * (len(rows) - 1)
    y_top = total_h / 2
    for r, rh, rw in zip(rows, heights, widths):
        cy = y_top - rh / 2
        x = -rw / 2
        for w, _, make in r:
            cell.add(*make(x + w / 2, cy))
            x += w + GAP
        y_top -= rh + ROW_GAP
    return cell


def main(out: str | None = None) -> Path:
    cell = build()
    (x0, y0), (x1, y1) = cell.bounding_box()
    if x1 - x0 > FIELD or y1 - y0 > FIELD:
        raise SystemExit(f"the pattern is {x1 - x0:.1f} × {y1 - y0:.1f} µm: larger than the {FIELD:g} µm field")
    lib = gdstk.Library(unit=1e-6, precision=1e-9)
    lib.add(cell)
    path = Path(out) if out else Path(__file__).with_name("dose_test.gds")
    lib.write_gds(path)
    print(f"{path}: {len(cell.polygons)} polygons, {x1 - x0:.2f} × {y1 - y0:.2f} µm "
          f"({x0:.2f} … {x1:.2f}, {y0:.2f} … {y1:.2f})")
    return path


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else None)
