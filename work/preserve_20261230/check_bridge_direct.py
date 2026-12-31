"""Test the REAL _bridge_hole + downstream steps on the annulus."""
import sys
sys.path.insert(0, '/home/dustin/cadrev-planar-decimation')
import numpy as np
import decimate as D

V = np.array([
    (0, 0, 0), (4, 0, 0), (4, 4, 0), (0, 4, 0),
    (1, 1, 0), (3, 1, 0), (3, 3, 0), (1, 3, 0),
], dtype=float)
T = np.array([
    [0, 1, 5], [0, 5, 4], [1, 2, 6], [1, 6, 5],
    [2, 3, 7], [2, 7, 6], [3, 0, 4], [3, 4, 7],
], dtype=np.int64)

n, d, loops = D.patch_boundary_loops(V, T)
e1, e2 = D._plane_basis(n)
loops2d = [D._project(V, lp, e1, e2) for lp in loops]
outer, holes = D._orient_loops(loops2d)

poly = [tuple(p) for p in outer]
hole = [tuple(p) for p in holes[0]]
merged = D._bridge_hole(poly, hole)
print('BRIDGE result:', 'None' if merged is None else f'{len(merged)} pts')
if merged is not None:
    print('  merged:', merged)
    print('  signed_area2 =', round(D._signed_area2(merged), 4), '(expect 24)')
    tris = D.ear_clip(merged)
    print('EAR_CLIP result:', 'None' if tris is None else f'{len(tris)} tris')
    if tris is not None:
        print('  tris:', tris)
        # map back: check area of resulting 3D tris
        def area3(ids):
            return sum(float(np.linalg.norm(
                np.cross(V[b] - V[a], V[c] - V[a]))) / 2 for a, b, c in ids)
        print('  area(merged tris via V):', round(area3(
            [(merged[a], merged[b], merged[c]) for a, b, c in tris]), 4)
            if False else 'n/a (2D)')