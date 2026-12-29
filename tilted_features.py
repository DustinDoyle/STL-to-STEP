"""Data-driven pure-analytic recovery of tilted bay walls, slanted bay chamfers,
and blind-pocket floor fillets on extruded outer-contour solids.

Handles three geometric patterns that single-height outer-contour extrusions
cannot capture directly:
1. Full-height tilted cylindrical bay end-walls (e.g. angled clamp channels)
   bounded between parallel planar walls: restores missing solid material with
   a strictly-interior fill box and cuts the exact tilted channel using
   separate slanted-halfspace prism and clipped-cylinder booleans (avoiding
   coplanar/seam-edge OCCT degeneracies).
2. Planar slanted bay-mouth chamfers adjacent to a vertical jaw wall and an
   end cap: cuts the exact subtractive chamfer wedge.
3. Blind-pocket floor fillets on strictly-interior horizontal faces: measures
   the fillet radius from the source mesh's curved transition ring and applies
   exact analytic rolling-ball fillets (producing CYLINDER/TORUS faces only).

All modifications are gated on manifold validity, single-solid topology,
zero BSpline surfaces, and clean tessellation.
"""

from collections import deque
import math
import numpy as np
import cadquery as cq
from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakePolygon
from OCP.BRepFilletAPI import BRepFilletAPI_MakeFillet
from OCP.BRepPrimAPI import BRepPrimAPI_MakePrism
from OCP.GeomAbs import GeomAbs_BSplineSurface
from OCP.gp import gp_Pnt, gp_Vec
from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain
from scipy.spatial import cKDTree

from contour_cleanup import clean_loop, log_rejected_cut, dedupe_rejection_logs


def _has_bspline(shape):
    for f in shape.Faces():
        if BRepAdaptor_Surface(f.wrapped).GetType() == GeomAbs_BSplineSurface:
            return True
    return False


def _unify_same_domain(shape):
    try:
        usd = ShapeUpgrade_UnifySameDomain(shape.wrapped, True, True, False)
        usd.Build()
        cand = cq.Shape(usd.Shape())
        if cand.isValid() and len(cand.Solids()) == 1:
            return cand
    except Exception:
        pass
    return shape


def _make_axis_box(bounds_lo, bounds_hi):
    dx = float(bounds_hi[0] - bounds_lo[0])
    dy = float(bounds_hi[1] - bounds_lo[1])
    dz = float(bounds_hi[2] - bounds_lo[2])
    if dx <= 1e-6 or dy <= 1e-6 or dz <= 1e-6:
        return None
    return cq.Solid.makeBox(
        dx, dy, dz,
        cq.Vector(float(bounds_lo[0]), float(bounds_lo[1]), float(bounds_lo[2])),
    )


def _make_extruded_poly_3d(pts_2d, s_ax, ax, w_ax, w_lo, w_hi):
    """Build a solid prism from a 2D polygon in (s_ax, ax) extruded along w_ax."""
    poly = BRepBuilderAPI_MakePolygon()
    for s_val, a_val in pts_2d:
        p = [0.0, 0.0, 0.0]
        p[s_ax] = float(s_val)
        p[ax] = float(a_val)
        p[w_ax] = float(w_lo)
        poly.Add(gp_Pnt(p[0], p[1], p[2]))
    poly.Close()
    if not poly.IsDone():
        return None
    face = BRepBuilderAPI_MakeFace(poly.Wire(), True)
    if not face.IsDone():
        return None
    vec = [0.0, 0.0, 0.0]
    vec[w_ax] = float(w_hi - w_lo)
    prism = BRepPrimAPI_MakePrism(face.Face(), gp_Vec(vec[0], vec[1], vec[2]))
    if not prism.IsDone():
        return None
    sh = cq.Shape(prism.Shape())
    if sh.Volume() < 0.0:
        # Reverse polygon winding so prism solid is outward-oriented
        poly2 = BRepBuilderAPI_MakePolygon()
        for s_val, a_val in reversed(pts_2d):
            p = [0.0, 0.0, 0.0]
            p[s_ax] = float(s_val)
            p[ax] = float(a_val)
            p[w_ax] = float(w_lo)
            poly2.Add(gp_Pnt(p[0], p[1], p[2]))
        poly2.Close()
        face2 = BRepBuilderAPI_MakeFace(poly2.Wire(), True)
        prism2 = BRepPrimAPI_MakePrism(face2.Face(), gp_Vec(vec[0], vec[1], vec[2]))
        if not prism2.IsDone():
            return None
        sh = cq.Shape(prism2.Shape())
    return sh


