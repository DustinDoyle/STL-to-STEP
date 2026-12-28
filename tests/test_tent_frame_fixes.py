"""Regression tests for pure-analytic multi-axis tubular-joint recovery."""

import os
import tempfile
import cadquery as cq
import pytest

import fidelity
import main
import reconstruct
import section_slabs
import tubular_joint


def _solid_to_triangles(solid):
    with tempfile.TemporaryDirectory() as td:
        stl = os.path.join(td, "part.stl")
        cq.exporters.export(solid, stl, tolerance=0.02, angularTolerance=0.08)
        bodies = fidelity._load_input(stl)
        assert len(bodies) == 1
        return bodies[0]["v"][bodies[0]["f"]], bodies[0]


def test_tubular_joint_recovers_synthetic_3way_corner_with_blind_bores():
    """A synthetic 3-way orthogonal hollow tube corner (shifted off origin)
    should recover cleanly as a pure-analytic watertight solid."""
    O = (10.0, -20.0, 15.0)
    R_out, R_in, L, bore_stop = 20.0, 17.0, 120.0, 24.0
    cx = cq.Solid.makeCylinder(R_out, L, cq.Vector(*O), cq.Vector(1, 0, 0))
    cy = cq.Solid.makeCylinder(R_out, L, cq.Vector(*O), cq.Vector(0, 1, 0))
    cz = cq.Solid.makeCylinder(R_out, L, cq.Vector(*O), cq.Vector(0, 0, 1))
    sph = tubular_joint._make_full_sphere(R_out, O)
    part = cx.fuse(cy).fuse(cz).fuse(sph)
    bx = cq.Solid.makeCylinder(R_in, L - bore_stop + 2.0, cq.Vector(O[0] + bore_stop, O[1], O[2]), cq.Vector(1, 0, 0))
    by = cq.Solid.makeCylinder(R_in, L - bore_stop + 2.0, cq.Vector(O[0], O[1] + bore_stop, O[2]), cq.Vector(0, 1, 0))
    bz = cq.Solid.makeCylinder(R_in, L - bore_stop + 2.0, cq.Vector(O[0], O[1], O[2] + bore_stop), cq.Vector(0, 0, 1))
    part = part.cut(bx).cut(by).cut(bz)

    T, _ = _solid_to_triangles(part)
    cyls = [
        {"type": "cylinder", "axis": [1.0, 0.0, 0.0], "point": [O[0] + 60.0, O[1], O[2]], "radius": R_in, "full_circle": True, "angle_span_deg": 360.0, "n_faces": 120},
        {"type": "cylinder", "axis": [0.0, 1.0, 0.0], "point": [O[0], O[1] + 60.0, O[2]], "radius": R_in, "full_circle": True, "angle_span_deg": 360.0, "n_faces": 120},
        {"type": "cylinder", "axis": [0.0, 0.0, 1.0], "point": [O[0], O[1], O[2] + 60.0], "radius": R_in, "full_circle": True, "angle_span_deg": 360.0, "n_faces": 120},
        {"type": "cylinder", "axis": [1.0, 0.0, 0.0], "point": [O[0] + 60.0, O[1], O[2]], "radius": R_out, "full_circle": False, "angle_span_deg": 270.0, "n_faces": 120},
    ]
    sol, info = tubular_joint.recover_component(T, cyls=cyls)
    assert sol is not None
    assert sol.isValid()
    assert reconstruct.check_manifold(sol) == 0
    assert info["n_arms"] == 3
    assert info["compare"]["passed"] is True
    assert info["compare"]["volume_error"] < 0.005
    assert section_slabs._solid_euler(sol) == 2
    geom_types = {f.geomType() for f in sol.Faces()}
    assert geom_types <= {"PLANE", "CYLINDER", "SPHERE"}


def test_tubular_joint_declines_single_axis_tube():
    """A single-axis hollow tube has only 1 bore axis and must return None so
    existing revolved/prismatic paths stay untouched."""
    outer = cq.Solid.makeCylinder(20.0, 60.0)
    inner = cq.Solid.makeCylinder(15.0, 64.0, cq.Vector(0, 0, -2.0))
    tube = outer.cut(inner)
    T, _ = _solid_to_triangles(tube)
    cyls = [
        {"type": "cylinder", "axis": [0.0, 0.0, 1.0], "point": [0.0, 0.0, 30.0], "radius": 15.0, "full_circle": True, "angle_span_deg": 360.0, "n_faces": 120},
        {"type": "cylinder", "axis": [0.0, 0.0, 1.0], "point": [0.0, 0.0, 30.0], "radius": 20.0, "full_circle": True, "angle_span_deg": 360.0, "n_faces": 120},
    ]
    sol, info = tubular_joint.recover_component(T, cyls=cyls)
    assert sol is None and info is None


