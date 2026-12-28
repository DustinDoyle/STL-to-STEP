#!/usr/bin/env python3
"""Optional cone detection on the hinge path, plus sweep / B-spline stubs.

Default hinge.py output is unchanged: this module is not imported by
hinge.py or reconstruct.py.  Run it explicitly:

  python cone_fit.py source.stl|source.step [out.json]

Cone side normals are tilted by the semi-angle, so the cylinder band test
|n.axis| < band_tol does not see them.  Cone hinges follow generators
(straight lines through the apex), not the axis, so the hinge-direction
histogram does not list the cone axis either.  Candidate axes therefore
come from vertex PCA, the scatter of hinge directions, the scatter of face
normals, repeated face normals (caps), and the hinge directions themselves.

For a candidate axis, faces nearly perpendicular to it (|n.axis| ~ 1) are
treated as caps and dropped.  Remaining faces are split into connected
components.  Each component is accepted as a cone when:
  * it has enough faces and vertices,
  * axial rings fit circles (circular cross-section),
  * radius is linear in axial coordinate, r(t) = r0 + k*t, with a small
    relative residual,
  * the slope is clearly nonzero, so a cylinder (k = 0) is not a cone.

Analytic STEP cones are not tessellated (cone_R10_H25.step has one conical
face and one planar face).  Those faces are read from the B-rep surface
type instead of from mesh rings.

detect_prismatic_sweeps is a stub for constant cross-section sweeps.
fit_bspline_residual marks where optional residual B-spline fitting could
plug in later.  Neither builds geometry, and NURBS is not implemented.
"""
import json
import os
import sys
import time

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


def _add_axis(axes, a, source, ang_tol_deg=2.0):
    a = _canon_axis(a)
    if a is None:
        return
    lim = np.cos(np.radians(ang_tol_deg))
    for b, _src in axes:
        if abs(float(np.dot(a, b))) >= lim:
            return
    axes.append((a, source))


def candidate_axes(N, vxyz, UH, dirs, counts, max_hinge_dirs=40):
    """Axes that may be cone axes.  Generator hinges are included only as
    extra candidates; the cone axis itself is recovered from symmetry."""
    axes = []
    if len(vxyz) >= 3:
        X = vxyz - vxyz.mean(axis=0)
        _w, V = np.linalg.eigh(X.T @ X)
        for j in range(3):
            _add_axis(axes, V[:, j], "pca")
    if len(UH):
        _w, V = np.linalg.eigh(UH.T @ UH)
        for j in range(3):
            _add_axis(axes, V[:, j], "hinge_scatter")
    if len(N):
        _w, V = np.linalg.eigh(N.T @ N)
        for j in range(3):
            _add_axis(axes, V[:, j], "normal_scatter")
        keys = np.round(N, 3)
        uniq, cnt = np.unique(keys, axis=0, return_counts=True)
        for j in np.argsort(-cnt)[:12]:
            if cnt[j] >= 3:
                _add_axis(axes, uniq[j], "face_normal")
    if len(dirs):
        order = np.argsort(-counts)
        for j in order[:max_hinge_dirs]:
            _add_axis(axes, dirs[j], "hinge_dir")
    # Always include exact principal axes so multi-body / slightly tilted
    # PCA/normal scatter never masks an axis-aligned cone.
    for ax in ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)):
        _add_axis(axes, ax, "principal", ang_tol_deg=0.1)
    return axes


def _cluster_rings(t, span):
    order = np.argsort(t)
    ts = t[order]
    tol = max(1e-4, 1e-4 * max(float(span), 1.0))
    groups = []
    start = 0
    for i in range(1, len(ts) + 1):
        if i == len(ts) or ts[i] - ts[i - 1] > tol:
            groups.append(order[start:i])
            start = i
    return groups


def _fit_linear_radius(P, a, point):
    tt = (P - point) @ a
    radial = (P - point) - np.outer(tt, a)
    rr = np.linalg.norm(radial, axis=1)
    A = np.column_stack([np.ones(len(tt)), tt])
    sol, *_ = np.linalg.lstsq(A, rr, rcond=None)
    pred = A @ sol
    rms = float(np.sqrt(np.mean((rr - pred) ** 2)))
    return tt, rr, float(sol[0]), float(sol[1]), rms


