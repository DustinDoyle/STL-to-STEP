"""Log every successful general collapse: link degree vs refill triangle count.
A complete ear-clip refill of a d-gon link yields exactly d-2 triangles. Any
collapse where len(addition) != degree-2 underfills the hole -> cracks."""
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np
import trimesh

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import decimate as D  # noqa: E402

STL = ROOT / "fixtures" / "stl" / "Filament_Feeder_Meshbody.stl"

LOG = []
ORIG = D._collapse_vertex_link


def wrapped(verts, tris, ti, vert_to_tris, removed):
    res = ORIG(verts, tris, ti, vert_to_tris, removed)
    if res is not None:
        rem, add = res
        # recover the T-vertex + link degree from the removed set
        geo = D._sliver_geometry(verts, tris[ti])
        b = geo[1]
        deg = len(vert_to_tris[b])
        LOG.append((ti, b, deg, len(rem), len(add), deg - 2))
    return res


def main():
    m = trimesh.load(str(STL), force="mesh")
    verts = np.asarray(m.vertices, dtype=np.float64)
    tris = np.asarray(m.faces, dtype=np.int64)

    D._collapse_vertex_link = wrapped
    try:
        cv, ct, n = D.collapse_slivers(verts, tris)
    finally:
        D._collapse_vertex_link = ORIG

    print(f"total collapses={n}, general collapses logged={len(LOG)}")
    incomplete = [e for e in LOG if e[4] != e[5]]
    print(f"incomplete refills: {len(incomplete)}")
    print("  (ti, b, degree, removed, added, expected)")
    for e in LOG[:20]:
        flag = "" if e[4] == e[5] else "  <-- UNDERFILL"
        print(f"  {e}{flag}")
    if incomplete:
        print(f"\n... {len(incomplete)} incomplete; first few:")
        for e in incomplete[:10]:
            print(f"  {e}")

    # degree histogram
    dh = defaultdict(int)
    for e in LOG:
        dh[e[2]] += 1
    print("link-degree histogram:", dict(sorted(dh.items())))


if __name__ == "__main__":
    main()