"""Pure-analytic recovery for multi-axis orthogonal tubular joints with gussets.

Reconstructs watertight, 0-BSpline B-Rep solids (PLANE / CYLINDER / TORUS /
SPHERE) for hollow multi-axis tubular corner/elbow/T joints that have >= 2
orthogonal coaxial tube arms meeting at a common hub, optionally with:
  - symmetric orthogonal planar gusset webs with concave circular-arc outer
    profiles and tangent end transitions,
  - full-round edge fillets on gusset outer profiles and interior stadium slots,
  - concave gusset-to-tube cylindrical fillets and corner sphere fillets,
  - diagonal / non-axial cylindrical through-holes,
  - blind or through coaxial arm bores.

All geometric parameters are measured directly from the input triangle mesh and
its detected analytic primitive patches (hinge cylinders, primitives spheres
and tori).
"""

import numpy as np
from contour_cleanup import dedupe_rejection_logs


def _make_full_sphere(radius, center):
    import cadquery as cq
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeSphere
    from OCP.gp import gp_Pnt

    p = gp_Pnt(float(center[0]), float(center[1]), float(center[2]))
    return cq.Solid(BRepPrimAPI_MakeSphere(p, float(radius)).Solid())


def _count_non_analytic_faces(solid):
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopoDS import TopoDS
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.GeomAbs import (
        GeomAbs_Plane,
        GeomAbs_Cylinder,
        GeomAbs_Cone,
        GeomAbs_Sphere,
        GeomAbs_Torus,
    )

    analytic = {
        GeomAbs_Plane,
        GeomAbs_Cylinder,
        GeomAbs_Cone,
        GeomAbs_Sphere,
        GeomAbs_Torus,
    }
    bad = 0
    exp = TopExp_Explorer(solid.wrapped, TopAbs_FACE)
    while exp.More():
        st = BRepAdaptor_Surface(TopoDS.Face_s(exp.Current())).GetType()
        if st not in analytic:
            bad += 1
        exp.Next()
    return bad


def _fit_circle_2d(pts):
    """Algebraic least-squares circle fit -> (cx, cy, R, max_resid)."""
    pts = np.asarray(pts, dtype=float)
    if len(pts) < 3:
        return None
    A = np.column_stack([2.0 * pts[:, 0], 2.0 * pts[:, 1], np.ones(len(pts))])
    b = pts[:, 0] ** 2 + pts[:, 1] ** 2
    try:
        sol, *_ = np.linalg.lstsq(A, b, rcond=None)
    except np.linalg.LinAlgError:
        return None
    cx, cy = float(sol[0]), float(sol[1])
    r2 = float(sol[2]) + cx * cx + cy * cy
    if r2 <= 0.0:
        return None
    R = float(np.sqrt(r2))
    res = np.abs(np.hypot(pts[:, 0] - cx, pts[:, 1] - cy) - R)
    return cx, cy, R, float(res.max())


def _detect_tube_arms(cyls, body):
    """Detect >= 2 orthogonal coaxial hollow tube arms meeting at a hub O.

    Returns (origin_world, arms, has_hub_sphere) or None.
    Each arm dict has: axis, sign, r_out, r_in, length, bore_start, bore_end.
    """
    if not cyls:
        return None

    # Group axis-aligned cylinders by principal axis
    by_axis = {0: [], 1: [], 2: []}
    for c in cyls:
        if c.get("type") not in (None, "cylinder"):
            continue
        ax = np.asarray(c.get("axis", [0, 0, 0]), dtype=float)
        n = float(np.linalg.norm(ax))
        if n < 1e-9:
            continue
        ax = ax / n
        i = int(np.argmax(np.abs(ax)))
        if abs(ax[i]) > 0.995:
            by_axis[i].append(c)

    # Find dominant bore cylinder on each principal axis
    bores = {}
    for ax in (0, 1, 2):
        cands = [
            c for c in by_axis[ax]
            if (c.get("full_circle") or float(c.get("angle_span_deg", 0.0)) >= 300.0)
            and int(c.get("n_faces", 0)) >= 40
            and float(c.get("radius", 0.0)) > 1.0
        ]
        if cands:
            bores[ax] = max(cands, key=lambda c: (int(c.get("n_faces", 0)), float(c["radius"])))

    if len(bores) < 2:
        return None

    # Solve common hub intersection point O from the bore axes
    coord_vals = {0: [], 1: [], 2: []}
    for ax, c in bores.items():
        pt = np.asarray(c["point"], dtype=float)
        for d in (0, 1, 2):
            if d != ax:
                coord_vals[d].append(float(pt[d]))

    O = np.zeros(3, dtype=float)
    for d in (0, 1, 2):
        if not coord_vals[d]:
            # Only 2 orthogonal axes: use median of mesh along the 3rd axis?
            # Actually for 2 axes (say X, Y), Z is constrained by both X and Y,
            # X is constrained by Y, Y is constrained by X -> all 3 coords are constrained!
            return None
        O[d] = float(np.mean(coord_vals[d]))

    # Check coaxial intersection residual
    r_in_ref = float(np.median([float(c["radius"]) for c in bores.values()]))
    max_tol = max(1.0, 0.05 * r_in_ref)
    for ax, c in bores.items():
        pt = np.asarray(c["point"], dtype=float)
        for d in (0, 1, 2):
            if d != ax and abs(pt[d] - O[d]) > max_tol:
                return None

    # World-space mesh vertices
    v_world = body["v"] + body["origin"]

    # Determine R_out, direction sign(s), length, and bore start/end per arm
    arms = []
    for ax, bore in bores.items():
        r_in = float(bore["radius"])
        other = [d for d in (0, 1, 2) if d != ax]

        # Look for coaxial outer cylinder patch on same axis
        outer_cands = []
        for c in by_axis[ax]:
            rc = float(c.get("radius", 0.0))
            if rc <= r_in + 0.2 or rc > 3.0 * r_in:
                continue
            pt = np.asarray(c["point"], dtype=float)
            if max(abs(pt[other[0]] - O[other[0]]), abs(pt[other[1]] - O[other[1]])) <= max_tol:
                outer_cands.append(c)

        if outer_cands:
            r_out = float(max(outer_cands, key=lambda c: int(c.get("n_faces", 0)))["radius"])
        else:
            # Fallback: estimate R_out from vertices near the far tip of the arm (past any gussets)
            rr = np.hypot(v_world[:, other[0]] - O[other[0]], v_world[:, other[1]] - O[other[1]])
            t_coord = v_world[:, ax] - O[ax]
            bore_m = np.abs(rr - r_in) < max(0.25, 0.01 * r_in)
            if int(np.count_nonzero(bore_m)) < 20:
                return None
            max_abs_t = float(np.max(np.abs(t_coord[bore_m])))
            far = np.abs(t_coord) > 0.85 * max_abs_t
            cand_r = rr[far & (rr > r_in + 0.2) & (rr < 2.0 * r_in)]
            if len(cand_r) < 20:
                far = np.abs(t_coord) > 2.0 * r_in
                cand_r = rr[far & (rr > r_in + 0.2) & (rr < 2.0 * r_in)]
            if len(cand_r) < 20:
                return None
            # Round to 0.05 mm and take modal radius
            bins = np.round(cand_r * 20.0) / 20.0
            uniq, cnts = np.unique(bins, return_counts=True)
            r_mode = float(uniq[int(np.argmax(cnts))])
            r_out = float(np.median(cand_r[np.abs(cand_r - r_mode) < 0.2]))

        rr = np.hypot(v_world[:, other[0]] - O[other[0]], v_world[:, other[1]] - O[other[1]])
        t_coord = v_world[:, ax] - O[ax]
        bore_mask = np.abs(rr - r_in) < max(0.25, 0.01 * r_in)
        outer_mask = np.abs(rr - r_out) < max(0.25, 0.01 * r_out)

        for sign in (-1, 1):
            st = sign * t_coord
            b_pts = st[bore_mask & (st > 0.5 * r_in)]
            o_pts = st[outer_mask & (st > 0.5 * r_out)]
            if len(b_pts) >= 20 and len(o_pts) >= 20 and float(o_pts.max()) > 1.8 * r_out:
                arms.append({
                    "axis": ax,
                    "sign": sign,
                    "r_out": r_out,
                    "r_in": r_in,
                    "length": float(o_pts.max()),
                    "bore_start": float(b_pts.min()),
                    "bore_end": float(b_pts.max()),
                })

    if len({a["axis"] for a in arms}) < 2:
        return None

    # Snap near-zero hub coordinates and unify nearly-equal arm radii/extents
    # (within 0.05 mm) so OCCT boolean intersections of coaxial/orthogonal tubes
    # and the hub sphere do not produce 1e-6 mm tangency sliver faces.
    O = np.where(np.abs(O) < 1e-4, 0.0, np.round(O, 4))
    for key in ("r_out", "r_in", "length", "bore_start", "bore_end"):
        vals = [a[key] for a in arms]
        if max(vals) - min(vals) < 0.05:
            uni = round(float(np.median(vals)), 4)
            for a in arms:
                a[key] = uni
        else:
            for a in arms:
                a[key] = round(float(a[key]), 4)

    return O, arms


