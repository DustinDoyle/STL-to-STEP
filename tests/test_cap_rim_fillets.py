from OCP.BRepFilletAPI import BRepFilletAPI_MakeFillet
"""Regression and synthetic tests for general cap-rim fillet recovery."""

import math
import numpy as np
import pytest
import cadquery as cq
import trimesh
from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.GeomAbs import (
    GeomAbs_BSplineSurface,
    GeomAbs_BezierSurface,
    GeomAbs_Cylinder,
    GeomAbs_Torus,
)

import assemble
import fidelity
import tilted_features
from reconstruct import check_manifold


def _solid_to_mesh_arrays(solid, tol=0.05):
    vs, ts = solid.tessellate(tol, tol)
    V = np.array([[v.x, v.y, v.z] for v in vs], dtype=float)
    F = np.asarray(ts, dtype=np.int64)
    T = V[F]
    e1 = T[:, 1] - T[:, 0]
    e2 = T[:, 2] - T[:, 0]
    cr = np.cross(e1, e2)
    ln = np.linalg.norm(cr, axis=1, keepdims=True)
    N = cr / np.maximum(ln, 1e-12)
    bb = [float(V[:, 0].min()), float(V[:, 1].min()), float(V[:, 2].min()),
          float(V[:, 0].max()), float(V[:, 1].max()), float(V[:, 2].max())]
    return V, F, T, N, bb


def _stadium_plate(with_notch=False):
    # Rounded-outline plate (stadium 60x40, R=20 ends, height 20)
    wp = (
        cq.Workplane("XY")
        .moveTo(-20.0, -20.0)
        .lineTo(20.0, -20.0)
        .threePointArc((40.0, 0.0), (20.0, 20.0))
        .lineTo(-20.0, 20.0)
        .threePointArc((-40.0, 0.0), (-20.0, -20.0))
        .close()
        .extrude(20.0)
    )
    solid = wp.val()
    if with_notch:
        # Sharp rectangular notch interrupting the +Y straight edge
        notch = cq.Solid.makeBox(12.0, 10.0, 24.0, cq.Vector(-6.0, 14.0, -2.0))
        solid = solid.cut(notch)
    return solid


def _count_types(solid):
    cyl = tor = bsp = 0
    for f in solid.Faces():
        st = BRepAdaptor_Surface(f.wrapped).GetType()
        if st == GeomAbs_Cylinder:
            cyl += 1
        elif st == GeomAbs_Torus:
            tor += 1
        elif st in (GeomAbs_BSplineSurface, GeomAbs_BezierSurface):
            bsp += 1
    return cyl, tor, bsp


def test_cap_rim_recovers_interrupted_rounded_plate_fillet():
    """Rounded plate with a top-rim fillet interrupted by a sharp notch recovers
    analytic CYLINDER/TORUS blends along the filleted rim without filleting the
    unfilleted notch."""
    base = _stadium_plate(with_notch=True)
    # Build source mesh where only the non-notch top outer edges are filleted R=1.5
    top_edges_to_fillet = []
    for f in base.Faces():
        if f.geomType() == "PLANE" and abs(f.BoundingBox().zmin - 20.0) < 0.05:
            for e in f.outerWire().Edges():
                c = e.Center()
                # Leave the notch recess (|x| <= 6.1 and y < 19.9) sharp
                if abs(c.x) <= 6.1 and c.y < 19.9:
                    continue
                top_edges_to_fillet.append(e)
    from OCP.BRepFilletAPI import BRepFilletAPI_MakeFillet
    mk = BRepFilletAPI_MakeFillet(base.wrapped)
    for e in top_edges_to_fillet:
        mk.Add(1.5, e.wrapped)
    mk.Build()
    assert mk.IsDone()
    gt = cq.Shape(mk.Shape())
    V, F, T, N, bb = _solid_to_mesh_arrays(gt, tol=0.05)

    out, n_applied = tilted_features.recover_cap_rim_fillets(
        base, T, N, bb, contour_axis=2,
        check_manifold=check_manifold,
        solid_tessellates=assemble._solid_tessellates,
    )
    assert n_applied >= 1
    assert out.isValid() and len(out.Solids()) == 1
    assert check_manifold(out) == 0
    cyl, tor, bsp = _count_types(out)
    assert bsp == 0
    assert tor >= 2  # both R=20 curved ends recovered as analytic tori
    assert cyl >= 4  # original 2 end cylinders + recovered straight rim cylinders

    # Verify volume and surface deviation improved toward gt
    assert abs(out.Volume() - gt.Volume()) < abs(base.Volume() - gt.Volume())
    b_gt = fidelity._body(V, F)
    b_base = fidelity._solid_body(base)
    b_out = fidelity._solid_body(out)
    assert b_out["euler"] == b_base["euler"]
    d_base = fidelity._distances(b_base["v"][b_base["v"][:, 2] > 18.0], b_gt)
    d_out = fidelity._distances(b_out["v"][b_out["v"][:, 2] > 18.0], b_gt)
    assert float(np.median(d_out)) < 0.05
    assert float(np.median(d_out)) < 0.25 * float(np.median(d_base))


