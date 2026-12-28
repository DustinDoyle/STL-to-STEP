"""Tests for generalized 2D extruded profiles with arbitrary-span convex and
concave fillets, plus generalized build_fillet_tool() spans."""

import math
import os
import sys
from collections import Counter

import cadquery as cq
import pytest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

import assemble
import fidelity
import main as main_mod
VERY_EASY_STL = os.path.join(
    REPO, "fixtures", "stl", "Angle_Bracket_Fillet_Very_Easy.stl"
)


def _cylinder_radii(solid):
    from OCP.BRepAdaptor import BRepAdaptor_Surface

    radii = []
    for f in solid.Faces():
        if f.geomType() == "CYLINDER":
            surf = BRepAdaptor_Surface(f.wrapped)
            radii.append(round(surf.Cylinder().Radius(), 4))
    return sorted(radii)


@pytest.mark.parametrize("span_deg", [45.0, 90.0, 120.0, 135.0])
def test_build_fillet_tool_arbitrary_spans(span_deg):
    R = 10.0
    h = 25.0
    pt = {
        "axis": [0.0, 0.0, 1.0],
        "point": [0.0, 0.0, 0.0],
        "radius": R,
        "axial_span": [0.0, h],
        "angle_start_deg": 20.0,
        "angle_span_deg": span_deg,
    }
    solid = assemble.build_fillet_tool(pt)
    assert solid.isValid()
    assert len(solid.Solids()) == 1
    theta = math.radians(span_deg)
    expected_vol = (R * R * (math.tan(theta / 2.0) - theta / 2.0)) * h
    assert math.isclose(solid.Volume(), expected_vol, rel_tol=1e-4)
    gtypes = Counter(f.geomType() for f in solid.Faces())
    assert gtypes["CYLINDER"] == 1
    assert gtypes["PLANE"] == 4


def test_build_fillet_tool_snaps_near_90_and_rejects_out_of_range():
    R, h = 5.0, 10.0
    near_90 = {
        "axis": [0.0, 0.0, 1.0],
        "point": [0.0, 0.0, 0.0],
        "radius": R,
        "axial_span": [0.0, h],
        "angle_start_deg": 0.0,
        "angle_span_deg": 89.95,
    }
    solid = assemble.build_fillet_tool(near_90)
    expected_90 = (R * R * (1.0 - math.pi / 4.0)) * h
    assert math.isclose(solid.Volume(), expected_90, rel_tol=1e-5)

    for bad_span in (0.5, 175.0, 179.0):
        bad = dict(near_90, angle_span_deg=bad_span)
        with pytest.raises(ValueError):
            assemble.build_fillet_tool(bad)


def test_angle_bracket_fillet_very_easy_e2e(tmp_path):
    assert os.path.isfile(VERY_EASY_STL)
    out_step = str(tmp_path / "very_easy.step")
    rc = main_mod.run(VERY_EASY_STL, out_step)
    assert rc == main_mod.EXIT_OK
    assert os.path.isfile(out_step)

    solids = cq.importers.importStep(out_step).solids().vals()
    assert len(solids) == 1
    solid = solids[0]
    assert solid.isValid()
    assert math.isclose(solid.Volume(), 107897.01, rel_tol=1e-3)

    gtypes = Counter(f.geomType() for f in solid.Faces())
    assert gtypes == {"PLANE": 8, "CYLINDER": 2}
    assert _cylinder_radii(solid) == [5.0, 10.0]
    assert fidelity.check(VERY_EASY_STL, solids)


