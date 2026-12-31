#!/usr/bin/env python3
"""Probe: run phase-2 step_export on a REAL reducible fixture.

Question: does step_export.build_faces gracefully absorb tol-only /
drift patches (per-triangle fallback), or do they break face building /
sewing? Dustin's decision — tol-only patches stay faceted on STEP export —
predicts the fallback SHOULD catch them. Stats (n_patch_fallback, volumes,
round-trip) show whether phase 2 is corpus-robust as-is or whether phase 3
must add an exact-coplanarity filter BEFORE face building.

Read-only w.r.t. the repo; STEP goes to /tmp/opencode.
"""
import os
import sys
import time

for _v in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_v, "1")

sys.path.insert(0, "/home/dustin/cadrev-planar-decimation")
import numpy as np
import trimesh
import step_export as S

FIX = "/home/dustin/cadrev-planar-decimation/fixtures/stl"
OUT = "/tmp/opencode/real_fixture_step"
os.makedirs(OUT, exist_ok=True)

FILES = sys.argv[1:] or [
    "Chair Tray.stl",
    "Filament_Feeder_Meshbody.stl",
    "Part_Holder.stl",
]

for name in FILES:
    m = trimesh.load(os.path.join(FIX, name), force="mesh")
    verts = np.asarray(m.vertices, dtype=np.float64)
    tris = np.asarray(m.faces, dtype=np.int64)
    t0 = time.time()
    try:
        res = S.mesh_to_step(verts, tris, os.path.join(OUT, name.replace(".stl", ".step")))
        st = res.stats
        dt = time.time() - t0
        print(f"\n{name}: {len(tris)} tris -> {dt:.1f}s")
        print(f"  patch faces: {st['n_patch_faces']}, tri faces: {st['n_tri_faces']}, "
              f"fallbacks: {st['n_patch_fallback']}")
        print(f"  volume: {st['volume']:.6f} (mesh {m.volume:.6f})")
        rep = S.verify_step(st["path"], solid=res.solid)
        print(f"  round-trip: valid={rep['valid']} faces={rep['n_faces']} "
              f"rel_delta={rep['rel_volume_delta']:.3e}")
    except Exception as exc:  # noqa: BLE001 - probe reports everything
        print(f"\n{name}: FAILED after {time.time() - t0:.1f}s: "
              f"{type(exc).__name__}: {exc}")