def test_cap_rim_negative_sharp_plate_gets_no_fillet():
    """A genuinely sharp top rim must receive zero cap-rim fillets."""
    base = _stadium_plate(with_notch=False)
    _, _, T, N, bb = _solid_to_mesh_arrays(base, tol=0.1)
    out, n_applied = tilted_features.recover_cap_rim_fillets(
        base, T, N, bb, contour_axis=2,
        check_manifold=check_manifold,
        solid_tessellates=assemble._solid_tessellates,
    )
    assert n_applied == 0
    assert abs(out.Volume() - base.Volume()) < 1e-6


def test_cap_rim_negative_chamfered_plate_gets_no_fillet():
    """A flat 45-degree top chamfer must be rejected by the roundness gate."""
    base = _stadium_plate(with_notch=False)
    chamf = cq.Workplane(obj=base).faces(">Z").edges().chamfer(1.5).val()
    _, _, T, N, bb = _solid_to_mesh_arrays(chamf, tol=0.1)
    out, n_applied = tilted_features.recover_cap_rim_fillets(
        base, T, N, bb, contour_axis=2,
        check_manifold=check_manifold,
        solid_tessellates=assemble._solid_tessellates,
    )
    assert n_applied == 0
    assert abs(out.Volume() - base.Volume()) < 1e-6


def test_chair_tray_top_rim_recovery(tmp_path):
    """Chair Tray top-surface rim fillets recover pure-analytic CYLINDER/TORUS
    blends across all 4 top loops with tight volume and rim deviation."""
    import subprocess, sys, os
    out_step = tmp_path / "chair_tray.step"
    env = dict(os.environ, PYTHONPATH=".")
    r = subprocess.run(
        [sys.executable, "main.py", "fixtures/stl/Chair Tray.stl", str(out_step)],
        capture_output=True, text=True, env=env,
    )
    assert r.returncode == 0, r.stdout + r.stderr
    solid = cq.importers.importStep(str(out_step)).solids().vals()[0]
    assert solid.isValid() and check_manifold(solid) == 0
    _, _, bsp = _count_types(solid)
    assert bsp == 0

    top_fillet_faces = [
        f for f in solid.Faces()
        if BRepAdaptor_Surface(f.wrapped).GetType() in (GeomAbs_Cylinder, GeomAbs_Torus)
        and f.BoundingBox().zmax > 49.5 and f.BoundingBox().zmin > 45.0
    ]
    assert len(top_fillet_faces) >= 25

    import trimesh
    mesh = trimesh.load("fixtures/stl/Chair Tray.stl", force="mesh")
    b_stl = fidelity._body(mesh.vertices, mesh.faces)
    b_out = fidelity._solid_body(solid)
    assert b_out["euler"] == -6
    vol_err = abs(b_out["volume"] - mesh.volume) / mesh.volume
    assert vol_err < 0.001  # < 0.10%
    sv_top = b_out["v"][b_out["v"][:, 2] > 47.0]
    d_top = fidelity._distances(sv_top, b_stl)
    assert float(np.median(d_top)) < 0.05


