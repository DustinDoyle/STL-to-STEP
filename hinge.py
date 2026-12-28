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

DEFAULT = "inbox/Stock_with_A3_v2.step"


def load_faces(path, dec=6):
    """(unit face normals, face centroids, per-face vertex ids, vertex coords).
    Source may be STEP or STL (stl_io.load_faces dispatches on extension)."""
    import stl_io
    fast = stl_io.try_load_binary_stl_arrays(path, dec)
    if fast is not None:
        N, C, vids, vxyz = fast
        vc = Counter(len(a) for a in vids)
        print(f"faces={len(N)}  unique vertices={len(vxyz)}  (Euler V=8844 if closed manifold)")
        print(f"faces-by-vertex-count: {dict(sorted(vc.items()))}")
        return N, C, vids, vxyz
    faces = stl_io.load_faces(path)
    n_f = len(faces)
    N = np.zeros((n_f, 3)); C = np.zeros((n_f, 3))
    vids, seen, vlist = [], {}, []
    for i, f in enumerate(faces):
        N[i] = stl_io._face_normal_xyz(f)
        _area, cxyz = stl_io._face_area_center(f)
        C[i] = cxyz
        ids = []
        for px, py, pz in stl_io._face_verts(f):
            k = (round(px, dec), round(py, dec), round(pz, dec))
            j = seen.get(k)
            if j is None:
                j = len(vlist); seen[k] = j; vlist.append((px, py, pz))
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


# Cluster-acceptance corrections for the RANSAC-style search below.  A
# SEARCHED fit is held to a different standard than the single least-squares
# fit, for two measured reasons (2026-12-25 fixture sweep):
#  (1) SELECTION BIAS.  RANSAC keeps the best of many candidate circles, so
#      fragments on general-curvature components pile up right at the residual
#      gate: measured 4.6e-6..1e-4 rel on filleted/freeform parts, vs
#      1.75e-8..2.4e-7 for every true tessellated circle (float32 STL noise
#      floor).  The ~19x gap between those populations puts the cluster gate
#      at gate/SAFETY (~1e-6 for the 1e-4 default) log-balanced between them.
#  (2) DEGENERACY.  A fit "better" than float64 precision (rel_resid < 1e-12;
#      measured 2.3e-16 = machine eps) means the inlier set is algebraically
#      degenerate -- exact concyclicity by part symmetry (plate_holes coarse:
#      16 hole-wall verts of the 4-hole pattern lying on one R=13.444 circle),
#      not a sampled circular feature.  Real circle data carries the float32
#      noise floor (~1e-8..1e-7 rel) and never approaches machine eps.
CLUSTER_RESID_SAFETY = 100.0
CLUSTER_RESID_FLOOR = 1e-12


def _trim_circle_cluster(P2, ids, cu, cv, R, min_count, max_rel_resid):
    """Recover a circle contaminated by a minority of junction vertices.

    Iteratively keep residuals consistent with the cluster's median error and
    refit. The normal strict residual and degeneracy gates still apply.
    """
    gate = max_rel_resid / CLUSTER_RESID_SAFETY
    Q = P2[ids]
    cur = np.ones(len(ids), dtype=bool)
    need = max(min_count, int(np.ceil(0.75 * len(ids))))
    for _ in range(8):
        d = np.abs(np.hypot(Q[:, 0] - cu, Q[:, 1] - cv) - R)
        med = float(np.median(d[cur]))
        # Absolute floor covers float32 STL and vertex-welding noise.
        tol = min(max(1e-3, max_rel_resid * R),
                  max(3e-6, 4.0 * med, 0.5 * gate * R))
        new = d <= tol
        if new.sum() < need:
            return None
        cu, cv, R, res = circle_fit(Q[new])
        if not (np.isfinite(cu) and np.isfinite(cv)
                and np.isfinite(R) and 0 < R <= 1e6):
            return None
        if np.array_equal(cur, new):
            break
        cur = new
    rel = res / max(R, 1e-12)
    if CLUSTER_RESID_FLOOR < rel < gate and not cur.all():
        return float(cu), float(cv), float(R), ids[cur]
    return None


def split_circle_clusters(P2, min_count=12, max_rel_resid=1e-4, seed=0,
                          max_attempts=400, recovered_out=None):
    """Iterative RANSAC-style circle extraction from 2D points.

    A band component around axis `a` can hold SEVERAL cylindrical surfaces
    (concentric or offset bores/fillets) plus flat side walls, all fused into
    one connected component by shared edges; the single Kasa fit then fails
    the residual gate and the whole component is lost.  This recovers the
    individual circles: repeatedly sample 3 points -> circumcircle (Kasa on
    the triple) -> count inliers (|dist - R| < tol) -> refit on inliers ->
    accept when the count gate and the (corrected) relative-residual gate
    both pass -- see CLUSTER_RESID_SAFETY / CLUSTER_RESID_FLOOR -- then
    remove the inliers and repeat until fewer than min_count points remain.

    P2: (N,2) projected points.  Returns list of (cu, cv, R, inlier_idx)
    sorted by radius desc; caller applies the axial/extent gates and builds
    patch dicts.  Deterministic for a given seed.
    """
    n = len(P2)
    if n < 3 * min_count // 2 or min_count < 3:
        return []
    rng = np.random.default_rng(seed)
    remaining = np.ones(n, dtype=bool)
    out = []
    fails = 0
    deferred = []
    for _ in range(max_attempts):
        if remaining.sum() < min_count:
            break
        idx = np.flatnonzero(remaining)
        pick = idx[rng.choice(len(idx), size=3, replace=False)]
        cu, cv, R, _res = circle_fit(P2[pick])
        if not np.isfinite(R) or R <= 0 or R > 1e6:
            fails += 1
            if fails > max_attempts // 4:
                break
            continue
        # inlier tolerance: absolute floor for float32 STL noise, plus the
        # configured relative gate width.  NOT a multiple of the gate: a
        # 10x-wide band (tried first) reaches across the junction and sweeps
        # up neighbouring-circle verts (fine fixture: R5-arc verts 2.7e-3
        # inside the R10 circle landed in the R10 cluster, dragging its fit
        # to R=9.9986 / resid 3.8e-4).  Band = gate keeps clusters pure.
        tol = max(1e-3, max_rel_resid * R) if max_rel_resid else 1e-3
        d = np.abs(np.hypot(P2[:, 0] - cu, P2[:, 1] - cv) - R)
        inl = remaining & (d < tol)
        if inl.sum() >= min_count:
            cu2, cv2, R2, res2 = circle_fit(P2[inl])
            rel2 = res2 / max(R2, 1e-12)
            ok = (np.isfinite(R2) and R2 > 0
                  and rel2 > CLUSTER_RESID_FLOOR
                  and (max_rel_resid is None
                       or rel2 < max_rel_resid / CLUSTER_RESID_SAFETY))
            if (not ok and max_rel_resid is not None
                    and np.isfinite(R2) and R2 > 0
                    and max_rel_resid / CLUSTER_RESID_SAFETY <= rel2 < max_rel_resid):
                deferred.append((np.flatnonzero(inl), cu2, cv2, R2))
            if ok:
                out.append((float(cu2), float(cv2), float(R2),
                            np.flatnonzero(inl)))
                remaining[inl] = False
                fails = 0
                continue
        fails += 1
        if fails > max_attempts // 4:
            break
    # Preserve the original extraction and its random sampling. Only after
    # it finishes, revisit rejected candidates on vertices still unclaimed.
    for ids, cu, cv, R in deferred:
        avail = ids[remaining[ids]]
        if len(avail) < max(min_count, int(np.ceil(0.75 * len(ids)))):
            continue
        if len(avail) != len(ids):
            cu, cv, R, res = circle_fit(P2[avail])
            if not (np.isfinite(R) and R > 0):
                continue
        recovered = _trim_circle_cluster(P2, avail, cu, cv, R,
                                         min_count, max_rel_resid)
        if recovered is not None:
            out.append(recovered)
            if recovered_out is not None:
                recovered_out.append(recovered[3])
            remaining[recovered[3]] = False
    out.sort(key=lambda t: -t[2])
    return out


