#!/usr/bin/env python3
"""step_export.py — B-Rep solid construction + STEP export for faceted meshes
(feature/planar-decimation, phase 2).

Turns a (mostly planar) triangle mesh into a validated B-Rep solid and a STEP
file in which every reducible planar patch is ONE face — over-tessellated flat
surfaces freed for CAD editing, geometry unchanged.  Precondition: the input
must be a CLOSED 2-MANIFOLD (every undirected edge shared by exactly two
triangles); open or non-manifold meshes (boundary edges, or two surfaces
touching along an edge — e.g. Spring Winder Top's stray sliver) are declined
up front, since no clean solid can be sewn from broken topology.

  1. group triangles into planar patches (decimate.group_planar_patches — the
     phase-1 engine's exact criterion: shared edge, normal agreement, every
     vertex within tol of the plane);
  2. per patch with >= MIN_PATCH_FACES triangles that is EXACTLY coplanar
     (phase-3 gate: every patch vertex within EXACT_COPLANAR_TOL of the
     patch's reference plane — Dustin's decision that tol-only patches stay
     faceted): ONE planar face from its boundary wires (outer loop + hole
     loops) via decimate.patch_boundary_loops (the engine's real loop-walking
     — NOT the spike's toy angle-sort), loops oriented outer-CCW / holes-CW
     in the patch plane, built with BRepBuilderAPI_MakeFace;
  3. every remaining triangle: one triangular face;
  4. sew all faces (BRepBuilderAPI_Sewing) -> closed shell(s) -> solid(s):
     one closed shell -> one solid; a compound of N closed shells -> N solids
     exported as ONE STEP compound (multi-component parts such as
     Filament_Feeder's 6 disjoint shells);
  5. validity gates: sewing must yield NO free edges and only closed shells,
     BRepCheck_Analyzer must accept every solid (an invalid solid is offered
     to ShapeFix_Solid, accepted only if repaired-valid AND volume-unchanged
     within MAX_REPAIR_REL_VOL), every volume positive;
  6. cadquery STEP export; verify_step() re-imports and compares the total
     volume against the expected solid count (hard gates) + reports faces.

A patch whose wires cannot be made into one face (e.g. a pinch point), or
whose built face BRepCheck rejects (pinched/needle wires), falls back to
per-triangle faces for that patch — counted in stats; the sew/solid/validate
gates still guarantee a valid solid either way.

Pure addition: numpy + OCP/cadquery (both already in the venv). No new deps.
Mesh I/O and mesh-level decimation stay in stl_io.py / decimate.py; this
module maps (verts, tris) -> solid -> .step file. Decimation is orthogonal to
STEP output (patch faces do not depend on how finely the patch is tessellated)
— the two are composed by the CLI (phase 4), not here.

Provenance: work/step_spike.py (commit 79d72a0) de-risked this pipeline
end-to-end on a subdivided box (sew -> solid -> BRepCheck -> STEP -> re-import,
exact volume); this module replaces the spike's toy grouping/loop-walking with
the real engine and adds the gates, stats and verification.
"""
from __future__ import annotations

import os

import numpy as np

from OCP.BRepBuilderAPI import (
    BRepBuilderAPI_MakeFace,
    BRepBuilderAPI_MakePolygon,
    BRepBuilderAPI_MakeSolid,
    BRepBuilderAPI_Sewing,
)
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepGProp import BRepGProp
from OCP.GProp import GProp_GProps
from OCP.ShapeFix import ShapeFix_Solid
from OCP.TopAbs import TopAbs_ShapeEnum
from OCP.TopExp import TopExp_Explorer
from OCP.TopoDS import TopoDS
from OCP.gp import gp_Ax3, gp_Dir, gp_Pln, gp_Pnt

import cadquery as cq
from cadquery import exporters

from decimate import (
    AREA_EPS,
    DEFAULT_TOL,
    _plane_basis,
    _project,
    _signed_area2,
    group_planar_patches,
    patch_boundary_loops,
)

# --------------------------------------------------------------------------
# defaults
# --------------------------------------------------------------------------
DEFAULT_SEW_TOL = 1e-6             # sewing coincidence tolerance (mm)
MIN_PATCH_FACES = 2                # patches with < this many tris stay per-tri
EXACT_COPLANAR_TOL = 1e-12         # phase-3 merge gate (mm): a patch becomes
                                   # ONE face only if every one of its vertices
                                   # lies within this of the patch's reference
                                   # plane (float-noise epsilon). Tol-only
                                   # (non-exactly-coplanar) patches stay faceted
                                   # — Dustin's decision (see
                                   # work/preserve_20261230/FINDINGS_coplanarity_
                                   # 20261230.md).