def fit_cone_component(P, Nf, a, max_rel_resid=1e-4, min_slope=0.02,
                       min_rings=2, min_ring_verts=6):
    """Fit r(t) = r0 + k*t on one connected face component.

    Returns a cone dict, or None if a gate rejects the component.
    """
    if len(P) < 8:
        return None
    e1, e2 = hinge.perp_basis(a)
    mu = P.mean(axis=0)
    t0 = (P - mu) @ a
    span = float(t0.max() - t0.min())
    if span <= 1e-9:
        return None
    groups = _cluster_rings(t0, span)
    centers = []
    ring_rels = []
    for g in groups:
        if len(g) < min_ring_verts:
            continue
        uv = np.column_stack([(P[g] - mu) @ e1, (P[g] - mu) @ e2])
        cu, cv, R, res = hinge.circle_fit(uv)
        if not np.isfinite(R) or R <= 1e-8:
            continue
        rel = res / R
        # Ring circle gate, looser than the cone residual gate: a circular
        # ring of a tessellated cone is still a circle, but the apex ring
        # is a single point and is skipped by min_ring_verts.
        if rel < max(1e-3, 10.0 * max_rel_resid):
            centers.append((cu, cv, len(g), R))
            ring_rels.append(rel)
    if len(centers) < min_rings:
        return None
    w = np.array([c[2] for c in centers], float)
    cu = float(np.average([c[0] for c in centers], weights=w))
    cv = float(np.average([c[1] for c in centers], weights=w))
    cdev = max(float(np.hypot(c[0] - cu, c[1] - cv)) for c in centers)
    rscale = max(float(c[3]) for c in centers)
    if cdev > max(1e-3, 1e-3 * rscale):
        return None
    point = mu + cu * e1 + cv * e2
    tt, rr, r0, k, rms = _fit_linear_radius(P, a, point)
    scale = max(float(rr.max()), 1e-12)
    rel = rms / scale
    if rel > max_rel_resid:
        return None
    if abs(k) < min_slope:
        return None
    dr = abs(k) * float(tt.max() - tt.min())
    if dr < max(1e-3, 0.05 * scale):
        return None
    semi = float(np.arctan(abs(k)))
    if len(Nf):
        ndot = np.abs(Nf @ a)
        expect = abs(np.sin(semi))
        if abs(float(np.median(ndot)) - expect) > 0.15:
            return None
    tmin = float(tt.min())
    tmax = float(tt.max())
    nz_r = rr > 1e-4 * scale
    if np.any(nz_r):
        D_nz = P[nz_r] - point
        ang_start, ang_span, full_circ = hinge.angular_extent(
            np.arctan2(D_nz @ e2, D_nz @ e1))
    else:
        ang_start, ang_span, full_circ = 0.0, 0.0, False
    return {
        "type": "cone",
        "axis": [float(x) for x in a],
        "point": [float(x) for x in point],
        "radius_start": float(r0 + k * tmin),
        "radius_end": float(r0 + k * tmax),
        "slope": float(k),
        "semi_angle_deg": float(np.degrees(semi)),
        "resid": float(rms),
        "rel_resid": float(rel),
        "axial_span": [tmin, tmax],
        "angle_start_deg": float(ang_start),
        "angle_span_deg": float(ang_span),
        "full_circle": bool(full_circ),
        "n_rings": len(centers),
        "ring_rel_resid_max": float(max(ring_rels)) if ring_rels else None,
        "source": "mesh",
    }


def _components_for_axis(N, E, a, cap_dot=0.995):
    side = np.abs(N @ a) < cap_dot
    if side.sum() == 0 or len(E) == 0:
        return side, np.zeros(len(N), dtype=np.int64)
    both = side[E[:, 0]] & side[E[:, 1]]
    lab = hinge.components(len(N), E[both])
    return side, lab


def _face_centers(vids, vxyz):
    if len(vids) == 0:
        return np.zeros((0, 3), dtype=float)
    if all(len(ids) == 3 for ids in vids):
        tri = np.asarray(vids, dtype=np.int64)
        return vxyz[tri].mean(axis=1)
    return np.array([vxyz[ids].mean(axis=0) for ids in vids], dtype=float)


def _cone_face_mask(fids, fit, N, C, vids, vxyz, tol_scale=1.0):
    """True for faces in fids whose vertices and normals match the cone fit.

    Rejects tangent planar chamfer faces that share the same axial normal
    component q = n . a but depart radially from the circular frustum.
    """
    a = np.asarray(fit["axis"], float)
    p = np.asarray(fit["point"], float)
    k = float(fit["slope"])
    t0 = float(fit["axial_span"][0])
    r0 = float(fit["radius_start"]) - k * t0
    scale = max(abs(fit["radius_start"]), abs(fit["radius_end"]), 1e-6)
    tol = max(2e-5, 2e-4 * scale) * tol_scale
    cos20 = float(np.cos(np.radians(20.0)))
    out = np.zeros(len(fids), dtype=bool)
    for idx, f in enumerate(fids):
        fi = int(f)
        P = vxyz[vids[fi]] - p
        t = P @ a
        rad = P - np.outer(t, a)
        rr = np.linalg.norm(rad, axis=1)
        if np.max(np.abs(rr - (r0 + k * t))) > tol:
            continue
        d = C[fi] - p
        d = d - a * float(d @ a)
        dn = float(np.linalg.norm(d))
        n = N[fi] - a * float(N[fi] @ a)
        nn = float(np.linalg.norm(n))
        if dn < 1e-12 or nn < 1e-12:
            continue
        if abs(float(d @ n)) / (dn * nn) >= cos20:
            out[idx] = True
    return out