def _detect_gusset_for_pair(arm1, arm2, O, body, N, areas, tri_centers_world, tori):
    """Detect a symmetric planar gusset web between two orthogonal arms."""
    import section_slabs

    a1, s1 = arm1["axis"], arm1["sign"]
    a2, s2 = arm2["axis"], arm2["sign"]
    w = 3 - a1 - a2
    r_out = 0.5 * (arm1["r_out"] + arm2["r_out"])

    # Check dominant opposing planar faces normal to w inside the gusset quadrant
    u_c = s1 * (tri_centers_world[:, a1] - O[a1])
    v_c = s2 * (tri_centers_world[:, a2] - O[a2])
    w_c = tri_centers_world[:, w] - O[w]
    in_quad = (u_c > r_out + 1.0) & (v_c > r_out + 1.0)
    flat = in_quad & (np.abs(N[:, w]) > 0.998)
    pos = flat & (w_c > 0.5)
    neg = flat & (w_c < -0.5)

    min_area = 0.5 * r_out * r_out
    if float(areas[pos].sum()) < min_area or float(areas[neg].sum()) < min_area:
        return None

    def _weighted_median(vals, wts):
        order = np.argsort(vals)
        vals = vals[order]
        wts = wts[order]
        cdf = np.cumsum(wts)
        return float(vals[np.searchsorted(cdf, 0.5 * cdf[-1])])

    h_pos = _weighted_median(w_c[pos], areas[pos])
    h_neg = _weighted_median(-w_c[neg], areas[neg])
    if abs(h_pos - h_neg) > max(0.5, 0.05 * r_out):
        return None
    H = 0.5 * (h_pos + h_neg)
    if not (0.1 * r_out < H < 0.95 * r_out):
        return None

    # Slice mesh at midplane w = O[w]
    dims = [d for d in range(3) if d != w]
    loops = section_slabs._slice_sections(body, w, float(O[w] - body["origin"][w]))
    if not loops:
        return None

    # Map 2D slice loops to canonical (u, v) coordinates
    idx1 = dims.index(a1)
    idx2 = dims.index(a2)
    uv_loops = []
    for lp in loops:
        p_world_2d = np.asarray(lp, dtype=float) + body["origin"][dims]
        u = s1 * (p_world_2d[:, idx1] - O[a1])
        v = s2 * (p_world_2d[:, idx2] - O[a2])
        uv = np.column_stack([u, v])
        area = abs(section_slabs._poly_area_2d(uv))
        uv_loops.append((area, uv))
    uv_loops.sort(key=lambda x: -x[0])

    # Combine all loops in the gusset quadrant (a diagonal through-hole can split the outer loop)
    all_q = []
    for _, lp_uv in uv_loops:
        q = lp_uv[(lp_uv[:, 0] > r_out + 0.5) & (lp_uv[:, 1] > r_out + 0.5)]
        if len(q):
            all_q.append(q)
    if not all_q:
        return None
    raw_q = np.vstack(all_q)
    if len(raw_q) < 8:
        return None

    # Keep only the outermost envelope points (discard interior slots / diagonal
    # through-hole walls that lie strictly inside the outer gusset curve).
    diff = raw_q[:, 0] - raw_q[:, 1]
    summ = raw_q[:, 0] + raw_q[:, 1]
    win = max(6.0, 0.25 * r_out)
    margin = max(4.5, 0.16 * r_out)
    keep = np.ones(len(raw_q), dtype=bool)
    for k_i in range(len(raw_q)):
        near = np.abs(diff - diff[k_i]) <= win
        if float(summ[near].max()) > float(summ[k_i]) + margin:
            keep[k_i] = False
    curve = raw_q[keep]
    # Deduplicate close points
    if len(curve) >= 8:
        _, uidx = np.unique(np.round(curve, 3), axis=0, return_index=True)
        curve = curve[uidx]
    if len(curve) < 8:
        return None
    order = np.argsort(-(curve[:, 0] - curve[:, 1]))
    curve = curve[order]

    # Fit main circular arc to middle 60% of curve
    n_pts = len(curve)
    i0 = max(2, int(0.2 * n_pts))
    i1 = min(n_pts - 2, int(0.8 * n_pts))
    fit_mid = _fit_circle_2d(curve[i0:i1])
    if fit_mid is None:
        return None
    cx, cy, r_big, mid_res = fit_mid
    if mid_res > max(0.5, 0.01 * r_out) or r_big > 20.0 * body["diag"]:
        return None

    # Check for tangent end-transition arcs
    res_all = np.abs(np.hypot(curve[:, 0] - cx, curve[:, 1] - cy) - r_big)
    r_end = None
    if float(res_all.max()) > 0.1:
        end_pts = curve[res_all > 0.05]
        # Take the arm1-side end points (u > v)
        left = end_pts[end_pts[:, 0] > end_pts[:, 1]]
        right = end_pts[end_pts[:, 1] > end_pts[:, 0]]
        r_ends = []
        for seg in (left, right):
            if len(seg) >= 4:
                f_end = _fit_circle_2d(seg)
                if f_end is not None and f_end[3] < 0.2 and 0.2 * r_out < f_end[2] < 0.5 * r_big:
                    r_ends.append(f_end[2])
        if r_ends:
            r_end = float(np.mean(r_ends))

    # Check if outer edge is full-rounded (compare midplane vs w = H - 0.1)
    full_round = False
    near_loops = section_slabs._slice_sections(body, w, float(O[w] + H - 0.15 - body["origin"][w]))
    if near_loops:
        near_uv = []
        for lp in near_loops:
            pw = np.asarray(lp, dtype=float) + body["origin"][dims]
            uv = np.column_stack([s1 * (pw[:, idx1] - O[a1]), s2 * (pw[:, idx2] - O[a2])])
            near_uv.append((abs(section_slabs._poly_area_2d(uv)), uv))
        near_uv.sort(key=lambda x: -x[0])
        nc = near_uv[0][1]
        nc_q = nc[(nc[:, 0] > r_out + 1.0) & (nc[:, 1] > r_out + 1.0)]
        if len(nc_q) >= 4:
            # Along the 45 deg diagonal (|u - v| small), measure radial shift
            diag_mid = curve[np.abs(curve[:, 0] - curve[:, 1]) < 0.2 * r_out]
            diag_near = nc_q[np.abs(nc_q[:, 0] - nc_q[:, 1]) < 0.2 * r_out]
            if len(diag_mid) and len(diag_near):
                d_mid = float(np.median(diag_mid[:, 0] + diag_mid[:, 1]) / np.sqrt(2.0))
                d_near = float(np.median(diag_near[:, 0] + diag_near[:, 1]) / np.sqrt(2.0))
                shift = d_mid - d_near
                if 0.65 * H <= shift <= 1.35 * H:
                    full_round = True

    # Detect interior stadium slots / holes in this gusset
    slots = []
    # 1. Check detected tori aligned with normal axis w with minor_radius ≈ H
    matched_tori = []
    for t in (tori or []):
        tax = np.asarray(t.get("axis", [0, 0, 0]), dtype=float)
        if abs(tax[w]) > 0.995 and abs(float(t.get("minor_radius", 0.0)) - H) < 0.5:
            tc = np.asarray(t["center"], dtype=float)
            tu = s1 * (tc[a1] - O[a1])
            tv = s2 * (tc[a2] - O[a2])
            if tu > r_out and tv > r_out and abs(tc[w] - O[w]) < 1.0:
                matched_tori.append((tu, tv, float(t["major_radius"]), float(t["minor_radius"])))

    if len(matched_tori) == 2:
        t1, t2 = matched_tori
        r_slot = 0.5 * ((t1[2] - t1[3]) + (t2[2] - t2[3]))
        if r_slot > 1.0:
            slots.append({
                "kind": "stadium",
                "c1": (t1[0], t1[1]),
                "c2": (t2[0], t2[1]),
                "r_slot": r_slot,
                "rounded": True,
            })

    # 2. If no torus-backed slot found, check interior loops of midplane slice
    if not slots and len(uv_loops) > 1:
        for area_i, lp_uv in uv_loops[1:]:
            if area_i < 10.0:
                continue
            if np.all(lp_uv[:, 0] > r_out) and np.all(lp_uv[:, 1] > r_out):
                f_hole = _fit_circle_2d(lp_uv)
                if f_hole is not None and f_hole[3] < max(0.3, 0.02 * f_hole[2]):
                    slots.append({
                        "kind": "circle",
                        "center": (f_hole[0], f_hole[1]),
                        "radius": f_hole[2],
                        "rounded": False,
                    })

    return {
        "a1": a1,
        "s1": s1,
        "a2": a2,
        "s2": s2,
        "w": w,
        "H": H,
        "r_out": r_out,
        "c_big": (cx, cy),
        "r_big": r_big,
        "r_end": r_end,
        "full_round": full_round,
        "slots": slots,
    }


def _make_gusset_solid(gus, O, thickness_half=None, inset=0.0):
    """Build pure-analytic extruded gusset solid in world coordinates."""
    import cadquery as cq

    a1, s1 = gus["a1"], gus["s1"]
    a2, s2 = gus["a2"], gus["s2"]
    w = gus["w"]
    H = gus["H"] if thickness_half is None else float(thickness_half)
    r_out = gus["r_out"]
    cx, cy = gus["c_big"]
    r_big = gus["r_big"] + inset
    r_end = (gus["r_end"] + inset) if gus["r_end"] is not None else None

    # Symmetrize if nearly symmetric (within 0.5 mm)
    if abs(cx - cy) < 0.5:
        c = 0.5 * (cx + cy)
        cx = cy = c

    # Construct CQ Plane with xDir = s1*e_{a1}, yDir = s2*e_{a2}, normal = cross(xDir, yDir)
    xdir = np.zeros(3); xdir[a1] = s1
    ydir = np.zeros(3); ydir[a2] = s2
    ndir = np.cross(xdir, ydir)
    pln = cq.Plane(origin=tuple(float(x) for x in O), xDir=tuple(xdir), normal=tuple(ndir))

    if r_end is not None:
        v_cen = r_out + r_end
        u_cen = r_out + r_end
        rad_diff = r_big - r_end
        disc_u = rad_diff * rad_diff - (cy - v_cen) ** 2
        disc_v = rad_diff * rad_diff - (cx - u_cen) ** 2
        if disc_u <= 0.0 or disc_v <= 0.0:
            return None
        u0 = cx - float(np.sqrt(disc_u))
        v0 = cy - float(np.sqrt(disc_v))
        d_u = np.array([u0 - cx, v_cen - cy])
        d_u /= np.linalg.norm(d_u)
        T_u = np.array([cx, cy]) + r_big * d_u

        d_v = np.array([u_cen - cx, v0 - cy])
        d_v /= np.linalg.norm(d_v)
        T_v = np.array([cx, cy]) + r_big * d_v

        # Midpoints of the 3 arcs
        a_big1 = np.arctan2(T_u[1] - cy, T_u[0] - cx)
        a_big2 = np.arctan2(T_v[1] - cy, T_v[0] - cx)
        # Shortest angular midpoint
        da = ((a_big2 - a_big1 + np.pi) % (2.0 * np.pi)) - np.pi
        a_bigm = a_big1 + 0.5 * da
        M_big = np.array([cx + r_big * np.cos(a_bigm), cy + r_big * np.sin(a_bigm)])

        au1 = np.arctan2(r_out - v_cen, 0.0)
        au2 = np.arctan2(T_u[1] - v_cen, T_u[0] - u0)
        dau = ((au2 - au1 + np.pi) % (2.0 * np.pi)) - np.pi
        M_u = np.array([u0 + r_end * np.cos(au1 + 0.5 * dau), v_cen + r_end * np.sin(au1 + 0.5 * dau)])

        av1 = np.arctan2(T_v[1] - v0, T_v[0] - u_cen)
        av2 = np.arctan2(0.0, r_out - u_cen)
        dav = ((av2 - av1 + np.pi) % (2.0 * np.pi)) - np.pi
        M_v = np.array([u_cen + r_end * np.cos(av1 + 0.5 * dav), v0 + r_end * np.sin(av1 + 0.5 * dav)])

        wp = (
            cq.Workplane(pln)
            .moveTo(0.0, 0.0)
            .lineTo(float(u0), 0.0)
            .lineTo(float(u0), float(r_out))
            .threePointArc((float(M_u[0]), float(M_u[1])), (float(T_u[0]), float(T_u[1])))
            .threePointArc((float(M_big[0]), float(M_big[1])), (float(T_v[0]), float(T_v[1])))
            .threePointArc((float(M_v[0]), float(M_v[1])), (float(r_out), float(v0)))
            .lineTo(0.0, float(v0))
            .close()
        )
    else:
        # Single circular arc meeting v = r_out and u = r_out
        disc_u = r_big * r_big - (cy - r_out) ** 2
        disc_v = r_big * r_big - (cx - r_out) ** 2
        if disc_u <= 0.0 or disc_v <= 0.0:
            return None
        u0 = cx - float(np.sqrt(disc_u))
        v0 = cy - float(np.sqrt(disc_v))
        a1_ang = np.arctan2(r_out - cy, u0 - cx)
        a2_ang = np.arctan2(v0 - cy, r_out - cx)
        da = ((a2_ang - a1_ang + np.pi) % (2.0 * np.pi)) - np.pi
        am = a1_ang + 0.5 * da
        M_big = np.array([cx + r_big * np.cos(am), cy + r_big * np.sin(am)])
        wp = (
            cq.Workplane(pln)
            .moveTo(0.0, 0.0)
            .lineTo(float(u0), 0.0)
            .lineTo(float(u0), float(r_out))
            .threePointArc((float(M_big[0]), float(M_big[1])), (float(r_out), float(v0)))
            .lineTo(0.0, float(v0))
            .close()
        )

    return wp.extrude(float(H), both=True).val()