def test_synthetic_oblique_bracket_convex_and_concave_fillets(tmp_path):
    """Extruded 60-deg V-bracket with 120-deg outer convex (R=7) and inner
    concave (R=3) fillets reconstructs with exact analytic cylinders."""
    s3 = math.sqrt(3.0)
    # 60-deg V-bracket (10 mm wall thickness, 50 mm legs, 30 mm Z extrusion):
    # outer corner at (0, 0) -> 120-deg convex fillet (R=7)
    # inner corner at (10*sqrt(3), 10) -> 120-deg concave fillet (R=3)
    pts = [
        (0.0, 0.0),
        (50.0, 0.0),
        (50.0, 10.0),
        (10.0 * s3, 10.0),
        (25.0 + 5.0 * s3, 25.0 * s3 - 5.0),
        (25.0, 25.0 * s3),
    ]
    bracket = (
        cq.Workplane("XY")
        .polyline(pts)
        .close()
        .extrude(30.0)
        .edges(cq.selectors.NearestToPointSelector((0.0, 0.0, 15.0)))
        .fillet(7.0)
        .edges(cq.selectors.NearestToPointSelector((10.0 * s3, 10.0, 15.0)))
        .fillet(3.0)
    )

    stl_path = str(tmp_path / "oblique_bracket.stl")
    out_step = str(tmp_path / "oblique_bracket.step")
    cq.exporters.export(bracket, stl_path, tolerance=0.01, angularTolerance=0.05)

    rc = main_mod.run(stl_path, out_step)
    assert rc == main_mod.EXIT_OK
    solids = cq.importers.importStep(out_step).solids().vals()
    assert len(solids) == 1
    solid = solids[0]
    assert solid.isValid()
    assert math.isclose(solid.Volume(), bracket.val().Volume(), rel_tol=2e-3)

    gtypes = Counter(f.geomType() for f in solid.Faces())
    assert gtypes == {"PLANE": 8, "CYLINDER": 2}
    radii = _cylinder_radii(solid)
    assert math.isclose(radii[0], 3.0, abs_tol=0.02)
    assert math.isclose(radii[1], 7.0, abs_tol=0.02)
    assert fidelity.check(stl_path, solids)


@pytest.mark.parametrize("level", ["Easy", "Medium", "Hard"])
def test_angle_bracket_fillet_ribbed_extruded_base(tmp_path, level):
    """Protruding interior ribs on Easy/Medium/Hard do not prevent
    assemble_main() from recovering the exact 10-face analytic V-bracket base."""
    import cone_fit
    import hinge
    import planes
    import primitives
    import stl_io

    stl_path = os.path.join(
        REPO, "fixtures", "stl", f"Angle_Bracket_Fillet_{level}.stl"
    )
    assert os.path.isfile(stl_path)

    n_faces = stl_io.count_triangles(stl_path)
    min_fam = (
        main_mod.MIN_FAM_COARSE
        if n_faces < main_mod.COARSE_FACE_THRESHOLD
        else main_mod.MIN_FAM_DEFAULT
    )
    hj = str(tmp_path / "hinge.json")
    pj = str(tmp_path / "planes.json")
    hinge.main(stl_path, json_out=hj, min_fam=min_fam)
    planes.main(stl_path, json_out=pj)
    sphs, tors = primitives.detect_primitives(stl_path)
    cones = cone_fit.detect_cones(stl_path)
    route_jsons = [hj, pj]
    if sphs or tors:
        pr = str(tmp_path / "prims.json")
        primitives.write_primitives_json(pr, stl_path, sphs, tors)
        route_jsons.append(pr)
    if cones:
        cn = str(tmp_path / "cones.json")
        cone_fit.write_cones_json(cn, stl_path, cones)
        route_jsons.append(cn)

    out_step = str(tmp_path / f"{level.lower()}_asm.step")
    n_sol, ok = assemble.assemble_main(route_jsons, out_path=out_step, verbose=False)
    assert ok
    assert n_sol == 1
    assert os.path.isfile(out_step)

    solids = cq.importers.importStep(out_step).solids().vals()
    assert len(solids) == 1
    solid = solids[0]
    assert solid.isValid()
    assert math.isclose(solid.Volume(), 107897.01, rel_tol=1e-3)
    gtypes = Counter(f.geomType() for f in solid.Faces())
    assert gtypes == {"PLANE": 8, "CYLINDER": 2}
    assert _cylinder_radii(solid) == [5.0, 10.0]