def _ribbon_exceeds_neighbor_scale(fs, in_fs, E, sd_mask, vids, vxyz, span):
    """True if a 2-ring frustum is much taller than its smooth-boundary
    neighbor faces (e.g. a real tapered cone wall between tangent rim/floor
    fillets, rather than a 1-ring latitude ribbon on a torus or sphere)."""
    u_e = E[:, 0]
    v_e = E[:, 1]
    e_idx = np.flatnonzero(sd_mask & (in_fs[u_e] ^ in_fs[v_e]))
    if len(e_idx) == 0:
        return False
    nbrs = np.where(in_fs[u_e[e_idx]], v_e[e_idx], u_e[e_idx])
    nbrs = np.unique(nbrs)
    diags = []
    for f in nbrs:
        Pf = vxyz[vids[int(f)]]
        diags.append(float(np.linalg.norm(Pf.max(axis=0) - Pf.min(axis=0))))
    if not diags:
        return False
    med_diag = float(np.median(diags))
    return med_diag > 1e-12 and float(span) > 4.0 * med_diag


def _is_smooth_meridian_ribbon(fs, q, E, smooth_ribbon, q_tol, vids, vxyz, a):
    """Return True if fs is a 1-ring-high latitude ribbon on a doubly-curved
    surface (torus or sphere) that smoothly continues curving across its
    axial-normal boundary on both sides."""
    if len(E) == 0 or len(fs) == 0:
        return False
    in_fs = np.zeros(len(q), dtype=bool)
    in_fs[fs] = True
    u_e = E[:, 0]
    v_e = E[:, 1]
    bnd = in_fs[u_e] ^ in_fs[v_e]
    n_bnd = int(np.count_nonzero(bnd))
    if n_bnd == 0:
        return False
    # Measure meridian inclination change in radians (arcsin(|q|)) so
    # near-polar sphere/ellipsoid rings (|q| ~ 0.995, where dq = cos(theta)*dtheta
    # is tiny) are detected uniformly across all cone angles.
    inc = np.arcsin(np.clip(np.abs(q), 0.0, 1.0))
    diff_inc = np.abs(inc[u_e] - inc[v_e]) > float(np.radians(1.0))
    sd_mask = smooth_ribbon & diff_inc
    n_smooth_diff = int(np.count_nonzero(bnd & sd_mask))
    if n_smooth_diff <= 0.6 * n_bnd:
        return False
    vun = np.unique(np.concatenate([vids[int(i)] for i in fs]))
    P = vxyz[vun]
    t0 = (P - P.mean(axis=0)) @ a
    span = float(t0.max() - t0.min())
    if span <= 1e-9:
        return True
    groups = _cluster_rings(t0, span)
    # Count non-trivial rings (>= 3 verts)
    n_rings = sum(1 for g in groups if len(g) >= 3)
    if n_rings >= 3:
        return False
    return not _ribbon_exceeds_neighbor_scale(
        fs, in_fs, E, sd_mask, vids, vxyz, span)


