"""Regression tests for inset-cap multi-bay extrusions and Part_Holder.stl."""
import os
import sys

import cadquery as cq
import numpy as np
import pytest
from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.GeomAbs import GeomAbs_BSplineSurface
from OCP.TopAbs import TopAbs_FACE
from OCP.TopExp import TopExp_Explorer
from OCP.TopoDS import TopoDS

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import assemble as A
import fidelity
import stl_io

PART_HOLDER = os.path.join(ROOT, "fixtures", "stl", "Part_Holder.stl")


def _count_bsplines(solid):
    n = 0
    exp = TopExp_Explorer(solid.wrapped, TopAbs_FACE)
    while exp.More():
        if (BRepAdaptor_Surface(TopoDS.Face_s(exp.Current())).GetType()
                == GeomAbs_BSplineSurface):
            n += 1
        exp.Next()
    return n


def _mesh_to_faces(solid, tmp_path, name, tol=0.05):
    stl_path = str(tmp_path / f"{name}.stl")
    cq.exporters.export(solid, stl_path, tolerance=tol)
    faces = stl_io.load_faces(stl_path)
    comp_fids = list(range(len(faces)))
    T, _ = A._component_triangles(faces, comp_fids)
    V = np.unique(T.reshape(-1, 3), axis=0)
    lo, hi = V.min(axis=0), V.max(axis=0)
    bbox = tuple(float(x) for x in lo) + tuple(float(x) for x in hi)
    return stl_path, faces, comp_fids, bbox


def test_near_cap_inset_contour_recovery(tmp_path):
    """Non-rectangular extrusion whose both end caps are inset by chamfers
    should recover its exact outer silhouette from near-cap sections."""
    # L-shaped profile in YZ extruded along X in [0, 60], chamfered on X=0 and X=60
    pts = [(0, 0), (40, 0), (40, 12), (14, 12), (14, 36), (0, 36)]
    solid = (
        cq.Workplane("YZ")
        .polyline(pts)
        .close()
        .extrude(60)
        .faces("<X or >X")
        .chamfer(1.0)
        .val()
    )
    _, faces, comp_fids, bbox = _mesh_to_faces(solid, tmp_path, "inset_L")
    x0, y0, z0, x1, y1, z1 = bbox
    box0 = cq.Solid.makeBox(x1 - x0, y1 - y0, z1 - z0, cq.Vector(x0, y0, z0))
    cand, axis, _, cap = A._outer_contour_base(
        box0, faces, comp_fids, bbox, [], [], return_cap=True)
    assert axis == 0
    assert cap is None
    assert cand.isValid()
    assert _count_bsplines(cand) == 0
    # Unchamfered L-profile area = 40*12 + 14*24 = 816 mm2 -> vol = 48,960 mm3
    assert cand.Volume() == pytest.approx(816.0 * 60.0, rel=0.01)


def test_synthetic_multibay_and_interior_pocket(tmp_path):
    """Multi-bay L-rack with inset end caps, 2 transverse bays (3 walls), and
    an interior-wall blind pocket should recover bays, pocket, and exact genus."""
    # Outer L-profile in YZ: [0,40]x[0,36] minus [14,40]x[12,36], X in [0, 60]
    outer_pts = [(0, 0), (40, 0), (40, 12), (14, 12), (14, 36), (0, 36)]
    base = (
        cq.Workplane("YZ")
        .polyline(outer_pts)
        .close()
        .extrude(60)
        .faces("<X or >X")
        .chamfer(1.0)
        .val()
    )
    # Cut 2 transverse bays: X in [6, 27] and [33, 54], leaving 2 rails:
    # bottom rail Y in [0, 40], Z in [0, 8] and top rail Y in [0, 10], Z in [26, 36]
    # (cut Y in [0, 41], Z in [8, 26] plus Y in [10, 41], Z in [8, 37] over each bay)
    for b0, b1 in ((6.0, 27.0), (33.0, 54.0)):
        bay_cut = cq.Solid.makeBox(b1 - b0, 42.0, 18.0, cq.Vector(b0, -1.0, 8.0))
        bay_cut2 = cq.Solid.makeBox(b1 - b0, 32.0, 30.0, cq.Vector(b0, 10.0, 8.0))
        base = base.cut(bay_cut).cut(bay_cut2)
    # Cut an interior blind pocket into the middle wall (+X face at X=33 -> floor X=30)
    pocket = cq.Solid.makeBox(3.5, 8.0, 10.0, cq.Vector(30.0, 2.0, 12.0))
    solid = base.cut(pocket).Solids()[0]

    stl_path, faces, comp_fids, bbox = _mesh_to_faces(solid, tmp_path, "multibay_rack")
    in_body = fidelity._load_input(stl_path)[0]
    out, rep = A.assemble_component([], faces, bbox, comp_fids=comp_fids)
    assert rep["base"] == "outer contour"
    assert rep["outer_contour_axis"] == 0
    assert rep["transverse_bays"] == 2
    assert rep.get("interior_blind_pockets", 0) >= 1
    assert rep["manifold_bad_edges"] == 0
    assert _count_bsplines(out) == 0

    out_body = fidelity._solid_body(out)
    assert out_body["euler"] == in_body["euler"]
    vol_err = abs(out.Volume() - in_body["volume"]) / in_body["volume"]
    assert vol_err < 0.02



