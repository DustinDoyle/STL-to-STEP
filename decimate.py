#!/usr/bin/env python3
"""decimate.py — planar-decimation mesh engine (feature/planar-decimation, phase 1).

Reduces the triangle count of a faceted (mostly planar) triangle mesh WITHOUT
changing its shape, by:

  1. grouping adjacent coplanar triangles into *planar patches* (shared edge,
     normal within `angle`, every vertex of both triangles within `tol` of the
     other's plane — the same criterion the corpus audit in
     work/decimate_analysis.py uses);
  2. retessellating each patch's boundary polygon(s) — outer loop plus holes —
     with an ear-clip that uses ONLY the patch's boundary vertices, so every
     interior vertex of the patch is dropped;
  3. refusing to emit anything unless a battery of invariants holds (watertight
     edge census, signed-volume preservation, exact boundary preservation, no
     new vertices, no degenerate triangles).

Pure numpy + stdlib: no new dependencies, no OCP import (the STEP/B-Rep
reconstruction is a later phase and lives elsewhere). Mesh I/O is the caller's
job (see stl_io.py); this module maps (verts, tris) -> (verts, tris) + stats.

Winding contract: input triangles are assumed consistently oriented (as
stl_io.load_faces / orient_faces produce). Output triangles keep the same
orientation as the patch they replace.
"""
from __future__ import annotations

import os
import sys
from collections import defaultdict

import numpy as np

# --------------------------------------------------------------------------
# defaults (mm / radians) — planarity tolerance is the --strict knob's subject
# --------------------------------------------------------------------------
DEFAULT_TOL = 1e-6                 # planarity distance tolerance (mm)
DEFAULT_ANGLE = np.sin(np.radians(1.0))   # max |cross(n_i, n_j)| for "same plane"
# Relative signed-volume change allowed before aborting. This is a LOOSE
# gross-error backstop, not a bit-exactness requirement: real scanned meshes
# carry sliver/overlap artifacts whose cleanup legitimately shifts the encoded
# volume (observed up to ~2e-6 relative on the fixture corpus; clean meshes sit
# near 1e-11). Hard shape safety is enforced by the watertight, boundary-
# preservation and degenerate-triangle gates; the exact delta is reported in
# DecimateResult.stats["rel_volume_delta"] either way.
DEFAULT_VOL_TOL = 1e-4
AREA_EPS = 1e-12                   # below this a triangle is degenerate


class DecimateInvariantError(RuntimeError):
    """Raised when a decimation would violate a geometric invariant."""


class DecimateResult:
    """Outcome of decimate_mesh. `verts`/`tris` are the decimated mesh (or the
    original mesh when nothing could be safely reduced); `stats` carries the
    audit trail."""

    __slots__ = ("verts", "tris", "stats")

    def __init__(self, verts, tris, stats):
        self.verts = np.asarray(verts, dtype=np.float64)
        self.tris = np.asarray(tris, dtype=np.int64)
        self.stats = stats

    @property
    def reduced(self) -> bool:
        return self.stats.get("n_tri_out", len(self.tris)) < self.stats.get(
            "n_tri_in", len(self.tris))


# --------------------------------------------------------------------------
# small 2D geometry helpers (ear clipping works in a per-patch 2D basis)
# --------------------------------------------------------------------------
def _cross2(o, a, b):
    return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])


def _signed_area2(poly):
    """Twice the signed area of a simple polygon (list of 2D points)."""
    s = 0.0
    n = len(poly)
    for i in range(n):
        x0, y0 = poly[i]
        x1, y1 = poly[(i + 1) % n]
        s += x0 * y1 - x1 * y0
    return s


def ear_clip(poly):
    """Ear-clip a simple polygon given as a list of 2D points in CCW order.

    Returns a list of index triples into `poly` (CCW triangles), or None if the
    polygon is not a valid simple CCW polygon (degenerate / non-planar input).
    O(n^3) worst case — fine for patch boundaries (tens..hundreds of verts).
    """
    n = len(poly)
    if n < 3:
        return None
    if n == 3:
        return [(0, 1, 2)] if _signed_area2(poly) > 0.0 else None
    if _signed_area2(poly) <= 0.0:
        return None  # not CCW

    idx = list(range(n))          # polygon vertices still present, in order
    tris = []
    guard = 0
    limit = 4 * n * n + 16
    while len(idx) > 3:
        guard += 1
        if guard > limit:
            return None
        m = len(idx)
        clipped = False
        for k in range(m):
            i0 = idx[(k - 1) % m]
            i1 = idx[k]
            i2 = idx[(k + 1) % m]
            a, b, c = poly[i0], poly[i1], poly[i2]
            if _cross2(a, b, c) <= 0.0:      # reflex or collinear -> not an ear
                continue
            blocked = False
            for j in idx:
                if j == i0 or j == i1 or j == i2:
                    continue
                pj = poly[j]
                # A slit duplicate sitting exactly at an ear vertex is not a
                # real obstruction (the bridge is zero-width); skip it.
                if ((pj[0] == a[0] and pj[1] == a[1]) or
                        (pj[0] == b[0] and pj[1] == b[1]) or
                        (pj[0] == c[0] and pj[1] == c[1])):
                    continue
                # (a,b,c) is CCW here; block iff pj is inside-or-on the triangle.
                if (_cross2(a, b, pj) >= 0.0 and _cross2(b, c, pj) >= 0.0
                        and _cross2(c, a, pj) >= 0.0):
                    blocked = True
                    break
            if blocked:
                continue
            tris.append((i0, i1, i2))
            idx.pop(k)
            clipped = True
            break
        if not clipped:
            return None
    tris.append(tuple(idx))
    return tris


