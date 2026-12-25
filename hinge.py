#!/usr/bin/env python3
"""
hinge.py -- adjacency-based curvature diagnostic for a faceted STEP or STL.

  python hinge.py [path.step|.stl] [dec] [merge_deg] [out.json] [min_fam] [max_rel_resid] [band_tol] [min_axial_frac]

STL input is read via stl_io (each triangle becomes a planar face); the
min_fam threshold gates how few hinge rows a direction family needs to be
fitted -- lower it for coarsely tessellated meshes. max_rel_resid gates the
circle fit: patches whose relative fit residual exceeds it are dropped (true
tessellated cylinders fit to ~1e-8; spurious bands on general curvature sit
at ~1e-2, so the default 1e-4 sits ~4 orders of magnitude clear of both).
band_tol selects band faces (|n.axis| < band_tol) per candidate axis; chord
-strip facets are exactly perpendicular to their cylinder's axis, so the
default 0.002 sits between the axis-quantisation error (~1e-3 from the
dec=3 direction histogram) and the equatorial cell tilt of the tessellation:
it keeps the whole chord-strip band while excluding cap facets near the
equator. Too large a band_tol lets equatorial cap facets leak in on dense
meshes (their vertices overshoot the true cylinder ends by ~2*R*band_tol
per side, inflating the axial span); too small fragments the band (harmless:
a ring missing a few facets still fits exactly). Under refinement past the
point where cap-cell tilt drops below band_tol, the axial-span error is
bounded by ~4*R*band_tol.
min_axial_frac is the stubbiness prior / spherical-zone pancake guard: a
patch must span at least this fraction of its radius along the axis (default
0.5, raised to max(min_axial_frac, 8*band_tol) internally). Two degeneracies
it rejects: (1) a band of sphere normals {|n.axis| < band_tol} projects to an
almost-perfect circle of radius R too (residual ~band_tol^2/2 beats the
residual gate) but spans only ~4*R*band_tol axially; (2) spheroid equatorial
zones and polar slivers are locally cylinder-like but span <= ~0.2R axially.
True mechanical cylinders/pills/tubes span >= ~2R; lower this knob for
thin-walled parts.

The all-pairs cross-product axis search fails when the normal set is dominated by
a handful of axis-aligned directions: cross(n1,n2) of two such normals is junk, so
the candidate-axis histogram fills with noise.  Hinges over *topologically
adjacent* face pairs are far more discriminative -- on a tessellated cylinder every
axial hinge n1 x n2 is parallel to that cylinder's axis -- and connected-component
labelling then separates concentric / mixed surfaces that the global
|n.a| < thr selection would merge.

Hinge directions are quantised by coordinate rounding, which splits one real axis
across neighbouring grid cells; merge_by_angle (angular clustering via cKDTree,
port from the old hinge2.py) collapses those fragments before per-axis fitting.
"""
import json
import os
import sys
import time
from collections import defaultdict, Counter
import numpy as np

DEFAULT = "inbox/MP5_Stock_with_A3_v2.step"


def load_faces(path, dec=6):
    """(unit face normals, face centroids, per-face vertex ids, vertex coords).
    Source may be STEP or STL (stl_io.load_faces dispatches on extension)."""
    import stl_io
    faces = stl_io.load_faces(path)
    n_f = len(faces)
    N = np.zeros((n_f, 3)); C = np.zeros((n_f, 3))
    vids, seen, vlist = [], {}, []
    for i, f in enumerate(faces):
        n = f.normalAt(); N[i] = (n.x, n.y, n.z)
        c = f.Center();   C[i] = (c.x, c.y, c.z)
        ids = []
        for v in f.Vertices():
            p = v.Center()
            k = (round(p.x, dec), round(p.y, dec), round(p.z, dec))
            j = seen.get(k)
            if j is None:
                j = len(vlist); seen[k] = j; vlist.append((p.x, p.y, p.z))
            ids.append(j)
        vids.append(np.array(sorted(set(ids)), dtype=np.int64))
    N /= np.linalg.norm(N, axis=1, keepdims=True)
    vxyz = np.asarray(vlist, float).reshape(-1, 3)
    vc = Counter(len(a) for a in vids)
    print(f"faces={n_f}  unique vertices={len(vxyz)}  (Euler V=8844 if closed manifold)")
    print(f"faces-by-vertex-count: {dict(sorted(vc.items()))}")
    return N, C, vids, vxyz