DEFAULT_REL_VOL_TOL = 1e-6         # re-import volume agreement (relative)
MAX_REPAIR_REL_VOL = 1e-6          # ShapeFix may not move a solid's volume by
                                   # more than this (relative) — a repair that
                                   # changes volume this much means the sewn
                                   # solid was materially wrong, so we decline
                                   # rather than export repaired geometry
STEP_EXTS = (".step", ".stp")


class StepExportError(RuntimeError):
    """Raised when a mesh cannot be exported as a valid B-Rep solid."""


class StepExportResult:
    """Outcome of mesh_to_step. `solid` is the exported TopoDS shape (a
    TopoDS_Solid for single-shell parts, a TopoDS_Compound of solids for
    multi-shell parts); `stats` carries the audit trail (face counts, total
    volume, n_solids, fallbacks)."""

    __slots__ = ("solid", "stats")

    def __init__(self, solid, stats):
        self.solid = solid
        self.stats = stats


# --------------------------------------------------------------------------
# small shape helpers
# --------------------------------------------------------------------------
def _volume_of(shape) -> float:
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, props)
    return float(props.Mass())


def _count_faces(shape) -> int:
    exp = TopExp_Explorer(shape, TopAbs_ShapeEnum.TopAbs_FACE)
    n = 0
    while exp.More():
        n += 1
        exp.Next()
    return n


def _pnt(p) -> gp_Pnt:
    return gp_Pnt(float(p[0]), float(p[1]), float(p[2]))


# --------------------------------------------------------------------------
# face construction
# --------------------------------------------------------------------------
def _wire_from_pts(pts):
    """Closed wire through 3D points (>= 3, no duplicate consecutive pts)."""
    if len(pts) < 3:
        raise StepExportError("wire loop has < 3 points")
    poly = BRepBuilderAPI_MakePolygon()
    for p in pts:
        poly.Add(_pnt(p))
    poly.Close()
    return poly.Wire()


def _patch_wire_points(verts, loops, e1, e2):
    """(outer_pts, [hole_pts, ...]) as lists of 3D tuples, oriented
    outer-CCW / holes-CW in the (e1, e2) plane basis — the same convention as
    decimate._orient_loops. The largest-|area| loop is the outer one."""
    loops2d = [_project(verts, lp, e1, e2) for lp in loops]
    areas = [_signed_area2(lp) for lp in loops2d]
    outer_k = int(np.argmax(np.abs(np.asarray(areas))))

    def as_pts(lp, flip):
        ids = [int(v) for v in (lp[::-1] if flip else lp)]
        return [tuple(float(c) for c in verts[v]) for v in ids]

    outer = as_pts(loops[outer_k], areas[outer_k] < 0)
    holes = [as_pts(loops[k], areas[k] > 0)
             for k in range(len(loops)) if k != outer_k]
    return outer, holes


def _patch_max_deviation(verts, patch_tris):
    """Max |n.v - d| over a patch's OWN vertices, where (n, d) is the plane of
    the patch's FIRST triangle — the engine's reference plane, the same one
    group_planar_patches' global gate and patch_boundary_loops use. Returns
    None for a degenerate reference triangle. This is the phase-3 exact-
    coplanarity measure: dev == 0 (or <= EXACT_COPLANAR_TOL) means the patch
    is safe to merge into ONE face; larger drift stays faceted."""
    f0 = patch_tris[0]
    v0, v1, v2 = verts[int(f0[0])], verts[int(f0[1])], verts[int(f0[2])]
    n = np.cross(v1 - v0, v2 - v0)
    ln = np.linalg.norm(n)
    if ln <= AREA_EPS:
        return None
    n = n / ln
    d = float(n @ v0)
    pv = np.unique(patch_tris)
    return float(np.abs(verts[pv] @ n - d).max())