# --------------------------------------------------------------------------
# patch grouping
# --------------------------------------------------------------------------
def _tri_planes(verts, tris):
    """Unit normals + offsets (n.x = d) per triangle, and a degenerate mask."""
    v0, v1, v2 = verts[tris[:, 0]], verts[tris[:, 1]], verts[tris[:, 2]]
    nrm = np.cross(v1 - v0, v2 - v0)
    ln = np.linalg.norm(nrm, axis=1, keepdims=True)
    deg = (ln[:, 0] <= AREA_EPS)
    unit = np.where(ln > 0, nrm / np.where(ln > 0, ln, 1.0), 0.0)
    offs = np.einsum("ij,ij->i", unit, v0)
    return unit, offs, deg


def group_planar_patches(verts, tris, tol=DEFAULT_TOL, angle=DEFAULT_ANGLE):
    """Union-find grouping of triangles into planar patches.

    Two triangles sharing an edge join a patch when their normals agree within
    `angle` (|cross| <= angle) AND every vertex of each lies within `tol` of the
    other's plane. Degenerate triangles never join. Returns a list of patches;
    each patch is an np.ndarray of triangle indices.
    """
    tris = np.asarray(tris, dtype=np.int64)
    nt = len(tris)
    unit, offs, deg = _tri_planes(verts, tris)

    ef = defaultdict(list)
    for fi in range(nt):
        f = tris[fi]
        for a, b in ((f[0], f[1]), (f[1], f[2]), (f[2], f[0])):
            ef[(a, b) if a < b else (b, a)].append(fi)

    parent = list(range(nt))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    n_merge = 0
    for fl in ef.values():
        if len(fl) != 2:
            continue
        i, j = fl
        if deg[i] or deg[j]:
            continue
        if float(np.linalg.norm(np.cross(unit[i], unit[j]))) > angle:
            continue
        if (np.abs(verts[tris[i]] @ unit[j] - offs[j]).max() <= tol
                and np.abs(verts[tris[j]] @ unit[i] - offs[i]).max() <= tol):
            ri, rj = find(i), find(j)
            if ri != rj:
                parent[ri] = rj
                n_merge += 1

    groups = defaultdict(list)
    for fi in range(nt):
        if not deg[fi]:
            groups[find(fi)].append(fi)

    # global planarity gate: a patch is only kept if EVERY vertex lies within
    # 2*tol of the first triangle's plane (chained pairwise merges can drift).
    patches = []
    for g in groups.values():
        g = np.array(g, dtype=np.int64)
        n0, d0 = unit[g[0]], offs[g[0]]
        pv = np.unique(tris[g])
        if np.abs(verts[pv] @ n0 - d0).max() > 2.0 * tol:
            continue
        patches.append(g)
    return patches


# --------------------------------------------------------------------------
# boundary loop extraction (per patch)
# --------------------------------------------------------------------------
def patch_boundary_loops(verts, patch_tris):
    """Boundary vertex-index loops of one planar patch.

    Returns (normal, offset, loops) where `normal`/`offset` describe the patch
    plane and `loops` is a list of loops, each a list of vertex indices in
    boundary-walk order. Loop orientation is raw (from the edge walk); the
    caller orients them. Degenerate/empty patches give loops == [].
    """
    patch_tris = np.asarray(patch_tris, dtype=np.int64)
    if len(patch_tris) == 0:
        return None, None, []
    f0 = patch_tris[0]
    n = np.cross(verts[f0[1]] - verts[f0[0]], verts[f0[2]] - verts[f0[0]])
    ln = np.linalg.norm(n)
    if ln <= AREA_EPS:
        return None, None, []
    n = n / ln
    d = float(n @ verts[f0[0]])

    cnt = defaultdict(int)
    directed = defaultdict(int)
    for f in patch_tris:
        for a, b in ((f[0], f[1]), (f[1], f[2]), (f[2], f[0])):
            cnt[(int(a), int(b)) if a < b else (int(b), int(a))] += 1
            directed[(int(a), int(b))] += 1
    bnd = [e for e, c in cnt.items() if c == 1]
    if not bnd:
        return n, d, []

    # adjacency, walking each boundary edge in its directed sense so loops come
    # out consistently oriented per connected component.
    adj = defaultdict(list)
    for a, b in bnd:
        adj[a].append(b)
        adj[b].append(a)

    seen = set()
    loops = []
    for start in adj:
        if start in seen:
            continue
        loop = [start]
        seen.add(start)
        prev, cur = None, start
        while True:
            nxts = [w for w in adj[cur] if w != prev]
            cand = [w for w in nxts if w not in seen]
            if not cand:
                break
            prev, cur = cur, cand[0]
            loop.append(cur)
            seen.add(cur)
        loops.append(loop)
    return n, d, loops


# --------------------------------------------------------------------------
# planar retessellation (ear clip + hole bridging)
# --------------------------------------------------------------------------
def _plane_basis(n):
    """Orthonormal (e1, e2) spanning the plane with normal n (e1 x e2 ~ n)."""
    ref = np.array([0.0, 0.0, 1.0])
    if abs(float(n @ ref)) > 0.9:
        ref = np.array([1.0, 0.0, 0.0])
    e1 = np.cross(n, ref)
    e1 /= np.linalg.norm(e1)
    e2 = np.cross(n, e1)
    return e1, e2


def _project(verts, ids, e1, e2):
    p = verts[ids]
    return np.column_stack((p @ e1, p @ e2))


def _orient_loops(loops2d):
    """Return (outer, holes) with outer CCW (+) and each hole CW (-)."""
    sized = [(abs(_signed_area2(lp)), k) for k, lp in enumerate(loops2d)]
    sized.sort(reverse=True)
    outer_k = sized[0][1]
    outers = []
    holes = []
    for k, lp in enumerate(loops2d):
        a = _signed_area2(lp)
        if k == outer_k:
            outers.append(lp if a > 0 else lp[::-1])
        else:
            holes.append(lp if a < 0 else lp[::-1])
    return outers[0], holes


