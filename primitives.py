#!/usr/bin/env python3
"""Optional sphere and torus patch detection for STEP and STL inputs.

Default hinge.py / planes.py / reconstruct.py output is unchanged: this module
is opt-in and writes a separate JSON consumed optionally by reconstruct.py.

Usage:
  python primitives.py source.stl|source.step [out.json]

Sphere detection:
  * Analytic STEP files: reads GeomAbs_Sphere faces directly from the B-rep.
  * Tessellated STL meshes: seeds from non-planar, doubly-curved local face
    neighborhoods (rejecting planes, cylinders, and cones via the 2nd
    eigenvalue of the local face-normal covariance), fits an algebraic Kasa
    sphere refined by Gauss-Newton geometric least squares, grows the
    connected face component subject to radial and normal-alignment gates,
    and accepts components that pass support, residual, and solid-angle
    sphericity checks.

Torus detection:
  * Analytic STEP files: reads GeomAbs_Torus faces directly from the B-rep.
  * Tessellated STL meshes: doubly-curved seeds, linear revolution-axis
    estimation, (rho, z) profile circle fit, Gauss-Newton refinement, and
    connected growth with residual, support, and span gates.
"""
import json
import os
import sys
import time
from collections import deque

import numpy as np

import hinge


def _canon_axis(a):
    a = np.asarray(a, float)
    n = np.linalg.norm(a)
    if not np.isfinite(n) or n < 1e-12:
        return None
    a = a / n
    i = int(np.argmax(np.abs(a) > 1e-9))
    if a[i] < 0:
        a = -a
    return a


def _algebraic_sphere_fit(P):
    """Kasa algebraic sphere fit on Nx3 points -> (center, radius) or (None, None)."""
    if len(P) < 4:
        return None, None
    mu = P.mean(axis=0)
    X = P - mu
    A = np.column_stack([2.0 * X, np.ones(len(X))])
    b = np.einsum("ij,ij->i", X, X)
    try:
        sol, *_ = np.linalg.lstsq(A, b, rcond=None)
    except np.linalg.LinAlgError:
        return None, None
    dc = sol[:3]
    r2 = float(sol[3] + np.dot(dc, dc))
    if not np.isfinite(r2) or r2 <= 1e-16:
        return None, None
    c = mu + dc
    r = float(np.sqrt(r2))
    if not (np.all(np.isfinite(c)) and np.isfinite(r) and r > 1e-8):
        return None, None
    return c, r


def _refine_sphere_gn(P, c, r, max_iter=12, tol=1e-11):
    """Gauss-Newton geometric sphere fit minimizing sum((||p_i - c|| - r)^2)."""
    c = np.asarray(c, float).copy()
    r = float(r)
    for _ in range(max_iter):
        diff = P - c
        dist = np.linalg.norm(diff, axis=1)
        if np.any(dist < 1e-12):
            break
        u = diff / dist[:, None]
        res = dist - r
        # Jacobian of (||p - c|| - r) w.r.t. [cx, cy, cz, r] is [-u, -1]
        J = np.column_stack([-u, -np.ones(len(P))])
        try:
            step, *_ = np.linalg.lstsq(J, -res, rcond=None)
        except np.linalg.LinAlgError:
            break
        if not np.all(np.isfinite(step)):
            break
        c_new = c + step[:3]
        r_new = r + float(step[3])
        if r_new <= 1e-8:
            break
        c, r = c_new, r_new
        if float(np.linalg.norm(step)) <= tol * max(r, 1.0):
            break
    dist = np.linalg.norm(P - c, axis=1)
    err = np.abs(dist - r)
    rms = float(np.sqrt(np.mean(err ** 2)))
    max_err = float(err.max())
    return c, r, rms, max_err


def _dense_seed_floor(n_faces):
    """Fallback seed floor for dense meshes.

    Normal covariance over a fixed depth-2 ring decreases approximately as
    1/n_faces. Only used when the original seed gate yields no candidates;
    the positive floor still rejects planar neighborhoods.
    """
    return min(1e-4, 1.0 / max(int(n_faces), 1))


def _build_adj(n_faces, E):
    adj = [[] for _ in range(n_faces)]
    for a, b in E:
        ia, ib = int(a), int(b)
        adj[ia].append(ib)
        adj[ib].append(ia)
    return adj


def _k_ring(seed, adj, depth=2, N=None, min_edge_cos=None):
    seen = {int(seed)}
    q = deque([(int(seed), 0)])
    while q:
        u, d = q.popleft()
        if d >= depth:
            continue
        for v in adj[u]:
            if v not in seen:
                if N is not None and min_edge_cos is not None:
                    if float(N[u] @ N[v]) < min_edge_cos:
                        continue
                seen.add(v)
                q.append((v, d + 1))
    return sorted(seen)


def _grow_component(seed, adj, eligible, N=None, min_edge_cos=None):
    if not eligible[seed]:
        return []
    seen = {int(seed)}
    q = deque([int(seed)])
    while q:
        u = q.popleft()
        for v in adj[u]:
            if eligible[v] and v not in seen:
                if N is not None and min_edge_cos is not None:
                    if float(N[u] @ N[v]) < min_edge_cos:
                        continue
                seen.add(v)
                q.append(v)
    return sorted(seen)


def _eligible_faces(c, r, sign, N, C, tri_vids, vxyz, v_tol, normal_cos_tol):
    vdist = np.linalg.norm(vxyz - c, axis=1)
    vok = np.abs(vdist - r) <= v_tol
    f_vok = vok[tri_vids[:, 0]] & vok[tri_vids[:, 1]] & vok[tri_vids[:, 2]]
    if not np.any(f_vok):
        return f_vok
    idx = np.flatnonzero(f_vok)
    d = C[idx] - c
    dn = np.linalg.norm(d, axis=1)
    good = dn > 1e-12
    ok = np.zeros(len(N), dtype=bool)
    if not np.any(good):
        return ok
    idx = idx[good]
    u = d[good] / dn[good, None]
    ndot = np.einsum("ij,ij->i", N[idx], u)
    ok[idx] = (sign * ndot) >= normal_cos_tol
    return ok


