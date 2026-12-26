#!/usr/bin/env python3
"""
cylfit.py -- Does this STEP contain analytic cylinders, or is it a faceted mesh?
Usage: python cylfit.py [path.step]
"""
import sys
import numpy as np

DEFAULT = "inbox/MP5_Stock_with_A3_v2.step"


def load(path):
    """Return (N unit face normals, C face centroids, per-face vertex arrays, geomType histogram)."""
    import cadquery as cq
    s = cq.importers.importStep(path)
    faces = s.faces().vals()
    N, C, V, gt = [], [], [], {}
    for f in faces:
        n = f.normalAt()
        N.append((n.x, n.y, n.z))
        c = f.Center()
        C.append((c.x, c.y, c.z))
        t = str(f.geomType())
        gt[t] = gt.get(t, 0) + 1
        pts = [v.Center() for v in f.Vertices()]
        V.append(np.array([(p.x, p.y, p.z) for p in pts], float).reshape(-1, 3))
    N = np.asarray(N, float).reshape(-1, 3)
    C = np.asarray(C, float).reshape(-1, 3)
    N /= np.linalg.norm(N, axis=1, keepdims=True)
    return N, C, V, gt


def perp_basis(a):
    """Two unit vectors spanning the plane orthogonal to a."""
    a = np.asarray(a, float)
    a = a / np.linalg.norm(a)
    t = np.array([1.0, 0.0, 0.0]) if abs(a[0]) < 0.9 else np.array([0.0, 1.0, 0.0])
    e1 = np.cross(a, t); e1 /= np.linalg.norm(e1)
    e2 = np.cross(a, e1); e2 /= np.linalg.norm(e2)
    return e1, e2


def circle_fit(P):
    """Kasa algebraic circle fit to Nx2 points -> (cu, cv, R, resid_rms)."""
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


def candidate_axes(U, counts, max_u=1500, max_pairs=2_000_000,
                   rng=None, top_k=200, min_count=2):
    """Candidate cylinder axes = directions orthogonal to >=2 facet normals."""
    keep = np.flatnonzero(counts >= min_count)
    if len(keep) < 50:                 # every normal unique -> random sample instead
        idx = np.arange(len(U))
        keep = idx if len(idx) <= max_u else rng.choice(idx, max_u, replace=False)
    elif len(keep) > max_u:
        keep = keep[np.argsort(-counts[keep])[:max_u]]

    Uu = U[keep]
    n = len(Uu)
    if n < 2:
        return np.zeros((0, 3)), np.zeros(0, dtype=np.int64)

    ii, jj = np.triu_indices(n, k=1)
    pairs = np.stack([ii, jj], axis=1)
    if len(pairs) > max_pairs:
        pairs = pairs[rng.choice(len(pairs), max_pairs, replace=False)]

    ax = np.cross(Uu[pairs[:, 0]], Uu[pairs[:, 1]])
    del pairs, ii, jj
    ln = np.linalg.norm(ax, axis=1)
    good = ln > 1e-9
    ax = ax[good] / ln[good, None]

    # canonical sign so +a and -a collapse to one bucket
    sig = np.abs(ax) > 1e-6
    first = sig.argmax(axis=1)
    sgn = np.take_along_axis(ax, first[:, None], axis=1).ravel()
    ax = ax * np.where(sgn < 0, -1.0, 1.0)[:, None]
    ax = np.round(ax, 3)
    ax /= np.linalg.norm(ax, axis=1, keepdims=True)

    Uax, cnt = np.unique(ax, axis=0, return_counts=True)
    order = np.argsort(-cnt)
    return Uax[order][:top_k], cnt[order][:top_k]


def main(path=DEFAULT, ang_deg=1.0, min_facets=30, rel_tol=1e-4):
    N, C, V, gt = load(path)
    print(f"file: {path}   faces: {len(N)}")
    print("face geomType histogram:",
          dict(sorted(gt.items(), key=lambda kv: -kv[1])[:8]))

    key = np.round(N, 4)
    U, inv, counts = np.unique(key, axis=0, return_inverse=True,
                               return_counts=True)
    U = U / np.linalg.norm(U, axis=1, keepdims=True)
    inv = np.asarray(inv).ravel()          # numpy>=2 may hand back (n,1)

    hist = np.bincount(counts)
    print(f"unique normal dirs: {len(U)}  max multiplicity: {int(counts.max())}"
          f"  dirs with count>=2: {int((counts >= 2).sum())}")
    print("normal-direction multiplicity histogram {count: n_dirs}:",
          {int(k): int(v) for k, v in enumerate(hist) if v and k <= 16})

    rng = np.random.default_rng(0)
    axes, support = candidate_axes(U, counts, rng=rng)
    print(f"candidate axes: {len(axes)}   top support: {support[:12].tolist()}")

    thr = np.sin(np.radians(ang_deg))
    rows = []
    for a in axes:
        fmask = (np.abs(U @ a) < thr)[inv]
        nfac = int(fmask.sum())
        if nfac < min_facets:
            continue
        pts = np.vstack([V[i] for i in np.flatnonzero(fmask)])
        if len(pts) < 3:
            continue
        e1, e2 = perp_basis(a)
        P = np.column_stack([(pts - C.mean(0)) @ e1, (pts - C.mean(0)) @ e2])
        mu = P.mean(0)
        cu, cv, R, resid = circle_fit(P - mu)
        if R <= 0:
            continue
        rows.append((resid / R, resid, R, nfac, len(pts), a))

    rows.sort(key=lambda r: r[0])
    good = [r for r in rows if r[0] < rel_tol]
    print(f"\naxes tested with >= {min_facets} facets: {len(rows)}"
          f"   passing rel-resid < {rel_tol:g}: {len(good)}")
    for rel, resid, R, nfac, npts, a in good[:25]:
        print(f"  axis=({a[0]:+.4f},{a[1]:+.4f},{a[2]:+.4f}) facets={nfac:6d}"
              f" verts={npts:6d} R={R:10.4f} rel-resid={rel:.2e}")
    print("  --- worst 5 (planar families rejected) ---")
    for rel, resid, R, nfac, npts, a in rows[-5:]:
        print(f"  axis=({a[0]:+.4f},{a[1]:+.4f},{a[2]:+.4f}) facets={nfac:6d}"
              f" verts={npts:6d} R={R:10.4f} rel-resid={rel:.2e}")

    cyl = sum(v for k, v in gt.items() if "CYL" in k.upper())
    curved = sum(v for k, v in gt.items()
                 if any(t in k.upper() for t in ("CYL", "SPHERE", "TORUS",
                                                 "BSPLINE", "REVOLU", "SURFACE")))
    print(f"\nVERDICT: analytic curved faces = {curved} (CYLINDER = {cyl}) -> "
          + ("ANALYTIC cylinders present" if cyl else
             "PURELY FACETED MESH (radii below are fits, not geometry)"))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else DEFAULT)