def _recover_local_cones(N, vids, vxyz, E, axes, found, global_fids=None,
                         max_rel_resid=1e-4, min_faces=12, min_slope=0.02):
    """Additive fallback: isolate constant-slope conical patches embedded in
    larger connected components (e.g. a 45-deg conical chamfer under a rib).

    Rejects 1-ring-high latitude ribbons on tori/spheres via smooth meridian
    continuation checks and strips tangent planar faces via _cone_face_mask.
    """
    from collections import deque

    if len(E) == 0 or len(N) == 0:
        return []
    E = np.asarray(E, dtype=np.int64)
    u_e = E[:, 0]
    v_e = E[:, 1]
    claimed = np.zeros(len(N), dtype=bool)
    if global_fids is None:
        inv = None
    else:
        inv = {int(g): i for i, g in enumerate(global_fids)}
    for c in found:
        for f in c.get("face_ids", []):
            if inv is None:
                if 0 <= f < len(N):
                    claimed[f] = True
            elif f in inv:
                claimed[inv[f]] = True

    C = _face_centers(vids, vxyz)
    has_coplanar = hinge._coplanar_face_mask(N, E)
    dots = np.einsum("ij,ij->i", N[u_e], N[v_e])
    smooth = dots >= float(np.cos(np.radians(35.0)))
    smooth_ribbon = dots >= float(np.cos(np.radians(25.0)))
    q_tol = 0.006
    q_min = 0.5 * min_slope / float(np.sqrt(1.0 + min_slope ** 2))

    adj = None
    out = []

    def _verts(fs):
        return np.unique(np.concatenate([vids[int(i)] for i in fs]))

    def _finalize_candidate(cf, cf_fit, a, q):
        cf = np.asarray(cf, dtype=np.int64)
        mask = _cone_face_mask(cf, cf_fit, N, C, vids, vxyz)
        if not np.all(mask):
            cf = cf[mask]
            if len(cf) < min_faces:
                return None
            if len(np.unique(np.round(N[cf], 4), axis=0)) < 4:
                return None
            cf_fit = fit_cone_component(
                vxyz[_verts(cf)], N[cf], a,
                max_rel_resid=max_rel_resid, min_slope=min_slope)
            if cf_fit is None:
                return None
            if not np.all(_cone_face_mask(cf, cf_fit, N, C, vids, vxyz)):
                return None
        if len(cf) < min_faces:
            return None
        if len(np.unique(np.round(N[cf], 4), axis=0)) < 4:
            return None
        if _is_smooth_meridian_ribbon(
                cf, q, E, smooth_ribbon, q_tol, vids, vxyz, a):
            return None
        return cf, cf_fit

    inc_tol = float(np.radians(1.0))
    for a, src in axes:
        a = np.asarray(a, float)
        q = N @ a
        ok = (~claimed) & (np.abs(q) > q_min) & (np.abs(q) < 0.995)
        if int(np.count_nonzero(ok)) < min_faces:
            continue
        m = smooth & ok[u_e] & ok[v_e] & (np.abs(q[u_e] - q[v_e]) <= q_tol)
        if not np.any(m):
            continue
        ee = E[m]
        lab = hinge.components(len(N), ee)
        # Vectorized per-component boundary & smooth-meridian-continuation
        # counts in O(|E|) once per axis (avoids O(n_comps * |E|) on dense
        # corner-sphere meshes like filleted_box_all__fine).
        lu = lab[u_e]
        lv = lab[v_e]
        diff_c = lu != lv
        n_lab = int(lab.max()) + 1
        n_bnd_all = (np.bincount(lu[diff_c], minlength=n_lab)
                     + np.bincount(lv[diff_c], minlength=n_lab))
        inc = np.arcsin(np.clip(np.abs(q), 0.0, 1.0))
        sd = diff_c & smooth_ribbon & (np.abs(inc[u_e] - inc[v_e]) > inc_tol)
        n_sd_all = (np.bincount(lu[sd], minlength=n_lab)
                    + np.bincount(lv[sd], minlength=n_lab))

        order = np.argsort(lab, kind="stable")
        srt = lab[order]
        cuts = np.flatnonzero(np.diff(srt)) + 1
        bounds = np.empty(len(cuts) + 2, dtype=np.int64)
        bounds[0] = 0
        bounds[-1] = len(order)
        if len(cuts):
            bounds[1:-1] = cuts
        counts = np.diff(bounds)
        for ci in np.flatnonzero(counts >= min_faces):
            fs = order[bounds[ci]:bounds[ci + 1]]
            cid = int(lab[fs[0]])
            fs = fs[ok[fs] & ~claimed[fs]]
            if len(fs) < min_faces:
                continue
            # Fast O(1) rejection of torus/sphere 1-ring latitude ribbons.
            if n_bnd_all[cid] > 0 and n_sd_all[cid] > 0.6 * n_bnd_all[cid]:
                vun_r = _verts(fs)
                Pr = vxyz[vun_r]
                tr = (Pr - Pr.mean(axis=0)) @ a
                sp_r = float(tr.max() - tr.min())
                if sp_r <= 1e-9:
                    continue
                if sum(1 for g in _cluster_rings(tr, sp_r) if len(g) >= 3) < 3:
                    in_fs_r = np.zeros(len(q), dtype=bool)
                    in_fs_r[fs] = True
                    if not _ribbon_exceeds_neighbor_scale(
                            fs, in_fs_r, E, sd, vids, vxyz, sp_r):
                        continue
            if len(np.unique(np.round(N[fs], 4), axis=0)) < 4:
                continue

            candidates = []
            fit = fit_cone_component(
                vxyz[_verts(fs)], N[fs], a,
                max_rel_resid=max_rel_resid, min_slope=min_slope)
            if fit is not None:
                candidates.append((fs, fit))
            else:
                # Try excluding coplanar planar faces (e.g. flat chamfer walls
                # tangent to the conical chamfer at the same inclination).
                fs_nc = fs[~has_coplanar[fs]]
                if (len(fs_nc) >= min_faces
                        and len(np.unique(np.round(N[fs_nc], 4), axis=0)) >= 4):
                    fit_nc = fit_cone_component(
                        vxyz[_verts(fs_nc)], N[fs_nc], a,
                        max_rel_resid=max_rel_resid, min_slope=min_slope)
                    if fit_nc is not None:
                        mask = _cone_face_mask(fs, fit_nc, N, C, vids, vxyz)
                        fs_m = fs[mask]
                        if len(fs_m) >= min_faces:
                            fit_m = fit_cone_component(
                                vxyz[_verts(fs_m)], N[fs_m], a,
                                max_rel_resid=max_rel_resid,
                                min_slope=min_slope)
                            if fit_m is not None:
                                candidates.append((fs_m, fit_m))

            if not candidates:
                # Local seed fallback for multi-cone constant-slope components.
                if adj is None:
                    adj = [[] for _ in range(len(N))]
                    for u_i, v_i in E.tolist():
                        adj[u_i].append(v_i)
                        adj[v_i].append(u_i)
                fset = set(int(i) for i in fs)
                seeds = [
                    (u_i, v_i) for u_i, v_i in ee.tolist()
                    if (u_i in fset and v_i in fset
                        and not has_coplanar[u_i] and not has_coplanar[v_i]
                        and float(N[u_i] @ N[v_i]) < 0.999999)
                ]
                tried = set()
                attempts = 0
                cos35 = float(np.cos(np.radians(35.0)))
                for u_i, v_i in seeds:
                    if claimed[u_i] or claimed[v_i] or u_i in tried:
                        continue
                    region = [u_i, v_i]
                    seen = {u_i, v_i}
                    dq = deque(region)
                    limit = min(len(fs), max(10, min_faces))
                    while dq and len(region) < limit:
                        k_i = dq.popleft()
                        for nb in adj[k_i]:
                            if (nb in fset and nb not in seen
                                    and not claimed[nb]
                                    and not has_coplanar[nb]):
                                if abs(float(q[k_i] - q[nb])) > q_tol:
                                    continue
                                if float(N[k_i] @ N[nb]) < cos35:
                                    continue
                                seen.add(nb)
                                region.append(nb)
                                dq.append(nb)
                    attempts += 1
                    if attempts > 16:
                        break
                    tried.add(u_i)
                    local = fit_cone_component(
                        vxyz[_verts(region)], N[region], a,
                        max_rel_resid=max(max_rel_resid, 1e-4),
                        min_slope=min_slope, min_ring_verts=3)
                    if local is None:
                        continue
                    mask = _cone_face_mask(fs, local, N, C, vids, vxyz)
                    allowed = set(int(i) for i in fs[mask] if not claimed[i])
                    if u_i not in allowed:
                        continue
                    grow = [u_i]
                    gs = {u_i}
                    dq = deque(grow)
                    while dq:
                        k_i = dq.popleft()
                        for nb in adj[k_i]:
                            if nb in allowed and nb not in gs:
                                if abs(float(q[k_i] - q[nb])) > q_tol:
                                    continue
                                if float(N[k_i] @ N[nb]) < cos35:
                                    continue
                                gs.add(nb)
                                grow.append(nb)
                                dq.append(nb)
                    if len(grow) < min_faces:
                        continue
                    gf = np.array(sorted(grow), dtype=np.int64)
                    fit2 = fit_cone_component(
                        vxyz[_verts(gf)], N[gf], a,
                        max_rel_resid=max_rel_resid, min_slope=min_slope)
                    if fit2 is not None:
                        candidates.append((gf, fit2))

            for cf, cf_fit in candidates:
                res = _finalize_candidate(cf, cf_fit, a, q)
                if res is None:
                    continue
                cf, cf_fit = res
                cv = _verts(cf)
                cf_fit["n_faces"] = int(len(cf))
                cf_fit["n_verts"] = int(len(cv))
                if global_fids is None:
                    cf_fit["face_ids"] = [int(i) for i in cf]
                else:
                    cf_fit["face_ids"] = [int(global_fids[int(i)]) for i in cf]
                cf_fit["axis_source"] = src
                out.append(cf_fit)
                claimed[cf] = True
    return out