def _estimate_cap_plane(P, c, r, full_sphere):
    """Estimate bounding plane for a partial spherical cap (e.g. hemisphere).

    Returns {"normal": [...], "offset": float} if boundary points lie cleanly
    on a plane, otherwise None.
    """
    if full_sphere or len(P) < 6:
        return None
    # Use the mean direction of vertices from center as the cap axis candidate
    u = P - c
    un = np.linalg.norm(u, axis=1, keepdims=True)
    u = u / np.maximum(un, 1e-12)
    mean_u = u.mean(axis=0)
    mn = float(np.linalg.norm(mean_u))
    if mn < 1e-3:
        return None
    axis = mean_u / mn
    proj = (P - c) @ axis
    # For a hemisphere/cap, minimum projection along axis is the rim plane
    pmin = float(proj.min())
    rim = P[proj <= pmin + 0.05 * r]
    if len(rim) < 4:
        return None
    # Check planarity of rim vertices along axis
    rim_proj = (rim - c) @ axis
    if float(rim_proj.max() - rim_proj.min()) > 0.05 * r:
        return None
    offset = float(np.dot(c, axis) + np.median(rim_proj))
    return {
        "normal": [float(x) for x in axis],
        "offset": offset,
    }


def detect_mesh_spheres(N, C, vids, vxyz, max_rel_resid=1e-4, min_faces=6,
                        min_verts=6, min_interior_verts=1, normal_cos_tol=0.90,
                        max_seeds=600):
    """Detect spherical patches on a triangulated mesh.

    Returns a deduplicated list of sphere patch dicts sorted by descending
    face count.
    """
    n_faces = len(N)
    if n_faces < min_faces:
        return []
    tri_mask = np.array([len(ids) == 3 for ids in vids], dtype=bool)
    if not np.all(tri_mask):
        return []
    tri_vids = np.asarray(vids, dtype=np.int64)
    E = hinge.adjacency(vids)
    if len(E) == 0:
        return []
    adj = _build_adj(n_faces, E)
    v_faces = [[] for _ in range(len(vxyz))]
    for fi in range(n_faces):
        a_v, b_v, c_v = tri_vids[fi]
        v_faces[int(a_v)].append(fi)
        v_faces[int(b_v)].append(fi)
        v_faces[int(c_v)].append(fi)

    # Identify curved faces whose local neighborhood normals are doubly curved
    # (rejects planes AND cylinders/cones whose local normal variation is 1D).
    curved = []
    fallback_curved = []
    fallback_dot_tol = min(5e-4, max(1e-9, 0.25 / max(n_faces, 1)))
    for f in range(n_faces):
        nbs = adj[f]
        if len(nbs) < 2:
            continue
        min_dot = float((N[nbs] @ N[f]).min())
        if min_dot < 0.9995:
            curved.append(f)
        elif not curved and min_dot < 1.0 - fallback_dot_tol:
            fallback_curved.append(f)
    if not curved:
        curved = fallback_curved
    if not curved:
        return []

    if len(curved) > max_seeds:
        step = len(curved) / float(max_seeds)
        seeds = [curved[int(i * step)] for i in range(max_seeds)]
    else:
        seeds = curved

    claimed = np.zeros(n_faces, dtype=bool)
    found = []
    seed_floor = 1e-4
    passed_seed_gate = False

    def _sphere_seeds():
        nonlocal seed_floor
        yield from seeds
        if not passed_seed_gate:
            relaxed = _dense_seed_floor(n_faces)
            if relaxed < seed_floor:
                seed_floor = relaxed
                yield from seeds

    smooth_cos = float(np.cos(np.radians(35.0)))
    for s in _sphere_seeds():
        if claimed[s]:
            continue
        ring = _k_ring(s, adj, depth=2, N=N, min_edge_cos=smooth_cos)
        if len(ring) < 4:
            continue
        Nf = N[ring]
        # Double-curvature gate: normal covariance must have 2 substantial
        # eigenvalues (planes have 0, cylinders/cones have 1).
        dN = Nf - Nf.mean(axis=0)
        covN = (dN.T @ dN) / float(len(Nf))
        wN = np.linalg.eigvalsh(covN)
        if wN[2] < seed_floor or wN[1] < 0.05 * wN[2]:
            continue
        passed_seed_gate = True

        rv = np.unique(tri_vids[ring].ravel())
        if len(rv) < 5:
            continue
        c0, r0 = _algebraic_sphere_fit(vxyz[rv])
        if c0 is None or r0 <= 1e-6 or r0 > 1e6:
            continue
        c1, r1, rms1, _ = _refine_sphere_gn(vxyz[rv], c0, r0, max_iter=6)
        if rms1 / r1 > max(5.0 * max_rel_resid, 5e-3):
            continue

        # Determine orientation sign from seed face
        dc_s = C[s] - c1
        dn_s = float(np.linalg.norm(dc_s))
        if dn_s < 1e-12:
            continue
        nd_s = float(np.dot(N[s], dc_s / dn_s))
        if abs(nd_s) < normal_cos_tol:
            continue
        sign = 1.0 if nd_s >= 0.0 else -1.0

        # Grow -> refine -> re-grow -> final refine
        v_tol = max(1e-5, max(4.0 * max_rel_resid, 2e-3) * r1)
        elig = _eligible_faces(c1, r1, sign, N, C, tri_vids, vxyz, v_tol, normal_cos_tol)
        comp = _grow_component(s, adj, elig, N=N, min_edge_cos=smooth_cos)
        if len(comp) < min_faces:
            continue
        cv = np.unique(tri_vids[comp].ravel())
        if len(cv) < min_verts:
            continue

        c2, r2, rms2, _ = _refine_sphere_gn(vxyz[cv], c1, r1, max_iter=12)
        v_tol2 = max(1e-5, max(3.0 * max_rel_resid, 1.5e-3) * r2)
        elig2 = _eligible_faces(c2, r2, sign, N, C, tri_vids, vxyz, v_tol2, normal_cos_tol)
        comp = _grow_component(s, adj, elig2, N=N, min_edge_cos=smooth_cos)
        if len(comp) < min_faces:
            continue
        cv = np.unique(tri_vids[comp].ravel())
        if len(cv) < min_verts:
            continue

        c_fin, r_fin, rms_fin, max_err = _refine_sphere_gn(vxyz[cv], c2, r2, max_iter=15)
        rel_res = rms_fin / r_fin
        if rel_res > max_rel_resid:
            continue
        if max_err / r_fin > max(4.0 * max_rel_resid, 3e-3):
            continue

        # Normal consistency across the whole component
        P = vxyz[cv]
        dc = C[comp] - c_fin
        dn = np.linalg.norm(dc, axis=1)
        if np.any(dn < 1e-12):
            continue
        ndots = sign * np.einsum("ij,ij->i", N[comp], dc / dn[:, None])
        if float(np.median(ndots)) < 0.94 or float(ndots.min()) < normal_cos_tol:
            continue

        # Interior-vertex gate: any two coaxial parallel circles (e.g. a single
        # latitude ribbon on a torus) lie exactly on a sphere, but have 0
        # interior vertices. Requiring at least one interior vertex rejects
        # 1-triangle-wide ribbons cleanly.
        if min_interior_verts > 0:
            comp_set = set(comp)
            n_interior = sum(
                1 for v in cv if all(fi in comp_set for fi in v_faces[int(v)])
            )
            if n_interior < min_interior_verts:
                continue

        # 2D angular coverage gate on unit sphere (rejects thin slivers / near-flat caps)
        U = (P - c_fin) / np.linalg.norm(P - c_fin, axis=1, keepdims=True)
        dU = U - U.mean(axis=0)
        wU = np.linalg.eigvalsh((dU.T @ dU) / float(len(U)))
        # Even a 1/8-sphere corner has wU[1] ~ 0.06 and wU[2] ~ 0.14.
        if wU[1] < 0.015:
            continue

        # Full-sphere vs partial-cap check: a full sphere spans all 6 octant directions
        # and covers nearly [-r, +r] along all 3 axes.
        bmin = P.min(axis=0)
        bmax = P.max(axis=0)
        ext = bmax - bmin
        full_sphere = bool(np.all(ext >= 1.85 * r_fin))
        orientation = "convex" if sign > 0 else "concave"
        cap_plane = _estimate_cap_plane(P, c_fin, r_fin, full_sphere)

        claimed[comp] = True
        rec = {
            "type": "sphere",
            "center": [float(x) for x in c_fin],
            "radius": float(r_fin),
            "n_faces": int(len(comp)),
            "n_vertices": int(len(cv)),
            "face_ids": [int(i) for i in comp],
            "residual_rms": float(rms_fin),
            "rel_residual": float(rel_res),
            "orientation": orientation,
            "full_sphere": full_sphere,
            "bbox": [float(bmin[0]), float(bmin[1]), float(bmin[2]),
                     float(bmax[0]), float(bmax[1]), float(bmax[2])],
            "source": "mesh",
        }
        if cap_plane is not None:
            rec["cap_plane"] = cap_plane
        found.append(rec)

    return _dedup_spheres(found)


