"""Regression tests for semicircular profile arcs and inset stadium caps."""

import math
import os
import sys
from collections import Counter

import cadquery as cq
import numpy as np
import pytest
from OCP.BRepAdaptor import BRepAdaptor_Surface

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

import assemble
import fidelity
import main as main_mod
import stl_io
from hinge import perp_basis
from reconstruct import check_manifold


def _stadium(channel=False):
    wp = cq.Workplane("XY").slot2D(100.0, 40.0).extrude(30.0)
    if channel:
        cut = cq.Solid.makeBox(12.0, 12.0, 32.0, cq.Vector(-6.0, -25.0, -1.0))
        wp = wp.cut(cut)
    wp = wp.faces(">Z").edges().fillet(1.0)
    wp = wp.faces("<Z").edges().chamfer(0.6)
    return wp.val()


def _export(solid, path):
    cq.exporters.export(solid, path, tolerance=0.02, angularTolerance=0.15)


def _base_from_mesh(solid, tmp_path):
    path = str(tmp_path / "stadium.stl")
    _export(solid, path)
    faces = stl_io.try_load_binary_mesh(path)
    fids = list(range(len(faces)))
    T, N = assemble._component_triangles(faces, fids)
    V = T.reshape(-1, 3)
    lo, hi = V.min(axis=0), V.max(axis=0)
    bb = tuple(float(x) for x in list(lo) + list(hi))
    box = cq.Solid.makeBox(
        float(hi[0] - lo[0]), float(hi[1] - lo[1]), float(hi[2] - lo[2]),
        cq.Vector(*[float(x) for x in lo]))

    patches = []
    C = T.mean(axis=1)
    e1, e2 = perp_basis(np.array([0.0, 0.0, 1.0]))
    for sign in (1.0, -1.0):
        center = np.array([sign * 30.0, 0.0, 0.0])
        rel = C - center
        radius = np.linalg.norm(rel[:, :2], axis=1)
        mask = ((sign * rel[:, 0] > 0.0)
                & (np.abs(radius - 20.0) < 0.2)
                & (np.abs(N[:, 2]) < 1e-3))
        start = np.array([0.0, -sign, 0.0])
        angle = math.degrees(math.atan2(float(start @ e2), float(start @ e1)))
        patches.append({
            "type": "cylinder",
            "axis": [0.0, 0.0, 1.0],
            "point": center.tolist(),
            "radius": 20.0,
            "axial_span": [0.6, 29.0],
            "angle_start_deg": angle,
            "angle_span_deg": 180.0,
            "full_circle": False,
            "face_ids": np.flatnonzero(mask).tolist(),
        })
        assert np.count_nonzero(mask) > 0
    return path, faces, fids, bb, box, patches


@pytest.mark.parametrize("channel", [False, True])
def test_mid_section_recovers_stadium_with_inset_caps(tmp_path, channel):
    solid = _stadium(channel=channel)
    path, faces, fids, bb, box, patches = _base_from_mesh(solid, tmp_path)

    old = assemble._outer_contour_base(
        box, faces, fids, bb, patches, [], mid_section_fallback=False)
    assert old[1] is None

    base, axis, baked = assemble._outer_contour_base(
        box, faces, fids, bb, patches, [])
    assert axis == 2
    assert base.isValid() and len(base.Solids()) == 1
    assert check_manifold(base) == 0

    cylinders = [f for f in base.Faces() if f.geomType() == "CYLINDER"]
    assert len(cylinders) == 2
    for f in cylinders:
        surf = BRepAdaptor_Surface(f.wrapped)
        assert surf.Cylinder().Radius() == pytest.approx(20.0, abs=0.02)
        assert abs(surf.LastUParameter() - surf.FirstUParameter()) == pytest.approx(
            math.pi, abs=0.01)
    assert baked == {id(p) for p in patches}

    expected = (60.0 * 40.0 + math.pi * 20.0 ** 2) * 30.0
    if channel:
        expected -= 12.0 * 7.0 * 30.0
        assert not base.isInside(cq.Vector(0.0, -17.0, 15.0))
    assert base.Volume() == pytest.approx(expected, rel=2e-3)
    assert base.BoundingBox().zmin == pytest.approx(bb[2], abs=1e-4)
    assert base.BoundingBox().zmax == pytest.approx(bb[5], abs=1e-4)

    result, report = assemble.assemble_component(
        patches, faces, bb, comp_fids=fids)
    assert result is not None and result.isValid()
    assert report["base"] == "outer contour"
    assert report["contour_baked_fillets"] == 2
    assert "skipped_profile_arcs" not in report
    assert report.get("cap_rim_fillets", 0) >= 1
    assert result.Volume() == pytest.approx(solid.Volume(), rel=1e-3)