def _detect_mesh_cones_one(N, vids, vxyz, E, global_fids=None,
                           max_rel_resid=1e-4, min_faces=12, min_slope=0.02):
    UH, _ang, _g1, _g2 = hinge.hinge_dirs(N, E)
    U, cnt, _inv = hinge.dir_hist(UH)
    U, cnt, _invm = hinge.merge_by_angle(U, cnt, 0.5)
    if global_fids is None:
        v_used = vxyz
    else:
        v_idx = np.unique(np.concatenate([vids[i] for i in range(len(vids))]))
        v_used = vxyz[v_idx]
    axes = candidate_axes(N, v_used, UH, U, cnt)
    found = []
    for a, src in axes:
        side, lab = _components_for_axis(N, E, a)
        if not np.any(side):
            continue
        for cid in np.unique(lab[side]):
            fids = np.flatnonzero(side & (lab == cid))
            if len(fids) < min_faces:
                continue
            vun = np.unique(np.concatenate([vids[i] for i in fids]))
            fit = fit_cone_component(
                vxyz[vun], N[fids], a,
                max_rel_resid=max_rel_resid, min_slope=min_slope)
            if fit is None:
                continue
            fit["n_faces"] = int(len(fids))
            fit["n_verts"] = int(len(vun))
            if global_fids is None:
                fit["face_ids"] = [int(i) for i in fids]
            else:
                fit["face_ids"] = [int(global_fids[i]) for i in fids]
            fit["axis_source"] = src
            found.append(fit)
    found.extend(_recover_local_cones(
        N, vids, vxyz, E, axes, found, global_fids=global_fids,
        max_rel_resid=max_rel_resid, min_faces=min_faces,
        min_slope=min_slope))
    return found


