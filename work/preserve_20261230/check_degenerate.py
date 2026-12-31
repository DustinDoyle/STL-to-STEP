#!/usr/bin/env python3
"""Probe: dissect the degenerate triangles in a real fixture.

step_export refuses any tri with cross-norm <= AREA_EPS (1e-12). The decimate
engine keeps input degeneracies verbatim ("user's data"). Filament_Feeder has
83 of them, so the pipeline (decimate -> step_export) is blocked on it.

This probe answers, for the degenerate set:
  1. structure: coincident-vertex pairs vs collinear-but-distinct vs all-coincident
  2. edge census: are the degenerate tris' edges shared (watertight) or boundary?
  3. removability: does the mesh stay watertight if we DROP the degenerate tris?
  4. volume contribution: should be ~0 (zero-area), confirming shape-safety.
Read-only; trimesh for I/O.
"""
import os
import sys

for _v in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_v, "1")

sys.path.insert(0, "/home/dustin/cadrev-planar-decimation")
import numpy as np
import trimesh
import decimate as D
from decimate import AREA_EPS

FIX = "/home/dustin/cadrev-planar-decimation/fixtures/stl"
FILES = sys.argv[1:] or ["Filament_Feeder_Meshbody.stl"]


def census(tris):
    from collections import defaultdict
    cnt = defaultdict(int)
    for f in tris:
        for a, b in ((f[0], f[1]), (f[1], f[2]), (f[2], f[0])):
            k = (int(a), int(b)) if a < b else (int(b), int(a))
            cnt[k] += 1
    return cnt


for name in FILES:
    m = trimesh.load(os.path.join(FIX, name), force="mesh")
    V = np.asarray(m.vertices, dtype=np.float64)
    T = np.asarray(m.faces, dtype=np.int64)
    v0, v1, v2 = V[T[:, 0]], V[T[:, 1]], V[T[:, 2]]
    cr = np.cross(v1 - v0, v2 - v0)
    norm = np.linalg.norm(cr, axis=1)
    deg = norm <= AREA_EPS

    print(f"\n=== {name}: {len(T)} tris, {deg.sum()} degenerate ===")

    # 1. structure of each degenerate tri
    n_coincide = n_collinear = n_allcoin = 0
    for fi in np.where(deg)[0]:
        a, b, c = T[fi]
        pa, pb, pc = V[a], V[b], V[c]
        d_ab = np.linalg.norm(pa - pb)
        d_bc = np.linalg.norm(pb - pc)
        d_ca = np.linalg.norm(pc - pa)
        if d_ab <= AREA_EPS ** 0.5 or d_bc <= AREA_EPS ** 0.5 or d_ca <= AREA_EPS ** 0.5:
            n_coincide += 1
        else:
            n_collinear += 1
    print(f"  coincident-vertex tris: {n_coincide}, collinear-distinct: {n_collinear}")

    # sample a few
    print("  sample degenerate tris (idx, verts, edge lengths):")
    for fi in list(np.where(deg)[0])[:6]:
        a, b, c = T[fi]
        lens = sorted([np.linalg.norm(V[a]-V[b]), np.linalg.norm(V[b]-V[c]),
                       np.linalg.norm(V[c]-V[a])])
        print(f"    {fi}: ({a},{b},{c}) lens={[f'{x:.3e}' for x in lens]}")

    # 2/3. removability: drop degenerate tris, re-check watertight
    keep = T[~deg]
    cnt_all = census(T)
    cnt_keep = census(keep)
    wt_all = all(x == 2 for x in cnt_all.values())
    wt_keep = all(x == 2 for x in cnt_keep.values())
    print(f"  watertight WITH degens: {wt_all};  after DROPPING degens: {wt_keep}")

    # edges that become boundary/odd after dropping
    odd_after = {k: v for k, v in cnt_keep.items() if v != 2}
    print(f"  non-2-count edges after drop: {len(odd_after)}")
    if odd_after:
        sample = list(odd_after.items())[:8]
        for k, v in sample:
            print(f"    edge {k}: count {v} (was {cnt_all.get(k)})")

    # 4. volume contribution of the degenerate set
    vol_all = D.signed_volume(V, T)
    vol_keep = D.signed_volume(V, keep)
    print(f"  volume all={vol_all:.9f} keep={vol_keep:.9f} "
          f"diff={vol_all - vol_keep:.3e}")