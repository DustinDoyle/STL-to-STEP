"""Tests for decimate.py — shape-preserving planar decimation (feature branch).

All meshes here are synthetic (built in-memory); no fixture files are required.
The suite covers:
  * primitive correctness (ear clipping, segment intersection, hole bridging),
  * end-to-end decimation on over-tessellated synthetic meshes (box, grid
    plate, L-shape, multi-hole plate, annulus),
  * the invariant gates (watertight / volume / degenerate / boundary) and the
    guarantee that a refused patch is left untouched rather than cracked,
  * collinear sliver collapse: the degree-3 merge, degree>3 planar link
    collapse, slit defer + cascading spike-tip resolution, and the verbatim
    fallback for slivers that cannot collapse.
"""
import os
import sys

for _v in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_v, "1")

import numpy as np
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import decimate as D


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------
def area3(verts, tris):
    """Total triangle area of a mesh (sum of |cross|/2)."""
    verts = np.asarray(verts, dtype=np.float64)
    tris = np.asarray(tris)
    if len(tris) == 0:
        return 0.0
    return float(sum(
        np.linalg.norm(np.cross(verts[b] - verts[a], verts[c] - verts[a])) / 2
        for a, b, c in tris))


def grid_plate(n):
    """Open square plate in z=0: (n+1)x(n+1) vertex grid, each cell -> 2 tris."""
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
    return np.array(verts), np.array(tris, dtype=np.int64)


def grid_plate_with_cell_holes(n, remove_cells):
    """Grid plate with whole cells removed (clean rectangular holes)."""
    verts, tris = grid_plate(n)
    drop = set()
    k = 0
    for i in range(n):
        for j in range(n):
            if (i, j) in remove_cells:
                drop.update((k, k + 1))
            k += 2
    keep = [t for ti, t in enumerate(tris) if ti not in drop]
    return verts, np.array(keep, dtype=np.int64)


def l_shape_plate():
    """Open L-shaped plate (concave boundary) from a 4x4 grid minus a 2x2 corner."""
    removed = {(2, 0), (3, 0), (2, 1), (3, 1)}
    verts, idx = [], {}
    n = 4
    for i in range(n + 1):
        for j in range(n + 1):
            idx[(i, j)] = len(verts)
            verts.append((float(i), float(j), 0.0))
    tris = []
    for i in range(n):
        for j in range(n):
            if (i, j) in removed:
                continue
            a, b = idx[(i, j)], idx[(i + 1, j)]
            c, d = idx[(i + 1, j + 1)], idx[(i, j + 1)]
            tris.append((a, b, c))
            tris.append((a, c, d))
    return np.array(verts), np.array(tris, dtype=np.int64)


def annulus_mesh():
    """Square plate [0,4]^2 with a square hole [1,3]^2 in z=0 (8 boundary verts).

    Hand-built minimal triangulation (8 tris); already at t_min, so this is
    used to exercise retessellate_patch directly rather than for reduction.
    """
    V = np.array([
        (0, 0, 0), (4, 0, 0), (4, 4, 0), (0, 4, 0),
        (1, 1, 0), (3, 1, 0), (3, 3, 0), (1, 3, 0),
    ], dtype=np.float64)
    T = np.array([
        [0, 1, 5], [0, 5, 4], [1, 2, 6], [1, 6, 5],
        [2, 3, 7], [2, 7, 6], [3, 0, 4], [3, 4, 7],
    ], dtype=np.int64)
    return V, T


def subdivided_box(extents=(20.0, 15.0, 10.0), subdiv=1):
    """Watertight over-tessellated box via trimesh (midpoint subdivision keeps
    faces planar and the mesh watertight)."""
    trimesh = pytest.importorskip("trimesh")
    box = trimesh.creation.box(extents=extents)
    for _ in range(subdiv):
        box = box.subdivide()
    return (np.asarray(box.vertices, dtype=np.float64),
            np.asarray(box.faces, dtype=np.int64))


