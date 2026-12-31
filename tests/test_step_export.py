"""Tests for step_export.py — B-Rep solid construction + STEP export
(feature/planar-decimation, phases 2-3). All meshes synthetic; STEP files go to
pytest tmp_path. Covers: patch-merged faces (box / L-prism / holed prism),
the phase-3 exact-coplanarity merge gate (exact -> merge, tol-only -> faceted,
epsilon boundary), multi-solid export (compound of two closed boxes, open
component refusal, solid-count verification gate), no-merge mode, the
sew/validate rejection paths (open mesh, degenerate triangle, bad extension),
the STEP round-trip volume gate, and the per-triangle fallback branch.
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
import step_export as S

trimesh = pytest.importorskip("trimesh")


# --------------------------------------------------------------------------
# synthetic closed meshes
# --------------------------------------------------------------------------
def subdivided_box(extents=(20.0, 15.0, 10.0), subdiv=1):
    """Watertight over-tessellated box via trimesh midpoint subdivision."""
    box = trimesh.creation.box(extents=extents)
    for _ in range(subdiv):
        box = box.subdivide()
    return (np.asarray(box.vertices, dtype=np.float64),
            np.asarray(box.faces, dtype=np.int64))


def extrude_plate(verts2d, tris, h):
    """Close a CCW-triangulated 2D plate (z=0) into a prism of height h.
    Walls follow the directed boundary edges (outer + hole loops)."""
    n = len(verts2d)
    x, y = verts2d[:, 0], verts2d[:, 1]
    verts = np.vstack([np.column_stack([x, y, np.zeros(n)]),
                       np.column_stack([x, y, np.full(n, float(h))])])
    tris = np.asarray(tris, dtype=np.int64)
    bottom = tris[:, ::-1]                      # flip -> outward -z
    top = tris + n                              # keep CCW -> outward +z
    cnt = {}
    for f in tris:
        for a, b in ((f[0], f[1]), (f[1], f[2]), (f[2], f[0])):
            k = (int(a), int(b)) if a < b else (int(b), int(a))
            cnt[k] = cnt.get(k, 0) + 1
    walls = []
    for f in tris:
        for a, b in ((f[0], f[1]), (f[1], f[2]), (f[2], f[0])):
            k = (int(a), int(b)) if a < b else (int(b), int(a))
            if cnt[k] != 1:
                continue
            walls.append((a, b, b + n))
            walls.append((a, b + n, a + n))
    all_tris = np.vstack([bottom, top, np.array(walls, dtype=np.int64)])
    return verts, all_tris


def l_prism(h=1.0):
    """L-prism: [0,4]^2 minus [2,4]x[0,2], extruded. Closed, CCW-outward."""
    poly = [(0.0, 0.0), (4.0, 0.0), (4.0, 2.0), (2.0, 2.0),
            (2.0, 4.0), (0.0, 4.0)]
    ears = D.ear_clip(poly)
    assert ears is not None and len(ears) == 4
    tris = np.array([[a, b, c] for a, b, c in ears], dtype=np.int64)
    return extrude_plate(np.array(poly), tris, h)


def holed_prism(h=1.0):
    """[0,4]^2 plate with [1,3]^2 hole, extruded (annulus topology)."""
    V = np.array([
        (0, 0, 0), (4, 0, 0), (4, 4, 0), (0, 4, 0),
        (1, 1, 0), (3, 1, 0), (3, 3, 0), (1, 3, 0),
    ], dtype=np.float64)
    T = np.array([
        [0, 1, 5], [0, 5, 4], [1, 2, 6], [1, 6, 5],
        [2, 3, 7], [2, 7, 6], [3, 0, 4], [3, 4, 7],
    ], dtype=np.int64)
    return extrude_plate(V[:, :2], T, h)


def open_annulus_plate():
    """The holed plate WITHOUT thickness: an open surface (free edges)."""
    V = np.array([
        (0, 0, 0), (4, 0, 0), (4, 4, 0), (0, 4, 0),
        (1, 1, 0), (3, 1, 0), (3, 3, 0), (1, 3, 0),
    ], dtype=np.float64)
    T = np.array([
        [0, 1, 5], [0, 5, 4], [1, 2, 6], [1, 6, 5],
        [2, 3, 7], [2, 7, 6], [3, 0, 4], [3, 4, 7],
    ], dtype=np.int64)
    return V, T


# --------------------------------------------------------------------------
# end-to-end: box
# --------------------------------------------------------------------------
def test_box_six_faces_round_trip(tmp_path):
    v, t = subdivided_box()
    assert len(v) == 26 and len(t) == 48
    res = S.mesh_to_step(v, t, tmp_path / "box.step")
    st = res.stats
    assert st["n_patch_faces"] == 6 and st["n_tri_faces"] == 0
    assert st["n_patch_fallback"] == 0
    assert st["volume"] == pytest.approx(3000.0, abs=1e-9)
    rep = S.verify_step(st["path"], solid=res.solid)
    assert rep["valid"] and rep["n_faces"] == 6
    assert rep["rel_volume_delta"] < 1e-9


def test_box_no_merge_mode():
    v, t = subdivided_box()
    faces, st = S.build_faces(v, t, merge_patches=False)
    assert st["n_patch_faces"] == 0 and st["n_tri_faces"] == 48
    vol = S.validate_solid(S.build_solid(faces))
    assert vol == pytest.approx(3000.0, abs=1e-9)


def test_box_stats_consistency():
    v, t = subdivided_box()
    _, st = S.build_faces(v, t)
    assert st["n_faces"] == st["n_patch_faces"] + st["n_tri_faces"]
    assert st["merge_patches"] is True


# --------------------------------------------------------------------------
# concave + holed faces
# --------------------------------------------------------------------------
def test_l_prism_concave_faces(tmp_path):
    v, t = l_prism()
    res = S.mesh_to_step(v, t, tmp_path / "l.step")
    st = res.stats
    assert st["n_patch_faces"] == 8 and st["n_tri_faces"] == 0
    assert st["volume"] == pytest.approx(12.0, abs=1e-9)
    rep = S.verify_step(st["path"], solid=res.solid)
    assert rep["valid"] and rep["n_faces"] == 8
    assert rep["rel_volume_delta"] < 1e-9


def test_holed_prism_hole_wires(tmp_path):
    v, t = holed_prism()
    res = S.mesh_to_step(v, t, tmp_path / "holed.step")
    st = res.stats
    assert st["n_patch_fallback"] == 0
    # top + bottom holed faces + 8 wall faces
    assert st["n_patch_faces"] == 10 and st["n_tri_faces"] == 0
    assert st["volume"] == pytest.approx(12.0, abs=1e-9)
    rep = S.verify_step(st["path"], solid=res.solid)
    assert rep["valid"] and rep["n_faces"] == 10
    assert rep["rel_volume_delta"] < 1e-9


# --------------------------------------------------------------------------
# rejection paths
# --------------------------------------------------------------------------
def test_open_mesh_refused():
    v, t = open_annulus_plate()
    faces, _ = S.build_faces(v, t)
    with pytest.raises(S.StepExportError):
        S.build_solid(faces)


def test_degenerate_triangle_refused():
    v = np.array([[0.0, 0, 0], [1.0, 0, 0], [0.0, 0, 0], [0.0, 1, 0]],
                 dtype=np.float64)
    t = np.array([[0, 1, 2]], dtype=np.int64)  # verts 0 and 2 coincide
    with pytest.raises(S.StepExportError):
        S.build_faces(v, t)


def test_bad_extension_refused(tmp_path):
    v, t = subdivided_box()
    with pytest.raises(S.StepExportError):
        S.mesh_to_step(v, t, tmp_path / "box.stl")


def test_verify_step_mismatch_raises(tmp_path):
    v, t = subdivided_box()
    p = tmp_path / "box.step"
    S.mesh_to_step(v, t, p)
    # a unit box solid: volume 1 vs the exported box's 3000
    unit = trimesh.creation.box(extents=(1.0, 1.0, 1.0))
    wrong = S.build_solid(
        [S._triangle_face(np.asarray(unit.vertices), tri)
         for tri in np.asarray(unit.faces)])
    with pytest.raises(S.StepExportError, match="round-trip volume mismatch"):
        S.verify_step(str(p), solid=wrong)


# --------------------------------------------------------------------------
# fallback branch
# --------------------------------------------------------------------------
def test_fallback_branch_valid_solid(monkeypatch):
    v, t = subdivided_box()
    monkeypatch.setattr(S, "_patch_face", lambda verts, patch: None)
    faces, st = S.build_faces(v, t)
    assert st["n_patch_fallback"] == 6
    assert st["n_faces"] == 48 and st["n_tri_faces"] == 48
    vol = S.validate_solid(S.build_solid(faces))
    assert vol == pytest.approx(3000.0, abs=1e-9)


# --------------------------------------------------------------------------
# phase 3: exact-coplanarity merge gate
# --------------------------------------------------------------------------
def _two_tri_quad(dz=0.0):
    """Two tris forming one quad patch in z=0; vertex 3 lifted by `dz`
    (grouping still accepts it — drift is within DEFAULT_TOL — but the
    phase-3 gate keys on EXACT coplanarity)."""
    v = np.array([[0.0, 0, 0], [1, 0, 0], [0, 1, 0], [1, 1, 0]],
                 dtype=np.float64)
    v[3, 2] = dz
    t = np.array([[0, 2, 1], [1, 2, 3]], dtype=np.int64)
    return v, t


def test_phase3_exact_coplanar_patch_merges():
    v, t = _two_tri_quad(0.0)
    assert S._patch_max_deviation(v, t) == 0.0
    _, st = S.build_faces(v, t)
    assert st["n_patch_faces"] == 1
    assert st["n_tol_only_faceted"] == 0


def test_phase3_tol_only_patch_stays_faceted():
    """Drift within the grouping tol but > EXACT_COPLANAR_TOL: the patch
    stays faceted (Dustin's decision — no marginal merged faces)."""
    v, t = _two_tri_quad(1e-9)
    assert S._patch_max_deviation(v, t) == pytest.approx(1e-9, rel=1e-6)
    _, st = S.build_faces(v, t)
    assert st["n_patch_faces"] == 0
    assert st["n_tol_only_faceted"] == 1
    assert st["n_tri_faces"] == 2
    # and the faceted faces still sew into a valid solid
    faces, _ = S.build_faces(v, t)
    assert len(faces) == 2


def test_phase3_gate_at_epsilon_merges():
    """Drift exactly at EXACT_COPLANAR_TOL is still merged (gate is `>`)."""
    v, t = _two_tri_quad(S.EXACT_COPLANAR_TOL)
    _, st = S.build_faces(v, t)
    assert st["n_patch_faces"] == 1
    assert st["n_tol_only_faceted"] == 0


# --------------------------------------------------------------------------
# multi-solid export (compound of closed shells)
# --------------------------------------------------------------------------
def two_disjoint_boxes():
    """Two separated watertight boxes as ONE (verts, tris) mesh: sewing
    yields a compound of two closed shells."""
    v1, t1 = subdivided_box()
    v2, t2 = subdivided_box(extents=(10.0, 8.0, 6.0))
    v2 = v2 + np.array([50.0, 0.0, 0.0])
    return (np.vstack([v1, v2]),
            np.vstack([t1, t2 + len(v1)]))


def test_two_box_multi_solid_round_trip(tmp_path):
    v, t = two_disjoint_boxes()
    res = S.mesh_to_step(v, t, tmp_path / "two.step")
    st = res.stats
    assert st["n_solids"] == 2
    assert st["volume"] == pytest.approx(3000.0 + 480.0, abs=1e-6)
    rep = S.verify_step(st["path"], solid=res.solid, expected_solids=2)
    assert rep["valid"] and rep["n_solids"] == 2
    assert rep["rel_volume_delta"] < 1e-9


def test_multi_solid_with_open_component_declined(tmp_path):
    """A compound whose second shell is open (a hole) must be refused:
    free edges cannot be sewn closed."""
    v, t = two_disjoint_boxes()
    with pytest.raises(S.StepExportError):
        S.mesh_to_step(v, t[:-1], tmp_path / "bad.step")


def test_verify_step_solid_count_gate(tmp_path):
    v, t = two_disjoint_boxes()
    p = tmp_path / "two.step"
    S.mesh_to_step(v, t, p)
    with pytest.raises(S.StepExportError, match="expected 1"):
        S.verify_step(str(p))  # default: expects exactly 1 solid
    rep = S.verify_step(str(p), expected_solids=2)
    assert rep["n_solids"] == 2 and rep["valid"]


def test_build_solid_single_shell_contract():
    """build_solid keeps the single-solid contract: it refuses a multi-shell
    mesh even though build_solids accepts it."""
    v, t = two_disjoint_boxes()
    faces, _ = S.build_faces(v, t)
    with pytest.raises(S.StepExportError, match="expected exactly 1"):
        S.build_solid(faces)


# --------------------------------------------------------------------------
# ShapeFix repair fallback (invalid-but-repairable sewn solids)
#
# A sewn solid can be BRepCheck-invalid while every face/wire/edge/vertex
# passes (pinched merged-patch wires — seen on Filament_Feeder's largest
# shell).  build_solids offers such a solid to ShapeFix_Solid and accepts the
# repair ONLY if it is valid AND volume-unchanged within MAX_REPAIR_REL_VOL.
# These tests exercise that gate with faked OCCT symbols (a real Feeder run
# proves it end-to-end but takes ~30s, so it is not in the default suite).
# --------------------------------------------------------------------------
class _RepairedMarker:
    """Stand-in for the ShapeFix-repaired solid (identity-keyed by the fake
    analyzer below)."""


def _box_faces():
    v, t = subdivided_box()
    faces, _ = S.build_faces(v, t)
    return faces


def test_repair_accepts_valid_volume_stable_solid(monkeypatch):
    """An invalid solid whose ShapeFix repair is valid AND volume-stable is
    accepted, and counted in n_repaired."""
    faces = _box_faces()
    repaired = _RepairedMarker()

    class FakeAnalyzer:
        def __init__(self, sol):
            self.sol = sol

        def IsValid(self):
            # the MakeSolid result is invalid; only the repaired one passes
            return self.sol is repaired

    class FakeShapeFix:
        def __init__(self, sol):
            self.sol = sol

        def Perform(self):
            pass

        def Solid(self):
            return repaired

    monkeypatch.setattr(S, "BRepCheck_Analyzer", FakeAnalyzer)
    monkeypatch.setattr(S, "ShapeFix_Solid", FakeShapeFix)
    monkeypatch.setattr(S, "_volume_of", lambda sol: 1000.0)

    solids, n_repaired = S.build_solids(faces)
    assert len(solids) == 1
    assert solids[0] is repaired
    assert n_repaired == 1


def test_repair_rejects_volume_changing_fix(monkeypatch):
    """A repair that moves the solid's volume beyond MAX_REPAIR_REL_VOL is
    refused (we decline rather than export materially-repaired geometry)."""
    faces = _box_faces()
    repaired = _RepairedMarker()

    class FakeAnalyzer:
        def __init__(self, sol):
            self.sol = sol

        def IsValid(self):
            return self.sol is repaired

    class FakeShapeFix:
        def __init__(self, sol):
            pass

        def Perform(self):
            pass

        def Solid(self):
            return repaired

    # original volume 1000.0, repaired 999.0 -> |dv|/v = 1e-3 >> 1e-6
    monkeypatch.setattr(S, "BRepCheck_Analyzer", FakeAnalyzer)
    monkeypatch.setattr(S, "ShapeFix_Solid", FakeShapeFix)
    monkeypatch.setattr(
        S, "_volume_of",
        lambda sol: 999.0 if sol is repaired else 1000.0)

    with pytest.raises(S.StepExportError, match="volume"):
        S.build_solids(faces)


def test_repair_rejects_unrepairable_solid(monkeypatch):
    """A solid that is STILL invalid after ShapeFix is refused."""
    faces = _box_faces()

    class AlwaysInvalidAnalyzer:
        def __init__(self, sol):
            self.sol = sol

        def IsValid(self):
            return False

    class FakeShapeFix:
        def __init__(self, sol):
            self.sol = sol

        def Perform(self):
            pass

        def Solid(self):
            return self.sol  # "repair" changes nothing -> still invalid

    monkeypatch.setattr(S, "BRepCheck_Analyzer", AlwaysInvalidAnalyzer)
    monkeypatch.setattr(S, "ShapeFix_Solid", FakeShapeFix)

    with pytest.raises(S.StepExportError, match="could not repair"):
        S.build_solids(faces)