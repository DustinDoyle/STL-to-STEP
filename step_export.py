#!/usr/bin/env python3
"""step_export.py — B-Rep solid construction + STEP export for faceted meshes
(feature/planar-decimation, phase 2).

Turns a (mostly planar) triangle mesh into a validated B-Rep solid and a STEP
file in which every reducible planar patch is ONE face — over-tessellated flat
surfaces freed for CAD editing, geometry unchanged:

  1. group triangles into planar patches (decimate.group_planar_patches — the
     phase-1 engine's exact criterion: shared edge, normal agreement, every
     vertex within tol of the plane);
  2. per patch with >= MIN_PATCH_FACES triangles: ONE planar face from its
     boundary wires (outer loop + hole loops) via decimate.patch_boundary_loops
     (the engine's real loop-walking — NOT the spike's toy angle-sort), loops
     oriented outer-CCW / holes-CW in the patch plane, built with
     BRepBuilderAPI_MakeFace;
  3. every remaining triangle: one triangular face;
  4. sew all faces (BRepBuilderAPI_Sewing) -> shell -> solid;
  5. validity gates: sewing must yield exactly one shell with NO free edges,
     BRepCheck_Analyzer must accept the solid, volume must be positive;
  6. cadquery STEP export; verify_step() re-imports and compares volume
     (hard gate) + reports face counts.

A patch whose wires cannot be made into one face (e.g. a pinch point) falls
back to per-triangle faces for that patch — counted in stats; the sew/solid/
validate gates still guarantee a valid solid either way.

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
DEFAULT_REL_VOL_TOL = 1e-6         # re-import volume agreement (relative)
STEP_EXTS = (".step", ".stp")


class StepExportError(RuntimeError):
    """Raised when a mesh cannot be exported as a valid B-Rep solid."""


class StepExportResult:
    """Outcome of mesh_to_step. `solid` is the TopoDS_Solid; `stats` carries
    the audit trail (face counts, volume, fallbacks)."""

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
    n_patch_faces = n_tri_faces = n_fallback = 0

    patches = group_planar_patches(verts, tris, tol) if merge_patches else []
    for p in patches:
        if len(p) < MIN_PATCH_FACES:
            continue
        f = _patch_face(verts, tris[p])
        if f is None:
            n_fallback += 1
            for tri in tris[p]:
                faces.append(_triangle_face(verts, tri))
                n_tri_faces += 1
        else:
            faces.append(f)
            n_patch_faces += 1
        in_patch[p] = True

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
        "merge_patches": bool(merge_patches),
        "tol": tol,
    }
    return faces, stats


# --------------------------------------------------------------------------
# solid assembly + gates
# --------------------------------------------------------------------------
def build_solid(faces, sew_tol=DEFAULT_SEW_TOL):
    """Sew faces into a closed shell and make a solid. Raises StepExportError
    unless the result is a shell with no free edges and MakeSolid succeeds."""
    sew = BRepBuilderAPI_Sewing(sew_tol)
    for f in faces:
        sew.Add(f)
    sew.Perform()
    sewn = sew.SewedShape()
    if sewn.ShapeType() != TopAbs_ShapeEnum.TopAbs_SHELL:
        raise StepExportError(
            f"sewing produced {sewn.ShapeType()}, expected a shell "
            f"(free edges: {sew.NbFreeEdges()})")
    if sew.NbFreeEdges() != 0:
        raise StepExportError(
            f"sewn shell has {sew.NbFreeEdges()} free edge(s): mesh is not "
            f"closed (or has non-manifold edges)")
    mk = BRepBuilderAPI_MakeSolid(TopoDS.Shell_s(sewn))
    if not mk.IsDone():
        raise StepExportError("BRepBuilderAPI_MakeSolid failed")
    return mk.Solid()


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


def mesh_to_step(verts, tris, path, tol=DEFAULT_TOL, sew_tol=DEFAULT_SEW_TOL,
                 merge_patches=True):
    """Full pipeline: faces -> sew -> solid -> validate -> STEP export.
    Returns a StepExportResult (stats include volume + face counts)."""
    out = _check_step_path(path)
    faces, stats = build_faces(verts, tris, tol, merge_patches)
    solid = build_solid(faces, sew_tol)
    vol = validate_solid(solid)
    shp = cq.Shape.cast(solid)
    exporters.export(shp, out)
    stats.update({
        "volume": vol,
        "n_faces": len(faces),
        "path": out,
        "size_bytes": os.path.getsize(out) if os.path.exists(out) else None,
    })
    return StepExportResult(solid, stats)


def verify_step(path, solid=None, rel_vol_tol=DEFAULT_REL_VOL_TOL):
    """Re-import a STEP file and compare it. Hard gates: exactly one solid;
    if `solid` is given, its volume must match within `rel_vol_tol`.
    Returns a report dict (volume, face counts, deltas)."""
    re_imp = cq.importers.importStep(str(path))
    solids = re_imp.solids().vals()
    if len(solids) != 1:
        raise StepExportError(
            f"re-import found {len(solids)} solids, expected exactly 1")
    wrapped = solids[0].wrapped
    vol = _volume_of(wrapped)
    report = {
        "volume": vol,
        "n_faces": _count_faces(wrapped),
        "valid": bool(BRepCheck_Analyzer(wrapped).IsValid()),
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