def _dedup_spheres(found):
    found = sorted(found, key=lambda s: (s["rel_residual"], -s["n_faces"]))
    kept = []
    for s in found:
        c = np.asarray(s["center"], float)
        r = float(s["radius"])
        dup = False
        for k in kept:
            ck = np.asarray(k["center"], float)
            rk = float(k["radius"])
            scale = max(r, rk, 1.0)
            if (np.linalg.norm(c - ck) <= 2e-2 * scale
                    and abs(r - rk) <= 2e-2 * scale
                    and s["orientation"] == k["orientation"]):
                dup = True
                break
        if not dup:
            kept.append(s)
    kept.sort(key=lambda s: (-s["n_faces"], -s["radius"]))
    return kept


def detect_analytic_spheres(path):
    """Read spherical faces from an analytic STEP B-rep.

    Returns [] for STL and for STEP files with no spherical surface.
    """
    if os.path.splitext(str(path))[1].lower() == ".stl":
        return []
    import cadquery as cq
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_SurfaceType
    from OCP.TopAbs import TopAbs_Orientation
    from OCP.gp import gp_Pnt, gp_Vec

    shape = cq.importers.importStep(path)
    out = []
    for i, face in enumerate(shape.faces().vals()):
        ad = BRepAdaptor_Surface(face.wrapped)
        if ad.GetType() != GeomAbs_SurfaceType.GeomAbs_Sphere:
            continue
        sph = ad.Sphere()
        center = np.asarray(sph.Location().Coord(), float)
        radius = float(sph.Radius())
        u0, u1 = float(ad.FirstUParameter()), float(ad.LastUParameter())
        v0, v1 = float(ad.FirstVParameter()), float(ad.LastVParameter())
        u_mid = 0.5 * (u0 + u1)
        v_mid = 0.5 * (v0 + v1)

        p = gp_Pnt()
        du = gp_Vec()
        dv = gp_Vec()
        ad.D1(u_mid, v_mid, p, du, dv)
        nvec = du.Crossed(dv)
        if nvec.Magnitude() > 1e-12:
            n = np.array([nvec.X(), nvec.Y(), nvec.Z()], float)
            n /= np.linalg.norm(n)
            if face.wrapped.Orientation() == TopAbs_Orientation.TopAbs_REVERSED:
                n = -n
            radial = np.array([p.X(), p.Y(), p.Z()], float) - center
            orientation = "convex" if float(np.dot(n, radial)) >= 0.0 else "concave"
        else:
            orientation = "convex"

        full_sphere = bool(abs(u1 - u0) >= 2.0 * np.pi - 1e-3
                           and abs(v1 - v0) >= np.pi - 1e-3)
        bb = face.BoundingBox()
        out.append({
            "type": "sphere",
            "center": [float(x) for x in center],
            "radius": radius,
            "n_faces": 1,
            "n_vertices": int(len(face.Vertices())),
            "face_ids": [int(i)],
            "residual_rms": 0.0,
            "rel_residual": 0.0,
            "orientation": orientation,
            "full_sphere": full_sphere,
            "bbox": [float(bb.xmin), float(bb.ymin), float(bb.zmin),
                     float(bb.xmax), float(bb.ymax), float(bb.zmax)],
            "source": "analytic",
        })
    return out


