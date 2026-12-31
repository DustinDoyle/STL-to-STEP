"""Debug the general-collapse cracks on Filament_Feeder.

Runs collapse_slivers, then locates every edge whose census count != 2 and
reports the local structure around it, plus per-collapse (removed, added)
accounting by re-deriving what each pass did.
"""
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np
import trimesh

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import decimate as D  # noqa: E402

STL = ROOT / "fixtures" / "stl" / "Filament_Feeder_Meshbody.stl"


def edge_census(tris):
    cnt = defaultdict(int)
    for f in tris:
        for a, b in ((f[0], f[1]), (f[1], f[2]), (f[2], f[0])):
            k = (int(a), int(b)) if a < b else (int(b), int(a))
            cnt[k] += 1
    return cnt


def main():
    m = trimesh.load(str(STL), force="mesh")
    verts = np.asarray(m.vertices, dtype=np.float64)
    tris = np.asarray(m.faces, dtype=np.int64)
    print(f"V={len(verts)} F={len(tris)}")

    cv, ct, n_collapsed = D.collapse_slivers(verts, tris)
    ct_list = [tuple(int(x) for x in t) for t in ct]
    print(f"collapsed={n_collapsed}  F {len(tris)}->{len(ct)}  "
          f"net={len(tris)-len(ct)}  net/2={(len(tris)-len(ct))/2:.1f}")

    cnt_in = edge_census([tuple(int(x) for x in t) for t in tris])
    cnt_out = edge_census(ct_list)
    bad_in = {k: v for k, v in cnt_in.items() if v != 2}
    bad_out = {k: v for k, v in cnt_out.items() if v != 2}
    print(f"edges!=2  in={len(bad_in)}  out={len(bad_out)}")

    # distribution of bad counts in output
    dist = defaultdict(int)
    for v in bad_out.values():
        dist[v] += 1
    print("bad-count distribution (count:num):", dict(sorted(dist.items())))

    # map output vertices back: show a few broken edges with coords
    shown = 0
    for (a, b), c in sorted(bad_out.items(), key=lambda kv: kv[1]):
        if shown >= 6:
            break
        pa, pb = cv[a], cv[b]
        L = float(np.linalg.norm(pb - pa))
        print(f"  broken edge {a}-{b} count={c} len={L:.6f}")
        shown += 1

    # Are the broken-edge endpoints T-vertices (were they collapsed)?
    # Recompute: which vertices appear in bad edges, and their degree in output
    bad_verts = set()
    for (a, b) in bad_out:
        bad_verts.add(a)
        bad_verts.add(b)
    print(f"distinct vertices on broken edges: {len(bad_verts)}")


if __name__ == "__main__":
    main()