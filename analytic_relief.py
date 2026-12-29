"""General analytic detectors for cylindrical groove patterns and lengthwise fillets.

Orientation-agnostic detectors operating directly on watertight triangle meshes:
  1. detect_cylindrical_grooves(): finds partially cylindrical trough/groove cuts
     whose cylinder centers lie on or near a planar host face (cutting roughly
     halfway through). Discovers radius, pitch, count, axial direction, and
     per-groove centers from 2D cross-sections of the mesh.
  2. detect_lengthwise_fillets(): finds long constant-radius cylindrical bands
     tangent to at least one planar face (top, bottom, side, or arbitrary
     orientation), plus any optional tangent planar chamfer strip and tapered
     end runouts.

Both detectors emit pure-analytic CadQuery cutting helpers (cylinders, planes)
with no hardcoded dimensions, counts, or coordinate axes.
"""
import math
import numpy as np


def _unit(v):
    v = np.asarray(v, dtype=float)
    n = float(np.linalg.norm(v))
    return v / n if n > 1e-12 else v


def _orthonormal_basis(axis):
    """Return (e1, e2) forming a right-handed orthonormal frame with unit axis."""
    u = _unit(axis)
    ref = np.array([1.0, 0.0, 0.0]) if abs(u[0]) < 0.9 else np.array([0.0, 1.0, 0.0])
    e1 = _unit(np.cross(u, ref))
    e2 = _unit(np.cross(u, e1))
    return e1, e2


def _fit_circle_2d(xs, ys):
    """Fit a 2D circle (cx, cy, R, rms_residual) to points (xs, ys).

    Uses algebraic Kasa fit followed by Gauss-Newton geometric refinement.
    Returns None if degenerate.
    """
    xs = np.asarray(xs, dtype=float)
    ys = np.asarray(ys, dtype=float)
    if len(xs) < 3:
        return None
    mx, my = float(xs.mean()), float(ys.mean())
    x = xs - mx
    y = ys - my
    A = np.column_stack([2.0 * x, 2.0 * y, np.ones_like(x)])
    rhs = x * x + y * y
    sol, _, rank, _ = np.linalg.lstsq(A, rhs, rcond=None)
    if rank < 3:
        return None
    cx, cy, c0 = float(sol[0]), float(sol[1]), float(sol[2])
    r2 = cx * cx + cy * cy + c0
    if not np.isfinite(r2) or r2 <= 1e-10:
        return None
    r = math.sqrt(r2)
    # 5 iterations of Gauss-Newton geometric refinement
    for _ in range(5):
        dx = x - cx
        dy = y - cy
        d = np.hypot(dx, dy)
        if np.any(d < 1e-12):
            break
        res = d - r
        J = np.column_stack([-dx / d, -dy / d, -np.ones_like(d)])
        step, _, _, _ = np.linalg.lstsq(J, -res, rcond=None)
        if not np.all(np.isfinite(step)):
            break
        cx += float(step[0])
        cy += float(step[1])
        r += float(step[2])
        if r <= 1e-8 or float(np.linalg.norm(step)) < 1e-9:
            break
    if not np.isfinite(r) or r <= 1e-6:
        return None
    dists = np.hypot(x - cx, y - cy)
    resid = float(np.sqrt(np.mean((dists - r) ** 2)))
    return cx + mx, cy + my, float(r), resid


def detect_major_planes(mesh, min_area=None, min_area_frac=0.002,
                        angle_tol_deg=2.5, offset_tol=0.06):
    """Cluster planar triangle patches in an orientation-agnostic way.

    Groups faces by normal direction first, refines each group's area-weighted
    normal, then clusters by offset along that refined normal so tiny normal
    noise does not drift the offset over large coordinates.
    """
    N = np.asarray(mesh.face_normals, dtype=float)
    A = np.asarray(mesh.area_faces, dtype=float)
    C = np.asarray(mesh.triangles_center, dtype=float)
    total_area = float(A.sum())
    if total_area <= 0.0:
        return []
    if min_area is None:
        min_area = max(4.0, float(min_area_frac) * total_area)

    cos_tol = math.cos(math.radians(angle_tol_deg))
    used = np.zeros(len(N), dtype=bool)
    order = np.argsort(-A)
    planes = []

    for idx in order:
        if used[idx] or A[idx] <= 1e-6:
            continue
        n0 = N[idx]
        # Normal group
        nmask = (~used) & ((N @ n0) >= cos_tol)
        idxs = np.where(nmask)[0]
        if len(idxs) == 0:
            continue
        if float(A[idxs].sum()) < min_area:
            used[idxs] = True
            continue
        # Refined area-weighted normal for this normal family
        n_avg = _unit((N[idxs] * A[idxs, None]).sum(axis=0))
        # Re-select faces matching refined normal
        nmask2 = (~used) & ((N @ n_avg) >= cos_tol)
        idxs = np.where(nmask2)[0]
        used[idxs] = True

        # Cluster by 1D offset along n_avg
        offs = C[idxs] @ n_avg
        s_ord = np.argsort(offs)
        s_idxs = idxs[s_ord]
        s_offs = offs[s_ord]

        start = 0
        while start < len(s_idxs):
            end = start + 1
            while end < len(s_idxs) and (s_offs[end] - s_offs[end - 1]) <= offset_tol:
                end += 1
            cl = s_idxs[start:end]
            area = float(A[cl].sum())
            if area >= min_area:
                n_cl = _unit((N[cl] * A[cl, None]).sum(axis=0))
                d_cl = float((C[cl] @ n_cl * A[cl]).sum() / area)
                planes.append({
                    "normal": n_cl,
                    "offset": d_cl,
                    "area": area,
                    "face_indices": cl,
                })
            start = end

    planes.sort(key=lambda p: -p["area"])
    return planes


def _dedup_directions(dirs, angle_tol_deg=6.0):
    """Deduplicate undirected unit vectors (v and -v treated as equivalent)."""
    cos_tol = math.cos(math.radians(angle_tol_deg))
    out = []
    for d in dirs:
        u = _unit(d)
        if np.linalg.norm(u) < 0.5:
            continue
        if any(abs(float(np.dot(u, prev))) >= cos_tol for prev in out):
            continue
        out.append(u)
    return out


def _slice_envelope(mesh, u, v, n, u_val, v_samples):
    """Intersect mesh with plane (p . u = u_val) and return max (p . n) at each v_sample."""
    import trimesh

    seg = trimesh.intersections.mesh_plane(mesh, u, u * float(u_val))
    out = np.full(len(v_samples), np.nan)
    if len(seg) == 0:
        return out
    a = seg[:, 0]
    b = seg[:, 1]
    va = a @ v
    vb = b @ v
    wa = a @ n
    wb = b @ n
    diff = vb - va
    nz = np.abs(diff) > 1e-12
    va, vb, wa, wb, diff = va[nz], vb[nz], wa[nz], wb[nz], diff[nz]
    if len(va) == 0:
        return out
    # Vectorized segment-sample overlap via sorted v_samples
    v_lo = np.minimum(va, vb)
    v_hi = np.maximum(va, vb)
    i0 = np.searchsorted(v_samples, v_lo, side="left")
    i1 = np.searchsorted(v_samples, v_hi, side="right")
    for k in range(len(va)):
        s, e = int(i0[k]), int(i1[k])
        if s >= e:
            continue
        vs = v_samples[s:e]
        ws = wa[k] + (vs - va[k]) / diff[k] * (wb[k] - wa[k])
        cur = out[s:e]
        better = np.isnan(cur) | (ws > cur)
        cur[better] = ws[better]
    return out



def _shoulder_model_rms(v_pts, w_pts, vc, wc, R, w_ridge, rf):
    """RMS error of (v_pts, w_pts) against trough circle(R) + tangent edge fillet(rf) + ridge(w_ridge)."""
    dv_abs = np.abs(v_pts - vc)
    if rf <= 1e-6:
        dw = w_ridge - wc
        if dw >= R:
            return float("inf")
        v_sharp = math.sqrt(max(R * R - dw * dw, 0.0))
        w_mod = np.where(
            dv_abs <= v_sharp,
            wc - np.sqrt(np.maximum(R * R - dv_abs * dv_abs, 0.0)),
            w_ridge,
        )
        return float(np.sqrt(np.mean((w_pts - w_mod) ** 2)))
    wf = w_ridge - rf
    dw = wf - wc
    sum_r = R + rf
    if abs(dw) >= sum_r - 1e-4:
        return float("inf")
    dv_f = math.sqrt(sum_r * sum_r - dw * dw)
    dv_t = (R / sum_r) * dv_f
    w_mod = np.empty_like(w_pts)
    m_tr = dv_abs <= dv_t
    m_fl = (dv_abs > dv_t) & (dv_abs < dv_f)
    m_rg = dv_abs >= dv_f
    w_mod[m_tr] = wc - np.sqrt(np.maximum(R * R - dv_abs[m_tr] ** 2, 0.0))
    w_mod[m_fl] = wf + np.sqrt(np.maximum(rf * rf - (dv_abs[m_fl] - dv_f) ** 2, 0.0))
    w_mod[m_rg] = w_ridge
    return float(np.sqrt(np.mean((w_pts - w_mod) ** 2)))


def _fit_groove_edge_fillet(v_pts, w_pts, vc, wc, R, w_ridge, max_rf):
    """Fit a tangent shoulder fillet radius rf along the edges of a cylindrical groove.

    Returns (rf, e_best, e0_sharp) if a genuine fillet is present, else (None, e_best, e0_sharp).
    """
    if len(v_pts) < 8 or max_rf < 0.12:
        return None, float("inf"), float("inf")
    e0 = _shoulder_model_rms(v_pts, w_pts, vc, wc, R, w_ridge, 0.0)
    if not np.isfinite(e0):
        return None, e0, e0
    grid = np.linspace(0.08, max_rf, 45)
    errs = [_shoulder_model_rms(v_pts, w_pts, vc, wc, R, w_ridge, float(r)) for r in grid]
    best_i = int(np.argmin(errs))
    r_lo = float(grid[max(0, best_i - 1)])
    r_hi = float(grid[min(len(grid) - 1, best_i + 1)])
    gr = 0.6180339887498949
    for _ in range(18):
        m1 = r_hi - gr * (r_hi - r_lo)
        m2 = r_lo + gr * (r_hi - r_lo)
        if (_shoulder_model_rms(v_pts, w_pts, vc, wc, R, w_ridge, m1)
                < _shoulder_model_rms(v_pts, w_pts, vc, wc, R, w_ridge, m2)):
            r_hi = m2
        else:
            r_lo = m1
    r_best = 0.5 * (r_lo + r_hi)
    e_best = _shoulder_model_rms(v_pts, w_pts, vc, wc, R, w_ridge, r_best)
    if (r_best >= 0.12 and e_best <= max(0.04, 0.10 * r_best)
            and e_best <= 0.45 * e0 and (e0 - e_best) >= 0.025):
        return float(r_best), float(e_best), float(e0)
    return None, float(e_best), float(e0)


