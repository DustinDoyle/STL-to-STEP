"""Probe: after sliver collapse, what are the residual degenerate tris?

Distinguishes (a) near-degenerate tris with cross-norm in (AREA_EPS, 2*AREA_EPS]
that verify_invariants counts but collapse ignores, from (b) true collinear
slivers that the topology gate refused to collapse.
"""
import sys
import numpy as np
import trimesh

sys.path.insert(0, "/home/dustin/cadrev-planar-decimation")
from decimate import (decimate_mesh, collapse_slivers, AREA_EPS,
                      _sliver_geometry, _edge_census)

m = trimesh.load("/home/dustin/cadrev-planar-decimation/fixtures/stl/"
                 "Filament_Feeder_Meshbody.stl")
verts = np.asarray(m.vertices, dtype=np.float64)
tris = np.asarray(m.faces, dtype=np.int64)

# collapse only (no decimation) to isolate the collapse behaviour
cv, ct, _n = collapse_slivers(verts, tris)
print("after collapse_slivers:")
print("  n_tris", len(tris), "->", len(ct))

# classify every tri of the collapsed mesh by cross-norm bucket
cr = np.cross(cv[ct[:, 1]] - cv[ct[:, 0]], cv[ct[:, 2]] - cv[ct[:, 0]])
norms = np.linalg.norm(cr, axis=1)
n_le_eps = int((norms <= AREA_EPS).sum())
n_mid = int(((norms > AREA_EPS) & (norms <= 2.0 * AREA_EPS)).sum())
print("  cross-norm <= AREA_EPS        :", n_le_eps)
print("  AREA_EPS < norm <= 2*AREA_EPS :", n_mid)

# Of the <=AREA_EPS ones, how many are still recognisable collinear slivers?
still_sliver = 0
non_sliver_degen = 0
for i, t in enumerate(ct):
    if norms[i] > AREA_EPS:
        continue
    if _sliver_geometry(cv, t) is not None:
        still_sliver += 1
    else:
        non_sliver_degen += 1
print("  of <=EPS: still-collinear-sliver:", still_sliver)
print("  of <=EPS: coincident/other degen:", non_sliver_degen)

# For the still-sliver ones, why refused? check T-vertex degree + T1/T2 sharing.
from collections import defaultdict
edge_to_tris = defaultdict(list)
vert_to_tris = defaultdict(set)
for ti in range(len(ct)):
    t = tuple(int(x) for x in ct[ti])
    for x, y in ((t[0], t[1]), (t[1], t[2]), (t[2], t[0])):
        edge_to_tris[(x, y) if x < y else (y, x)].append(ti)
    for v in t:
        vert_to_tris[v].add(ti)

reasons = defaultdict(int)
for ti in range(len(ct)):
    t = tuple(int(x) for x in ct[ti])
    if norms[ti] > AREA_EPS:
        continue
    geo = _sliver_geometry(cv, t)
    if geo is None:
        continue
    (e0, e1), b = geo
    eb0 = (e0, b) if e0 < b else (b, e0)
    eb1 = (e1, b) if e1 < b else (b, e1)
    t1 = [k for k in edge_to_tris[eb0] if k != ti]
    t2 = [k for k in edge_to_tris[eb1] if k != ti]
    if len(t1) != 1 or len(t2) != 1:
        reasons["short-edge not manifold"] += 1
        continue
    t1, t2 = t1[0], t2[0]
    if t1 == t2:
        reasons["T1==T2"] += 1
        continue
    if vert_to_tris[b] != {ti, t1, t2}:
        reasons[f"T-vert degree {len(vert_to_tris[b])}"] += 1
        continue
    d = None
    for v in ct[t1]:
        if v != e0 and v != b:
            d = int(v)
            break
    if d is None or d not in ct[t2]:
        reasons["T1/T2 do not share apex edge"] += 1
        continue
    reasons["SHOULD HAVE COLLAPSED?"] += 1

print("  refusal reasons for still-sliver:")
for k, v in sorted(reasons.items()):
    print(f"    {k}: {v}")