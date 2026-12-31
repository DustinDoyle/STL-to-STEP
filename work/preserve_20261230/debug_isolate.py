"""Isolate the crack source: run collapse with the general link-collapse
DISABLED (monkey-patched to return None). If degree-3-only is watertight, the
bug is in _collapse_vertex_link; if not, it predates the general path."""
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np
import trimesh

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import decimate as D  # noqa: E402

STL = ROOT / "fixtures" / "stl" / "Filament_Feeder_Meshbody.stl"


def census(tris):
    cnt = defaultdict(int)
    for f in tris:
        for a, b in ((f[0], f[1]), (f[1], f[2]), (f[2], f[0])):
            k = (int(a), int(b)) if a < b else (int(b), int(a))
            cnt[k] += 1
    return cnt


def report(tag, verts, tris):
    cnt = census([tuple(int(x) for x in t) for t in tris])
    bad = {k: v for k, v in cnt.items() if v != 2}
    vol = D.signed_volume(verts, tris)
    degen = D._n_degenerate if hasattr(D, "_n_degenerate") else None
    print(f"[{tag}] F={len(tris)} edges!=2={len(bad)} vol={vol:.6f}")
    return len(bad)


def main():
    m = trimesh.load(str(STL), force="mesh")
    verts = np.asarray(m.vertices, dtype=np.float64)
    tris = np.asarray(m.faces, dtype=np.int64)

    # baseline
    report("input", verts, tris)

    # degree-3 only (general disabled)
    orig = D._collapse_vertex_link
    D._collapse_vertex_link = lambda *a, **k: None
    try:
        cv, ct, n = D.collapse_slivers(verts, tris)
    finally:
        D._collapse_vertex_link = orig
    report("degree3-only", cv, ct)
    print(f"  degree-3-only collapsed={n} residual_slivers="
          f"{sum(1 for i in range(len(ct)) if D._sliver_geometry(cv, ct[i]) is not None)}")

    # full (general enabled)
    cv2, ct2, n2 = D.collapse_slivers(verts, tris)
    report("full", cv2, ct2)
    print(f"  full collapsed={n2}")


if __name__ == "__main__":
    main()