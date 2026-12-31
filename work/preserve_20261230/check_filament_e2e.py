"""End-to-end check: Filament_Feeder collapse_slivers -> step_export.

Status (2026-12-30): the sliver collapse unblocks face building -- the raw
mesh is REFUSED by build_faces (83 zero-area collinear slivers) and the
collapsed mesh builds cleanly (0 degenerate refusals). However the mesh is
ONE physical part whose tessellation is split into 6 DISJOINT closed shells
(components touch at most along edges/points; vertex clouds are 0.0006-0.0048
mm apart but share no boundary curve). Sewing -- even at 0.01 mm tolerance --
yields a COMPOUND of 6 shells, so phase-2's single-shell contract cannot make
a single solid. Exporting it as one solid needs either a mesh-repair/weld step
(naive welding creates coincident-vertex degeneracies) or multi-solid export
support in step_export. That is a design decision for Dustin, recorded here.

This script therefore verifies the part that IS in scope -- 0 degenerate
refusals after collapse -- and documents the 6-shell structure.

Usage: /home/dustin/cadrev/.venv/bin/python work/preserve_20261230/check_filament_e2e.py
"""
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np
import trimesh
from OCP.BRepBuilderAPI import BRepBuilderAPI_Sewing
from OCP.TopAbs import TopAbs_ShapeEnum
from OCP.TopExp import TopExp_Explorer

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import decimate as D  # noqa: E402
import step_export as SE  # noqa: E402

STL = ROOT / "fixtures" / "stl" / "Filament_Feeder_Meshbody.stl"


def n_components(verts, tris):
    parent = {}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb

    used = sorted(set(int(v) for t in tris for v in t))
    for v in used:
        parent[v] = v
    for t in tris:
        for a, b in ((t[0], t[1]), (t[1], t[2]), (t[2], t[0])):
            union(int(a), int(b))
    comps = defaultdict(int)
    for v in used:
        comps[find(v)] += 1
    return len(comps)


def n_shells_of_compound(faces, sew_tol):
    sew = BRepBuilderAPI_Sewing(sew_tol)
    for f in faces:
        sew.Add(f)
    sew.Perform()
    sewn = sew.SewedShape()
    if sewn.ShapeType() != TopAbs_ShapeEnum.TopAbs_COMPOUND:
        return 1
    exp = TopExp_Explorer(sewn, TopAbs_ShapeEnum.TopAbs_SHELL)
    n = 0
    while exp.More():
        n += 1
        exp.Next()
    return n


def main():
    m = trimesh.load(str(STL), force="mesh")
    verts = np.asarray(m.vertices, dtype=np.float64)
    tris = np.asarray(m.faces, dtype=np.int64)
    print(f"loaded {STL.name}: V={len(verts)} F={len(tris)} "
          f"components={n_components(verts, tris)}")

    # baseline: the raw input WOULD be refused (zero-area slivers present)
    try:
        SE.build_faces(verts, tris)
        print("baseline build_faces: UNEXPECTEDLY SUCCEEDED (no refusal)")
        baseline_refused = False
    except SE.StepExportError as exc:
        print(f"baseline build_faces: refused as expected -> {exc}")
        baseline_refused = True

    cv, ct, n_collapsed = D.collapse_slivers(verts, tris)
    print(f"collapse_slivers: n_collapsed={n_collapsed} F {len(tris)}->{len(ct)}")

    # in-scope goal: 0 degenerate refusals after collapse
    try:
        faces, stats = SE.build_faces(cv, ct, SE.DEFAULT_TOL, merge_patches=True)
        degen_refusal = False
    except SE.StepExportError as exc:
        print(f"build_faces after collapse: refused -> {exc}")
        degen_refusal = True
        faces = None

    if faces is not None:
        n_shell = n_shells_of_compound(faces, SE.DEFAULT_SEW_TOL)
        print(f"build_faces after collapse: OK ({len(faces)} faces) but "
              f"sewing yields {n_shell} disjoint shells "
              f"(single-solid export blocked: 6-body part)")
    ok = (baseline_refused and n_collapsed == 83 and not degen_refusal)
    print("RESULT:", "PASS" if ok else "FAIL",
          "(0 degenerate refusals after collapse)")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())