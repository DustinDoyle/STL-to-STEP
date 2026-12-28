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
    assert result.Volume() == pytest.approx(base.Volume(), rel=1e-6)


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
