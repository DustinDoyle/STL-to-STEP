"""Catch the exact underfill: monkey-patch ear_clip during collapse_slivers and
dump the first polygon whose ear-clip output contains a zero-area triangle."""
import sys
from pathlib import Path

import numpy as np
import trimesh

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import decimate as D  # noqa: E402

STL = ROOT / "fixtures" / "stl" / "Filament_Feeder_Meshbody.stl"

ORIG_EAR = D.ear_clip
DUMPED = {"n": 0}


def wrapped_ear(poly):
    res = ORIG_EAR(poly)
    if res is not None and len(poly) >= 3:
        # check for any zero-area output triangle
        areas = [D._signed_area2([poly[i] for i in t]) for t in res]
        if any(a == 0.0 for a in areas):
            DUMPED["n"] += 1
            if DUMPED["n"] <= 2:
                print(f"\n=== zero-area ear output #{DUMPED['n']} ===")
                print(f"polygon n={len(poly)} signed_area2={D._signed_area2(poly):.6g}")
                for k, p in enumerate(poly):
                    print(f"  v{k}: ({p[0]:.6f}, {p[1]:.6f})")
                print(f"output tris={res}")
                print(f"tri signed areas={areas}")
    return res


def main():
    m = trimesh.load(str(STL), force="mesh")
    verts = np.asarray(m.vertices, dtype=np.float64)
    tris = np.asarray(m.faces, dtype=np.int64)

    D.ear_clip = wrapped_ear
    try:
        cv, ct, n = D.collapse_slivers(verts, tris)
    finally:
        D.ear_clip = ORIG_EAR
    print(f"\ncollapses={n}, zero-area-ear dumps={DUMPED['n']}")


if __name__ == "__main__":
    main()