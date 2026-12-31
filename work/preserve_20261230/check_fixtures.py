"""Validate decimate_mesh on the 3 reducible fixtures (real meshes).
Reports tris/verts in->out, volume, watertight, merged/failed, timing.
"""
import sys
import time
sys.path.insert(0, '/home/dustin/cadrev-planar-decimation')
import numpy as np
import trimesh
import decimate as D

FIX = "/home/dustin/cadrev-planar-decimation/fixtures/stl"
FILES = ["Chair Tray.stl", "Filament_Feeder_Meshbody.stl", "Part_Holder.stl"]


def edge_census_wt(tris):
    from collections import defaultdict
    cnt = defaultdict(int)
    for f in tris:
        for a, b in ((f[0], f[1]), (f[1], f[2]), (f[2], f[0])):
            cnt[(a, b) if a < b else (b, a)] += 1
    return all(c == 2 for c in cnt.values())


for name in FILES:
    path = f"{FIX}/{name}"
    m = trimesh.load(path)
    if isinstance(m, trimesh.Scene):
        m = m.dump(concatenate=True)
    V = np.asarray(m.vertices, dtype=np.float64)
    T = np.asarray(m.faces, dtype=np.int64)
    t0 = time.time()
    try:
        res = D.decimate_mesh(V, T)
        dt = time.time() - t0
        s = res.stats
        print(f"\n{name}: {s['n_tri_in']}t/{s['n_vert_in']}v -> "
              f"{s['n_tri_out']}t/{s['n_vert_out']}v  ({dt:.1f}s)")
        print(f"  watertight {s['watertight_in']} -> {s['watertight_out']}  "
              f"vol {s['volume_in']:.4f} -> {s['volume_out']:.4f}  "
              f"reldelta {s['rel_volume_delta']:.2e}")
        print(f"  patches {s['n_patches']}  mergeable {s['n_mergeable']}  "
              f"merged {s['n_merged']}  failed {s['n_merge_failed']}")
    except Exception as e:
        dt = time.time() - t0
        print(f"\n{name}: EXCEPTION after {dt:.1f}s: {type(e).__name__}: {e}")