def _on_seg(a, b, p):
    """True iff p lies on segment a-b (assumes p is collinear with a-b)."""
    return (min(a[0], b[0]) <= p[0] <= max(a[0], b[0]) and
            min(a[1], b[1]) <= p[1] <= max(a[1], b[1]))


def _segments_intersect(p1, p2, p3, p4):
    """True iff segments p1p2 and p3p4 share at least one point (proper
    crossing, endpoint touch, or collinear overlap).

    Used for bridge visibility: a bridge segment o->h is only valid if it
    touches no boundary edge it is not anchored to, so this test must catch
    grazing touches as well as proper crossings (the callers skip the edges
    anchored at o and h themselves).
    """
    d1 = _cross2(p3, p4, p1)
    d2 = _cross2(p3, p4, p2)
    d3 = _cross2(p1, p2, p3)
    d4 = _cross2(p1, p2, p4)
    if ((d1 > 0) != (d2 > 0)) and ((d3 > 0) != (d4 > 0)):
        return True                                    # proper crossing
    if d1 == 0.0 and _on_seg(p3, p4, p1):
        return True
    if d2 == 0.0 and _on_seg(p3, p4, p2):
        return True
    if d3 == 0.0 and _on_seg(p1, p2, p3):
        return True
    if d4 == 0.0 and _on_seg(p1, p2, p4):
        return True
    return False


def _bridge_hole(poly, hole):
    """Merge a CW hole into a CCW simple polygon `poly` (lists of 2D points),
    returning a new simple polygon (with duplicated bridge vertices) or None.

    Picks a hole vertex h and a polygon vertex o that are mutually visible, and
    splices the hole in between them. The result is simple enough to ear-clip;
    duplicate-position vertices are resolved by the caller mapping back to
    original indices and dropping degenerate triangles.
    """
    n = len(poly)
    m = len(hole)
    if n < 3 or m < 3:
        return None
    poly_pts = [tuple(poly[i]) for i in range(n)]
    hole_pts = [tuple(hole[j]) for j in range(m)]

    def point_in_poly(pt, pg):
        inside = False
        x, y = pt
        nn = len(pg)
        j = nn - 1
        for i in range(nn):
            xi, yi = pg[i]
            xj, yj = pg[j]
            if ((yi > y) != (yj > y)) and (x < (xj - xi) * (y - yi)
                                            / (yj - yi + 1e-300) + xi):
                inside = not inside
            j = i
        return inside

    for hi in range(m):
        h = hole_pts[hi]
        for oi in range(n):
            o = poly_pts[oi]
            ok = True
            for k in range(n):
                if k == oi or k == (oi - 1) % n:
                    continue                  # poly edges anchored at o
                a, b = poly_pts[k], poly_pts[(k + 1) % n]
                if _segments_intersect(o, h, a, b):
                    ok = False
                    break
            if ok:
                for k in range(m):
                    if k == hi or k == (hi - 1) % m:
                        continue              # hole edges anchored at h
                    a, b = hole_pts[k], hole_pts[(k + 1) % m]
                    if _segments_intersect(o, h, a, b):
                        ok = False
                        break
            if not ok:
                continue
            mid = ((o[0] + h[0]) / 2.0, (o[1] + h[1]) / 2.0)
            if not point_in_poly(mid, poly_pts):
                continue
            if point_in_poly(mid, hole_pts):
                continue
            # Bridge: the merged boundary is the FULL outer cycle (starting and
            # ending at o) followed by the FULL hole cycle (starting and ending
            # at h). The two bridge edges o->h and h->o form a zero-width slit
            # contributing no signed area, so the merged polygon tiles exactly
            # outer-minus-hole (signed area = area(outer) - area(hole)) and
            # ear-clips correctly.
            merged = poly_pts[oi:] + poly_pts[:oi] + [o]
            merged += hole_pts[hi:] + hole_pts[:hi] + [h]
            return merged
    return None


def retessellate_patch(verts, patch_tris, tol=DEFAULT_TOL):
    """Retessellate one planar patch using only its boundary vertices.

    Returns an (T,3) array of triangle index triples into the ORIGINAL vertex
    array, oriented to match the patch's reference normal, or None if the patch
    cannot be safely retessellated. Only boundary vertices are used.
    """
    patch_tris = np.asarray(patch_tris, dtype=np.int64)
    n, d, loops = patch_boundary_loops(verts, patch_tris)
    if n is None or not loops:
        return None

    e1, e2 = _plane_basis(n)
    loops2d = [_project(verts, lp, e1, e2) for lp in loops]
    outer, holes = _orient_loops(loops2d)

    # bridge holes into the outer loop one at a time
    merged = [tuple(p) for p in outer]
    for hole in holes:
        bridged = _bridge_hole(merged, [tuple(p) for p in hole])
        if bridged is None:
            return None
        merged = bridged

    # map merged 2D points back to ORIGINAL vertex ids (dedup by position)
    loop_ids = []
    for lp in loops:
        loop_ids.extend(int(v) for v in lp)
    # build position -> original id map over all boundary verts
    pos_to_id = {}
    for lp, lp2 in zip(loops, loops2d):
        for vid, p2 in zip(lp, lp2):
            pos_to_id[(round(float(p2[0]), 9), round(float(p2[1]), 9))] = int(vid)

    merged_ids = []
    for p2 in merged:
        key = (round(float(p2[0]), 9), round(float(p2[1]), 9))
        vid = pos_to_id.get(key)
        if vid is None:
            return None
        merged_ids.append(vid)

    tri_local = ear_clip([tuple(p) for p in merged])
    if tri_local is None:
        return None

    # map to original ids, drop degenerate (repeated id / zero-area) tris
    out_tris = []
    for (a, b, c) in tri_local:
        ia, ib, ic = merged_ids[a], merged_ids[b], merged_ids[c]
        if ia == ib or ib == ic or ia == ic:
            continue
        pa, pb, pc = verts[ia], verts[ib], verts[ic]
        cr = np.cross(pb - pa, pc - pa)
        if float(np.linalg.norm(cr)) <= 2.0 * AREA_EPS:
            continue
        # orient to match patch normal n
        if float(np.dot(cr, n)) < 0.0:
            ia, ib, ic = ia, ic, ib
        out_tris.append((ia, ib, ic))

    if not out_tris:
        return None

    # Boundary-preservation gate: the retessellation must reproduce the patch's
    # exact boundary-edge set. If ear clipping orphaned a collinear boundary
    # vertex (replacing a boundary path with a chord), the patch would crack
    # the surrounding mesh -- keeping the original tris is the only safe move.
    def _bnd(tris):
        return {e for e, c in _edge_census(tris).items() if c == 1}
    if _bnd(np.asarray(patch_tris, dtype=np.int64)) != _bnd(out_tris):
        return None

    return np.array(out_tris, dtype=np.int64)


