import collections
import copy
from pathlib import Path

import cadquery as cq
import numpy as np
import pytest
import trimesh

import fidelity
import sculpted_plate

ROOT = Path(__file__).resolve().parents[1]
SHOULDER = ROOT / "fixtures" / "stl" / "Shoulder_Pad.stl"


@pytest.fixture
def shoulder():
    mesh = trimesh.load(str(SHOULDER), file_type="stl")
    lo, hi = np.asarray(mesh.bounds, dtype=float)
    bbox = tuple(float(x) for x in [*lo, *hi])
    cx = float((lo[0] + hi[0]) / 2.0)
    fillets, tori = [], []
    # Quadrants in hinge.perp_basis([0,0,1]) frame (e1=[0,1,0], e2=[-1,0,0])
    corners = [
        (lo[0] + 10.0, hi[1] - 10.0, 0.0),
        (hi[0] - 10.0, hi[1] - 10.0, -90.0),
        (lo[0] + 10.0, lo[1] + 10.0, 90.0),
        (hi[0] - 10.0, lo[1] + 10.0, -180.0),
    ]
    for x, y, ang0 in corners:
            fillets.append({
                "type": "cylinder", "axis": [0.0, 0.0, 1.0],
                "point": [float(x), float(y), 5.0], "radius": 10.0,
                "axial_span": [-5.0, 5.0], "angle_start_deg": ang0,
                "angle_span_deg": 90.0,
            })
            tori.append({
                "type": "torus", "orientation": "convex",
                "axis": [0.0, 0.0, 1.0],
                "center": [float(x), float(y), float(hi[2] - 5.0)],
                "major_radius": 5.0, "minor_radius": 5.0,
                "major_span_deg": 90.0, "minor_span_deg": 90.0,
                "full_major": False, "full_minor": False,
            })
    # Counterbored screw holes (through R=1.75 + counterbore R=3.25)
    holes = []
    for hy in (70.1979685, 130.1979700):
        holes.append({
            "type": "cylinder", "axis": [0.0, 0.0, 1.0],
            "point": [cx, hy, 4.8], "radius": 1.75,
            "axial_span": [-4.8, 4.8], "angle_span_deg": 343.6,
            "full_circle": True,
        })
        holes.append({
            "type": "cylinder", "axis": [0.0, 0.0, 1.0],
            "point": [cx, hy, 12.5], "radius": 3.25,
            "axial_span": [-2.1, 2.1], "angle_span_deg": 348.0,
            "full_circle": True,
        })
    # Hole-rim tori detected on one hole (tests propagation to the twin hole)
    tori.append({
        "type": "torus", "orientation": "convex",
        "axis": [0.0, 0.0, -1.0],
        "center": [cx, 70.1979685, 14.6],
        "major_radius": 3.65, "minor_radius": 0.4,
        "major_span_deg": 349.1, "minor_span_deg": 90.0,
        "full_major": True, "full_minor": False,
    })
    tori.append({
        "type": "torus", "orientation": "concave",
        "axis": [0.0, 0.0, 1.0],
        "center": [cx, 70.1979685, 10.4],
        "major_radius": 2.85, "minor_radius": 0.4,
        "major_span_deg": 348.0, "minor_span_deg": 90.0,
        "full_major": True, "full_minor": False,
    })
    return mesh, bbox, fillets, holes, tori


def test_sculpted_plate_recovers_grooves_bevels_and_analytic_holes(shoulder, tmp_path):
    mesh, bbox, fillets, holes, tori = shoulder
    spec = sculpted_plate.detect_cap_fillet_spec(fillets, tori, bbox)
    assert spec is not None
    ax_idx, side, r_cap, r_vert, matched = spec
    assert (ax_idx, side) == (2, 1)
    assert r_cap == pytest.approx(5.0)
    assert r_vert == pytest.approx(10.0)
    assert len(matched) == 4

    base = sculpted_plate._build_analytic_base(
        bbox, ax_idx, side, r_cap, matched, holes, tori)
    assert base is not None

    solid, got_cap = sculpted_plate._apply_transverse_cap_relief(
        base, mesh, bbox, ax_idx, side, r_cap, r_vert, holes)
    assert got_cap
    solid, n_bevels = sculpted_plate._apply_side_bevel_reliefs(
        solid, mesh, bbox, ax_idx, side, r_cap, r_vert)
    assert n_bevels == 2

    path = str(tmp_path / "shoulder_sculpted.step")
    cq.exporters.export(solid, path)
    solids = cq.importers.importStep(path).solids().vals()
    assert len(solids) == 1
    out = solids[0]
    assert out.isValid()

    # Analytic outer corners, top fillets, counterbored holes, and tori preserved.
    counts = collections.Counter(f.geomType() for f in out.Faces())
    assert counts["TORUS"] == 8
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    radii = [BRepAdaptor_Surface(f.wrapped).Cylinder().Radius()
             for f in out.Faces() if f.geomType() == "CYLINDER"]
    for radius, expected in ((10.0, 4), (5.0, 4), (1.75, 2), (3.25, 2)):
        assert sum(abs(r - radius) < 1e-4 for r in radii) == expected

    # Passes fidelity gate with tiny volume error and low deviation.
    assert fidelity.check(str(SHOULDER), [out])
    passed, verr, dev, topo = sculpted_plate._measure_solid(str(SHOULDER), out)
    assert passed and topo
    assert verr < 0.005
    assert dev < 0.4456


def test_detect_cap_fillet_spec_requires_four_outer_corners(shoulder):
    _, bbox, fillets, _, tori = shoulder
    assert sculpted_plate.detect_cap_fillet_spec(fillets, tori[:3], bbox) is None

    inward_f = copy.deepcopy(fillets)
    inward_t = copy.deepcopy(tori)
    inward_f[0]["point"][1] += 2.0
    inward_t[0]["center"][1] += 2.0
    assert sculpted_plate.detect_cap_fillet_spec(inward_f, inward_t, bbox) is None

    short_f = copy.deepcopy(fillets)
    short_f[0]["axial_span"] = [-5.0, 2.0]
    assert sculpted_plate.detect_cap_fillet_spec(short_f, tori, bbox) is None