def test_cap_rim_uses_each_long_edges_own_radius():
    """One long R=0.5 edge among R=1.5 edges must not inherit the wire radius."""
    base = cq.Solid.makeBox(60.0, 40.0, 20.0)
    wp = cq.Workplane(obj=base)
    gt = (wp.edges("|X and >Z and <Y").fillet(1.5)
          .edges("|Y and >Z and <X").fillet(1.5)
          .edges("|X and >Z and >Y").fillet(0.5)).val()
    V, F, _, _, bb = _solid_to_mesh_arrays(gt, tol=0.05)
    # The pass samples triangle centers, so split the full-length strips
    V, F = trimesh.remesh.subdivide_to_size(V, F, max_edge=3.0)
    T = V[F]
    N = np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0])
    N /= np.maximum(np.linalg.norm(N, axis=1, keepdims=True), 1e-12)
    out, n_applied = tilted_features.recover_cap_rim_fillets(
        base, T, N, bb, contour_axis=2,
        check_manifold=check_manifold,
        solid_tessellates=assemble._solid_tessellates,
    )
    assert n_applied >= 2
    radii = {round(BRepAdaptor_Surface(f.wrapped).Cylinder().Radius(), 2): f.BoundingBox()
             for f in out.Faces() if f.geomType() == "CYLINDER"}
    assert len(radii) == 2
    assert min(radii) == pytest.approx(0.5, abs=0.05)
    assert max(radii) == pytest.approx(1.5, abs=0.06)
    assert radii[min(radii)].ymax == pytest.approx(40.0, abs=0.05)
    assert out.Volume() == pytest.approx(gt.Volume(), rel=4e-4)


def test_rim_source_fit_rejects_wrong_radius():
    """An oversized fillet moves the solid away from the mesh and is refused."""
    base = cq.Solid.makeBox(60.0, 40.0, 20.0)
    edge = cq.Workplane(obj=base).edges("|X and >Z and >Y")
    good, big = edge.fillet(0.5).val(), edge.fillet(1.5).val()
    _, _, T, _, _ = _solid_to_mesh_arrays(good, tol=0.05)
    pts = np.array([[x, 40.0, 20.0] for x in np.linspace(0.5, 59.5, 60)])
    assert tilted_features._rim_source_fit_ok(base, good, pts, T, 2.0)
    assert not tilted_features._rim_source_fit_ok(base, big, pts, T, 2.0)


