"""Build synthetic watertight meshes that contain collinear slivers, for the
collapse_slivers regression tests. Iterates on constructions and reports, for
each: census (watertight?), sliver census, T-vertex degrees, link-slit status.

Usage: /home/dustin/cadrev/.venv/bin/python work/preserve_20261230/probe_build_test_meshes.py
"""
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import decimate as D  # noqa: E402


def census(tris):
    cnt = defaultdict(int)
    for f in tris:
        for a, b in ((f[0], f[1]), (f[1], f[2]), (f[2], f[0])):
            k = (int(a), int(b)) if a < b else (int(b), int(a))
            cnt[k] += 1
    return cnt


def report(name, verts, tris):
    verts = np.asarray(verts, dtype=np.float64)
    tris = [tuple(int(x) for x in t) for t in np.asarray(tris).reshape(-1, 3)]
    cnt = census(tris)
    watertight = all(c == 2 for c in cnt.values())
    # sliver census
    slivers = []
    for ti, t in enumerate(tris):
        g = D._sliver_geometry(verts, t)
        if g is not None:
            (e0, e1), b = g
            slivers.append((ti, b, len([k for k in range(len(tris))
                                        if b in tris[k]])))
    print(f"== {name}: F={len(tris)} watertight(census)={watertight} "
          f"slivers={len(slivers)}")
    v2t = defaultdict(set)
    for ti, t in enumerate(tris):
        for v in t:
            v2t[v].add(ti)
    for (ti, b, deg) in slivers:
        cyc = D._build_link_cycle(tris, b, v2t)
        slit = (cyc is not None and D._link_is_slit(verts, cyc))
        print(f"   sliver tri={ti} T-vert={b} deg={deg} "
              f"link_cycle={'None' if cyc is None else cyc} slit={slit}")
    return watertight, slivers


def degenerate_tetrahedron():
    """A=(0,0,0), B=(1,0,0), C=(2,0,0) collinear; D=(1,1,1). Sliver (A,B,C).
    Oriented closed surface: sliver + 3 faces pairing its edges (see notes)."""
    V = np.array([
        (0.0, 0.0, 0.0),   # A
        (1.0, 0.0, 0.0),   # B
        (2.0, 0.0, 0.0),   # C
        (1.0, 1.0, 1.0),   # D
    ], dtype=np.float64)
    T = np.array([
        [0, 1, 2],   # sliver (A,B,C)
        [1, 0, 3],   # (B,A,D) pairs edge A-B
        [2, 1, 3],   # (C,B,D) pairs edge B-C
        [0, 2, 3],   # (A,C,D) pairs edge A-C
    ], dtype=np.int64)
    return V, T


def moved_vertex_box(subdiv=1, tri_pick=0, target="mid"):
    """Subdivided box (watertight, non-zero volume); move one vertex of one tri
    onto the segment joining the other two -> that tri becomes a collinear
    sliver while the topology (census) is unchanged."""
    import trimesh
    box = trimesh.creation.box(extents=(2.0, 2.0, 2.0))
    for _ in range(subdiv):
        box = box.subdivide()
    V = np.asarray(box.vertices, dtype=np.float64).copy()
    T = [tuple(int(x) for x in t) for t in np.asarray(box.faces)]
    p, q, r = T[tri_pick]
    if target == "mid":
        V[r] = 0.5 * (V[p] + V[q])
    return V, np.array(T, dtype=np.int64)


def moved_vertex_grid(n=4, tri_pick=None):
    """Flat (z=0) grid plate; move one vertex of one tri onto the segment
    joining the other two -> a collinear sliver with an automatically PLANAR
    link (everything is z=0)."""
    verts, idx = [], {}
    for i in range(n + 1):
        for j in range(n + 1):
            idx[(i, j)] = len(verts)
            verts.append((float(i), float(j), 0.0))
    tris = []
    for i in range(n):
        for j in range(n):
            a, b = idx[(i, j)], idx[(i + 1, j)]
            c, d = idx[(i + 1, j + 1)], idx[(i, j + 1)]
            tris.append((a, b, c))
            tris.append((a, c, d))
    V = np.array(verts, dtype=np.float64)
    if tri_pick is not None:
        p, q, r = tris[tri_pick]
        V[r] = 0.5 * (V[p] + V[q])
    return V, np.array(tris, dtype=np.int64)