def _cluster_triangles_shared_verts(T, N, indices, min_normal_dot=0.70):
    """Group triangle indices into connected components sharing mesh vertices
    with compatible normals (dot >= min_normal_dot)."""
    if len(indices) == 0:
        return []
    vert_to_tris = {}
    for local_i, tri_i in enumerate(indices):
        for v in T[tri_i]:
            key = (round(float(v[0]), 3), round(float(v[1]), 3), round(float(v[2]), 3))
            vert_to_tris.setdefault(key, []).append(local_i)

    visited = np.zeros(len(indices), dtype=bool)
    clusters = []
    for start in range(len(indices)):
        if visited[start]:
            continue
        q = deque([start])
        visited[start] = True
        comp = []
        while q:
            u = q.popleft()
            tri_u = indices[u]
            nu = N[tri_u]
            comp.append(tri_u)
            for v in T[tri_u]:
                key = (round(float(v[0]), 3), round(float(v[1]), 3), round(float(v[2]), 3))
                for nb in vert_to_tris.get(key, ()):
                    if not visited[nb] and float(np.dot(nu, N[indices[nb]])) >= min_normal_dot:
                        visited[nb] = True
                        q.append(nb)
        clusters.append(np.asarray(comp, dtype=int))
    return clusters


def _snap_to_planar_wall(T, N, areas, w_ax, target_w, s_range, ax_range, tol=1.5):
    """Snap target_w to a dominant planar wall perpendicular to w_ax."""
    cents = T.mean(axis=1)
    s_ax = [j for j in range(3) if j != w_ax][0]
    # Use full-component dominant planar wall near target_w
    m = (np.abs(N[:, w_ax]) > 0.99) & (np.abs(cents[:, w_ax] - target_w) <= tol)
    if not np.any(m):
        return float(target_w)
    # Weighted median / mode of plane coordinate
    ws = cents[m, w_ax]
    ar = areas[m]
    # Bin to 0.05 mm
    bins = np.round(ws * 20.0) / 20.0
    best_w = float(target_w)
    best_area = 0.0
    for b in np.unique(bins):
        bm = bins == b
        a_sum = float(ar[bm].sum())
        if a_sum > best_area:
            best_area = a_sum
            best_w = float(np.average(ws[bm], weights=ar[bm]))
    if best_area >= 50.0:
        return round(best_w, 3)
    return float(target_w)


def _accept_candidate(cand, check_manifold, solid_tessellates):
    if cand is None or not cand.isValid() or len(cand.Solids()) != 1:
        return False
    if check_manifold(cand) != 0:
        return False
    if _has_bspline(cand):
        return False
    if not solid_tessellates(cand):
        return False
    return True