def _make_synthetic_tilted_notch_plate(tilt_deg=25.0, r_cyl=8.0, r_fil=1.0,
                                       r_side_a=1.0, r_side_b=1.0, kink_deg=0.0):
    """Build a synthetic plate (80x50x15) with a tilted-cylinder U-notch on -X."""
    z_top = 15.0
    plate = cq.Solid.makeBox(80.0, 50.0, z_top)
    # Tilted cylinder centered at (30, 25, z_top) tilting outward (-X/+Z) under the top cap
    ang = math.radians(tilt_deg)
    ax_dir = (-math.sin(ang), 0.0, math.cos(ang))
    pl_cyl = cq.Plane(origin=(30.0, 25.0, z_top), normal=ax_dir)
    cyl = cq.Workplane(pl_cyl).circle(r_cyl).extrude(40.0, both=True).val()
    if abs(kink_deg) < 1e-6:
        slot = cq.Solid.makeBox(35.0, 2.0 * r_cyl, z_top + 4.0,
                                cq.Vector(-5.0, 25.0 - r_cyl, -2.0))
    else:
        dy = 30.0 * math.tan(math.radians(kink_deg))
        slot = (cq.Workplane("XY", origin=(0.0, 0.0, -2.0))
                .moveTo(-5.0, 25.0 - r_cyl)
                .lineTo(30.0, 25.0 - r_cyl)
                .lineTo(30.0, 25.0 + r_cyl)
                .lineTo(-5.0, 25.0 + r_cyl + dy)
                .close().extrude(z_top + 4.0).val())
    base = plate.cut(slot).cut(cyl)

    # Cut the two straight notch walls with exact analytic quarter-cylinder cutters
    n_cap = np.array([0.0, 0.0, 1.0])
    e_u = np.array([1.0, 0.0, 0.0])
    e_v = np.array([0.0, 1.0, 0.0])
    pre = base
    n_side_fil = 0
    for is_top_side, r_s in ((False, r_side_a), (True, r_side_b)):
        if r_s <= 0:
            continue
        p0 = np.array([0.0, 25.0 + (r_cyl + (30.0 * math.tan(math.radians(kink_deg)) if kink_deg else 0.0) if is_top_side else -r_cyl), z_top])
        p1 = np.array([30.0, 25.0 + (r_cyl if is_top_side else -r_cyl), z_top])
        dv = p1 - p0
        L = float(np.linalg.norm(dv))
        ax_e = dv / L
        # Outward normal of the notch wall points INTO the open slot (toward y=25)
        n_adj = np.array([-ax_e[1], ax_e[0], 0.0])
        if (n_adj[1] > 0) == is_top_side:
            n_adj = -n_adj
        tool = tilted_features._build_tilted_line_cutter(p0 - 0.5 * ax_e, ax_e, L + 0.5, n_cap, n_adj, r_s)
        assert tool is not None
        pre = pre.cut(tool)
        n_side_fil += 1
    assert n_side_fil == 2

    # Apply pure-analytic torus fillet at the curved nose for ground truth
    tor_cx = 30.0 + r_cyl * (1.0 / math.cos(ang) - 1.0) + 0.5 * r_fil
    tor_tool = tilted_features._build_torus_bridge_cutter(
        tor_cx, 25.0, z_top, r_cyl + r_fil, r_fil, -91.0, 182.0,
        True, tilt_deg + 2.0, e_u, e_v, n_cap,
    )
    gt_filleted = pre.cut(tor_tool)
    return base, pre, gt_filleted


def test_rim_bridge_synthetic_tilted_notch_bridges_and_off_disables(monkeypatch):
    """A synthetic tilted-cylinder notch bridges analytically in conservative mode and skips when off."""
    _, base, gt = _make_synthetic_tilted_notch_plate(tilt_deg=25.0, r_cyl=8.0, r_fil=1.0)
    V, F, _, _, bb = _solid_to_mesh_arrays(gt, tol=0.05)
    V, F = trimesh.remesh.subdivide_to_size(V, F, max_edge=2.5)
    T = V[F]
    N = np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0])
    N /= np.maximum(np.linalg.norm(N, axis=1, keepdims=True), 1e-12)

    # 1. CADREV_CAP_RIM_FILLETS=0 disables everything
    monkeypatch.setenv("CADREV_CAP_RIM_FILLETS", "0")
    out_dis, n_dis = tilted_features.recover_cap_rim_fillets(
        base, T, N, bb, contour_axis=2,
        check_manifold=check_manifold,
        solid_tessellates=assemble._solid_tessellates,
    )
    assert n_dis == 0
    assert out_dis.Volume() == pytest.approx(base.Volume(), rel=1e-9)

    # 2. CADREV_RIM_BRIDGE=off leaves the tilted ellipse unbridged (0 bridges, 0 tori)
    monkeypatch.setenv("CADREV_CAP_RIM_FILLETS", "1")
    monkeypatch.setenv("CADREV_RIM_BRIDGE", "off")
    out_off, n_off = tilted_features.recover_cap_rim_fillets(
        base, T, N, bb, contour_axis=2,
        check_manifold=check_manifold,
        solid_tessellates=assemble._solid_tessellates,
    )
    assert n_off == 0
    n_tor_off = sum(1 for f in out_off.Faces() if f.geomType() == "TORUS")
    assert n_tor_off == 0

    # 3. CADREV_RIM_BRIDGE=conservative bridges the ellipse with a pure-analytic torus
    monkeypatch.setenv("CADREV_RIM_BRIDGE", "conservative")
    out_br, n_br = tilted_features.recover_cap_rim_fillets(
        base, T, N, bb, contour_axis=2,
        check_manifold=check_manifold,
        solid_tessellates=assemble._solid_tessellates,
    )
    assert n_br == 1
    assert not tilted_features._has_bspline(out_br)
    n_tor_br = sum(1 for f in out_br.Faces() if f.geomType() == "TORUS")
    assert n_tor_br >= 1
    assert abs(out_br.Volume() - gt.Volume()) < abs(out_off.Volume() - gt.Volume())
    # Verify local out->in deviation at the curved ellipse gap strictly improves
    gap_pts = np.array([[30.0 + 8.8 * math.cos(a), 25.0 + 8.0 * math.sin(a), 15.0]
                        for a in np.linspace(-1.3, 1.3, 25)])
    dev_off = tilted_features._local_rim_deviation(out_off, gap_pts, T, 2.5)
    dev_br = tilted_features._local_rim_deviation(out_br, gap_pts, T, 2.5)
    assert dev_off is not None and dev_br is not None
    assert dev_br[0] < dev_off[0] * 0.25 and dev_br[1] < dev_off[1] * 0.5


