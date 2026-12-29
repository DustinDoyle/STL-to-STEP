"""Generality tests for analytic_relief.py (orientation-agnostic groove & fillet detectors)."""
import math
import numpy as np
import pytest
import trimesh
import cadquery as cq

import analytic_relief


def _solid_to_mesh(solid, tmp_path, name="part.stl", tol=0.02, ang=0.12):
    p = tmp_path / name
    cq.exporters.export(solid, str(p), tolerance=tol, angularTolerance=ang)
    m = trimesh.load(str(p), file_type="stl")
    assert isinstance(m, trimesh.Trimesh) and m.is_watertight
    return m


def _rot_matrix(rx_deg=0.0, ry_deg=0.0, rz_deg=0.0):
    rx, ry, rz = map(math.radians, (rx_deg, ry_deg, rz_deg))
    Rx = np.array([[1, 0, 0], [0, math.cos(rx), -math.sin(rx)], [0, math.sin(rx), math.cos(rx)]])
    Ry = np.array([[math.cos(ry), 0, math.sin(ry)], [0, 1, 0], [-math.sin(ry), 0, math.cos(ry)]])
    Rz = np.array([[math.cos(rz), -math.sin(rz), 0], [math.sin(rz), math.cos(rz), 0], [0, 0, 1]])
    return Rz @ Ry @ Rx


def test_grooves_side_face_different_dimensions(tmp_path):
    """Grooves on +X side face along Z, patterned along Y (R=2.0, count=5, pitch=8.0)."""
    base = cq.Workplane("XY").box(20.0, 60.0, 30.0).val()
    solid = base
    R = 2.0
    pitch = 8.0
    ys = [-16.0, -8.0, 0.0, 8.0, 16.0]
    for y in ys:
        cyl = (cq.Workplane("XY", origin=(10.0, y, -20.0))
               .circle(R).extrude(40.0).val())
        solid = solid.cut(cyl)

    mesh = _solid_to_mesh(solid, tmp_path, "side_grooves.stl")
    pats = analytic_relief.detect_cylindrical_grooves(mesh)
    assert len(pats) >= 1
    pat = pats[0]
    assert pat["count"] == 5
    assert abs(pat["radius"] - R) < 0.08
    assert pat["pitch"] is not None and abs(pat["pitch"] - pitch) < 0.15
    assert abs(float(np.dot(pat["host_normal"], [1.0, 0.0, 0.0]))) > 0.98
    assert abs(float(np.dot(pat["axis"], [0.0, 0.0, 1.0]))) > 0.98

    # Verify analytic cutting helper recovers the exact volume
    rec, n_cut = analytic_relief.cut_cylindrical_grooves(base, pat)
    assert n_cut == 5
    assert all(f.geomType() in ("PLANE", "CYLINDER") for f in rec.Faces())
    verr = abs(rec.Volume() - solid.Volume()) / solid.Volume()
    assert verr < 0.005


def test_grooves_arbitrary_3d_rotation(tmp_path):
    """Grooves on a 3D-rotated block (R=1.5, count=4, pitch=6.5)."""
    solid = cq.Workplane("XY").box(24.0, 50.0, 14.0).val()
    R = 1.5
    pitch = 6.5
    for y in (-9.75, -3.25, 3.25, 9.75):
        cyl = (cq.Workplane("YZ", origin=(-15.0, y, 7.0))
               .circle(R).extrude(30.0).val())
        solid = solid.cut(cyl)

    mesh = _solid_to_mesh(solid, tmp_path, "rot_grooves.stl")
    R_mat = _rot_matrix(rx_deg=25.0, ry_deg=-15.0, rz_deg=35.0)
    T = np.eye(4)
    T[:3, :3] = R_mat
    T[:3, 3] = [12.0, -7.0, 4.0]
    mesh.apply_transform(T)

    pats = analytic_relief.detect_cylindrical_grooves(mesh)
    assert len(pats) >= 1
    pat = pats[0]
    assert pat["count"] == 4
    assert abs(pat["radius"] - R) < 0.08
    assert pat["pitch"] is not None and abs(pat["pitch"] - pitch) < 0.15
    expected_n = R_mat @ np.array([0.0, 0.0, 1.0])
    expected_u = R_mat @ np.array([1.0, 0.0, 0.0])
    assert float(np.dot(pat["host_normal"], expected_n)) > 0.97
    assert abs(float(np.dot(pat["axis"], expected_u))) > 0.97


def test_lengthwise_fillet_top_face_and_rotated(tmp_path):
    """Lengthwise fillet on a TOP (+Z/+Y) edge and on a 3D-rotated block (no bottom special-casing)."""
    R = 4.0
    box = cq.Workplane("XY").box(60.0, 24.0, 16.0)
    filleted = box.edges("|X and >Z and >Y").fillet(R).val()
    mesh = _solid_to_mesh(filleted, tmp_path, "top_fillet.stl")

    fillets = analytic_relief.detect_lengthwise_fillets(mesh)
    matches = [f for f in fillets if abs(f["radius"] - R) < 0.15 and f["adjacent_plane"] is not None]
    assert len(matches) >= 1
    f0 = matches[0]
    assert f0["convexity"] == "convex"
    assert abs(float(np.dot(f0["axis"], [1.0, 0.0, 0.0]))) > 0.98

    # Cut on a fresh box and verify pure-analytic volume match
    rec, ok = analytic_relief.cut_lengthwise_fillet(box.val(), f0)
    assert ok
    assert all(f.geomType() in ("PLANE", "CYLINDER") for f in rec.Faces())
    assert abs(rec.Volume() - filleted.Volume()) / filleted.Volume() < 0.002

    # Same part rotated arbitrarily in 3D
    R_mat = _rot_matrix(rx_deg=-20.0, ry_deg=30.0, rz_deg=15.0)
    T = np.eye(4)
    T[:3, :3] = R_mat
    mesh_rot = mesh.copy()
    mesh_rot.apply_transform(T)
    fillets_rot = analytic_relief.detect_lengthwise_fillets(mesh_rot)
    matches_rot = [f for f in fillets_rot if abs(f["radius"] - R) < 0.18 and f["adjacent_plane"] is not None]
    assert len(matches_rot) >= 1
    expected_u = R_mat @ np.array([1.0, 0.0, 0.0])
    assert abs(float(np.dot(matches_rot[0]["axis"], expected_u))) > 0.97


def test_negative_plain_box_with_hole(tmp_path):
    """Negative case: plain box with a through-hole has neither grooves nor lengthwise fillets."""
    solid = (cq.Workplane("XY").box(40.0, 30.0, 12.0)
             .faces(">Z").workplane().hole(6.0).val())
    mesh = _solid_to_mesh(solid, tmp_path, "plain_box_hole.stl")
    assert analytic_relief.detect_cylindrical_grooves(mesh) == []
    fillets = [f for f in analytic_relief.detect_lengthwise_fillets(mesh)
               if f["adjacent_plane"] is not None]
    assert fillets == []