class _SharedMesh:
    """Lazily load a single mesh for combined sphere and torus detection."""

    def __init__(self, path, dec=6):
        self.path = path
        self.dec = dec
        self.mesh = None

    def get(self):
        if self.mesh is None:
            self.mesh = hinge.load_faces(self.path, self.dec)
        return self.mesh


def _resolve_mesh(path, dec, mesh):
    if mesh is None:
        return hinge.load_faces(path, dec)
    if isinstance(mesh, _SharedMesh):
        return mesh.get()
    return mesh


def detect_spheres(path, dec=6, max_rel_resid=1e-4, min_faces=6,
                   min_verts=6, min_interior_verts=1, normal_cos_tol=0.90,
                   *, mesh=None):
    """Optional sphere patch detection for STEP or STL inputs.

    mesh may be the tuple previously returned by hinge.load_faces(path, dec).
    """
    analytic = detect_analytic_spheres(path)
    if analytic:
        return analytic
    N, C, vids, vxyz = _resolve_mesh(path, dec, mesh)
    tri = sum(1 for ids in vids if len(ids) == 3)
    if len(vids) == 0 or tri < max(1, int(0.8 * len(vids))):
        return []
    return detect_mesh_spheres(
        N, C, vids, vxyz,
        max_rel_resid=max_rel_resid,
        min_faces=min_faces,
        min_verts=min_verts,
        min_interior_verts=min_interior_verts,
        normal_cos_tol=normal_cos_tol,
    )


def detect_analytic_tori(path):
    """Read toroidal faces from an analytic STEP B-rep.

    Returns [] for STL and for STEP files with no toroidal surface.
    """
    if os.path.splitext(str(path))[1].lower() == ".stl":
        return []
    import cadquery as cq
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_SurfaceType

    shape = cq.importers.importStep(path)
    out = []
    for i, face in enumerate(shape.faces().vals()):
        ad = BRepAdaptor_Surface(face.wrapped)
        if ad.GetType() != GeomAbs_SurfaceType.GeomAbs_Torus:
            continue
        tor = ad.Torus()
        center = np.asarray(tor.Location().Coord(), float)
        axis = _canon_axis(tor.Axis().Direction().Coord())
        major_r = float(tor.MajorRadius())
        minor_r = float(tor.MinorRadius())
        u0, u1 = float(ad.FirstUParameter()), float(ad.LastUParameter())
        v0, v1 = float(ad.FirstVParameter()), float(ad.LastVParameter())
        bb = face.BoundingBox()
        out.append({
            "type": "torus",
            "center": [float(x) for x in center],
            "axis": [float(x) for x in axis],
            "major_radius": major_r,
            "minor_radius": minor_r,
            "u_span_deg": float(np.degrees(abs(u1 - u0))),
            "v_span_deg": float(np.degrees(abs(v1 - v0))),
            "n_faces": 1,
            "n_vertices": int(len(face.Vertices())),
            "face_ids": [int(i)],
            "residual_rms": 0.0,
            "rel_residual": 0.0,
            "bbox": [float(bb.xmin), float(bb.ymin), float(bb.zmin),
                     float(bb.xmax), float(bb.ymax), float(bb.zmax)],
            "source": "analytic",
        })
    return out




def _perp_basis(a):
    a = np.asarray(a, float)
    t = np.array([1.0, 0.0, 0.0]) if abs(a[0]) < 0.9 else np.array([0.0, 1.0, 0.0])
    e1 = np.cross(a, t)
    e1 /= np.linalg.norm(e1)
    e2 = np.cross(a, e1)
    return e1, e2


def _torus_residual(P, c, a, R, r):
    d = P - c
    z = d @ a
    rho = np.linalg.norm(d - np.outer(z, a), axis=1)
    return np.sqrt((rho - R) ** 2 + z ** 2) - r


def _axis_candidates(P, Nn, limit=2):
    """Linear revolution-axis estimates (Pottmann-Wallner / Plucker).

    Each normal line p + t n of a surface of revolution meets the axis, so
    [p x n, n] . [a, m] = 0 with m = c_axis x a.  Points are centered on the
    patch centroid for stability.  Returns up to `limit` (point, axis)
    pairs from the smallest singular values whose direction part is usable.
    """
    mu = P.mean(axis=0)
    X = P - mu
    A = np.hstack([np.cross(X, Nn), Nn])
    try:
        _, _, vt = np.linalg.svd(A, full_matrices=False)
    except np.linalg.LinAlgError:
        return []
    out = []
    for k in range(vt.shape[0] - 1, -1, -1):
        v = vt[k]
        na = float(np.linalg.norm(v[:3]))
        if na <= 1e-6:
            continue
        a = v[:3] / na
        m = v[3:] / na
        out.append((mu + np.cross(a, m), a))
        if len(out) >= limit:
            break
    return out