# --------------------------------------------------------------------------
# sliver collapse (zero-area COLLINEAR degenerate tris) — feature option A
# --------------------------------------------------------------------------
# A *sliver* is a triangle whose three vertices are pairwise distinct but
# collinear (cross-product norm <= AREA_EPS), with one vertex (the T-vertex)
# lying on the segment between the other two (the endpoints). Such triangles
# are tessellation artifacts (e.g. grid cells that collapsed to zero area):
# they contribute no area or volume, yet — unlike coincident-vertex degeneracies
# — they are topologically load-bearing, so deleting them outright would open
# the surface. collapse_slivers() removes each sliver by merging the two tris
# adjacent to its short edges and dropping the T-vertex, which preserves the
# edge census (watertightness) and the signed volume.
#
# Coincident-vertex degeneracies (e.g. [[0,0,1]]) are NOT slivers and are left
# verbatim, preserving the phase-1 "input degeneracies are the user's data"
# contract for that case. Slivers whose local topology is not the clean
# degree-3 pattern are also left verbatim (conservative).
# See work/preserve_20261230/DESIGN_sliver_collapse.md for the full rationale.

def _tri_normal(verts, tri):
    """Normal (unnormalized cross product) of a triangle, or None if it is
    degenerate (zero area) so its orientation is undefined."""
    v0, v1, v2 = verts[tri[0]], verts[tri[1]], verts[tri[2]]
    n = np.cross(v1 - v0, v2 - v0)
    return None if float(np.linalg.norm(n)) <= AREA_EPS else n


def _sliver_geometry(verts, tri):
    """If `tri` is a collinear-distinct sliver, return ((e0, e1), b): the two
    endpoint vertex ids and the T-vertex b lying on segment e0-e1. Returns None
    for non-degenerate tris and for coincident-vertex degeneracies (not ours)."""
    a, b, c = int(tri[0]), int(tri[1]), int(tri[2])
    if a == b or b == c or a == c:
        return None                          # coincident-vertex degen: not ours
    va, vb, vc = verts[a], verts[b], verts[c]
    if float(np.linalg.norm(np.cross(vb - va, vc - va))) > AREA_EPS:
        return None                          # not zero-area
    # Three distinct collinear points: the T-vertex is the one NOT in the
    # longest-distance pair (the endpoints). For collinear points with the
    # T-vertex strictly between, endpoint-to-endpoint is strictly the longest.
    d_ab = float(np.linalg.norm(vb - va))
    d_bc = float(np.linalg.norm(vc - vb))
    d_ac = float(np.linalg.norm(vc - va))
    if d_ac >= d_ab and d_ac >= d_bc:
        return (a, c), b
    if d_ab >= d_ac and d_ab >= d_bc:
        return (a, b), c
    return (b, c), a


def _build_link_cycle(tris, b, vert_to_tris):
    """Link cycle of b's neighbours: for each triangle incident to b take the
    edge opposite b, giving adjacency among the neighbours. Returns the cycle
    as an ordered list of vertex ids, or None when the link is not a single
    clean cycle (degree <= 3, a neighbour with != 2 link neighbours, a
    self-loop, or a cycle that does not close / revisit)."""
    link_tris = sorted(vert_to_tris[b])
    if len(link_tris) <= 3:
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
            return None                      # non-manifold / self-loop link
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
        return None                          # link cycle did not close
    if len(cycle) != len(adj):
        return None
    return cycle


def _seg_collinear_overlap(verts, e1, e2, eps=DEFAULT_TOL):
    """Do two distinct edges overlap in a POSITIVE-LENGTH collinear segment?

    True iff e1 and e2 are collinear and their interval projections share more
    than a single point. A backtracking slit (e1=(a,c), e2=(c,b) with b
    interior to a-c) overlaps positively; a harmless 180-degree straight
    vertex (e1=(a,b), e2=(b,c)) shares only the point b -> zero length ->
    False. This is the rigorous slit signature (adjacent edges included)."""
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


def _link_is_slit(verts, cycle, eps=DEFAULT_TOL):
    """True iff two DISTINCT edges of the cycle overlap in a positive-length
    collinear segment -- a backtracking slit. In such a slit the overlapping
    edges are adjacent (share the turnaround/hub vertex), so all pairs are
    checked, adjacent included. A slit link is not a simple polygon: no planar
    triangulation can match its boundary, so ear-clip would underfill and crack
    the surface."""
    k = len(cycle)
    edges = [(cycle[i], cycle[(i + 1) % k]) for i in range(k)]
    for i in range(k):
        for j in range(i + 1, k):
            if {edges[i][0], edges[i][1]} == {edges[j][0], edges[j][1]}:
                continue                     # same undirected edge
            if _seg_collinear_overlap(verts, edges[i], edges[j], eps):
                return True
    return False


