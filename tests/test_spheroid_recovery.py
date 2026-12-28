"""Regression tests for analytic spheroid recovery (spheroid.py + main.py)."""
import math
import os
import sys

import cadquery as cq
import numpy as np
import pytest
from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.GeomAbs import (
    GeomAbs_BSplineSurface,
    GeomAbs_Ellipse,
    GeomAbs_SurfaceOfRevolution,
)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import fidelity
import main
import spheroid
import stl_io

STL_DIR = os.path.join(ROOT, "fixtures", "stl")
FOOTBALL_VOL = (4.0 / 3.0) * math.pi * 10.0 * 10.0 * 30.0


def _tessellate_to_stl(solid, path, tol=0.01, ang=0.08):
    verts, tris = solid.tessellate(tol, ang)
    v = np.array([[p.x, p.y, p.z] for p in verts], dtype=np.float64)
    f = np.asarray(tris, dtype=np.int64)
    stl_io.write_binary_stl(path, v, f)
    return path


def _assert_analytic_spheroid_step(step_path, expected_vol, rel_tol=1e-3, expected_faces=1):
    solids = cq.importers.importStep(step_path).solids().vals()
    assert len(solids) == 1
    s = solids[0]
    assert s.isValid()
    assert BRepCheck_Analyzer(s.wrapped).IsValid()
    assert abs(s.Volume() - expected_vol) / expected_vol < rel_tol
    faces = s.Faces()
    assert len(faces) == expected_faces
    for fc in faces:
        surf = BRepAdaptor_Surface(fc.wrapped)
        assert surf.GetType() == GeomAbs_SurfaceOfRevolution
        assert surf.GetType() != GeomAbs_BSplineSurface
        assert surf.BasisCurve().GetType() == GeomAbs_Ellipse


def test_football_medium_end_to_end(tmp_path):
    stl_path = os.path.join(STL_DIR, "football_b10_a30__medium.stl")
    out_step = str(tmp_path / "football_medium.step")
    code = main.run(stl_path, out_step)
    assert code == main.EXIT_OK
    _assert_analytic_spheroid_step(out_step, FOOTBALL_VOL, rel_tol=1e-5)


def test_football_coarse_recovers_exact_analytic_and_honest_fidelity(tmp_path):
    stl_path = os.path.join(STL_DIR, "football_b10_a30__coarse.stl")
    # With fidelity check: 512-tri inscribed mesh differs 8.77% from true GT volume,
    # so fidelity gate honestly reports EXIT_FIDELITY while retaining exact analytic STEP.
    out_checked = str(tmp_path / "football_coarse_checked.step")
    code = main.run(stl_path, out_checked, fidelity_check=True)
    assert code == main.EXIT_FIDELITY
    _assert_analytic_spheroid_step(out_checked, FOOTBALL_VOL, rel_tol=1e-5)

    # With --no-fidelity-check: EXIT_OK with the same exact analytic STEP.
    out_unchecked = str(tmp_path / "football_coarse_unchecked.step")
    code2 = main.run(stl_path, out_unchecked, fidelity_check=False)
    assert code2 == main.EXIT_OK
    _assert_analytic_spheroid_step(out_unchecked, FOOTBALL_VOL, rel_tol=1e-5)


def test_rotated_translated_prolate_spheroid(tmp_path):
    center = np.array([12.5, -7.3, 4.2])
    axis = np.array([0.35, -0.60, 0.72])
    axis = axis / np.linalg.norm(axis)
    b, a = 10.0, 30.0
    gt = spheroid.build_spheroid(center, axis, b, a)
    stl_path = _tessellate_to_stl(gt, str(tmp_path / "rot_prolate.stl"))
    out_step = str(tmp_path / "rot_prolate.step")

    code = main.run(stl_path, out_step)
    assert code == main.EXIT_OK
    _assert_analytic_spheroid_step(out_step, (4.0 / 3.0) * math.pi * b * b * a)