def test_rim_bridge_refuses_radius_mismatch():
    """Neighbors with disagreeing radii (1.0 vs 2.5) must not be bridged."""
    _, pre_fil, gt = _make_synthetic_tilted_notch_plate(
        tilt_deg=25.0, r_cyl=8.0, r_fil=1.0, r_side_a=1.0, r_side_b=2.5,
    )
    V, F, _, _, bb = _solid_to_mesh_arrays(gt, tol=0.05)
    V, F = trimesh.remesh.subdivide_to_size(V, F, max_edge=2.5)
    T = V[F]
    N = np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0])
    N /= np.maximum(np.linalg.norm(N, axis=1, keepdims=True), 1e-12)
    base_euler = tilted_features._solid_euler(pre_fil)
    for mode in ("conservative", "aggressive"):
        out, n_br = tilted_features._bridge_cap_rim_gaps(
            pre_fil, T, N, bb, 2, [(15.0, 1.0)], base_euler,
            check_manifold, assemble._solid_tessellates, mode=mode,
        )
        assert n_br == 0
        assert out.Volume() == pytest.approx(pre_fil.Volume(), rel=1e-9)


def test_rim_bridge_refuses_tangent_mismatch():
    """Neighbors meeting the gap with a large tangent kink (40 deg) must be refused in conservative mode."""
    _, pre_fil, gt = _make_synthetic_tilted_notch_plate(
        tilt_deg=25.0, r_cyl=8.0, r_fil=1.0, r_side_a=1.0, r_side_b=1.0, kink_deg=40.0,
    )
    V, F, _, _, bb = _solid_to_mesh_arrays(gt, tol=0.05)
    V, F = trimesh.remesh.subdivide_to_size(V, F, max_edge=2.5)
    T = V[F]
    N = np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0])
    N /= np.maximum(np.linalg.norm(N, axis=1, keepdims=True), 1e-12)
    base_euler = tilted_features._solid_euler(pre_fil)
    out, n_br = tilted_features._bridge_cap_rim_gaps(
        pre_fil, T, N, bb, 2, [(15.0, 1.0)], base_euler,
        check_manifold, assemble._solid_tessellates, mode="conservative",
    )
    assert n_br == 0
    assert out.Volume() == pytest.approx(pre_fil.Volume(), rel=1e-9)