def _circle_fit_2d(rho, z):
    """Centered Kasa circle fit in the (rho, z) profile -> (R, z0, r) or None."""
    rm = float(np.mean(rho))
    zm = float(np.mean(z))
    dr = rho - rm
    dz = z - zm
    A = np.column_stack([dr, dz, np.ones_like(dr)])
    b = dr * dr + dz * dz
    try:
        sol, *_ = np.linalg.lstsq(A, b, rcond=None)
    except np.linalg.LinAlgError:
        return None
    dR = float(sol[0] / 2.0)
    dz0 = float(sol[1] / 2.0)
    r2 = float(sol[2] + dR * dR + dz0 * dz0)
    if not np.isfinite(r2) or r2 <= 1e-16:
        return None
    return rm + dR, zm + dz0, float(np.sqrt(r2))


def _refine_torus(P, c, a, R, r, iters=30):
    """Damped Gauss-Newton fit of (center, axis, R, r) to mesh vertices.

    Parameters: 3 center shifts, 2 axis tilts in the tangent plane, R, r.
    Uses the exact analytic Jacobian and scale-invariant damping/convergence.
    """
    c = np.asarray(c, float).copy()
    a = np.asarray(a, float).copy()
    a /= np.linalg.norm(a)
    R = float(R)
    r = float(abs(r))
    lam = 1e-3
    scale = max(float(np.linalg.norm(P.max(axis=0) - P.min(axis=0))),
                abs(R) + abs(r), 1e-9)
    neg_ones = -np.ones(len(P))
    for _ in range(iters):
        d = P - c
        z = d @ a
        perp = d - np.outer(z, a)
        rho = np.linalg.norm(perp, axis=1)
        rho_safe = np.maximum(rho, 1e-15)
        u_r = perp / rho_safe[:, None]
        q = np.sqrt((rho - R) ** 2 + z ** 2)
        q_safe = np.maximum(q, 1e-15)
        f = q - r
        alpha = (rho - R) / q_safe
        beta = z / q_safe
        df_dc = -(alpha[:, None] * u_r + beta[:, None] * a[None, :])
        e1, e2 = _perp_basis(a)
        fac = (z * R) / q_safe
        J = np.column_stack([
            df_dc,
            fac * (u_r @ e1),
            fac * (u_r @ e2),
            -alpha,
            neg_ones,
        ])
        H = J.T @ J
        g = J.T @ f
        hdiag = np.abs(np.diag(H))
        dfloor = 1e-12 * max(float(hdiag.max()), 1e-30)
        try:
            step = np.linalg.solve(H + lam * np.diag(np.maximum(hdiag, dfloor)), -g)
        except np.linalg.LinAlgError:
            break
        if not np.all(np.isfinite(step)):
            break
        r2 = r + float(step[6])
        if r2 <= 1e-9:
            lam *= 5.0
            if lam > 1e10:
                break
            continue
        c2 = c + step[:3]
        a2 = a + step[3] * e1 + step[4] * e2
        a2 /= np.linalg.norm(a2)
        R2 = R + float(step[5])
        f2 = _torus_residual(P, c2, a2, R2, r2)
        if np.sum(f2 ** 2) <= np.sum(f ** 2) * (1.0 + 1e-12):
            c, a, R, r = c2, a2, R2, r2
            lam = max(lam / 3.0, 1e-12)
            snorm = float(np.sqrt(
                np.sum((step[:3] / scale) ** 2)
                + step[3] ** 2 + step[4] ** 2
                + (step[5] / scale) ** 2
                + (step[6] / scale) ** 2
            ))
            if snorm <= 1e-11:
                break
        else:
            lam *= 5.0
            if lam > 1e10:
                break
    f = np.abs(_torus_residual(P, c, a, R, r))
    rms = float(np.sqrt(np.mean(f ** 2)))
    return c, a, float(R), float(r), rms, float(f.max())


def _angular_span_deg(ang):
    """Covered angular span in degrees (360 minus the largest circular gap)."""
    ang = np.sort(np.mod(np.asarray(ang, float), 2.0 * np.pi))
    if len(ang) < 2:
        return 0.0
    gaps = np.diff(ang)
    wrap = float(ang[0] + 2.0 * np.pi - ang[-1])
    gap = max(float(gaps.max()) if len(gaps) else 0.0, wrap)
    return float(np.degrees(2.0 * np.pi - gap))


def _torus_spans(P, c, a, R):
    e1, e2 = _perp_basis(a)
    d = P - c
    z = d @ a
    perp = d - np.outer(z, a)
    rho = np.linalg.norm(perp, axis=1)
    major = np.arctan2(perp @ e2, perp @ e1)
    minor = np.arctan2(z, rho - R)
    return _angular_span_deg(major), _angular_span_deg(minor)


def _profile_clusters(P, c, a, tol):
    """Number of distinct (rho, z) profile locations."""
    d = P - c
    z = d @ a
    rho = np.linalg.norm(d - np.outer(z, a), axis=1)
    pts = np.column_stack([rho, z])
    used = np.zeros(len(pts), dtype=bool)
    n = 0
    for i in range(len(pts)):
        if used[i]:
            continue
        n += 1
        used |= np.linalg.norm(pts - pts[i], axis=1) <= tol
    return n