def test_tent_frame_fixture_pure_analytic_exit_0():
    """End-to-end CLI on Tent_Frame_2-375_Cuts.stl must exit 0 with 1 manifold
    pure-analytic solid (0 BSplines), exact Euler -2, and <0.5% volume error."""
    stl = os.path.join("fixtures", "stl", "Tent_Frame_2-375_Cuts.stl")
    if not os.path.isfile(stl):
        pytest.skip("Tent_Frame_2-375_Cuts.stl fixture not present")

    with tempfile.TemporaryDirectory() as td:
        out_step = os.path.join(td, "tent_frame.step")
        code = main.run(stl, out_step)
        assert code == main.EXIT_OK
        assert os.path.isfile(out_step)

        shape = cq.importers.importStep(out_step)
        solids = shape.solids().vals()
        assert len(solids) == 1
        sol = solids[0]
        assert sol.isValid()
        assert reconstruct.check_manifold(sol) == 0
        assert section_slabs._solid_euler(sol) == -2

        in_bodies = fidelity._load_input(stl)
        in_b = in_bodies[0]
        vol_err = abs(sol.Volume() - in_b["volume"]) / in_b["volume"]
        # Removing the blunt-step excess and +0.82 mm gusset-side overhang at the
        # 12 tube exits unmasks the pre-existing -2,027 mm3 outer-hub-corner deficit
        # (~0.29% total, well under 0.5%).
        assert vol_err < 0.0035

        geom_types = {f.geomType() for f in sol.Faces()}
        assert geom_types <= {"PLANE", "CYLINDER", "CONE", "TORUS", "SPHERE"}
        assert "TORUS" in geom_types
        # Symmetric C1 wrap-around replaces the patchy 354-face washout with a cleaner B-Rep
        assert sum(1 for f in sol.Faces() if f.geomType() == "TORUS") > 24
        assert len(sol.Faces()) < 260
        assert sum(1 for f in sol.Faces() if f.geomType() == "PLANE") < 60

        # High-aspect fillet quality: overall and per-region max deviation < 2.0 mm
        import numpy as np
        out_b = fidelity._solid_body(sol)
        pts_in = fidelity._sample(in_b)
        pts_out = fidelity._sample(out_b)
        d_io = fidelity._distances(pts_in, out_b)
        d_oi = fidelity._distances(pts_out, in_b)
        assert float(d_io.max()) < 2.0
        assert float(d_oi.max()) < 2.0

        # Outer hub corner blend (no flat-shelf regression)
        for pts, d in ((pts_in, d_io), (pts_out, d_oi)):
            ax, ay, az = np.abs(pts[:, 0]), np.abs(pts[:, 1]), np.abs(pts[:, 2])
            r = np.linalg.norm(pts, axis=1)
            in_hub = (ax < 60) & (ay < 60) & (az < 60)
            in_inner = in_hub & (pts[:, 0] < 0) & (pts[:, 1] > 0) & (pts[:, 2] < 0)
            in_outer = in_hub & ~in_inner & (r > 33.8)
            assert in_outer.any()
            assert float(d[in_outer].max()) < 2.0

        # All 12 tube-exit washout regions (|arm| in [195, 270]): no blunt vertical step
        v_in = in_b["v"]
        v_out = out_b["v"]
        te_in = (np.max(np.abs(v_in), axis=1) >= 195) & (np.max(np.abs(v_in), axis=1) <= 270)
        te_out = (np.max(np.abs(v_out), axis=1) >= 195) & (np.max(np.abs(v_out), axis=1) <= 270)
        assert te_in.any() and te_out.any()
        d_te_io = fidelity._distances(v_in[te_in], out_b)
        d_te_oi = fidelity._distances(v_out[te_out], in_b)
        assert float(d_te_io.max()) < 0.35
        assert int(np.count_nonzero(d_te_io > 0.5)) == 0
        assert float(d_te_oi.max()) < 0.60
        assert int(np.count_nonzero(d_te_oi > 0.5)) == 0