def test_concave_torus_bridge_clips_below_equator_against_vertical_walls():
    """Clipping a concave torus cutter below z_cap - r prevents disconnected sliver pockets on vertical walls."""
    # Channel of half-width 11 mm (y in [-11, 11]) with a tilted cylindrical end (R=12.05, tilt=35.8 deg)
    # whose straight walls already carry R=1 top fillets, matching a tilted-channel rim pre-bridge state.
    block = cq.Workplane("XY").box(50.0, 44.0, 20.0, centered=(False, True, False)).val()
    slot = (cq.Workplane("XY").workplane(offset=-1.0)
            .moveTo(20.0, -11.0).lineTo(52.0, -11.0).lineTo(52.0, 11.0).lineTo(20.0, 11.0)
            .close().extrude(22.0)).val()
    tilt = math.radians(35.8)
    c_pl = cq.Plane(origin=(24.7, 0.0, 20.0), normal=(math.sin(tilt), 0.0, math.cos(tilt)))
    band = cq.Workplane("XY").box(100.0, 22.0, 40.0, centered=(True, True, False)).val()
    cyl = cq.Workplane(c_pl).circle(12.05).extrude(30.0, both=True).val().intersect(band)
    part = block.cut(slot)
    slot_edges = [
        e for e in part.Edges()
        if abs(e.Center().z - 20.0) < 1e-3 and abs(abs(e.Center().y) - 11.0) < 1e-3
    ]
    assert len(slot_edges) == 2
    part = part.fillet(1.0, slot_edges).cut(cyl)

    e_u = np.array([1.0, 0.0, 0.0])
    e_v = np.array([0.0, 1.0, 0.0])
    n_cap = np.array([0.0, 0.0, 1.0])
    raw_tool = tilted_features._build_torus_bridge_cutter(
        20.0, 0.0, 20.0, 11.966, 1.0, 89.0, 182.0, True, 37.8, e_u, e_v, n_cap,
    )
    assert raw_tool is not None
    unclipped = part.cut(raw_tool)
    raw_slivers = [
        f for f in unclipped.Faces()
        if f.geomType() == "TORUS" and f.BoundingBox().zmax < 18.95
    ]
    assert len(raw_slivers) == 2

    wall_planes = [
        (np.array([35.0, 11.0, 19.0]), np.array([0.0, -1.0, 0.0])),
        (np.array([35.0, -11.0, 19.0]), np.array([0.0, 1.0, 0.0])),
    ]
    clipped_tool = tilted_features._clip_concave_torus_cutter_below_cz(
        raw_tool, 20.0, 1.0, n_cap, wall_planes,
    )
    cleaned = part.cut(clipped_tool)
    assert cleaned.isValid()
    assert not tilted_features._has_bspline(cleaned)
    clean_slivers = [
        f for f in cleaned.Faces()
        if f.geomType() == "TORUS" and f.BoundingBox().zmax < 18.95
    ]
    assert len(clean_slivers) == 0


# ---------------------------------------------------------------------------
# Face-level fillet pass (CADREV_FACE_FILLETS)
# ---------------------------------------------------------------------------

def _box_plate(hole=False):
    s = cq.Workplane("XY").box(60.0, 40.0, 12.0, centered=(True, True, False)).val()
    if hole:
        s = s.cut(cq.Solid.makeCylinder(8.0, 20.0, cq.Vector(0, 0, -4)))
    return s


def _top_edges(solid, pred=lambda c: True):
    out = []
    for f in solid.Faces():
        if f.geomType() == "PLANE" and abs(f.BoundingBox().zmin - 12.0) < 0.05 and f.normalAt().z > 0.9:
            for e in f.Edges():
                if pred(e.Center()):
                    out.append(e)
    return out


def _fillet(solid, edges, r):
    mk = BRepFilletAPI_MakeFillet(solid.wrapped)
    for e in edges:
        mk.Add(r, e.wrapped)
    mk.Build()
    assert mk.IsDone()
    return cq.Shape(mk.Shape())


def _run_rim(base, gt, monkeypatch, face_mode=None):
    if face_mode is None:
        monkeypatch.delenv("CADREV_FACE_FILLETS", raising=False)
    else:
        monkeypatch.setenv("CADREV_FACE_FILLETS", face_mode)
    V, F, T, N, bb = _solid_to_mesh_arrays(gt, tol=0.03)
    return tilted_features.recover_cap_rim_fillets(
        base, T, N, bb, contour_axis=2,
        check_manifold=check_manifold,
        solid_tessellates=assemble._solid_tessellates,
    )


