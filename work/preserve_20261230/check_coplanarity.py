#!/usr/bin/env python3
"""Probe: do tol-only (non-exactly-coplanar) planar patches exist in the
3 reducible fixtures? Shapes the phase-3 design — Dustin's decision:
"tol-only (non-exact) patches stay faceted on STEP export (merging a ~1-nm-
off wire into a true planar face risks sewing cracks)".

Current step_export.build_faces merges EVERY patch grouped at tol=1e-6.
If tol-only patches exist in the real corpus, that violates the decision.

Method: group each fixture at the engine default tol, then for each patch
>= 3 tris measure max |n.v - d| over the patch's OWN vertices (n, d from
patch_boundary_loops — the engine's plane of the first triangle). Buckets
report exactness; also flags union-find drift (grouped at tol but max dev
> tol, possible via chained patches). Read-only; trimesh for I/O.
"""
import os
import sys

for _v in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_v, "1")

sys.path.insert(0, "/home/dustin/cadrev-planar-decimation")
import numpy as np
import trimesh
import decimate as D

FIX = "/home/dustin/cadrev-planar-decimation/fixtures/stl"
FILES = ["Chair Tray.stl", "Filament_Feeder_Meshbody.stl", "Part_Holder.stl"]

BUCKETS = [
    ("== 0 (exact)", lambda x: x == 0.0),
    ("(0, 1e-15]", lambda x: 0.0 < x <= 1e-15),
    ("(1e-15, 1e-12]", lambda x: 1e-15 < x <= 1e-12),
    ("(1e-12, 1e-9]", lambda x: 1e-12 < x <= 1e-9),
    ("(1e-9, 1e-6]", lambda x: 1e-9 < x <= 1e-6),
    ("> 1e-6 (drift!)", lambda x: x > 1e-6),
]

for name in FILES:
    m = trimesh.load(os.path.join(FIX, name), force="mesh")
    verts = np.asarray(m.vertices, dtype=np.float64)
    tris = np.asarray(m.faces, dtype=np.int64)
    patches = D.group_planar_patches(verts, tris)
    devs = []
    for p in patches:
        if len(p) < 3:
            continue
        n, d, _loops = D.patch_boundary_loops(verts, tris[p])
        if n is None:
            continue
        pv = np.unique(tris[p])
        devs.append(float(np.abs(verts[pv] @ n - d).max()))
    devs = np.asarray(devs)
    print(f"\n{name}: {len(tris)} tris, {len(patches)} patches, "
          f"{len(devs)} with >=3 tris")
    if len(devs) == 0:
        print("  (no mergeable patches)")
        continue
    print(f"  max deviation: {devs.max():.3e} mm   "
          f"nonzero-dev patches: {int((devs > 0).sum())}/{len(devs)}")
    for label, pred in BUCKETS:
        n_hit = int(sum(1 for x in devs if pred(x)))
        if n_hit:
            print(f"    {label:>18}: {n_hit}")