def _cut_gusset_slots(g_solid, gus, O):
    """Cut interior stadium slots / circular holes from a gusset solid."""
    import cadquery as cq

    a1, s1 = gus["a1"], gus["s1"]
    a2, s2 = gus["a2"], gus["s2"]
    w = gus["w"]
    H = gus["H"]
    xdir = np.zeros(3); xdir[a1] = s1
    ydir = np.zeros(3); ydir[a2] = s2
    ndir = np.cross(xdir, ydir)
    pln = cq.Plane(origin=tuple(float(x) for x in O), xDir=tuple(xdir), normal=tuple(ndir))
    w_vec = np.zeros(3); w_vec[w] = 1.0

    for sl in gus["slots"]:
        if sl["kind"] == "stadium":
            c1 = np.array(sl["c1"], dtype=float)
            c2 = np.array(sl["c2"], dtype=float)
            r_sl = float(sl["r_slot"])
            d_vec = c1 - c2
            L_sl = float(np.linalg.norm(d_vec))
            if L_sl < 1e-6:
                continue
            u_dir = d_vec / L_sl
            n_dir = np.array([-u_dir[1], u_dir[0]])

            p1_3d = O + c1[0] * xdir + c1[1] * ydir - (H + 5.0) * w_vec
            p2_3d = O + c2[0] * xdir + c2[1] * ydir - (H + 5.0) * w_vec
            sc1 = cq.Solid.makeCylinder(r_sl, 2.0 * (H + 5.0), cq.Vector(*p1_3d), cq.Vector(*w_vec))
            sc2 = cq.Solid.makeCylinder(r_sl, 2.0 * (H + 5.0), cq.Vector(*p2_3d), cq.Vector(*w_vec))
            p_box = [
                c2 - r_sl * n_dir,
                c1 - r_sl * n_dir,
                c1 + r_sl * n_dir,
                c2 + r_sl * n_dir,
            ]
            from contour_cleanup import clean_loop
            p_box = clean_loop(p_box)
            if len(p_box) != 4:
                sbox = (
                    cq.Workplane(pln)
                    .polyline([(float(x), float(y)) for x, y in p_box])
                    .close()
                    .extrude(H + 5.0, both=True)
                    .val()
                )
            else:
                sbox = (
                    cq.Workplane(pln)
                    .moveTo(float(p_box[0][0]), float(p_box[0][1]))
                    .lineTo(float(p_box[1][0]), float(p_box[1][1]))
                    .lineTo(float(p_box[2][0]), float(p_box[2][1]))
                    .lineTo(float(p_box[3][0]), float(p_box[3][1]))
                    .close()
                    .extrude(H + 5.0, both=True)
                    .val()
                )
            g_solid = g_solid.cut(sc1.fuse(sc2).fuse(sbox))
        elif sl["kind"] == "circle":
            cc = sl["center"]
            p_3d = O + cc[0] * xdir + cc[1] * ydir - (H + 5.0) * w_vec
            cyl = cq.Solid.makeCylinder(float(sl["radius"]), 2.0 * (H + 5.0), cq.Vector(*p_3d), cq.Vector(*w_vec))
            g_solid = g_solid.cut(cyl)
    return g_solid


def _round_gusset_edges(g_solid, gus, O):
    """Apply full-round fillet (r = H - 0.05) to gusset outer & rounded-slot edges."""
    import cadquery as cq
    from OCP.BRepFilletAPI import BRepFilletAPI_MakeFillet
    from OCP.TopExp import TopExp
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopTools import TopTools_IndexedMapOfShape
    from OCP.TopoDS import TopoDS
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.GeomAbs import GeomAbs_Circle, GeomAbs_Line

    if not gus["full_round"] and not any(s.get("rounded") for s in gus["slots"]):
        return g_solid

    w = gus["w"]
    r_round = float(gus["H"]) - 0.05
    if r_round <= 0.1:
        return g_solid

    has_rounded_slot = any(s.get("rounded") for s in gus["slots"])
    emap = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(g_solid.wrapped, TopAbs_EDGE, emap)
    mk = BRepFilletAPI_MakeFillet(g_solid.wrapped)
    n_added = 0
    for i in range(1, emap.Extent() + 1):
        e = TopoDS.Edge_s(emap.FindKey(i))
        c = BRepAdaptor_Curve(e)
        ct = c.GetType()
        p1 = c.Value(c.FirstParameter())
        p2 = c.Value(c.LastParameter())
        v1 = np.array([p1.X(), p1.Y(), p1.Z()])
        v2 = np.array([p2.X(), p2.Y(), p2.Z()])
        # Only edges lying on the w = O[w] ± H faces
        if abs(abs(0.5 * (v1[w] + v2[w]) - O[w]) - gus["H"]) > 0.2:
            continue
        if ct == GeomAbs_Circle and gus["full_round"]:
            mk.Add(r_round, e)
            n_added += 1
        elif has_rounded_slot and ct == GeomAbs_Line:
            # Non-axis-aligned straight lines on the gusset face (stadium slot sides)
            dv = np.abs(v2 - v1)
            other = [d for d in range(3) if d != w]
            if dv[w] < 0.1 and dv[other[0]] > 5.0 and dv[other[1]] > 5.0:
                mk.Add(r_round, e)
                n_added += 1

    if n_added == 0:
        return g_solid
    try:
        mk.Build()
        if mk.IsDone():
            cand = cq.Solid(mk.Shape())
            if cand.isValid() and _count_non_analytic_faces(cand) == 0:
                return cand
    except Exception:
        pass
    return g_solid


def _detect_gusset_fillet_radius(arms, gussets, O, cyls):
    """Detect concave gusset-to-tube cylinder fillet radius R_fil from hinge cylinders."""
    if not gussets or not cyls:
        return None
    H_ref = float(np.median([g["H"] for g in gussets]))
    r_out_ref = float(np.median([a["r_out"] for a in arms]))
    arm_axes = {a["axis"] for a in arms}
    r_in_ref = float(np.median([a["r_in"] for a in arms]))

    r_cands = []
    for c in cyls:
        if c.get("type") not in (None, "cylinder"):
            continue
        ax = np.asarray(c.get("axis", [0, 0, 0]), dtype=float)
        n = float(np.linalg.norm(ax))
        if n < 1e-9:
            continue
        ax = ax / n
        i = int(np.argmax(np.abs(ax)))
        if abs(ax[i]) < 0.995 or i not in arm_axes:
            continue
        rc = float(c.get("radius", 0.0))
        if abs(rc - r_out_ref) < 0.5 or abs(rc - r_in_ref) < 0.5 or rc < 0.5 * H_ref:
            continue
        pt = np.asarray(c["point"], dtype=float)
        other = [d for d in range(3) if d != i]
        d0 = abs(pt[other[0]] - O[other[0]])
        d1 = abs(pt[other[1]] - O[other[1]])
        w_exp = H_ref + rc
        u_exp_sq = (r_out_ref + rc) ** 2 - w_exp ** 2
        if u_exp_sq <= 0.0:
            continue
        u_exp = float(np.sqrt(u_exp_sq))
        # Match either (w_exp, u_exp) or (u_exp, w_exp)
        err1 = max(abs(d0 - w_exp), abs(d1 - u_exp))
        err2 = max(abs(d0 - u_exp), abs(d1 - w_exp))
        if min(err1, err2) < max(1.0, 0.03 * rc):
            r_cands.append(rc)

    if len(r_cands) < 2:
        return None
    return float(np.median(r_cands))


