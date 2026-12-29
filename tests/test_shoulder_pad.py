import collections
import copy
from pathlib import Path

import cadquery as cq
import numpy as np
import pytest
import trimesh

import analytic_relief
import sculpted_plate

ROOT = Path(__file__).resolve().parents[1]
SHOULDER = ROOT / "fixtures" / "stl" / "Shoulder_Pad.stl"


@pytest.fixture
def shoulder():
    if not SHOULDER.is_file():
        pytest.skip("Shoulder_Pad.stl not present")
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


def test_shoulder_pad_analytic_detectors_and_pure_analytic_solid(shoulder, tmp_path):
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

    planes = analytic_relief.detect_major_planes(mesh)
    groove_pats = analytic_relief.detect_cylindrical_grooves(mesh, planes=planes)
    assert len(groove_pats) == 1
    gp = groove_pats[0]
    assert gp["count"] == 11
    assert 1.10 <= gp["radius"] <= 1.22
    assert gp["pitch"] is not None and abs(gp["pitch"] - 4.762) < 0.05
    assert gp["edge_fillet_radius"] is not None
    assert 0.35 <= gp["edge_fillet_radius"] <= 0.60

    solid, n_cut = analytic_relief.cut_cylindrical_grooves(base, gp)
    assert n_cut == 11

    cap_n = np.array([0.0, 0.0, 1.0])
    lf = analytic_relief.detect_lengthwise_fillets(mesh, planes=planes)
    n_lf = 0
    for f in lf:
        if f.get("adjacent_plane") is None:
            continue
        if float(np.dot(f["adjacent_plane"]["normal"], cap_n)) > 0.5 and abs(f["radius"] - r_cap) <= 0.2 * r_cap:
            continue
        cand, ok = analytic_relief.cut_lengthwise_fillet(solid, f)
        if ok and cand.Volume() < solid.Volume() - 0.5:
            solid = cand
            n_lf += 1
    assert n_lf == 2

    path = str(tmp_path / "shoulder_analytic.step")
    cq.exporters.export(solid, path)
    solids = cq.importers.importStep(path).solids().vals()
    assert len(solids) == 1
    out = solids[0]
    assert out.isValid()

    # Pure analytic surfaces: zero BSPLINE faces, all outer corners/holes/grooves/fillets analytic.
    counts = collections.Counter(f.geomType() for f in out.Faces())
    assert counts.get("BSPLINE", 0) == 0
    assert counts["TORUS"] == 8
    assert counts["CYLINDER"] >= 20
    assert counts["PLANE"] >= 15
    assert len(out.Faces()) <= 90
    # Verify zero vertical step faces beside the grooves (z in [14.4, 15.05] with ~0 y-span)
    v_steps = [
        f for f in out.Faces()
        if f.geomType() == "PLANE"
        and f.BoundingBox().zmin > 14.4 and f.BoundingBox().zmax < 15.05
        and (f.BoundingBox().ymax - f.BoundingBox().ymin) < 0.05
    ]
    assert len(v_steps) == 0

    from OCP.BRepAdaptor import BRepAdaptor_Surface
    radii = [BRepAdaptor_Surface(f.wrapped).Cylinder().Radius()
             for f in out.Faces() if f.geomType() == "CYLINDER"]
    for radius, expected in ((10.0, 4), (1.75, 2), (3.25, 2)):
        assert sum(abs(r - radius) < 1e-4 for r in radii) == expected
    assert sum(abs(r - gp["radius"]) < 1e-3 for r in radii) >= 11
    assert sum(abs(r - 6.0) < 0.15 for r in radii) >= 2

    # Passes fidelity gate with pure-analytic geometry (0 BSPLINE).
    passed, verr, dev, topo = sculpted_plate._measure_solid(str(SHOULDER), out)
    assert passed and topo
    assert verr < 0.01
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