def _patch_face(verts, patch_tris):
    """One planar face for a patch, or None if its loops cannot be made into
    one (caller then falls back to per-triangle faces for the patch)."""
    n, d, loops = patch_boundary_loops(verts, patch_tris)
    if n is None or not loops:
        return None
    e1, e2 = _plane_basis(n)
    outer, holes = _patch_wire_points(verts, loops, e1, e2)
    # plane through the point n*d (nearest the origin), normal n
    plane = gp_Pln(gp_Ax3(_pnt(n * d),
                          gp_Dir(float(n[0]), float(n[1]), float(n[2]))))
    try:
        mk = BRepBuilderAPI_MakeFace(plane, _wire_from_pts(outer))
        for hole in holes:
            mk.Add(_wire_from_pts(hole))
    except StepExportError:
        return None
    if not mk.IsDone():
        return None
    return mk.Face()


def _triangle_face(verts, tri):
    pts = [tuple(float(c) for c in verts[int(v)]) for v in tri]
    mk = BRepBuilderAPI_MakeFace(_wire_from_pts(pts))
    if not mk.IsDone():
        raise StepExportError(f"degenerate triangle face: {tri}")
    return mk.Face()


def build_faces(verts, tris, tol=DEFAULT_TOL, merge_patches=True):
    """(faces, stats): one TopoDS_Face per planar patch (merge_patches=True and
    patch size >= MIN_PATCH_FACES) plus one per remaining triangle. Degenerate
    input triangles are refused (they cannot become valid faces)."""
    verts = np.asarray(verts, dtype=np.float64)
    tris = np.asarray(tris, dtype=np.int64)
    if len(tris) == 0:
        raise StepExportError("empty mesh")

    v0, v1, v2 = verts[tris[:, 0]], verts[tris[:, 1]], verts[tris[:, 2]]
    deg = np.linalg.norm(np.cross(v1 - v0, v2 - v0), axis=1) <= AREA_EPS
    if bool(deg.any()):
        raise StepExportError(
            f"{int(deg.sum())} degenerate triangle(s) cannot be exported")

    in_patch = np.zeros(len(tris), dtype=bool)
    faces = []
    n_patch_faces = n_tri_faces = n_fallback = n_tol_only = n_invalid = 0

    patches = group_planar_patches(verts, tris, tol) if merge_patches else []
    for p in patches:
        if len(p) < MIN_PATCH_FACES:
            continue
        in_patch[p] = True
        # phase-3 gate: only EXACTLY-coplanar patches become ONE face; a
        # tol-only patch (drift up to 2*tol from its reference plane) stays
        # faceted — merging marginal faces is not worth the risk
        dev = _patch_max_deviation(verts, tris[p])
        if dev is None or dev > EXACT_COPLANAR_TOL:
            n_tol_only += 1
            for tri in tris[p]:
                faces.append(_triangle_face(verts, tri))
                n_tri_faces += 1
            continue
        f = _patch_face(verts, tris[p])
        if f is None or not BRepCheck_Analyzer(f).IsValid():
            # loops could not be made into one face, or the built face is
            # rejected (pinched/needle wires sew fine as tris but fail
            # BRepCheck as a face) — fall back to per-triangle faces
            n_fallback += 1
            if f is not None:
                n_invalid += 1
            for tri in tris[p]:
                faces.append(_triangle_face(verts, tri))
                n_tri_faces += 1
        else:
            faces.append(f)
            n_patch_faces += 1

    for fi in range(len(tris)):
        if not in_patch[fi]:
            faces.append(_triangle_face(verts, tris[fi]))
            n_tri_faces += 1

    stats = {
        "n_patches": len(patches),
        "n_patch_faces": n_patch_faces,
        "n_tri_faces": n_tri_faces,
        "n_faces": len(faces),
        "n_patch_fallback": n_fallback,
        "n_patch_invalid": n_invalid,
        "n_tol_only_faceted": n_tol_only,
        "merge_patches": bool(merge_patches),
        "tol": tol,
    }
    return faces, stats


