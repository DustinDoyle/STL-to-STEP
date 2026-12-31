"""Design probe for option C (spike-eliminating collapse).

For every degree>3 sliver T-vertex b in the ORIGINAL Filament_Feeder mesh,
reconstruct b's link cycle, detect collinear consecutive triples (the spike /
straight-run that forces a zero-area ear_clip refill), and dump the local
structure: the collinear vertices' degrees, their incident triangles, and
whether any of them is itself a sliver T-vertex.

Goal: decide the exact option-C move (what must be removed alongside b so the
refill needs NO zero-area triangle).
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


def build_maps(tris):
    edge_to_tris = defaultdict(list)
    vert_to_tris = defaultdict(set)
    for ti, t in enumerate(tris):
        for x, y in ((t[0], t[1]), (t[1], t[2]), (t[2], t[0])):
            edge_to_tris[(x, y) if x < y else (y, x)].append(ti)
        for v in t:
            vert_to_tris[v].add(ti)
    return edge_to_tris, vert_to_tris


def link_cycle(b, tris, vert_to_tris):
    """Mirror of the engine's link-cycle walk. Returns (cycle, link_tris) or
    (None, link_tris) on the same refusals."""
    link_tris = sorted(vert_to_tris[b])
    if len(link_tris) <= 3:
        return None, link_tris
    adj = defaultdict(list)
    for k in link_tris:
        ns = [v for v in tris[k] if v != b]
        if len(ns) != 2:
            return None, link_tris
        x, y = ns
        adj[x].append(y)
        adj[y].append(x)
    for nbrs in adj.values():
        if len(nbrs) != 2 or nbrs[0] == nbrs[1]:
            return None, link_tris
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
    else:
        return None, link_tris
    if len(cycle) != len(adj):
        return None, link_tris
    return cycle, link_tris


def collinear_mid(p, q, r, eps=1e-6):
    """Return the index (0=p,1=q,2=r) of the GEOMETRICALLY middle point of
    three collinear points, or None if not collinear."""
    pr = r - p
    L = float(np.linalg.norm(pr))
    if L < 1e-12:
        return None
    # distance of each point from the line p-r
    def dist(x):
        return float(np.linalg.norm(np.cross(x - p, pr))) / L
    dp, dq, dr = dist(p), dist(q), dist(r)
    if max(dp, dq, dr) > eps * max(L, 1.0):
        return None
    # collinear: the middle one by parameter along the line
    def param(x):
        return float(np.dot(x - p, pr)) / L
    tp, tq, tr = param(p), param(q), param(r)
    order = sorted([(tp, 0), (tq, 1), (tr, 2)], key=lambda t: t[0])
    return order[1][1]  # index of the middle point


def main():
    m = trimesh.load(str(STL), force="mesh")
    verts = np.asarray(m.vertices, dtype=np.float64)
    tris = [tuple(int(x) for x in t)
            for t in np.asarray(m.faces, dtype=np.int64)]
    _, vert_to_tris = build_maps(tris)

    deg3 = deg45 = 0
    spike_cases = []          # (ti, b, deg, cycle, mid_index, collinear_triple)
    clean_cases = []
    nocolinear = 0
    for ti, t in enumerate(tris):
        g = D._sliver_geometry(verts, t)
        if g is None:
            continue
        (e0, e1), b = g
        deg = len(vert_to_tris[b])
        if deg <= 3:
            deg3 += 1
            continue
        deg45 += 1
        cycle, _ = link_cycle(b, tris, vert_to_tris)
        if cycle is None:
            clean_cases.append((ti, b, deg, "no-cycle"))
            continue
        # find a collinear consecutive triple
        k = len(cycle)
        found = None
        for i in range(k):
            p, q, r = cycle[i], cycle[(i + 1) % k], cycle[(i + 2) % k]
            mid = collinear_mid(verts[p], verts[q], verts[r])
            if mid is not None:
                found = (i, mid, (p, q, r))
                break
        if found is None:
            nocolinear += 1
            clean_cases.append((ti, b, deg, "no-collinear"))
        else:
            spike_cases.append((ti, b, deg, cycle, found))

    print(f"degree<=3 slivers: {deg3} (degree-3 merge handles these)")
    print(f"degree>3  slivers: {deg45}")
    print(f"  no collinear triple (clean refill): {nocolinear}")
    print(f"  WITH collinear triple (spike):      {len(spike_cases)}")

    # classify spike geometry: is the middle point strictly between (straight
    # run) or a backtrack (spike tip outside the run)?
    print("\n=== spike cases (first 6, full local structure) ===")
    for (ti, b, deg, cycle, (i, mid, trip)) in spike_cases[:6]:
        p, q, r = trip
        pts = [verts[p], verts[q], verts[r]]
        print(f"\nti={ti} b={b} degree={deg} cycle={cycle}")
        print(f"  collinear triple (cycle pos {i},{i+1},{i+2}) = ({p},{q},{r})"
              f"  geometric-middle idx={mid}")
        for name, vid, pt in zip("pqr", (p, q, r), pts):
            print(f"    {name}={vid}: ({pt[0]:.4f}, {pt[1]:.4f}, {pt[2]:.4f})"
                  f"  degree={len(vert_to_tris[vid])}")
        # for each collinear vertex, is it a sliver T-vertex somewhere?
        for name, vid in zip("pqr", (p, q, r)):
            sl = []
            for kt in sorted(vert_to_tris[vid]):
                gg = D._sliver_geometry(verts, tris[kt])
                if gg is not None:
                    sl.append((kt, gg[1]))
            tag = "SLIVER-T" if sl else ""
            print(f"    {name}={vid} incident tris={sorted(vert_to_tris[vid])} "
                  f"sliver-T-verts={sl} {tag}")

    # histogram: degree of the middle collinear vertex (the spike tip)
    print("\n=== middle-collinear-vertex degree histogram ===")
    dh = defaultdict(int)
    for (ti, b, deg, cycle, (i, mid, trip)) in spike_cases:
        p, q, r = trip
        midvid = (p, q, r)[mid]
        dh[len(vert_to_tris[midvid])] += 1
    print(dict(sorted(dh.items())))


if __name__ == "__main__":
    main()