def _collapse_vertex_link(verts, tris, ti, vert_to_tris, removed):
    """General sliver collapse for a T-vertex of degree > 3.

    The degree-3 merge only applies when b is incident to exactly
    {sliver, T1, T2}. A higher-degree b needs a different move: remove b and
    EVERY triangle incident to it, then refill the resulting hole. The hole is
    b's link polygon; for these collapsed-tessellation slivers the link is
    planar (checked here), so a planar ear-clip refill reproduces the same
    region exactly -- the watertight edge census and the signed volume are
    preserved and the sliver disappears together with b.

    Returns (removed_tri_indices, addition_tris) or None when the collapse is
    not safe (non-planar link, malformed link cycle, or any incident tri
    already dropped this pass).
    """
    geo = _sliver_geometry(verts, tris[ti])
    if geo is None:
        return None
    _, b = geo

    link_tris = sorted(vert_to_tris[b])
    if len(link_tris) <= 3:
        return None                          # degree-3 handled by the merge
    if any(k in removed for k in link_tris):
        return None                          # touched already this pass

    # Link cycle: adjacency among b's neighbours induced by the link edges
    # (the edge opposite b in each link triangle).
    cycle = _build_link_cycle(tris, b, vert_to_tris)
    if cycle is None:
        return None                          # non-manifold / link did not close

    # Planarity: b and the whole link must be coplanar, else the planar refill
    # would reshape the surface. SVD smallest singular value = out-of-plane
    # residual; compare it against the link's radius (scale-invariant).
    P = verts[cycle] - verts[b]
    _, sv, vt = np.linalg.svd(P)
    radius = float(np.linalg.norm(P, axis=1).max())
    if sv[-1] > 1e-6 * max(radius, 1e-12):
        return None
    n = vt[-1]
    oriented = False
    for k in link_tris:
        t = tris[k]
        cr = np.cross(verts[t[1]] - verts[t[0]], verts[t[2]] - verts[t[0]])
        if float(np.linalg.norm(cr)) > AREA_EPS:
            if float(np.dot(cr, n)) < 0.0:
                n = -n
            oriented = True
            break
    if not oriented:
        return None                          # no non-degenerate reference tri

    # Refill the planar link polygon: project -> ear clip -> orient vs n.
    e1v, e2v = _plane_basis(n)
    pts = [tuple(map(float, p))
           for p in _project(verts, np.asarray(cycle), e1v, e2v)]
    poly_verts = list(cycle)
    if _signed_area2(pts) <= 0.0:
        pts = pts[::-1]
        poly_verts = poly_verts[::-1]
    tri_local = ear_clip(pts)
    if tri_local is None:
        return None
    addition = []
    for (ia, ib, ic) in tri_local:
        va, vb, vc = poly_verts[ia], poly_verts[ib], poly_verts[ic]
        cr = np.cross(verts[vb] - verts[va], verts[vc] - verts[va])
        if float(np.linalg.norm(cr)) <= 2.0 * AREA_EPS:
            continue                         # skip a degenerate refill tri
        if float(np.dot(cr, n)) < 0.0:
            va, vb, vc = va, vc, vb
        addition.append((va, vb, vc))
    if not addition:
        return None

    return set(link_tris), addition


def _collapse_pass(verts, tris):
    """Collapse every currently-collapsible, mutually-unclaimed sliver in one
    pass over `tris` (list of 3-tuples). Returns (new_tris, n_collapsed); if
    nothing collapsed, new_tris is `tris` itself (unchanged identity)."""
    nt = len(tris)
    edge_to_tris = defaultdict(list)
    vert_to_tris = defaultdict(set)
    for ti in range(nt):
        t = tris[ti]
        for x, y in ((t[0], t[1]), (t[1], t[2]), (t[2], t[0])):
            edge_to_tris[(x, y) if x < y else (y, x)].append(ti)
        for v in t:
            vert_to_tris[v].add(ti)

    removed = set()          # tri indices dropped this pass
    used_apex = set()        # vertices consumed as a merged-tri apex this pass
    additions = []
    n = 0

    for ti in range(nt):
        if ti in removed:
            continue
        geo = _sliver_geometry(verts, tris[ti])
        if geo is None:
            continue
        (e0, e1), b = geo
        if b in used_apex:
            continue                          # b already an apex this pass
        # If b has degree > 3 the clean degree-3 merge cannot apply; try the
        # general link collapse (remove b + every incident tri, planar-refill
        # the link cycle). Degree <= 3 falls through to the merge below.
        if len(vert_to_tris[b]) > 3:
            # Cascading spike-tip resolution: if b's link is a backtracking
            # slit, no planar triangulation matches its boundary (ear-clip
            # would underfill and crack). The slit is unfolded by collapsing
            # the spike tip -- the turnaround vertex strictly interior to the
            # overlapping link edge -- which is itself the T-vertex of another
            # sliver. Defer b here; that sliver collapses in this or a later
            # pass (collapse_slivers loops to a fixed point), after which b's
            # link is simple (or b drops to degree <= 3) and this branch or
            # the merge below finishes it. Deferring is safe because a slit
            # link never yields a valid collapse anyway.
            cyc = _build_link_cycle(tris, b, vert_to_tris)
            if cyc is not None and _link_is_slit(verts, cyc):
                continue
            gen = _collapse_vertex_link(verts, tris, ti, vert_to_tris, removed)
            if gen is not None:
                rem, add = gen
                removed |= rem
                additions.extend(add)
                n += 1
            continue
        eb0 = (e0, b) if e0 < b else (b, e0)
        eb1 = (e1, b) if e1 < b else (b, e1)
        t1_list = [k for k in edge_to_tris[eb0] if k != ti]
        t2_list = [k for k in edge_to_tris[eb1] if k != ti]
        if len(t1_list) != 1 or len(t2_list) != 1:
            continue                          # boundary / non-manifold: skip
        t1, t2 = t1_list[0], t2_list[0]
        if t1 == t2 or t1 in removed or t2 in removed:
            continue
        # T-vertex b must be incident to EXACTLY {sliver, T1, T2} (degree-3
        # clean pattern); any other incident tri means removing b would dangle.
        if vert_to_tris[b] != {ti, t1, t2}:
            continue
        # apex d: the vertex of T1 that is not an endpoint or the T-vertex; it
        # must also be in T2 (T1 and T2 share edge (b,d)).
        d = None
        for v in tris[t1]:
            if v != e0 and v != b:
                d = int(v)
                break
        if d is None or d not in tris[t2]:
            continue
        # orientation: the merged tri lies in T1's plane and must keep T1's
        # winding, else the signed volume flips. Orient against normal(T1).
        n_t1 = _tri_normal(verts, tris[t1])
        if n_t1 is None:
            continue
        n_cand = np.cross(verts[e1] - verts[e0], verts[d] - verts[e0])
        merged = (e0, e1, d) if float(np.dot(n_cand, n_t1)) >= 0.0 else (e0, d, e1)
        if _tri_normal(verts, merged) is None:
            continue                          # merged would be degenerate
        removed.add(ti)
        removed.add(t1)
        removed.add(t2)
        used_apex.add(d)
        additions.append(merged)
        n += 1

    if n == 0:
        return tris, 0
    return [tris[k] for k in range(nt) if k not in removed] + additions, n


