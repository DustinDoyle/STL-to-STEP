"""Decisive geometry probe for option C.

For the degree>3 slivers of Filament_Feeder, determine for each:
  - the sliver's T-vertex b, its degree, and its endpoints (e0,e1)
  - whether ALL sliver vertices lie on one straight line (the "line" hypothesis)
  - the link polygon: is it a SIMPLE polygon, or does it have a self-overlapping
    (slit) boundary -- i.e. is any link edge a sub-segment of another link edge?
  - the areas of b's incident triangles (are the link tris zero-area too?)
  - for slit cases: which vertex is the spike tip and what would remove it

This decides whether "collapse b + planar refill" is even topologically possible
for the slit cases, or whether option C needs a different move.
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
EPS = 1e-6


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


def on_segment(p, a, c, eps=EPS):
    """Is point p on segment a-c (collinear + within bounds)?"""
    ap = p - a
    ac = c - a
    L = float(np.linalg.norm(ac))
    if L < 1e-12:
        return float(np.linalg.norm(ap)) < eps
    # perpendicular distance
    if float(np.linalg.norm(np.cross(ap, ac))) / L > eps * max(L, 1.0):
        return False
    t = float(np.dot(ap, ac)) / (L * L)
    return -eps <= t <= 1.0 + eps


def tri_area(verts, t):
    v0, v1, v2 = verts[t[0]], verts[t[1]], verts[t[2]]
    return 0.5 * float(np.linalg.norm(np.cross(v1 - v0, v2 - v0)))


def main():
    m = trimesh.load(str(STL), force="mesh")
    verts = np.asarray(m.vertices, dtype=np.float64)
    tris = [tuple(int(x) for x in t)
            for t in np.asarray(m.faces, dtype=np.int64)]
    _, vert_to_tris = build_maps(tris)

    n_sliver = 0
    on_line = 0
    deg_hist = defaultdict(int)
    slit_cases = []
    simple_cases = []
    for ti, t in enumerate(tris):
        g = D._sliver_geometry(verts, t)
        if g is None:
            continue
        (e0, e1), b = g
        n_sliver += 1
        deg = len(vert_to_tris[b])
        deg_hist[deg] += 1
        # line hypothesis: all three sliver verts collinear (they are, by defn)
        # check they lie on a common line shared with neighbours later; for now
        # record b degree and whether degree>3
        if deg <= 3:
            continue
        cycle, link_tris = link_cycle(b, tris, vert_to_tris)
        if cycle is None:
            simple_cases.append((ti, b, deg, "no-cycle"))
            continue
        # link edge census: is any link edge a sub-segment of another?
        k = len(cycle)
        link_edges = [(cycle[i], cycle[(i + 1) % k]) for i in range(k)]
        slit = False
        slit_detail = None
        for (ax, ay) in link_edges:
            for (cx, cy) in link_edges:
                if (ax, ay) == (cx, cy):
                    continue
                # is edge (cx,cy) collinear+contained in edge (ax,ay)?
                p, a, c = verts[cx], verts[ax], verts[ay]
                q, _, _ = verts[cy], verts[ax], verts[ay]
                if on_segment(p, a, c) and on_segment(q, a, c):
                    # (cx,cy) lies on segment (ax,ay): overlapping link edges
                    # -> self-overlapping (slit) hole boundary
                    # also require they are not the same undirected edge
                    if {cx, cy} != {ax, ay}:
                        slit = True
                        slit_detail = ((ax, ay), (cx, cy))
                        break
            if slit:
                break
        # incident tri areas
        areas = [tri_area(verts, tris[kk]) for kk in link_tris]
        n_zero = sum(1 for a in areas if a <= 1e-9)
        if slit:
            slit_cases.append((ti, b, deg, cycle, slit_detail, areas, n_zero))
        else:
            simple_cases.append((ti, b, deg, "simple"))

    print(f"total slivers: {n_sliver}")
    print(f"T-vertex degree histogram: {dict(sorted(deg_hist.items()))}")
    print(f"degree>3 with SIMPLE link: {len(simple_cases)}")
    print(f"degree>3 with SLIT (self-overlapping) link: {len(slit_cases)}")
    print(f"degree>3 no-cycle: {sum(1 for s in simple_cases if s[3]=='no-cycle')}")

    print("\n=== slit cases: link-tri area profile (first 8) ===")
    for (ti, b, deg, cycle, (e_big, e_sub), areas, n_zero) in slit_cases[:8]:
        print(f"ti={ti} b={b} deg={deg} cycle={cycle}")
        print(f"  overlapping link edges: big={e_big} sub={e_sub}")
        print(f"  incident tri areas: {[f'{a:.3e}' for a in areas]}"
              f"  (zero-area count={n_zero})")

    # How many slit cases have ALL link tris zero-area vs mixed?
    all_zero = sum(1 for s in slit_cases if s[6] == len(s[3]) - 1)
    print(f"\nslit cases where every link tri is zero-area: {all_zero}/{len(slit_cases)}")

    # For slit cases, what is the degree of the spike-tip vertex?
    # spike tip = the vertex of the SUB edge that is strictly inside the BIG edge
    tip_hist = defaultdict(int)
    for (ti, b, deg, cycle, (e_big, e_sub), areas, n_zero) in slit_cases:
        (ax, ay), (cx, cy) = e_big, e_sub
        # the sub-edge endpoint(s) that lie strictly inside the big edge
        for v in (cx, cy):
            if on_segment(verts[v], verts[ax], verts[ay]):
                # strictly inside?
                t = float(np.dot(verts[v] - verts[ax], verts[ay] - verts[ax])) \
                    / float(np.dot(verts[ay] - verts[ax], verts[ay] - verts[ax]))
                if 1e-9 < t < 1 - 1e-9:
                    tip_hist[len(vert_to_tris[v])] += 1
    print(f"spike-tip (strictly-interior sub-edge vertex) degree histogram: "
          f"{dict(sorted(tip_hist.items()))}")


if __name__ == "__main__":
    main()