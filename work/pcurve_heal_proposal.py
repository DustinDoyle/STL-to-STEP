"""Harness for the DEFERRED in-memory OCCT pcurve-heal proposal.

NOT collected by pytest: renamed from ``test_pcurve_heal.py`` on
2026-12-31 (Dustin's call) because the proposal it tests is deferred
(see ``work/OCCT_TOLERANCE_QUIRK.md`` Findings) and its synthetic
fixture does not reproduce the production defect. Kept for reference
and for the candidate-sequence evaluation described in
``work/pcurve_heal_candidate_20261231.md``. The xfail marker below is
dormant while the file is uncollected; it fires honestly if the file is
ever renamed back.
"""

from __future__ import annotations

import pytest
from OCP.BRep import BRep_Builder, BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve
from OCP.BRepAlgoAPI import BRepAlgoAPI_Common, BRepAlgoAPI_Cut
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepGProp import BRepGProp
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
from OCP.Geom2d import Geom2d_Line
from OCP.GProp import GProp_GProps
from OCP.gp import gp_Ax2, gp_Dir, gp_Dir2d, gp_Pnt, gp_Pnt2d
from OCP.ShapeBuild import ShapeBuild_Edge
from OCP.ShapeFix import ShapeFix_Edge, ShapeFix_Shape
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
from OCP.TopExp import TopExp, TopExp_Explorer
from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape
from OCP.TopoDS import TopoDS, TopoDS_Shape


def max_edge_tolerance(shape: TopoDS_Shape) -> float:
    """Return the maximum tolerance across all edges in the shape."""
    max_tol = 0.0
    exp = TopExp_Explorer(shape, TopAbs_EDGE)
    while exp.More():
        edge = TopoDS.Edge_s(exp.Current())
        tol = BRep_Tool.Tolerance_s(edge)
        if tol > max_tol:
            max_tol = tol
        exp.Next()
    return max_tol


def heal_bloated_pcurves_in_memory(
    shape: TopoDS_Shape,
    tol_threshold: float = 0.05,
    target_precision: float = 1e-4,
) -> TopoDS_Shape:
    """
    Replicate STEP round-trip pcurve rebuilding in memory.

    Strips stale 2D pcurves on edges whose tolerance exceeds `tol_threshold`,
    re-projects their exact 3D curves onto incident analytic faces, and
    recomputes tight edge/vertex tolerances.
    """
    edge_to_faces = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(shape, TopAbs_EDGE, TopAbs_FACE, edge_to_faces)

    sbe = ShapeBuild_Edge()
    sfe = ShapeFix_Edge()
    rebuilt_count = 0

    for idx in range(1, edge_to_faces.Extent() + 1):
        edge = TopoDS.Edge_s(edge_to_faces.FindKey(idx))
        if BRep_Tool.Degenerated_s(edge):
            continue

        tol = BRep_Tool.Tolerance_s(edge)
        if tol <= tol_threshold:
            continue

        face_list = edge_to_faces.FindFromIndex(idx)
        faces = [TopoDS.Face_s(f) for f in face_list]

        for face in faces:
            sbe.RemovePCurve(edge, face)

        sfe.FixAddCurve3d(edge)
        for face in faces:
            is_seam = BRep_Tool.IsClosed_s(edge, face)
            sfe.FixAddPCurve(edge, face, is_seam, target_precision)

        sfe.FixSameParameter(edge, target_precision)
        for face in faces:
            sfe.FixVertexTolerance(edge, face)

        rebuilt_count += 1

    if rebuilt_count == 0:
        return shape

    fixer = ShapeFix_Shape(shape)
    fixer.SetPrecision(target_precision)
    fixer.SetMaxTolerance(tol_threshold)
    fixer.Perform()
    healed = fixer.Shape()

    if BRepCheck_Analyzer(healed).IsValid() and max_edge_tolerance(healed) < max_edge_tolerance(shape):
        return healed
    return shape


def _count_faces(shape: TopoDS_Shape) -> int:
    count = 0
    exp = TopExp_Explorer(shape, TopAbs_FACE)
    while exp.More():
        count += 1
        exp.Next()
    return count


def _volume(shape: TopoDS_Shape) -> float:
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, props)
    return float(props.Mass())