def collapse_slivers(verts, tris):
    """Collapse zero-area collinear sliver triangles, preserving watertightness
    and signed volume. Returns (verts, tris, n_collapsed), where n_collapsed is
    the number of sliver T-vertices removed (each net -2 triangles).

    `verts` is returned unchanged: collapsed T-vertices may remain in the buffer
    as unused entries (the caller's vertex dedup drops them). Two moves are used,
    selected by the T-vertex's degree: a degree-3 merge (sliver + its two
    neighbours -> one triangle) and, for degree 4/5 T-vertices, a general link
    collapse (remove the T-vertex and every triangle incident to it, then
    planar-refill its link cycle). Slivers whose local topology is neither clean
    pattern (boundary, non-manifold, or non-planar link) are left verbatim. Each
    collapse is a net -2 triangles (degree-3: -3+1; degree k: -k+(k-2)), so the
    triangle count strictly decreases and the loop terminates.
    """
    verts = np.asarray(verts, dtype=np.float64)
    tris_list = [tuple(int(x) for x in t)
                 for t in np.asarray(tris, dtype=np.int64).reshape(-1, 3)]
    total = 0
    while True:
        tris_list, n = _collapse_pass(verts, tris_list)
        total += n
        if n == 0:
            break
    out = (np.array(tris_list, dtype=np.int64) if tris_list
           else np.zeros((0, 3), dtype=np.int64))
    return verts, out, total


# --------------------------------------------------------------------------
# invariants
# --------------------------------------------------------------------------
def _edge_census(tris):
    cnt = defaultdict(int)
    for f in tris:
        for a, b in ((f[0], f[1]), (f[1], f[2]), (f[2], f[0])):
            cnt[(int(a), int(b)) if a < b else (int(b), int(a))] += 1
    return cnt


def signed_volume(verts, tris):
    v0, v1, v2 = verts[tris[:, 0]], verts[tris[:, 1]], verts[tris[:, 2]]
    return float(np.einsum("ij,ij->i", v0, np.cross(v1 - v0, v2 - v0)).sum()) / 6.0


def verify_invariants(verts_in, tris_in, verts_out, tris_out,
                      vol_tol=DEFAULT_VOL_TOL):
    """Check the decimated mesh against the input. Returns a dict of checks;
    raises DecimateInvariantError if any hard invariant fails."""
    cnt_in = _edge_census(tris_in)
    cnt_out = _edge_census(tris_out)
    watertight_in = all(c == 2 for c in cnt_in.values())
    watertight_out = all(c == 2 for c in cnt_out.values())

    v_in = signed_volume(verts_in, tris_in)
    v_out = signed_volume(verts_out, tris_out)
    denom = max(abs(v_in), 1e-300)
    rel_vol = abs(v_out - v_in) / denom

    # boundary preservation: every original boundary edge survives, and no new
    # boundary appears (for a watertight input the output must stay watertight).
    checks = {
        "watertight_in": watertight_in,
        "watertight_out": watertight_out,
        "volume_in": v_in,
        "volume_out": v_out,
        "rel_volume_delta": rel_vol,
        "n_tri_in": len(tris_in),
        "n_tri_out": len(tris_out),
    }
    if watertight_in and not watertight_out:
        raise DecimateInvariantError(
            "input watertight but decimated mesh is not (crack introduced)")
    # Volume is a meaningful shape invariant only for closed (watertight)
    # meshes; for open/scanned inputs record the delta but do not gate on it.
    if watertight_in and rel_vol > vol_tol:
        raise DecimateInvariantError(
            f"signed volume changed by {rel_vol:.3e} > tol {vol_tol:.3e}")
    # No NEW degenerate output triangles. The input scan may itself contain
    # zero-area artifacts (kept verbatim where no patch retessellates over
    # them); those are the user's data, not our doing. Retessellation only ever
    # DROPS degenerate tris, so we refuse solely if it would ADD any.
    def _n_degenerate(va, ta):
        if len(ta) == 0:
            return 0
        cr = np.cross(va[ta[:, 1]] - va[ta[:, 0]], va[ta[:, 2]] - va[ta[:, 0]])
        return int((np.linalg.norm(cr, axis=1) <= 2.0 * AREA_EPS).sum())
    n_degen_in = _n_degenerate(verts_in, tris_in)
    n_degen_out = _n_degenerate(verts_out, tris_out)
    checks["n_degenerate_in"] = n_degen_in
    checks["n_degenerate_out"] = n_degen_out
    if n_degen_out > n_degen_in:
        raise DecimateInvariantError(
            f"decimation introduced {n_degen_out - n_degen_in} degenerate "
            f"triangles (input already had {n_degen_in})")
    return checks