def detect_cylindrical_grooves(mesh, planes=None, min_arc_deg=60.0):
    """Detect general partially-cylindrical groove cuts on any planar host face.

    Finds trough/groove cuts whose cylinder centers lie on or near a planar
    host face (cutting roughly halfway through), discovering radius, spacing
    (pitch), count, axial direction, and per-groove centers directly from the
    mesh. Orientation-agnostic: works on top, bottom, side, or rotated faces.

    Returns a list of detected groove-pattern dicts, sorted by groove count
    descending. Each dict has:
        host_normal, host_offset, ridge_offset,
        axis (groove extrusion dir u), pattern_dir (v = n x u),
        u_span (u_lo, u_hi), radius, pitch, count,
        grooves: list of {v_center, w_center, radius, residual, span_deg,
                          depth, point_3d}
    """
    if planes is None:
        planes = detect_major_planes(mesh)
    if not planes:
        return []

    V = np.asarray(mesh.vertices, dtype=float)
    N = np.asarray(mesh.face_normals, dtype=float)
    C = np.asarray(mesh.triangles_center, dtype=float)
    A = np.asarray(mesh.area_faces, dtype=float)

    # Group planes by normal direction so stepped/recessed host faces share one check
    host_normals = []
    cos_host = math.cos(math.radians(4.0))
    for pl in planes:
        pn = pl["normal"]
        if any(float(np.dot(pn, h)) >= cos_host for h in host_normals):
            continue
        host_normals.append(pn)

    patterns = []
    for n in host_normals:
        w_all = V @ n
        w_min_all = float(w_all.min())
        w_max_all = float(w_all.max())
        thickness = w_max_all - w_min_all
        if thickness < 1.0:
            continue

        # Host planes aligned with n (near the outer side w_max_all, measured along n)
        near_planes = [pl for pl in planes
                       if float(np.dot(pl["normal"], n)) >= cos_host
                       and float(np.mean(C[pl["face_indices"]] @ n)) >= w_max_all - 0.25 * thickness]
        if not near_planes:
            continue
        d_host = float(w_max_all)

        # Candidate groove axes u perpendicular to n:
        # 1) PCA of non-planar outward-facing triangles near the host face.
        #    Groove triangles have normals in the (v, n) plane, so their
        #    projection into the host plane has minimum variance along u!
        e1, e2 = _orthonormal_basis(n)
        cands_u = []
        w_c = C @ n
        ndot = N @ n
        nonplanar = (w_c >= d_host - 0.35 * thickness) & (ndot > 0.05) & (ndot < 0.992)
        if np.count_nonzero(nonplanar) >= 12:
            # Project face normals onto (e1, e2), weighted by area
            n_sub = N[nonplanar]
            a_sub = A[nonplanar]
            proj = np.column_stack([n_sub @ e1, n_sub @ e2])
            cov = (proj.T * a_sub) @ proj
            eigvals, eigvecs = np.linalg.eigh(cov)
            # Smallest eigenvector is candidate groove axis u; also add largest
            for k in (0, 1):
                u_cand = eigvecs[0, k] * e1 + eigvecs[1, k] * e2
                cands_u.append(_unit(u_cand))

        # 2) OBB principal axes of vertices near the host face
        v_near = V[w_all >= d_host - 0.30 * thickness]
        if len(v_near) >= 10:
            p2 = np.column_stack([v_near @ e1, v_near @ e2])
            p2 = p2 - p2.mean(axis=0)
            _, _, vh = np.linalg.svd(p2, full_matrices=False)
            for k in (0, 1):
                cands_u.append(_unit(vh[k, 0] * e1 + vh[k, 1] * e2))

        cands_u = _dedup_directions(cands_u, angle_tol_deg=6.0)

        for u in cands_u:
            v = _unit(np.cross(n, u))
            u_all = V @ u
            v_all = V @ v
            u_lo, u_hi = float(u_all.min()), float(u_all.max())
            v_lo, v_hi = float(v_all.min()), float(v_all.max())
            u_span = u_hi - u_lo
            v_span = v_hi - v_lo
            if u_span < 2.0 or v_span < 3.0:
                continue

            # Sample 11 interior slices along u (avoiding outer 12% fillets/edges)
            u_vals = np.linspace(u_lo + 0.12 * u_span, u_hi - 0.12 * u_span, 11)
            n_v = max(200, min(2000, int(round(v_span / 0.06)) + 1))
            v_samples = np.linspace(v_lo + 0.04 * v_span, v_hi - 0.04 * v_span, n_v)

            profs = np.array([_slice_envelope(mesh, u, v, n, uv, v_samples) for uv in u_vals])
            # Find the largest cluster of mutually consistent slices (ignoring hole-interrupted ones)
            # Two slices agree if at least 60% of shared finite samples match within 0.08 mm
            best_cluster = []
            for i in range(len(u_vals)):
                pi = profs[i]
                fi = np.isfinite(pi)
                if np.count_nonzero(fi) < 30:
                    continue
                cl = [i]
                for j in range(len(u_vals)):
                    if j == i:
                        continue
                    pj = profs[j]
                    both = fi & np.isfinite(pj)
                    if np.count_nonzero(both) < 30:
                        continue
                    agree_frac = float(np.mean(np.abs(pi[both] - pj[both]) <= 0.08))
                    if agree_frac >= 0.70:
                        cl.append(j)
                if len(cl) > len(best_cluster):
                    best_cluster = cl

            if len(best_cluster) < 2:
                continue
            cl_u = u_vals[best_cluster]
            if float(cl_u.max() - cl_u.min()) < max(1.5, 0.25 * u_span):
                continue

            # Median profile across consistent slices (avoid all-NaN warning)
            cl_profs = profs[best_cluster]
            has_any = np.any(np.isfinite(cl_profs), axis=0)
            med = np.full(len(v_samples), np.nan)
            if np.any(has_any):
                med[has_any] = np.nanmedian(cl_profs[:, has_any], axis=0)
            valid = np.isfinite(med)
            if np.count_nonzero(valid) < 40:
                continue

            # Find local maxima (ridges) and local minima (troughs) in med(v).
            # This works whether grooves sit on the outer host plane or on a
            # slightly recessed plateau (no global threshold needed).
            near_top = valid & (med >= d_host - 0.30 * thickness)
            if np.count_nonzero(near_top) < 20:
                continue
            w_outer = float(np.percentile(med[near_top], 90))
            # Trim steep outer edge drop-offs (e.g. large outer edge fillets)
            in_face = np.where(valid & (med >= w_outer - 0.25 * thickness))[0]
            if len(in_face) < 20:
                continue
            i_start, i_end = int(in_face[0]), int(in_face[-1])
            if i_end - i_start < 20:
                continue

            # Compute local upper envelope (running max over +/- window) to locate
            # ridges and valleys cleanly even on slightly noisy/faceted profiles.
            sub_w = med[i_start:i_end + 1].copy()
            # Fill isolated NaNs linearly inside the face span
            fin = np.isfinite(sub_w)
            if np.count_nonzero(fin) < 20:
                continue
            if not np.all(fin):
                idx_all = np.arange(len(sub_w))
                sub_w = np.interp(idx_all, idx_all[fin], sub_w[fin])

            # Smooth with a 3-point box filter solely for peak/valley detection
            kernel = np.array([0.25, 0.5, 0.25])
            sm = np.convolve(np.pad(sub_w, 1, mode="edge"), kernel, mode="valid")

            # Local valleys: below both left and right neighbors within a small radius
            # Find peaks (local maxima with height >= local_min + 0.20)
            dv = float(v_samples[1] - v_samples[0])
            win = max(3, int(round(0.35 / max(dv, 1e-6))))
            # Find candidate valleys: points that are the minimum in [i-win, i+win]
            valleys = []
            for k in range(win, len(sm) - win):
                seg_k = sm[k - win:k + win + 1]
                if sm[k] <= float(seg_k.min()) + 1e-9:
                    if not valleys or (k - valleys[-1]) > win:
                        valleys.append(k)
                    elif sm[k] < sm[valleys[-1]]:
                        valleys[-1] = k

            grooves = []
            max_half_w = max(15, int(round(min(12.0, 0.25 * v_span) / max(dv, 1e-6))))
            for vk in valleys:
                # Walk left and right from valley vk until hitting a ridge peak
                # (a point where sm stops rising and begins falling by > 0.05 mm,
                # or reaches a flat plateau)
                lk = vk
                l_best = sm[vk]
                l_best_k = vk
                for j in range(vk - 1, max(-1, vk - max_half_w) - 1, -1):
                    if sm[j] > l_best + 1e-4:
                        l_best = sm[j]
                        l_best_k = j
                    elif l_best - sm[j] > 0.08:
                        break
                    lk = j
                rk = vk
                r_best = sm[vk]
                r_best_k = vk
                for j in range(vk + 1, min(len(sm), vk + max_half_w + 1)):
                    if sm[j] > r_best + 1e-4:
                        r_best = sm[j]
                        r_best_k = j
                    elif r_best - sm[j] > 0.08:
                        break
                    rk = j

                s = i_start + l_best_k
                e = i_start + r_best_k
                if e - s < 6:
                    continue
                w_ridge = min(float(l_best), float(r_best))
                v_sub = v_samples[s:e + 1]
                w_sub = med[s:e + 1]
                ok_sub = np.isfinite(w_sub)
                if np.count_nonzero(ok_sub) < 6:
                    continue
                v_sub = v_sub[ok_sub]
                w_sub = w_sub[ok_sub]
                w_min = float(w_sub.min())
                depth = w_ridge - w_min
                if depth < 0.25 or depth > 0.45 * thickness:
                    continue

                # Fit circle to lower 75% of trough depth (excludes shoulder fillets)
                sel = w_sub <= w_min + 0.75 * depth
                if np.count_nonzero(sel) < 5:
                    sel = np.ones_like(w_sub, dtype=bool)
                fit = _fit_circle_2d(v_sub[sel], w_sub[sel])
                if fit is None:
                    continue
                vc, wc, R, resid = fit
                if R < 0.20 or R > 0.45 * thickness:
                    continue
                if resid > max(0.035, 0.035 * R):
                    continue
                # Concave trough: circle center must be ABOVE trough bottom
                if wc <= w_min + 0.4 * R:
                    continue
                # Center must lie on or near the ridge / host plane (cuts ~halfway through)
                if abs(wc - w_ridge) > max(0.45 * R, 0.45):
                    continue
                if abs(wc - d_host) > max(0.85 * R, 0.85):
                    continue

                ang = np.degrees(np.unwrap(np.arctan2(w_sub[sel] - wc, v_sub[sel] - vc)))
                span_deg = float(ang.max() - ang.min())
                if span_deg < min_arc_deg:
                    continue

                # Verify trough exists across at least 2 consistent slices spanning >= 1.5*R along u
                slice_ok = []
                for ci in best_cluster:
                    p_ci = profs[ci][s:e + 1]
                    fin_ci = np.isfinite(p_ci)
                    if np.count_nonzero(fin_ci) >= 5 and abs(float(p_ci[fin_ci].min()) - w_min) <= 0.14:
                        slice_ok.append(float(u_vals[ci]))
                if len(slice_ok) < 2 or (max(slice_ok) - min(slice_ok)) < max(1.5, 1.5 * R):
                    continue

                pt3 = vc * v + wc * n + 0.5 * (u_lo + u_hi) * u
                grooves.append({
                    "v_center": float(vc),
                    "w_center": float(wc),
                    "radius": float(R),
                    "residual": float(resid),
                    "span_deg": float(span_deg),
                    "depth": float(depth),
                    "w_ridge": float(w_ridge),
                    "point_3d": pt3,
                })

            if not grooves:
                continue

            # Cluster grooves with consistent radius (within 18% of median)
            radii = np.array([g["radius"] for g in grooves])
            r_med = float(np.median(radii))
            kept = [g for g in grooves if abs(g["radius"] - r_med) <= max(0.15, 0.18 * r_med)]
            if not kept:
                continue
            kept.sort(key=lambda g: g["v_center"])
            r_med = float(np.median([g["radius"] for g in kept]))

            # Compute spacing / pitch
            pitch = None
            if len(kept) >= 2:
                diffs = np.diff([g["v_center"] for g in kept])
                p_med = float(np.median(diffs))
                if p_med > 1.2 * r_med:
                    # Check if spacings are regular (within 12% of pitch or integer multiple)
                    ratios = diffs / p_med
                    nearest = np.maximum(1.0, np.round(ratios))
                    if float(np.max(np.abs(ratios - nearest))) <= 0.12:
                        pitch = p_med

            # Measure actual u-extent of the grooves across the host face
            # Probe finer u slices at the first/middle groove v_center
            g_mid = kept[len(kept) // 2]
            u_probe = np.linspace(u_lo, u_hi, 41)
            u_active = []
            v_win = np.array([g_mid["v_center"] - 0.15 * r_med,
                              g_mid["v_center"],
                              g_mid["v_center"] + 0.15 * r_med])
            for up in u_probe:
                wp = _slice_envelope(mesh, u, v, n, up, v_win)
                if np.any(np.isfinite(wp)) and float(np.nanmin(wp)) <= g_mid["w_center"] - 0.5 * r_med:
                    u_active.append(float(up))
            if u_active:
                g_u_lo, g_u_hi = min(u_active), max(u_active)
            else:
                g_u_lo, g_u_hi = u_lo, u_hi

            # Detect optional edge fillets along the groove shoulders using the median profile.
            half_win = 0.48 * pitch if pitch is not None else min(2.5 * r_med, 0.25 * v_span)
            max_rf = min(1.5 * r_med, 0.45 * (pitch if pitch is not None else 4.0 * r_med))
            rf_vals = []
            rf_errs = []
            rf_e0s = []
            for g in kept:
                gmask = valid & (np.abs(v_samples - g["v_center"]) <= half_win)
                rf, eb, e0 = _fit_groove_edge_fillet(
                    v_samples[gmask], med[gmask],
                    g["v_center"], g["w_center"], r_med, g["w_ridge"], max_rf,
                )
                g["edge_fillet_radius"] = rf
                if rf is not None:
                    rf_vals.append(rf)
                    rf_errs.append(eb)
                    rf_e0s.append(e0)
            edge_fillet_radius = None
            if rf_vals and len(rf_vals) >= max(1, (len(kept) + 1) // 2):
                edge_fillet_radius = float(np.median(rf_vals))

            # Measure the host surface that the ridges between grooves lie on:
            # coplanar with outer host plane, a flat recessed offset plane, or
            # a large-radius cylindrical crown/dish.
            ridge_surface = {"type": "host_plane", "offset": float(d_host), "recess": 0.0, "rms": 0.0}
            if len(kept) >= 2:
                rp_v_list, rp_w_list = [], []
                for gi in range(len(kept) - 1):
                    v0_g = float(kept[gi]["v_center"])
                    v1_g = float(kept[gi + 1]["v_center"])
                    vm = 0.5 * (v0_g + v1_g)
                    half_gap = max(0.25, 0.35 * ((v1_g - v0_g) - 2.0 * r_med))
                    rm = valid & (np.abs(v_samples - vm) <= half_gap)
                    if np.count_nonzero(rm) >= 2:
                        w_hi_r = float(med[rm].max())
                        rtop = rm & (med >= w_hi_r - 0.015)
                        rp_v_list.append(v_samples[rtop])
                        rp_w_list.append(med[rtop])
                if rp_v_list:
                    rp_v = np.concatenate(rp_v_list)
                    rp_w = np.concatenate(rp_w_list)
                    w_plane = float(np.median(rp_w))
                    rms_plane = float(np.sqrt(np.mean((rp_w - w_plane) ** 2)))
                    recess = float(d_host - w_plane)
                    if recess > 0.05:
                        pat_span = float(kept[-1]["v_center"] - kept[0]["v_center"])
                        use_cyl = False
                        if len(kept) >= 4 and len(rp_v) >= 6:
                            fit_rs = _fit_circle_2d(rp_v, rp_w)
                            if fit_rs is not None:
                                vc_s, wc_s, R_s, rms_arc = fit_rs
                                if (2.0 * pat_span <= R_s <= 10.0 * pat_span
                                        and rms_arc <= 0.45 * rms_plane
                                        and (rms_plane - rms_arc) >= 0.03):
                                    ridge_surface = {
                                        "type": "cylinder",
                                        "v_center": float(vc_s),
                                        "w_center": float(wc_s),
                                        "radius": float(R_s),
                                        "offset": w_plane,
                                        "recess": recess,
                                        "rms": float(rms_arc),
                                    }
                                    use_cyl = True
                        if not use_cyl:
                            ridge_surface = {
                                "type": "plane",
                                "offset": w_plane,
                                "recess": recess,
                                "rms": rms_plane,
                            }

            patterns.append({
                "ridge_surface": ridge_surface,
                "host_normal": n.copy(),
                "host_offset": float(d_host),
                "ridge_offset": float(np.median([g["w_ridge"] for g in kept])),
                "axis": u.copy(),
                "pattern_dir": v.copy(),
                "u_span": (float(g_u_lo), float(g_u_hi)),
                "mesh_u_span": (float(u_lo), float(u_hi)),
                "radius": float(r_med),
                "pitch": pitch,
                "count": len(kept),
                "edge_fillet_radius": edge_fillet_radius,
                "edge_fillet_count": len(rf_vals),
                "edge_fillet_rms": float(np.median(rf_errs)) if rf_errs else None,
                "edge_fillet_sharp_rms": float(np.median(rf_e0s)) if rf_e0s else None,
                "grooves": kept,
            })

    # Deduplicate patterns on the same host plane & axis
    patterns.sort(key=lambda p: (-p["count"], -abs(p["u_span"][1] - p["u_span"][0])))
    deduped = []
    for pat in patterns:
        dup = False
        for prev in deduped:
            if (float(np.dot(pat["host_normal"], prev["host_normal"])) > 0.98
                    and abs(float(np.dot(pat["axis"], prev["axis"]))) > 0.98):
                dup = True
                break
        if not dup:
            deduped.append(pat)
    return deduped


def _solve_fillet_to_line(vc, wc, R, rf, w_line, side_sgn):
    """Exact 2D tangent fillet (radius rf) between trough circle (vc, wc, R) and horizontal line w=w_line."""
    wf = w_line - rf
    dw = wf - wc
    sr = R + rf
    if abs(dw) >= sr - 0.05:
        return None
    dv = math.sqrt(sr * sr - dw * dw)
    vf = vc + side_sgn * dv
    pt_t = (vc + side_sgn * (R / sr) * dv, wc + (R / sr) * dw)
    pt_r = (vf, w_line)
    va = _unit([pt_r[0] - vf, pt_r[1] - wf])
    vb = _unit([pt_t[0] - vf, pt_t[1] - wf])
    vm = _unit(va + vb)
    pt_m = (vf + rf * vm[0], wf + rf * vm[1])
    return pt_r, pt_m, pt_t


def _solve_fillet_to_surface(vc, wc, R, rf, surf, side_sgn):
    """Exact 2D tangent fillet (radius rf) between trough circle (vc, wc, R) and ridge_surface."""
    if surf["type"] != "cylinder":
        return _solve_fillet_to_line(vc, wc, R, rf, float(surf["offset"]), side_sgn)
    vc_s = float(surf["v_center"])
    wc_s = float(surf["w_center"])
    R_s = float(surf["radius"])
    is_dish = wc_s > wc
    r1 = R + rf
    r2 = (R_s - rf) if is_dish else (R_s + rf)
    dx = vc_s - vc
    dy = wc_s - wc
    d = math.hypot(dx, dy)
    if d < 1e-6 or d >= r1 + r2 - 1e-4 or d <= abs(r1 - r2) + 1e-4:
        return None
    a = (r1 * r1 - r2 * r2 + d * d) / (2.0 * d)
    h2 = r1 * r1 - a * a
    if h2 <= 1e-12:
        return None
    h = math.sqrt(h2)
    xm = vc + a * dx / d
    ym = wc + a * dy / d
    c1 = (xm + h * (-dy / d), ym + h * (dx / d))
    c2 = (xm - h * (-dy / d), ym - h * (dx / d))
    vf, wf = c1 if (c1[0] - vc) * side_sgn > (c2[0] - vc) * side_sgn else c2
    t_g = _unit([vf - vc, wf - wc])
    pt_t = (vc + R * t_g[0], wc + R * t_g[1])
    t_s = _unit([vf - vc_s, wf - wc_s])
    pt_r = (vc_s + R_s * t_s[0], wc_s + R_s * t_s[1])
    va = _unit([pt_r[0] - vf, pt_r[1] - wf])
    vb = _unit([pt_t[0] - vf, pt_t[1] - wf])
    vm = _unit(va + vb)
    pt_m = (vf + rf * vm[0], wf + rf * vm[1])
    return pt_r, pt_m, pt_t


def cut_cylindrical_grooves(solid, pattern, extend=2.0, use_pattern_radius=True,
                            include_edge_fillets=True):
    """Subtract detected cylindrical grooves from a CadQuery Solid using pure analytic surfaces.

    When edge_fillet_radius is present (and include_edge_fillets=True), extrudes
    an analytic 2D profile with the circular trough arc and both tangent circular
    shoulder-fillet arcs (pure CYLINDER + PLANE faces, zero BSPLINEs). Otherwise
    subtracts plain analytic cylinders.
    """
    import cadquery as cq
    from reconstruct import check_manifold

    u = _unit(pattern["axis"])
    v = _unit(pattern["pattern_dir"])
    n = _unit(pattern["host_normal"])
    u_lo, u_hi = pattern["mesh_u_span"]
    u_start = u_lo - float(extend)
    length = (u_hi - u_lo) + 2.0 * float(extend)
    r_pat = float(pattern["radius"])
    rf_pat = pattern.get("edge_fillet_radius") if include_edge_fillets else None
    d_host = float(pattern["host_offset"])
    pitch = pattern.get("pitch")

    # When grooves have edge fillets and their interior ridges sit on a recovered
    # recessed host surface (offset plane or large-radius cylinder), build ONE
    # continuous pure-analytic 2D profile spanning the whole pattern so fillets
    # blend tangentially into the ridge surface with ZERO vertical step faces.
    ridge_surf = pattern.get("ridge_surface") or {"type": "host_plane", "offset": d_host}
    gs_sorted = sorted(pattern["grooves"], key=lambda g: float(g["v_center"]))
    if (rf_pat is not None and rf_pat >= 0.10 and len(gs_sorted) >= 2
            and ridge_surf.get("type") in ("plane", "cylinder")):
        rf = float(rf_pat)
        segs = []
        ok_cont = True
        for gi, g in enumerate(gs_sorted):
            r = r_pat if use_pattern_radius else float(g["radius"])
            vc = float(g["v_center"])
            wc = float(g["w_center"])
            left = (_solve_fillet_to_line(vc, wc, r, rf, d_host, -1.0)
                    if gi == 0 else _solve_fillet_to_surface(vc, wc, r, rf, ridge_surf, -1.0))
            right = (_solve_fillet_to_line(vc, wc, r, rf, d_host, +1.0)
                     if gi == len(gs_sorted) - 1 else _solve_fillet_to_surface(vc, wc, r, rf, ridge_surf, +1.0))
            if left is None or right is None:
                ok_cont = False
                break
            pr_L, pm_L, pt_L = left
            pr_R, pm_R, pt_R = right
            if gi > 0 and pr_L[0] <= segs[-1][6][0] + 0.02:
                ok_cont = False
                break
            segs.append((pr_L, pm_L, pt_L, (vc, wc - r), pt_R, pm_R, pr_R))

        if ok_cont and segs:
            y_dir = np.cross(u, v)
            y_sgn = 1.0 if float(np.dot(y_dir, n)) > 0.0 else -1.0
            plane = cq.Plane(
                origin=cq.Vector(*(u_start * u)),
                xDir=cq.Vector(*v),
                normal=cq.Vector(*u),
            )
            w_out = d_host + max(2.0, r_pat)
            wp = (cq.Workplane(plane)
                  .moveTo(segs[0][0][0], y_sgn * w_out)
                  .lineTo(segs[0][0][0], y_sgn * segs[0][0][1]))
            for gi, (pr_L, pm_L, pt_L, pm_B, pt_R, pm_R, pr_R) in enumerate(segs):
                if gi > 0:
                    prev_pr_R = segs[gi - 1][6]
                    if ridge_surf["type"] == "plane":
                        wp = wp.lineTo(pr_L[0], y_sgn * pr_L[1])
                    else:
                        vm = 0.5 * (prev_pr_R[0] + pr_L[0])
                        sgn_s = -1.0 if ridge_surf["w_center"] > d_host else 1.0
                        wm = ridge_surf["w_center"] + sgn_s * math.sqrt(
                            max(ridge_surf["radius"] ** 2 - (vm - ridge_surf["v_center"]) ** 2, 0.0))
                        wp = wp.threePointArc((vm, y_sgn * wm), (pr_L[0], y_sgn * pr_L[1]))
                wp = wp.threePointArc((pm_L[0], y_sgn * pm_L[1]), (pt_L[0], y_sgn * pt_L[1]))
                wp = wp.threePointArc((pm_B[0], y_sgn * pm_B[1]), (pt_R[0], y_sgn * pt_R[1]))
                wp = wp.threePointArc((pm_R[0], y_sgn * pm_R[1]), (pr_R[0], y_sgn * pr_R[1]))
            wp = wp.lineTo(segs[-1][6][0], y_sgn * w_out).close()
            try:
                tool = wp.extrude(length).val()
                cand = solid.cut(tool)
                sols = cand.Solids() if isinstance(cand, cq.Compound) else [cand]
                best = max(sols, key=lambda s: s.Volume()) if sols else None
                if best is not None and best.isValid() and check_manifold(best) == 0:
                    return best, len(gs_sorted)
            except Exception:
                pass

    cur = solid
    n_cut = 0
    for g in pattern["grooves"]:
        r = r_pat if use_pattern_radius else float(g["radius"])
        vc = float(g["v_center"])
        wc = float(g["w_center"])
        tool = None
        if rf_pat is not None and rf_pat >= 0.10:
            rf = float(rf_pat)
            w_ridge = float(g.get("w_ridge", d_host))
            if abs(d_host - w_ridge) <= 0.05:
                w_ridge = d_host
            else:
                w_ridge = min(d_host, w_ridge)
            wf = w_ridge - rf
            dw = wf - wc
            sum_r = r + rf
            if abs(dw) < sum_r - 0.05:
                dv = math.sqrt(sum_r * sum_r - dw * dw)
                # Ensure adjacent shoulder fillets never overlap
                if pitch is None or dv <= 0.48 * float(pitch):
                    vf_L = vc - dv
                    vf_R = vc + dv
                    t_frac = r / sum_r
                    pt_L = (vc - t_frac * dv, wc + t_frac * dw)
                    pt_R = (vc + t_frac * dv, wc + t_frac * dw)
                    pr_L = (vf_L, w_ridge)
                    pr_R = (vf_R, w_ridge)
                    aL1 = math.atan2(pr_L[1] - wf, pr_L[0] - vf_L)
                    aL2 = math.atan2(pt_L[1] - wf, pt_L[0] - vf_L)
                    aLm = 0.5 * (aL1 + aL2)
                    pm_L = (vf_L + rf * math.cos(aLm), wf + rf * math.sin(aLm))
                    pm_B = (vc, wc - r)
                    aR1 = math.atan2(pt_R[1] - wf, pt_R[0] - vf_R)
                    aR2 = math.atan2(pr_R[1] - wf, pr_R[0] - vf_R)
                    if aR1 < 0.0:
                        aR1 += 2.0 * math.pi
                    if aR2 < 0.0:
                        aR2 += 2.0 * math.pi
                    aRm = 0.5 * (aR1 + aR2)
                    pm_R = (vf_R + rf * math.cos(aRm), wf + rf * math.sin(aRm))
                    w_out = max(d_host, w_ridge) + max(2.0, r)
                    plane = cq.Plane(
                        origin=cq.Vector(*(u_start * u)),
                        xDir=cq.Vector(*v),
                        normal=cq.Vector(*u),
                    )
                    # Note: cq.Plane(origin, xDir=v, normal=u) has yDir = u x v = -n!
                    # Check sign of yDir . n so local Y aligns with +n:
                    y_dir = np.cross(u, v)
                    y_sgn = 1.0 if float(np.dot(y_dir, n)) > 0.0 else -1.0
                    tool = (cq.Workplane(plane)
                            .moveTo(pr_L[0], y_sgn * w_out)
                            .lineTo(pr_L[0], y_sgn * pr_L[1])
                            .threePointArc((pm_L[0], y_sgn * pm_L[1]), (pt_L[0], y_sgn * pt_L[1]))
                            .threePointArc((pm_B[0], y_sgn * pm_B[1]), (pt_R[0], y_sgn * pt_R[1]))
                            .threePointArc((pm_R[0], y_sgn * pm_R[1]), (pr_R[0], y_sgn * pr_R[1]))
                            .lineTo(pr_R[0], y_sgn * w_out)
                            .close()
                            .extrude(length).val())
        if tool is None:
            origin = vc * v + wc * n + u_start * u
            plane = cq.Plane(
                origin=cq.Vector(*origin),
                xDir=cq.Vector(*v),
                normal=cq.Vector(*u),
            )
            tool = cq.Workplane(plane).circle(r).extrude(length).val()
        cand = cur.cut(tool)
        sols = cand.Solids() if isinstance(cand, cq.Compound) else [cand]
        if len(sols) == 1 and sols[0].isValid() and check_manifold(sols[0]) == 0:
            cur = sols[0]
            n_cut += 1
        elif len(sols) > 1:
            best = max(sols, key=lambda s: s.Volume())
            if best.isValid() and check_manifold(best) == 0:
                cur = best
                n_cut += 1
    return cur, n_cut


# ---------------------------------------------------------------------------
# General lengthwise fillet detector (orientation-agnostic, any face)
# ---------------------------------------------------------------------------

def _stitch_segments_2d(seg2d, tol=1e-3):
    """Stitch unordered (M, 2, 2) 2D line segments into closed oriented polylines."""
    if len(seg2d) == 0:
        return []
    # Quantize endpoints into vertex IDs
    scale = 1.0 / tol
    v_map = {}
    verts = []
    adj = {}

    def get_vid(pt):
        key = (int(round(pt[0] * scale)), int(round(pt[1] * scale)))
        if key not in v_map:
            v_map[key] = len(verts)
            verts.append(pt)
            adj[v_map[key]] = []
        return v_map[key]

    edges = []
    for a, b in seg2d:
        if np.linalg.norm(b - a) < tol * 0.5:
            continue
        ia = get_vid(a)
        ib = get_vid(b)
        if ia == ib:
            continue
        eid = len(edges)
        edges.append((ia, ib))
        adj[ia].append((ib, eid))
        adj[ib].append((ia, eid))

    used = [False] * len(edges)
    loops = []
    for eid, (a, b) in enumerate(edges):
        if used[eid]:
            continue
        used[eid] = True
        chain = [a, b]
        # Walk forward
        while True:
            cur = chain[-1]
            nxt = None
            for nb, neid in adj[cur]:
                if not used[neid]:
                    used[neid] = True
                    nxt = nb
                    break
            if nxt is None:
                break
            if nxt == chain[0]:
                break
            chain.append(nxt)
        if len(chain) >= 4:
            pts = np.array([verts[i] for i in chain], dtype=float)
            # Ensure CCW orientation (positive signed area)
            x, y = pts[:, 0], pts[:, 1]
            area2 = float(np.sum(x * np.roll(y, -1) - np.roll(x, -1) * y))
            if area2 < 0.0:
                pts = pts[::-1].copy()
            loops.append(pts)
    return loops


def _merge_collinear_2d(pts, angle_tol_deg=1.8):
    """Merge consecutive collinear segments in a closed 2D CCW polyline."""
    n = len(pts)
    if n < 4:
        return pts
    cos_tol = math.cos(math.radians(angle_tol_deg))
    keep = []
    for i in range(n):
        p_prev = pts[(i - 1) % n]
        p_cur = pts[i]
        p_next = pts[(i + 1) % n]
        d1 = p_cur - p_prev
        d2 = p_next - p_cur
        l1 = float(np.linalg.norm(d1))
        l2 = float(np.linalg.norm(d2))
        if l1 < 1e-6 or l2 < 1e-6:
            continue
        cos_a = float(np.dot(d1, d2)) / (l1 * l2)
        if cos_a < cos_tol:
            keep.append(p_cur)
    if len(keep) < 3:
        return pts
    return np.array(keep, dtype=float)


def _extract_2d_arcs(loop, min_segs=3, min_turn_deg=1.5, max_turn_deg=42.0,
                     min_arc_deg=25.0, min_radius=0.3):
    """Extract circular arc candidates from a closed CCW 2D polyline.

    Separates curved arcs from straight walls/chamfers by breaking at sharp
    corners, sign flips, and straight-segment jumps (where an edge is much
    longer than adjacent arc chords or curvature drops sharply).
    """
    pts = _merge_collinear_2d(loop, angle_tol_deg=min_turn_deg)
    n = len(pts)
    if n < min_segs + 2:
        return []

    nxt = np.roll(pts, -1, axis=0)
    diffs = nxt - pts
    lens = np.linalg.norm(diffs, axis=1)
    dirs = diffs / np.maximum(lens[:, None], 1e-12)

    prev_dirs = np.roll(dirs, 1, axis=0)
    cross = prev_dirs[:, 0] * dirs[:, 1] - prev_dirs[:, 1] * dirs[:, 0]
    dot = np.clip(prev_dirs[:, 0] * dirs[:, 0] + prev_dirs[:, 1] * dirs[:, 1], -1.0, 1.0)
    turns = np.degrees(np.arctan2(cross, dot))  # >0 = convex on CCW outer loop

    # An edge i (from pts[i] to pts[i+1]) is an arc-chord candidate if:
    # - its length is not a huge straight wall relative to the loop perimeter
    # - both endpoints don't have sharp corners > max_turn_deg
    # Specifically, mark vertices as breaks when:
    #   |turn[i]| > max_turn_deg  OR  |turn[i]| < min_turn_deg
    #   OR edge (i-1) or edge (i) is a long straight segment (len > 2.2 * min_neighbor_len and len > 1.5)
    #   OR local curvature ratio between adjacent vertices jumps by > 3.5x
    perim = float(lens.sum())
    edge_straight = np.zeros(n, dtype=bool)
    for i in range(n):
        l_cur = lens[i]
        l_prev = lens[(i - 1) % n]
        l_next = lens[(i + 1) % n]
        # A straight wall/chamfer is noticeably longer than its neighboring chords
        # or makes up > 12% of the perimeter with small turn
        if l_cur > 0.12 * perim:
            edge_straight[i] = True
        elif l_cur > 1.8 and l_cur > 2.4 * min(l_prev, l_next):
            edge_straight[i] = True

    # Build runs of consecutive non-straight edges with consistent turning sign
    # and consistent local radius of curvature.
    # For edge i, interior vertex is i+1 (turning angle turns[(i+1)%n]).
    # Walk around edges and split whenever an edge is straight, or turn at vertex
    # between edge i and edge i+1 flips sign, exceeds max_turn_deg, or changes
    # local curvature by > 3.5x.
    edge_breaks = [i for i in range(n) if edge_straight[i]]
    if not edge_breaks:
        # Find the longest edge to use as a starting seam
        edge_breaks = [int(np.argmax(lens))]

    b0 = edge_breaks[0]
    order = [(b0 + k) % n for k in range(n)]
    runs = []
    cur_edges = []
    cur_sign = 0
    cur_curv = None

    def flush():
        nonlocal cur_edges, cur_sign, cur_curv
        if len(cur_edges) >= min_segs:
            runs.append((list(cur_edges), cur_sign))
        cur_edges = []
        cur_sign = 0
        cur_curv = None

    for ei in order:
        if edge_straight[ei]:
            flush()
            continue
        if not cur_edges:
            cur_edges = [ei]
            cur_sign = 0
            cur_curv = None
            continue
        v_mid = ei  # vertex between previous edge (ei-1) and current edge ei
        t_deg = float(turns[v_mid])
        if abs(t_deg) < min_turn_deg or abs(t_deg) > max_turn_deg:
            flush()
            cur_edges = [ei]
            continue
        sgn = 1 if t_deg > 0 else -1
        # Local curvature at v_mid: |turn_rad| / avg_chord
        avg_l = 0.5 * (lens[(ei - 1) % n] + lens[ei])
        curv = abs(math.radians(t_deg)) / max(avg_l, 1e-6)
        if cur_sign != 0 and sgn != cur_sign:
            flush()
            cur_edges = [ei]
            continue
        if cur_curv is not None and (curv > 3.2 * cur_curv or cur_curv > 3.2 * curv):
            flush()
            cur_edges = [ei]
            continue
        cur_edges.append(ei)
        if cur_sign == 0:
            cur_sign = sgn
        cur_curv = curv if cur_curv is None else 0.5 * (cur_curv + curv)
    flush()

    results = []
    for edge_run, sgn in runs:
        if sgn == 0:
            continue
        # Vertices of this edge run: edge_run[0], ..., edge_run[-1], (edge_run[-1]+1)%n
        v_indices = list(edge_run) + [(edge_run[-1] + 1) % n]
        arc_pts = pts[v_indices]
        fit = _fit_circle_2d(arc_pts[:, 0], arc_pts[:, 1])
        if fit is None:
            continue
        c1, c2, R, resid = fit
        if R < min_radius or resid > max(0.055, 0.025 * R):
            continue
        ang = np.degrees(np.unwrap(np.arctan2(arc_pts[:, 1] - c2, arc_pts[:, 0] - c1)))
        span_deg = float(ang.max() - ang.min())
        if span_deg < min_arc_deg:
            continue

        pre_v = (v_indices[0] - 1) % n
        post_v = (v_indices[-1] + 1) % n
        results.append({
            "c1": float(c1),
            "c2": float(c2),
            "radius": float(R),
            "residual": float(resid),
            "convexity": "convex" if sgn > 0 else "concave",
            "span_deg": float(span_deg),
            "p_start": arc_pts[0].copy(),
            "p_end": arc_pts[-1].copy(),
            "p_before": pts[pre_v].copy(),
            "p_after": pts[post_v].copy(),
            "pts": arc_pts,
        })
    return results


def detect_lengthwise_fillets(mesh, planes=None, min_length_ratio=0.20,
                              min_length_radii=2.0):
    """Detect long constant-radius cylindrical fillets tangent to a planar face.

    Orientation-agnostic: works on top, bottom, side, or arbitrarily rotated
    faces. Also detects an optional tangent planar chamfer strip meeting an
    adjacent planar face, and measures tapered end runouts if present.

    Returns a list of detected fillet dicts, sorted by axial length descending.
    """
    import trimesh

    if planes is None:
        planes = detect_major_planes(mesh)
    if not planes:
        return []

    V = np.asarray(mesh.vertices, dtype=float)
    # Candidate axes u:
    # 1) Cross-products of pairs of non-parallel major planes
    cands_u = []
    top_planes = planes[:16]
    for i in range(len(top_planes)):
        ni = top_planes[i]["normal"]
        for j in range(i + 1, len(top_planes)):
            nj = top_planes[j]["normal"]
            if abs(float(np.dot(ni, nj))) < 0.95:
                cands_u.append(np.cross(ni, nj))
    # 2) Principal axes of vertices (PCA)
    vc = V - V.mean(axis=0)
    _, _, vh = np.linalg.svd(vc, full_matrices=False)
    for k in range(3):
        cands_u.append(vh[k])
    cands_u = _dedup_directions(cands_u, angle_tol_deg=5.0)

    detected = []
    for u in cands_u:
        u_all = V @ u
        u_min, u_max = float(u_all.min()), float(u_all.max())
        u_span = u_max - u_min
        if u_span < 3.0:
            continue
        e1, e2 = _orthonormal_basis(u)

        # Planes parallel to u (normals perpendicular to u)
        u_planes = [pl for pl in planes if abs(float(np.dot(pl["normal"], u))) < 0.06]
        if not u_planes:
            continue

        n_slices = 29
        u_vals = np.linspace(u_min + 0.03 * u_span, u_max - 0.03 * u_span, n_slices)
        du = float(u_vals[1] - u_vals[0])

        # Extract 2D arcs per slice
        slice_arcs = []
        for uv in u_vals:
            seg = trimesh.intersections.mesh_plane(mesh, u, u * float(uv))
            if len(seg) == 0:
                slice_arcs.append([])
                continue
            seg2d = np.stack([
                np.stack([seg[:, 0] @ e1, seg[:, 0] @ e2], axis=-1),
                np.stack([seg[:, 1] @ e1, seg[:, 1] @ e2], axis=-1),
            ], axis=1)
            loops = _stitch_segments_2d(seg2d)
            arcs = []
            for lp in loops:
                arcs.extend(_extract_2d_arcs(lp))
            slice_arcs.append(arcs)

        # Cluster matching arcs across slices
        clusters = []
        for si, arcs in enumerate(slice_arcs):
            for arc in arcs:
                matched = None
                for cl in clusters:
                    if cl["convexity"] != arc["convexity"]:
                        continue
                    r_ref = cl["r_med"]
                    tol = max(0.18, 0.05 * r_ref)
                    if (abs(arc["radius"] - r_ref) <= tol
                            and math.hypot(arc["c1"] - cl["c1_med"],
                                           arc["c2"] - cl["c2_med"]) <= tol):
                        matched = cl
                        break
                if matched is None:
                    clusters.append({
                        "convexity": arc["convexity"],
                        "slices": [(si, arc)],
                        "c1_med": arc["c1"],
                        "c2_med": arc["c2"],
                        "r_med": arc["radius"],
                    })
                else:
                    matched["slices"].append((si, arc))
                    matched["c1_med"] = float(np.median([a["c1"] for _, a in matched["slices"]]))
                    matched["c2_med"] = float(np.median([a["c2"] for _, a in matched["slices"]]))
                    matched["r_med"] = float(np.median([a["radius"] for _, a in matched["slices"]]))

        for cl in clusters:
            # Find longest contiguous run of slices (allowing 1-slice gap for holes/noise)
            s_idxs = sorted(set(si for si, _ in cl["slices"]))
            if len(s_idxs) < 4:
                continue
            best_run = []
            cur_run = [s_idxs[0]]
            for si in s_idxs[1:]:
                if si - cur_run[-1] <= 2:
                    cur_run.append(si)
                else:
                    if len(cur_run) > len(best_run):
                        best_run = cur_run
                    cur_run = [si]
            if len(cur_run) > len(best_run):
                best_run = cur_run
            if len(best_run) < 4:
                continue

            u_lo_band = float(u_vals[best_run[0]])
            u_hi_band = float(u_vals[best_run[-1]])
            length = u_hi_band - u_lo_band
            R = cl["r_med"]
            if length < max(min_length_radii * R, min_length_ratio * u_span):
                continue

            # Refine circle using all points from the contiguous run
            run_set = set(best_run)
            run_arcs = [a for si, a in cl["slices"] if si in run_set]
            all_pts = np.vstack([a["pts"] for a in run_arcs])
            fit = _fit_circle_2d(all_pts[:, 0], all_pts[:, 1])
            if fit is None:
                continue
            c1, c2, R, resid = fit
            if resid > max(0.06, 0.03 * R):
                continue

            center_3d = c1 * e1 + c2 * e2 + 0.5 * (u_lo_band + u_hi_band) * u
            # Representative middle arc for endpoint / tangency analysis
            mid_arc = run_arcs[len(run_arcs) // 2]
            p_start = mid_arc["p_start"]
            p_end = mid_arc["p_end"]
            center_2d = np.array([c1, c2])

            # Check tangent planes among u_planes
            # For a convex fillet, outward plane normal points AWAY from center_2d:
            #   (p_tang - center_2d) . pn_2d > 0 and center . pn + R == offset (for convex)
            # For a concave fillet, outward plane normal points TOWARD center_2d:
            #   center . pn - R == offset
            sgn_out = 1.0 if cl["convexity"] == "convex" else -1.0
            tangent_planes = []
            for pl in u_planes:
                pn = pl["normal"]
                pn2 = np.array([float(np.dot(pn, e1)), float(np.dot(pn, e2))])
                pn2_norm = float(np.linalg.norm(pn2))
                if pn2_norm < 0.95:
                    continue
                pn2 = pn2 / pn2_norm
                # Signed distance from center to plane along outward normal
                c_dot_n = float(np.dot(center_3d, pn))
                expected = pl["offset"] - sgn_out * R
                if abs(c_dot_n - expected) > max(0.16, 0.045 * R):
                    continue
                # Tangency point in 2D
                t_pt = center_2d + sgn_out * R * pn2
                d_start = float(np.linalg.norm(p_start - t_pt))
                d_end = float(np.linalg.norm(p_end - t_pt))
                min_d = min(d_start, d_end)
                if min_d <= max(0.8, 0.22 * R):
                    tangent_planes.append({
                        "normal": pn.copy(),
                        "normal_2d": pn2,
                        "offset": float(pl["offset"]),
                        "area": float(pl["area"]),
                        "tangent_2d": t_pt,
                        "which_end": "start" if d_start <= d_end else "end",
                        "endpoint_dist": min_d,
                    })

            if not tangent_planes:
                continue

            # Sort tangent planes: largest area first (primary host wall)
            tangent_planes.sort(key=lambda tp: -tp["area"])
            primary = tangent_planes[0]
            secondary = tangent_planes[1] if len(tangent_planes) >= 2 else None

            # Check if secondary tangent plane is a tilted chamfer strip
            # (not orthogonal to primary, i.e. 0.15 < |n1 . n2| < 0.95)
            chamfer_plane = None
            adjacent_plane = None
            if secondary is not None:
                nd = abs(float(np.dot(primary["normal"], secondary["normal"])))
                if nd > 0.15 and nd < 0.96:
                    chamfer_plane = secondary
                    # Find the adjacent major plane that the chamfer meets:
                    # intersect the chamfer line (nc . p = dc) with each candidate
                    # major plane roughly orthogonal to primary (|n1 . np| < 0.5)
                    # and check that the intersection lies close to the chamfer's
                    # tangent point (within 3*R) and on the chamfer side of primary.
                    nc2 = secondary["normal_2d"]
                    dc = float(secondary["offset"])
                    p_tc = secondary["tangent_2d"]
                    n1_2 = primary["normal_2d"]
                    d1_2 = float(primary["offset"])
                    best_adj = None
                    best_score = float("inf")
                    for pl in u_planes:
                        pn = pl["normal"]
                        if abs(float(np.dot(pn, primary["normal"]))) > 0.50:
                            continue
                        if abs(float(np.dot(pn, secondary["normal"]))) > 0.92:
                            continue
                        if pl["area"] < secondary["area"] * 0.5:
                            continue
                        pn2 = np.array([float(np.dot(pn, e1)), float(np.dot(pn, e2))])
                        pn2_n = float(np.linalg.norm(pn2))
                        if pn2_n < 0.95:
                            continue
                        pn2 = pn2 / pn2_n
                        Mc = np.vstack([nc2, pn2])
                        if abs(float(np.linalg.det(Mc))) < 0.15:
                            continue
                        p_int = np.linalg.solve(Mc, np.array([dc, float(pl["offset"])]))
                        dist_tc = float(np.linalg.norm(p_int - p_tc))
                        # Intersection must be inside primary wall (p_int . n1 < d1)
                        # and within reasonable chamfer length (0.1..2.5 * R)
                        if float(np.dot(p_int, n1_2)) < d1_2 - 0.1 and dist_tc <= 2.5 * R:
                            # Check that p_int is close to actual mesh vertices in the band
                            score = dist_tc / max(pl["area"], 1.0)
                            if score < best_score:
                                best_score = score
                                best_adj = {
                                    "normal": pn.copy(),
                                    "normal_2d": pn2,
                                    "offset": float(pl["offset"]),
                                    "area": float(pl["area"]),
                                }
                    adjacent_plane = best_adj
                elif nd <= 0.50:
                    adjacent_plane = secondary
            if adjacent_plane is None and chamfer_plane is None:
                # Only 1 tangent plane detected; find the closest orthogonal major plane
                # near the other endpoint of the arc
                other_pt = p_end if primary["which_end"] == "start" else p_start
                for pl in u_planes:
                    if abs(float(np.dot(pl["normal"], primary["normal"]))) > 0.50:
                        continue
                    pn = pl["normal"]
                    pn2 = np.array([float(np.dot(pn, e1)), float(np.dot(pn, e2))])
                    d_pl = abs(float(np.dot(other_pt, pn2)) - pl["offset"])
                    if d_pl <= max(0.35, 0.10 * R):
                        adjacent_plane = {
                            "normal": pn.copy(),
                            "normal_2d": pn2 / max(float(np.linalg.norm(pn2)), 1e-12),
                            "offset": float(pl["offset"]),
                            "area": float(pl["area"]),
                        }
                        break

            # Measure end runouts along u (does the fillet run to the part boundary
            # or taper back to the primary host plane?)
            runout_lo = _measure_fillet_runout(
                mesh, u, primary["normal"], primary["offset"],
                adjacent_plane["normal"] if adjacent_plane is not None else None,
                adjacent_plane["offset"] if adjacent_plane is not None else None,
                u_lo_band, u_min, direction=-1.0, radius=R,
            )
            runout_hi = _measure_fillet_runout(
                mesh, u, primary["normal"], primary["offset"],
                adjacent_plane["normal"] if adjacent_plane is not None else None,
                adjacent_plane["offset"] if adjacent_plane is not None else None,
                u_hi_band, u_max, direction=+1.0, radius=R,
            )

            detected.append({
                "radius": float(R),
                "axis": u.copy(),
                "e1": e1.copy(),
                "e2": e2.copy(),
                "center_2d": center_2d.copy(),
                "center_3d": center_3d.copy(),
                "convexity": cl["convexity"],
                "length": float(length),
                "axial_span": (float(u_lo_band), float(u_hi_band)),
                "mesh_u_span": (float(u_min), float(u_max)),
                "residual": float(resid),
                "span_deg": float(np.median([a["span_deg"] for a in run_arcs])),
                "primary_plane": primary,
                "chamfer_plane": chamfer_plane,
                "adjacent_plane": adjacent_plane,
                "tangent_planes": tangent_planes,
                "runout_lo": runout_lo,
                "runout_hi": runout_hi,
            })

    # Deduplicate same cylinder detected from slightly different candidate axes
    detected.sort(key=lambda f: -f["length"])
    deduped = []
    for f in detected:
        dup = False
        for prev in deduped:
            if abs(float(np.dot(f["axis"], prev["axis"]))) > 0.96:
                # Distance between cylinder axes
                dp = f["center_3d"] - prev["center_3d"]
                dp_perp = dp - float(np.dot(dp, prev["axis"])) * prev["axis"]
                if (float(np.linalg.norm(dp_perp)) <= max(0.3, 0.1 * prev["radius"])
                        and abs(f["radius"] - prev["radius"]) <= max(0.2, 0.1 * prev["radius"])):
                    dup = True
                    break
        if not dup:
            deduped.append(f)
    return deduped


def _measure_fillet_runout(mesh, u, wall_n, wall_d, adj_n, adj_d,
                           u_band_edge, u_mesh_edge, direction, radius):
    """Probe outward from u_band_edge toward u_mesh_edge to find where the fillet
    recess vanishes back into the primary host wall.

    Returns dict {tapered: bool, u_full: float, u_zero: float}.
    """
    import trimesh

    if adj_n is None or adj_d is None:
        return {"tapered": False, "u_full": float(u_band_edge), "u_zero": float(u_mesh_edge)}

    dist_to_edge = abs(u_mesh_edge - u_band_edge)
    if dist_to_edge < 0.8:
        return {"tapered": False, "u_full": float(u_band_edge), "u_zero": float(u_mesh_edge)}

    # Probe along u from well inside the constant-radius band toward u_mesh_edge
    u_start = u_band_edge - direction * max(6.0, 1.5 * radius)
    u_end = u_mesh_edge
    n_steps = max(12, min(40, int(round(abs(u_end - u_start) / 0.5)) + 1))
    us = np.linspace(u_start, u_end, n_steps)

    # Measure inward recess from wall_n near the adjacent face (within 0.25*R of adj plane)
    recesses = []
    for uv in us:
        seg = trimesh.intersections.mesh_plane(mesh, u, u * float(uv))
        if len(seg) == 0:
            recesses.append(np.nan)
            continue
        pts = seg.reshape(-1, 3)
        d_adj = adj_d - (pts @ adj_n)  # positive going inward from adj_plane
        near_adj = pts[(d_adj >= -0.05) & (d_adj <= 0.25)]
        if len(near_adj) == 0:
            recesses.append(np.nan)
            continue
        # Outermost point along wall_n (closest to wall_d)
        inward = wall_d - (near_adj @ wall_n)
        recesses.append(float(inward.min()))

    recesses = np.array(recesses, dtype=float)
    valid = np.isfinite(recesses)
    if np.count_nonzero(valid) < 4:
        return {"tapered": False, "u_full": float(u_band_edge), "u_zero": float(u_mesh_edge)}

    # Full recess depth at the band interior
    full_rec = float(np.nanmax(recesses[:max(4, n_steps // 3)]))
    if full_rec < 0.25:
        return {"tapered": False, "u_full": float(u_band_edge), "u_zero": float(u_mesh_edge)}

    # Find last u where recess is >= 92% of full_rec and first u where recess <= 0.08
    u_full = float(u_start)
    u_zero = None
    for uv, rec in zip(us, recesses):
        if not np.isfinite(rec):
            continue
        if rec >= 0.92 * full_rec:
            u_full = float(uv)
        if rec <= 0.08:
            u_zero = float(uv)
            break

    if u_zero is None:
        return {"tapered": False, "u_full": float(u_full), "u_zero": float(u_mesh_edge)}
    if abs(u_zero - u_full) < 0.5:
        return {"tapered": False, "u_full": float(u_full), "u_zero": float(u_zero)}

    # Refine linear ramp endpoints (u_zero, u_full) by least-squares fit on the
    # transition points so a single ramp plane best approximates the curved runout.
    lo_t, hi_t = min(u_full, u_zero), max(u_full, u_zero)
    tmask = (valid & (us >= lo_t) & (us <= hi_t)
             & (recesses >= 0.08 * full_rec) & (recesses <= 0.92 * full_rec))
    if np.count_nonzero(tmask) >= 3:
        r_t = recesses[tmask]
        u_t = us[tmask]
        # Fit u = a * rec + b
        A_lin = np.column_stack([r_t, np.ones_like(r_t)])
        a_lin, b_lin = np.linalg.lstsq(A_lin, u_t, rcond=None)[0]
        u_z_fit = float(b_lin)
        u_f_fit = float(a_lin * full_rec + b_lin)
        # Keep only if ordered consistently with direction
        if (u_z_fit - u_f_fit) * direction > 0.4:
            u_zero = u_z_fit
            u_full = u_f_fit

    # Measure optional draft tilt along adj_n from the runout faces themselves.
    # For a drafted/tilted end wall extruded along an axis tilted from adj_n,
    # the runout face normals satisfy (n . adj_n) / (n . u) == const.
    draft_ratio = 0.0
    C = np.asarray(mesh.triangles_center, dtype=float)
    N = np.asarray(mesh.face_normals, dtype=float)
    A = np.asarray(mesh.area_faces, dtype=float)
    cu = C @ u
    inw = wall_d - (C @ wall_n)
    ht = adj_d - (C @ adj_n)
    keep_u_sign = -direction
    rmask = ((cu >= min(u_zero, u_full) - 1.5) & (cu <= max(u_zero, u_full) + 1.5)
             & (inw > 0.02) & (inw < full_rec + 0.5)
             & (ht > 0.02) & (ht < radius + 0.2)
             & ((N @ u) * keep_u_sign > 0.08))
    if np.count_nonzero(rmask) >= 4:
        n_avg = _unit((N[rmask] * A[rmask, None]).sum(axis=0))
        nu_avg = float(np.dot(n_avg, u))
        nadj_avg = float(np.dot(n_avg, adj_n))
        if abs(nu_avg) > 0.15:
            dr = nadj_avg / nu_avg
            if abs(dr) <= 1.0:
                draft_ratio = float(dr)

    return {
        "tapered": True,
        "u_full": float(u_full),
        "u_zero": float(u_zero),
        "draft_ratio": draft_ratio,
    }


def _halfspace_box(point, normal_keep, size=250.0):
    """Return a large box on the unwanted side (-normal_keep) of a plane."""
    import cadquery as cq

    n = _unit(normal_keep)
    e1, _ = _orthonormal_basis(n)
    plane = cq.Plane(
        origin=cq.Vector(*point),
        xDir=cq.Vector(*e1),
        normal=cq.Vector(*(-n)),
    )
    return cq.Workplane(plane).rect(size, size).extrude(size).val()


def cut_lengthwise_fillet(solid, fillet, extend=2.0):
    """Subtract a detected convex lengthwise fillet (and optional tangent chamfer)
    from a CadQuery Solid using pure analytic geometry (cylinder + planes).

    Orientation-agnostic: works on any face (top, bottom, side, rotated).
    """
    import cadquery as cq
    from reconstruct import check_manifold

    if fillet["convexity"] != "convex":
        return solid, False
    primary = fillet.get("primary_plane")
    adj = fillet.get("adjacent_plane")
    if primary is None or adj is None:
        return solid, False

    u = _unit(fillet["axis"])
    e1 = _unit(fillet["e1"])
    e2 = _unit(fillet["e2"])
    R = float(fillet["radius"])
    c2d = np.asarray(fillet["center_2d"], dtype=float)

    n1 = np.asarray(primary["normal_2d"], dtype=float)
    d1 = float(primary["offset"])
    n2 = np.asarray(adj["normal_2d"], dtype=float)
    d2 = float(adj["offset"])

    # Corner point where primary and adjacent planes intersect in 2D:
    #   p . n1 = d1,  p . n2 = d2
    M = np.vstack([n1, n2])
    if abs(float(np.linalg.det(M))) < 0.15:
        return solid, False
    p_corner = np.linalg.solve(M, np.array([d1, d2]))

    # Tangency point on primary wall
    p_t1 = c2d + R * n1

    chamfer = fillet.get("chamfer_plane")
    if chamfer is not None:
        nc = np.asarray(chamfer["normal_2d"], dtype=float)
        dc = float(chamfer["offset"])
        # Tangency point of cylinder to chamfer
        p_tc = c2d + R * nc
        # Intersection of chamfer plane with adjacent plane
        Mc = np.vstack([nc, n2])
        if abs(float(np.linalg.det(Mc))) < 0.15:
            return solid, False
        p_adj = np.linalg.solve(Mc, np.array([dc, d2]))
        p_arc_end = p_tc
    else:
        # Pure circular fillet tangent to both primary and adjacent planes
        p_adj = c2d + R * n2
        p_arc_end = p_adj

    # Midpoint on the convex circular arc between p_t1 and p_arc_end
    v_a = _unit(p_t1 - c2d)
    v_b = _unit(p_arc_end - c2d)
    v_m = _unit(v_a + v_b)
    if np.linalg.norm(v_m) < 0.1:
        return solid, False
    p_mid = c2d + R * v_m

    # Outward-offset corner points so the cutting tool cleanly clears the outside
    pad = max(1.0, 0.25 * R)
    p_out_corner = p_corner + pad * n1 + pad * n2
    p_out_1 = p_t1 + pad * n1
    p_out_2 = p_adj + pad * n2

    # Build 2D cutting tool profile in the plane perpendicular to u
    u_lo, u_hi = fillet["mesh_u_span"]
    u_start = u_lo - float(extend)
    length = (u_hi - u_lo) + 2.0 * float(extend)
    plane = cq.Plane(
        origin=cq.Vector(*(u_start * u)),
        xDir=cq.Vector(*e1),
        normal=cq.Vector(*u),
    )
    wp = (cq.Workplane(plane)
          .moveTo(float(p_out_corner[0]), float(p_out_corner[1]))
          .lineTo(float(p_out_2[0]), float(p_out_2[1]))
          .lineTo(float(p_adj[0]), float(p_adj[1])))
    if chamfer is not None:
        wp = wp.lineTo(float(p_arc_end[0]), float(p_arc_end[1]))
    wp = (wp.threePointArc((float(p_mid[0]), float(p_mid[1])),
                           (float(p_t1[0]), float(p_t1[1])))
          .lineTo(float(p_out_1[0]), float(p_out_1[1]))
          .close())
    tool = wp.extrude(length).val()

    # Apply simple analytic planar ramp clips at tapered ends (if any)
    inset_depth = float(np.dot(p_corner - p_adj, n1))
    wall_n3 = _unit(primary["normal"])
    if inset_depth > 0.2:
        for key, keep_u_sign in (("runout_lo", +1.0), ("runout_hi", -1.0)):
            ro = fillet.get(key)
            if not ro or not ro.get("tapered"):
                continue
            u_zero = float(ro["u_zero"])
            u_full = float(ro["u_full"])
            du_ramp = abs(u_full - u_zero)
            if du_ramp < 0.3:
                continue
            # Line in (u, inward_from_wall) from (u_zero, 0) to (u_full, inset_depth)
            # Keep side: keep_u_sign * (u - u_zero) * inset_depth - inward * du_ramp >= 0
            # Since inward = wall_d - p . wall_n3, -inward = p . wall_n3 - wall_d,
            # so normal_keep = keep_u_sign * inset_depth * u + du_ramp * wall_n3
            n_keep = _unit(keep_u_sign * inset_depth * u + du_ramp * wall_n3)
            draft_ratio = float(ro.get("draft_ratio", 0.0))
            if abs(draft_ratio) > 0.02:
                adj_n3 = _unit(adj["normal"])
                n_keep = _unit(n_keep + draft_ratio * float(np.dot(n_keep, u)) * adj_n3)
            # Point on the ramp plane: at u = u_zero on the primary wall
            p_on_wall = p_corner[0] * e1 + p_corner[1] * e2 + u_zero * u
            tool = tool.cut(_halfspace_box(
                p_on_wall, n_keep, size=max(250.0, 4.0 * solid.BoundingBox().DiagonalLength)))
            sols = tool.Solids() if isinstance(tool, cq.Compound) else [tool]
            if not sols:
                return solid, False
            tool = max(sols, key=lambda s: s.Volume())

    cand = solid.cut(tool)
    sols = cand.Solids() if isinstance(cand, cq.Compound) else [cand]
    if len(sols) == 1 and sols[0].isValid() and check_manifold(sols[0]) == 0:
        return sols[0], True
    if len(sols) > 1:
        best = max(sols, key=lambda s: s.Volume())
        if best.isValid() and check_manifold(best) == 0:
            return best, True
    return solid, False


# ---------------------------------------------------------------------------
# General toroidal fillet band detector (orientation-agnostic, any face)
# ---------------------------------------------------------------------------

def _angular_span_deg(angles_rad):
    """Compute the minimal contiguous angular span (start_deg, end_deg, span_deg, full_circle)
    for an array of azimuthal angles in [-pi, pi]."""
    ang = np.sort(np.mod(np.asarray(angles_rad, dtype=float), 2.0 * math.pi))
    if len(ang) < 3:
        return 0.0, 0.0, 0.0, False
    gaps = np.diff(ang)
    wrap_gap = (2.0 * math.pi - ang[-1]) + ang[0]
    all_gaps = np.append(gaps, wrap_gap)
    max_gap_idx = int(np.argmax(all_gaps))
    max_gap = float(all_gaps[max_gap_idx])
    if max_gap <= math.radians(22.0):
        return 0.0, 360.0, 360.0, True
    # Span starts right after the largest gap and ends right before it
    start_rad = float(ang[(max_gap_idx + 1) % len(ang)])
    end_rad = float(ang[max_gap_idx])
    span_rad = 2.0 * math.pi - max_gap
    return (math.degrees(start_rad),
            math.degrees(start_rad + span_rad),
            math.degrees(span_rad),
            False)


def detect_toroidal_fillets(mesh, planes=None, min_arc_deg=25.0,
                            min_major_span_deg=30.0, min_radius=0.3):
    """Detect long constant-radius toroidal fillet bands tangent to a planar face.

    Orientation-agnostic: works on top, bottom, side, or arbitrarily rotated
    planar faces. Finds smooth connected components of non-planar faces whose
    projected normals converge to a revolution axis perpendicular to a major
    planar face, then fits a 2D circle (R_maj, w_c, r_min) in the meridional
    half-plane (rho, w) and verifies tangency to the planar face.

    Returns a list of detected toroidal fillet dicts, sorted by arc length
    descending.
    """
    if planes is None:
        planes = detect_major_planes(mesh)
    if not planes:
        return []

    V = np.asarray(mesh.vertices, dtype=float)
    F = np.asarray(mesh.faces, dtype=int)
    N = np.asarray(mesh.face_normals, dtype=float)
    C = np.asarray(mesh.triangles_center, dtype=float)
    A = np.asarray(mesh.area_faces, dtype=float)
    adj_pairs = np.asarray(mesh.face_adjacency, dtype=int)
    adj_angles = np.asarray(mesh.face_adjacency_angles, dtype=float)

    # Candidate revolution axes: unique major plane normals (undirected)
    cand_axes = _dedup_directions([pl["normal"] for pl in planes[:20]], angle_tol_deg=4.0)
    if not cand_axes:
        return []

    # Build smooth adjacency list once (dihedral < 38 deg)
    smooth_mask = adj_angles < math.radians(38.0)
    smooth_adj = [[] for _ in range(len(F))]
    for f0, f1 in adj_pairs[smooth_mask]:
        smooth_adj[int(f0)].append(int(f1))
        smooth_adj[int(f1)].append(int(f0))

    detected = []
    for axis in cand_axes:
        # Planes perpendicular to axis (candidate tangent host planes)
        perp_planes = [pl for pl in planes if abs(float(np.dot(pl["normal"], axis))) >= 0.985]
        if not perp_planes:
            continue

        e1, e2 = _orthonormal_basis(axis)
        ndot = np.abs(N @ axis)
        # Torus faces have normals tilted between the plane normal (1) and wall normal (0).
        # Exclude faces whose projected normal in (e1, e2) aligns with a major side wall
        # perpendicular to axis: those belong to straight cylindrical fillets running along
        # the wall, which would otherwise merge smoothly with an adjacent toroidal band.
        cand_face_mask = (ndot > 0.04) & (ndot < 0.992) & (A > 1e-6)
        wall_planes = [pl for pl in planes
                       if abs(float(np.dot(pl["normal"], axis))) < 0.05
                       and pl["area"] >= max(20.0, 0.01 * float(A.sum()))]
        if wall_planes:
            n_p1 = N @ e1
            n_p2 = N @ e2
            n_pl = np.maximum(np.hypot(n_p1, n_p2), 1e-12)
            u_p1 = n_p1 / n_pl
            u_p2 = n_p2 / n_pl
            cos_wall = math.cos(math.radians(2.5))
            for wp in wall_planes:
                wn = wp["normal"]
                w1 = float(np.dot(wn, e1))
                w2 = float(np.dot(wn, e2))
                wl = math.hypot(w1, w2)
                if wl < 0.9:
                    continue
                w1 /= wl; w2 /= wl
                aligned = (u_p1 * w1 + u_p2 * w2) >= cos_wall
                cand_face_mask &= ~aligned
        cand_faces = np.where(cand_face_mask)[0]
        if len(cand_faces) < 10:
            continue

        # Connected components of candidate faces using smooth adjacency
        visited = np.zeros(len(F), dtype=bool)
        comps = []
        for seed in cand_faces:
            if visited[seed]:
                continue
            stack = [int(seed)]
            visited[seed] = True
            comp = []
            while stack:
                cur = stack.pop()
                comp.append(cur)
                for nb in smooth_adj[cur]:
                    if not visited[nb] and cand_face_mask[nb]:
                        visited[nb] = True
                        stack.append(nb)
            if len(comp) >= 10:
                comps.append(np.array(comp, dtype=int))

        for comp in comps:
            # Project face centroids and normals into (e1, e2)
            c_sub = C[comp]
            n_sub = N[comp]
            a_sub = A[comp]
            p1 = c_sub @ e1
            p2 = c_sub @ e2
            n1 = n_sub @ e1
            n2 = n_sub @ e2
            n_perp_len = np.hypot(n1, n2)
            good = n_perp_len > 0.08
            if np.count_nonzero(good) < 8:
                continue
            p1g, p2g = p1[good], p2[good]
            n1g = n1[good] / n_perp_len[good]
            n2g = n2[good] / n_perp_len[good]
            wg = np.sqrt(a_sub[good])

            # Check azimuthal diversity of projected normals (a cylinder has only 1 normal dir
            # in (e1, e2) or parallel normals; a curved torus spans >= min_major_span_deg)
            n_angs = np.arctan2(n2g, n1g)
            _, _, n_span_deg, _ = _angular_span_deg(n_angs)
            if n_span_deg < min_major_span_deg * 0.75:
                continue

            # Solve for 2D intersection point (c1, c2) of normal lines:
            #   (p1 - c1) * n2 - (p2 - c2) * n1 = 0  =>  -n2 * c1 + n1 * c2 = p2*n1 - p1*n2
            A_ax = np.column_stack([-n2g * wg, n1g * wg])
            rhs_ax = (p2g * n1g - p1g * n2g) * wg
            sol, _, rank, _ = np.linalg.lstsq(A_ax, rhs_ax, rcond=None)
            if rank < 2 or not np.all(np.isfinite(sol)):
                continue
            c1, c2 = float(sol[0]), float(sol[1])

            # Check normal-line convergence residual
            perp_err = np.abs((p1g - c1) * n2g - (p2g - c2) * n1g)
            rms_ax = float(np.sqrt(np.mean(perp_err ** 2)))
            v_ids = np.unique(F[comp].ravel())
            pts = V[v_ids]
            v1 = pts @ e1
            v2 = pts @ e2
            rho = np.hypot(v1 - c1, v2 - c2)
            w = pts @ axis
            mean_rho = float(rho.mean())
            if mean_rho < 0.5 or rms_ax > max(0.20, 0.04 * mean_rho):
                continue

            # Azimuthal span of vertices around (c1, c2)
            thetas = np.arctan2(v2 - c2, v1 - c1)
            th_start, th_end, major_span_deg, full_circle = _angular_span_deg(thetas)
            if major_span_deg < min_major_span_deg:
                continue

            # Fit 2D circle (R_maj, w_c, r_min, resid) in meridional (rho, w) plane
            fit = _fit_circle_2d(rho, w)
            if fit is None:
                continue
            r_maj, w_c, r_min, resid = fit
            if r_min < min_radius or r_maj < 0.4 * r_min:
                continue
            if resid > max(0.05, 0.025 * r_min):
                continue

            # Meridional angular span (minor span)
            phi = np.degrees(np.unwrap(np.arctan2(w - w_c, rho - r_maj)))
            minor_span_deg = float(phi.max() - phi.min())
            if minor_span_deg < min_arc_deg:
                continue

            # Arc length along major circle must be genuinely long relative to r_min
            arc_len = float(r_maj * math.radians(major_span_deg))
            if arc_len < 1.5 * r_min:
                continue

            # Determine convexity & radial side from face normals vs meridional vectors
            c_rho = np.hypot(p1 - c1, p2 - c2)
            c_w = c_sub @ axis
            # Radial unit vector in (e1, e2)
            ur1 = (p1 - c1) / np.maximum(c_rho, 1e-9)
            ur2 = (p2 - c2) / np.maximum(c_rho, 1e-9)
            n_rho = n1 * ur1 + n2 * ur2
            n_w = n_sub @ axis
            # Vector from tube circle center (r_maj, w_c) to face centroid (c_rho, c_w)
            dr = c_rho - r_maj
            dw = c_w - w_c
            d_tube = np.hypot(dr, dw)
            dot_conv = (n_rho * dr + n_w * dw) / np.maximum(d_tube, 1e-9)
            mean_dot = float(np.mean(dot_conv))
            if abs(mean_dot) < 0.85:
                continue
            convexity = "convex" if mean_dot > 0.0 else "concave"
            radial_side = "outer" if float(np.mean(dr)) >= 0.0 else "inner"
            sgn_out = 1.0 if convexity == "convex" else -1.0

            center_3d = c1 * e1 + c2 * e2 + w_c * axis

            # Verify tangency to at least one planar face perpendicular to axis
            best_pl = None
            best_pl_err = float("inf")
            for pl in perp_planes:
                pn = pl["normal"]
                c_dot_n = float(np.dot(center_3d, pn))
                expected = float(pl["offset"]) - sgn_out * r_min
                err = abs(c_dot_n - expected)
                if err > max(0.14, 0.045 * r_min):
                    continue
                # Verify vertices of the band actually approach this plane
                v_dist = np.abs(pts @ pn - float(pl["offset"]))
                if float(v_dist.min()) > max(0.5, 0.22 * r_min):
                    continue
                if err < best_pl_err:
                    best_pl_err = err
                    best_pl = {
                        "normal": pn.copy(),
                        "offset": float(pl["offset"]),
                        "area": float(pl["area"]),
                    }
            if best_pl is None:
                continue

            detected.append({
                "type": "torus",
                "axis": axis.copy(),
                "e1": e1.copy(),
                "e2": e2.copy(),
                "center_3d": center_3d.copy(),
                "major_radius": float(r_maj),
                "minor_radius": float(r_min),
                "convexity": convexity,
                "radial_side": radial_side,
                "major_span_deg": float(major_span_deg),
                "minor_span_deg": float(minor_span_deg),
                "full_circle": bool(full_circle),
                "theta_start_deg": float(th_start),
                "theta_end_deg": float(th_end),
                "arc_length": arc_len,
                "residual": float(resid),
                "axis_rms": float(rms_ax),
                "tangent_plane": best_pl,
            })

    # Deduplicate same torus across candidate axes
    detected.sort(key=lambda t: -t["arc_length"])
    deduped = []
    for t in detected:
        dup = False
        for prev in deduped:
            if (abs(float(np.dot(t["axis"], prev["axis"]))) > 0.96
                    and float(np.linalg.norm(t["center_3d"] - prev["center_3d"])) <= max(0.3, 0.1 * prev["minor_radius"])
                    and abs(t["major_radius"] - prev["major_radius"]) <= max(0.25, 0.08 * prev["major_radius"])
                    and abs(t["minor_radius"] - prev["minor_radius"]) <= max(0.2, 0.1 * prev["minor_radius"])):
                dup = True
                break
        if not dup:
            deduped.append(t)
    return deduped


def cut_toroidal_fillet(solid, torus, extend_deg=2.0):
    """Subtract a detected convex toroidal fillet band from a CadQuery Solid
    using pure analytic geometry (revolved circular arc -> exact OCCT TORUS).

    Orientation-agnostic: works on any face (top, bottom, side, arbitrarily rotated).
    """
    import cadquery as cq
    from reconstruct import check_manifold

    if torus.get("convexity") != "convex":
        return solid, False
    tp = torus.get("tangent_plane")
    if tp is None:
        return solid, False

    pn = _unit(tp["normal"])
    # Orient revolution axis a to align with tangent plane outward normal pn
    a = pn.copy()
    e1 = _unit(torus["e1"])
    e2 = _unit(torus["e2"])
    # Ensure right-handed (e1, e2, a)
    if float(np.dot(np.cross(e1, e2), a)) < 0.0:
        e2 = -e2

    c3 = np.asarray(torus["center_3d"], dtype=float)
    r_maj = float(torus["major_radius"])
    r_min = float(torus["minor_radius"])
    r_sgn = 1.0 if torus.get("radial_side", "outer") == "outer" else -1.0

    # In the meridional half-plane (x_local = radial rho from axis, y_local = axial along a
    # relative to c3):
    #   tube circle center = (r_maj, 0)
    #   tangent point on host plane (y = +r_min) = (r_maj, +r_min)
    #   tangent point on coaxial cylindrical wall (rho = r_maj + r_sgn*r_min) = (r_maj + r_sgn*r_min, 0)
    #   corner of sharp edge before filleting = (r_maj + r_sgn*r_min, +r_min)
    pad = max(1.0, 0.3 * r_min)
    p_t_plane = (r_maj, r_min)
    p_t_wall = (r_maj + r_sgn * r_min, 0.0)
    # Midpoint of 90-deg convex circular arc
    ang_mid = math.radians(45.0)
    p_mid = (r_maj + r_sgn * r_min * math.cos(ang_mid), r_min * math.sin(ang_mid))

    # Outward-offset corner clearing both the host plane and the cylindrical wall
    rho_out = r_maj + r_sgn * (r_min + pad)
    if rho_out < 0.05:
        rho_out = 0.05
    p_out_wall = (rho_out, 0.0)
    p_out_corner = (rho_out, r_min + pad)
    p_out_plane = (r_maj, r_min + pad)

    # Choose starting azimuthal direction in (e1, e2)
    if torus.get("full_circle"):
        th0 = 0.0
        sweep_deg = 360.0
    else:
        th0 = math.radians(float(torus["theta_start_deg"]) - float(extend_deg))
        sweep_deg = min(360.0, float(torus["major_span_deg"]) + 2.0 * float(extend_deg))
    r_dir = _unit(math.cos(th0) * e1 + math.sin(th0) * e2)
    # Workplane normal = r_dir x a (so local X = r_dir, local Y = a, and revolving
    # around local Y axis (0,0)-(0,1) sweeps in the +theta direction around a!)
    wp_normal = _unit(np.cross(r_dir, a))
    # Verify right-handed: r_dir x a = wp_normal -> X=r_dir, Y=wp_normal x r_dir = -a!
    # So use wp_normal = a x r_dir -> X=r_dir, Y = wp_normal x X = (a x r_dir) x r_dir = -a...
    # Let's check directly: in cq.Plane(origin, xDir, normal), yDir = normal x xDir.
    # We want xDir = r_dir and yDir = a => normal = xDir x yDir = r_dir x a!
    # Wait: (r_dir x a) x r_dir = +a! YES!
    plane = cq.Plane(
        origin=cq.Vector(*c3),
        xDir=cq.Vector(*r_dir),
        normal=cq.Vector(*wp_normal),
    )
    wp = (cq.Workplane(plane)
          .moveTo(float(p_out_corner[0]), float(p_out_corner[1]))
          .lineTo(float(p_out_plane[0]), float(p_out_plane[1]))
          .lineTo(float(p_t_plane[0]), float(p_t_plane[1]))
          .threePointArc((float(p_mid[0]), float(p_mid[1])),
                         (float(p_t_wall[0]), float(p_t_wall[1])))
          .lineTo(float(p_out_wall[0]), float(p_out_wall[1]))
          .close())
    # Revolve around local Y axis (which is the 3D torus axis a through c3).
    # Negative angle in OCCT/CQ revolves from +X toward -normal = +theta around +Y!
    tool = wp.revolve(sweep_deg, (0.0, 0.0, 0.0), (0.0, 1.0, 0.0)).val()

    cand = solid.cut(tool)
    sols = cand.Solids() if isinstance(cand, cq.Compound) else [cand]
    if len(sols) == 1 and sols[0].isValid() and check_manifold(sols[0]) == 0:
        return sols[0], True
    if len(sols) > 1:
        best = max(sols, key=lambda s: s.Volume())
        if best.isValid() and check_manifold(best) == 0:
            return best, True
    return solid, False
