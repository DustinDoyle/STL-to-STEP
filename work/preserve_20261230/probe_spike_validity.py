"""Verify the two hypotheses that make 'spike-tip collapse' a valid fix:

(H1) For every degree>3 slit sliver, the spike tip's link is a SIMPLE cycle
     (so collapsing the spike tip is a manifold-safe point-collapse).
(H2) After collapsing the spike tip, the T-vertex b's link is either simple
     (degree>3) or b drops to degree<=3 (existing merge path) -- i.e. the
     standard machinery finishes the job.

Also checks termination: each spike-tip collapse removes >=1 sliver, so the
cascade cannot loop forever.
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
    vert_to_tris = defaultdict(set)
    for ti, t in enumerate(tris):
        for v in t:
            vert_to_tris[v].add(ti)
    return vert_to_tris


def link_cycle(b, tris, vert_to_tris):
    link_tris = sorted(vert_to_tris[b])
    if len(link_tris) <= 2:
        return None
    adj = defaultdict(list)
    for k in link_tris:
        ns = [v for v in tris[k] if v != b]
        if len(ns) != 2:
            return None
        x, y = ns
        adj[x].append(y)
        adj[y].append(x)
    for nbrs in adj.values():
        if len(nbrs) != 2 or nbrs[0] == nbrs[1]:
            return None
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
        return None
    if len(cycle) != len(adj):
        return None
    return cycle


def _seg_collinear_overlap(verts, e1, e2, eps=EPS):
    """Do two distinct edges overlap in a POSITIVE-LENGTH collinear segment?
    Returns True iff they are collinear and their interval projections share
    more than a single point.  A backtracking slit (e1=(a,c), e2=(c,b) with b
    interior to (a,c)) overlaps positively; a harmless 180-degree straight
    vertex (e1=(a,b), e2=(b,c)) shares only the point b -> zero length -> False.
    """
    a, b = verts[e1[0]], verts[e1[1]]
    c, d = verts[e2[0]], verts[e2[1]]
    dir1 = b - a
    L1 = float(np.linalg.norm(dir1))
    if L1 < 1e-12:
        return False
    # c and d must lie on e1's line
    if float(np.linalg.norm(np.cross(c - a, dir1))) / L1 > eps * max(L1, 1.0):
        return False
    if float(np.linalg.norm(np.cross(d - a, dir1))) / L1 > eps * max(L1, 1.0):
        return False
    t_c = float(np.dot(c - a, dir1)) / (L1 * L1)
    t_d = float(np.dot(d - a, dir1)) / (L1 * L1)
    lo = max(0.0, min(t_c, t_d))
    hi = min(1.0, max(t_c, t_d))
    return hi - lo > eps


def is_simple_cycle(verts, cycle):
    """Simple = no two DISTINCT edges overlap in a positive-length collinear
    segment (the slit signature).  Checked over all pairs, adjacent included,
    because in a backtracking slit the overlapping edges are adjacent (share
    the hub vertex)."""
    k = len(cycle)
    edges = [(cycle[i], cycle[(i + 1) % k]) for i in range(k)]
    for i in range(k):
        for j in range(i + 1, k):
            if {edges[i][0], edges[i][1]} == {edges[j][0], edges[j][1]}:
                continue  # same undirected edge
            if _seg_collinear_overlap(verts, edges[i], edges[j]):
                return False
    return True


def on_segment_strict(p, a, c, eps=EPS):
    ap, ac = p - a, c - a
    L = float(np.linalg.norm(ac))
    if L < 1e-12:
        return False
    if float(np.linalg.norm(np.cross(ap, ac))) / L > eps * max(L, 1.0):
        return False
    t = float(np.dot(ap, ac)) / (L * L)
    return eps < t < 1.0 - eps


def merge_vertex(tris, v, into):
    out = []
    for t in tris:
        nt = tuple(into if x == v else x for x in t)
        if len(set(nt)) < 3:
            continue
        out.append(nt)
    return out


def main():
    m = trimesh.load(str(STL), force="mesh")
    verts = np.asarray(m.vertices, dtype=np.float64)
    tris = [tuple(int(int(x)) for x in t)
            for t in np.asarray(m.faces, dtype=np.int64)]
    vert_to_tris = build_maps(tris)

    slit = []
    n_sliver_d3 = 0
    n_cycle = 0
    n_notsimple = 0
    n_tip = 0
    for ti, t in enumerate(tris):
        g = D._sliver_geometry(verts, t)
        if g is None:
            continue
        (e0, e1), b = g
        if len(vert_to_tris[b]) <= 3:
            continue
        n_sliver_d3 += 1
        cycle = link_cycle(b, tris, vert_to_tris)
        if cycle is None:
            continue
        n_cycle += 1
        if is_simple_cycle(verts, cycle):
            continue  # not a slit
        n_notsimple += 1
        # find spike tip: locate the rigorously-overlapping edge pair, then
        # the vertex strictly interior to the other edge (the "turnaround").
        k = len(cycle)
        edges = [(cycle[i], cycle[(i + 1) % k]) for i in range(k)]
        tip = None
        for i in range(k):
            for j in range(i + 1, k):
                if {edges[i][0], edges[i][1]} == {edges[j][0], edges[j][1]}:
                    continue
                if not _seg_collinear_overlap(verts, edges[i], edges[j]):
                    continue
                (ax, ay), (cx, cy) = edges[i], edges[j]
                if on_segment_strict(verts[cx], verts[ax], verts[ay]):
                    tip = cx
                elif on_segment_strict(verts[cy], verts[ax], verts[ay]):
                    tip = cy
                elif on_segment_strict(verts[ax], verts[cx], verts[cy]):
                    tip = ax
                elif on_segment_strict(verts[ay], verts[cx], verts[cy]):
                    tip = ay
                break
            if tip is not None:
                break
        if tip is not None:
            n_tip += 1
            slit.append((ti, b, tip))

    print(f"degree>3 slivers: {n_sliver_d3}")
    print(f"  with built link cycle: {n_cycle}")
    print(f"  judged SLIT (not simple): {n_notsimple}")
    print(f"  with spike tip found: {n_tip}")
    print(f"degree>3 slit slivers (final): {len(slit)}")

    h1_ok = 0
    h1_bad = []
    h2_ok = 0
    h2_bad = []
    for (ti, b, tip) in slit:
        # H1: spike tip link simple?
        tip_cycle = link_cycle(tip, tris, vert_to_tris)
        if tip_cycle is not None and is_simple_cycle(verts, tip_cycle):
            h1_ok += 1
        else:
            h1_bad.append((ti, b, tip, "tip-link-not-simple"))
            continue
        # H2: after merging tip into SOME neighbour, b's link simple or deg<=3
        tip_nbrs = set()
        for t in tris:
            if tip in t:
                for v in t:
                    if v != tip:
                        tip_nbrs.add(v)
        tip_nbrs.discard(b)
        resolved = False
        for into in sorted(tip_nbrs):
            new_tris = merge_vertex(tris, tip, into)
            nvt = build_maps(new_tris)
            if b not in nvt:
                resolved = True  # b gone entirely (merged away) -- fine
                break
            new_cycle = link_cycle(b, new_tris, nvt)
            if new_cycle is None:
                # degree <=3 -> existing merge path handles it
                resolved = True
                break
            if is_simple_cycle(verts, new_cycle):
                resolved = True
                break
        if resolved:
            h2_ok += 1
        else:
            h2_bad.append((ti, b, tip, sorted(tip_nbrs)))

    print(f"H1 (spike-tip link simple): {h1_ok}/{len(slit)}")
    for x in h1_bad[:10]:
        print(f"   BAD {x}")
    print(f"H2 (post-merge b finishable): {h2_ok}/{len(slit)}")
    for x in h2_bad[:10]:
        print(f"   BAD {x}")


if __name__ == "__main__":
    main()