def diagnose_planarity(verts, tris, b):
    """Why would _collapse_vertex_link bail on T-vertex b? Report link,
    planarity SVD residual, slit status."""
    v2t = defaultdict(set)
    for ti, t in enumerate(tris):
        for v in t:
            v2t[v].add(ti)
    cyc = D._build_link_cycle(tris, b, v2t)
    if cyc is None:
        return f"link=None deg={len(v2t[b])}"
    P = verts[cyc] - verts[b]
    _, sv, _ = np.linalg.svd(P)
    radius = float(np.linalg.norm(P, axis=1).max())
    resid = sv[-1] / max(radius, 1e-12)
    slit = D._link_is_slit(verts, cyc)
    return (f"deg={len(v2t[b])} cyc={cyc} planar_resid={resid:.3e} slit={slit}")


def slit_cascade_patch():
    """Open patch whose T-vertex b has a SLIT link and whose spike tip is a
    degree-3 sliver T-vertex, so the cascade (defer b -> collapse tip -> b
    drops to degree 3 -> collapse b) fully resolves.

    Line (x-axis) order: e0=0, b=1, tip=2, e1=4.  n5 off the line.
      S = (e0, b, e1)   sliver, T-vertex b   (long edge e0-e1)
      A = (b, n5, e0)
      B = (b, tip, n5)
      C = (b, e1, tip)  sliver, T-vertex tip (short edges b-tip, e1-tip)
      E = (e1, tip, n5)  (gives tip degree 3 so the merge path can fold C)
    b's link cycle [e0, e1, tip, n5]; slit between (e0,e1) and (e1,tip)."""
    e0, b, tip, e1, n5 = 0, 1, 2, 3, 4
    V = np.array([
        (0.0, 0.0, 0.0),   # e0
        (1.0, 0.0, 0.0),   # b
        (2.0, 0.0, 0.0),   # tip
        (4.0, 0.0, 0.0),   # e1
        (1.0, 2.0, 0.0),   # n5
    ], dtype=np.float64)
    T = np.array([
        [e0, b, e1],       # S sliver (T-vertex b)
        [b, n5, e0],       # A
        [b, tip, n5],      # B
        [b, e1, tip],      # C sliver (T-vertex tip)
        [e1, tip, n5],     # E
    ], dtype=np.int64)
    return V, T


def area_of(V, T):
    T = np.asarray(T).reshape(-1, 3)
    if len(T) == 0:
        return 0.0
    return float(sum(np.linalg.norm(np.cross(V[t[1]] - V[t[0]],
                                             V[t[2]] - V[t[0]])) / 2
                     for t in T))


def degree45_patch(k):
    """Open patch: T-vertex b at origin with degree-k simple planar link and a
    sliver (b, x, y) whose link edge (x,y) passes through b.  k in {4, 5}.
    x=(1,0), y=(-1,0) (sliver endpoints, b between); other neighbours fan out
    above so the link polygon x->...->y->x is simple."""
    x, y, b = 0, 1, 2                      # x=(1,0,0), y=(-1,0,0), b=(0,0,0)
    up = {4: [(0.5, 1.0), (-0.5, 1.0)],
          5: [(0.5, 1.0), (0.0, 1.5), (-0.5, 1.0)]}[k]
    verts = [(1.0, 0.0, 0.0), (-1.0, 0.0, 0.0), (0.0, 0.0, 0.0)]
    for (px, py) in up:
        verts.append((px, py, 0.0))
    # link cycle (ccw): x, up..., y  -> sliver tri (b, y, x) closes the fan
    nbrs = [0] + list(range(3, 3 + len(up))) + [1]
    tris = []
    for i in range(len(nbrs)):
        u, v = nbrs[i], nbrs[(i + 1) % len(nbrs)]
        tris.append((b, u, v))
    return np.array(verts), np.array(tris, dtype=np.int64)