def _adjacency_python(vids):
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


def _adjacency_vectorized(vids):
    """Vectorized adjacency for integer vertex ids; None requests fallback."""
    n = len(vids)
    lengths = np.fromiter(map(len, vids), dtype=np.intp, count=n)
    if n == 0:
        return np.empty((0, 2), dtype=np.int64)

    if np.all(lengths == lengths[0]):
        groups = [(int(lengths[0]), None)]
    else:
        groups = [(int(k), np.flatnonzero(lengths == k))
                  for k in np.unique(lengths)]

    us, vs, fs = [], [], []
    limit = 2 ** 60
    for k, idx in groups:
        if k < 2:
            continue
        selected = vids if idx is None else [vids[i] for i in idx.tolist()]
        arr = np.asarray(selected)
        if arr.ndim != 2 or arr.shape[1] != k or arr.dtype.kind not in "iu":
            return None
        if arr.dtype.kind == "u" and arr.size and int(arr.max()) >= limit:
            return None
        arr = arr.astype(np.int64, copy=False)
        if k <= 6:
            pairs = [(a, b) for a in range(k) for b in range(a + 1, k)]
        else:
            pairs = [(a, (a + 1) % k) for a in range(k)]
        eu = np.empty((len(arr), len(pairs)), dtype=np.int64)
        ev = np.empty_like(eu)
        for j, (a, b) in enumerate(pairs):
            x, y = arr[:, a], arr[:, b]
            if k <= 6:
                # Preserve the original position-ordered keys for small faces.
                eu[:, j] = x
                ev[:, j] = y
            else:
                eu[:, j] = np.minimum(x, y)
                ev[:, j] = np.maximum(x, y)
        us.append(eu.ravel())
        vs.append(ev.ravel())
        face_ids = np.arange(n, dtype=np.int64) if idx is None else idx.astype(np.int64)
        fs.append(np.repeat(face_ids, len(pairs)))

    if not us:
        return np.empty((0, 2), dtype=np.int64)
    if len(us) == 1:
        u, v, f = us[0], vs[0], fs[0]
    else:
        u, v, f = np.concatenate(us), np.concatenate(vs), np.concatenate(fs)

    lo = min(int(u.min()), int(v.min()))
    hi = max(int(u.max()), int(v.max()))
    if lo <= -limit or hi >= limit:
        return None
    width = hi - lo + 1

    if width * width <= np.iinfo(np.int64).max:
        keys = (u - lo) * width + (v - lo)
        if len(us) == 1:
            order = np.argsort(keys, kind="stable")
        else:
            order = np.lexsort((f, keys))
        sk = keys[order]
        same = sk[1:] == sk[:-1]
    else:
        order = np.lexsort((f, v, u))
        su, sv = u[order], v[order]
        same = (su[1:] == su[:-1]) & (sv[1:] == sv[:-1])

    # Consecutive faces in each edge group form the same chain as before,
    # including non-manifold edges shared by three or more faces.
    sf = f[order]
    left, right = sf[:-1][same], sf[1:][same]
    if len(left) == 0:
        return np.empty((0, 2), dtype=np.int64)

    if n * n <= np.iinfo(np.int64).max:
        packed = np.unique(left * n + right)
        E = np.empty((len(packed), 2), dtype=np.int64)
        E[:, 0] = packed // n
        E[:, 1] = packed % n
        return E
    return np.unique(np.stack([left, right], axis=1), axis=0)


def adjacency(vids):
    """Face pairs sharing an edge, from hashed vertex coordinates."""
    if len(vids) >= 32:
        E = _adjacency_vectorized(vids)
        if E is not None:
            return E
    return _adjacency_python(vids)


def hinge_dirs(N, E, min_ang_deg=0.05):
    """Unit hinge direction + dihedral angle per adjacent face pair."""
    if len(E) == 0:
        return np.zeros((0, 3)), np.zeros(0), np.zeros(0, np.int64), np.zeros(0, np.int64)
    n1 = N[E[:, 0]]; n2 = N[E[:, 1]]
    # Component form of the cross product: identical values, without
    # np.cross's swapaxes/moveaxis overhead.
    H = np.empty_like(n1)
    H[:, 0] = n1[:, 1] * n2[:, 2] - n1[:, 2] * n2[:, 1]
    H[:, 1] = n1[:, 2] * n2[:, 0] - n1[:, 0] * n2[:, 2]
    H[:, 2] = n1[:, 0] * n2[:, 1] - n1[:, 1] * n2[:, 0]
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


def angular_extent(th):
    """(start_deg, span_deg, full_circle) from angles around a cylinder axis.

    Full-circle vs genuine sector: a full cylinder's ring angles are
    (near-)uniform, so the largest gap is just the chord spacing
    (360/n_seg -- it shrinks the reported span below 360 for coarse
    tessellations); a real sector has one dominant empty arc.  Test
    on unique angles: duplicate ring angles would skew a median test.
    """
    th = np.sort(np.asarray(th, float))
    if len(th) > 2:
        gaps = np.diff(np.concatenate([th, [th[0] + 2 * np.pi]]))
        ig = int(np.argmax(gaps))                   # largest empty arc
        start = float(th[(ig + 1) % len(th)])
        end = float(th[ig])
        if end < start:
            end += 2 * np.pi
        start_deg = float(np.degrees(start))
        span_deg = float(np.degrees(end - start))
        uq = np.unique(th)
        if len(uq) > 2:
            g = np.diff(np.concatenate([uq, [uq[0] + 2 * np.pi]]))
            full_circle = bool(g.max() <= 2.0 * np.median(g))
        else:
            full_circle = False
    else:
        start_deg, span_deg = 0.0, 360.0
        full_circle = False
    return start_deg, span_deg, full_circle


