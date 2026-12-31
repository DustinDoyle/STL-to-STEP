"""Full local structure of a degree-4/5 T-vertex sliver: print the sliver, its
two short-edge neighbours, the chord-opposite triangle, and b's whole link cycle,
so we can derive the correct general collapse.
"""
import sys
from collections import defaultdict
import numpy as np
import trimesh

sys.path.insert(0, "/home/dustin/cadrev-planar-decimation")
from decimate import collapse_slivers, _sliver_geometry

m = trimesh.load("/home/dustin/cadrev-planar-decimation/fixtures/stl/"
                 "Filament_Feeder_Meshbody.stl")
verts = np.asarray(m.vertices, dtype=np.float64)
tris = np.asarray(m.faces, dtype=np.int64)
cv, ct, _n = collapse_slivers(verts, tris)
ct = [tuple(int(x) for x in t) for t in ct]

edge_to_tris = defaultdict(list)
vert_to_tris = defaultdict(set)
for ti, t in enumerate(ct):
    for x, y in ((t[0], t[1]), (t[1], t[2]), (t[2], t[0])):
        edge_to_tris[(x, y) if x < y else (y, x)].append(ti)
    for v in t:
        vert_to_tris[v].add(ti)

def other_tri(edge, exclude):
    ks = [k for k in edge_to_tris[edge] if k != exclude]
    return ks[0] if len(ks) == 1 else None

shown = 0
for ti, t in enumerate(ct):
    geo = _sliver_geometry(cv, t)
    if geo is None:
        continue
    (e0, e1), b = geo
    if len(vert_to_tris[b]) <= 3:
        continue
    print(f"=== sliver {t}: endpoints ({e0},{e1}), T-vertex {b}, "
          f"degree {len(vert_to_tris[b])}")
    # short-edge neighbours
    eb0 = (e0, b) if e0 < b else (b, e0)
    eb1 = (e1, b) if e1 < b else (b, e1)
    T1 = other_tri(eb0, ti)
    T2 = other_tri(eb1, ti)
    print(f"  T1 across (e0,b) = {ct[T1] if T1 is not None else 'BOUNDARY'}")
    print(f"  T2 across (b,e1) = {ct[T2] if T2 is not None else 'BOUNDARY'}")
    # chord-opposite
    ec = (e0, e1) if e0 < e1 else (e1, e0)
    Topp = other_tri(ec, ti)
    print(f"  T_opp across chord (e0,e1) = "
          f"{ct[Topp] if Topp is not None else 'BOUNDARY'}")
    # b's link cycle: neighbours of b in order
    neigh = sorted({v for tt in vert_to_tris[b] for v in ct[tt] if v != b})
    print(f"  b neighbours (link verts): {neigh}")
    # For each neighbour, the triangle connecting it to the next in link order:
    print(f"  link triangles at b:")
    for k in sorted(vert_to_tris[b]):
        vs = [v for v in ct[k] if v != b]
        print(f"    tri {k}: (b, {vs[0]}, {vs[1]})  "
              f"area={0.5*np.linalg.norm(np.cross(cv[ct[k][1]]-cv[ct[k][0]], cv[ct[k][2]]-cv[ct[k][0]])):.3e}")
    shown += 1
    if shown >= 2:
        break