def _expand_partial_cones(found, N, vids, vxyz, E, global_fids=None,
                          max_rel_resid=1e-4, min_slope=0.02):
    """Grow partial cones across adjacent faces on the same analytic surface.

    Irregular tessellation can make adjacent facets of one cone differ by
    slightly more than the local axial-normal tolerance, splitting the cone
    into fragments. Growth uses the fitted surface itself and stays within
    the seed's axial extent. Only expansions that complete a nearly full
    cone replace the original detection.
    """
    from collections import deque

    if len(E) == 0:
        return found
    adj = None
    inv = None
    if global_fids is not None:
        inv = {int(g): i for i, g in enumerate(global_fids)}

    result = []
    for c in found:
        result.append(c)
        if (c.get("source") != "mesh" or c.get("full_circle", False)
                or float(c.get("angle_span_deg", 360.0)) >= 300.0):
            continue
        ids = c.get("face_ids", [])
        seed = [int(f) if inv is None else inv[int(f)] for f in ids]
        if not seed:
            continue
        a = np.asarray(c["axis"], float)
        p = np.asarray(c["point"], float)
        k = float(c["slope"])
        t0, t1 = (float(x) for x in c["axial_span"])
        r0 = float(c["radius_start"]) - k * t0
        scale = max(abs(float(c["radius_start"])),
                    abs(float(c["radius_end"])), 1e-6)
        tol = max(2e-5, 2.0 * max_rel_resid * scale)
        axial_tol = max(1e-4, 1e-4 * max(t1 - t0, 1.0))
        q_seed = float(np.median(N[seed] @ a))

        def face_radial(fi):
            d = vxyz[vids[fi]].mean(axis=0) - p
            d = d - a * float(d @ a)
            n = N[fi] - a * float(N[fi] @ a)
            den = float(np.linalg.norm(d) * np.linalg.norm(n))
            return 0.0 if den < 1e-12 else float(d @ n) / den

        orientation = float(np.sign(np.median([face_radial(f) for f in seed])))
        if orientation == 0.0:
            continue

        def matches(fi):
            if abs(float(N[fi] @ a) - q_seed) > 0.02:
                return False
            P = vxyz[vids[fi]] - p
            t = P @ a
            if float(t.min()) < t0 - axial_tol or float(t.max()) > t1 + axial_tol:
                return False
            rr = np.linalg.norm(P - np.outer(t, a), axis=1)
            if float(np.max(np.abs(rr - (r0 + k * t)))) > tol:
                return False
            return orientation * face_radial(fi) >= float(np.cos(np.radians(20.0)))

        if adj is None:
            adj = [[] for _ in range(len(N))]
            for x, y in np.asarray(E, dtype=np.int64).tolist():
                adj[x].append(y)
                adj[y].append(x)

        grown = set(seed)
        rejected = set()
        dq = deque(seed)
        cos35 = float(np.cos(np.radians(35.0)))
        while dq:
            fi = dq.popleft()
            for nb in adj[fi]:
                if nb in grown or nb in rejected:
                    continue
                if float(N[fi] @ N[nb]) < cos35:
                    continue
                if matches(nb):
                    grown.add(nb)
                    dq.append(nb)
                else:
                    rejected.add(nb)
        if len(grown) <= len(seed):
            continue
        fs = np.asarray(sorted(grown), dtype=np.int64)
        vun = np.unique(np.concatenate([vids[int(i)] for i in fs]))
        fit = fit_cone_component(vxyz[vun], N[fs], a,
                                 max_rel_resid=max_rel_resid,
                                 min_slope=min_slope)
        if fit is None:
            continue
        if not (fit["full_circle"] or fit["angle_span_deg"] >= 300.0):
            continue
        fit["n_faces"] = int(len(fs))
        fit["n_verts"] = int(len(vun))
        fit["face_ids"] = ([int(i) for i in fs] if global_fids is None
                           else [int(global_fids[int(i)]) for i in fs])
        fit["axis_source"] = c.get("axis_source", "principal")
        result[-1] = fit
    return result


