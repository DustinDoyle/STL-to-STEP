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
    assert analytic_relief.detect_toroidal_fillets(mesh) == []


def test_toroidal_fillet_top_face_full_ring(tmp_path):
    """Full 360-deg toroidal band tangent to +Z top plane (R_maj=16, r_min=4)."""
    base = cq.Workplane("XY").circle(20.0).extrude(14.0).val()
    filleted = cq.Workplane("XY").circle(20.0).extrude(14.0).faces(">Z").edges().fillet(4.0).val()
    mesh = _solid_to_mesh(filleted, tmp_path, "torus_top_full.stl")

    tori = analytic_relief.detect_toroidal_fillets(mesh)
    assert len(tori) == 1
    t = tori[0]
    assert t["convexity"] == "convex"
    assert t["radial_side"] == "outer"
    assert t["full_circle"] is True
    assert abs(t["major_radius"] - 16.0) < 0.1
    assert abs(t["minor_radius"] - 4.0) < 0.1
    assert float(np.dot(t["tangent_plane"]["normal"], [0.0, 0.0, 1.0])) > 0.99

    rec, ok = analytic_relief.cut_toroidal_fillet(base, t)
    assert ok
    types = {f.geomType() for f in rec.Faces()}
    assert "TORUS" in types and "BSPLINE" not in types
    assert abs(rec.Volume() - filleted.Volume()) / filleted.Volume() < 0.002


def test_toroidal_fillet_side_face_and_3d_rotated(tmp_path):
    """Partial 180-deg toroidal band on +X side face and on a 3D-rotated copy."""
    base = (cq.Workplane("YZ")
            .moveTo(0, -15).lineTo(25, -15).lineTo(25, 15).lineTo(0, 15)
            .threePointArc((-15, 0), (0, -15)).close()
            .extrude(12.0).val())
    filleted = (cq.Workplane("YZ")
                .moveTo(0, -15).lineTo(25, -15).lineTo(25, 15).lineTo(0, 15)
                .threePointArc((-15, 0), (0, -15)).close()
                .extrude(12.0)
                .edges(">X and (<Y)").fillet(3.0).val())
    mesh = _solid_to_mesh(filleted, tmp_path, "torus_side_partial.stl")

    tori = analytic_relief.detect_toroidal_fillets(mesh)
    assert len(tori) == 1
    t = tori[0]
    assert t["convexity"] == "convex"
    assert abs(t["major_radius"] - 12.0) < 0.12
    assert abs(t["minor_radius"] - 3.0) < 0.12
    assert t["major_span_deg"] > 150.0
    assert float(np.dot(t["tangent_plane"]["normal"], [1.0, 0.0, 0.0])) > 0.99

    rec, ok = analytic_relief.cut_toroidal_fillet(base, t)
    assert ok
    types = {f.geomType() for f in rec.Faces()}
    assert "TORUS" in types and "BSPLINE" not in types
    assert abs(rec.Volume() - filleted.Volume()) / filleted.Volume() < 0.005

    # Arbitrarily rotated 3D copy
    R_mat = _rot_matrix(rx_deg=25.0, ry_deg=-20.0, rz_deg=35.0)
    T = np.eye(4)
    T[:3, :3] = R_mat
    T[:3, 3] = [10.0, -5.0, 7.0]
    mesh_rot = mesh.copy()
    mesh_rot.apply_transform(T)
    tori_rot = analytic_relief.detect_toroidal_fillets(mesh_rot)
    assert len(tori_rot) == 1
    tr = tori_rot[0]
    assert abs(tr["major_radius"] - 12.0) < 0.15
    assert abs(tr["minor_radius"] - 3.0) < 0.15
    expected_n = R_mat @ np.array([1.0, 0.0, 0.0])
    assert float(np.dot(tr["tangent_plane"]["normal"], expected_n)) > 0.98


def test_groove_edge_fillets_side_face_and_rotated(tmp_path):
    """Filleted grooves on +X side face (R=2.0, rf=0.60, count=4, pitch=8.0) and 3D-rotated."""
    from OCP.BRepFilletAPI import BRepFilletAPI_MakeFillet

    base = cq.Workplane("XY").box(18.0, 48.0, 24.0).val()
    solid = base
    R = 2.0
    rf_true = 0.60
    for y in (-12.0, -4.0, 4.0, 12.0):
        cyl = cq.Workplane("XY", origin=(9.0, y, -16.0)).circle(R).extrude(32.0).val()
        solid = solid.cut(cyl)

    # Fillet the 8 straight groove edges on the +X face
    g_edges = [
        e for e in solid.Edges()
        if e.BoundingBox().xmin > 8.9 and e.BoundingBox().xmax < 9.1
        and (e.BoundingBox().zmax - e.BoundingBox().zmin) > 20.0
        and abs(e.BoundingBox().ymin) < 20.0
    ]
    assert len(g_edges) == 8
    mk = BRepFilletAPI_MakeFillet(solid.wrapped)
    for e in g_edges:
        mk.Add(rf_true, e.wrapped)
    mk.Build()
    assert mk.IsDone()
    filleted = cq.Shape.cast(mk.Shape())

    mesh = _solid_to_mesh(filleted, tmp_path, "side_filleted_grooves.stl")
    pats = analytic_relief.detect_cylindrical_grooves(mesh)
    assert len(pats) >= 1
    pat = pats[0]
    assert pat["count"] == 4
    assert abs(pat["radius"] - R) < 0.08
    assert pat["edge_fillet_radius"] is not None
    assert abs(pat["edge_fillet_radius"] - rf_true) < 0.08

    # Analytic recovery produces pure PLANE + CYLINDER (0 BSPLINE) and matches volume
    rec, n_cut = analytic_relief.cut_cylindrical_grooves(base, pat, include_edge_fillets=True)
    assert n_cut == 4
    assert all(f.geomType() in ("PLANE", "CYLINDER") for f in rec.Faces())
    verr = abs(rec.Volume() - filleted.Volume()) / filleted.Volume()
    assert verr < 0.005

    # Arbitrarily 3D-rotated copy
    R_mat = _rot_matrix(rx_deg=25.0, ry_deg=-15.0, rz_deg=35.0)
    T = np.eye(4)
    T[:3, :3] = R_mat
    T[:3, 3] = [8.0, -4.0, 5.0]
    mesh_rot = mesh.copy()
    mesh_rot.apply_transform(T)
    pats_rot = analytic_relief.detect_cylindrical_grooves(mesh_rot)
    assert len(pats_rot) >= 1
    assert pats_rot[0]["count"] == 4
    assert pats_rot[0]["edge_fillet_radius"] is not None
    assert abs(pats_rot[0]["edge_fillet_radius"] - rf_true) < 0.08