# --------------------------------------------------------------------------
# solid assembly + gates
# --------------------------------------------------------------------------
def build_solids(faces, sew_tol=DEFAULT_SEW_TOL):
    """Sew faces into closed shell(s) and make ONE solid per shell.

    A single closed shell yields [solid] (the single-solid case).  A sewing
    compound whose every face belongs to a closed shell yields one solid per
    shell — multi-component parts (e.g. Filament_Feeder's 6 disjoint closed
    shells) export as a compound of solids instead of being refused.  An
    invalid solid is offered to ShapeFix_Solid, accepted only if the repaired
    solid is valid AND its volume is unchanged within MAX_REPAIR_REL_VOL.
    Raises StepExportError on free edges, stray (non-shell) geometry,
    MakeSolid failure, or an unrepairable / volume-changing repair.
    Returns (list of TopoDS solids, n_solids_repaired).
    """
    sew = BRepBuilderAPI_Sewing(sew_tol)
    for f in faces:
        sew.Add(f)
    sew.Perform()
    sewn = sew.SewedShape()
    if sew.NbFreeEdges() != 0:
        raise StepExportError(
            f"sewn shape has {sew.NbFreeEdges()} free edge(s): mesh is not "
            f"closed (or has non-manifold edges)")
    st = sewn.ShapeType()
    if st == TopAbs_ShapeEnum.TopAbs_SHELL:
        shells = [TopoDS.Shell_s(sewn)]
    elif st == TopAbs_ShapeEnum.TopAbs_COMPOUND:
        exp = TopExp_Explorer(sewn, TopAbs_ShapeEnum.TopAbs_SHELL)
        shells = []
        while exp.More():
            shells.append(TopoDS.Shell_s(exp.Current()))
            exp.Next()
        if not shells:
            raise StepExportError(
                "sewing produced a compound with no shells")
        # every face of the compound must belong to one of the shells —
        # catches stray faces/geometry outside the closed shells
        if _count_faces(sewn) != sum(_count_faces(s) for s in shells):
            raise StepExportError(
                "sewing produced stray geometry outside the closed shells")
    else:
        raise StepExportError(
            f"sewing produced {st}, expected a shell or a compound of "
            f"closed shells (free edges: {sew.NbFreeEdges()})")
    solids = []
    n_repaired = 0
    for sh in shells:
        mk = BRepBuilderAPI_MakeSolid(sh)
        if not mk.IsDone():
            raise StepExportError("BRepBuilderAPI_MakeSolid failed")
        sol = mk.Solid()
        if not BRepCheck_Analyzer(sol).IsValid():
            # A sewn solid can be BRepCheck-invalid even though every face /
            # wire / edge / vertex passes (pinched merged-patch wires that
            # sew closed but leave a degenerate solid-level configuration —
            # seen on Filament_Feeder's largest shell).  ShapeFix_Solid is
            # the standard OCCT repair; accept it ONLY if the result is valid
            # AND its volume is unchanged within MAX_REPAIR_REL_VOL (a repair
            # that moves volume materially means the sewn solid was wrong, so
            # we decline rather than export repaired geometry).
            sf = ShapeFix_Solid(sol)
            sf.Perform()
            fixed = sf.Solid()
            if not BRepCheck_Analyzer(fixed).IsValid():
                raise StepExportError(
                    "BRepCheck_Analyzer rejected the solid and ShapeFix "
                    "could not repair it")
            v0, v1 = _volume_of(sol), _volume_of(fixed)
            if abs(v1 - v0) > MAX_REPAIR_REL_VOL * max(abs(v0), 1e-12):
                raise StepExportError(
                    "ShapeFix changed the solid's volume beyond "
                    f"{MAX_REPAIR_REL_VOL:.0e} (relative) — refusing "
                    "repaired geometry")
            n_repaired += 1
            sol = fixed
        solids.append(sol)
    return solids, n_repaired


def build_solid(faces, sew_tol=DEFAULT_SEW_TOL):
    """Sew faces into ONE closed shell and make a solid (single-shell
    contract).  Raises StepExportError unless the result is a single closed
    shell with no free edges; multi-shell results are refused here — use
    build_solids / mesh_to_step, which export multi-shell parts as solid
    compounds."""
    solids, _ = build_solids(faces, sew_tol)
    if len(solids) != 1:
        raise StepExportError(
            f"sewing produced {len(solids)} solids, expected exactly 1 "
            f"(multi-shell mesh; use build_solids/mesh_to_step)")
    return solids[0]


def validate_solid(solid):
    """BRepCheck_Analyzer + positive-finite-volume gate. Returns the volume."""
    ana = BRepCheck_Analyzer(solid)
    if not ana.IsValid():
        raise StepExportError("BRepCheck_Analyzer rejected the solid")
    vol = _volume_of(solid)
    if not (vol > 0.0) or not np.isfinite(vol):
        raise StepExportError(
            f"solid volume is not positive/finite: {vol!r} "
            f"(check mesh orientation, e.g. stl_io.orient_faces)")
    return vol


