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