def test_drop_polygon_needles_removes_thin_spikes():
    """A tessellation needle whose neighbours nearly coincide is dropped,
    while a real corner of similar span is kept."""
    poly = np.array([
        [0.0, 0.0],
        [4.0, 0.0],
        [4.0, 2.0],
        [3.0, 2.0],
        [2.97, 1.2],
        [2.94, 2.0],
        [0.0, 2.0],
    ])
    cleaned = A._drop_polygon_needles(poly, width=0.25, min_tip=0.25)
    assert len(cleaned) == len(poly) - 1
    assert not np.any(np.all(np.isclose(cleaned, [2.97, 1.2]), axis=1))
    # The outer rectangle corners stay.
    for corner in ([0.0, 0.0], [4.0, 0.0], [4.0, 2.0], [0.0, 2.0]):
        assert np.any(np.all(np.isclose(cleaned, corner), axis=1))


def test_part_holder_detects_front_lip_v_notches():
    """Each of the six Part_Holder bays has one front-lip V-notch."""
    if not os.path.isfile(PART_HOLDER):
        pytest.skip("Part_Holder.stl not present")
    faces = stl_io.load_faces(PART_HOLDER)
    comp_fids = list(range(len(faces)))
    T, N = A._component_triangles(faces, comp_fids)
    areas = 0.5 * np.linalg.norm(
        np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0]), axis=1)
    cents = T.mean(axis=1)
    bays = [(5.0, 28.0), (33.0, 56.0), (61.0, 84.0),
            (89.0, 112.0), (117.0, 140.0), (145.0, 168.0)]
    found = [A._find_bay_slanted_notches(T, N, areas, cents, 0, b0, b1)
             for b0, b1 in bays]
    assert all(len(n) == 1 for n in found)
    assert all(n[0]["u_sign"] < 0 for n in found)


def test_part_holder_multibay_and_interior_pockets():
    """Part_Holder.stl should recover the X-extruded silhouette, all 6 bays,
    interior blind pockets, exact genus-12 topology, <0.5% vol error,
    both-direction deviation under 1.02 mm, and 0 BSplines."""
    if not os.path.isfile(PART_HOLDER):
        pytest.skip("Part_Holder.stl not present")
    faces = stl_io.load_faces(PART_HOLDER)
    comp_fids = list(range(len(faces)))
    T, _ = A._component_triangles(faces, comp_fids)
    V = np.unique(T.reshape(-1, 3), axis=0)
    lo, hi = V.min(axis=0), V.max(axis=0)
    bbox = tuple(float(x) for x in lo) + tuple(float(x) for x in hi)

    out, rep = A.assemble_component([], faces, bbox, comp_fids=comp_fids)
    assert rep["base"] == "outer contour"
    assert rep["outer_contour_axis"] == 0
    assert rep["transverse_bays"] == 6
    assert rep.get("interior_blind_pockets", 0) >= 12
    assert rep["manifold_bad_edges"] == 0
    assert len(out.Solids()) == 1
    assert out.isValid()
    assert _count_bsplines(out) == 0

    in_body = fidelity._load_input(PART_HOLDER)[0]
    out_body = fidelity._solid_body(out)
    assert out_body["euler"] == -22
    assert fidelity._genus(out_body) == "12"
    vol_err = abs(out.Volume() - in_body["volume"]) / in_body["volume"]
    assert vol_err < 0.005
    assert rep.get("interior_blind_pockets", 0) >= 13

    in_pts = fidelity._sample(in_body)
    out_pts = fidelity._sample(out_body)
    d_in = fidelity._distances(in_pts, out_body)
    d_out = fidelity._distances(out_pts, in_body)
    assert float(d_in.max()) < 1.02
    assert float(d_out.max()) < 1.02