def _make_torus_arc(center, axis, r_maj, r_min, q_pts, margin=0.10):
    """Build a pure-analytic partial torus spanning the angular arc of q_pts."""
    import cadquery as cq
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeTorus
    from OCP.gp import gp_Ax2, gp_Pnt, gp_Dir

    c = np.asarray(center, dtype=float)
    ax = np.asarray(axis, dtype=float)
    n_ax = float(np.linalg.norm(ax))
    if n_ax < 1e-9 or r_maj <= r_min + 0.5:
        return None
    ax = ax / n_ax
    v0 = q_pts[0] - c
    v0 = v0 - float(np.dot(v0, ax)) * ax
    n_v0 = float(np.linalg.norm(v0))
    if n_v0 < 1e-9:
        return None
    e1 = v0 / n_v0
    e2 = np.cross(ax, e1)
    vecs = q_pts - c
    angs = np.unwrap(np.arctan2(vecs @ e2, vecs @ e1))
    a_min, a_max = float(angs.min()), float(angs.max())
    if a_max < a_min:
        a_min, a_max = a_max, a_min
    a0 = a_min - float(margin)
    sweep = min((a_max - a_min) + 2.0 * float(margin), 1.8 * np.pi)
    if sweep <= 1e-4:
        return None
    e1_rot = np.cos(a0) * e1 + np.sin(a0) * e2
    ax2 = gp_Ax2(
        gp_Pnt(float(c[0]), float(c[1]), float(c[2])),
        gp_Dir(float(ax[0]), float(ax[1]), float(ax[2])),
        gp_Dir(float(e1_rot[0]), float(e1_rot[1]), float(e1_rot[2])),
    )
    return cq.Solid(BRepPrimAPI_MakeTorus(ax2, float(r_maj), float(r_min), float(sweep)).Shape())


def _fit_3d_arc(q_seg):
    """Fit a 3D circular arc (center, plane normal, radius) to spine points q_seg."""
    qm = q_seg.mean(axis=0)
    _, _, vt = np.linalg.svd(q_seg - qm, full_matrices=False)
    u1, u2, ax = vt[0], vt[1], vt[2]
    q2 = np.column_stack([(q_seg - qm) @ u1, (q_seg - qm) @ u2])
    a_mat = np.column_stack([2.0 * q2[:, 0], 2.0 * q2[:, 1], np.ones(len(q2))])
    b_vec = q2[:, 0] ** 2 + q2[:, 1] ** 2
    sol, _, _, _ = np.linalg.lstsq(a_mat, b_vec, rcond=None)
    c2 = sol[:2]
    rad_sq = float(sol[2] + c2[0] ** 2 + c2[1] ** 2)
    if rad_sq <= 0.0:
        return None
    r_maj = float(np.sqrt(rad_sq))
    c3 = qm + c2[0] * u1 + c2[1] * u2
    return c3, ax, r_maj




def _torus_signed_dist(pts, center, axis, r_maj, r_min):
    """Signed radial distance from points to an analytic torus."""
    ax = np.asarray(axis, dtype=float)
    n_ax = float(np.linalg.norm(ax))
    if n_ax < 1e-9:
        return np.full(len(pts), 1e6)
    ax = ax / n_ax
    v = pts - np.asarray(center, dtype=float)[None, :]
    h = v @ ax
    r_perp = np.linalg.norm(v - h[:, None] * ax[None, :], axis=1)
    return np.hypot(r_perp - float(r_maj), h) - float(r_min)


def _make_torus_from_start(center, axis, r_maj, r_min, q_start, t_dir, sweep, m0=0.0, m1=0.0):
    """Build a pure-analytic partial torus starting at q_start along tangent t_dir."""
    import cadquery as cq
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeTorus
    from OCP.gp import gp_Ax2, gp_Pnt, gp_Dir

    c = np.asarray(center, dtype=float)
    ax = np.asarray(axis, dtype=float)
    n_ax = float(np.linalg.norm(ax))
    if n_ax < 1e-9 or r_maj <= r_min + 0.4:
        return None
    ax = ax / n_ax
    v0 = np.asarray(q_start, dtype=float) - c
    v0 = v0 - float(np.dot(v0, ax)) * ax
    n_v0 = float(np.linalg.norm(v0))
    if n_v0 < 1e-9:
        return None
    e1 = v0 / n_v0
    e2 = np.cross(ax, e1)
    if float(np.dot(e2, t_dir)) < 0.0:
        ax = -ax
        e2 = -e2
    a0 = -float(m0)
    sw = min(float(sweep) + float(m0) + float(m1), 1.8 * np.pi)
    if sw <= 1e-4:
        return None
    e1_rot = np.cos(a0) * e1 + np.sin(a0) * e2
    ax2 = gp_Ax2(
        gp_Pnt(float(c[0]), float(c[1]), float(c[2])),
        gp_Dir(float(ax[0]), float(ax[1]), float(ax[2])),
        gp_Dir(float(e1_rot[0]), float(e1_rot[1]), float(e1_rot[2])),
    )
    return cq.Solid(BRepPrimAPI_MakeTorus(ax2, float(r_maj), float(r_min), float(sw)).Shape())