def _top_face(solid):
    return [f for f in solid.Faces()
            if f.geomType() == "PLANE" and abs(f.BoundingBox().zmin - 12.0) < 0.05 and f.normalAt().z > 0.9][0]


def _top_loops(base, gt):
    _, _, T, N, _ = _solid_to_mesh_arrays(gt, tol=0.03)
    return tilted_features._evaluate_face_loops(
        _top_face(base), T, N, 3.6, tilted_features._FACE_FILLET_MODES["conservative"])


def _loop_by_len(loops, outer=True):
    return sorted(loops, key=lambda lp: lp["info"]["total"])[-1 if outer else 0]


def test_face_level_all_round_top_passes(monkeypatch, capsys):
    """Plate with every top boundary edge (outer + hole) filleted at one radius:
    every loop of the top face passes the per-loop test, including the straight
    outer edges (which the mesh spans with full-length triangles)."""
    base = _box_plate(hole=True)
    gt = _fillet(base, _top_edges(base), 1.5)
    loops = _top_loops(base, gt)
    assert len(loops) == 2
    for lp in loops:
        assert lp["ok"], lp["info"]
        assert abs(lp["r"] - 1.5) <= 0.1
        assert lp["info"]["round_frac"] >= 0.99
    out, n = _run_rim(base, gt, monkeypatch)
    txt = capsys.readouterr().out
    assert txt.count("PASS r=") >= 2
    assert out.isValid() and check_manifold(out) == 0
    assert _count_types(out)[2] == 0
    assert abs(out.Volume() - gt.Volume()) < 0.01 * gt.Volume()


def test_face_level_mixed_sharp_and_round_falls_back(monkeypatch, capsys):
    """Top loop with one filleted and three sharp edges: the loop fails on
    round coverage (the rounded edge itself is detected)."""
    base = _box_plate()
    gt = _fillet(base, _top_edges(base, lambda c: c.y > 0.0), 1.5)
    loops = _top_loops(base, gt)
    assert len(loops) == 1
    lp = loops[0]
    assert not lp["ok"], lp["info"]
    assert "round coverage" in lp["info"]["reason"]
    assert 0.2 < lp["info"]["round_frac"] < 0.9  # sharp edges dominate the loop
    out, n = _run_rim(base, gt, monkeypatch)
    txt = capsys.readouterr().out
    assert "PASS r=" not in txt
    sharp = [f for f in out.Faces() if f.geomType() == "PLANE" and abs(f.BoundingBox().ymin + 20.0) < 1e-3
             and abs(f.BoundingBox().ymax + 20.0) < 1e-3]
    assert sharp and max(f.BoundingBox().zmax for f in sharp) > 11.9


def test_face_level_mixed_radii_falls_back(monkeypatch, capsys):
    """One loop with R=1 on two edges and R=3 on the other two: mixed radii."""
    base = _box_plate()
    small = _top_edges(base, lambda c: abs(c.y) > 15.0)
    big = _top_edges(base, lambda c: abs(c.y) <= 15.0)
    assert len(small) == 2 and len(big) == 2
    mk = BRepFilletAPI_MakeFillet(base.wrapped)
    for e in small:
        mk.Add(1.0, e.wrapped)
    for e in big:
        mk.Add(3.0, e.wrapped)
    mk.Build()
    assert mk.IsDone()
    gt = cq.Shape(mk.Shape())
    loops = _top_loops(base, gt)
    lp = loops[0]
    assert not lp["ok"], lp["info"]
    assert "mixed radii" in lp["info"]["reason"], lp["info"]
    assert lp["info"]["round_frac"] >= 0.9
    out, n = _run_rim(base, gt, monkeypatch)
    assert "PASS r=" not in capsys.readouterr().out


