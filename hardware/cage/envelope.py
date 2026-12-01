"""The largest board the cage can hold: for a depth band [z0, z1] (z = 0 is the middle ring, + toward the front ring),
the biggest rectangle centred on the heart's mirror axis that keeps CLEAR mm from every rod, checked against the real
rods (rod_gap). Prints a table of width -> max height and where it sits.

usage: .venv/Scripts/python envelope.py [clear_mm]
"""
import sys
from pathlib import Path

import numpy as np
from shapely.geometry import LineString, box

sys.path.insert(0, str(Path(__file__).resolve().parent))
import heartcage as HC  # noqa: E402

CLEAR = float(sys.argv[1]) if len(sys.argv) > 1 else 2.0
cage = HC.Cage()


def usable(z0, z1):
    """Inside of the strut surface over [z0, z1], inset by the clearance plus the rod radius."""
    zs = sorted({z0, z1, *[z for z in HC.ZR if z0 < z < z1]})
    poly = None
    for z in zs:
        p = cage.section(z).buffer(-(CLEAR + HC.SR), join_style="round")
        poly = p if poly is None else poly.intersection(p)
    return poly


def best_rect(poly, w):
    """Max-height rectangle of width w centred on x = 0 inside poly: the common y interval of its vertical chords."""
    lo, hi = -1e9, 1e9
    cy = poly.centroid.y
    for x in np.linspace(-w / 2, w / 2, 41):
        chord = poly.intersection(LineString([(x, -200), (x, 200)]))
        parts = list(getattr(chord, "geoms", [chord]))
        seg = next((g for g in parts if not g.is_empty and min(g.coords[0][1], g.coords[-1][1]) <= cy
                    <= max(g.coords[0][1], g.coords[-1][1])), None)
        if seg is None:
            return None
        ys = sorted((seg.coords[0][1], seg.coords[-1][1]))
        lo, hi = max(lo, ys[0]), min(hi, ys[1])
    return (lo, hi) if hi > lo else None


def table(z0, z1, widths):
    poly = usable(z0, z1)
    rows = []
    for w in widths:
        r = best_rect(poly, w)
        if r is None:
            continue
        lo, hi = r
        gap = HC.rod_gap(cage, box(-w / 2, lo, w / 2, hi), z0, z1)  # the real rods, as a check
        rows.append((w, hi - lo, lo, hi, gap))
    return rows


if __name__ == "__main__":
    print(f"cage {HC.H['width']:.0f} mm, clearance {CLEAR} mm to every rod; y = 0 is the heart's bbox centre, +y up")
    for z0, z1, what in ((-0.8, 0.8, "a bare 1.6 mm board on the middle ring"),
                         (-5.0, 5.0, "board + parts, 10 mm deep, centred on the middle ring"),
                         (-8.0, 8.0, "16 mm deep (board + module on sockets + cell behind)"),
                         (-11.0, 11.0, "22 mm deep")):
        print(f"\n== z {z0:+.1f} .. {z1:+.1f} mm: {what}")
        for w, h, lo, hi, gap in table(z0, z1, range(30, 76, 5)):
            print(f"  W {w:4.0f}  x  H {h:5.1f}   (y {lo:+6.1f} .. {hi:+6.1f})   real rod gap {gap:4.2f} mm")