def _build_symmetric_c1_wrap_strip(
    O, arm_ax, arm_sign, gus_u_ax, gus_u_sign, w,
    r_out, H, r_fil, cx, cy, r_big, L_arm, a1, gus_clip_full,
    target_shift=-0.05, pos_weight=3.0,
):
    """Build pure-analytic straight R_fil strips ending at exact axial divergence t_start
    plus a single symmetric C1-continuous analytic torus wrap-around solid covering both
    +w and -w sides together (zero w=0 split gap, zero t_start step, zero join steps).

    The wrap-around cutter is a C1-smooth chain of 3 partial analytic tori of exact minor
    radius R_fil (straight R_fil cylinder --C1--> T1 --C1--> T2 --C1--> T3), fused into one
    smooth cutter solid per side so no internal end-cap planes remain.
    Returns (straight_plus, straight_minus, wrap_solid) or None to trigger fallback.
    """
    import cadquery as cq
    from scipy.optimize import least_squares
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeTorus
    from OCP.gp import gp_Ax2, gp_Pnt, gp_Dir

    r_round = float(H) - 0.05
    r_big_f = float(r_big) + float(H)
    w_c = float(H) + float(r_fil)
    u_c_sq = (r_out + r_fil) ** 2 - w_c ** 2
    if u_c_sq <= 1.0 or r_round <= 0.2:
        return None
    u_c = float(np.sqrt(u_c_sq))
    t_tube = np.array([u_c, w_c]) * (r_out / (r_out + r_fil))
    th0 = float(np.arctan2(w_c, u_c))

    e_u = np.zeros(3); e_u[gus_u_ax] = gus_u_sign
    e_t = np.zeros(3); e_t[arm_ax] = arm_sign
    # Always use a right-handed frame (e_u, e_t, e_w) so all symmetric exits have identical handedness
    e_w = np.cross(e_t, e_u)
    if float(np.linalg.norm(e_w)) < 0.9:
        return None

    c_t = cx if arm_ax == a1 else cy
    c_u = cy if arm_ax == a1 else cx

    ts = np.linspace(0.0, 1.0, 600)
    thetas = th0 * (1.0 - ts ** 2)
    u_q = (r_out + r_fil) * np.cos(thetas)
    w_q = (r_out + r_fil) * np.sin(thetas)
    r_xy = r_big_f - np.sqrt(np.maximum(0.0, (H + r_fil) ** 2 - w_q ** 2))
    radicand = r_xy ** 2 - (c_u - u_q) ** 2
    if float(radicand.min()) <= 1.0:
        return None
    t_q = c_t - np.sqrt(radicand)
    t_start = float(t_q[0])
    t_end = float(t_q[-1])
    if not (1.0 < t_start < t_end < float(L_arm) - 1.0):
        return None

    q_dense = (
        O[None, :]
        + u_q[:, None] * e_u[None, :]
        + t_q[:, None] * e_t[None, :]
        + w_q[:, None] * e_w[None, :]
    )
    ds = np.linalg.norm(np.diff(q_dense, axis=0), axis=1)
    s_arc = np.r_[0.0, np.cumsum(ds)]
    if float(s_arc[-1]) < 5.0:
        return None
    s_uni = np.linspace(0.0, float(s_arc[-1]), 400)
    q_uni = np.column_stack([np.interp(s_uni, s_arc, q_dense[:, k]) for k in range(3)])
    t_uni = np.interp(s_uni, s_arc, t_q)
    u_q_uni = np.interp(s_uni, s_arc, u_q)
    w_q_uni = np.interp(s_uni, s_arc, w_q)
    w_tube_uni = w_q_uni * (r_out / (r_out + r_fil))
    w_gus_uni = w_q_uni * (H / (H + r_fil))

    d_xy = np.column_stack([u_q_uni - c_u, t_uni - c_t])
    d_xy_n = np.maximum(np.linalg.norm(d_xy, axis=1, keepdims=True), 1e-9)
    s_big = np.array([c_u, c_t]) + r_big_f * (d_xy / d_xy_n)
    p_gus_u = s_big[:, 0] + (H / (H + r_fil)) * (u_q_uni - s_big[:, 0])
    p_gus_t = s_big[:, 1] + (H / (H + r_fil)) * (t_uni - s_big[:, 1])
    p_tube_uni = (
        O[None, :]
        + (u_q_uni * (r_out / (r_out + r_fil)))[:, None] * e_u[None, :]
        + t_uni[:, None] * e_t[None, :]
        + w_tube_uni[:, None] * e_w[None, :]
    )
    p_gus_uni = (
        O[None, :]
        + p_gus_u[:, None] * e_u[None, :]
        + p_gus_t[:, None] * e_t[None, :]
        + w_gus_uni[:, None] * e_w[None, :]
    )

    # Sample closed-form analytic rolling-ball canal surface between P_tube and P_gus
    idx_s = np.linspace(0, len(q_uni) - 1, 60, dtype=int)
    canal_pts = []
    is_boundary = []
    for i in idx_s:
        v1 = p_tube_uni[i] - q_uni[i]
        v2 = p_gus_uni[i] - q_uni[i]
        n1v = float(np.linalg.norm(v1))
        n2v = float(np.linalg.norm(v2))
        if n1v < 1e-9 or n2v < 1e-9:
            continue
        v1 /= n1v
        v2 /= n2v
        ang = float(np.arccos(np.clip(np.dot(v1, v2), -1.0, 1.0)))
        for frac in (0.0, 0.25, 0.5, 0.75, 1.0):
            d = v1 if ang < 1e-6 else (np.sin((1.0 - frac) * ang) * v1 + np.sin(frac * ang) * v2) / np.sin(ang)
            pt = q_uni[i] + r_fil * d
            if np.hypot(float(np.dot(pt - O, e_u)), float(np.dot(pt - O, e_w))) >= r_out - 0.1:
                canal_pts.append(pt)
                is_boundary.append(frac in (0.0, 1.0))
    if len(canal_pts) < 30:
        return None
    canal_pts = np.asarray(canal_pts)
    is_boundary = np.asarray(is_boundary)
    Q0 = q_uni[0]

    def unpack(x):
        a1_v, b1_v, phi1_v, a2_v, b2_v, phi2_v, a3_v, b3_v = x
        R1 = float(np.hypot(a1_v, b1_v))
        n1 = (a1_v * e_u + b1_v * e_w) / max(R1, 1e-9)
        C1 = Q0 + a1_v * e_u + b1_v * e_w
        ax1 = np.cross(e_t, n1)
        Q1 = C1 - R1 * np.cos(phi1_v) * n1 + R1 * np.sin(phi1_v) * e_t
        T1 = np.sin(phi1_v) * n1 + np.cos(phi1_v) * e_t
        n1_e = np.cos(phi1_v) * n1 - np.sin(phi1_v) * e_t
        R2 = float(np.hypot(a2_v, b2_v))
        C2 = Q1 + a2_v * n1_e + b2_v * ax1
        n2 = (C2 - Q1) / max(R2, 1e-9)
        ax2 = np.cross(T1, n2)
        Q2 = C2 - R2 * np.cos(phi2_v) * n2 + R2 * np.sin(phi2_v) * T1
        T2 = np.sin(phi2_v) * n2 + np.cos(phi2_v) * T1
        n2_e = np.cos(phi2_v) * n2 - np.sin(phi2_v) * T1
        R3 = float(np.hypot(a3_v, b3_v))
        C3 = Q2 + a3_v * n2_e + b3_v * ax2
        n3 = (C3 - Q2) / max(R3, 1e-9)
        ax3 = np.cross(T2, n3)
        return (C1, ax1, R1, Q1, T1, C2, ax2, R2, Q2, T2, C3, ax3, R3)

    def res_spine(x):
        C1, ax1, R1, Q1, T1, C2, ax2, R2, Q2, T2, C3, ax3, R3 = unpack(x)
        if min(R1, R2, R3) <= r_fil + 2.0 or x[2] <= 0.05 or x[5] <= 0.05 or x[2] >= 1.5 or x[5] >= 1.5:
            return np.full(len(q_uni), 50.0)
        s1 = (q_uni - Q1) @ T1
        s2 = (q_uni - Q2) @ T2
        err = np.empty(len(q_uni))
        for m, C, ax, R in ((s1 <= 0, C1, ax1, R1), ((s1 > 0) & (s2 <= 0), C2, ax2, R2), (s2 > 0, C3, ax3, R3)):
            if m.any():
                v = q_uni[m] - C
                h = v @ ax
                rp = np.linalg.norm(v - h[:, None] * ax, axis=1)
                err[m] = np.hypot(h, rp - R)
        return err

    def res_surf(x):
        C1, ax1, R1, Q1, T1, C2, ax2, R2, Q2, T2, C3, ax3, R3 = unpack(x)
        if min(R1, R2, R3) <= r_fil + 2.0 or x[2] <= 0.05 or x[5] <= 0.05 or x[2] >= 1.5 or x[5] >= 1.5:
            return np.full(len(canal_pts), 50.0)
        s1 = (canal_pts - Q1) @ T1
        s2 = (canal_pts - Q2) @ T2
        err = np.empty(len(canal_pts))
        for m, C, ax, R in ((s1 <= 0, C1, ax1, R1), ((s1 > 0) & (s2 <= 0), C2, ax2, R2), (s2 > 0, C3, ax3, R3)):
            if m.any():
                err[m] = _torus_signed_dist(canal_pts[m], C, ax, R, r_fil)
        e_adj = err.copy()
        over = is_boundary & (err > target_shift)
        e_adj[over] = pos_weight * (err[over] - target_shift)
        return e_adj

    o1 = least_squares(res_spine, [20.0, -90.0, 0.35, 60.0, 10.0, 0.40, 48.0, 10.0], method="lm")
    o2 = least_squares(res_surf, o1.x, method="lm")
    C1, ax1, R1, Q1, T1, C2, ax2, R2, Q2, T2, C3, ax3, R3 = unpack(o2.x)
    phi1 = float(o2.x[2])
    phi2 = float(o2.x[5])
    if min(R1, R2, R3) <= r_fil + 1.0 or phi1 <= 0.03 or phi2 <= 0.03:
        return None
    v3_0 = Q2 - C3
    v3_0 -= float(np.dot(v3_0, ax3)) * ax3
    n_v3_0 = float(np.linalg.norm(v3_0))
    v3_1 = q_uni[-1] - C3
    v3_1 -= float(np.dot(v3_1, ax3)) * ax3
    n_v3_1 = float(np.linalg.norm(v3_1))
    if n_v3_0 < 1e-9 or n_v3_1 < 1e-9:
        return None
    phi3 = float(np.arccos(np.clip(np.dot(v3_0 / n_v3_0, v3_1 / n_v3_1), -1.0, 1.0)))
    if phi3 <= 0.03:
        return None

    # 1. Straight R_fil strips (+w and -w) ending at exact axial divergence t_start
    ang1 = np.arctan2(H - w_c, 0.0)
    ang2 = np.arctan2(t_tube[1] - w_c, t_tube[0] - u_c)
    angm = 0.5 * (ang1 + ang2)
    m_arc = np.array([u_c + r_fil * np.cos(angm), w_c + r_fil * np.sin(angm)])
    pln_t = cq.Plane(origin=tuple(float(x) for x in O), xDir=tuple(e_u), normal=tuple(e_t))
    straights = []
    for ys in (-1.0, 1.0):
        st = (
            cq.Workplane(pln_t)
            .moveTo(0.0, 0.0)
            .lineTo(float(u_c), float(ys * H))
            .threePointArc(
                (float(m_arc[0]), float(ys * m_arc[1])),
                (float(t_tube[0]), float(ys * t_tube[1])),
            )
            .lineTo(0.0, 0.0)
            .close()
            .extrude(t_start)
            .val()
        )
        straights.append(st)

    # 2. Single symmetric wrap-around block spanning [-w_tube, +w_tube] (no w=0 split gap)
    n_u = np.cross(e_t, e_w)
    ext_sign = 1.0 if float(np.dot(n_u, e_u)) > 0 else -1.0
    pln_tw = cq.Plane(origin=tuple(float(x) for x in O), xDir=tuple(e_t), normal=tuple(n_u))
    k_q1 = len(q_uni) // 4
    k_mid = len(q_uni) // 2
    k_q3 = (3 * len(q_uni)) // 4
    wb = (
        cq.Workplane(pln_tw)
        .moveTo(float(t_start), -float(w_tube_uni[0]))
        .threePointArc(
            (float(t_uni[k_q1]), -float(w_tube_uni[k_q1])),
            (float(t_uni[k_mid]), -float(w_tube_uni[k_mid])),
        )
        .threePointArc(
            (float(t_uni[k_q3]), -float(w_tube_uni[k_q3])),
            (float(t_end + 1.0), -0.5),
        )
        .lineTo(float(t_end + 1.0), 0.5)
        .threePointArc(
            (float(t_uni[k_q3]), float(w_tube_uni[k_q3])),
            (float(t_uni[k_mid]), float(w_tube_uni[k_mid])),
        )
        .threePointArc(
            (float(t_uni[k_q1]), float(w_tube_uni[k_q1])),
            (float(t_start), float(w_tube_uni[0])),
        )
        .close()
        .extrude(ext_sign * float(u_c))
        .val()
    ).intersect(gus_clip_full)

    # Trim exterior corner below P_gus(s) outside inset gusset big torus (0.15 mm inset
    # avoids coincident torus seams when fusing with the rounded gusset).
    c_big_3d = O + c_u * e_u + c_t * e_t
    cyl_big = cq.Solid.makeCylinder(
        float(r_big + r_round + 0.15), float(2.0 * r_round + 2.0),
        cq.Vector(*(c_big_3d - (r_round + 1.0) * e_w)), cq.Vector(*e_w),
    )
    ax2_big = gp_Ax2(
        gp_Pnt(float(c_big_3d[0]), float(c_big_3d[1]), float(c_big_3d[2])),
        gp_Dir(float(e_w[0]), float(e_w[1]), float(e_w[2])),
    )
    t_big = cq.Solid(BRepPrimAPI_MakeTorus(ax2_big, float(r_big + r_round + 0.15), float(r_round - 0.15)).Shape())
    w_m0 = float(r_round) - 0.05
    w_mask = (
        cq.Workplane(pln_tw)
        .moveTo(float(t_start - 1.0), -w_m0)
        .threePointArc(
            (float(p_gus_t[k_q1]), -min(w_m0, float(w_gus_uni[k_q1]) + 0.3)),
            (float(p_gus_t[k_mid]), -min(w_m0, float(w_gus_uni[k_mid]) + 0.3)),
        )
        .threePointArc(
            (float(p_gus_t[k_q3]), -min(w_m0, float(w_gus_uni[k_q3]) + 0.6)),
            (float(t_end + 2.0), -3.0),
        )
        .lineTo(float(t_end + 2.0), 3.0)
        .threePointArc(
            (float(p_gus_t[k_q3]), min(w_m0, float(w_gus_uni[k_q3]) + 0.6)),
            (float(p_gus_t[k_mid]), min(w_m0, float(w_gus_uni[k_mid]) + 0.3)),
        )
        .threePointArc(
            (float(p_gus_t[k_q1]), min(w_m0, float(w_gus_uni[k_q1]) + 0.3)),
            (float(t_start - 1.0), w_m0),
        )
        .close()
        .extrude(ext_sign * float(u_c + 10.0))
        .val()
    )
    wb = wb.cut(cyl_big.cut(t_big).intersect(w_mask))

    # Cut fused C1 tri-arc torus cutter (t1.fuse(t2).fuse(t3)) for +w and -w
    for w_sign in (1.0, -1.0):
        def _mir(v, is_pt=True):
            if w_sign > 0:
                return v
            base_v = (v - O) if is_pt else v
            return (O if is_pt else 0.0) + base_v - 2.0 * float(np.dot(base_v, e_w)) * e_w

        t1 = _make_torus_from_start(_mir(C1), _mir(ax1, False), R1, r_fil, _mir(q_uni[0]), _mir(e_t, False), phi1, m0=0.05, m1=0.0)
        t2 = _make_torus_from_start(_mir(C2), _mir(ax2, False), R2, r_fil, _mir(Q1), _mir(T1, False), phi2, m0=0.0, m1=0.0)
        t3 = _make_torus_from_start(_mir(C3), _mir(ax3, False), R3, r_fil, _mir(Q2), _mir(T2, False), phi3, m0=0.0, m1=0.20)
        if t1 is None or t2 is None or t3 is None:
            return None
        cutter = t1.fuse(t2).fuse(t3)
        if not cutter.isValid():
            return None
        wb = wb.cut(cutter)

    sols = wb.Solids() if not isinstance(wb, cq.Solid) else [wb]
    if not sols:
        return None
    if len(sols) > 1:
        sols = sorted(sols, key=lambda s: -s.Volume())
        wb = sols[0]
    else:
        wb = sols[0]

    if (
        not straights[0].isValid()
        or not straights[1].isValid()
        or not wb.isValid()
        or _count_non_analytic_faces(straights[0]) > 0
        or _count_non_analytic_faces(straights[1]) > 0
        or _count_non_analytic_faces(wb) > 0
    ):
        return None
    return straights[0], straights[1], wb