def _build_corrupted_rim_box(bloat_tol: float = 0.21) -> TopoDS_Shape:
    """
    Build a 20x20x10 mm box and artificially corrupt the top-right edge
    (x=20, z=10) with a shifted 2D pcurve and bloated tolerance (~0.21 mm),
    mirroring the Chair Tray rim defect before a 1 mm quarter-cylinder cut.
    """
    box = BRepPrimAPI_MakeBox(gp_Pnt(0.0, 0.0, 0.0), 20.0, 20.0, 10.0).Shape()

    edge_to_faces = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(box, TopAbs_EDGE, TopAbs_FACE, edge_to_faces)

    builder = BRep_Builder()
    corrupted = False

    for idx in range(1, edge_to_faces.Extent() + 1):
        edge = TopoDS.Edge_s(edge_to_faces.FindKey(idx))
        v1 = TopExp.FirstVertex_s(edge)
        v2 = TopExp.LastVertex_s(edge)
        p1 = BRep_Tool.Pnt_s(v1)
        p2 = BRep_Tool.Pnt_s(v2)

        # Target the top-right edge running along Y at x=20, z=10
        if (
            abs(p1.X() - 20.0) < 1e-6
            and abs(p2.X() - 20.0) < 1e-6
            and abs(p1.Z() - 10.0) < 1e-6
            and abs(p2.Z() - 10.0) < 1e-6
        ):
            face_list = edge_to_faces.FindFromIndex(idx)
            first_face = TopoDS.Face_s(face_list.First())
            adaptor = BRepAdaptor_Curve(edge)
            first_param, last_param = (adaptor.FirstParameter(),
                                       adaptor.LastParameter())

            # Inject a shifted 2D pcurve offset by 0.20 mm in UV space
            bad_pcurve = Geom2d_Line(gp_Pnt2d(0.20, 10.0), gp_Dir2d(1.0, 0.0))
            builder.UpdateEdge(edge, bad_pcurve, first_face, bloat_tol)
            builder.Range(edge, first_face, first_param, last_param)
            builder.UpdateEdge(edge, bloat_tol)
            corrupted = True
            break

    assert corrupted, "Failed to locate target edge on synthetic box"
    return box


def _make_rim_quarter_cylinder_tool() -> TopoDS_Shape:
    """Create a 1 mm radius quarter-cylinder cutter along the x=20, z=10 edge."""
    # Intersect a 1x1x20 notch box at x=[19..20], z=[9..10] with a cylinder centered at (19, 0, 9), R=1
    notch = BRepPrimAPI_MakeBox(gp_Pnt(19.0, 0.0, 9.0), 1.0, 20.0, 1.0).Shape()
    ax = gp_Ax2(gp_Pnt(19.0, 0.0, 9.0), gp_Dir(0.0, 1.0, 0.0))
    cyl = BRepPrimAPI_MakeCylinder(ax, 1.0, 20.0).Shape()
    tool = BRepAlgoAPI_Cut(notch, cyl).Shape()
    assert BRepCheck_Analyzer(tool).IsValid()
    return tool


@pytest.mark.xfail(
    reason="Deferred 2026-12-31 (work/OCCT_TOLERANCE_QUIRK.md, Findings): "
    "with the OCP API bugs patched, the FixAddCurve3d/FixAddPCurve rebuild "
    "still leaves the real Chair Tray solid's 20 circle edges loose and the "
    "3 mm cut failing, and this synthetic fixture does not reproduce that "
    "defect. Candidate replacement sequence: "
    "work/pcurve_heal_candidate_20261231.md (not yet verified on the real solid).",
    strict=False,
)
def test_heal_bloated_pcurves_restores_tight_tolerance_and_cut() -> None:
    """Verify healing shrinks edge tolerances from >0.20 mm to <1e-3 mm and restores boolean cuts."""
    bloated_solid = _build_corrupted_rim_box(bloat_tol=0.21)
    assert max_edge_tolerance(bloated_solid) == pytest.approx(0.21, rel=1e-3)

    healed_solid = heal_bloated_pcurves_in_memory(
        bloated_solid,
        tol_threshold=0.05,
        target_precision=1e-4,
    )

    assert BRepCheck_Analyzer(healed_solid).IsValid()
    assert _count_faces(healed_solid) == 6
    assert max_edge_tolerance(healed_solid) < 1e-3

    # Verify downstream boolean intersect & cut on the healed 1 mm rim feature
    tool = _make_rim_quarter_cylinder_tool()
    common = BRepAlgoAPI_Common(healed_solid, tool).Shape()
    expected_removed = 20.0 * (1.0 - 0.25 * 3.141592653589793)  # ~4.292 mm3
    assert _volume(common) == pytest.approx(expected_removed, rel=1e-2)

    cut_res = BRepAlgoAPI_Cut(healed_solid, tool).Shape()
    assert BRepCheck_Analyzer(cut_res).IsValid()
    assert _count_faces(cut_res) == 7  # 6 box faces + 1 cylindrical fillet face
    assert _volume(cut_res) == pytest.approx(4000.0 - expected_removed, rel=1e-3)


def test_heal_bloated_pcurves_is_noop_for_clean_solid() -> None:
    """Verify solids below tol_threshold are returned untouched."""
    clean_box = BRepPrimAPI_MakeBox(gp_Pnt(0.0, 0.0, 0.0), 10.0, 10.0, 10.0).Shape()
    assert max_edge_tolerance(clean_box) < 1e-5

    result = heal_bloated_pcurves_in_memory(clean_box, tol_threshold=0.05)
    assert result.IsSame(clean_box)