def perp_basis(a):
    a = np.asarray(a, float); a = a / np.linalg.norm(a)
    t = np.array([1.0, 0.0, 0.0]) if abs(a[0]) < 0.9 else np.array([0.0, 1.0, 0.0])
    e1 = np.cross(a, t); e1 /= np.linalg.norm(e1)
    e2 = np.cross(a, e1); e2 /= np.linalg.norm(e2)
    return e1, e2


def circle_fit(P):
    """Kasa circle fit to Nx2 -> (cu, cv, R, resid_rms)."""
    u = P[:, 0]; v = P[:, 1]
    A = np.column_stack([u, v, np.ones_like(u)])
    b = -(u * u + v * v)
    sol, *_ = np.linalg.lstsq(A, b, rcond=None)
    D, E, F = sol
    cu, cv = -D / 2.0, -E / 2.0
    R2 = cu * cu + cv * cv - F
    if not np.isfinite(R2) or R2 <= 0:
        return cu, cv, 0.0, np.inf
    R = float(np.sqrt(R2))
    r = np.hypot(u - cu, v - cv)
    return cu, cv, R, float(np.sqrt(np.mean((r - R) ** 2)))


def adjacency(vids):
    """Face pairs sharing an edge, from hashed vertex coordinates."""
    pf = defaultdict(list)
    for i, ids in enumerate(vids):
        k = len(ids)
        if k <= 6:
            for a in range(k):
                for b in range(a + 1, k):
                    pf[(int(ids[a]), int(ids[b]))].append(i)
        else:
            for a, b in zip(ids, np.roll(ids, -1)):
                pf[(min(int(a), int(b)), max(int(a), int(b)))].append(i)
    f1, f2 = [], []
    for fl in pf.values():
        fl = sorted(fl)
        if len(fl) == 2:
            f1.append(fl[0]); f2.append(fl[1])
        elif len(fl) > 2:                      # non-manifold edge: chain
            for a, b in zip(fl[:-1], fl[1:]):
                f1.append(a); f2.append(b)
    E = np.stack([np.asarray(f1, np.int64), np.asarray(f2, np.int64)], axis=1)
    if len(E):
        E = np.unique(np.sort(E, axis=1), axis=0)
    return E


def hinge_dirs(N, E, min_ang_deg=0.05):
    """Unit hinge direction + dihedral angle per adjacent face pair."""
    if len(E) == 0:
        return np.zeros((0, 3)), np.zeros(0), np.zeros(0, np.int64), np.zeros(0, np.int64)
    n1 = N[E[:, 0]]; n2 = N[E[:, 1]]
    H = np.cross(n1, n2)
    ln = np.linalg.norm(H, axis=1)
    dot = np.clip(np.einsum('ij,ij->i', n1, n2), -1.0, 1.0)
    ang = np.degrees(np.arccos(dot))
    keep = ln > np.sin(np.radians(min_ang_deg))
    return H[keep] / ln[keep, None], ang[keep], E[keep, 0], E[keep, 1]


def dir_hist(UH, dec=3):
    """Canonicalise sign, quantise, count -> (dirs sorted by count desc, counts, inv per row).

    inv is remapped through the sort permutation so it indexes the returned
    (count-sorted) U/cnt arrays, not the raw np.unique order.
    """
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
    return U0[o], cnt0[o], rank[inv0]