def unresolvable_slit_patch():
    """Slit at b whose spike tip is a sliver that CANNOT collapse (tip link is
    not a clean cycle), so the cascade never resolves: the engine must leave
    b verbatim (safe fallback, no crack)."""
    e0, b, tip, e1, n5, n6 = 0, 1, 2, 3, 4, 5
    V = np.array([
        (0.0, 0.0, 0.0),   # e0
        (1.0, 0.0, 0.0),   # b
        (2.0, 0.0, 0.0),   # tip
        (4.0, 0.0, 0.0),   # e1
        (1.0, 2.0, 0.0),   # n5
        (2.0, 1.0, 0.0),   # n6 (extra tri at tip -> tip link not a cycle)
    ], dtype=np.float64)
    T = np.array([
        [e0, b, e1],       # S sliver (T-vertex b), link slit
        [b, n5, e0],       # A
        [b, tip, n5],      # B
        [b, e1, tip],      # C sliver (T-vertex tip) but tip link malformed
        [e1, tip, n5],     # E
        [e1, tip, n6],     # F: gives tip degree 4, link not a clean cycle
    ], dtype=np.int64)
    return V, T


def box_sweep():
    """Sweep moved-vertex constructions on a subdivided box; report cases where
    the sliver collapses (n>=1) with watertight census and preserved volume."""
    import trimesh
    box = trimesh.creation.box(extents=(2.0, 2.0, 2.0))
    box = box.subdivide()
    V0 = np.asarray(box.vertices, dtype=np.float64)
    T0 = np.asarray(box.faces, dtype=np.int64)
    T0l = [tuple(int(x) for x in t) for t in T0]
    found = []
    for ti in range(len(T0l)):
        p, q, r = T0l[ti]
        for (src, dst) in ((r, 0.5 * (V0[p] + V0[q])),
                           (p, 0.5 * (V0[q] + V0[r])),
                           (q, 0.5 * (V0[p] + V0[r]))):
            V = V0.copy()
            V[src] = dst
            cv, ct, n = D.collapse_slivers(V, T0)
            if n >= 1:
                cnt = census(ct)
                wt = all(c == 2 for c in cnt.values())
                v1 = D.signed_volume(V, T0)
                v2 = D.signed_volume(cv, ct)
                found.append((ti, src, n, wt, v1, v2))
                print(f"   box sweep: tri={ti} moved_v={src} n={n} "
                      f"watertight={wt} vol_in={v1:.6g} vol_out={v2:.6g} "
                      f"rel_delta={abs(v2 - v1) / max(abs(v1), 1e-12):.3e}")
    print(f"box_sweep: {len(found)} collapsible case(s)")
    return found


def main():
    print()
    V, T = slit_cascade_patch()
    wt, sl = report("slit_cascade_patch", V, T)
    print(f"   area_in={area_of(V, T):.6g}")
    cv, ct, n = D.collapse_slivers(V, T)
    print(f"   collapse: n={n} F {len(T)}->{len(ct)} area_out={area_of(cv, ct):.6g}")
    report("slit_cascade_patch(after)", cv, ct)

    print()
    for k in (4, 5):
        V, T = degree45_patch(k)
        wt, sl = report(f"degree{ k}_patch(k={k})", V, T)
        for (ti, b, deg) in sl:
            print(f"   diagnose tri={ti} b={b}: {diagnose_planarity(V, T, b)}")
        cv, ct, n = D.collapse_slivers(V, T)
        print(f"   collapse: n={n} F {len(T)}->{len(ct)} "
              f"area_in={area_of(V, T):.6g} area_out={area_of(cv, ct):.6g}")
        report(f"degree{k}_patch(after)", cv, ct)

    print()
    V, T = unresolvable_slit_patch()
    wt, sl = report("unresolvable_slit_patch", V, T)
    cv, ct, n = D.collapse_slivers(V, T)
    same = (n == 0 and len(ct) == len(T)
            and all(tuple(a) == tuple(b) for a, b in zip(ct, T)))
    print(f"   collapse: n={n} F {len(T)}->{len(ct)} unchanged={same}")
    report("unresolvable_slit_patch(after)", cv, ct)

    print()
    box_sweep()


if __name__ == "__main__":
    main()