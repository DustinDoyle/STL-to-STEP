"""Regression tests for multi-slab section-contour recovery (Filament_Feeder)."""

import os
import tempfile
import numpy as np
import pytest
import cadquery as cq

import cone_fit
import fidelity
import reconstruct
import section_slabs


def _solid_to_triangles(solid):
    with tempfile.TemporaryDirectory() as td:
        stl = os.path.join(td, "part.stl")
        cq.exporters.export(solid, stl, tolerance=0.01, angularTolerance=0.05)
        bodies = fidelity._load_input(stl)
        assert len(bodies) == 1
        return bodies[0]["v"][bodies[0]["f"]], bodies[0]


def test_section_slabs_recovers_shifted_stepped_bracket_with_countersink():
    """A stepped bracket with a through-hole and 45-deg countersink far from
    the origin should recover cleanly as a pure-analytic manifold solid."""
    base = cq.Solid.makeBox(40.0, 30.0, 6.0)
    step = cq.Solid.makeBox(40.0, 12.0, 4.0, cq.Vector(0.0, 9.0, 6.0))
    part = base.fuse(step).clean()
    hole = cq.Solid.makeCylinder(
        2.0, 12.0, cq.Vector(20.0, 15.0, -1.0), cq.Vector(0.0, 0.0, 1.0)
    )
    csink = cq.Solid.makeCone(
        2.0, 4.0, 2.0, cq.Vector(20.0, 15.0, 8.0), cq.Vector(0.0, 0.0, 1.0)
    )
    part = part.cut(hole).cut(csink).clean()
    offset = cq.Vector(1050.0, 1080.0, 115.0)
    part = part.translate(offset)

    T, body = _solid_to_triangles(part)
    cones = [{
        "point": [1070.0, 1095.0, 124.0],
        "axis": [0.0, 0.0, 1.0],
        "axial_span": [-1.0, 1.0],
        "radius_start": 2.0,
        "radius_end": 4.0,
    }]
    sol, info = section_slabs.recover_component(T, cones=cones)
    assert sol is not None
    assert sol.isValid()
    assert reconstruct.check_manifold(sol) == 0
    assert info["euler_match"] is True
    assert section_slabs._solid_euler(sol) == 0
    assert info["compare"]["volume_error"] < 0.01
    assert info["compare"]["passed"] is True
    geom_types = {f.geomType() for f in sol.Faces()}
    assert geom_types <= {"PLANE", "CYLINDER", "CONE"}
    assert "CONE" in geom_types


def test_section_slabs_recovers_arched_bridge_extrusion():
    """A pure Y-extruded arched bridge (like Filament_Feeder body 4) should
    pass strict fidelity with only PLANE and CYLINDER faces."""
    w = (
        cq.Workplane("XZ")
        .moveTo(0.0, 0.0)
        .lineTo(3.5, 0.0)
        .lineTo(3.5, 1.25)
        .threePointArc((1.75, 3.0), (0.0, 1.25))
        .close()
        .extrude(40.0)
    ).val()
    w = w.translate(cq.Vector(1044.6, 1069.45, 112.5))
    T, _ = _solid_to_triangles(w)
    sol, info = section_slabs.recover_component(T)
    assert sol is not None
    assert sol.isValid()
    assert reconstruct.check_manifold(sol) == 0
    assert info["compare"]["passed"] is True
    geom_types = {f.geomType() for f in sol.Faces()}
    assert geom_types == {"PLANE", "CYLINDER"}


def test_filament_feeder_bodies_pure_analytic_and_euler():
    """Verify Filament_Feeder_Meshbody.stl bodies 1 (H-bracket + countersink)
    and 4 (end bridge) recover with exact Euler, low volume error, 0 BSplines."""
    stl = os.path.join("fixtures", "stl", "Filament_Feeder_Meshbody.stl")
    if not os.path.isfile(stl):
        pytest.skip("Filament_Feeder_Meshbody.stl fixture not present")
    bodies = fidelity._load_input(stl)
    cones = cone_fit.detect_cones(stl)
    assert len(bodies) == 6

    # Body 4: arched end bridge -> passes strict fidelity
    sol4, info4 = section_slabs.recover_component(bodies[4]["v"][bodies[4]["f"]])
    assert sol4 is not None and sol4.isValid()
    assert reconstruct.check_manifold(sol4) == 0
    assert info4["compare"]["passed"] is True
    assert info4["euler_match"] is True
    assert {f.geomType() for f in sol4.Faces()} <= {"PLANE", "CYLINDER"}

    # Body 1: genus-1 H-bracket with 45-deg countersink cone
    sol1, info1 = section_slabs.recover_component(
        bodies[1]["v"][bodies[1]["f"]], cones=cones
    )
    assert sol1 is not None and sol1.isValid()
    assert reconstruct.check_manifold(sol1) == 0
    assert info1["euler_match"] is True
    assert section_slabs._solid_euler(sol1) == 0
    assert info1["compare"]["volume_error"] < 0.02
    assert {f.geomType() for f in sol1.Faces()} <= {"PLANE", "CYLINDER", "CONE"}