@dedupe_rejection_logs
def recover_tilted_channel_walls(base, T, N, bbox, contour_axis,
                                 check_manifold, solid_tessellates):
    """Detect and recover full-height tilted cylindrical concave bay end-walls."""
    if contour_axis is None or len(T) == 0:
        return base, 0

    ax = int(contour_axis)
    lo = np.asarray(bbox[:3], dtype=float)
    hi = np.asarray(bbox[3:], dtype=float)
    dims = hi - lo
    if dims[ax] <= 1e-3:
        return base, 0

    v0, v1, v2 = T[:, 0], T[:, 1], T[:, 2]
    areas = 0.5 * np.linalg.norm(np.cross(v1 - v0, v2 - v0), axis=1)
    cents = T.mean(axis=1)

    z_lo_part, z_hi_part = float(lo[ax]), float(hi[ax])
    z_mid = 0.5 * (z_lo_part + z_hi_part)
    z_margin = 0.10 * float(dims[ax])

    # Tilted interior triangles (exclude top/bottom rim fillets & chamfers before clustering)
    tilted_mask = (
        (np.abs(N[:, ax]) > 0.15)
        & (np.abs(N[:, ax]) < 0.90)
        & (cents[:, ax] > z_lo_part + z_margin)
        & (cents[:, ax] < z_hi_part - z_margin)
    )
    tilted_idx = np.where(tilted_mask)[0]
    if len(tilted_idx) < 20:
        return base, 0

    clusters = _cluster_triangles_shared_verts(T, N, tilted_idx, min_normal_dot=0.70)

    cyl_specs = []
    for comp in clusters:
        if len(comp) < 20:
            continue
        comp_area = float(areas[comp].sum())
        if comp_area < 200.0:
            continue
        pts_all = T[comp].reshape(-1, 3)
        z_span = float(pts_all[:, ax].max() - pts_all[:, ax].min())
        if z_span < 0.55 * float(dims[ax]):
            continue
        interior = comp

        ns = N[interior]
        pts = T[interior].reshape(-1, 3)

        # Cylinder check: normals must lie in a plane perpendicular to cyl_axis
        _, svals, vh = np.linalg.svd(ns, full_matrices=False)
        if svals[0] < 1e-6 or (svals[2] / svals[0]) > 0.05:
            continue
        cyl_axis = vh[-1]
        if cyl_axis[ax] < 0:
            cyl_axis = -cyl_axis

        # Must be genuinely tilted (10..80 deg from contour_axis)
        tilt_deg = math.degrees(math.acos(max(-1.0, min(1.0, float(cyl_axis[ax])))))
        if not (10.0 <= tilt_deg <= 80.0):
            continue

        # Cylinder axis must lie in one of the coordinate planes (s_ax, ax)
        other_axes = [j for j in range(3) if j != ax]
        a0, a1 = other_axes[0], other_axes[1]
        if abs(cyl_axis[a0]) < 0.05 and abs(cyl_axis[a1]) > 0.15:
            w_ax, s_ax = a0, a1
        elif abs(cyl_axis[a1]) < 0.05 and abs(cyl_axis[a0]) > 0.15:
            w_ax, s_ax = a1, a0
        else:
            continue

        # Snap tiny w_ax noise to 0 so cylinder lies cleanly in the (s_ax, ax) plane
        cyl_axis = cyl_axis.copy()
        cyl_axis[w_ax] = 0.0
        cyl_axis /= np.linalg.norm(cyl_axis)

        # Fit circular cylinder perpendicular to cyl_axis
        u = np.zeros(3, dtype=float)
        u[w_ax] = 1.0
        u = u - np.dot(u, cyl_axis) * cyl_axis
        u /= np.linalg.norm(u)
        v = np.cross(cyl_axis, u)

        pu = pts @ u
        pv = pts @ v
        A = np.column_stack([2.0 * pu, 2.0 * pv, np.ones(len(pts))])
        sol = np.linalg.lstsq(A, pu * pu + pv * pv, rcond=None)[0]
        cu, cv, c_val = float(sol[0]), float(sol[1]), float(sol[2])
        rad_sq = c_val + cu * cu + cv * cv
        if rad_sq <= 9.0:  # R >= 3 mm
            continue
        R = math.sqrt(rad_sq)
        resid = np.abs(np.hypot(pu - cu, pv - cv) - R)
        p95 = float(np.percentile(resid, 95))
        if p95 > max(0.35, 0.02 * R):
            continue

        p_base = cu * u + cv * v
        # Point on cylinder axis at ax = 0
        p0 = p_base - (p_base[ax] / cyl_axis[ax]) * cyl_axis

        # Concavity check: outward mesh normals point TOWARD the cylinder axis
        c_pts = cents[interior]
        t_proj = ((c_pts - p0) @ cyl_axis)[:, None]
        axis_pts = p0 + t_proj * cyl_axis
        to_axis = axis_pts - c_pts
        if float(np.mean(np.sum(ns * to_axis, axis=1))) <= 0.0:
            continue

        # Determine channel interior direction along s_ax
        side_sign = 1.0 if float(np.mean(ns[:, s_ax])) > 0.0 else -1.0

        # Bounding planes along w_ax (snapped to adjacent planar walls)
        w_min_raw = float(pts_all[:, w_ax].min())
        w_max_raw = float(pts_all[:, w_ax].max())
        w_lo = _snap_to_planar_wall(T, N, areas, w_ax, w_min_raw, None, None)
        w_hi = _snap_to_planar_wall(T, N, areas, w_ax, w_max_raw, None, None)
        if w_hi - w_lo < 1.0 * R:
            continue

        cyl_specs.append({
            "p0": p0,
            "cyl_axis": cyl_axis,
            "R": R,
            "s_ax": s_ax,
            "w_ax": w_ax,
            "side_sign": side_sign,
            "w_lo": w_lo,
            "w_hi": w_hi,
        })

    if not cyl_specs:
        return base, 0

    cur = base
    n_applied = 0
    for spec in cyl_specs:
        p0 = spec["p0"]
        cyl_axis = spec["cyl_axis"]
        R = spec["R"]
        s_ax = spec["s_ax"]
        w_ax = spec["w_ax"]
        side_sign = spec["side_sign"]
        w_lo = spec["w_lo"]
        w_hi = spec["w_hi"]

        slope_s = float(cyl_axis[s_ax] / cyl_axis[ax])
        s_axis_lo = float(p0[s_ax] + (z_lo_part - p0[ax]) * slope_s)
        s_axis_hi = float(p0[s_ax] + (z_hi_part - p0[ax]) * slope_s)
        s_axis_mid = float(p0[s_ax] + (z_mid - p0[ax]) * slope_s)

        # Apex of cylinder along s_ax at mid-height (guaranteed inside base solid!)
        r_proj_s = R / max(abs(float(cyl_axis[ax])), 0.2)
        s_mid_apex = s_axis_mid - side_sign * r_proj_s
        s_far = 0.5 * float(lo[s_ax] + hi[s_ax])

        # Strictly-interior fill box covering the missing solid where channel narrows
        s_back = s_mid_apex - side_sign * 2.0
        s_front_end = (max(s_axis_lo, s_axis_hi) + 2.0) if side_sign > 0 else (min(s_axis_lo, s_axis_hi) - 2.0)
        fill_lo = [0.0, 0.0, 0.0]
        fill_hi = [0.0, 0.0, 0.0]
        fill_lo[s_ax] = min(s_back, s_front_end)
        fill_hi[s_ax] = max(s_back, s_front_end)
        fill_lo[w_ax] = w_lo
        fill_hi[w_ax] = w_hi
        fill_lo[ax] = z_lo_part
        fill_hi[ax] = z_hi_part
        fill_box = _make_axis_box(fill_lo, fill_hi)
        if fill_box is None:
            continue

        # Slab clipping tool along w_ax = [w_lo, w_hi] and ax = [z_lo - 5, z_hi + 5]
        z_pad = max(5.0, 0.1 * float(dims[ax]))
        slab_lo = [0.0, 0.0, 0.0]
        slab_hi = [0.0, 0.0, 0.0]
        slab_lo[s_ax] = float(lo[s_ax] - 20.0)
        slab_hi[s_ax] = float(hi[s_ax] + 20.0)
        slab_lo[w_ax] = w_lo
        slab_hi[w_ax] = w_hi
        slab_lo[ax] = z_lo_part - z_pad
        slab_hi[ax] = z_hi_part + z_pad
        slab = _make_axis_box(slab_lo, slab_hi)

        # Slanted half-space prism on the channel-interior side of cylinder axis
        z_c_lo = z_lo_part - z_pad
        z_c_hi = z_hi_part + z_pad
        s_c_lo = float(p0[s_ax] + (z_c_lo - p0[ax]) * slope_s)
        s_c_hi = float(p0[s_ax] + (z_c_hi - p0[ax]) * slope_s)
        if side_sign > 0:
            poly_pts = [(s_c_lo, z_c_lo), (s_far, z_c_lo), (s_far, z_c_hi), (s_c_hi, z_c_hi)]
        else:
            poly_pts = [(s_far, z_c_lo), (s_c_lo, z_c_lo), (s_c_hi, z_c_hi), (s_far, z_c_hi)]
        poly_pts = clean_loop(poly_pts)
        hs_prism = _make_extruded_poly_3d(poly_pts, s_ax, ax, w_ax, w_lo, w_hi)
        hs_prism_wide = _make_extruded_poly_3d(
            poly_pts, s_ax, ax, w_ax, w_lo - 1.0, w_hi + 1.0
        )

        # Clipped tilted cylinder
        cyl_len = max(160.0, 3.0 * float(dims[ax]))
        p_mid_cyl = p0 + ((z_mid - p0[ax]) / cyl_axis[ax]) * cyl_axis
        cyl_raw = cq.Solid.makeCylinder(
            R, cyl_len,
            cq.Vector(*(p_mid_cyl - cyl_axis * (0.5 * cyl_len))),
            cq.Vector(*cyl_axis),
        )
        cyl_clipped = cyl_raw.intersect(slab)

        if hs_prism is None or hs_prism_wide is None or cyl_clipped is None:
            continue

        try:
            # Non-coplanar cut on fill_box (using unclipped cylinder & wider prism)
            fill_only = fill_box.cut(cyl_raw).cut(hs_prism_wide)
            cand = cur.cut(cyl_clipped, tol=1e-3).cut(hs_prism, tol=1e-3).fuse(fill_only)
            if cand is not None and len(cand.Solids()) > 1:
                log_rejected_cut(axis=w_ax, span=(w_lo, w_hi), poly=poly_pts,
                                 base=cur, cand=cand, solids=len(cand.Solids()))
            if _accept_candidate(cand, check_manifold, solid_tessellates):
                cur = cand
                n_applied += 1
        except Exception:
            continue

    if n_applied > 0:
        unified = _unify_same_domain(cur)
        if _accept_candidate(unified, check_manifold, solid_tessellates):
            cur = unified
    return cur, n_applied