def detect_mesh_cones(N, vids, vxyz, max_rel_resid=1e-4, min_faces=12,
                      min_slope=0.02):
    E = hinge.adjacency(vids)
    comp_lab = hinge.components(len(N), E)
    uniq_comps = np.unique(comp_lab)
    if len(uniq_comps) <= 1:
        found = _detect_mesh_cones_one(
            N, vids, vxyz, E, global_fids=None,
            max_rel_resid=max_rel_resid, min_faces=min_faces,
            min_slope=min_slope)
        kept = _dedup_cones(found)
        return _expand_partial_cones(
            kept, N, vids, vxyz, E, max_rel_resid=max_rel_resid,
            min_slope=min_slope)
    found = []
    for comp_id in uniq_comps:
        gfids = np.flatnonzero(comp_lab == comp_id)
        if len(gfids) < min_faces:
            continue
        sub_N = N[gfids]
        sub_vids = [vids[int(i)] for i in gfids]
        sub_E = hinge.adjacency(sub_vids)
        found.extend(_detect_mesh_cones_one(
            sub_N, sub_vids, vxyz, sub_E, global_fids=gfids,
            max_rel_resid=max_rel_resid, min_faces=min_faces,
            min_slope=min_slope))
    return _expand_partial_cones(
        _dedup_cones(found), N, vids, vxyz, E,
        max_rel_resid=max_rel_resid, min_slope=min_slope)


def _dedup_cones(found):
    found = sorted(found, key=lambda c: (c["rel_resid"], -c["n_faces"]))
    kept = []
    for c in found:
        a = np.asarray(c["axis"], float)
        p = np.asarray(c["point"], float)
        dup = False
        for k in kept:
            b = np.asarray(k["axis"], float)
            dot_ab = float(np.dot(a, b))
            if abs(dot_ab) < np.cos(np.radians(3.0)):
                continue
            kp = np.asarray(k["point"], float)
            d = p - kp
            d = d - np.dot(d, b) * b
            scale = max(abs(c["radius_start"]), abs(c["radius_end"]), 1.0)
            if np.linalg.norm(d) > 1e-2 * scale:
                continue
            # Require matching slope (half-angle), axial overlap, and radial
            # agreement so distinct coaxial cones (e.g. a top recess and
            # stepped chamfers at different z-ranges) are preserved.
            sign = 1.0 if dot_ab >= 0.0 else -1.0
            c_slope = sign * float(c["slope"])
            k_slope = float(k["slope"])
            if abs(np.arctan(c_slope) - np.arctan(k_slope)) > np.radians(3.0):
                continue
            k_lo, k_hi = float(k["axial_span"][0]), float(k["axial_span"][1])
            t0_c, t1_c = float(c["axial_span"][0]), float(c["axial_span"][1])
            c_t0 = float(((p + t0_c * a) - kp) @ b)
            c_t1 = float(((p + t1_c * a) - kp) @ b)
            c_lo, c_hi = min(c_t0, c_t1), max(c_t0, c_t1)
            overlap = min(c_hi, k_hi) - max(c_lo, k_lo)
            min_span = min(c_hi - c_lo, k_hi - k_lo)
            if overlap <= 0.25 * max(min_span, 1e-9):
                continue
            t_mid = 0.5 * (max(c_lo, k_lo) + min(c_hi, k_hi))
            r_k = float(k["radius_start"]) + k_slope * (t_mid - k_lo)
            t_c = float(((kp + t_mid * b) - p) @ a)
            r_c = float(c["radius_start"]) + float(c["slope"]) * (t_c - t0_c)
            if abs(r_c - r_k) <= max(1e-2 * scale, 0.05):
                dup = True
                break
        if not dup:
            kept.append(c)
    kept.sort(key=lambda c: -max(abs(c["radius_start"]), abs(c["radius_end"])))
    return kept


