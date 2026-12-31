"""Probe: does vertex welding close Filament_Feeder's hairline gaps?

The raw mesh is ONE physical part split into 6 mesh components by tessellation
mismatches along patch boundaries (gaps 0.0006-0.0048 mm). Welding vertices
within `tol` should (a) join the components, (b) not create degeneracies,
(c) keep the census watertight, (d) let step_export sew a single shell.

Usage: /home/dustin/cadrev/.venv/bin/python work/preserve_20261230/probe_weld_feeder.py
"""
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np
import trimesh
from scipy.spatial import cKDTree

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import decimate as D  # noqa: E402
import step_export as SE  # noqa: E402

STL = ROOT / "fixtures" / "stl" / "Filament_Feeder_Meshbody.stl"


def n_components(verts, tris):
    parent = {}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb

    used = sorted(set(int(v) for t in tris for v in t))
    for v in used:
        parent[v] = v
    for t in tris:
        for a, b in ((t[0], t[1]), (t[1], t[2]), (t[2], t[0])):
            union(int(a), int(b))
    comps = defaultdict(int)
    for v in used:
        comps[find(v)] += 1
    return len(comps)


def census_watertight(tris):
    cnt = defaultdict(int)
    for t in tris:
        for a, b in ((t[0], t[1]), (t[1], t[2]), (t[2], t[0])):
            k = (min(int(a), int(b)), max(int(a), int(b)))
            cnt[k] += 1
    return all(c == 2 for c in cnt.values())


def n_degen(verts, tris):
    if len(tris) == 0:
        return 0
    cr = np.cross(verts[tris[:, 1]] - verts[tris[:, 0]],
                  verts[tris[:, 2]] - verts[tris[:, 0]])
    return int((np.linalg.norm(cr, axis=1) <= 2.0 * D.AREA_EPS).sum())


def weld(verts, tris, tol):
    """Snap vertices within `tol` (union-find clusters -> centroid). Returns
    (new_verts, new_tris, n_welded, n_coincident_tris_created)."""
    verts = np.asarray(verts, dtype=np.float64)
    tris = np.asarray(tris, dtype=np.int64)
    used = sorted(set(int(v) for t in tris for v in t))
    parent = {v: v for v in used}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb

    P = verts[used]
    tree = cKDTree(P)
    pairs = tree.query_pairs(tol, output_type="ndarray")
    for a, b in pairs:
        union(used[a], used[b])
    clusters = defaultdict(list)
    for v in used:
        clusters[find(v)].append(v)
    # new vertex list: one representative per cluster at the centroid
    remap = {}
    new_verts = []
    for root, members in clusters.items():
        new_verts.append(verts[members].mean(axis=0))
        remap[root] = len(new_verts) - 1
        for m in members:
            remap[m] = remap[root]
    nv = np.array(new_verts)
    nt = np.array([[remap[int(a)], remap[int(b)], remap[int(c)]]
                   for a, b, c in tris], dtype=np.int64)
    n_welded = len(used) - len(new_verts)
    # coincident-vertex tris (same vertex id repeated) created by welding
    coinc = int(sum(1 for t in nt if t[0] == t[1] or t[1] == t[2] or t[0] == t[2]))
    return nv, nt, n_welded, coinc


def main():
    m = trimesh.load(str(STL), force="mesh")
    verts = np.asarray(m.vertices, dtype=np.float64)
    tris = np.asarray(m.faces, dtype=np.int64)
    print(f"raw: V={len(verts)} F={len(tris)} components={n_components(verts, tris)}")

    cv, ct, n_collapsed = D.collapse_slivers(verts, tris)
    print(f"collapsed: F={len(ct)} components={n_components(cv, ct)} "
          f"watertight={census_watertight(ct)} degen={n_degen(cv, ct)} "
          f"vol={D.signed_volume(cv, ct):.6f}")

    for tol in (0.002, 0.006, 0.01, 0.05):
        wv, wt, nw, nc = weld(cv, ct, tol)
        comps = n_components(wv, wt)
        wtight = census_watertight(wt)
        degen = n_degen(wv, wt)
        slivers = sum(1 for t in wt if D._sliver_geometry(wv, t) is not None)
        vol = D.signed_volume(wv, wt)
        print(f"weld tol={tol}: welded={nw} components={comps} "
              f"watertight={wtight} degen={degen} coinc_tris={nc} "
              f"slivers={slivers} vol={vol:.6f}")
        if comps == 1 and degen == 0 and wtight:
            print(f"  -> candidate; trying STEP export at tol={tol}")
            out = Path("/tmp/opencode") / f"feeder_weld_{tol}.step"
            try:
                res = SE.mesh_to_step(wv, wt, out)
                rep = SE.verify_step(out, solid=res.solid)
                print(f"  -> STEP OK: faces={res.stats['n_faces']} "
                      f"vol={res.stats['volume']:.6f} "
                      f"roundtrip valid={rep['valid']} "
                      f"rel_delta={rep['rel_volume_delta']:.3e}")
            except SE.StepExportError as exc:
                print(f"  -> STEP FAILED: {exc}")


if __name__ == "__main__":
    main()