# --------------------------------------------------------------------------
# primitive: ear clipping
# --------------------------------------------------------------------------
def test_ear_clip_rectangle():
    poly = [(0.0, 0.0), (2.0, 0.0), (2.0, 1.0), (0.0, 1.0)]  # CCW
    tris = D.ear_clip(poly)
    assert tris is not None
    assert len(tris) == 2                       # n - 2
    # total area preserved
    tot = sum(abs(D._signed_area2([poly[a], poly[b], poly[c]])) / 2
              for a, b, c in tris)
    assert tot == pytest.approx(2.0)


def test_ear_clip_rejects_cw():
    poly = [(0.0, 0.0), (0.0, 1.0), (2.0, 1.0), (2.0, 0.0)]  # CW
    assert D.ear_clip(poly) is None


def test_ear_clip_concave_l():
    # L-shape (6 verts, concave), CCW
    poly = [(0.0, 0.0), (2.0, 0.0), (2.0, 1.0), (1.0, 1.0),
            (1.0, 2.0), (0.0, 2.0)]
    tris = D.ear_clip(poly)
    assert tris is not None
    assert len(tris) == 4                       # n - 2
    tot = sum(abs(D._signed_area2([poly[a], poly[b], poly[c]])) / 2
              for a, b, c in tris)
    assert tot == pytest.approx(3.0)            # L area = 2*1 + 1*1


# --------------------------------------------------------------------------
# primitive: segment intersection (bridge visibility)
# --------------------------------------------------------------------------
def test_segments_intersect_variants():
    # proper crossing
    assert D._segments_intersect((0, 0), (2, 2), (0, 2), (2, 0)) is True
    # disjoint
    assert D._segments_intersect((0, 0), (1, 0), (5, 5), (6, 6)) is False
    # endpoint touch (shared endpoint) counts as intersecting
    assert D._segments_intersect((0, 0), (1, 0), (1, 0), (2, 0)) is True
    # collinear overlap
    assert D._segments_intersect((0, 0), (2, 0), (1, 0), (3, 0)) is True
    # T-touch (endpoint lands in the middle of the other segment)
    assert D._segments_intersect((0, 0), (2, 0), (1, 0), (1, 1)) is True


# --------------------------------------------------------------------------
# primitive: hole bridging
# --------------------------------------------------------------------------
def test_bridge_hole_slit_area():
    # outer square [0,4]^2 (CCW), inner square hole (CW); bridged slit must have
    # signed area == outer - hole.
    outer = [(0.0, 0.0), (4.0, 0.0), (4.0, 4.0), (0.0, 4.0)]
    hole = [(1.0, 1.0), (1.0, 3.0), (3.0, 3.0), (3.0, 1.0)]  # CW
    merged = D._bridge_hole(outer, hole)
    assert merged is not None
    # shoelace area of merged == 16 - 4 = 12  (signed_area2 = 2*area = 24)
    assert D._signed_area2(merged) == pytest.approx(24.0)


# --------------------------------------------------------------------------
# end-to-end: watertight box
# --------------------------------------------------------------------------
def test_subdivided_box_reduces_and_preserves():
    V, T = subdivided_box(subdiv=1)
    assert len(T) == 48
    res = D.decimate_mesh(V, T)
    assert len(res.tris) == 36                  # 6 faces x 6 (8-gon -> 6 tris)
    assert res.stats["watertight_in"] is True
    assert res.stats["watertight_out"] is True
    assert res.stats["volume_out"] == pytest.approx(res.stats["volume_in"],
                                                    rel=1e-9)
    assert res.stats["n_merged"] == 6
    assert res.stats["n_merge_failed"] == 0


def test_subdivided_box_volume_exact():
    V, T = subdivided_box(extents=(20.0, 15.0, 10.0), subdiv=1)
    res = D.decimate_mesh(V, T)
    assert res.stats["volume_in"] == pytest.approx(3000.0, rel=1e-9)
    assert res.stats["volume_out"] == pytest.approx(3000.0, rel=1e-9)


# --------------------------------------------------------------------------
# end-to-end: open planar plates
# --------------------------------------------------------------------------
def test_grid_plate_reduces_area_preserved():
    V, T = grid_plate(6)
    a0 = area3(V, T)
    res = D.decimate_mesh(V, T)
    assert len(res.tris) < len(T)               # reduced
    assert area3(res.verts, res.tris) == pytest.approx(a0, rel=1e-9)
    assert res.stats["watertight_out"] is False  # stays open
    # open mesh: volume gate not applied (no exception raised)