# --------------------------------------------------------------------------
# top level
# --------------------------------------------------------------------------
def decimate_mesh(verts, tris, tol=DEFAULT_TOL, angle=DEFAULT_ANGLE,
                  vol_tol=DEFAULT_VOL_TOL, collapse_degenerate=True):
    """Decimate a triangle mesh in memory. Returns a DecimateResult.

    Patches that cannot be retessellated safely (or that would break an
    invariant) are left untouched; the whole operation is refused (raising
    DecimateInvariantError) only if the assembled output violates a hard
    invariant. `stats` records per-patch decisions for the audit trail.

    With `collapse_degenerate` (default), zero-area collinear sliver triangles
    are collapsed first (option A, Dustin 2026-12-30): they are tessellation
    artifacts, topologically load-bearing (deleting them would crack the
    surface), and block downstream consumers such as `step_export`. The
    collapse preserves the watertight census and signed volume. Coincident-
    vertex degeneracies are NOT touched (phase-1 contract). See
    work/preserve_20261230/DESIGN_sliver_collapse.md.
    """
    verts = np.asarray(verts, dtype=np.float64)
    tris = np.asarray(tris, dtype=np.int64)
    tris_orig = tris                      # invariant checks gate on the ORIGINAL

    n_slivers_collapsed = 0
    if collapse_degenerate:
        _, tris, n_slivers_collapsed = collapse_slivers(verts, tris)

    patches = group_planar_patches(verts, tris, tol, angle)

    # Triangles in patches of >=3 are merge candidates; everything else is kept
    # verbatim (patches of 1-2 tris can't be reduced below their own size).
    in_patch = np.zeros(len(tris), dtype=bool)
    mergeable = []
    for p in patches:
        if len(p) >= 3:
            in_patch[p] = True
            mergeable.append(p)
    kept = ~in_patch

    # Single output vertex buffer, deduplicated by ORIGINAL vertex id, so a
    # boundary vertex shared by a patch and a kept region (or by two patches)
    # stays ONE vertex — duplicating it would break the watertight census.
    out_verts = []
    out_tris = []
    vid_map = {}

    def get_vid(v):
        v = int(v)
        idx = vid_map.get(v)
        if idx is None:
            idx = len(out_verts)
            out_verts.append(verts[v])
            vid_map[v] = idx
        return idx

    for a, b, c in tris[kept]:
        out_tris.append((get_vid(a), get_vid(b), get_vid(c)))

    n_merged = 0
    n_merge_failed = 0
    for p in mergeable:
        res = retessellate_patch(verts, tris[p], tol)
        if res is None:
            # cannot retessellate safely -> leave the patch's tris untouched
            n_merge_failed += 1
            for a, b, c in tris[p]:
                out_tris.append((get_vid(a), get_vid(b), get_vid(c)))
            continue
        for a, b, c in res:                 # res: original-id triangles
            out_tris.append((get_vid(a), get_vid(b), get_vid(c)))
        n_merged += 1

    out_verts_arr = (np.array(out_verts, dtype=np.float64) if out_verts
                     else np.zeros((0, 3)))
    out_tris_arr = (np.array(out_tris, dtype=np.int64) if out_tris
                    else np.zeros((0, 3), dtype=np.int64))

    # Gate on the ORIGINAL input: collapse must not mask a regression (the
    # watertight/volume/degenerate checks are strictest against the raw scan).
    checks = verify_invariants(verts, tris_orig, out_verts_arr, out_tris_arr,
                               vol_tol)
    stats = dict(checks)
    stats.update({
        "n_patches": len(patches),
        "n_mergeable": len(mergeable),
        "n_merged": n_merged,
        "n_merge_failed": n_merge_failed,
        "n_slivers_collapsed": n_slivers_collapsed,
        "n_vert_in": len(verts),
        "n_vert_out": len(out_verts_arr),
        "tol": tol,
        "angle": angle,
    })
    return DecimateResult(out_verts_arr, out_tris_arr, stats)


# --------------------------------------------------------------------------
# CLI (phase 4):  decimate.py IN OUT [--planar-tol T] [--strict]
# --------------------------------------------------------------------------
# End-to-end tool: faceted mesh IN -> shape-preserving decimation -> STEP OUT.
# Dustin's decision (2026-12-30): the output stays in the STEP family, so the
# pipeline is  load -> decimate_mesh (collinear-sliver collapse + planar
# retessellation) -> step_export.mesh_to_step -> verify_step round-trip gate.
#
# Heavy imports (trimesh; cadquery/OCP via step_export) are LAZY so that
# `import decimate` remains the lightweight numpy-only engine documented at the
# top of this file.  Nothing below the CLI banner runs on import.
#
# Exit codes follow the repo contract:
#   0 OK | 1 ERROR | 2 DECLINED | 3 USAGE | 4 FIDELITY
EXIT_OK = 0
EXIT_ERROR = 1
EXIT_DECLINED = 2
EXIT_USAGE = 3
EXIT_FIDELITY = 4

IN_EXTS = (".stl", ".3mf")          # faceted mesh inputs (trimesh)
STEP_IN_EXTS = (".step", ".stp")    # triangulated STEP inputs (cadquery)
OUT_EXTS = (".step", ".stp")        # STEP family output (Dustin's decision)


def _load_mesh(path):
    """(verts, tris) float64/int64 from a faceted mesh file.

    STL/3MF go through trimesh (force="mesh" merges duplicate vertices);
    STEP/STP are tessellated with cadquery.  Raises ValueError for any other
    extension.  Lazy imports keep this module numpy-only on `import`.
    """
    ext = os.path.splitext(path)[1].lower()
    if ext in IN_EXTS:
        import trimesh
        m = trimesh.load(path, force="mesh")
        return (np.asarray(m.vertices, dtype=np.float64),
                np.asarray(m.faces, dtype=np.int64))
    if ext in STEP_IN_EXTS:
        import cadquery as cq
        shape = cq.importers.importStep(path)
        solid = shape.val() if hasattr(shape, "val") else shape
        cq_verts, cq_tris = solid.tessellate(DEFAULT_TOL)
        verts = np.array([(v.x, v.y, v.z) for v in cq_verts], dtype=np.float64)
        tris = np.array(cq_tris, dtype=np.int64)
        return verts, tris
    raise ValueError(f"unsupported input extension {ext!r} "
                     f"(expected one of {IN_EXTS + STEP_IN_EXTS})")