def _torus_eligible(c, a, R, r, sign, N, C, tri_vids, vxyz, v_tol, c_tol, ncos):
    d = vxyz - c
    z = d @ a
    rho = np.linalg.norm(d - np.outer(z, a), axis=1)
    q = np.sqrt((rho - R) ** 2 + z ** 2)
    vok = np.abs(q - r) <= v_tol
    ok = vok[tri_vids[:, 0]] & vok[tri_vids[:, 1]] & vok[tri_vids[:, 2]]
    dc = C - c
    zc = dc @ a
    pc = dc - np.outer(zc, a)
    rhoc = np.linalg.norm(pc, axis=1)
    qc = np.sqrt((rhoc - R) ** 2 + zc ** 2)
    # Face centroids of a coarse tessellation sit inside the surface, so the
    # centroid gate is looser than the vertex gate. It still drops faces whose
    # vertices lie on the torus only because they share a boundary circle.
    ok &= np.abs(qc - r) <= c_tol
    idx = np.flatnonzero(ok)
    res = np.zeros(len(N), dtype=bool)
    if len(idx) == 0:
        return res
    rh = rhoc[idx]
    ur = np.zeros_like(pc[idx])
    good = rh > 1e-12
    ur[good] = pc[idx][good] / rh[good, None]
    nt = (pc[idx] - R * ur) + np.outer(zc[idx], a)
    nn = np.linalg.norm(nt, axis=1)
    good2 = nn > 1e-12
    if np.any(good2):
        ii = idx[good2]
        nt = nt[good2] / nn[good2, None]
        nd = np.einsum("ij,ij->i", N[ii], nt)
        res[ii] = (sign * nd) >= ncos
    return res


def _torus_orientation_sign(seed, c, a, R, N, C):
    dc = C[seed] - c
    z = float(dc @ a)
    pc = dc - z * a
    rh = float(np.linalg.norm(pc))
    if rh < 1e-12:
        return None
    ur = pc / rh
    nt = (pc - R * ur) + z * a
    nn = float(np.linalg.norm(nt))
    if nn < 1e-12:
        return None
    nd = float(np.dot(N[seed], nt / nn))
    if abs(nd) < 0.70:
        return None
    return 1.0 if nd >= 0.0 else -1.0