def detect_analytic_cones(path, min_slope=0.02):
    """Read conical faces from an analytic STEP B-rep.

    Mesh ring fitting cannot run here: the cone fixture STEP stores one
    conical face, not a tessellation.  Returns [] for STL and for STEP
    files with no conical surface.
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
        if ad.GetType() != GeomAbs_SurfaceType.GeomAbs_Cone:
            continue
        cone = ad.Cone()
        semi = float(cone.SemiAngle())
        if abs(np.tan(semi)) < min_slope:
            continue
        axis = _canon_axis(cone.Axis().Direction().Coord())
        loc = np.asarray(cone.Axis().Location().Coord(), float)
        apex = np.asarray(cone.Apex().Coord(), float)
        ref_r = float(cone.RefRadius())
        v0 = float(ad.FirstVParameter())
        v1 = float(ad.LastVParameter())

        def radius_at(v):
            # OCCT cone: radius(v) = RefRadius + v * sin(semi-angle).
            return float(ref_r + v * np.sin(semi))

        direction = np.asarray(cone.Axis().Direction().Coord(), float)
        direction = direction / np.linalg.norm(direction)
        point = apex if np.all(np.isfinite(apex)) else loc

        def axial_of_v(v):
            on_axis = loc + (v * np.cos(semi)) * direction
            return float(np.dot(on_axis - point, axis))

        samples = [(axial_of_v(v0), radius_at(v0)),
                   (axial_of_v(v1), radius_at(v1))]
        samples.sort(key=lambda s: s[0])
        (tmin, r_start), (tmax, r_end) = samples
        dt = tmax - tmin
        slope = ((r_end - r_start) / dt if abs(dt) > 1e-12
                 else float(np.tan(semi)))
        out.append({
            "type": "cone",
            "axis": [float(x) for x in axis],
            "point": [float(x) for x in point],
            "radius_start": float(r_start),
            "radius_end": float(r_end),
            "slope": float(slope),
            "semi_angle_deg": float(abs(np.degrees(semi))),
            "resid": 0.0,
            "rel_resid": 0.0,
            "axial_span": [float(tmin), float(tmax)],
            "n_faces": 1,
            "n_verts": int(len(face.Vertices())),
            "face_ids": [int(i)],
            "n_rings": None,
            "ring_rel_resid_max": None,
            "source": "analytic_step",
            "axis_source": "brep_cone",
        })
    return out


def detect_cones(path, dec=6, max_rel_resid=1e-4, min_faces=12,
                 min_slope=0.02):
    """Optional cone detection.  Does not write or alter hinge JSON."""
    analytic = detect_analytic_cones(path, min_slope=min_slope)
    if analytic:
        return analytic
    N, _C, vids, vxyz = hinge.load_faces(path, dec)
    tri = sum(1 for ids in vids if len(ids) == 3)
    if len(vids) == 0 or tri < max(1, int(0.8 * len(vids))):
        return []
    return detect_mesh_cones(N, vids, vxyz, max_rel_resid=max_rel_resid,
                             min_faces=min_faces, min_slope=min_slope)


def detect_prismatic_sweeps(path=None, axis=None):
    """Stub for prismatic sweep detection.

    A prismatic sweep keeps a constant cross-section while that section is
    moved along a path.  A straight extrusion (cylinder, prism, box along
    one axis) is the constant-direction case; a bent path is the general
    case.

    TODO: estimate the sweep path, cut cross-sections along it, and accept
    the feature only when those sections match after alignment.  This stub
    does not search for paths and does not build a sweep solid.  It is not
    called by hinge.py or reconstruct.py.

    Returns an empty list so callers can treat "no sweeps" as the current
    result until a real detector is added.
    """
    return []


def fit_bspline_residual(points=None, faces=None):
    """Plug-in point for optional residual freeform fitting.

    After planes, cylinders, cones, and sweeps have claimed the faces they
    explain, the leftover residual patches could be approximated by
    B-spline / NURBS surfaces.  Full NURBS fitting is intentionally not
    implemented here.
    """
    return None


def write_cones_json(path_out, source, cones):
    doc = {
        "schema": 1,
        "source": os.path.abspath(source),
        "generator": "cone_fit.py",
        "created": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "optional": True,
        "cones": cones,
        "sweeps": detect_prismatic_sweeps(source),
        "bspline_residual": fit_bspline_residual(),
    }
    with open(path_out, "w") as fh:
        json.dump(doc, fh, indent=1)
    print(f"wrote {len(cones)} cones -> {path_out}")


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help"):
        print("usage: python cone_fit.py source.stl|source.step [out.json]")
        return 0
    path = argv[0]
    out = argv[1] if len(argv) > 1 else None
    cones = detect_cones(path)
    print(f"cones: {len(cones)}")
    for c in cones:
        ax = c["axis"]
        print(
            f"  axis=({ax[0]:+.4f},{ax[1]:+.4f},{ax[2]:+.4f})"
            f"  faces={c['n_faces']} verts={c['n_verts']}"
            f"  r=[{c['radius_start']:.4f},{c['radius_end']:.4f}]"
            f"  slope={c['slope']:.5f}"
            f"  semi={c['semi_angle_deg']:.3f}deg"
            f"  resid={c['resid']:.3e}"
            f"  rel={c['rel_resid']:.3e}"
            f"  src={c['source']}"
        )
    if out:
        write_cones_json(out, path, cones)
    return 0


if __name__ == "__main__":
    sys.exit(main())