@dedupe_rejection_logs
def recover_slanted_bay_chamfers(base, T, N, bbox, contour_axis,
                                 check_manifold, solid_tessellates):
    """Detect and cut planar slanted chamfers on outer-contour bay jaws."""
    if contour_axis is None or len(T) == 0:
        return base, 0

    ax = int(contour_axis)
    lo = np.asarray(bbox[:3], dtype=float)
    hi = np.asarray(bbox[3:], dtype=float)
    dims = hi - lo
    if dims[ax] <= 1e-3:
        return base, 0

    v0, v1, v2 = T[:, 0], T[:, 1], T[:, 2]
    areas = 0.5 * np.linalg.norm(np.cross(v1 - v0, v2 - v0), axis=1)
    cents = T.mean(axis=1)

    other_axes = [j for j in range(3) if j != ax]
    cur = base
    n_applied = 0

    for s_ax, w_ax in ((other_axes[0], other_axes[1]), (other_axes[1], other_axes[0])):
        # Candidate planar slanted faces aligned with w_ax (|N[w_ax]| < 0.05)
        m = (
            (np.abs(N[:, w_ax]) < 0.05)
            & (np.abs(N[:, s_ax]) > 0.35)
            & (np.abs(N[:, ax]) > 0.35)
            & (np.abs(N[:, ax]) < 0.90)
        )
        idx = np.where(m)[0]
        if len(idx) < 2:
            continue

        clusters = _cluster_triangles_shared_verts(T, N, idx, min_normal_dot=0.9995)
        for comp in clusters:
            comp_area = float(areas[comp].sum())
            if comp_area < 20.0:
                continue
            pts = T[comp].reshape(-1, 3)
            z_min = float(pts[:, ax].min())
            z_max = float(pts[:, ax].max())
            z_span = z_max - z_min
            if z_span < 0.10 * float(dims[ax]) or z_span > 0.55 * float(dims[ax]):
                continue

            # Must touch one end cap (lo or hi)
            touches_lo = abs(z_min - float(lo[ax])) <= 1.5
            touches_hi = abs(z_max - float(hi[ax])) <= 1.5
            if touches_lo == touches_hi:
                continue

            # Fit plane and verify planarity
            mu = pts.mean(axis=0)
            _, _, vh = np.linalg.svd(pts - mu, full_matrices=False)
            n_fit = vh[-1]
            # Orient n_fit to match average mesh normal
            if float(np.dot(n_fit, N[comp].mean(axis=0))) < 0:
                n_fit = -n_fit
            resid = np.abs((pts - mu) @ n_fit)
            if float(np.percentile(resid, 95)) > 0.45:
                continue
            if abs(float(n_fit[w_ax])) > 0.05 or abs(float(n_fit[s_ax])) < 0.35 or abs(float(n_fit[ax])) < 0.35:
                continue

            side_sign = 1.0 if float(n_fit[s_ax]) > 0.0 else -1.0
            d_plane = float(np.dot(n_fit, mu))

            w_lo = _snap_to_planar_wall(T, N, areas, w_ax, float(pts[:, w_ax].min()), None, None, tol=1.5)
            w_hi = _snap_to_planar_wall(T, N, areas, w_ax, float(pts[:, w_ax].max()), None, None, tol=1.5)
            if w_hi - w_lo < 1.0:
                continue

            # Find adjacent vertical wall along s_ax in the same w_ax band
            s_end = float(pts[:, s_ax].max() if side_sign > 0 else pts[:, s_ax].min())
            m_vw = (
                (N[:, s_ax] * side_sign > 0.99)
                & (cents[:, w_ax] >= w_lo - 0.5)
                & (cents[:, w_ax] <= w_hi + 0.5)
                & (np.abs(cents[:, s_ax] - s_end) <= 6.0)
            )
            if not np.any(m_vw):
                continue
            s_wall = float(np.average(cents[m_vw, s_ax], weights=areas[m_vw]))

            # Intersect plane with z_cap and s_wall
            z_cap = float(lo[ax]) - 0.3 if touches_lo else float(hi[ax]) + 0.3
            s_cap = (d_plane - n_fit[ax] * z_cap) / n_fit[s_ax]
            z_wall = (d_plane - n_fit[s_ax] * s_wall) / n_fit[ax]
            if touches_lo and not (lo[ax] < z_wall < hi[ax]):
                continue
            if touches_hi and not (lo[ax] < z_wall < hi[ax]):
                continue

            # Subtractive wedge on the channel side of the chamfer plane
            s_in = s_wall + side_sign * 2.0
            poly_pts = [(s_cap, z_cap), (s_in, z_cap), (s_in, z_wall), (s_wall, z_wall)]
            if side_sign < 0:
                poly_pts = list(reversed(poly_pts))

            # Extend w_lo/w_hi slightly only on open sides
            w_pad_lo = 0.5 if abs(w_lo - float(lo[w_ax])) < 1.0 else 0.1
            w_pad_hi = 0.5 if abs(w_hi - float(hi[w_ax])) < 1.0 else 0.1
            poly_pts = clean_loop(poly_pts)
            wedge = _make_extruded_poly_3d(
                poly_pts, s_ax, ax, w_ax, w_lo - w_pad_lo, w_hi + w_pad_hi
            )
            if wedge is None:
                continue
            try:
                cand = cur.cut(wedge)
                if cand is not None and len(cand.Solids()) > 1:
                    log_rejected_cut(axis=w_ax, span=(w_lo, w_hi), poly=poly_pts,
                                     base=cur, cand=cand, solids=len(cand.Solids()))
                if (cand.Volume() < cur.Volume() - 1.0
                        and _accept_candidate(cand, check_manifold, solid_tessellates)):
                    cur = cand
                    n_applied += 1
            except Exception:
                continue

    return cur, n_applied


