#!/usr/bin/env python3
"""Probe: local topology around degenerate tris in Filament_Feeder.

The 83 degenerates are collinear (mid-vertex on a segment). Dropping them
opens 133 boundary edges. Question: what REAL tris share each degenerate
tri's edges, and is the degenerate a 'sliver flap' attached along its long
edge to a planar region? If the degenerate's short edges (2,3),(3,4) are each
shared with real tris that are coplanar with the long-edge (2,4) neighbor,
then the degenerate + its neighbors may collapse to fewer real faces — i.e.
the fix is to MERGE the sliver into the planar patch, not drop it.
"""
import os
import sys
from collections import defaultdict

for _v in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_v, "1")

sys.path.insert(0, "/home/dustin/cadrev-planar-decimation")
import numpy as np
import trimesh
from decimate import AREA_EPS

FIX = "/home/dustin/cadrev-planar-decimation/fixtures/stl"
name = sys.argv[1] if len(sys.argv) > 1 else "Filament_Feeder_Meshbody.stl"

m = trimesh.load(os.path.join(FIX, name), force="mesh")
V = np.asarray(m.vertices, dtype=np.float64)
T = np.asarray(m.faces, dtype=np.int64)

# edge -> list of tri indices
ef = defaultdict(list)
for fi, f in enumerate(T):
    for a, b in ((f[0], f[1]), (f[1], f[2]), (f[2], f[0])):
        k = (int(a), int(b)) if a < b else (int(b), int(a))
        ef[k].append(fi)

v0, v1, v2 = V[T[:, 0]], V[T[:, 1]], V[T[:, 2]]
norm = np.linalg.norm(np.cross(v1 - v0, v2 - v0), axis=1)
deg = norm <= AREA_EPS
deg_idx = set(np.where(deg)[0].tolist())


def is_deg(fi):
    return fi in deg_idx


# For each degenerate tri, report its 3 edges and the OTHER tri on each edge.
print(f"{name}: {len(T)} tris, {len(deg_idx)} degenerate\n")
for fi in sorted(deg_idx)[:8]:
    a, b, c = (int(x) for x in T[fi])
    # identify the long edge (the segment spanning the other two)
    print(f"deg tri {fi} = ({a},{b},{c})")
    for u, w in ((a, b), (b, c), (c, a)):
        k = (u, w) if u < w else (w, u)
        others = [x for x in ef[k] if x != fi]
        odesc = []
        for o in others:
            tag = "DEG" if is_deg(o) else "real"
            oa, ob, oc = (int(x) for x in T[o])
            odesc.append(f"{o}({tag}:{oa},{ob},{oc})")
        print(f"   edge ({u},{w}) len={np.linalg.norm(V[u]-V[w]):.3f} "
              f"count={len(ef[k])} others: {odesc}")
    print()