def test_synthetic_ribbed_bracket_and_non_extruded_guards(tmp_path):
    """Interior rib on a matching-cap extruded bracket recovers the analytic
    extruded base, while stepped and outer-flanged parts remain unaffected."""
    import hinge
    import stl_io

    s3 = math.sqrt(3.0)
    pts = [
        (0.0, 0.0),
        (50.0, 0.0),
        (50.0, 10.0),
        (10.0 * s3, 10.0),
        (25.0 + 5.0 * s3, 25.0 * s3 - 5.0),
        (25.0, 25.0 * s3),
    ]
    bracket = (
        cq.Workplane("XY")
        .polyline(pts)
        .close()
        .extrude(30.0)
        .edges(cq.selectors.NearestToPointSelector((0.0, 0.0, 15.0)))
        .fillet(7.0)
        .edges(cq.selectors.NearestToPointSelector((10.0 * s3, 10.0, 15.0)))
        .fillet(3.0)
    )
    base_vol = bracket.val().Volume()
    # Add an interior stiffening rib strictly inside Z=(12, 18) and inside XY bbox
    rib = (
        cq.Workplane("XY")
        .workplane(offset=12.0)
        .polyline([(15.0, 9.0), (30.0, 9.0), (20.0, 24.0)])
        .close()
        .extrude(6.0)
    )
    ribbed = bracket.union(rib)

    stl_rib = str(tmp_path / "ribbed_bracket.stl")
    cq.exporters.export(ribbed, stl_rib, tolerance=0.01, angularTolerance=0.05)

    hj = str(tmp_path / "rib_hinge.json")
    hinge.main(stl_rib, json_out=hj, min_fam=main_mod.MIN_FAM_COARSE)
    out_step = str(tmp_path / "rib_asm.step")
    n_sol, ok = assemble.assemble_main([hj], out_path=out_step, verbose=False)
    assert ok and n_sol == 1
    solid = cq.importers.importStep(out_step).solids().vals()[0]
    assert solid.isValid()
    assert math.isclose(solid.Volume(), base_vol, rel_tol=2e-3)
    gtypes = Counter(f.geomType() for f in solid.Faces())
    assert gtypes == {"PLANE": 8, "CYLINDER": 2}
    radii = _cylinder_radii(solid)
    assert math.isclose(radii[0], 3.0, abs_tol=0.02)
    assert math.isclose(radii[1], 7.0, abs_tol=0.02)

    # Guard 1: Stepped L-bracket (caps at Z=0 and Z=20 do NOT match) must NOT
    # be hijacked by the protrusion-tolerant branch.
    stepped = (
        cq.Workplane("XY")
        .polyline([(0, 0), (40, 0), (40, 10), (10, 10), (10, 40), (0, 40)])
        .close()
        .extrude(10.0)
        .union(
            cq.Workplane("XY")
            .workplane(offset=10.0)
            .polyline([(5, 5), (25, 5), (25, 25), (5, 25)])
            .close()
            .extrude(10.0)
        )
    )
    stl_stepped = str(tmp_path / "stepped.stl")
    cq.exporters.export(stepped, stl_stepped, tolerance=0.01, angularTolerance=0.05)
    faces_s = stl_io.try_load_binary_mesh(stl_stepped)
    fids_s = list(range(len(faces_s)))
    bb_s = (0.0, 0.0, 0.0, 40.0, 40.0, 20.0)
    bbox_box_s = cq.Solid.makeBox(40.0, 40.0, 20.0, cq.Vector(0, 0, 0))
    _, axis_s, _ = assemble._outer_contour_base(bbox_box_s, faces_s, fids_s, bb_s)
    assert axis_s is None

    # Guard 2: Matching L-caps with an outer flange extending BEYOND the caps'
    # XY bounding box must NOT be hijacked either.
    flanged = (
        cq.Workplane("XY")
        .polyline([(0, 0), (30, 0), (30, 10), (10, 10), (10, 30), (0, 30)])
        .close()
        .extrude(30.0)
        .union(
            cq.Workplane("XY")
            .workplane(offset=12.0)
            .polyline([(-5, -5), (35, -5), (35, 10), (10, 10), (10, 35), (-5, 35)])
            .close()
            .extrude(6.0)
        )
    )
    stl_flange = str(tmp_path / "flanged.stl")
    cq.exporters.export(flanged, stl_flange, tolerance=0.01, angularTolerance=0.05)
    faces_f = stl_io.try_load_binary_mesh(stl_flange)
    fids_f = list(range(len(faces_f)))
    bb_f = (-5.0, -5.0, 0.0, 35.0, 35.0, 30.0)
    bbox_box_f = cq.Solid.makeBox(40.0, 40.0, 30.0, cq.Vector(-5, -5, 0))
    _, axis_f, _ = assemble._outer_contour_base(bbox_box_f, faces_f, fids_f, bb_f)
    assert axis_f is None