# --------------------------------------------------------------------------
# export + verification
# --------------------------------------------------------------------------
def _check_step_path(path):
    out = str(path)
    if not out.lower().endswith(STEP_EXTS):
        raise StepExportError(
            f"output path must end in one of {STEP_EXTS}, got: {path!r}")
    return out


def _assert_closed_manifold(tris):
    """Input gate: a B-Rep solid can only be built faithfully from a CLOSED
    2-MANIFOLD mesh — every undirected edge shared by exactly two triangles.
    A boundary edge (count 1) means the mesh is open; a count > 2 means
    non-manifold contact (two surfaces meeting along an edge — e.g. Spring
    Winder Top's stray needle sliver touching the body).  Either way sewing
    cannot yield a clean solid, so we decline here rather than export a solid
    built on broken topology.  Raises StepExportError."""
    tris = np.asarray(tris)
    if len(tris) == 0:
        return
    e = np.vstack([tris[:, [0, 1]], tris[:, [1, 2]], tris[:, [2, 0]]])
    e = np.sort(e, axis=1)
    _, counts = np.unique(e, axis=0, return_counts=True)
    bad = counts[counts != 2]
    if bad.size:
        raise StepExportError(
            f"input mesh is not a closed 2-manifold: {int(bad.size)} edge(s) "
            f"not shared by exactly 2 faces (open mesh or non-manifold "
            f"contact); STEP export declined")


def mesh_to_step(verts, tris, path, tol=DEFAULT_TOL, sew_tol=DEFAULT_SEW_TOL,
                 merge_patches=True):
    """Full pipeline: manifold gate -> faces -> sew -> solid(s) -> validate ->
    STEP export.  The input must be a closed 2-manifold (every edge shared by
    exactly two triangles); open or non-manifold meshes are declined up front.
    One closed shell exports as one solid; N closed shells export as N solids
    in a single STEP compound (multi-component parts).  Returns a
    StepExportResult (stats include total volume + face counts + n_solids +
    n_solids_repaired)."""
    out = _check_step_path(path)
    _assert_closed_manifold(tris)
    faces, stats = build_faces(verts, tris, tol, merge_patches)
    solids, n_repaired = build_solids(faces, sew_tol)
    vols = [validate_solid(s) for s in solids]
    vol = float(sum(vols))
    if len(solids) == 1:
        exported = solids[0]
        shape = cq.Shape.cast(exported)
    else:
        shape = cq.Compound.makeCompound([cq.Shape.cast(s) for s in solids])
        exported = shape.wrapped
    exporters.export(shape, out)
    stats.update({
        "volume": vol,
        "n_solids": len(solids),
        "n_solids_repaired": n_repaired,
        "n_faces": len(faces),
        "path": out,
        "size_bytes": os.path.getsize(out) if os.path.exists(out) else None,
    })
    return StepExportResult(exported, stats)


def verify_step(path, solid=None, expected_solids=1,
                rel_vol_tol=DEFAULT_REL_VOL_TOL):
    """Re-import a STEP file and compare it. Hard gates: the re-import must
    contain exactly `expected_solids` solids; if `solid` is given (a TopoDS
    Solid or Compound), its total volume must match the re-imported total
    within `rel_vol_tol`.  Returns a report dict (volume, n_solids, face
    counts, validity, deltas)."""
    re_imp = cq.importers.importStep(str(path))
    solids = re_imp.solids().vals()
    if len(solids) != expected_solids:
        raise StepExportError(
            f"re-import found {len(solids)} solids, expected {expected_solids}")
    vol = sum(_volume_of(s.wrapped) for s in solids)
    report = {
        "volume": vol,
        "n_solids": len(solids),
        "n_faces": sum(_count_faces(s.wrapped) for s in solids),
        "valid": all(bool(BRepCheck_Analyzer(s.wrapped).IsValid())
                     for s in solids),
    }
    if solid is not None:
        v0 = _volume_of(solid)
        report["volume_delta"] = abs(vol - v0)
        report["rel_volume_delta"] = abs(vol - v0) / max(abs(v0), 1e-12)
        if report["rel_volume_delta"] > rel_vol_tol:
            raise StepExportError(
                "STEP round-trip volume mismatch: "
                f"{report['rel_volume_delta']:.3e} > {rel_vol_tol:.3e}")
    return report