def recover_pocket_floor_fillets(base, T, N, bbox, contour_axis,
                                 check_manifold, solid_tessellates):
    """Detect and apply analytic rolling-ball fillets on blind-pocket floor wires."""
    if contour_axis is None or len(T) == 0:
        return base, 0

    ax = int(contour_axis)
    lo = np.asarray(bbox[:3], dtype=float)
    hi = np.asarray(bbox[3:], dtype=float)
    dims = hi - lo
    if dims[ax] <= 4.0:
        return base, 0

    cents = T.mean(axis=1)
    # Curved fillet triangles (neither horizontal nor vertical)
    fil_mask = (np.abs(N[:, ax]) > 0.15) & (np.abs(N[:, ax]) < 0.95)
    if not np.any(fil_mask):
        return base, 0
    fil_cents = cents[fil_mask]
    fil_nz = np.abs(N[fil_mask, ax])
    fil_tree = cKDTree(fil_cents)

    # Find strictly-interior horizontal planar faces (blind pocket floors)
    floor_specs = []
    for f in base.Faces():
        if f.geomType() != "PLANE" or f.Area() < 25.0:
            continue
        fn = f.normalAt()
        n_vec = (fn.x, fn.y, fn.z)
        if abs(n_vec[ax]) < 0.99:
            continue
        bb = f.BoundingBox()
        z_f = 0.5 * ((bb.xmin, bb.ymin, bb.zmin)[ax] + (bb.xmax, bb.ymax, bb.zmax)[ax])
        if not (lo[ax] + 1.0 < z_f < hi[ax] - 1.0):
            continue
        n_sign = 1.0 if n_vec[ax] > 0.0 else -1.0

        # Sample points along outerWire()
        ow = f.outerWire()
        edges = ow.Edges()
        if not edges:
            continue
        sample_pts = []
        for e in edges:
            elen = max(float(e.Length()), 1e-3)
            n_s = max(3, min(20, int(elen / 5.0)))
            for k in range(n_s):
                u = (k + 0.5) / n_s
                p = e.positionAt(u)
                sample_pts.append([p.x, p.y, p.z])
        sample_pts = np.asarray(sample_pts, dtype=float)

        # Query curved triangles near the wire in the pocket interior direction
        hits = 0
        dz_vals = []
        nz_vals = []
        search_r = min(6.0, 0.25 * float(dims[ax]))
        for pt in sample_pts:
            nbs = fil_tree.query_ball_point(pt, search_r)
            if not nbs:
                continue
            nb_pts = fil_cents[nbs]
            dz = (nb_pts[:, ax] - z_f) * n_sign
            valid_nb = (dz > 0.05) & (dz < search_r)
            if np.any(valid_nb):
                hits += 1
                dz_vals.extend(dz[valid_nb].tolist())
                nz_vals.extend(fil_nz[np.asarray(nbs)[valid_nb]].tolist())

        coverage = hits / max(len(sample_pts), 1)
        if coverage < 0.65 or len(dz_vals) < 10:
            continue
        # Confirm round fillet (range of |Nz|), not a single flat chamfer
        nz_arr = np.asarray(nz_vals, dtype=float)
        if float(np.percentile(nz_arr, 85) - np.percentile(nz_arr, 15)) < 0.25:
            continue

        # Estimate fillet radius from 98th percentile of dz (rounded to 0.05 mm)
        r_est = float(np.percentile(dz_vals, 98))
        r_est = round(r_est * 20.0) / 20.0
        max_r = min(15.0, 0.35 * float(dims[ax]))
        if not (0.30 <= r_est <= max_r):
            continue
        floor_specs.append((edges, r_est))

    if not floor_specs:
        return base, 0

    # Apply per-floor so one unsupported wire cannot block other valid pocket floors
    cur = base
    n_applied = 0
    for f_idx in range(len(floor_specs)):
        _, r_est = floor_specs[f_idx]
        # Re-match target face on current solid by center & area
        target_edges = None
        if n_applied == 0:
            target_edges = floor_specs[f_idx][0]
        else:
            ref_edges = floor_specs[f_idx][0]
            ref_pts = np.array([[e.Center().x, e.Center().y, e.Center().z] for e in ref_edges])
            ref_c = ref_pts.mean(axis=0)
            for cf in cur.Faces():
                if cf.geomType() != "PLANE" or cf.Area() < 25.0:
                    continue
                ow = cf.outerWire()
                ces = ow.Edges()
                if len(ces) != len(ref_edges):
                    continue
                c_pts = np.array([[e.Center().x, e.Center().y, e.Center().z] for e in ces])
                if float(np.linalg.norm(c_pts.mean(axis=0) - ref_c)) < 1.0:
                    target_edges = ces
                    break
        if not target_edges:
            continue
        try:
            mk = BRepFilletAPI_MakeFillet(cur.wrapped)
            for e in target_edges:
                mk.Add(r_est, e.wrapped)
            mk.Build()
            if not mk.IsDone():
                continue
            cand = cq.Shape(mk.Shape())
            if _accept_candidate(cand, check_manifold, solid_tessellates):
                cur = cand
                n_applied += 1
        except Exception:
            continue
    return cur, n_applied


def recover_tilted_and_floor_features(base, faces, comp_fids, bbox, contour_axis,
                                      component_triangles_fn, check_manifold,
                                      solid_tessellates):
    """Run all three data-driven pure-analytic passes on an outer-contour solid."""
    if contour_axis is None or bbox is None or comp_fids is None or len(comp_fids) == 0:
        return base, {}
    data = component_triangles_fn(faces, comp_fids)
    if data is None:
        return base, {}
    T, N = data
    stats = {}

    base, n_tc = recover_tilted_channel_walls(
        base, T, N, bbox, contour_axis, check_manifold, solid_tessellates
    )
    if n_tc:
        stats["tilted_channels"] = n_tc

    base, n_sc = recover_slanted_bay_chamfers(
        base, T, N, bbox, contour_axis, check_manifold, solid_tessellates
    )
    if n_sc:
        stats["slanted_chamfers"] = n_sc

    base, n_pf = recover_pocket_floor_fillets(
        base, T, N, bbox, contour_axis, check_manifold, solid_tessellates
    )
    if n_pf:
        stats["pocket_floor_fillets"] = n_pf

    return base, stats