@pytest.mark.parametrize("span", [0.5, 175.0, 180.0, 220.0])
def test_assembly_skips_unsupported_fillet_spans(tmp_path, span):
    solid = _stadium()
    path, faces, fids, bb, box, patches = _base_from_mesh(solid, tmp_path)
    for p in patches:
        p["angle_span_deg"] = span
    result, report = assemble.assemble_component(
        patches, faces, bb, comp_fids=fids)
    assert result is not None
    assert result.isValid() and len(result.Solids()) == 1
    assert check_manifold(result) == 0


def test_simple_inset_stadium_e2e(tmp_path):
    solid = _stadium()
    path = str(tmp_path / "simple_stadium.stl")
    out = str(tmp_path / "simple_stadium.step")
    _export(solid, path)
    rc = main_mod.run(path, out)
    assert rc == main_mod.EXIT_OK
    solids = cq.importers.importStep(out).solids().vals()
    assert len(solids) == 1
    result = solids[0]
    assert result.isValid() and check_manifold(result) == 0
    radii = [
        BRepAdaptor_Surface(f.wrapped).Cylinder().Radius()
        for f in result.Faces() if f.geomType() == "CYLINDER"
    ]
    assert sum(abs(r - 20.0) < 0.02 for r in radii) == 2
    assert Counter(f.geomType() for f in result.Faces()).get("BSPLINE", 0) == 0
    assert fidelity.check(path, solids)
def test_filleted_tapered_cone_recess_recovered(tmp_path):
    """A 2-ring frustum cone recess bounded by tangent rim and floor fillets
    must be detected by cone_fit and extended across both fillets when cut."""
    import cone_fit

    block = cq.Workplane("XY").box(60.0, 60.0, 30.0, centered=(True, True, False))
    cone = cq.Solid.makeCone(
        15.0, 15.0 + 0.1 * 27.0, 27.0,
        cq.Vector(0.0, 0.0, 4.0), cq.Vector(0.0, 0.0, 1.0))
    solid = block.cut(cone)
    # Fillet the top rim (z=30) and bottom floor edge (z=4) of the cone recess
    solid = solid.edges(cq.selectors.BoxSelector(
        (-25.0, -25.0, 3.5), (25.0, 25.0, 4.5))).fillet(1.0)
    solid = solid.edges(cq.selectors.BoxSelector(
        (-25.0, -25.0, 29.5), (25.0, 25.0, 30.5))).fillet(1.0)
    val = solid.val()

    path = str(tmp_path / "filleted_cone_recess.stl")
    _export(val, path)

    cones = cone_fit.detect_cones(path)
    assert len(cones) == 1
    c = cones[0]
    assert c["semi_angle_deg"] == pytest.approx(math.degrees(math.atan(0.1)), abs=0.2)

    faces = stl_io.try_load_binary_mesh(path)
    fids = list(range(len(faces)))
    T, N = assemble._component_triangles(faces, fids)
    V = T.reshape(-1, 3)
    lo, hi = V.min(axis=0), V.max(axis=0)
    bb = tuple(float(x) for x in list(lo) + list(hi))

    assert assemble.classify_cone(c, faces) == "concave"
    tool = assemble.build_cone_cut_tool(c, bb, T=T, N=N)
    tbb = tool.BoundingBox()
    assert tbb.zmin == pytest.approx(4.0, abs=0.05)
    assert tbb.zmax > 30.0

    base = cq.Solid.makeBox(60.0, 60.0, 30.0, cq.Vector(-30.0, -30.0, 0.0))
    result = base.cut(tool, tol=assemble.FUZZ_TOL)
    assert result.isValid() and len(result.Solids()) == 1
    assert check_manifold(result) == 0
    ftypes = Counter(f.geomType() for f in result.Faces())
    assert ftypes.get("CONE", 0) == 1
    assert ftypes.get("BSPLINE", 0) == 0
    assert fidelity.check(path, [result])