def test_grid_plate_minimal_is_boundary_polygon():
    # a 6x6 grid plate has a 24-vert boundary loop -> 22 tris after retess
    V, T = grid_plate(6)
    res = D.decimate_mesh(V, T)
    assert len(res.tris) == 22                  # 24 boundary verts - 2


def test_l_shape_concave_reduces():
    V, T = l_shape_plate()
    a0 = area3(V, T)
    res = D.decimate_mesh(V, T)
    assert len(res.tris) < len(T)
    assert area3(res.verts, res.tris) == pytest.approx(a0, rel=1e-9)


def test_multihole_plate_reduces():
    # 8x8 grid plate with 6 clean rectangular holes -> 7 boundary loops
    V, T = grid_plate_with_cell_holes(8, {(1, 1), (5, 1), (1, 5),
                                          (5, 5), (3, 3), (6, 3)})
    a0 = area3(V, T)
    res = D.decimate_mesh(V, T)
    assert len(res.tris) < len(T)
    assert area3(res.verts, res.tris) == pytest.approx(a0, rel=1e-9)
    assert res.stats["n_merge_failed"] == 0


def test_annulus_retessellate():
    # hand-built annulus is already minimal; retessellate_patch reproduces it
    V, T = annulus_mesh()
    out = D.retessellate_patch(V, T, D.DEFAULT_TOL)
    assert out is not None
    assert len(out) == 8                        # t_min = 8 + 2*1 - 2
    used = sorted(set(out.ravel().tolist()))
    assert used == list(range(8))               # all 8 boundary verts used
    # area preserved and all normals +z
    a_in = area3(V, T)
    assert area3(V, out) == pytest.approx(a_in, rel=1e-9)
    for a, b, c in out:
        cr = np.cross(V[b] - V[a], V[c] - V[a])
        assert cr[2] > 0                        # +z normal


# --------------------------------------------------------------------------
# invariant gates (verify_invariants called directly)
# --------------------------------------------------------------------------
def _box_mesh(scale=1.0):
    V, T = subdivided_box(extents=(2.0, 2.0, 2.0), subdiv=0)
    return V * scale, T


def test_watertight_gate_rejects_crack():
    V, T = _box_mesh()
    cracked = T[:-1]                            # drop one tri -> crack
    with pytest.raises(D.DecimateInvariantError, match="watertight"):
        D.verify_invariants(V, T, V, cracked)


def test_volume_gate_rejects_scaled_output():
    V, T = _box_mesh()
    V2 = V * 2.0                                # watertight, 8x volume
    with pytest.raises(D.DecimateInvariantError, match="volume"):
        D.verify_invariants(V, T, V2, T)


def test_volume_gate_allows_small_drift():
    V, T = _box_mesh()
    # nudge one vertex by a sub-tolerance amount: tiny volume change is allowed
    V2 = V.copy()
    V2[0] += np.array([1e-9, 0.0, 0.0])
    checks = D.verify_invariants(V, T, V2, T)
    assert checks["rel_volume_delta"] < D.DEFAULT_VOL_TOL


def test_degenerate_gate_tolerates_input_artifacts():
    # open plate with one zero-area tri added; output keeps it -> no new degen
    V, T = grid_plate(3)
    degen = np.array([[0, 0, 1]], dtype=np.int64)   # verts 0 and 0 coincide
    T2 = np.vstack([T, degen])
    checks = D.verify_invariants(V, T2, V, T2)  # in == out
    assert checks["n_degenerate_in"] == checks["n_degenerate_out"] == 1


def test_degenerate_gate_rejects_new_degenerate():
    V, T = grid_plate(3)                        # no degenerate tris
    degen = np.array([[0, 0, 1]], dtype=np.int64)
    T2 = np.vstack([T, degen])                  # output gains one
    with pytest.raises(D.DecimateInvariantError, match="degenerate"):
        D.verify_invariants(V, T, V, T2)


