"""Exhaustive single-case dump: full local structure of one slit sliver.

Resolves the ambiguity: is b ON the line of its collinear neighbours? Which
link triangles are zero-area and what is each one's T-vertex? This determines
the correct option-C move.
"""
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np
import trimesh

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import decimate as D  # noqa: E402

STL = ROOT / "fixtures" / "stl" / "Filament_Feeder_Meshbody.stl"
TARGET_TI = 9872


def build_maps(tris):
    edge_to_tris = defaultdict(list)
    vert_to_tris = defaultdict(set)
    for ti, t in enumerate(tris):
        for x, y in ((t[0], t[1]), (t[1], t[2]), (t[2], t[0])):
            edge_to_tris[(x, y) if x < y else (y, x)].append(ti)
        for v in t:
            vert_to_tris[v].add(ti)
    return edge_to_tris, vert_to_tris


def area(verts, t):
    v0, v1, v2 = verts[t[0]], verts[t[1]], verts[t[2]]
    return 0.5 * float(np.linalg.norm(np.cross(v1 - v0, v2 - v0)))


def tvert_of(verts, t):
    g = D._sliver_geometry(verts, t)
    if g is None:
        return None
    (e0, e1), b = g
    return b, (e0, e1)


def main():
    m = trimesh.load(str(STL), force="mesh")
    verts = np.asarray(m.vertices, dtype=np.float64)
    tris = [tuple(int(x) for x in t)
            for t in np.asarray(m.faces, dtype=np.int64)]
    edge_to_tris, vert_to_tris = build_maps(tris)

    ti = TARGET_TI
    t = tris[ti]
    g = D._sliver_geometry(verts, t)
    (e0, e1), b = g
    print(f"=== sliver ti={ti} ===")
    print(f"  tri vertices: {t}")
    print(f"  endpoints (e0,e1) = ({e0},{e1}),  T-vertex b = {b}")
    print(f"  b pos   = {verts[b]}")
    print(f"  e0 pos  = {verts[e0]}")
    print(f"  e1 pos  = {verts[e1]}")
    print(f"  area    = {area(verts, t):.3e}")

    print(f"\n=== all triangles incident to b={b} (degree {len(vert_to_tris[b])}) ===")
    for k in sorted(vert_to_tris[b]):
        tk = tris[k]
        a = area(verts, tk)
        tv = tvert_of(verts, tk)
        tvs = f"T-vert={tv[0]} endpoints={tv[1]}" if tv else "not-a-sliver"
        mark = " <== THIS SLIVER" if k == ti else ""
        print(f"  tri {k}: {tk}  area={a:.3e}  {tvs}{mark}")

    print(f"\n=== link cycle of b ===")
    link_tris = sorted(vert_to_tris[b])
    adj = defaultdict(list)
    for k in link_tris:
        ns = [v for v in tris[k] if v != b]
        x, y = ns
        adj[x].append(y)
        adj[y].append(x)
    start = next(iter(adj))
    cycle = [start]
    prev = start
    cur = adj[start][0]
    for _ in range(len(adj) + 1):
        cycle.append(cur)
        a_, c_ = adj[cur]
        nxt = a_ if a_ != prev else c_
        if nxt == start:
            break
        prev, cur = cur, nxt
    print(f"  cycle = {cycle}")
    for i in range(len(cycle)):
        x, y = cycle[i], cycle[(i + 1) % len(cycle)]
        print(f"  link edge ({x},{y})")

    print(f"\n=== collinearity of b with each link neighbour ===")
    for v in cycle:
        # is v collinear with b and ... check b, v and the line direction
        pass
    # check: for each pair of neighbours, is b on the line through them?
    print("  Is b collinear with neighbour pairs (i.e. does b lie on a link line)?")
    n = len(cycle)
    for i in range(n):
        for j in range(i + 1, n):
            u, w = cycle[i], cycle[j]
            # b on line (u,w)?
            cr = np.cross(verts[w] - verts[u], verts[b] - verts[u])
            ln = float(np.linalg.norm(cr))
            base = float(np.linalg.norm(verts[w] - verts[u]))
            if base > 1e-9 and ln / base < 1e-6:
                print(f"    b IS on line through neighbours ({u},{w})  [resid={ln/base:.2e}]")

    print(f"\n=== positions of all link neighbours ===")
    for v in cycle:
        print(f"  {v}: {verts[v]}  degree={len(vert_to_tris[v])}")


if __name__ == "__main__":
    main()