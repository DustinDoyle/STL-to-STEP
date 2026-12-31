"""Dump the local structure of an UNRESOLVED slit sliver (spike-tip merge
fails).  Determine what extra move is needed."""
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np
import trimesh

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import decimate as D  # noqa: E402

STL = ROOT / "fixtures" / "stl" / "Filament_Feeder_Meshbody.stl"
TARGET_TI = 25506


def build_maps(tris):
    vert_to_tris = defaultdict(set)
    for ti, t in enumerate(tris):
        for v in t:
            vert_to_tris[v].add(ti)
    return vert_to_tris


def area(verts, t):
    v0, v1, v2 = verts[t[0]], verts[t[1]], verts[t[2]]
    return 0.5 * float(np.linalg.norm(np.cross(v1 - v0, v2 - v0)))


def tvert(verts, t):
    g = D._sliver_geometry(verts, t)
    if g is None:
        return None
    (e0, e1), b = g
    return b, (e0, e1)


def link_cycle(b, tris, vert_to_tris):
    link_tris = sorted(vert_to_tris[b])
    adj = defaultdict(list)
    for k in link_tris:
        ns = [v for v in tris[k] if v != b]
        if len(ns) != 2:
            return None
        x, y = ns
        adj[x].append(y)
        adj[y].append(x)
    start = next(iter(adj))
    cycle = [start]
    prev = start
    cur = adj[start][0]
    for _ in range(len(adj) + 1):
        cycle.append(cur)
        a, c = adj[cur]
        nxt = a if a != prev else c
        if nxt == start:
            break
        prev, cur = cur, nxt
    return cycle


def main():
    m = trimesh.load(str(STL), force="mesh")
    verts = np.asarray(m.vertices, dtype=np.float64)
    tris = [tuple(int(int(x)) for x in t)
            for t in np.asarray(m.faces, dtype=np.int64)]
    vert_to_tris = build_maps(tris)

    ti = TARGET_TI
    t = tris[ti]
    (e0, e1), b = D._sliver_geometry(verts, t)
    print(f"=== sliver ti={ti} ===")
    print(f"  tri={t}  b={b}  endpoints=({e0},{e1})")
    print(f"  b pos={verts[b]}")
    print(f"  e0 pos={verts[e0]}")
    print(f"  e1 pos={verts[e1]}")

    print(f"\n=== triangles incident to b={b} (deg {len(vert_to_tris[b])}) ===")
    for k in sorted(vert_to_tris[b]):
        tk = tris[k]
        tv = tvert(verts, tk)
        tvs = f"T-vert={tv[0]} eps={tv[1]}" if tv else "normal"
        print(f"  tri {k}: {tk} area={area(verts,tk):.3e} {tvs}")

    cycle = link_cycle(b, tris, vert_to_tris)
    print(f"\n=== link cycle of b ===\n  {cycle}")

    # the spike tip for this case (from the unresolved list): 8031
    tip = 8031
    print(f"\n=== spike tip {tip} ===")
    print(f"  pos={verts[tip]}  degree={len(vert_to_tris[tip])}")
    print(f"  triangles incident to tip:")
    for k in sorted(vert_to_tris[tip]):
        tk = tris[k]
        tv = tvert(verts, tk)
        tvs = f"T-vert={tv[0]} eps={tv[1]}" if tv else "normal"
        print(f"    tri {k}: {tk} area={area(verts,tk):.3e} {tvs}")
    tip_cycle = link_cycle(tip, tris, vert_to_tris)
    print(f"  link cycle of tip: {tip_cycle}")

    print(f"\n=== positions of all vertices on b's link ===")
    for v in cycle:
        print(f"  {v}: {verts[v]} deg={len(vert_to_tris[v])}")


if __name__ == "__main__":
    main()