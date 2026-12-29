import collections
import copy
from pathlib import Path

import cadquery as cq
import numpy as np
import pytest
import trimesh

import assemble
import fidelity
import stl_io

ROOT = Path(__file__).resolve().parents[1]
SHOULDER = ROOT / "fixtures" / "stl" / "Shoulder_Pad.stl"


@pytest.fixture
def shoulder():
    mesh = trimesh.load(str(SHOULDER))
    lo, hi = np.asarray(mesh.bounds, dtype=float)
    bbox = tuple(float(x) for x in [*lo, *hi])
    fillets, tori = [], []
    # Shoulder_Pad: four R10 outer corners and a R5 blend around the top cap.
    for x in (lo[0] + 10.0, hi[0] - 10.0):
        for y in (lo[1] + 10.0, hi[1] - 10.0):
            fillets.append({
                "type": "cylinder", "axis": [0.0, 0.0, 1.0],
                "point": [float(x), float(y), 0.0], "radius": 10.0,
                "axial_span": [0.0, 10.0], "angle_start_deg": 0.0,
                "angle_span_deg": 90.0,
            })
            tori.append({
                "type": "torus", "orientation": "convex",
                "axis": [0.0, 0.0, 1.0],
                "center": [float(x), float(y), float(hi[2] - 5.0)],
                "major_radius": 5.0, "minor_radius": 5.0,
                "major_span_deg": 90.0, "minor_span_deg": 90.0,
            })
    for y in (lo[1] + 5.0, hi[1] - 5.0):
        fillets.append({
            "type": "cylinder", "axis": [1.0, 0.0, 0.0],
            "point": [float((lo[0] + hi[0]) / 2), float(y), 10.0],
            "radius": 5.0, "axial_span": [-2.5, 2.5],
            "angle_start_deg": -90.0, "angle_span_deg": 90.0,
        })
    return mesh, bbox, fillets, tori


def test_shoulder_pad_cap_fillets(shoulder, tmp_path):
    mesh, bbox, fillets, tori = shoulder
    original = copy.deepcopy(fillets)
    prepared, specs = assemble._prepare_torus_cap_fillets(fillets, tori, bbox)
    assert specs == [(2, 1, 5.0)]
    assert fillets == original
    assert len(prepared) == 4
    assert all(p["axial_span"] == [0.0, 15.0] for p in prepared)

    x0, y0, z0, x1, y1, z1 = bbox
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    base = (cq.Workplane("XY").box(x1 - x0, y1 - y0, z1 - z0,
                                  centered=(True, True, False))
            .edges("|Z").fillet(10.0).val())
    base = base.translate(cq.Vector(cx, cy, z0))
    for y in (cy - 30.0, cy + 30.0):
        base = base.cut(cq.Solid.makeCylinder(
            1.75, 15.0, cq.Vector(cx, y, z0)))
        base = base.cut(cq.Solid.makeCylinder(
            3.25, 5.0, cq.Vector(cx, y, z1 - 5.0)))

    result, count = assemble._apply_torus_cap_fillets(base, bbox, specs)
    assert count == 1
    path = str(tmp_path / "shoulder.step")
    cq.exporters.export(result, path)
    solids = cq.importers.importStep(path).solids().vals()
    assert len(solids) == 1
    solid = solids[0]
    assert solid.isValid()
    counts = collections.Counter(f.geomType() for f in solid.Faces())
    assert set(counts) == {"PLANE", "CYLINDER", "TORUS"}
    assert counts["TORUS"] == 4

    from OCP.BRepAdaptor import BRepAdaptor_Surface
    radii = [BRepAdaptor_Surface(f.wrapped).Cylinder().Radius()
             for f in solid.Faces() if f.geomType() == "CYLINDER"]
    for radius, expected in ((10.0, 4), (5.0, 4), (1.75, 2), (3.25, 2)):
        assert sum(abs(r - radius) < 1e-5 for r in radii) == expected

    metrics = []
    fidelity.check(str(SHOULDER), [solid], metrics=metrics)
    assert len(metrics) == 1
    assert metrics[0]["topology"]
    assert metrics[0]["deviation"] < 1.8

    # The internal comparison must use the same exported geometry.
    inp = str(tmp_path / "input.stl")
    vertices = np.asarray(mesh.triangles).reshape(-1, 3)
    stl_io.write_binary_stl(inp, vertices, np.arange(len(vertices)).reshape(-1, 3))
    exported = assemble._torus_cap_exported_metrics(mesh.triangles, result, inp)
    assert exported["deviation"] == pytest.approx(metrics[0]["deviation"], abs=1e-4)
    assert exported["topology"]


def test_shoulder_pad_cap_requires_complete_outer_corners(shoulder):
    _, bbox, fillets, tori = shoulder
    out, specs = assemble._prepare_torus_cap_fillets(fillets, tori[:3], bbox)
    assert out is fillets and specs == []

    inward = copy.deepcopy(fillets)
    inward_tori = copy.deepcopy(tori)
    inward[0]["point"][1] += 2.0
    inward_tori[0]["center"][1] += 2.0
    out, specs = assemble._prepare_torus_cap_fillets(inward, inward_tori, bbox)
    assert out is inward
    assert specs == []

    short = copy.deepcopy(fillets)
    short[0]["axial_span"] = [0.0, 7.0]
    out, specs = assemble._prepare_torus_cap_fillets(short, tori, bbox)
    assert specs == []


@pytest.mark.parametrize("swallowed", [False, True])
def test_shoulder_pad_failure_restores_original_assembly(swallowed):
    calls = []

    @assemble._with_torus_cap_fallback
    def build():
        disabled = assemble._torus_caps_disabled.get()
        calls.append(disabled)
        if disabled:
            return "original"
        state = assemble._torus_cap_attempt.get()
        state["started"] = True
        state["retry"] = swallowed
        if not swallowed:
            raise assemble._TorusCapFallback("test failure")
        return "incomplete"

    assert build() == "original"
    assert calls == [False, True]
    assert not assemble._torus_caps_disabled.get()
    assert assemble._torus_cap_attempt.get() is None