def _build_rolling_ball_washout_strip(
    O, arm_ax, arm_sign, gus_u_ax, gus_u_sign, w, gus_w_sign,
    r_out, H, r_fil, cx, cy, r_big_f, L_arm, a1, gus_clip,
):
    """Build pure-analytic straight R_fil strip + 2-torus rolling-ball washout
    where a full-round gusset exits onto a tube.

    The exact rolling-ball spine Q(theta) between tube cylinder (R_out) and big
    gusset torus (R_big_f, H) is parameterized by arc length and approximated by
    two 3D circular arcs (two partial analytic tori of minor radius R_fil),
    eliminating the flat vertical step where the fillet leaves the gusset.
    Returns (strip_straight, wash_block) or None on fallback.
    """
    import cadquery as cq
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeTorus
    from OCP.gp import gp_Ax2, gp_Pnt, gp_Dir

    w_c = H + r_fil
    u_c_sq = (r_out + r_fil) ** 2 - w_c ** 2
    if u_c_sq <= 1.0:
        return None
    u_c = float(np.sqrt(u_c_sq))
    t_tube = np.array([u_c, w_c]) * (r_out / (r_out + r_fil))
    th0 = float(np.arctan2(w_c, u_c))

    e_u = np.zeros(3); e_u[gus_u_ax] = gus_u_sign
    e_t = np.zeros(3); e_t[arm_ax] = arm_sign
    e_w = np.zeros(3); e_w[w] = gus_w_sign

    c_t = cx if arm_ax == a1 else cy
    c_u = cy if arm_ax == a1 else cx

    # Quadratic clustering near th0 resolves the sqrt singularity smoothly
    ts = np.linspace(0.0, 1.0, 1000)
    thetas = th0 * (1.0 - ts ** 2)
    u_q = (r_out + r_fil) * np.cos(thetas)
    w_q = (r_out + r_fil) * np.sin(thetas)
    r_xy = r_big_f - np.sqrt(np.maximum(0.0, (H + r_fil) ** 2 - w_q ** 2))
    radicand = r_xy ** 2 - (c_u - u_q) ** 2
    if float(radicand.min()) <= 1.0:
        return None
    t_q = c_t - np.sqrt(radicand)
    t_start = float(t_q[0])
    t_end = float(t_q[-1])
    if not (1.0 < t_start < t_end < float(L_arm) - 1.0):
        return None

    q_dense = (
        O[None, :]
        + u_q[:, None] * e_u[None, :]
        + t_q[:, None] * e_t[None, :]
        + w_q[:, None] * e_w[None, :]
    )
    ds = np.linalg.norm(np.diff(q_dense, axis=0), axis=1)
    s_arc = np.r_[0.0, np.cumsum(ds)]
    if float(s_arc[-1]) < 5.0:
        return None
    s_uni = np.linspace(0.0, float(s_arc[-1]), 400)
    q_uni = np.column_stack([np.interp(s_uni, s_arc, q_dense[:, k]) for k in range(3)])
    t_uni = np.interp(s_uni, s_arc, t_q)
    u_q_uni = np.interp(s_uni, s_arc, u_q)
    w_q_uni = np.interp(s_uni, s_arc, w_q)
    w_tube_uni = w_q_uni * (r_out / (r_out + r_fil))
    w_gus_uni = w_q_uni * (H / (H + r_fil))

    # Tangency curve P_gus(s) on the big gusset torus
    d_xy = np.column_stack([u_q_uni - c_u, t_uni - c_t])
    d_xy_n = np.maximum(np.linalg.norm(d_xy, axis=1, keepdims=True), 1e-9)
    s_big = np.array([c_u, c_t]) + r_big_f * (d_xy / d_xy_n)
    p_gus_u = s_big[:, 0] + (H / (H + r_fil)) * (u_q_uni - s_big[:, 0])
    p_gus_t = s_big[:, 1] + (H / (H + r_fil)) * (t_uni - s_big[:, 1])
    p_gus_rt = np.hypot(p_gus_u, w_gus_uni)
    enter_mask = p_gus_rt <= r_out + 0.5
    idx_enter = int(np.argmax(enter_mask)) if np.any(enter_mask) else (len(q_uni) - 1)
    if idx_enter < 4:
        return None

    # 1. Straight R_fil fillet strip up to t_start + 0.5 (overlaps cleanly into washout)
    ang1 = np.arctan2(H - w_c, 0.0)
    ang2 = np.arctan2(t_tube[1] - w_c, t_tube[0] - u_c)
    angm = 0.5 * (ang1 + ang2)
    m_arc = np.array([u_c + r_fil * np.cos(angm), w_c + r_fil * np.sin(angm)])

    y_actual = np.cross(e_t, e_u)
    ys = 1.0 if float(np.dot(y_actual, e_w)) > 0 else -1.0
    pln_t = cq.Plane(origin=tuple(float(x) for x in O), xDir=tuple(e_u), normal=tuple(e_t))
    strip_straight = (
        cq.Workplane(pln_t)
        .moveTo(0.0, 0.0)
        .lineTo(float(u_c), float(ys * H))
        .threePointArc(
            (float(m_arc[0]), float(ys * m_arc[1])),
            (float(t_tube[0]), float(ys * t_tube[1])),
        )
        .lineTo(0.0, 0.0)
        .close()
        .extrude(t_start + 0.5)
        .val()
    )

    # 2. Washout block from t_start to t_end (w >= w_lo avoids coplanar w=0 face with -w twin)
    w_lo = 0.1
    n_u = np.cross(e_t, e_w)
    ext_sign = 1.0 if float(np.dot(n_u, e_u)) > 0 else -1.0
    pln_tw = cq.Plane(origin=tuple(float(x) for x in O), xDir=tuple(e_t), normal=tuple(n_u))
    k_q1 = len(q_uni) // 4
    k_mid = len(q_uni) // 2
    k_q3 = (3 * len(q_uni)) // 4
    idx_end = int(np.searchsorted(-w_tube_uni, -(w_lo + 0.05)))
    idx_end = min(max(idx_end, k_q3 + 1), len(q_uni) - 1)
    wash_block = (
        cq.Workplane(pln_tw)
        .moveTo(float(t_start), w_lo)
        .lineTo(float(t_uni[idx_end]), w_lo)
        .threePointArc(
            (float(t_uni[k_q3]), float(w_tube_uni[k_q3])),
            (float(t_uni[k_mid]), float(w_tube_uni[k_mid])),
        )
        .threePointArc(
            (float(t_uni[k_q1]), float(w_tube_uni[k_q1])),
            (float(t_start), float(t_tube[1])),
        )
        .close()
        .extrude(ext_sign * float(u_c))
        .val()
    ).intersect(gus_clip)

    # Trim exterior corner below P_gus(s) outside the big gusset torus (inset 0.15 mm to
    # avoid coincident torus faces when fusing with the rounded gusset).
    c_big_3d = O + c_u * e_u + c_t * e_t
    cyl_big = cq.Solid.makeCylinder(
        float(r_big_f + 0.15), float(H + 1.0),
        cq.Vector(*(c_big_3d - 1.0 * e_w)), cq.Vector(*e_w),
    )
    ax2_big = gp_Ax2(
        gp_Pnt(float(c_big_3d[0]), float(c_big_3d[1]), float(c_big_3d[2])),
        gp_Dir(float(e_w[0]), float(e_w[1]), float(e_w[2])),
    )
    big_torus = cq.Solid(BRepPrimAPI_MakeTorus(ax2_big, float(r_big_f + 0.15), float(H - 0.15)).Shape())
    k_e_mid = idx_enter // 2
    w_gus_mask = (
        cq.Workplane(pln_tw)
        .moveTo(float(t_start - 2.0), -1.0)
        .lineTo(float(p_gus_t[idx_enter]), -1.0)
        .lineTo(float(p_gus_t[idx_enter]), float(max(0.4, w_gus_uni[idx_enter] - 0.6)))
        .threePointArc(
            (float(p_gus_t[k_e_mid]), float(max(0.4, w_gus_uni[k_e_mid] - 1.4))),
            (float(t_start - 2.0), float(max(0.5, H - 0.8))),
        )
        .close()
        .extrude(ext_sign * float(u_c + 10.0))
        .val()
    )
    gus_ext = cyl_big.cut(big_torus).intersect(w_gus_mask)
    wash_block = wash_block.cut(gus_ext)

    # Trim t_start entry with the straight R_fil cylinder so there is no step at t = t_start
    c_r42_0 = O + u_c * e_u + (t_start - 5.0) * e_t + w_c * e_w
    wash_block = wash_block.cut(
        cq.Solid.makeCylinder(float(r_fil), 5.5, cq.Vector(*c_r42_0), cq.Vector(*e_t))
    )

    # Cut 2 partial analytic tori (minor radius R_fil) approximating Q(s)
    splits = (0, len(q_uni) // 2, len(q_uni) - 1)
    for i in range(2):
        seg = q_uni[splits[i]:splits[i + 1] + 1]
        fit = _fit_3d_arc(seg)
        if fit is None:
            return None
        c_i, ax_i, r_i = fit
        tor_i = _make_torus_arc(c_i, ax_i, r_i, r_fil, seg, margin=0.10)
        if tor_i is None:
            return None
        wash_block = wash_block.cut(tor_i)

    if (
        not strip_straight.isValid()
        or not wash_block.isValid()
        or _count_non_analytic_faces(strip_straight) > 0
        or _count_non_analytic_faces(wash_block) > 0
    ):
        return None
    return strip_straight, wash_block


def _build_gusset_fillets(arms, gussets, O, r_fil):
    """Build pure-analytic concave R_fil gusset-to-tube strips and corner spheres."""
    import cadquery as cq

    arm_by_axis = {a["axis"]: a for a in arms}
    straight_solids = []
    washout_solids = []
    corner_solids = []

    for gus in gussets:
        a1, s1 = gus["a1"], gus["s1"]
        a2, s2 = gus["a2"], gus["s2"]
        w = gus["w"]
        H = gus["H"]
        r_out = gus["r_out"]
        w_c = H + r_fil
        u_c = float(np.sqrt((r_out + r_fil) ** 2 - w_c ** 2))
        t_tube = np.array([u_c, w_c]) * (r_out / (r_out + r_fil))
        t_gus = np.array([u_c, H])
        ang1 = np.arctan2(t_gus[1] - w_c, t_gus[0] - u_c)
        ang2 = np.arctan2(t_tube[1] - w_c, t_tube[0] - u_c)
        angm = 0.5 * (ang1 + ang2)
        m_arc = np.array([u_c + r_fil * np.cos(angm), w_c + r_fil * np.sin(angm)])

        # Determine whether we can use pure-analytic tapered cone clipping for
        # full-round gusset ends (eliminates the vertical step where gusset width
        # narrows below u_c and smoothly merges the R_fil fillet into the tube).
        use_cone_taper = False
        r_big = float(gus["r_big"])
        r_end = gus.get("r_end")
        cx, cy = float(gus["c_big"][0]), float(gus["c_big"][1])
        if gus["full_round"] and r_end is not None and float(r_end) > 0.5:
            r_end_v = float(r_end)
            r_big_f = r_big + H
            r_end_f = r_end_v + H
            v_cen_f = r_out + r_end_f
            disc = (r_big_f - r_end_f) ** 2 - (cy - v_cen_f) ** 2
            w_mid = 0.5 * (H + float(t_tube[1]))
            if disc > 1.0 and r_out > w_mid > H:
                # Tube-wall radial chord slope from w=H to w_mid (purely from R_out, H, R_fil)
                slope = float(
                    (np.sqrt(r_out ** 2 - H ** 2) - np.sqrt(r_out ** 2 - w_mid ** 2))
                    / (w_mid - H)
                )
                slope = float(np.clip(slope, 0.1, 1.5))
                r_big_0 = r_big_f - slope * (H + 1.0)
                r_end_0 = r_end_f - slope * (H + 1.0)
                if r_big_0 > 0.5 and r_end_0 > 0.5:
                    u0_f = cx - float(np.sqrt(disc))
                    d_u = np.array([u0_f - cx, v_cen_f - cy], dtype=float)
                    d_u /= max(float(np.linalg.norm(d_u)), 1e-9)
                    T_u = np.array([cx, cy], dtype=float) + r_big_f * d_u
                    T_v = np.array([T_u[1], T_u[0]], dtype=float)
                    use_cone_taper = True

        gus_clip = None
        if not use_cone_taper:
            inset = (H + 2.0) if gus["full_round"] else 0.0
            gus_clip = _make_gusset_solid(gus, O, thickness_half=r_out, inset=inset)
            if gus_clip is None:
                continue

        # Sequence for full-round gusset tube-exit fillets:
        # 1. End straight R_fil strips at exact axial divergence t_start and attempt
        #    the cleaner symmetric C1-continuous analytic torus wrap-around first.
        # 2. Only if the clean wrap-around fails, fall back to the multi-piece
        #    2-torus rolling-ball washout (_build_rolling_ball_washout_strip).
        washout_done = False
        if gus["full_round"]:
            gus_clip_full = _make_gusset_solid(gus, O, thickness_half=r_out, inset=0.0)
            if gus_clip_full is not None:
                # Primary: cleaner symmetric C1 wrap-around (both +w and -w together)
                cand_st = []
                cand_wb = []
                ok_wrap = True
                for (arm_ax, arm_sign, gus_u_ax, gus_u_sign) in ((a1, s1, a2, s2), (a2, s2, a1, s1)):
                    L_arm = arm_by_axis[arm_ax]["length"]
                    try:
                        res_wrap = _build_symmetric_c1_wrap_strip(
                            O, arm_ax, arm_sign, gus_u_ax, gus_u_sign, w,
                            r_out, H, r_fil, cx, cy, r_big, L_arm, a1, gus_clip_full,
                        )
                    except Exception:
                        res_wrap = None
                    if res_wrap is None:
                        ok_wrap = False
                        break
                    st_p, st_m, wb_s = res_wrap
                    if st_p.Volume() > 1.0:
                        cand_st.append(st_p)
                    if st_m.Volume() > 1.0:
                        cand_st.append(st_m)
                    if wb_s.Volume() > 1.0:
                        cand_wb.append(wb_s)
                if ok_wrap and cand_st and cand_wb:
                    straight_solids.extend(cand_st)
                    washout_solids.extend(cand_wb)
                    washout_done = True

                # Fallback: multi-piece 2-torus washout per side
                if not washout_done:
                    cand_st = []
                    cand_wb = []
                    ok_all = True
                    for (arm_ax, arm_sign, gus_u_ax, gus_u_sign) in ((a1, s1, a2, s2), (a2, s2, a1, s1)):
                        L_arm = arm_by_axis[arm_ax]["length"]
                        for gus_w_sign in (-1, 1):
                            res_w = _build_rolling_ball_washout_strip(
                                O, arm_ax, arm_sign, gus_u_ax, gus_u_sign, w, gus_w_sign,
                                r_out, H, r_fil, cx, cy, r_big + H, L_arm, a1, gus_clip_full,
                            )
                            if res_w is None:
                                ok_all = False
                                break
                            st_s, wb_s = res_w
                            if st_s.Volume() > 1.0:
                                cand_st.append(st_s)
                            if wb_s.Volume() > 1.0:
                                cand_wb.append(wb_s)
                        if not ok_all:
                            break
                    if ok_all and cand_st and cand_wb:
                        straight_solids.extend(cand_st)
                        washout_solids.extend(cand_wb)
                        washout_done = True

        # Fallback: 4 fillet strips per gusset (cone-taper or gus_clip)
        if not washout_done:
            xdir_g = np.zeros(3); xdir_g[a1] = s1
            ydir_g = np.zeros(3); ydir_g[a2] = s2
            arm_specs = (
                (a1, s1, a2, s2, (u0_f, v_cen_f) if use_cone_taper else None, T_u if use_cone_taper else None),
                (a2, s2, a1, s1, (v_cen_f, u0_f) if use_cone_taper else None, T_v if use_cone_taper else None),
            )
            for (arm_ax, arm_sign, gus_u_ax, gus_u_sign, c_end_2d, t_pt_2d) in arm_specs:
                L_arm = arm_by_axis[arm_ax]["length"]
                ext_len = min(float(L_arm), float(u0_f)) if use_cone_taper else float(L_arm)
                for gus_w_sign in (-1, 1):
                    xdir = np.zeros(3); xdir[gus_u_ax] = gus_u_sign
                    ydir = np.zeros(3); ydir[w] = gus_w_sign
                    norm = np.zeros(3); norm[arm_ax] = arm_sign
                    y_actual = np.cross(norm, xdir)
                    ys = 1.0 if float(np.dot(y_actual, ydir)) > 0 else -1.0
                    pln = cq.Plane(origin=tuple(float(x) for x in O), xDir=tuple(xdir), normal=tuple(norm))
                    wp = (
                        cq.Workplane(pln)
                        .moveTo(0.0, 0.0)
                        .lineTo(float(u_c), float(ys * H))
                        .threePointArc(
                            (float(m_arc[0]), float(ys * m_arc[1])),
                            (float(t_tube[0]), float(ys * t_tube[1])),
                        )
                        .lineTo(0.0, 0.0)
                        .close()
                    )
                    strip = wp.extrude(ext_len).val()
                    if use_cone_taper:
                        w_ax = np.zeros(3); w_ax[w] = gus_w_sign
                        h_cone = r_out + 3.0
                        # Start cone at w = -1.0 (never coplanar with strip vertex at w = 0)
                        c_big_0 = O + cx * xdir_g + cy * ydir_g - 1.0 * w_ax
                        c_end_0 = O + c_end_2d[0] * xdir_g + c_end_2d[1] * ydir_g - 1.0 * w_ax
                        cone_big = cq.Solid.makeCone(
                            float(r_big_0), float(r_big_0 + slope * h_cone), float(h_cone),
                            cq.Vector(*c_big_0), cq.Vector(*w_ax),
                        )
                        cone_end = cq.Solid.makeCone(
                            float(r_end_0), float(r_end_0 + slope * h_cone), float(h_cone),
                            cq.Vector(*c_end_0), cq.Vector(*w_ax),
                        )
                        t_arm = float(t_pt_2d[0] if arm_ax == a1 else t_pt_2d[1])
                        box_span = max(float(L_arm), float(u0_f)) + 10.0

                        def _arm_box(t_lo, t_hi):
                            lo_b = O - np.array([box_span, box_span, box_span], dtype=float)
                            hi_b = O + np.array([box_span, box_span, box_span], dtype=float)
                            if arm_sign > 0:
                                lo_b[arm_ax] = O[arm_ax] + t_lo
                                hi_b[arm_ax] = O[arm_ax] + t_hi
                            else:
                                lo_b[arm_ax] = O[arm_ax] - t_hi
                                hi_b[arm_ax] = O[arm_ax] - t_lo
                            return cq.Solid.makeBox(
                                float(hi_b[0] - lo_b[0]),
                                float(hi_b[1] - lo_b[1]),
                                float(hi_b[2] - lo_b[2]),
                                cq.Vector(*lo_b),
                            )

                        strip = strip.cut(cone_big.intersect(_arm_box(0.0, t_arm)))
                        strip = strip.cut(cone_end.intersect(_arm_box(t_arm, u0_f + 5.0)))
                    else:
                        strip = strip.intersect(gus_clip)
                    if strip.Volume() > 1.0:
                        straight_solids.append(strip)

        # Outer corner concave sphere fillet on the non-arm side of w (or both if 2-way elbow).
        # Cap with a convex sphere passing through (0, 0, R_out) and analytically tangent to
        # the concave R_fil corner sphere at (s1*u_c, s2*u_c, s_out*w_c), eliminating the
        # flat shelf artifact at the outer hub transition.
        denom_cap = 2.0 * (r_out + r_fil - w_c)
        z_c = ((r_out + r_fil) ** 2 - 2.0 * (u_c ** 2) - w_c ** 2) / denom_cap if denom_cap > 1e-6 else 0.0
        r_cap = r_out - z_c - 0.05  # 0.05 mm inside north pole avoids single-point tangent pinch
        use_sphere_cap = (denom_cap > 1e-6 and z_c < 0.0 and r_cap > r_out + 0.5)
        tw_o = min(r_out - 2.0, float(t_tube[1]) + 0.33 * H)
        third_arm = arm_by_axis.get(w)
        out_signs = [-third_arm["sign"]] if third_arm is not None else [-1, 1]
        for s_out in out_signs:
            ext_w = r_out if use_sphere_cap else tw_o
            lo = np.array(O, dtype=float)
            dims_box = np.zeros(3, dtype=float)
            for ax_i, sg_i, ext_i in ((a1, s1, u_c), (a2, s2, u_c), (w, s_out, ext_w)):
                dims_box[ax_i] = ext_i
                if sg_i < 0:
                    lo[ax_i] -= ext_i
            box_s = cq.Solid.makeBox(
                float(dims_box[0]), float(dims_box[1]), float(dims_box[2]),
                cq.Vector(*lo),
            )
            sph_c = np.array(O, dtype=float)
            sph_c[a1] += s1 * u_c
            sph_c[a2] += s2 * u_c
            sph_c[w] += s_out * w_c
            if use_sphere_cap:
                cap_c = np.array(O, dtype=float)
                cap_c[w] += s_out * z_c
                oc = box_s.intersect(_make_full_sphere(r_cap, cap_c)).cut(_make_full_sphere(r_fil, sph_c))
            else:
                w_dir = np.zeros(3); w_dir[w] = s_out
                cyl_clip = cq.Solid.makeCylinder(
                    float(u_c), float(tw_o), cq.Vector(*O), cq.Vector(*w_dir)
                )
                oc = box_s.intersect(cyl_clip).cut(_make_full_sphere(r_fil, sph_c))
            if oc.Volume() > 1.0:
                corner_solids.append(oc)

    # Inner 3-way corner concave sphere fillet when 3 orthogonal arms + 3 gussets meet
    if len(arm_by_axis) == 3 and len(gussets) == 3:
        H_ref = float(np.median([g["H"] for g in gussets]))
        r_out_ref = float(np.median([a["r_out"] for a in arms]))
        w_c = H_ref + r_fil
        u_c = float(np.sqrt((r_out_ref + r_fil) ** 2 - w_c ** 2))
        lo = np.array(O, dtype=float)
        c_in = np.array(O, dtype=float)
        for ax_i in (0, 1, 2):
            sg_i = arm_by_axis[ax_i]["sign"]
            c_in[ax_i] += sg_i * u_c
            if sg_i < 0:
                lo[ax_i] -= u_c
        inner_box = cq.Solid.makeBox(float(u_c), float(u_c), float(u_c), cq.Vector(*lo))
        ic = inner_box.cut(_make_full_sphere(r_fil, c_in))
        if ic.Volume() > 1.0:
            corner_solids.append(ic)

    return straight_solids + washout_solids + corner_solids


@dedupe_rejection_logs
def recover_component(T, cyls=None, spheres=None, tori=None, skip_fillets=False):
    """Attempt pure-analytic multi-axis tubular-joint recovery on component T.

    Returns (cq.Solid, info_dict) or (None, None).
    """
    import cadquery as cq
    import revolved
    import section_slabs
    from reconstruct import check_manifold

    if not cyls:
        return None, None

    body = section_slabs._mesh_from_triangles(T)
    det = _detect_tube_arms(cyls, body)
    if det is None:
        return None, None
    O, arms = det

    # Build outer tubes + convex hub sphere
    r_out_hub = float(np.median([a["r_out"] for a in arms]))
    hub = None
    for a in arms:
        dvec = np.zeros(3); dvec[a["axis"]] = a["sign"]
        cyl = cq.Solid.makeCylinder(
            float(a["r_out"]), float(a["length"]),
            cq.Vector(*O), cq.Vector(*dvec),
        )
        hub = cyl if hub is None else hub.fuse(cyl)

    # Check if convex hub sphere at O is present
    has_hub_sph = any(
        s.get("orientation") == "convex"
        and float(np.linalg.norm(np.asarray(s["center"], dtype=float) - O)) < 1.5
        and abs(float(s["radius"]) - r_out_hub) < 0.8
        for s in (spheres or [])
    )
    if not has_hub_sph:
        v_world = body["v"] + body["origin"]
        d_org = np.linalg.norm(v_world - O, axis=1)
        has_hub_sph = int(np.count_nonzero(np.abs(d_org - r_out_hub) < 0.3)) >= 40
    if has_hub_sph:
        hub = hub.fuse(_make_full_sphere(r_out_hub, O))

    # Detect planar gussets between pairs of orthogonal arms
    tri_loc, N, areas = section_slabs._face_normals_areas(body)
    tri_centers_world = tri_loc.mean(axis=1) + body["origin"]
    gussets = []
    for i in range(len(arms)):
        for j in range(i + 1, len(arms)):
            if arms[i]["axis"] == arms[j]["axis"]:
                continue
            g = _detect_gusset_for_pair(
                arms[i], arms[j], O, body, N, areas, tri_centers_world, tori
            )
            if g is not None:
                gussets.append(g)

    r_fil = _detect_gusset_fillet_radius(arms, gussets, O, cyls)
    if r_fil is not None:
        r_fil = round(float(r_fil), 4)

    def _assemble_part(skip_tube_fillets, skip_edge_rounds):
        part = hub
        n_edge_skipped = 0
        for g in gussets:
            gs = _make_gusset_solid(g, O)
            if gs is None:
                continue
            gs = _cut_gusset_slots(gs, g, O)
            if skip_edge_rounds:
                n_edge_skipped += 1
            else:
                gs = _round_gusset_edges(gs, g, O)
            part = part.fuse(gs)

        # Detect and fuse concave gusset-to-tube fillets
        n_tube_skipped = 0
        if r_fil is not None:
            if skip_tube_fillets:
                n_tube_skipped = len(gussets)
            else:
                for fs in _build_gusset_fillets(arms, gussets, O, r_fil):
                    part = part.fuse(fs)

        # Cut non-axial / diagonal full-circle through-holes
        n_diag_holes = 0
        r_in_max = max(a["r_in"] for a in arms)
        span_len = 2.0 * body["diag"]
        for c in cyls:
            if c.get("type") not in (None, "cylinder"):
                continue
            ax = np.asarray(c.get("axis", [0, 0, 0]), dtype=float)
            n = float(np.linalg.norm(ax))
            if n < 1e-9:
                continue
            ax = ax / n
            if float(np.max(np.abs(ax))) >= 0.98:
                continue
            rc = float(c.get("radius", 0.0))
            if not (c.get("full_circle") or float(c.get("angle_span_deg", 0.0)) >= 300.0):
                continue
            if not (0.5 < rc < r_in_max):
                continue
            aspan = c.get("axial_span")
            c_pt = np.asarray(c["point"], dtype=float)
            if aspan and len(aspan) == 2 and float(aspan[1]) > float(aspan[0]):
                t0_h = float(aspan[0]) - 2.0
                t1_h = float(aspan[1]) + 2.0
                pt = c_pt + t0_h * ax
                h_len = t1_h - t0_h
            else:
                pt = c_pt - 0.5 * span_len * ax
                h_len = span_len
            part = part.cut(cq.Solid.makeCylinder(rc, h_len, cq.Vector(*pt), cq.Vector(*ax)))
            n_diag_holes += 1

        # Cut coaxial arm bores
        for a in arms:
            dvec = np.zeros(3); dvec[a["axis"]] = a["sign"]
            start = O + a["bore_start"] * dvec
            bore_len = (a["bore_end"] - a["bore_start"]) + 2.0
            if bore_len > 0.5:
                part = part.cut(
                    cq.Solid.makeCylinder(
                        float(a["r_in"]), float(bore_len),
                        cq.Vector(*start), cq.Vector(*dvec),
                    )
                )

        if not isinstance(part, cq.Solid):
            sols = part.Solids()
            if len(sols) != 1:
                if len(sols) > 1:
                    from contour_cleanup import log_rejected_cut
                    log_rejected_cut(cand=part, solids=len(sols))
                return None, None
            part = sols[0]

        # Unify coplanar / co-cylindrical / co-toroidal faces when valid & pure-analytic
        try:
            from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain
            usd = ShapeUpgrade_UnifySameDomain(part.wrapped, True, True, False)
            usd.Build()
            cand_u = cq.Shape(usd.Shape())
            sols_u = cand_u.Solids() if not isinstance(cand_u, cq.Solid) else [cand_u]
            if (
                len(sols_u) == 1
                and sols_u[0].isValid()
                and check_manifold(sols_u[0]) == 0
                and _count_non_analytic_faces(sols_u[0]) == 0
            ):
                part = sols_u[0]
        except Exception:
            pass

        if not part.isValid() or check_manifold(part) != 0:
            return None, None
        if _count_non_analytic_faces(part) > 0:
            return None, None

        cmp = revolved.compare(T, part)
        info = {
            "n_arms": len(arms),
            "n_gussets": len(gussets),
            "r_fillet": r_fil,
            "n_diag_holes": n_diag_holes,
            "compare": cmp,
        }
        if skip_tube_fillets or skip_edge_rounds:
            info["skipped_gusset_tube_fillets"] = n_tube_skipped
            info["skipped_gusset_edge_rounds"] = n_edge_skipped
        return part, info

    if not skip_fillets:
        return _assemble_part(False, False)

    part, info = _assemble_part(True, True)
    if part is not None:
        return part, info
    if r_fil is not None:
        return _assemble_part(True, False)
    return None, None
