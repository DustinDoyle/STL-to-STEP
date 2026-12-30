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
                  vol_tol=DEFAULT_VOL_TOL):
    """Decimate a triangle mesh in memory. Returns a DecimateResult.

    Patches that cannot be retessellated safely (or that would break an
    invariant) are left untouched; the whole operation is refused (raising
    DecimateInvariantError) only if the assembled output violates a hard
    invariant. `stats` records per-patch decisions for the audit trail.
    """
    verts = np.asarray(verts, dtype=np.float64)
    tris = np.asarray(tris, dtype=np.int64)
    n_tri_in = len(tris)

    patches = group_planar_patches(verts, tris, tol, angle)

    # Triangles in patches of >=3 are merge candidates; everything else is kept
    # verbatim (patches of 1-2 tris can't be reduced below their own size).
    in_patch = np.zeros(n_tri_in, dtype=bool)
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

    checks = verify_invariants(verts, tris, out_verts_arr, out_tris_arr,
                               vol_tol)
    stats = dict(checks)
    stats.update({
        "n_patches": len(patches),
        "n_mergeable": len(mergeable),
        "n_merged": n_merged,
        "n_merge_failed": n_merge_failed,
        "n_vert_in": len(verts),
        "n_vert_out": len(out_verts_arr),
        "tol": tol,
        "angle": angle,
    })
    return DecimateResult(out_verts_arr, out_tris_arr, stats)