def test_face_level_mixed_radii_per_loop_passes():
    """Outer loop R=1, hole loop R=2: each loop is consistent, so both pass."""
    base = _box_plate(hole=True)
    outer = _top_edges(base, lambda c: abs(c.x) > 20.0 or abs(c.y) > 15.0)
    inner = _top_edges(base, lambda c: not (abs(c.x) > 20.0 or abs(c.y) > 15.0))
    gt = _fillet(_fillet(base, outer, 1.0), inner, 2.0)
    loops = _top_loops(base, gt)
    lo = _loop_by_len(loops, outer=True)
    li = _loop_by_len(loops, outer=False)
    assert lo["ok"], lo["info"]
    assert li["ok"], li["info"]
    assert abs(lo["r"] - 1.0) <= 0.1
    assert abs(li["r"] - 2.0) <= 0.15


def test_face_level_off_disables(monkeypatch, capsys):
    base = _box_plate(hole=True)
    gt = _fillet(base, _top_edges(base), 1.5)
    out, n = _run_rim(base, gt, monkeypatch, face_mode="off")
    assert "face-fillets" not in capsys.readouterr().out


def test_near_tangent_cut_and_verify_no_intersect_guard(monkeypatch):
    """Cut-and-verify must apply a legitimate quarter-cylinder fillet cut even
    when OCC's Common/intersect returns an empty shape on near-coplanar faces."""
    base = _box_plate()
    gt = _fillet(base, _top_edges(base), 1.5)
    # Force Shape.intersect to return an empty compound, simulating OCC's
    # near-tangent empty-Common failure (bf4f4da regression on 4_Squares).
    monkeypatch.setattr(
        cq.Shape, "intersect",
        lambda self, other, *a, **kw: cq.Compound.makeCompound([]),
    )
    out, n = _run_rim(base, gt, monkeypatch)
    assert out.isValid() and check_manifold(out) == 0
    assert _count_types(out)[2] == 0
    assert abs(out.Volume() - gt.Volume()) < 0.01 * gt.Volume()


def test_roundtrip_step_solid_tightens_loose_edge_tolerance():
    """_roundtrip_step_solid rebuilds pcurves and tightens loose edge tolerances
    while preserving validity, manifoldness, Euler characteristic and faces."""
    from OCP.ShapeFix import ShapeFix_ShapeTolerance
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Copy

    base = _box_plate(hole=True)
    solid = _fillet(base, _top_edges(base), 1.5)
    cp = BRepBuilderAPI_Copy(solid.wrapped, True).Shape()
    ShapeFix_ShapeTolerance().SetTolerance(cp, 0.20)
    loose = cq.Shape(cp)
    assert tilted_features._max_edge_tolerance(loose) >= 0.19

    rt = tilted_features._roundtrip_step_solid(
        loose, check_manifold, assemble._solid_tessellates
    )
    assert rt is not None
    assert rt.isValid() and check_manifold(rt) == 0
    assert len(rt.Faces()) == len(loose.Faces())
    assert tilted_features._solid_euler(rt) == tilted_features._solid_euler(loose)
    assert tilted_features._max_edge_tolerance(rt) < 0.05


def test_loop_level_closes_remaining_sharp_step_without_intersect(monkeypatch):
    """When one straight edge of an otherwise-filleted loop remains sharp, the
    per-loop pass closes it via cut-and-verify without relying on intersect."""
    base = _box_plate()
    top_e = _top_edges(base)
    gt = _fillet(base, top_e, 1.0)
    # Leave one straight top edge sharp in the per-edge starting solid
    three = [e for e in top_e if e.Center().y > -19.0]
    assert len(three) == 3
    per_edge = _fillet(base, three, 1.0)

    _V, _F, T, N, bbox = _solid_to_mesh_arrays(gt, tol=0.05)
    monkeypatch.setattr(
        cq.Shape, "intersect",
        lambda self, other, *a, **kw: cq.Compound.makeCompound([]),
    )
    cand, n_ok, logs, _used_rt = tilted_features._apply_loop_level_fillets(
        base, per_edge, T, N, bbox, 2, check_manifold, assemble._solid_tessellates,
        "conservative",
    )
    assert n_ok >= 1, logs
    assert cand.isValid() and check_manifold(cand) == 0
    assert _count_types(cand)[2] == 0
    assert cand.Volume() < per_edge.Volume() - 1.0
