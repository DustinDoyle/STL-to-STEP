"""Report-only fidelity reason collection and exit-4 RESULT tokens."""
import os
import re
import subprocess
import sys

import cadquery as cq
import pytest
import trimesh

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import assemble
import cone_fit
import fidelity
import main
import primitives
import reconstruct
import sculpted_plate

CUBE = os.path.join(ROOT, "fixtures", "stl", "cube_20__medium.stl")


def box(x=20, y=20, z=20, origin=(0, 0, 0)):
    return cq.Solid.makeBox(x, y, z, cq.Vector(*origin))


def test_collector_reasons(tmp_path, monkeypatch):
    plate = trimesh.creation.box(extents=(100, 100, 2))
    plate.apply_translation((50, 50, 1))
    plate_path = str(tmp_path / "plate.stl")
    plate.export(plate_path)
    collector = {}
    cases = [
        (CUBE, [box(origin=(0, 0, 1))], ["deviation"]),
        (plate_path, [box(100, 100, 1.9)], ["volume"]),
        (CUBE, [box(), box(2, 2, 2, (30, 0, 0))], ["count"]),
        (CUBE, [], ["count", "empty"]),
        (CUBE, [box()], []),
    ]
    for source, solids, expected in cases:
        collector["stale"] = True
        assert fidelity.check(source, solids, collector=collector) is (not expected)
        assert collector["reasons"] == expected and "stale" not in collector
        if expected in (["deviation"], ["volume"]):
            assert set(collector["worst"]) == {
                "volume_error", "deviation", "limit", "euler_in", "euler_out"}
        else:
            assert collector["worst"] is None

    original = fidelity._solid_body
    for change, expected in [
        ({"euler": 0}, ["topology"]),
        ({"closed": False}, ["manifold", "topology"]),
    ]:
        monkeypatch.setattr(fidelity, "_solid_body",
                            lambda s, change=change: dict(original(s), **change))
        assert not fidelity.check(CUBE, [box()], collector=collector)
        assert collector["reasons"] == expected

    monkeypatch.setattr(fidelity, "_load_input", lambda path: [])
    assert not fidelity.check(CUBE, [], collector=collector)
    assert collector == {"reasons": ["empty"], "worst": None}


@pytest.mark.parametrize("solids", [[box()], [box(20, 20, 15)], []])
def test_collector_does_not_change_result_or_stdout(solids, capsys):
    logs, results = [], []
    for kwargs in ({}, {"collector": None}, {"collector": {}}):
        results.append(fidelity.check(CUBE, solids, **kwargs))
        logs.append(re.sub(r"\(\d+\.\d+ s\)", "(time)", capsys.readouterr().out))
    assert results == [results[0]] * 3
    assert logs == [logs[0]] * 3 and "fidelity: " in logs[0]
    assert results[0] is (len(solids) == 1 and solids[0].Volume() == pytest.approx(8000))


@pytest.mark.parametrize("case, expected", [
    ("discarded", "deviation,volume"),
    ("retained", "deviation"),
    ("sculpted", "deviation"),
])
def test_main_reports_retained_output(case, expected, tmp_path, monkeypatch, capsys):
    initial = box(20, 20, 15)
    if case == "retained":
        initial = cq.Compound.makeCompound([box(2, 2, 2), box(2, 2, 2, (10, 0, 0))])

    def route(paths, out_path=None, **kwargs):
        cq.exporters.export(initial, out_path)
        return {"route": "reconstruct"}

    def fallback(paths, out_path=None, **kwargs):
        cq.exporters.export(box(origin=(0, 0, 0.5)), out_path)

    def sculpt(work, out_path, hinge_json, tors, existing_solids=None, td=None,
               collector=None):
        if case != "sculpted":
            return None, False
        alt = [box(origin=(0, 0, 1))]
        cq.exporters.export(alt[0], out_path)
        return alt, fidelity.check(work, alt, collector=collector)

    monkeypatch.setattr(reconstruct, "route_main", route)
    monkeypatch.setattr(assemble, "assemble_main", fallback)
    monkeypatch.setattr(cone_fit, "detect_cones", lambda *a, **k: [{}])
    monkeypatch.setattr(primitives, "detect_primitives", lambda *a, **k: ([], [{}]))
    monkeypatch.setattr(sculpted_plate, "recover", sculpt)
    assert main._run(CUBE, str(tmp_path / "out.step")) == main.EXIT_FIDELITY
    log = capsys.readouterr().out
    assert "trying subtractive assembly" in log
    if case == "retained":
        assert "retained superior subtractive fallback" in log
    result = [line for line in log.splitlines() if line.startswith("RESULT:")][-1]
    assert result.endswith("(output retained for inspection) reason=" + expected), log