def test_filleted_blind_pocket_with_drain_hole_recovered(tmp_path):
    """A vertical blind pocket with rim/floor fillets and a floor drain hole
    must be recovered from agreeing mid-height sections with analytic arcs."""
    import hinge

    block = cq.Workplane("XY").box(70.0, 40.0, 30.0, centered=(True, True, False))
    pocket = (cq.Workplane("XY").workplane(offset=5.0)
              .slot2D(40.0, 16.0).extrude(26.0))
    solid = block.cut(pocket)
    # Fillet pocket floor (z=5) and pocket top rim (z=30)
    solid = solid.edges(cq.selectors.BoxSelector(
        (-25.0, -12.0, 4.5), (25.0, 12.0, 5.5))).fillet(1.0)
    solid = solid.edges(cq.selectors.BoxSelector(
        (-25.0, -12.0, 29.5), (25.0, 12.0, 30.5))).fillet(1.0)
    # Punch a drain hole through the pocket floor
    drain = cq.Solid.makeCylinder(
        2.5, 10.0, cq.Vector(0.0, 0.0, -1.0), cq.Vector(0.0, 0.0, 1.0))
    val = solid.cut(drain).val()

    path = str(tmp_path / "filleted_pocket.stl")
    _export(val, path)
    cyl_json = str(tmp_path / "cyl.json")
    hinge.main(path, json_out=cyl_json, min_fam=20)
    import json
    pts = json.load(open(cyl_json))["patches"]

    faces = stl_io.try_load_binary_mesh(path)
    fids = list(range(len(faces)))
    T, N = assemble._component_triangles(faces, fids)
    V = T.reshape(-1, 3)
    lo, hi = V.min(axis=0), V.max(axis=0)
    bb = tuple(float(x) for x in list(lo) + list(hi))

    result, report = assemble.assemble_component(pts, faces, bb, comp_fids=fids)
    assert result is not None and result.isValid()
    assert check_manifold(result) == 0
    assert report.get("blind_pockets", 0) == 1
    ftypes = Counter(f.geomType() for f in result.Faces())
    assert ftypes.get("BSPLINE", 0) == 0
    # Two R=8 pocket end cylinders + one R=2.5 drain hole cylinder
    radii = [
        BRepAdaptor_Surface(f.wrapped).Cylinder().Radius()
        for f in result.Faces() if f.geomType() == "CYLINDER"
    ]
    assert sum(abs(r - 8.0) < 0.05 for r in radii) >= 2
    assert sum(abs(r - 2.5) < 0.05 for r in radii) >= 1
    assert fidelity.check(path, [result])