# --------------------------------------------------------------------------
# robustness
# --------------------------------------------------------------------------
def test_already_minimal_box_untouched():
    # a plain box (12 tris) is already at t_min per face -> nothing to reduce
    V, T = subdivided_box(extents=(2.0, 2.0, 2.0), subdiv=0)
    res = D.decimate_mesh(V, T)
    assert len(res.tris) == 12
    assert res.stats["watertight_out"] is True
    assert res.stats["volume_out"] == pytest.approx(res.stats["volume_in"])


def test_malformed_patch_left_untouched():
    # a pinched/degenerate patch must not crash the whole operation; the engine
    # either retessellates or keeps the original tris, never producing a crack.
    V, T = grid_plate(4)
    # collapse two grid vertices onto one spot to create a degenerate region
    V2 = V.copy()
    V2[1] = V2[0]
    # operation must not raise (patch kept) OR must stay valid
    try:
        res = D.decimate_mesh(V2, T)
    except D.DecimateInvariantError:
        pytest.skip("refused malformed input (acceptable)")
    # if it completed, the mesh must remain a valid (non-cracked) surface
    assert res.stats["watertight_out"] == res.stats["watertight_in"]


# --------------------------------------------------------------------------
# collinear sliver collapse (cascade spike-tip resolution)
# --------------------------------------------------------------------------
def edge_counts(tris):
    """Undirected edge census: how many triangles use each undirected edge."""
    cnt = {}
    for f in tris:
        for a, b in ((f[0], f[1]), (f[1], f[2]), (f[2], f[0])):
            k = (int(a), int(b)) if a < b else (int(b), int(a))
            cnt[k] = cnt.get(k, 0) + 1
    return cnt


def is_orientable(tris):
    """True iff every directed edge appears at most once (consistent winding,
    i.e. the surface is locally orientable -- no two tris traverse a shared
    edge in the same direction)."""
    seen = set()
    for f in tris:
        for a, b in ((f[0], f[1]), (f[1], f[2]), (f[2], f[0])):
            k = (int(a), int(b))
            if k in seen:
                return False
            seen.add(k)
    return True


def no_slivers_left(verts, tris):
    """True iff no triangle in `tris` is a collinear-distinct sliver."""
    return all(D._sliver_geometry(verts, t) is None for t in tris)


def degenerate_tetrahedron():
    """Zero-volume closed surface containing one degree-3 collinear sliver
    (A, B, C collinear, T-vertex B): the sliver plus the 3 tris that pair its
    edges. Exercises the degree-3 merge (sliver + 2 neighbours -> 1 tri)."""
    V = np.array([(0, 0, 0), (1, 0, 0), (2, 0, 0), (1, 1, 1)], dtype=np.float64)
    T = np.array([[0, 1, 2], [1, 0, 3], [2, 1, 3], [0, 2, 3]], dtype=np.int64)
    return V, T


def grid_plate_moved_vertex(n=4, tri_pick=0):
    """Grid plate with the third vertex of tri `tri_pick` moved onto the
    segment joining the other two: a collinear sliver whose T-vertex has
    degree 6 and an automatically planar, simple link (everything is z=0).
    Exercises the degree>3 general link collapse on an open surface."""
    V, T = grid_plate(n)
    p, q, r = (int(x) for x in T[tri_pick])
    V = V.copy()
    V[r] = 0.5 * (V[p] + V[q])
    return V, T


def fan_sliver_patch(k=4):
    """Open fan patch: T-vertex b at the origin with degree-k planar link and
    a sliver (b, x, y) whose link edge (x, y) passes through b (x=(1,0),
    y=(-1,0)); the remaining neighbours fan out above the line so the link
    polygon is simple -- a straight 180-degree vertex, NOT a backtracking
    slit."""
    up = {4: [(0.5, 1.0), (-0.5, 1.0)],
          5: [(0.5, 1.0), (0.0, 1.5), (-0.5, 1.0)]}[k]
    verts = [(1.0, 0.0, 0.0), (-1.0, 0.0, 0.0), (0.0, 0.0, 0.0)]
    verts += [(px, py, 0.0) for (px, py) in up]
    nbrs = [0] + list(range(3, 3 + len(up))) + [1]      # ccw link: x, up..., y
    b = 2
    tris = [(b, u, v) for u, v in zip(nbrs, nbrs[1:] + nbrs[:1])]
    return np.array(verts), np.array(tris, dtype=np.int64)


