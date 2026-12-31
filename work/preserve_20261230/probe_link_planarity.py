"""Decide the general algorithm: for each residual sliver, is b's LINK planar?
If the link k-cycle is planar, 'remove b + planar-refill' is geometry-preserving.
Also test the candidate operation directly (simulate + check invariants).
"""
import sys
from collections import defaultdict
import numpy as np
import trimesh

sys.path.insert(0, "/home/dustin/cadrev-planar-decimation")
from decimate import collapse_slivers, _sliver_geometry, AREA_EPS

m = trimesh.load("/home/dustin/cadrev-planar-decimation/fixtures/stl/"
                 "Filament_Feeder_Meshbody.stl")
verts = np.asarray(m.vertices, dtype=np.float64)
tris = np.asarray(m.faces, dtype=np.int64)
cv, ct, _n = collapse_slivers(verts, tris)
ct = [tuple(int(x) for x in t) for t in ct]

vert_to_tris = defaultdict(set)
for ti, t in enumerate(ct):
    for v in t:
        vert_to_tris[v].add(ti)

def link_neighbors(b):
    return sorted({v for tt in vert_to_tris[b] for v in ct[tt] if v != b})

def link_planar(b, tol=1e-8):
    nb = link_neighbors(b)
    if len(nb) < 3:
        return True, 0.0
    # fit a plane through b's position using the neighbors; measure residual
    P = cv[nb] - cv[b]
    # SVD: smallest singular value ~ distance from plane through b
    s = np.linalg.svd(P, compute_uv=False)
    # normal = last right-singular vector; residual = s[-1]
    return True, float(s[-1])

stats = defaultdict(int)
max_resid = 0.0
for ti, t in enumerate(ct):
    geo = _sliver_geometry(cv, t)
    if geo is None:
        continue
    (e0, e1), b = geo
    deg = len(vert_to_tris[b])
    ok, resid = link_planar(b)
    max_resid = max(max_resid, resid)
    stats[deg] += 1

print("residual sliver count by T-vertex degree:", dict(stats))
print("max link planarity residual (SVD smallest sing val):", max_resid)
print("(residual ~0 => link neighbors coplanar with b => planar refill safe)")