def test_groove_edge_fillets_negative_sharp(tmp_path):
    """Negative case: sharp-edged grooves must report edge_fillet_radius is None."""
    solid = cq.Workplane("XY").box(24.0, 48.0, 16.0).val()
    for y in (-12.0, -4.0, 4.0, 12.0):
        cyl = cq.Workplane("YZ", origin=(-15.0, y, 8.0)).circle(2.0).extrude(30.0).val()
        solid = solid.cut(cyl)
    mesh = _solid_to_mesh(solid, tmp_path, "sharp_grooves.stl")
    pats = analytic_relief.detect_cylindrical_grooves(mesh)
    assert len(pats) >= 1
    assert pats[0]["count"] == 4
    assert pats[0]["edge_fillet_radius"] is None


def test_groove_edge_fillets_recessed_ridge_plane(tmp_path):
    """Filleted grooves sitting on a recessed offset ridge plane (no vertical step walls)."""
    base = cq.Workplane("XY").box(24.0, 56.0, 16.0).val()
    # Build a ground-truth solid with a 0.35 mm recessed ridge pad (z=7.65 vs top z=8.0)
    # and 4 filleted grooves (R=1.5, rf=0.45, pitch=7.0) whose fillets blend smoothly into z=7.65.
    R, rf, d_host, w_rec = 1.5, 0.45, 8.0, 7.65
    ys = [-10.5, -3.5, 3.5, 10.5]
    segs = []
    for i, yc in enumerate(ys):
        wc = w_rec - 0.1
        left = (analytic_relief._solve_fillet_to_line(yc, wc, R, rf, d_host, -1.0)
                if i == 0 else analytic_relief._solve_fillet_to_line(yc, wc, R, rf, w_rec, -1.0))
        right = (analytic_relief._solve_fillet_to_line(yc, wc, R, rf, d_host, +1.0)
                 if i == len(ys) - 1 else analytic_relief._solve_fillet_to_line(yc, wc, R, rf, w_rec, +1.0))
        segs.append((left[0], left[1], left[2], (yc, wc - R), right[2], right[1], right[0]))
    plane = cq.Plane(origin=cq.Vector(-14.0, 0.0, 0.0), xDir=cq.Vector(0, 1, 0), normal=cq.Vector(1, 0, 0))
    wp = cq.Workplane(plane).moveTo(segs[0][0][0], 10.0).lineTo(*segs[0][0])
    for i, (pr_L, pm_L, pt_L, pm_B, pt_R, pm_R, pr_R) in enumerate(segs):
        if i > 0:
            wp = wp.lineTo(*pr_L)
        wp = wp.threePointArc(pm_L, pt_L).threePointArc(pm_B, pt_R).threePointArc(pm_R, pr_R)
    tool = wp.lineTo(segs[-1][6][0], 10.0).close().extrude(28.0).val()
    truth = base.cut(tool)

    mesh = _solid_to_mesh(truth, tmp_path, "recessed_filleted_grooves.stl")
    pats = analytic_relief.detect_cylindrical_grooves(mesh)
    assert len(pats) >= 1
    pat = pats[0]
    assert pat["count"] == 4
    assert abs(pat["radius"] - R) < 0.08
    assert pat["edge_fillet_radius"] is not None
    assert abs(pat["edge_fillet_radius"] - rf) < 0.08
    rs = pat["ridge_surface"]
    assert rs["type"] == "plane"
    assert abs(rs["offset"] - w_rec) < 0.04
    assert rs["recess"] > 0.25

    rec, n_cut = analytic_relief.cut_cylindrical_grooves(base, pat, include_edge_fillets=True)
    assert n_cut == 4
    assert all(f.geomType() in ("PLANE", "CYLINDER") for f in rec.Faces())
    # Verify zero vertical step faces beside the grooves (z in [7.4, 8.05] with tiny y-span)
    v_steps = [
        f for f in rec.Faces()
        if f.geomType() == "PLANE"
        and f.BoundingBox().zmin > 7.4 and f.BoundingBox().zmax < 8.05
        and (f.BoundingBox().ymax - f.BoundingBox().ymin) < 0.05
    ]
    assert len(v_steps) == 0
    assert abs(rec.Volume() - truth.Volume()) / truth.Volume() < 0.003
