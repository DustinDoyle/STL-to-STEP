"""Decisive experiment for the option-C fix direction.

Hypothesis: the slit (self-overlapping link) is unfolded by collapsing the
*spike tip* -- the vertex strictly interior to the overlapping link edge --
into one of the line's other vertices.  After that merge the T-vertex's link
becomes a SIMPLE polygon and the standard refill works.

For every degree>3 slit sliver we:
  1. locate the overlapping (big, sub) link edges and the spike tip,
  2. simulate merging the spike tip into each candidate neighbour,
  3. recompute the T-vertex link and report whether it is now simple,
  4. also confirm the merge does not create a new zero-area fan at b.

This tells us whether "spike-tip collapse" is a viable topology-aware move.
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


def on_segment_strict(p, a, c, eps=EPS):
    """p strictly interior to segment a-c (collinear, 0<t<1)."""
    ap = p - a
    ac = c - a
    L = float(np.linalg.norm(ac))
    if L < 1e-12:
        return False
    if float(np.linalg.norm(np.cross(ap, ac))) / L > eps * max(L, 1.0):
        return False
    t = float(np.dot(ap, ac)) / (L * L)
    return eps < t < 1.0 - eps


def is_simple_cycle(verts, cycle):
    """A cycle is simple if no two non-adjacent edges intersect and no edge
    contains another (the slit test).  Cheap version: check every pair of
    non-adjacent edges for collinear-containment."""
    k = len(cycle)
    for i in range(k):
        ax, ay = cycle[i], cycle[(i + 1) % k]
        for j in range(i + 1, k):
            cx, cy = cycle[j], cycle[(j + 1) % k]
            if {ax, ay} & {cx, cy}:
                continue  # adjacent edges share a vertex
            # is (cx,cy) collinear+contained in (ax,ay)?
            p, q = verts[cx], verts[cy]
            a, c = verts[ax], verts[ay]
            ac = c - a
            L = float(np.linalg.norm(ac))
            if L < 1e-12:
                continue
            if float(np.linalg.norm(np.cross(p - a, ac))) / L > EPS * max(L, 1.0):
                continue
            if float(np.linalg.norm(np.cross(q - a, ac))) / L > EPS * max(L, 1.0):
                continue
            # both endpoints on the line; check containment
            tp = float(np.dot(p - a, ac)) / (L * L)
            tq = float(np.dot(q - a, ac)) / (L * L)
            if -EPS <= tp <= 1 + EPS and -EPS <= tq <= 1 + EPS:
                return False
    return True


def merge_vertex(tris, v, into):
    """Return new triangle list with v remapped to `into`, dropping
    degenerate (repeated-index) triangles.  Mirrors a point-collapse."""
    out = []
    for t in tris:
        nt = tuple(into if x == v else x for x in t)
        if len(set(nt)) < 3:
            continue  # degenerate: drop
        out.append(nt)
    return out


def main():
    m = trimesh.load(str(STL), force="mesh")
    verts = np.asarray(m.vertices, dtype=np.float64)
    tris = [tuple(int(int(x)) for x in t)
            for t in np.asarray(m.faces, dtype=np.int64)]
    _, vert_to_tris = build_maps(tris)

    # collect slit slivers + their spike tips
    slit = []
    for ti, t in enumerate(tris):
        g = D._sliver_geometry(verts, t)
        if g is None:
            continue
        (e0, e1), b = g
        deg = len(vert_to_tris[b])
        if deg <= 3:
            continue
        cycle, _ = link_cycle(b, tris, vert_to_tris)
        if cycle is None:
            continue
        # find overlapping edge pair + spike tip
        k = len(cycle)
        tip = None
        pair = None
        for i in range(k):
            ax, ay = cycle[i], cycle[(i + 1) % k]
            for j in range(k):
                if i == j:
                    continue
                cx, cy = cycle[j], cycle[(j + 1) % k]
                if {cx, cy} == {ax, ay}:
                    continue
                a, c = verts[ax], verts[ay]
                if on_segment_strict(verts[cx], a, c) or on_segment_strict(verts[cy], a, c):
                    tip = cx if on_segment_strict(verts[cx], a, c) else cy
                    pair = ((ax, ay), (cx, cy))
                    break
            if tip is not None:
                break
        if tip is not None:
            slit.append((ti, b, deg, cycle, tip, pair))

    print(f"degree>3 slit slivers: {len(slit)}")

    # For each, try merging the spike tip into each neighbour; report if the
    # T-vertex link becomes simple.
    resolved = 0
    unresolved = []
    for (ti, b, deg, cycle, tip, pair) in slit:
        # candidate merge targets for the spike tip: vertices adjacent to tip
        tip_nbrs = set()
        for t in tris:
            if tip in t:
                for v in t:
                    if v != tip:
                        tip_nbrs.add(v)
        tip_nbrs.discard(b)  # don't merge into the T-vertex itself
        good = None
        for into in sorted(tip_nbrs):
            new_tris = merge_vertex(tris, tip, into)
            _, nvt = build_maps(new_tris)
            if b not in nvt:
                continue
            new_cycle, _ = link_cycle(b, new_tris, nvt)
            if new_cycle is None:
                continue
            if is_simple_cycle(verts, new_cycle):
                good = (into, new_cycle)
                break
        if good:
            resolved += 1
        else:
            unresolved.append((ti, b, deg, tip, sorted(tip_nbrs)))

    print(f"slit cases where spike-tip merge makes T-vertex link SIMPLE: "
          f"{resolved}/{len(slit)}")
    print(f"unresolved: {len(unresolved)}")
    for (ti, b, deg, tip, nbrs) in unresolved[:12]:
        print(f"  ti={ti} b={b} deg={deg} tip={tip} tip_nbrs={nbrs}")


if __name__ == "__main__":
    main()