def detect_mesh_tori(N, C, vids, vxyz, max_rel_resid=1e-4, min_faces=8,
                     min_verts=12, min_interior_verts=1, min_profile_rings=3,
                     min_span_deg=15.0, normal_cos_tol=0.90, max_seeds=400,
                     sphere_face_ids=None, spheres=None):
    """Detect toroidal patches on a triangulated mesh.

    Seeds come from doubly-curved 2-ring neighborhoods.  The revolution axis
    is estimated linearly from face-normal lines, the (rho, z) profile is
    circle-fitted, and (center, axis, R, r) is refined by damped Gauss-Newton.
    Local neighborhoods of a coarse torus often do not constrain the axis, so
    several neighborhood depths and the two best linear axis candidates are
    tried and the lowest relative residual is kept.  The connected component
    is then grown under vertex, centroid, and analytic-normal gates.

    Acceptance requires R > 0, r > 0, R/r >= 0.05 (rejects spheres), a bounded
    minor radius, rel_residual <= max_rel_resid, enough faces/vertices,
    at least one interior vertex, at least 3 distinct profile rings (rejects
    a cylindrical wall sampled on only two circles), and minor/major spans
    of at least min_span_deg.  min_verts defaults to 12 rather than 8: a
    7-parameter torus can interpolate an 8-vertex ellipsoid pole cap
    (football_b10_a30 coarse) with a near-zero residual.
    """
    n_faces = len(N)
    if n_faces < min_faces:
        return []
    if not all(len(ids) == 3 for ids in vids):
        return []
    tri_vids = np.asarray(vids, dtype=np.int64)
    E = hinge.adjacency(vids)
    if len(E) == 0:
        return []
    adj = _build_adj(n_faces, E)
    sph = np.zeros(n_faces, dtype=bool)
    if sphere_face_ids:
        for fid in sphere_face_ids:
            if 0 <= int(fid) < n_faces:
                sph[int(fid)] = True
    if spheres is not None:
        for sp in spheres:
            for fid in sp.get("face_ids", []):
                if 0 <= int(fid) < n_faces:
                    sph[int(fid)] = True

    v_faces = [[] for _ in range(len(vxyz))]
    for fi in range(n_faces):
        for v in tri_vids[fi]:
            v_faces[int(v)].append(fi)

    seeds = []
    fallback_seeds = []
    fallback_floor = _dense_seed_floor(n_faces)
    for f in range(n_faces):
        if sph[f]:
            continue
        ring = _k_ring(f, adj, depth=2)
        if len(ring) < 4:
            continue
        Nf = N[ring]
        dN = Nf - Nf.mean(axis=0)
        wN = np.linalg.eigvalsh((dN.T @ dN) / float(len(Nf)))
        if wN[1] < 0.05 * wN[2]:
            continue
        if wN[2] < 1e-4:
            if not seeds and wN[2] >= fallback_floor:
                fallback_seeds.append(f)
            continue
        seeds.append(f)
    if not seeds:
        seeds = fallback_seeds
        if sph.any():
            # Do not let already detected spheres make neighboring cylindrical
            # faces appear doubly curved in the relaxed fallback.
            seeds = []
            for f in fallback_seeds:
                ring = [g for g in _k_ring(f, adj, depth=2) if not sph[g]]
                if len(ring) < 4:
                    continue
                Nf = N[ring]
                dN = Nf - Nf.mean(axis=0)
                wN = np.linalg.eigvalsh((dN.T @ dN) / float(len(Nf)))
                if wN[2] >= fallback_floor and wN[1] >= 0.05 * wN[2]:
                    seeds.append(f)
    if not seeds:
        return []
    if len(seeds) > max_seeds:
        step = len(seeds) / float(max_seeds)
        seeds = [seeds[int(i * step)] for i in range(max_seeds)]

    diag = float(np.linalg.norm(vxyz.max(axis=0) - vxyz.min(axis=0)))
    claimed = np.zeros(n_faces, dtype=bool)
    found = []

    def _smooth_angular_rings(seed, target_cos=(0.90, 0.80), max_faces=4000,
                              max_depth=128, edge_cos=0.90):
        n0 = N[seed]
        seen = {int(seed)}
        q = deque([(int(seed), 0)])
        rings = []
        ti = 0
        min_c = 1.0
        cur_depth = 0
        while q and len(seen) < max_faces and ti < len(target_cos):
            u, d = q.popleft()
            if d > cur_depth:
                cur_depth = d
                if min_c <= target_cos[ti]:
                    rings.append(sorted(seen))
                    while ti < len(target_cos) and min_c <= target_cos[ti]:
                        ti += 1
                    if ti >= len(target_cos):
                        break
            if d >= max_depth:
                continue
            nu = N[u]
            for v in adj[u]:
                if v not in seen and not sph[v]:
                    if float(np.dot(nu, N[v])) < edge_cos:
                        continue
                    seen.add(v)
                    cc = float(np.dot(n0, N[v]))
                    if cc < min_c:
                        min_c = cc
                    q.append((v, d + 1))
        if not rings and len(seen) >= 6:
            rings.append(sorted(seen))
        return rings

    def _fit_ring(ring, best, require_valid=False):
        if len(ring) > 300:
            step = len(ring) / 300.0
            ring = [ring[int(i * step)] for i in range(300)]
        rv = np.unique(tri_vids[ring].ravel())
        if len(rv) < 6:
            return best
        P = vxyz[rv]
        for cax, a0 in _axis_candidates(C[ring], N[ring]):
            dd = P - cax
            z = dd @ a0
            rho = np.linalg.norm(dd - np.outer(z, a0), axis=1)
            cf = _circle_fit_2d(rho, z)
            if cf is None:
                continue
            R0, z0, r0 = cf
            center0 = cax + z0 * a0
            c1, a1, R1, r1, rms1, _ = _refine_torus(P, center0, a0, R0, r0, iters=25)
            if r1 <= 1e-8 or not np.isfinite(rms1):
                continue
            valid = (R1 > 0.0 and R1 / r1 >= 0.05)
            if require_valid and not valid:
                continue
            rel1 = rms1 / r1
            if best is None:
                best = (rel1, c1, a1, R1, r1)
            else:
                prev_valid = (best[3] > 0.0 and best[3] / best[4] >= 0.05)
                if (valid and not prev_valid) or (valid == prev_valid and rel1 < best[0]):
                    best = (rel1, c1, a1, R1, r1)
        return best

    ang_max_faces = min(25000, max(4000, n_faces // 35))
    for s in seeds:
        if claimed[s] or sph[s]:
            continue
        best = None
        d6_min_cos = 0.0
        for depth in (2, 3, 4, 6):
            ring = [f for f in _k_ring(s, adj, depth=depth) if not sph[f]]
            if len(ring) < 6:
                continue
            if depth == 6:
                d6_min_cos = float((N[ring] @ N[s]).min())
            best = _fit_ring(ring, best)
        if d6_min_cos > 0.94 and (
            best is None or best[0] > max_rel_resid
            or best[3] <= 0.0 or best[3] / best[4] < 0.05
        ):
            for ring in _smooth_angular_rings(s, max_faces=ang_max_faces):
                best = _fit_ring(ring, best, require_valid=True)
        if best is None or best[0] > max(20.0 * max_rel_resid, 2e-2):
            continue
        _, c, a, R, r = best
        sign = _torus_orientation_sign(s, c, a, R, N, C)
        if sign is None:
            continue

        v_tol = max(1e-5, max(4.0 * max_rel_resid, 2e-3) * abs(r))
        c_tol = max(v_tol, 0.08 * abs(r))
        elig = _torus_eligible(c, a, R, r, sign, N, C, tri_vids, vxyz,
                               v_tol, c_tol, normal_cos_tol)
        elig &= ~sph
        comp = _grow_component(s, adj, elig)
        if len(comp) < min_faces:
            continue
        cv = np.unique(tri_vids[comp].ravel())
        if len(cv) < min_verts:
            continue
        c, a, R, r, rms, _ = _refine_torus(vxyz[cv], c, a, R, r, iters=40)

        v_tol = max(1e-5, max(3.0 * max_rel_resid, 1.5e-3) * abs(r))
        c_tol = max(v_tol, 0.08 * abs(r))
        elig = _torus_eligible(c, a, R, r, sign, N, C, tri_vids, vxyz,
                               v_tol, c_tol, normal_cos_tol)
        elig &= ~sph
        comp = _grow_component(s, adj, elig)
        if len(comp) < min_faces:
            continue
        cv = np.unique(tri_vids[comp].ravel())
        if len(cv) < min_verts:
            continue
        c, a, R, r, rms, max_err = _refine_torus(vxyz[cv], c, a, R, r, iters=40)
        if r <= 1e-8 or R <= 0.0:
            continue
        rel = rms / r
        if rel > max_rel_resid:
            continue
        if R / r < 0.05:
            continue
        if r > 1e4 * max(diag, 1e-9):
            continue

        comp_set = set(comp)
        n_interior = sum(1 for v in cv if all(fi in comp_set for fi in v_faces[int(v)]))
        if n_interior < min_interior_verts:
            continue
        if _profile_clusters(vxyz[cv], c, a, 1e-3 * max(r, 1.0)) < min_profile_rings:
            continue
        major_span, minor_span = _torus_spans(vxyz[cv], c, a, R)
        if major_span < min_span_deg or minor_span < min_span_deg:
            continue

        axis = _canon_axis(a)
        if axis is None:
            continue
        P = vxyz[cv]
        bmin = P.min(axis=0)
        bmax = P.max(axis=0)
        claimed[comp] = True
        found.append({
            "type": "torus",
            "center": [float(x) for x in c],
            "axis": [float(x) for x in axis],
            "major_radius": float(R),
            "minor_radius": float(r),
            "u_span_deg": float(major_span),
            "v_span_deg": float(minor_span),
            "major_span_deg": float(major_span),
            "minor_span_deg": float(minor_span),
            "full_major": bool(major_span >= 330.0),
            "full_minor": bool(minor_span >= 330.0),
            "n_faces": int(len(comp)),
            "n_vertices": int(len(cv)),
            "face_ids": [int(i) for i in comp],
            "residual_rms": float(rms),
            "rel_residual": float(rel),
            "orientation": "convex" if sign > 0 else "concave",
            "bbox": [float(bmin[0]), float(bmin[1]), float(bmin[2]),
                     float(bmax[0]), float(bmax[1]), float(bmax[2])],
            "source": "mesh",
        })
    return _dedup_tori(found)


def _dedup_tori(found):
    found = sorted(found, key=lambda t: (t["rel_residual"], -t["n_faces"]))
    kept = []
    for t in found:
        c = np.asarray(t["center"], float)
        a = np.asarray(t["axis"], float)
        faces = set(t["face_ids"])
        dup = False
        for k in kept:
            ck = np.asarray(k["center"], float)
            ak = np.asarray(k["axis"], float)
            scale = max(t["major_radius"] + t["minor_radius"],
                        k["major_radius"] + k["minor_radius"], 1.0)
            same = (np.linalg.norm(c - ck) <= 2e-2 * scale
                    and abs(float(np.dot(a, ak))) >= 0.995
                    and abs(t["major_radius"] - k["major_radius"]) <= 2e-2 * scale
                    and abs(t["minor_radius"] - k["minor_radius"]) <= 2e-2 * scale)
            overlap = len(faces & set(k["face_ids"]))
            if same or overlap >= 0.5 * min(len(faces), len(k["face_ids"])):
                dup = True
                break
        if not dup:
            kept.append(t)
    kept.sort(key=lambda t: (-t["n_faces"], -t["major_radius"]))
    return kept


def detect_tori(path, dec=6, max_rel_resid=1e-4, min_faces=8, min_verts=12,
                *, mesh=None, spheres=None):
    """Torus patch detector for analytic STEP B-reps and tessellated STL meshes.

    Analytic STEP inputs return GeomAbs_Torus faces directly (e.g. the rim
    fillet on filleted_cyl.step).  Otherwise the mesh path estimates a
    revolution axis from face normals, fits and refines a torus, and grows
    the supporting face component.  Sphere faces detected on the same mesh
    are excluded so spherical caps and corners are not re-labelled as tori.
    """
    analytic = detect_analytic_tori(path)
    if analytic:
        return analytic
    N, C, vids, vxyz = _resolve_mesh(path, dec, mesh)
    tri = sum(1 for ids in vids if len(ids) == 3)
    if len(vids) == 0 or tri < max(1, int(0.8 * len(vids))):
        return []
    if spheres is None:
        spheres = detect_mesh_spheres(N, C, vids, vxyz)
    return detect_mesh_tori(
        N, C, vids, vxyz,
        max_rel_resid=max_rel_resid,
        min_faces=min_faces,
        min_verts=min_verts,
        spheres=spheres,
    )


def detect_primitives(path, dec=6):
    """Detect spheres and tori together, loading the mesh only once."""
    mesh = _SharedMesh(path, dec)
    spheres = detect_spheres(path, dec=dec, mesh=mesh)
    if any(sp.get("source") == "analytic" for sp in spheres):
        # Analytic STEP face indices differ from tessellated mesh indices.
        # Preserve the original mesh-sphere exclusion for tessellated tori.
        tori = detect_tori(path, dec=dec, mesh=mesh)
    else:
        tori = detect_tori(path, dec=dec, mesh=mesh, spheres=spheres)
    return spheres, tori


def write_primitives_json(path_out, source, spheres, tori):
    doc = {
        "schema": 1,
        "source": os.path.abspath(source),
        "generator": "primitives.py",
        "created": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "optional": True,
        "spheres": spheres,
        "tori": tori,
    }
    with open(path_out, "w") as fh:
        json.dump(doc, fh, indent=1)
    print(f"wrote {len(spheres)} spheres, {len(tori)} tori -> {path_out}")


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help"):
        print("usage: python primitives.py source.stl|source.step [out.json]")
        return 0
    path = argv[0]
    out = argv[1] if len(argv) > 1 else None
    spheres, tori = detect_primitives(path)
    print(f"spheres: {len(spheres)}")
    for s in spheres:
        c = s["center"]
        print(
            f"  center=({c[0]:+.4f},{c[1]:+.4f},{c[2]:+.4f})"
            f"  R={s['radius']:.4f}"
            f"  faces={s['n_faces']} verts={s['n_vertices']}"
            f"  orient={s['orientation']} full={s['full_sphere']}"
            f"  rms={s['residual_rms']:.3e} rel={s['rel_residual']:.3e}"
            f"  src={s['source']}"
        )
    if tori:
        print(f"tori: {len(tori)}")
        for t in tori:
            c = t["center"]
            ax = t["axis"]
            print(
                f"  center=({c[0]:+.4f},{c[1]:+.4f},{c[2]:+.4f})"
                f"  axis=({ax[0]:+.4f},{ax[1]:+.4f},{ax[2]:+.4f})"
                f"  R={t['major_radius']:.4f} r={t['minor_radius']:.4f}"
                f"  src={t['source']}"
            )
    if out:
        write_primitives_json(out, path, spheres, tori)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
