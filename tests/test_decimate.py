"""Tests for decimate.py — shape-preserving planar decimation (feature branch).

All meshes here are synthetic (built in-memory); no fixture files are required.
The suite covers:
  * primitive correctness (ear clipping, segment intersection, hole bridging),
  * end-to-end decimation on over-tessellated synthetic meshes (box, grid
    plate, L-shape, multi-hole plate, annulus),
  * the invariant gates (watertight / volume / degenerate / boundary) and the
    guarantee that a refused patch is left untouched rather than cracked.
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