def test_cli_fidelity_failure_includes_reason(tmp_path):
    source = os.path.join(ROOT, "fixtures", "synthetic_revolved",
                          "torus_fillet_spherical_dome_rotated.step")
    env = dict(os.environ, OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1",
               MKL_NUM_THREADS="1", PYTHONPATH=ROOT)
    proc = subprocess.run(
        [sys.executable, os.path.join(ROOT, "main.py"), source,
         str(tmp_path / "out.step")],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)
    assert proc.returncode == main.EXIT_FIDELITY, proc.stdout + proc.stderr
    results = [line for line in proc.stdout.splitlines() if line.startswith("RESULT:")]
    assert results and re.search(
        r"\(output retained for inspection\) reason=[a-z]+(,[a-z]+)*$", results[-1])


def _make_u_shaped_solid(shift=(0.0, 0.0, 0.0)):
    """Concave U-shaped planar extrusion: outer 40x30x10 with 20x20 notch."""
    import cadquery as cq
    pts = [
        (0.0, 0.0), (40.0, 0.0), (40.0, 30.0), (30.0, 30.0),
        (30.0, 10.0), (10.0, 10.0), (10.0, 30.0), (0.0, 30.0),
    ]
    solid = cq.Workplane("XY").polyline(pts).close().extrude(10.0).val()
    if any(shift):
        solid = solid.moved(cq.Location(cq.Vector(*shift)))
    return solid


def test_concave_u_face_out_of_face_mask_rejects_bridge():
    """Phantom triangle bridging across a concave U-notch must be flagged OUT."""
    import numpy as np
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_Plane
    import fidelity

    solid = _make_u_shaped_solid()
    # Find the top (z=10) concave U-shaped planar face.
    top_face = None
    for f in solid.Faces():
        surf = BRepAdaptor_Surface(f.wrapped, False)
        if surf.GetType() == GeomAbs_Plane:
            bb = f.BoundingBox()
            if abs(bb.zmin - 10.0) < 1e-6 and abs(bb.zmax - 10.0) < 1e-6:
                top_face = f
                break
    assert top_face is not None

    # On a XY plane at z=10, UV coordinates map directly to (x, y) (up to sign/offset).
    # Project 3D probe points onto the plane's UV using GeomAPI_ProjectPointOnSurf.
    from OCP.BRep import BRep_Tool
    from OCP.GeomAPI import GeomAPI_ProjectPointOnSurf
    from OCP.gp import gp_Pnt

    gsurf = BRep_Tool.Surface_s(top_face.wrapped)
    def to_uv(x, y, z=10.0):
        proj = GeomAPI_ProjectPointOnSurf(gp_Pnt(x, y, z), gsurf)
        return proj.LowerDistanceParameters()

    # Probe points: 3 inside the U-shape legs/base, 2 inside the concave empty notch.
    uvs = np.array([
        to_uv(5.0, 20.0),   # left leg (IN)
        to_uv(20.0, 5.0),   # bottom bar (IN)
        to_uv(35.0, 20.0),  # right leg (IN)
        to_uv(20.0, 20.0),  # middle of concave U-notch (OUT - bridge centroid)
        to_uv(20.0, 28.0),  # near notch mouth (OUT - bridge centroid)
    ])
    mask = fidelity._out_of_face_uv_mask(top_face, uvs, tol_3d=0.05)
    assert mask.tolist() == [False, False, False, True, True]


def test_concave_u_solid_fidelity_zero_and_offset_flagged(tmp_path):
    """Concave U-solid passes with ~0 out->in; shifted solid is still caught."""
    import cadquery as cq
    import fidelity

    solid = _make_u_shaped_solid()
    stl_path = str(tmp_path / "u_shape.stl")
    cq.exporters.export(solid, stl_path, tolerance=1e-3, angularTolerance=0.1)

    # Identical solid must pass with near-zero out->in deviation.
    collector_ok = {}
    assert fidelity.check(stl_path, [solid], collector=collector_ok) is True
    assert collector_ok["reasons"] == []
    inp = fidelity._load_input(stl_path)[0]
    out = fidelity._solid_body(solid)
    d_out = float(fidelity._distances(fidelity._sample(out), inp).max())
    assert d_out < 1e-2, f"expected ~0 out->in on concave U-solid, got {d_out}"

    # Deliberately offset solid (2.0 mm shift) must still be caught as FAIL.
    shifted = _make_u_shaped_solid(shift=(2.0, 0.0, 0.0))
    collector_fail = {}
    assert fidelity.check(stl_path, [shifted], collector=collector_fail) is False
    assert "deviation" in collector_fail["reasons"]
    assert collector_fail["worst"]["deviation"] >= 1.9