def test_tilted_channel_and_chamfer_recovery(tmp_path):
    """tilted_features must recover a tilted cylindrical bay end-wall and a
    45-deg front-lip chamfer on an extruded outer-contour solid with 0 BSplines."""
    import tilted_features

    # Build a synthetic block (100 x 60 x 40) with a -Y open channel (Y in [-30, -6]):
    # - Inner bay Y in [-24, -6] has a tilted R=9 cylindrical left end-wall (tilt ~30 deg)
    # - Front mouth Y in [-30, -24] has a vertical jaw at X=0 with a 45-deg bottom chamfer
    block = cq.Solid.makeBox(100.0, 60.0, 40.0, cq.Vector(-50.0, -30.0, 0.0))
    tilt_deg = 30.0
    ax = np.array([math.sin(math.radians(tilt_deg)), 0.0, math.cos(math.radians(tilt_deg))])
    p_mid = np.array([-15.0, -15.0, 20.0])
    cyl = cq.Solid.makeCylinder(
        9.5, 120.0, cq.Vector(*(p_mid - ax * 60.0)), cq.Vector(*ax)
    )
    slab = cq.Solid.makeBox(120.0, 18.0, 50.0, cq.Vector(-60.0, -24.0, -5.0))
    cyl_c = cyl.intersect(slab)
    slope = ax[0] / ax[2]
    x_lo = p_mid[0] + (-5.0 - p_mid[2]) * slope
    x_hi = p_mid[0] + (45.0 - p_mid[2]) * slope
    hs = tilted_features._make_extruded_poly_3d(
        [(x_lo, -5.0), (25.0, -5.0), (25.0, 45.0), (x_hi, 45.0)],
        0, 2, 1, -24.0, -6.0,
    )
    mouth = cq.Solid.makeBox(20.0, 10.0, 50.0, cq.Vector(0.0, -32.0, -5.0))
    chamfer_wedge = tilted_features._make_extruded_poly_3d(
        [(-10.0, -1.0), (2.0, -1.0), (2.0, 10.0), (0.0, 10.0)],
        0, 2, 1, -31.0, -23.5,
    )
    target = block.cut(cyl_c).cut(hs).cut(mouth).cut(chamfer_wedge)

    # Naive vertical mid-height approximation (misses tilt and chamfer)
    mid_slot = cq.Solid.makeBox(49.5, 18.0, 50.0, cq.Vector(-24.5, -24.0, -5.0))
    naive = block.cut(mid_slot).cut(mouth)

    path = str(tmp_path / "tilted_bay.stl")
    _export(target, path)
    faces = stl_io.try_load_binary_mesh(path)
    T, N = assemble._component_triangles(faces, list(range(len(faces))))
    V = T.reshape(-1, 3)
    bb = tuple(float(x) for x in list(V.min(axis=0)) + list(V.max(axis=0)))

    rec, n_tc = tilted_features.recover_tilted_channel_walls(
        naive, T, N, bb, 2, check_manifold, assemble._solid_tessellates
    )
    assert n_tc == 1
    rec, n_sc = tilted_features.recover_slanted_bay_chamfers(
        rec, T, N, bb, 2, check_manifold, assemble._solid_tessellates
    )
    assert n_sc == 1
    assert rec.isValid() and check_manifold(rec) == 0
    ftypes = Counter(f.geomType() for f in rec.Faces())
    assert ftypes.get("BSPLINE", 0) == 0
    assert ftypes.get("CYLINDER", 0) >= 1
    assert fidelity.check(path, [rec])


def test_chair_tray_pockets_and_cup_holder_regression(tmp_path):
    """Chair Tray must pass end-to-end fidelity (EXIT_OK) with pure-analytic
    recovery of the tilted -Y clamp channel, front-lip 45-deg chamfers,
    pocket-floor R=2 fillets, blind pockets, tapered cup holder, and genus-4
    drain holes (0 BSplines)."""
    stl = os.path.join(REPO, "fixtures", "stl", "Chair Tray.stl")
    if not os.path.isfile(stl):
        pytest.skip("Chair Tray.stl fixture not present")
    out = str(tmp_path / "chair_tray.step")
    rc = main_mod.run(stl, out)
    assert rc == main_mod.EXIT_OK
    solids = cq.importers.importStep(out).solids().vals()
    assert len(solids) == 1
    s = solids[0]
    assert s.isValid() and check_manifold(s) == 0
    ftypes = Counter(f.geomType() for f in s.Faces())
    assert ftypes.get("BSPLINE", 0) == 0
    assert ftypes.get("CONE", 0) >= 5  # 4 drain chamfers + tapered cup holder
    assert ftypes.get("TORUS", 0) >= 10  # 4 drain tori + pocket-floor fillet tori
    assert ftypes.get("CYLINDER", 0) >= 30  # tilted clamp cylinders + pocket fillets
    in_body = fidelity._load_input(stl)[0]
    out_body = fidelity._solid_body(s)
    vol_err = abs(out_body["volume"] - in_body["volume"]) / in_body["volume"]
    assert vol_err < 0.002
    assert out_body["euler"] == in_body["euler"] == -6
    p_in = fidelity._sample(in_body)
    p_out = fidelity._sample(out_body)
    max_dev = max(
        float(fidelity._distances(p_in, out_body).max()),
        float(fidelity._distances(p_out, in_body).max()),
    )
    assert max_dev < 1.5
