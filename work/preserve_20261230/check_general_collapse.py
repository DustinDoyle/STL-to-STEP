"""Validate the general (degree-4/5) sliver collapse on Filament_Feeder.

Option-A follow-up (Dustin 2026-12-30): the degree-3-only merge collapsed 35 of
the 83 collinear slivers but left 48 with degree-4/5 T-vertices. This probe runs
collapse_slivers (now with the general link-collapse fallback) and confirms:
  * every collinear sliver is removed (0 degenerate-out),
  * the watertight edge census is preserved,
  * the signed volume is preserved,
  * n_slivers_collapsed counts actual collapses (not 2x net tri drop).

Usage: /home/dustin/cadrev/.venv/bin/python work/preserve_20261230/check_general_collapse.py
"""
import sys
from pathlib import Path

import numpy as np
import trimesh

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import decimate as D  # noqa: E402

STL = ROOT / "fixtures" / "stl" / "Filament_Feeder_Meshbody.stl"


def n_degenerate(verts, tris):
    if len(tris) == 0:
        return 0
    cr = np.cross(verts[tris[:, 1]] - verts[tris[:, 0]],
                  verts[tris[:, 2]] - verts[tris[:, 0]])
    return int((np.linalg.norm(cr, axis=1) <= 2.0 * D.AREA_EPS).sum())


def census_watertight(tris):
    cnt = {}
    for f in tris:
        for a, b in ((f[0], f[1]), (f[1], f[2]), (f[2], f[0])):
            k = (int(a), int(b)) if a < b else (int(b), int(a))
            cnt[k] = cnt.get(k, 0) + 1
    return all(c == 2 for c in cnt.values()), cnt


def main():
    m = trimesh.load(str(STL), force="mesh")
    verts = np.asarray(m.vertices, dtype=np.float64)
    tris = np.asarray(m.faces, dtype=np.int64)
    print(f"loaded {STL.name}: V={len(verts)} F={len(tris)}")

    # baseline degenerate census (collinear slivers) in the raw input
    geo_in = [D._sliver_geometry(verts, tris[i]) for i in range(len(tris))]
    n_sliver_in = sum(1 for g in geo_in if g is not None)
    print(f"collinear slivers in input: {n_sliver_in}")

    vol_in = D.signed_volume(verts, tris)
    wt_in, _ = census_watertight([tuple(t) for t in tris])

    cv, ct, n_collapsed = D.collapse_slivers(verts, tris)
    ct_list = [tuple(int(x) for x in t) for t in ct]

    vol_out = D.signed_volume(cv, ct)
    wt_out, cnt_out = census_watertight(ct_list)
    degen_out = n_degenerate(cv, ct)
    # residual slivers after collapse
    n_sliver_out = sum(1 for i in range(len(ct))
                       if D._sliver_geometry(cv, ct[i]) is not None)

    rel_vol = abs(vol_out - vol_in) / max(abs(vol_in), 1e-300)
    net_drop = len(tris) - len(ct)

    print("--- collapse_slivers result ---")
    print(f"  F: {len(tris)} -> {len(ct)}  (net drop {net_drop})")
    print(f"  n_collapsed (returned): {n_collapsed}")
    print(f"  expected net-drop/2:    {net_drop // 2}")
    print(f"  residual collinear slivers: {n_sliver_out}")
    print(f"  degenerate-out (any):   {degen_out}")
    print(f"  watertight in/out:      {wt_in}/{wt_out}")
    print(f"  volume in/out:          {vol_in:.9g} / {vol_out:.9g}")
    print(f"  rel_volume_delta:       {rel_vol:.3e}")

    ok = (n_sliver_out == 0 and degen_out == 0 and wt_out and
          rel_vol <= D.DEFAULT_VOL_TOL and
          n_collapsed == net_drop // 2)
    print("RESULT:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())