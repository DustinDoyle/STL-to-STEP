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
