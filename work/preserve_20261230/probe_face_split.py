"""Path-1 measurement: residual STEP face-split structure after collapse.

Question for Dustin's phase-3 decision (single-face merge for flat patches):
after sliver collapse, how many STEP faces are per-triangle fallbacks vs
merged planar patches, on the two single-component fixtures? This quantifies
the "split" cost that phase 3 would reduce, and whether the collapse changes
it (it should not -- neither fixture has slivers).

Read-only w.r.t. the repo; STEP goes to /tmp/opencode.

Usage: /home/dustin/cadrev/.venv/bin/python work/preserve_20261230/probe_face_split.py
"""
import sys
from pathlib import Path

import numpy as np
import trimesh

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import decimate as D  # noqa: E402
import step_export as SE  # noqa: E402

FIX = ROOT / "fixtures" / "stl"
FILES = ["Chair Tray.stl", "Part_Holder.stl"]


def face_structure(verts, tris, tag):
    try:
        faces, stats = SE.build_faces(verts, tris, SE.DEFAULT_TOL,
                                      merge_patches=True)
    except SE.StepExportError as exc:
        print(f"  [{tag}] build_faces refused: {exc}")
        return None
    n_patch = stats.get("n_patch_faces", 0)
    n_tri = stats.get("n_tri_faces", 0)
    n_fb = stats.get("n_patch_fallback", 0)
    print(f"  [{tag}] faces={len(faces)}  patch={n_patch}  tri={n_tri}  "
          f"fallback={n_fb}  (patches merged {n_patch} -> faces; "
          f"{n_tri} tris stay 1:1)")
    return stats


def main():
    for name in FILES:
        m = trimesh.load(str(FIX / name), force="mesh")
        verts = np.asarray(m.vertices, dtype=np.float64)
        tris = np.asarray(m.faces, dtype=np.int64)
        n_col = 0
        cv, ct, n_col = D.collapse_slivers(verts, tris)
        print(f"{name}: F={len(tris)} collapse n={n_col} -> F={len(ct)}")
        face_structure(verts, tris, "raw")
        face_structure(cv, ct, "collapsed")
        # how many triangles are interior to a merged patch (the merge win)?
        # n_patch_faces counts PATCHES; the tris they absorbed = F - n_tri.
        print()


if __name__ == "__main__":
    main()