def slit_cascade_patch():
    """Open patch whose T-vertex b has a backtracking SLIT link and whose spike
    tip (the turnaround vertex, strictly interior to the overlapping link
    edge) is itself a degree-3 sliver T-vertex. The slit sliver cannot collapse
    directly; the cascade defers it, collapses the tip first, and then b's link
    is simple so b collapses too (cascading spike-tip resolution)."""
    e0, b, tip, e1, n5 = 0, 1, 2, 3, 4
    V = np.array([
        (0.0, 0.0, 0.0),   # e0
        (1.0, 0.0, 0.0),   # b   (slit T-vertex)
        (2.0, 0.0, 0.0),   # tip (turnaround; degree-3 sliver T-vertex)
        (4.0, 0.0, 0.0),   # e1
        (1.0, 2.0, 0.0),   # n5
    ], dtype=np.float64)
    T = np.array([
        [e0, b, e1],       # sliver, T-vertex b; link is a backtracking slit
        [b, n5, e0],
        [b, tip, n5],
        [b, e1, tip],      # sliver, T-vertex tip (collapsible, degree 3)
        [e1, tip, n5],
    ], dtype=np.int64)
    return V, T


def unresolvable_slit_patch():
    """Slit at b whose spike tip is a sliver that CANNOT collapse (the tip's
    link is not a clean cycle), so the cascade never resolves. The engine must
    leave both slivers verbatim rather than crack the surface."""
    e0, b, tip, e1, n5, n6 = 0, 1, 2, 3, 4, 5
    V = np.array([
        (0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (2.0, 0.0, 0.0),
        (4.0, 0.0, 0.0), (1.0, 2.0, 0.0), (2.0, 1.0, 0.0),
    ], dtype=np.float64)
    T = np.array([
        [e0, b, e1],       # slit sliver at b
        [b, n5, e0],
        [b, tip, n5],
        [b, e1, tip],      # sliver at tip, but the tip link is malformed
        [e1, tip, n5],
        [e1, tip, n6],     # extra tri: tip degree 4, link not a clean cycle
    ], dtype=np.int64)
    return V, T


def box_moved_vertex_case():
    """Watertight subdivided box with one vertex moved onto the line of two
    others: a degree>3 sliver with a planar link on a closed surface. Scans
    deterministically for the first collapsible moved-vertex case (trimesh's
    box/subdivide is deterministic for a given build)."""
    V0, T0 = subdivided_box(extents=(2.0, 2.0, 2.0), subdiv=1)
    for ti in range(len(T0)):
        p, q, r = (int(x) for x in T0[ti])
        for src, dst in ((r, 0.5 * (V0[p] + V0[q])),
                         (p, 0.5 * (V0[q] + V0[r])),
                         (q, 0.5 * (V0[p] + V0[r]))):
            V = V0.copy()
            V[src] = dst
            if D.collapse_slivers(V, T0)[2] >= 1:
                return V, T0
    pytest.skip("no collapsible sliver in this trimesh build")


def test_degree3_merge_degenerate_tetrahedron():
    V, T = degenerate_tetrahedron()
    cv, ct, n = D.collapse_slivers(V, T)
    assert n == 1
    assert len(ct) == len(T) - 2                    # degree-3: -3 + 1
    assert no_slivers_left(cv, ct)
    # the merged tri keeps a consistent winding: every directed edge unique
    assert is_orientable(ct)
    # still a closed (watertight census) surface, volume preserved (0 -> 0)
    assert all(c == 2 for c in edge_counts(ct).values())
    assert D.signed_volume(cv, ct) == pytest.approx(D.signed_volume(V, T),
                                                    abs=1e-12)


def test_degree4_link_collapse():
    V, T = fan_sliver_patch(4)
    a0 = area3(V, T)
    cv, ct, n = D.collapse_slivers(V, T)
    assert n == 1
    assert len(ct) == len(T) - 2                    # degree k: -k + (k-2)
    assert no_slivers_left(cv, ct)
    assert area3(cv, ct) == pytest.approx(a0, rel=1e-9)
    # open surface kept manifold: no cracked (count 1) or duplicated (3+) edges
    assert all(c in (1, 2) for c in edge_counts(ct).values())


def test_degree5_link_collapse():
    V, T = fan_sliver_patch(5)
    a0 = area3(V, T)
    cv, ct, n = D.collapse_slivers(V, T)
    assert n == 1
    assert len(ct) == len(T) - 2
    assert no_slivers_left(cv, ct)
    assert area3(cv, ct) == pytest.approx(a0, rel=1e-9)
    assert all(c in (1, 2) for c in edge_counts(ct).values())


def test_grid_plate_degree6_link_collapse():
    V, T = grid_plate_moved_vertex(n=4, tri_pick=0)
    a0 = area3(V, T)
    cv, ct, n = D.collapse_slivers(V, T)
    assert n == 1
    assert len(ct) == len(T) - 2
    assert no_slivers_left(cv, ct)
    assert area3(cv, ct) == pytest.approx(a0, rel=1e-9)
    assert all(c in (1, 2) for c in edge_counts(ct).values())


def test_slit_deferred_then_cascade_resolves():
    V, T = slit_cascade_patch()
    a0 = area3(V, T)
    # first pass: only the degree-3 spike tip collapses; the slit sliver defers
    t1, n1 = D._collapse_pass(V, [tuple(int(x) for x in t) for t in T])
    assert n1 == 1
    # second pass: the slit sliver's link is now simple -> degree-3 merge
    t2, n2 = D._collapse_pass(V, t1)
    assert n2 == 1
    # end-to-end: both resolve, area preserved, nothing left over
    cv, ct, n = D.collapse_slivers(V, T)
    assert n == 2
    assert len(ct) == len(T) - 4
    assert no_slivers_left(cv, ct)
    assert area3(cv, ct) == pytest.approx(a0, rel=1e-9)


def test_unresolvable_slit_left_verbatim():
    V, T = unresolvable_slit_patch()
    cv, ct, n = D.collapse_slivers(V, T)
    assert n == 0
    assert len(ct) == len(T)
    assert [tuple(int(x) for x in t) for t in ct] == \
        [tuple(int(x) for x in t) for t in T]
    # the slivers are still there (conservative fallback, never a crack)
    assert sum(1 for t in ct if D._sliver_geometry(cv, t) is not None) == 2


def test_link_is_slit_backtracking_vs_straight():
    V = np.array([[0., 0., 0.], [1., 0., 0.], [2., 0., 0.],
                  [0., 1., 0.], [1., 1., 0.]])
    # backtracking slit: edges (a,c)=[0,2] and (c,b)=[1,2] overlap on [1,2]
    assert D._seg_collinear_overlap(V, (0, 2), (2, 1))
    assert D._link_is_slit(V, [0, 2, 1, 4])
    # straight 180-degree vertex: adjacent collinear edges share only point b
    # (zero-length overlap -> NOT a slit; the link is still a simple polygon)
    assert not D._seg_collinear_overlap(V, (0, 1), (1, 2))
    assert not D._link_is_slit(V, [0, 1, 2, 4])
    # genuinely non-collinear link (unit square)
    assert not D._link_is_slit(V, [0, 1, 4, 3])


def test_collapse_preserves_watertight_volume_box():
    V, T = box_moved_vertex_case()
    v0 = D.signed_volume(V, T)
    cv, ct, n = D.collapse_slivers(V, T)
    assert n >= 1
    assert len(ct) == len(T) - 2 * n                # each collapse is net -2
    assert no_slivers_left(cv, ct)
    # closed surface: watertight census kept, winding kept, volume kept
    assert all(c == 2 for c in edge_counts(ct).values())
    assert is_orientable(ct)
    assert D.signed_volume(cv, ct) == pytest.approx(v0, rel=1e-9)


def test_coincident_vertex_degeneracy_untouched():
    # a coincident-vertex (zero-area) tri is NOT a collinear-distinct sliver:
    # collapse_slivers must leave it alone (the decimation path owns it)
    V, T = grid_plate(3)
    T2 = np.vstack([T, np.array([[0, 0, 1]], dtype=np.int64)])
    cv, ct, n = D.collapse_slivers(V, T2)
    assert n == 0
    assert len(ct) == len(T2)
    assert D._sliver_geometry(cv, [0, 0, 1]) is None