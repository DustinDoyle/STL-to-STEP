#!/usr/bin/env python3
"""REFERENCE ONLY -- superseded by hinge.py (fixes consolidated 2026-12-24).
Kept for provenance; not part of the pipeline.

Fixes the inv-index bug in hinge.dir_hist; clusters hinge directions by
angular proximity instead of coordinate rounding (rounding splits one real axis
across neighbouring cells -- your top-3 are 0.9 deg apart, likely one family)."""
import sys
import numpy as np
from hinge import (load_faces, adjacency, hinge_dirs, perp_basis,
                   circle_fit, components, DEFAULT)


def dir_hist(UH, dec=3):
    """-> (dirs sorted by count desc, counts, inv indexing into dirs)."""
    if len(UH) == 0:
        return np.zeros((0, 3)), np.zeros(0, np.int64), np.zeros(0, np.int64)
    first = (np.abs(UH) > 1e-9).argmax(axis=1)
    s = np.take_along_axis(UH, first[:, None], axis=1).ravel()
    D = UH * np.where(s < 0, -1.0, 1.0)[:, None]
    U0, inv0 = np.unique(np.round(D, dec), axis=0, return_inverse=True)
    inv0 = np.asarray(inv0).ravel()
    cnt0 = np.bincount(inv0)
    o = np.argsort(-cnt0)
    rank = np.empty(len(o), dtype=np.int64)
    rank[o] = np.arange(len(o))
    return U0[o], cnt0[o], rank[inv0]          # <-- the fix


def merge_by_angle(dirs, counts, ang_tol_deg=0.5):
    """Greedy merge of buckets whose centres lie within ang_tol."""
    if len(dirs) == 0:
        return dirs, counts
    try:
        from scipy.spatial import cKDTree
        tree = cKDTree(dirs)
        thr = 2.0 * np.sin(np.radians(ang_tol_deg) / 2.0)
        nbrs = tree.query_ball_tree(tree, thr)
    except ImportError:
        print("  (scipy missing: skipping angular merge)")
        return dirs, counts
    order = np.argsort(-counts)
    keep, taken = [], np.zeros(len(dirs), bool)
    for i in order:
        if taken[i]:
            continue
        grp = [j for j in nbrs[i] if not taken[j]]
        taken[grp] = True
        keep.append(i)
    keep = np.array(sorted(keep))
    return dirs[keep], counts[keep]


def main(path=DEFAULT, dec=6, min_ang=0.05, ang_tol=1.0, merge=0.5, top=12):
    N, C, vids, vxyz = load_faces(path, dec)
    E = adjacency(vids)
    UH, ang, g1, g2 = hinge_dirs(N, E, min_ang)
    print(f"adjacent pairs={len(E)}  hinges>{min_ang}deg={len(UH)}")
    print("dihedral pctiles:", np.round(np.percentile(ang, [1,5,25,50,75,95,99]), 3).tolist())

    U, cnt, inv = dir_hist(UH)
    print(f"unique dirs (pre-merge)={len(U)}  top={cnt[:12].tolist()}")
    U, cnt = merge_by_angle(U, cnt, merge)
    print(f"unique dirs (post-merge {merge}deg)={len(U)}  top={cnt[:12].tolist()}")
    print(f"hinge-direction histogram {{count: n_dirs}}:",
          {int(k): int(v) for k, v in enumerate(np.bincount(cnt)) if v and k <= 12})

    for k in range(min(top, len(U))):
        if cnt[k] < 50:
            break
        a = np.array(U[k], float)
        hm = inv == k
        lab = components(len(N), np.stack([g1, g2], axis=1)[hm])
        sizes = np.bincount(lab)
        nf = int(hm.sum())
        print(f"  axis=({a[0]:+.4f},{a[1]:+.4f},{a[2]:+.4f}) hinges={nf}"
              f"  comps>=40: {int((sizes >= 40).sum())}  max_comp={int(sizes.max())}")
        for nf2, nv, R, res, rmin, rmax in __import__('hinge2', fromlist=['x']).__dict__.get('_') or []:
            pass
    print("\n(see cylfit-style patch below for per-axis radius recovery)")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else DEFAULT)
