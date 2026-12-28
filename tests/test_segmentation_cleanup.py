"""Regression tests for upstream segmentation cleanup:
1. Conical chamfer detection in cone_fit.py + false-sphere rejection in primitives.py.
2. R=2 rib fillet recovery and spurious R=9.72 cylinder rejection in hinge.py.
"""
import contextlib
import io
import json
import os
import sys

import numpy as np
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import cone_fit
import hinge
import primitives
STL_DIR = os.path.join(ROOT, "fixtures", "stl")
REV_DIR = os.path.join(ROOT, "fixtures", "synthetic_revolved")


@pytest.mark.parametrize("name", ["Easy", "Medium", "Hard"])
def test_angle_bracket_chamfer_cone_and_no_false_sphere(name):
    path = os.path.join(STL_DIR, f"Angle_Bracket_Fillet_{name}.stl")
    cones = cone_fit.detect_cones(path)
    assert len(cones) == 1, f"expected 1 chamfer cone on {name}, got {len(cones)}"
    c = cones[0]
    assert c["n_faces"] == 43
    assert abs(c["semi_angle_deg"] - 45.0) < 0.1
    radii = sorted([c["radius_start"], c["radius_end"]])
    assert abs(radii[0] - 3.0) < 1e-3
    assert abs(radii[1] - 5.0) < 1e-3
    assert abs(c["angle_span_deg"] - 135.0) < 0.5
    assert not c["full_circle"]

    spheres, _tori = primitives.detect_primitives(path)
    assert len(spheres) == 0, f"expected 0 false spheres on {name}, got {spheres}"


def test_angle_bracket_very_easy_no_cone_no_sphere():
    path = os.path.join(STL_DIR, "Angle_Bracket_Fillet_Very_Easy.stl")
    assert cone_fit.detect_cones(path) == []
    spheres, _tori = primitives.detect_primitives(path)
    assert spheres == []


@pytest.mark.parametrize("rel_path", [
    os.path.join("stl", "filleted_box_all__medium.stl"),
    os.path.join("stl", "football_b10_a30__medium.stl"),
    os.path.join("stl", "pill_R5_L20__medium.stl"),
    os.path.join("synthetic_revolved", "hollow_sphere__medium.stl"),
])
def test_cone_fit_rejects_torus_and_sphere_latitude_ribbons(rel_path):
    path = os.path.join(ROOT, "fixtures", rel_path)
    if not os.path.exists(path):
        pytest.skip(f"missing fixture {rel_path}")
    assert cone_fit.detect_cones(path) == []


def test_angle_bracket_hard_hinge_fillets_and_no_spurious_cylinder(tmp_path):
    path = os.path.join(STL_DIR, "Angle_Bracket_Fillet_Hard.stl")
    out_json = str(tmp_path / "hard_hinge.json")
    with contextlib.redirect_stdout(io.StringIO()):
        hinge.main(path, json_out=out_json, min_fam=50)
    with open(out_json) as fh:
        patches = json.load(fh)["patches"]

    # No spurious R=9.72 concave cylinder.
    assert not any(9.0 < p["radius"] < 9.95 for p in patches)

    # 2 main bracket cylinders (R=10, R=5) + 10 R=2 rib fillets.
    assert len(patches) == 12
    r2 = [p for p in patches if abs(p["radius"] - 2.0) < 1e-3]
    assert len(r2) == 10

    # 4 vertical 67.5-deg concave fillets along Z.
    vert = [p for p in r2 if abs(p["axis"][2]) > 0.99]
    assert len(vert) == 4
    assert all(abs(p["angle_span_deg"] - 67.5) < 0.5 for p in vert)

    # 6 horizontal 90-deg convex fillets (4 wall + 2 front).
    horiz = [p for p in r2 if abs(p["axis"][2]) < 0.01]
    assert len(horiz) == 6
    assert all(abs(p["angle_span_deg"] - 90.0) < 0.5 for p in horiz)
    front = [p for p in horiz if p["n_faces"] == 50]
    assert len(front) == 2
