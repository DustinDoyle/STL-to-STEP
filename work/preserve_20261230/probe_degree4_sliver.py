"""Dump the local neighborhood of a degree-4/5 T-vertex sliver so we can see
why the clean degree-3 merge does not apply, and what the correct collapse is.
"""
import sys
from collections import defaultdict
import numpy as np
import trimesh

sys.path.insert(0, "/home/dustin/cadrev-planar-decimation")
from decimate import collapse_slivers, AREA_EPS, _sliver_geometry

m = trimesh.load("/home/dustin/cadrev-planar-decimation/fixtures/stl/"
                 "Filament_Feeder_Meshbody.stl")
verts = np.asarray(m.vertices, dtype=np.float64)
tris = np.asarray(m.faces, dtype=np.int64)
cv, ct, _n = collapse_slivers(verts, tris)
ct = [tuple(int(x) for x in t) for t in ct]

# build adjacency on the COLLAPSED mesh
edge_to_tris = defaultdict(list)
vert_to_tris = defaultdict(set)
for ti, t in enumerate(ct):
    for x, y in ((t[0], t[1]), (t[1], t[2]), (t[2], t[0])):
        edge_to_tris[(x, y) if x < y else (y, x)].append(ti)
    for v in t:
        vert_to_tris[v].add(ti)

shown = 0
for ti, t in enumerate(ct):
    geo = _sliver_geometry(cv, t)
    if geo is None:
        continue
    (e0, e1), b = geo
    deg = len(vert_to_tris[b])
    if deg <= 3:
        continue                      # already-handled clean case
    print(f"=== sliver tri {t}  endpoints ({e0},{e1})  T-vertex {b}  degree {deg}")
    print("  sliver edge lengths:",
          np.linalg.norm(cv[e0]-cv[b]), np.linalg.norm(cv[e1]-cv[b]),
          np.linalg.norm(cv[e0]-cv[e1]))
    for k in sorted(vert_to_tris[b]):
        print(f"    incident tri {k}: {ct[k]}  "
              f"area={0.5*np.linalg.norm(np.cross(cv[ct[k][1]]-cv[ct[k][0]], cv[ct[k][2]]-cv[ct[k][0]])):.3e}")
    # what edges emanate from b, and what is on the other side
    for v in (e0, e1):
        ev = (b, v) if b < v else (v, b)
        print(f"    edge (b,{v}) shared by tris {edge_to_tris[ev]}")
    # all b-edges
    b_edges = sorted(e for e in edge_to_tris if b in e)
    print("    all b-edges:", [(e, edge_to_tris[e]) for e in b_edges])
    shown += 1
    if shown >= 3:
        break