@pytest.mark.parametrize("center,axis", [
    ([0.0, 0.0, 0.0], [0.0, 0.0, 1.0]),
    ([-5.0, 18.0, 9.5], [0.5, 0.7, -0.5]),
])
def test_oblate_spheroid_axis_aligned_and_rotated(tmp_path, center, axis):
    b, a = 30.0, 10.0
    gt = spheroid.build_spheroid(center, axis, b, a)
    stl_path = _tessellate_to_stl(gt, str(tmp_path / "oblate.stl"))
    out_step = str(tmp_path / "oblate.step")

    code = main.run(stl_path, out_step)
    assert code == main.EXIT_OK
    _assert_analytic_spheroid_step(out_step, (4.0 / 3.0) * math.pi * b * b * a, expected_faces=2)


@pytest.mark.parametrize("b,a", [
    (5.0, 35.0),   # 7:1 high-aspect prolate
    (12.0, 18.0),  # 1.5:1 low-aspect prolate
])
def test_aspect_ratio_variants(tmp_path, b, a):
    gt = spheroid.build_spheroid([1.0, -2.0, 3.0], [0.2, 0.8, 0.56], b, a)
    stl_path = _tessellate_to_stl(gt, str(tmp_path / f"sph_{b}_{a}.stl"))
    out_step = str(tmp_path / f"sph_{b}_{a}.step")

    solids, faithful = spheroid.recover(stl_path, out_step, fidelity_check=True)
    assert solids is not None and faithful is True
    _assert_analytic_spheroid_step(out_step, (4.0 / 3.0) * math.pi * b * b * a)


@pytest.mark.parametrize("fixture_name", [
    "cube_20__medium.stl",
    "cyl_R10_H30__medium.stl",
    "cone_R10_H25__medium.stl",
    "pill_R5_L20__medium.stl",
])
def test_negative_standard_fixtures_rejected(fixture_name):
    path = os.path.join(STL_DIR, fixture_name)
    bodies = fidelity._load_input(path)
    assert len(bodies) == 1
    assert spheroid.fit_spheroid(bodies[0]) is None


def test_negative_elongated_box_prism_and_triaxial_ellipsoid(tmp_path):
    # Elongated box 10 x 10 x 60
    box = cq.Workplane("XY").box(10, 10, 60).val()
    box_stl = _tessellate_to_stl(box, str(tmp_path / "box.stl"))
    assert spheroid.fit_spheroid(fidelity._load_input(box_stl)[0]) is None

    # Hexagonal prism R=10, H=60
    prism = cq.Workplane("XY").polygon(6, 20).extrude(60).val()
    prism_stl = _tessellate_to_stl(prism, str(tmp_path / "prism.stl"))
    assert spheroid.fit_spheroid(fidelity._load_input(prism_stl)[0]) is None

    # Non-axisymmetric triaxial ellipsoid (rx=10, ry=18, rz=30)
    unit_sph = cq.Solid.makeSphere(1.0)
    verts, tris = unit_sph.tessellate(0.01, 0.1)
    v = np.array([[p.x * 10.0, p.y * 18.0, p.z * 30.0] for p in verts], dtype=np.float64)
    f = np.asarray(tris, dtype=np.int64)
    tri_stl = str(tmp_path / "triaxial.stl")
    stl_io.write_binary_stl(tri_stl, v, f)
    assert spheroid.fit_spheroid(fidelity._load_input(tri_stl)[0]) is None


def test_spheroid_out_scale_units(tmp_path):
    stl_path = os.path.join(STL_DIR, "football_b10_a30__medium.stl")
    out_step = str(tmp_path / "football_cm.step")
    code = main.run(stl_path, out_step, out_scale=0.1)
    assert code == main.EXIT_OK
    _assert_analytic_spheroid_step(out_step, FOOTBALL_VOL * (0.1 ** 3), rel_tol=1e-4)
