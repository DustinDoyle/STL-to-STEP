#!/usr/bin/env python3
"""Optional sphere patch detection (and torus stub) for STEP and STL inputs.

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
  * Tessellated STL meshes: currently a stub returning []. See detect_tori()
    for what remains for full mesh torus fitting.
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


def _build_adj(n_faces, E):
    adj = [[] for _ in range(n_faces)]
    for a, b in E:
        ia, ib = int(a), int(b)
        adj[ia].append(ib)
        adj[ib].append(ia)
    return adj


def _k_ring(seed, adj, depth=2):
    seen = {int(seed)}
    q = deque([(int(seed), 0)])
    while q:
        u, d = q.popleft()
        if d >= depth:
            continue
        for v in adj[u]:
            if v not in seen:
                seen.add(v)
                q.append((v, d + 1))
    return sorted(seen)


def _grow_component(seed, adj, eligible):
    if not eligible[seed]:
        return []
    seen = {int(seed)}
    q = deque([int(seed)])
    while q:
        u = q.popleft()
        for v in adj[u]:
            if eligible[v] and v not in seen:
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
    for f in range(n_faces):
        nbs = adj[f]
        if len(nbs) < 2:
            continue
        dots = N[nbs] @ N[f]
        if float(dots.min()) >= 0.9995:
            continue
        curved.append(f)
    if not curved:
        return []

    if len(curved) > max_seeds:
        step = len(curved) / float(max_seeds)
        seeds = [curved[int(i * step)] for i in range(max_seeds)]
    else:
        seeds = curved

    claimed = np.zeros(n_faces, dtype=bool)
    found = []

    for s in seeds:
        if claimed[s]:
            continue
        ring = _k_ring(s, adj, depth=2)
        if len(ring) < 4:
            continue
        Nf = N[ring]
        # Double-curvature gate: normal covariance must have 2 substantial
        # eigenvalues (planes have 0, cylinders/cones have 1).
        dN = Nf - Nf.mean(axis=0)
        covN = (dN.T @ dN) / float(len(Nf))
        wN = np.linalg.eigvalsh(covN)
        if wN[2] < 1e-4 or wN[1] < 0.05 * wN[2]:
            continue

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
        comp = _grow_component(s, adj, elig)
        if len(comp) < min_faces:
            continue
        cv = np.unique(tri_vids[comp].ravel())
        if len(cv) < min_verts:
            continue

        c2, r2, rms2, _ = _refine_sphere_gn(vxyz[cv], c1, r1, max_iter=12)
        v_tol2 = max(1e-5, max(3.0 * max_rel_resid, 1.5e-3) * r2)
        elig2 = _eligible_faces(c2, r2, sign, N, C, tri_vids, vxyz, v_tol2, normal_cos_tol)
        comp = _grow_component(s, adj, elig2)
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


def detect_spheres(path, dec=6, max_rel_resid=1e-4, min_faces=6,
                   min_verts=6, min_interior_verts=1, normal_cos_tol=0.90):
    """Optional sphere patch detection for STEP or STL inputs."""
    analytic = detect_analytic_spheres(path)
    if analytic:
        return analytic
    N, C, vids, vxyz = hinge.load_faces(path, dec)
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


def detect_tori(path):
    """Torus patch detector: analytic STEP B-rep supported; STL mesh is a stub.

    For analytic STEP inputs, reads GeomAbs_Torus faces directly (e.g. the
    rim fillet on filleted_cyl.step).

    For STL meshes, returns [] for now.
    TODO for full mesh torus fitting:
      1. Axis estimation: intersect face-normal lines (all torus surface
         normals intersect the revolution axis) or cluster principal-curvature
         directions / ring circle centers along candidate axes (similar to
         cone_fit.candidate_axes).
      2. Nonlinear (center, axis, major_radius R, minor_radius r) fit
         minimizing sum((sqrt((rho - R)^2 + z^2) - r)^2) where rho is radial
         distance from the axis and z is axial offset from center.
      3. Support, normal-consistency, and non-degeneracy gates (R > 0, r > 0,
         and reject spheres where R -> 0 and cylinders where r -> inf).
      4. Partial-arc (u, v) span extraction and rim-fillet / elbow trimming
         for shapes such as filleted_cyl.
    """
    return detect_analytic_tori(path)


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
    spheres = detect_spheres(path)
    tori = detect_tori(path)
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