def merge_by_angle(dirs, counts, ang_tol_deg=0.5):
    """Greedy merge of direction buckets whose centres lie within ang_tol_deg.

    Coordinate-rounding quantisation splits one real axis across neighbouring
    cells; this collapses those fragments back into single families.

    -> (merged dirs, merged counts, inv_map) with merged arrays sorted by
    count desc and inv_map[i] = post-merge bucket id of pre-merge bucket i
    (identity when no merge happens, e.g. scipy missing).
    """
    if len(dirs) == 0:
        return dirs, counts, np.zeros(0, np.int64)
    try:
        from scipy.spatial import cKDTree
    except ImportError:
        print("  (scipy missing: skipping angular merge)")
        return dirs, counts, np.arange(len(dirs), dtype=np.int64)
    tree = cKDTree(dirs)
    thr = 2.0 * np.sin(np.radians(ang_tol_deg) / 2.0)
    nbrs = tree.query_ball_tree(tree, thr)
    order = np.argsort(-counts, kind="stable")
    taken = np.zeros(len(dirs), bool)
    reps, inv_map = [], np.empty(len(dirs), dtype=np.int64)
    for i in order:
        if taken[i]:
            continue
        grp = [j for j in nbrs[i] if not taken[j]]
        taken[grp] = True
        reps.append(int(i))
        inv_map[grp] = len(reps) - 1
    reps = np.asarray(reps, dtype=np.int64)
    # post-merge count of each group = sum of its members' pre-merge counts;
    # re-sort groups by that sum so the count-desc contract holds
    cnt_post = np.bincount(inv_map, weights=counts, minlength=len(reps)).astype(np.int64)
    o = np.argsort(-cnt_post, kind="stable")
    rank = np.empty(len(o), dtype=np.int64)
    rank[o] = np.arange(len(o))
    return dirs[reps[o]], cnt_post[o], rank[inv_map]


def components(n, edges):
    """Connected-component labelling -> component id per node.

    Uses scipy's C-backed graph routine when available (the pure-Python
    union-find below is O(E) with big-constant overhead and becomes the
    bottleneck when many direction families are probed on large meshes);
    falls back to it when scipy is missing.
    """
    if len(edges):
        try:
            from scipy.sparse import csr_matrix
            from scipy.sparse.csgraph import connected_components
            e = np.asarray(edges, dtype=np.int64)
            g = csr_matrix((np.ones(len(e), dtype=np.int8), (e[:, 0], e[:, 1])),
                           shape=(n, n))
            _, lab = connected_components(g, directed=False)
            return np.asarray(lab, dtype=np.int64)
        except ImportError:
            pass
    parent = np.arange(n, dtype=np.int64)

    def find(x):
        r = x
        while parent[r] != r:
            r = parent[r]
        while parent[x] != r:
            parent[x], x = r, parent[x]
        return r

    for u, v in edges:
        ru, rv = find(int(u)), find(int(v))
        if ru != rv:
            parent[ru] = rv
    lab = np.array([find(i) for i in range(n)], dtype=np.int64)
    _, inv = np.unique(lab, return_inverse=True)
    return np.asarray(inv).ravel()