def _fit_cylinder_from_interior(P, vun, fids, vids, a, e1, e2, mu,
                                cu, cv, R, res, max_rel_resid,
                                min_circle_verts=12, min_axial_frac=0.5):
    """Recover a nearly full cylinder whose only deviations are small errors
    on boundary vertices (rounded openings, intersecting surfaces).

    The interior vertices must themselves define a full, tightly fitted
    cylinder. All boundary vertices must remain close to that same cylinder.
    Returns (cu, cv, R, residual, interior rows) or None.
    """
    if (max_rel_resid is None or not np.all(np.isfinite([cu, cv, R, res]))
            or R <= 0 or res >= 3.0 * max_rel_resid * R):
        return None
    u = (P - mu) @ e1
    v = (P - mu) @ e2
    _, span, full = angular_extent(np.arctan2(v - cv, u - cu))
    if not full and span < 330.0:
        return None
    t = (P - mu) @ a
    height = float(np.ptp(t))
    if height < min_axial_frac * R:
        return None

    faces = [vids[int(i)] for i in fids]
    if all(len(f) == 3 for f in faces):
        F = np.asarray(faces, dtype=np.int64)
        edges = np.concatenate([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]])
    else:
        pairs = []
        for f in faces:
            ids = [int(i) for i in f]
            for j in range(len(ids)):
                for k in range(j + 1, len(ids)):
                    pairs.append((ids[j], ids[k]))
        if not pairs:
            return None
        edges = np.asarray(pairs, dtype=np.int64)
    edges = np.sort(np.searchsorted(vun, edges), axis=1)
    edges = edges[edges[:, 0] != edges[:, 1]]
    if len(edges) == 0:
        return None
    keys = edges[:, 0] * len(vun) + edges[:, 1]
    uniq, counts = np.unique(keys, return_counts=True)
    bnd_keys = uniq[counts != 2]
    boundary = np.zeros(len(vun), dtype=bool)
    boundary[bnd_keys // len(vun)] = True
    boundary[bnd_keys % len(vun)] = True
    interior = np.flatnonzero(~boundary)
    if len(interior) < max(min_circle_verts, int(np.ceil(0.3 * len(P)))):
        return None
    if float(np.ptp(t[interior])) < 0.5 * height:
        return None

    cu2, cv2, R2, res2 = circle_fit(np.column_stack([u[interior], v[interior]]))
    if not (np.all(np.isfinite([cu2, cv2, R2, res2])) and R2 > 0):
        return None
    strict = min(max_rel_resid, 1e-5)
    if res2 > strict * R2:
        return None

    if abs(R2 - R) > 0.01 * R or np.hypot(cu2 - cu, cv2 - cv) > 0.01 * R:
        return None
    _, span2, full2 = angular_extent(
        np.arctan2(v[interior] - cv2, u[interior] - cu2))
    if not full2 and span2 < 330.0:
        return None
    err = np.abs(np.hypot(u - cu2, v - cv2) - R2)
    if float(err[interior].max()) > max(5.0 * strict * R2, 1e-6):
        return None
    # Boundary perturbations must be small relative to the radius.
    if float(err.max()) > 0.002 * R2:
        return None
    # The majority of vertices should agree tightly with the recovered cylinder.
    tight = err <= max(5.0 * strict * R2, 1e-6)
    if float(tight.mean()) < 0.5:
        return None
    return float(cu2), float(cv2), float(R2), float(res2), interior


def fit_patches(a, lab, vids, vxyz, min_faces=40, max_rel_resid=None,
                min_axial_frac=0.5, min_circle_verts=12, split_seed=0):
    """Circle-fit each connected patch whose hinges run parallel to a.

    -> list of patch dicts (see write_patches_json for the schema). face_ids
    index the importStep face order, so a consumer can re-open the source STEP
    and pull the same faces (assumes deterministic face ordering per file).

    max_rel_resid: when set, patches whose circle fit is worse than this
    relative residual are dropped (a true tessellated cylinder fits to ~1e-8;
    spurious bands on general curvature sit at ~1e-2).

    min_circle_verts: when a component's SINGLE circle fit fails the residual
    gate, the component may still hold several cylindrical surfaces fused into
    one connected component (e.g. two quarter-circle extrusions of different
    radii sharing edges, or a bore plus its fillet).  split_circle_clusters
    then recovers the individual circles RANSAC-style; a cluster needs at
    least this many vertices to be accepted (and still passes the same
    rel-resid / pancake gates).  Flat side walls project to line segments and
    are never cluster-accepted -- planes.py owns those.  A further face-band
    support check (len(fids2)*2 >= len(inl)) rejects RANSAC byproducts whose
    "circle" has almost no face support -- genuine bands are tessellated
    strips (open band faces ~= verts-2, closed ring faces = 2*verts), so the
    check holds with margin for real features.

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
    a = np.asarray(a, float)

    def emit(cu, cv, R, res, rows, fids_for, rows_extent=None):
        """Assemble one cylinder patch dict from a fitted circle and the
        projected-point rows (indices into the component's P) on it.
        Shared by the single-fit and cluster-decomposition paths; the
        pancake gate applies identically to both.

        rows_extent: optional subset of rows whose ANGULAR extent defines
        start/span.  The cluster path passes the tolerance band of the whole
        component: junction vertices shared by two circles are consumed by
        whichever cluster claims them first, so the inlier subset alone would
        report a shrunken span for the loser (e.g. 84.7deg for a 90deg arc)."""
        Pk = P[rows]
        uk = (Pk - mu) @ e1; vk = (Pk - mu) @ e2
        rr = np.hypot(uk - cu, vk - cv)
        # world point on the axis: circle centre lifted back off the mean plane
        point = mu + cu * e1 + cv * e2
        t = (Pk - point) @ a                             # axial coordinate
        axial_h = float(t.max() - t.min())
        ext = Pk if rows_extent is None else P[rows_extent]
        eu = (ext - mu) @ e1; ev = (ext - mu) @ e2
        start_deg, span_deg, full_circle = angular_extent(
            np.arctan2(ev - cv, eu - cu))
        rel_res = float(res / max(R, 1e-12))
        if axial_h < min_axial_frac * R:
            # Narrow fallback for short, wide full cylinders (e.g. a filleted
            # base tier whose straight wall is slightly shorter than 0.5*R):
            # require nearly 360-deg coverage, >= 0.25*R axial height (well
            # above spherical-zone pancakes ~4*R*band_tol), and ultra-low
            # radial residual (spherical/toroidal curvature at h >= 0.25*R
            # exceeds 1e-5 by >200x).
            if not (axial_h >= 0.25 * R
                    and (full_circle or span_deg >= 330.0)
                    and rel_res <= min(max_rel_resid, 1e-5)):
                return False                                # spherical-zone pancake
        # Reject sparse/disconnected concyclic artifacts (e.g. a few isolated
        # single-facet strips from different fillets that happen to share a
        # circle): require >= 4 distinct azimuths and no huge interior gap.
        th_k = np.sort(np.degrees(np.arctan2(vk - cv, uk - cu)))
        if len(np.unique(np.round(th_k, 1))) < 4:
            return False
        if not full_circle and span_deg > 1e-6 and len(th_k) >= 2:
            gaps_k = np.diff(np.concatenate([th_k, [th_k[0] + 360.0]]))
            gaps_k.sort()
            if float(gaps_k[-2]) > 0.65 * span_deg:
                return False
        out.append({
            "type": "cylinder",
            "axis": [float(x) for x in a],
            "point": [float(x) for x in point],
            "radius": float(R),
            "resid": float(res),
            "rel_resid": float(res / max(R, 1e-12)),
            "n_faces": len(fids_for),
            "n_verts": int(len(rr)),
            "face_ids": sorted(int(i) for i in fids_for),
            "angle_start_deg": start_deg,
            "angle_span_deg": span_deg,
            "full_circle": full_circle,
            "axial_span": [float(t.min()), float(t.max())],
            "r_min": float(rr.min()),
            "r_max": float(rr.max()),
        })
        return True

    # group face indices by component id via one stable argsort (a per-cid
    # boolean mask would be O(n_components * n_faces) -- fatal when many
    # families are probed and some band selections are mostly singletons)
    order = np.argsort(lab, kind="stable")
    srt = lab[order]
    cuts = np.flatnonzero(np.diff(srt)) + 1
    # np.split delegates to np.array_split, which swapaxes-es every
    # component.  On fine meshes most components are tiny, so that
    # per-component overhead dominates.  Slice the same contiguous runs.
    bounds = np.empty(len(cuts) + 2, dtype=np.int64)
    bounds[0] = 0
    bounds[-1] = len(order)
    if len(cuts):
        bounds[1:-1] = cuts
    counts = np.diff(bounds)
    for ci in np.flatnonzero(counts >= min_faces):
        fids = order[bounds[ci]:bounds[ci + 1]]
        vun = np.unique(np.concatenate([vids[i] for i in fids]))
        P = vxyz[vun]
        mu = P.mean(axis=0)
        d = P - mu
        u = d @ e1; v = d @ e2
        cu, cv, R, res = circle_fit(np.column_stack([u, v]))
        if R > 0 and (max_rel_resid is None
                      or res < max_rel_resid * max(R, 1e-12)):
            emit(cu, cv, R, res, np.arange(len(P)), fids)
            continue
        # Failure-only fallback: fit the interior of a near-threshold full
        # cylinder, retaining the complete component and its axial extent.
        interior_fit = _fit_cylinder_from_interior(
            P, vun, fids, vids, a, e1, e2, mu, cu, cv, R, res,
            max_rel_resid, min_circle_verts=min_circle_verts,
            min_axial_frac=min_axial_frac)
        if interior_fit is not None:
            ci_u, ci_v, ci_R, ci_res, ci_rows = interior_fit
            if emit(ci_u, ci_v, ci_R, ci_res, np.arange(len(P)), fids,
                    rows_extent=ci_rows):
                continue
        # Single circle fit failed the residual gate: the component may hold
        # SEVERAL cylindrical surfaces (e.g. two quarter-circle extrusions of
        # different radii, or a bore plus its fillet) fused into one connected
        # component by shared edges -- one Kasa fit cannot describe the mix.
        # Recover the individual circles via RANSAC-style clustering; flat
        # side walls project to line segments and are never cluster-accepted
        # (planes.py owns those).
        recovered_ids = []
        clusters = split_circle_clusters(np.column_stack([u, v]),
                                         min_count=min_circle_verts,
                                         max_rel_resid=max_rel_resid,
                                         seed=split_seed,
                                         recovered_out=recovered_ids)
        for cu2, cv2, R2, inl in clusters:
            res2 = float(np.sqrt(np.mean(
                (np.hypot(u[inl] - cu2, v[inl] - cv2) - R2) ** 2)))
            # face assignment: a component face belongs to this circle only
            # when ALL of its vertices are inliers (unanimity).  Majority vote
            # leaks junction-adjacent wall faces: e.g. a y=0-wall triangle with
            # two verts on the R10 circle passes 2/3 >= 0.5 and drags its
            # off-circle vert into the patch (deviation report max=5.0).
            # Tessellation verts lie on the surface by construction, so
            # unanimity never drops a genuine arc face.
            inl_mask = np.zeros(len(vun), dtype=bool)
            inl_mask[inl] = True
            fids2 = [int(i) for i in fids
                     if inl_mask[np.searchsorted(vun, vids[i])].all()]
            if not fids2:
                continue
            # Face-band support check: a GENUINE tessellated cylinder band is
            # a face strip -- an open band has faces ~= verts-2, a closed ring
            # has faces = 2*verts -- so len(fids2)*2 >= len(inl) holds with
            # margin.  A RANSAC byproduct on a general-curvature component has
            # almost no face support (filleted_cyl fine's second patch: 85
            # scattered inliers -> 1 unanimous face -> 2 < 85, rejected here)
            # and the residual gate alone cannot catch it: byproducts sit right
            # at the gate by selection bias (CLUSTER_RESID_SAFETY comment).
            if len(fids2) * 2 < len(inl):
                continue
            if any(inl is x for x in recovered_ids):
                # Restore boundary strips omitted by trimming, growing only
                # through connected faces that lie tightly on the refined
                # circle. Disconnected arcs sharing the projected circle must
                # not widen the recovered patch.
                tight = max(1e-5, 3.0 * max_rel_resid / CLUSTER_RESID_SAFETY * R2)
                on_tight = np.abs(np.hypot(u - cu2, v - cv2) - R2) <= tight
                cand = [int(i) for i in fids
                        if on_tight[np.searchsorted(vun, vids[i])].all()]
                cand_ids = np.asarray(cand, dtype=np.int64)
                seed_ids = set(fids2)
                if len(cand):
                    E2 = adjacency([vids[i] for i in cand])
                    lab2 = components(len(cand), E2)
                    seed_labs = {int(lab2[j]) for j, i in enumerate(cand)
                                 if i in seed_ids}
                    fids2 = [int(cand_ids[j]) for j in range(len(cand))
                             if int(lab2[j]) in seed_labs]
                if not fids2:
                    continue
                support = np.searchsorted(vun, np.unique(np.concatenate(
                    [vids[i] for i in fids2])))
                if len(support) < min_circle_verts:
                    continue
                cu3, cv3, R3, res3 = circle_fit(
                    np.column_stack([u[support], v[support]]))
                if not (np.isfinite(R3) and R3 > 0
                        and CLUSTER_RESID_FLOOR < res3 / R3
                        < max_rel_resid / CLUSTER_RESID_SAFETY):
                    continue
                emit(cu3, cv3, R3, res3, support, fids2,
                     rows_extent=support)
                continue
            # angular extent from EVERY component vertex on this circle
            # (same tolerance band split_circle_clusters used), not just the
            # cluster's consumed inliers -- see emit(rows_extent)
            tol = (max(1e-3, max_rel_resid * R2)
                   if max_rel_resid else 1e-3)
            on_c = np.abs(np.hypot(u - cu2, v - cv2) - R2) < tol
            emit(cu2, cv2, R2, res2, inl, fids2,
                 rows_extent=np.flatnonzero(on_c))
    out.sort(key=lambda t: -t["radius"])
    return out


def recover_tangent_fillets(N, C, vids, vxyz, E, good, axes, min_faces=40,
                            max_rel_resid=1e-4, band_tol=0.002,
                            min_axial_frac=0.5):
    """Recover uncovered convex quarter-circle fillets between tangent planes.

    This additive fallback grows local strips, avoiding contamination by the
    large planar faces and corner blends in the original axis bands.
    """
    from collections import deque

    if len(E)==0 or len(N)==0:return []
    claimed=np.zeros(len(N),bool)
    for p in good: claimed[p["face_ids"]]=True
    adj=[[] for _ in range(len(N))]
    for u,v in E.tolist():
        adj[u].append(v);adj[v].append(u)
    out=[]
    gate=(max_rel_resid/CLUSTER_RESID_SAFETY if max_rel_resid else 1e-6)

    for a in axes:
        a=np.asarray(a,float)
        band=(np.abs(N@a)<band_tol)
        e1,e2=perp_basis(a)
        avail=band & ~claimed
        if np.count_nonzero(avail)<min_faces:continue
        # Visit only edges shared by available faces.
        ee=E[avail[E[:,0]] & avail[E[:,1]]]
        if len(ee)==0:continue
        dots=np.einsum("ij,ij->i",N[ee[:,0]],N[ee[:,1]])
        ang=np.degrees(np.arccos(np.clip(dots,-1,1)))
        ee=ee[(ang>.05)&(ang<=35)]
        for u,v in ee.tolist():
            if claimed[u] or claimed[v]:continue
            # The hinge must be parallel to this axis.
            cr=np.cross(N[u],N[v]);ln=np.linalg.norm(cr)
            if ln<1e-12 or abs(float(cr@a))/ln < .999:continue
            seed_ok=True
            for fi in (u,v):
                pv=vxyz[vids[fi]]
                if len(pv)!=3:
                    seed_ok=False
                    break
                edges=np.roll(pv,-1,axis=0)-pv
                lens=np.linalg.norm(edges,axis=1)
                if np.max(np.abs(edges@a)/np.maximum(lens,1e-15))<.99999:
                    seed_ok=False
                    break
            if not seed_ok:continue
            sv=np.unique(np.concatenate([vids[u],vids[v]]))
            P=vxyz[sv]
            mu=P.mean(axis=0)
            Q=np.column_stack([(P-mu)@e1,(P-mu)@e2])
            cu,cv,R,res=circle_fit(Q)
            if not(np.isfinite(R) and 1e-6<R<1e6):continue
            tol=max(2e-5,5e-6*R)
            if res>tol:continue
            center=mu+cu*e1+cv*e2
            # Convex seeds only.
            mid=C[u]-center;mid-=a*(mid@a)
            if float(mid@N[u])<=0:continue

            region=[u,v];seen={u,v};q=deque(region)
            next_refit=4
            while q:
                k=q.popleft()
                for nb in adj[k]:
                    if nb in seen or claimed[nb] or not band[nb]:continue
                    dd=float(np.clip(N[k]@N[nb],-1,1))
                    if dd < np.cos(np.radians(35)):continue
                    pp=vxyz[vids[nb]]-center
                    radial=pp-np.outer(pp@a,a)
                    grow_tol=max(tol, min(.002, .0005*R)) if len(region)<12 else tol
                    if np.max(np.abs(np.linalg.norm(radial,axis=1)-R))>grow_tol:continue
                    # Straight extruded strips have an edge parallel to the cylinder axis.
                    pv=vxyz[vids[nb]]
                    if len(pv)==3:
                        edges=np.roll(pv,-1,axis=0)-pv
                        lens=np.linalg.norm(edges,axis=1)
                        parallel=np.abs(edges@a)/np.maximum(lens,1e-15)
                        if np.max(parallel)<.99999:continue
                    mm=C[nb]-center;mm-=a*(mm@a)
                    if float(mm@N[nb])<=0:continue
                    seen.add(nb);region.append(nb);q.append(nb)
                    if len(region)>=next_refit:
                        rv=np.unique(np.concatenate([vids[i] for i in region]))
                        rp=vxyz[rv]
                        rm=rp.mean(axis=0)
                        rq=np.column_stack([(rp-rm)@e1,(rp-rm)@e2])
                        rc1,rc2,rR,rrs=circle_fit(rq)
                        if np.isfinite(rR) and rR>0:
                            center=rm+rc1*e1+rc2*e2
                            R=rR
                            tol=max(5e-6,3e-6*R)
                        next_refit=len(region)*2
            if len(region)<min_faces:continue
            vv=np.unique(np.concatenate([vids[i] for i in region]))
            P=vxyz[vv];mu=P.mean(axis=0)
            Q=np.column_stack([(P-mu)@e1,(P-mu)@e2])
            cu,cv,R,res=circle_fit(Q)
            if not(np.isfinite(R) and R>0 and CLUSTER_RESID_FLOOR < res/R < gate):continue
            point=mu+cu*e1+cv*e2
            t=(P-point)@a
            if np.ptp(t)<min_axial_frac*R:continue
            start,span,full=angular_extent(np.arctan2(Q[:,1]-cv,Q[:,0]-cu))
            if full or abs(span-90)>.5:continue

            # Require tangent planar supports at both ends of the quarter arc.
            supports=[]
            for k in region:
                for nb in adj[k]:
                    if nb in seen or not band[nb]:continue
                    dd=float(np.clip(N[k]@N[nb],-1,1))
                    if dd < np.cos(np.radians(35)):continue
                    n=N[nb]
                    pp=vxyz[vids[nb]]-point
                    radial=pp-np.outer(pp@a,a)
                    if np.max(np.abs(np.linalg.norm(radial,axis=1)-R))<=tol:continue
                    # Supporting plane must be tangent to the fitted cylinder.
                    dist=float((C[nb]-point)@n)
                    if abs(dist-R)>max(1e-3,1e-4*R):continue
                    if not any(float(n@m)>.9999 for m in supports):
                        supports.append(n)
            tangent=any(abs(float(supports[i]@supports[j]))<.01
                for i in range(len(supports)) for j in range(i+1,len(supports)))
            if not tangent:continue
            rr=np.hypot(Q[:,0]-cu,Q[:,1]-cv)
            pt={"type":"cylinder","axis":[float(x) for x in a],
                 "point":[float(x) for x in point],"radius":float(R),
                 "resid":float(res),"rel_resid":float(res/R),
                 "n_faces":len(region),"n_verts":int(len(vv)),
                 "face_ids":sorted(int(i) for i in region),
                 "angle_start_deg":start,"angle_span_deg":span,"full_circle":full,
                 "axial_span":[float(t.min()),float(t.max())],
                 "r_min":float(rr.min()),"r_max":float(rr.max())}
            out.append(pt);claimed[region]=True
    return out


def _refine_cylinder_axis(P, a, center, R, max_iter=6):
    """Gauss-Newton refinement of cylinder (axis, center, radius) directly on
    3D vertices P. Eliminates float32 face-normal tilt error on irregular
    triangulations where normal-covariance axis drift inflates radial residuals
    over long axial spans."""
    a = np.asarray(a, float)
    an = float(np.linalg.norm(a))
    if an < 1e-12:
        return a, np.asarray(center, float), float(R), float("inf")
    a = a / an
    c = np.asarray(center, float).copy()
    R = float(R)
    for _ in range(max_iter):
        e1, e2 = perp_basis(a)
        D = P - c
        t = D @ a
        u = D @ e1
        v = D @ e2
        r = np.hypot(u, v)
        if np.any(r < 1e-12):
            break
        rx = u / r
        ry = v / r
        J = np.column_stack([-rx * t, -ry * t, -rx, -ry, -np.ones_like(r)])
        rhs = -(r - R)
        try:
            step, *_ = np.linalg.lstsq(J, rhs, rcond=None)
        except np.linalg.LinAlgError:
            break
        if not np.all(np.isfinite(step)):
            break
        a_new = a + step[0] * e1 + step[1] * e2
        an = float(np.linalg.norm(a_new))
        if an < 1e-12:
            break
        a_new /= an
        c_new = c + step[2] * e1 + step[3] * e2
        R_new = R + float(step[4])
        if not (np.isfinite(R_new) and 1e-6 < R_new < 1e6):
            break
        e1n, e2n = perp_basis(a_new)
        Dn = P - c_new
        rn = np.hypot(Dn @ e1n, Dn @ e2n)
        rms_old = float(np.sqrt(np.mean((r - R) ** 2)))
        rms_new = float(np.sqrt(np.mean((rn - R_new) ** 2)))
        if rms_new > rms_old * 1.001 + 1e-15:
            break
        a, c, R = a_new, c_new, R_new
        if float(np.linalg.norm(step[:2])) < 1e-9 and abs(step[4]) < 1e-11:
            break
    e1, e2 = perp_basis(a)
    D = P - c
    r = np.hypot(D @ e1, D @ e2)
    res = float(np.sqrt(np.mean((r - R) ** 2)))
    return a, c, R, res


def recover_supported_fillets(N, C, vids, vxyz, E, good, axes,
                              min_faces=40, max_rel_resid=1e-4,
                              band_tol=0.002, min_axial_frac=0.5):
    """Recover uncovered tangent fillets (convex or concave, arbitrary axis).

    Uses radial face normals and 3D vertex axis refinement so irregular
    triangulations without axial triangle edges and small-face-count rib
    fillets (e.g. 16-face vertical concave fillets or oblique horizontal rib
    fillets) are recovered cleanly, gated on tangent planar supports at both
    ends of the arc.
    """
    from collections import deque

    if len(E) == 0 or len(N) == 0:
        return []
    E = np.asarray(E, dtype=np.int64)
    claimed = np.zeros(len(N), dtype=bool)
    for p in good:
        claimed[p["face_ids"]] = True

    dots = np.einsum("ij,ij->i", N[E[:, 0]], N[E[:, 1]])
    cos35 = float(np.cos(np.radians(35.0)))
    # Dihedral floor of 1.0 deg skips ultra-fine corner-sphere meshes
    # (whose fine fillets are already captured by the main band pass).
    seed_mask = (
        (dots < float(np.cos(np.radians(1.0))))
        & (dots >= cos35)
        & (~claimed[E[:, 0]])
        & (~claimed[E[:, 1]])
    )
    seed_edges = E[seed_mask]
    if len(seed_edges) == 0:
        return []
    order = np.argsort(dots[seed_mask], kind="stable")
    seed_edges = seed_edges[order]

    adj = [[] for _ in range(len(N))]
    for u_i, v_i in E.tolist():
        adj[u_i].append(v_i)
        adj[v_i].append(u_i)

    out = []
    tried_u = set()
    min_support = max(6, min(12, int(min_faces)))
    gate = (max_rel_resid / CLUSTER_RESID_SAFETY if max_rel_resid else 1e-6)
    cos25 = float(np.cos(np.radians(25.0)))
    axes_arr = [np.asarray(ax, float) for ax in axes]

    def radial(P, center, a):
        D = P - center
        return D - np.outer(D @ a, a) if D.ndim == 2 else D - a * float(D @ a)

    def fit(region, a):
        vv = np.unique(np.concatenate([vids[i] for i in region]))
        P = vxyz[vv]
        mu = P.mean(axis=0)
        e1, e2 = perp_basis(a)
        Q = np.column_stack(((P - mu) @ e1, (P - mu) @ e2))
        cu, cv, R, res = circle_fit(Q)
        return mu + cu * e1 + cv * e2, R, res, vv

    for u, v in seed_edges.tolist():
        if claimed[u] or claimed[v] or u in tried_u:
            continue
        cr = np.cross(N[u], N[v])
        ln = float(np.linalg.norm(cr))
        if ln < 1e-12:
            continue
        a = cr / ln

        # Gather a small local neighborhood with a common cylinder axis.
        region = [u, v]
        seen = {u, v}
        q = deque(region)
        while q and len(region) < 8:
            k = q.popleft()
            for nb in adj[k]:
                if nb in seen or claimed[nb]:
                    continue
                if float(N[k] @ N[nb]) < cos35:
                    continue
                if abs(float(N[nb] @ a)) > band_tol:
                    continue
                seen.add(nb)
                region.append(nb)
                q.append(nb)
        # Fast reject on doubly-curved surfaces (e.g. corner spheres) where
        # neighbors curve out of the band and fail to form a 3-face seed.
        if len(region) < 3:
            tried_u.add(u)
            continue

        M = N[region]
        w, vec = np.linalg.eigh(M.T @ M)
        if w[1] <= 1e-10:
            tried_u.add(u)
            continue
        ar = vec[:, 0]
        if float(ar @ a) < 0:
            ar = -ar
        a = ar / float(np.linalg.norm(ar))

        # Estimate center from radial normals.
        e1, e2 = perp_basis(a)
        origin = C[u]
        A_mat = []
        b_vec = []
        for i in region:
            n0 = float(N[i] @ e1)
            n1 = float(N[i] @ e2)
            d = C[i] - origin
            x, y = float(d @ e1), float(d @ e2)
            A_mat.append([n1, -n0])
            b_vec.append(x * n1 - y * n0)
        A_mat = np.asarray(A_mat)
        b_vec = np.asarray(b_vec)
        if np.linalg.matrix_rank(A_mat, tol=1e-6) < 2:
            tried_u.add(u)
            continue
        sol = np.linalg.lstsq(A_mat, b_vec, rcond=None)[0]
        center = origin + sol[0] * e1 + sol[1] * e2

        seed_p = vxyz[np.unique(np.concatenate([vids[u], vids[v]]))]
        R = float(np.median(np.linalg.norm(radial(seed_p, center, a), axis=1)))
        if not (np.isfinite(R) and 1e-6 < R < 1e6):
            tried_u.add(u)
            continue
        d_u = radial(C[u], center, a)
        sign = 1.0 if float(d_u @ N[u]) > 0 else -1.0

        def compatible(i, center_c, a_c, R_c, tol_c):
            if claimed[i]:
                return False
            if abs(float(N[i] @ a_c)) > band_tol:
                return False
            P_i = vxyz[vids[i]]
            rr_i = np.linalg.norm(radial(P_i, center_c, a_c), axis=1)
            if np.max(np.abs(rr_i - R_c)) > tol_c:
                return False
            dd = radial(C[i], center_c, a_c)
            dn = float(np.linalg.norm(dd))
            if dn < 1e-12:
                return False
            return sign * float(dd @ N[i]) / dn >= cos25

        tol = max(3e-5, 2e-5 * R)
        local = [i for i in region if compatible(i, center, a, R, max(tol, 0.01 * R))]
        if u not in local or v not in local or len(local) < 3:
            tried_u.add(u)
            continue
        try:
            c2, R2, _res2, _ = fit(local, a)
        except np.linalg.LinAlgError:
            tried_u.add(u)
            continue
        if np.isfinite(R2) and 1e-6 < R2 < 1e6:
            center, R = c2, R2
        tol = max(3e-5, 2e-5 * R)
        if not (compatible(u, center, a, R, max(tol, 1e-4))
                and compatible(v, center, a, R, max(tol, 1e-4))):
            tried_u.add(u)
            continue

        grown = [u, v]
        seen = {u, v}
        q = deque(grown)
        next_refit = 4
        while q:
            k = q.popleft()
            for nb in adj[k]:
                if nb in seen or claimed[nb]:
                    continue
                if float(N[k] @ N[nb]) < cos35:
                    continue
                if compatible(nb, center, a, R, tol):
                    seen.add(nb)
                    grown.append(nb)
                    q.append(nb)
                    if len(grown) >= next_refit:
                        M_g = N[grown]
                        _wg, vecg = np.linalg.eigh(M_g.T @ M_g)
                        ar = vecg[:, 0]
                        if float(ar @ a) < 0:
                            ar = -ar
                        if abs(float(ar @ a)) > 0.999:
                            ar = ar / float(np.linalg.norm(ar))
                            c2, R2, res2, _ = fit(grown, ar)
                            if (np.isfinite(R2) and 1e-6 < R2 < 1e6
                                    and res2 <= max(tol, 1e-4)):
                                a, center, R = ar, c2, R2
                        next_refit = len(grown) * 2

        if len(grown) < min_support:
            tried_u.add(u)
            continue

        # Final fit with 3D vertex Gauss-Newton axis refinement.
        M = N[grown]
        _w, vec = np.linalg.eigh(M.T @ M)
        ar = vec[:, 0]
        if float(ar @ a) < 0:
            ar = -ar
        a = ar / float(np.linalg.norm(ar))
        center, R, res, vv = fit(grown, a)
        if not (np.isfinite(R) and 1e-6 < R < 1e6):
            tried_u.add(u)
            continue
        P = vxyz[vv]
        a, center, R, res = _refine_cylinder_axis(P, a, center, R)
        # Prefer an existing candidate axis when it agrees and preserves fit quality.
        for ax in axes_arr:
            if abs(float(ax @ a)) > float(np.cos(np.radians(0.05))):
                if np.max(np.abs(M @ ax)) <= band_tol:
                    c_ax, R_ax, res_ax, _ = fit(grown, ax)
                    if (np.isfinite(R_ax) and 1e-6 < R_ax < 1e6
                            and res_ax / R_ax < gate):
                        a, center, R, res = ax.copy(), c_ax, R_ax, res_ax
                        break

        if not (np.isfinite(R) and 1e-6 < R < 1e6):
            tried_u.add(u)
            continue
        if not (CLUSTER_RESID_FLOOR < res / R < gate):
            tried_u.add(u)
            continue
        t = (P - center) @ a
        if np.ptp(t) < min_axial_frac * R:
            tried_u.add(u)
            continue
        e1, e2 = perp_basis(a)
        D = P - center
        th_deg = np.sort(np.degrees(np.arctan2(D @ e2, D @ e1)))
        start, span, full = angular_extent(np.radians(th_deg))
        if full or span < 40.0 or span > 180.5:
            tried_u.add(u)
            continue
        if len(np.unique(np.round(th_deg, 1))) < 4:
            tried_u.add(u)
            continue
        gaps_d = np.diff(np.concatenate([th_deg, [th_deg[0] + 360.0]]))
        gaps_d.sort()
        if float(gaps_d[-2]) > 0.65 * span:
            tried_u.add(u)
            continue

        normals = np.unique(np.round(N[grown], 3), axis=0)
        if len(normals) < 4:
            tried_u.add(u)
            continue

        # Both angular ends must meet a tangent supporting plane.
        supports = []
        tol = max(3e-5, 2e-5 * R)
        for k in grown:
            for nb in adj[k]:
                if nb in seen:
                    continue
                if float(N[k] @ N[nb]) < cos35:
                    continue
                n = N[nb]
                if abs(float(n @ a)) > band_tol:
                    continue
                dist = float((C[nb] - center) @ n)
                if abs(dist - sign * R) > max(1e-3, 5e-4 * R):
                    continue
                pp = radial(vxyz[vids[nb]], center, a)
                if np.max(np.abs(np.linalg.norm(pp, axis=1) - R)) <= tol:
                    continue
                if not any(float(n @ m) > 0.9999 for m in supports):
                    supports.append(n.copy())
        tangent = False
        for i in range(len(supports)):
            for j in range(i + 1, len(supports)):
                angle = float(np.degrees(np.arccos(
                    np.clip(float(supports[i] @ supports[j]), -1.0, 1.0))))
                if abs(angle - span) <= 1.0:
                    tangent = True
                    break
            if tangent:
                break
        if not tangent:
            tried_u.add(u)
            continue

        # Canonical axis sign.
        nz = np.flatnonzero(np.abs(a) > 1e-9)
        idx = int(nz[0]) if len(nz) else 0
        if a[idx] < 0:
            a = -a
            e1, e2 = perp_basis(a)
            D = P - center
            start, span, full = angular_extent(np.arctan2(D @ e2, D @ e1))
            t = (P - center) @ a
        rr = np.linalg.norm(radial(P, center, a), axis=1)
        pt = {
            "type": "cylinder",
            "axis": [float(x) for x in a],
            "point": [float(x) for x in center],
            "radius": float(R),
            "resid": float(res),
            "rel_resid": float(res / R),
            "n_faces": len(grown),
            "n_verts": int(len(vv)),
            "face_ids": sorted(int(i) for i in grown),
            "angle_start_deg": start,
            "angle_span_deg": span,
            "full_circle": full,
            "axial_span": [float(t.min()), float(t.max())],
            "r_min": float(rr.min()),
            "r_max": float(rr.max()),
        }
        out.append(pt)
        claimed[grown] = True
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


def _coplanar_face_mask(N, E, cos_tol=1.0 - 1e-10):
    """Faces that share an exact coplanar edge (flat planar walls)."""
    mask = np.zeros(len(N), dtype=bool)
    if len(E) == 0:
        return mask
    cos_e = np.einsum("ij,ij->i", N[E[:, 0]], N[E[:, 1]])
    cop = cos_e >= cos_tol
    if np.any(cop):
        mask[E[cop, 0]] = True
        mask[E[cop, 1]] = True
    return mask


def _cylindrical_band_mask(N, a, band_tol, UH, ang, g1, g2, has_coplanar,
                           hinge_ang_tol_deg=5.0, smooth_max_deg=30.0):
    """Band faces perpendicular to `a`, excluding corner-sphere blend faces.

    Doubly-curved blend faces (e.g. rolling-ball corner spheres) near the
    equator (|n . a| < band_tol) can touch the ends of a cylindrical fillet
    and leak off-circle, axially-inflated vertices into the band component.
    Such faces lack an axial hinge edge along `a`, are not part of a flat
    coplanar wall, and carry a smooth non-axial hinge edge (curving out of
    the plane perpendicular to `a`).  True cylindrical faces (which carry an
    axial hinge along `a`) and flat wall faces (which share exact coplanar
    edges and bridge split cylindrical fillets) are preserved.
    """
    band = np.abs(N @ a) < band_tol
    if len(UH) == 0:
        return band
    cos_tol = float(np.cos(np.radians(hinge_ang_tol_deg)))
    h_dot = np.abs(UH @ a)

    ax_hinge = band[g1] & band[g2] & (h_dot >= cos_tol)
    has_ax = np.zeros(len(N), dtype=bool)
    if np.any(ax_hinge):
        has_ax[g1[ax_hinge]] = True
        has_ax[g2[ax_hinge]] = True

    non_ax_smooth = (ang < smooth_max_deg) & (h_dot < cos_tol)
    has_non_ax_smooth = np.zeros(len(N), dtype=bool)
    if np.any(non_ax_smooth):
        has_non_ax_smooth[g1[non_ax_smooth]] = True
        has_non_ax_smooth[g2[non_ax_smooth]] = True

    excl = band & (~has_ax) & (~has_coplanar) & has_non_ax_smooth
    return band & (~excl)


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

    has_coplanar = _coplanar_face_mask(N, E)
    good = []
    examined_axes = []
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
        examined_axes.append(a)
        # Band connectivity: faces whose normals are perpendicular to the
        # candidate axis, joined via FULL adjacency. Hinge-edge-only graphs
        # fragment a tessellated cylinder into perfect-matching pairs (each
        # side triangle shares exactly one hinge edge with its neighbour; the
        # in-quad diagonal joins coplanar triangles -> filtered by min_ang),
        # so band faces + full adjacency is the topologically correct
        # "same surface" connectivity. fit_patches then gates on the circle
        # fit residual to reject spurious bands on general curvature.
        band = _cylindrical_band_mask(N, a, band_tol, UH, ang, g1, g2,
                                      has_coplanar,
                                      hinge_ang_tol_deg=max(merge, 5.0))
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

    # Preserve existing detections; append only previously uncovered fillets.
    # Plate-style perimeter fillets run along the principal axes. Avoid
    # repeating the local search for hundreds of noisy corner-blend axes.
    examined_axes = [ax for ax in examined_axes
                     if np.max(np.abs(ax)) > 0.999999]
    recovered = recover_tangent_fillets(
        N, C, vids, vxyz, E, good, examined_axes,
        min_faces=min_faces, max_rel_resid=max_rel_resid,
        band_tol=band_tol,
        min_axial_frac=max(min_axial_frac, 8.0 * band_tol))
    for pt in recovered:
        a = pt["axis"]
        print(f"  recovered tangent fillet: axis=({a[0]:+.4f},{a[1]:+.4f},{a[2]:+.4f})"
              f"  faces={pt['n_faces']}  R={pt['radius']:.4f}")
    good.extend(recovered)
    supported = recover_supported_fillets(
        N, C, vids, vxyz, E, good, examined_axes,
        min_faces=min_faces, max_rel_resid=max_rel_resid,
        band_tol=band_tol,
        min_axial_frac=max(min_axial_frac, 8.0 * band_tol))
    for pt in supported:
        a = pt["axis"]
        print(f"  recovered supported fillet: axis=({a[0]:+.4f},{a[1]:+.4f},{a[2]:+.4f})"
              f"  faces={pt['n_faces']}  R={pt['radius']:.4f}  span={pt['angle_span_deg']:.1f}deg")
    good.extend(supported)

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