def _build_cli_parser():
    import argparse

    class _Parser(argparse.ArgumentParser):
        """argparse that exits with our own USAGE code, not argparse's 2, so
        the documented exit-code contract stays true for bad flags."""

        def error(self, message):  # pragma: no cover - exercised via CLI
            self.print_usage(sys.stderr)
            print(f"usage error: {message}", file=sys.stderr)
            sys.exit(EXIT_USAGE)

    p = _Parser(
        prog="decimate.py",
        description="Reduce triangle count on a faceted (mostly planar) mesh "
                    "without changing its shape, then export a STEP solid.",
        epilog="Exit codes: 0=OK 1=ERROR 2=DECLINED 3=USAGE 4=FIDELITY")
    p.add_argument("input",
                   help=f"faceted mesh to decimate "
                        f"({', '.join(IN_EXTS + STEP_IN_EXTS)})")
    p.add_argument("output",
                   help=f"STEP output path ({', '.join(OUT_EXTS)})")
    p.add_argument("--planar-tol", type=float, default=DEFAULT_TOL,
                   metavar="T",
                   help="planarity distance tolerance in mm for patch grouping "
                        "(default: %(default)s)")
    p.add_argument("--strict", action="store_true",
                   help="merge only exactly-coplanar patches (tol -> 0)")
    return p


def run_cli(argv=None):
    """CLI entry point. Returns the process exit code (does not sys.exit)."""
    parser = _build_cli_parser()
    args = parser.parse_args(argv)

    in_path, out_path = args.input, args.output
    tol = 0.0 if args.strict else args.planar_tol

    if not os.path.isfile(in_path):
        print(f"usage error: input not found: {in_path}", file=sys.stderr)
        return EXIT_USAGE
    if not out_path.lower().endswith(OUT_EXTS):
        print(f"usage error: output must end in one of {OUT_EXTS}, "
              f"got: {out_path!r}", file=sys.stderr)
        return EXIT_USAGE
    if tol < 0.0:
        print(f"usage error: --planar-tol must be >= 0, got {tol}",
              file=sys.stderr)
        return EXIT_USAGE

    try:
        verts, tris = _load_mesh(in_path)
    except ValueError as exc:
        print(f"usage error: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except Exception as exc:  # unreadable / malformed input
        print(f"ERROR: failed to load {in_path}: {exc}", file=sys.stderr)
        return EXIT_ERROR

    print(f"loaded {in_path}: V={len(verts)} F={len(tris)}")

    # 1) decimate (sliver collapse + planar retessellation), invariants gated
    try:
        res = decimate_mesh(verts, tris, tol=tol, collapse_degenerate=True)
    except DecimateInvariantError as exc:
        print(f"DECLINED: decimation invariant violated: {exc}",
              file=sys.stderr)
        return EXIT_DECLINED
    except Exception as exc:
        print(f"ERROR: decimation failed: {exc}", file=sys.stderr)
        return EXIT_ERROR

    st = res.stats
    print(f"decimated: F {st['n_tri_in']} -> {st['n_tri_out']} "
          f"(merged {st['n_merged']}/{st['n_mergeable']} patches, "
          f"collapsed {st['n_slivers_collapsed']} slivers, "
          f"{st['n_merge_failed']} patches kept)")
    print(f"  watertight in/out: {st['watertight_in']}/{st['watertight_out']}  "
          f"volume in/out: {st['volume_in']:.6g} / {st['volume_out']:.6g}  "
          f"rel_volume_delta: {st['rel_volume_delta']:.3e}")

    # 2) STEP export (sew -> solid -> validate -> write)
    try:
        import step_export as SE
        step_res = SE.mesh_to_step(res.verts, res.tris, out_path, tol=tol)
    except Exception as exc:
        # StepExportError (sew/solid/round-trip gate) -> DECLINED; else ERROR
        code = EXIT_DECLINED if type(exc).__name__ == "StepExportError" \
            else EXIT_ERROR
        print(f"{'DECLINED' if code == EXIT_DECLINED else 'ERROR'}: "
              f"STEP export failed: {exc}", file=sys.stderr)
        return code

    print(f"STEP exported: faces={step_res.stats['n_faces']} "
          f"(patch={step_res.stats['n_patch_faces']} "
          f"tri={step_res.stats['n_tri_faces']}) "
          f"solids={step_res.stats['n_solids']} "
          f"volume={step_res.stats['volume']:.6g}")

    # 3) round-trip verification (re-import, expected solid count, volume
    #    agreement against the exported shape)
    try:
        report = SE.verify_step(out_path, solid=step_res.solid,
                                expected_solids=step_res.stats["n_solids"])
    except Exception as exc:
        print(f"FIDELITY_FAILED: STEP round-trip verification failed: {exc}",
              file=sys.stderr)
        return EXIT_FIDELITY

    print(f"verified: valid={report['valid']} solids={report['n_solids']} "
          f"rel_volume_delta={report['rel_volume_delta']:.3e}")
    print(f"RESULT: OK exit={EXIT_OK} in={in_path} out={out_path} "
          f"tris_in={st['n_tri_in']} tris_out={st['n_tri_out']} "
          f"faces={step_res.stats['n_faces']} "
          f"volume={step_res.stats['volume']:.6g}")
    return EXIT_OK


if __name__ == "__main__":
    import os
    import sys
    raise SystemExit(run_cli())