def fit_patches(a, lab, vids, vxyz, min_faces=40, max_rel_resid=None,
                min_axial_frac=0.5):
    """Circle-fit each connected patch whose hinges run parallel to a.

    -> list of patch dicts (see write_patches_json for the schema). face_ids
    index the importStep face order, so a consumer can re-open the source STEP
    and pull the same faces (assumes deterministic face ordering per file).

    max_rel_resid: when set, patches whose circle fit is worse than this
    relative residual are dropped (a true tessellated cylinder fits to ~1e-8;
    spurious bands on general curvature sit at ~1e-2).

    min_axial_frac: patches must span at least this fraction of their radius
    along the axis. This is the fundamental guard against the spherical-zone
    degeneracy: a band of surface normals {|n.a| < band_tol} on a sphere of
    radius R projects to an almost-perfect circle of radius R in the plane
    perpendicular to a (rel-resid ~ band_tol^2/2, so the residual gate cannot
    catch it at small band_tol), but its axial extent is only ~4*R*band_tol --
    a pancake, not a cylinder. True bands span >= ~2R axially on real parts.
    """
    e1, e2 = perp_basis(a)
    out = []
    # group face indices by component id via one stable argsort (a per-cid
    # boolean mask would be O(n_components * n_faces) -- fatal when many
    # families are probed and some band selections are mostly singletons)
    order = np.argsort(lab, kind="stable")
    srt = lab[order]
    cuts = np.flatnonzero(np.diff(srt)) + 1
    for fids in np.split(order, cuts):
        nf = len(fids)
        if nf < min_faces:
            continue
        P = vxyz[np.unique(np.concatenate([vids[i] for i in fids]))]
        mu = P.mean(axis=0)
        d = P - mu
        u = d @ e1; v = d @ e2
        cu, cv, R, res = circle_fit(np.column_stack([u, v]))
        if R <= 0:
            continue
        if max_rel_resid is not None and res >= max_rel_resid * max(R, 1e-12):
            continue
        rr = np.hypot(u - cu, v - cv)
        # world point on the axis: circle centre lifted back off the mean plane
        point = mu + cu * e1 + cv * e2
        t = (P - point) @ np.asarray(a, float)          # axial coordinate
        if (t.max() - t.min()) < min_axial_frac * R:
            continue                                     # spherical-zone pancake
        th = np.arctan2(v - cv, u - cu)                # angle around axis
        th.sort()
        if len(th) > 2:
            gaps = np.diff(np.concatenate([th, [th[0] + 2 * np.pi]]))
            ig = int(np.argmax(gaps))                   # largest empty arc
            start = float(th[(ig + 1) % len(th)])
            end = float(th[ig])
            if end < start:
                end += 2 * np.pi
            start_deg = float(np.degrees(start))
            span_deg = float(np.degrees(end - start))
            # Full-circle vs genuine sector: a full cylinder's ring angles are
            # (near-)uniform, so the largest gap is just the chord spacing
            # (360/n_seg -- it shrinks the reported span below 360 for coarse
            # tessellations); a real sector has one dominant empty arc.  Test
            # on unique angles: duplicate ring angles would skew a median test.
            uq = np.unique(th)
            if len(uq) > 2:
                g = np.diff(np.concatenate([uq, [uq[0] + 2 * np.pi]]))
                full_circle = bool(g.max() <= 2.0 * np.median(g))
            else:
                full_circle = False
        else:
            start_deg, span_deg = 0.0, 360.0
            full_circle = False
        out.append({
            "type": "cylinder",
            "axis": [float(x) for x in np.asarray(a, float)],
            "point": [float(x) for x in point],
            "radius": float(R),
            "resid": float(res),
            "rel_resid": float(res / max(R, 1e-12)),
            "n_faces": nf,
            "n_verts": int(len(rr)),
            "face_ids": sorted(int(i) for i in fids),
            "angle_start_deg": start_deg,
            "angle_span_deg": span_deg,
            "full_circle": full_circle,
            "axial_span": [float(t.min()), float(t.max())],
            "r_min": float(rr.min()),
            "r_max": float(rr.max()),
        })
    out.sort(key=lambda t: -t["radius"])
    return out


def write_patches_json(path_out, source, patches, stats=None):
    """Envelope shared by the segmentation exporters (schema 1)."""
    doc = {
        "schema": 1,
        "source": os.path.abspath(source),
        "generator": os.path.basename(sys.argv[0]) if sys.argv and sys.argv[0] else "?",
        "created": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "stats": stats or {},
        "patches": patches,
    }
    with open(path_out, "w") as fh:
        json.dump(doc, fh, indent=1)
    print(f"wrote {len(patches)} patches -> {path_out}")


def main(path=DEFAULT, dec=6, min_ang=0.05, merge=0.5, top=12, nfit=400,
         min_faces=40, min_fam=50, json_out=None, band_tol=0.002,
         max_rel_resid=1e-4, min_axial_frac=0.5):
    N, C, vids, vxyz = load_faces(path, dec)
    E = adjacency(vids)
    print(f"adjacent face pairs: {len(E)}")
    UH, ang, g1, g2 = hinge_dirs(N, E, min_ang)
    print(f"hinges with dihedral > {min_ang} deg: {len(UH)}")
    if len(ang):
        print("dihedral percentiles (1,5,25,50,75,95,99):",
              np.round(np.percentile(ang, [1, 5, 25, 50, 75, 95, 99]), 3).tolist())
    U, cnt, inv = dir_hist(UH)
    print(f"unique hinge directions (pre-merge): {len(U)}   top support: {cnt[:12].tolist()}")
    U, cnt, inv_map = merge_by_angle(U, cnt, merge)
    inv = inv_map[inv]
    print(f"unique hinge directions (post-merge {merge} deg): {len(U)}   top support: {cnt[:12].tolist()}")
    for k in range(min(top, len(U))):
        d = U[k]
        print(f"  dir=({d[0]:+.4f},{d[1]:+.4f},{d[2]:+.4f})  hinges={cnt[k]}")

    good = []
    for k in range(min(nfit, len(U))):
        if cnt[k] < min_fam:
            break
        # dir_hist quantises direction rows to dec=3 cells, so a row is NOT
        # unit-norm (e.g. a (1,1,1)/sqrt(3) axis lands in the (0.577,0.577,
        # 0.577) cell, |a| = 0.999393).  Downstream assumes unit axes:
        # t = (P - point) @ a scales the reported axial span by |a| (measured
        # on rotated_cyl: h = 39.9757 instead of the true 40).  Normalise so
        # the documented "unit hinge direction" contract holds.  Direction is
        # unchanged, so band masks / angle merges / full-circle tests are
        # unaffected beyond a ~|a| rescale of the band_tol threshold.
        a = np.asarray(U[k], float)
        a = a / np.linalg.norm(a)
        # Band connectivity: faces whose normals are perpendicular to the
        # candidate axis, joined via FULL adjacency. Hinge-edge-only graphs
        # fragment a tessellated cylinder into perfect-matching pairs (each
        # side triangle shares exactly one hinge edge with its neighbour; the
        # in-quad diagonal joins coplanar triangles -> filtered by min_ang),
        # so band faces + full adjacency is the topologically correct
        # "same surface" connectivity. fit_patches then gates on the circle
        # fit residual to reject spurious bands on general curvature.
        band = np.abs(N @ a) < band_tol
        both = band[E[:, 0]] & band[E[:, 1]]
        lab = components(len(N), E[both])
        sizes = np.bincount(lab)
        print(f"  axis=({a[0]:+.4f},{a[1]:+.4f},{a[2]:+.4f})  "
              f"band faces={int(band.sum())}  "
              f"comps>={min_faces} faces: {int((sizes >= min_faces).sum())}")
        good.extend(fit_patches(a, lab, vids, vxyz, min_faces, max_rel_resid,
                                min_axial_frac=max(min_axial_frac,
                                                   8.0 * band_tol)))
        for pt in good[-8:]:
            print(f"     patch faces={pt['n_faces']:6d} verts={pt['n_verts']:6d}"
                  f"  R={pt['radius']:10.4f}  resid={pt['resid']:.3e}"
                  f"  r-range=[{pt['r_min']:.3f},{pt['r_max']:.3f}]"
                  f"  span={pt['angle_span_deg']:.1f}deg"
                  f"  full={pt['full_circle']}")

    n_ok = sum(1 for pt in good if pt["rel_resid"] < max_rel_resid)
    print(f"\npatch circle fits with rel-resid < {max_rel_resid:g}: "
          f"{n_ok} / {len(good)}")
    if good:
        print("distinct fitted radii:", sorted({round(t["radius"], 3) for t in good})[:40])
        if json_out:
            write_patches_json(json_out, path, good,
                               stats={"faces": len(N), "hinges": len(UH),
                                      "unique_dirs_post_merge": len(U)})
    else:
        print("no cylindrical families -> curvature is general (blends/spheres), "
              "per-axis fitting cannot work")
        if json_out:
            write_patches_json(json_out, path, [],
                               stats={"faces": len(N), "hinges": len(UH),
                                      "unique_dirs_post_merge": len(U)})


if __name__ == "__main__":
    p = sys.argv[1] if len(sys.argv) > 1 else DEFAULT
    d = int(sys.argv[2]) if len(sys.argv) > 2 else 6
    mg = float(sys.argv[3]) if len(sys.argv) > 3 else 0.5
    jo = sys.argv[4] if len(sys.argv) > 4 else None
    mf = int(sys.argv[5]) if len(sys.argv) > 5 else 50
    rr = float(sys.argv[6]) if len(sys.argv) > 6 else 1e-4
    bt = float(sys.argv[7]) if len(sys.argv) > 7 else 0.002
    maf = float(sys.argv[8]) if len(sys.argv) > 8 else 0.5
    main(p, d, merge=mg, json_out=jo, min_fam=mf, max_rel_resid=rr,
         band_tol=bt, min_axial_frac=maf)
