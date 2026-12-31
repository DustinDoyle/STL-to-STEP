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
import os
import tempfile
from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakePolygon
from OCP.BRepFilletAPI import BRepFilletAPI_MakeFillet
from OCP.BRepGProp import BRepGProp_Face
from OCP.BRepPrimAPI import BRepPrimAPI_MakePrism
from OCP.BRepTools import BRepTools_WireExplorer
from OCP.GeomAbs import (
    GeomAbs_BezierSurface,
    GeomAbs_BSplineSurface,
    GeomAbs_Circle,
    GeomAbs_Cylinder,
    GeomAbs_Line,
    GeomAbs_Plane,
    GeomAbs_Torus,
)
from OCP.ShapeAnalysis import ShapeAnalysis_Surface
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
from OCP.TopExp import TopExp, TopExp_Explorer
from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape
from OCP.TopoDS import TopoDS
from OCP.gp import gp_Pnt, gp_Vec
from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain
from scipy.spatial import cKDTree

from contour_cleanup import clean_loop, log_rejected_cut, dedupe_rejection_logs


def _has_bspline(shape):
    for f in shape.Faces():
        st = BRepAdaptor_Surface(f.wrapped).GetType()
        if st in (GeomAbs_BSplineSurface, GeomAbs_BezierSurface):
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


def _solid_euler(shape):
    import fidelity
    try:
        return int(fidelity._solid_body(shape)["euler"])
    except Exception:
        return None


def _local_rim_deviation(shape, wire_pts, T_mesh, band_r):
    """Return (median, p95, max) out->in distance on solid vertices near wire_pts."""
    import fidelity
    try:
        body = fidelity._solid_body(shape)
    except Exception:
        return None
    sv = body["v"]
    if len(sv) == 0 or len(wire_pts) == 0:
        return None
    wtree = cKDTree(wire_pts)
    d_w, _ = wtree.query(sv)
    near_sv = sv[d_w <= band_r]
    if len(near_sv) == 0:
        return None
    # Build local triangle subset around wire_pts for fast exact distance
    tc = T_mesh.mean(axis=1)
    dt, _ = wtree.query(tc)
    local_T = T_mesh[dt <= band_r + 4.0]
    if len(local_T) == 0:
        return None
    v_flat = local_T.reshape(-1, 3)
    f_idx = np.arange(len(v_flat), dtype=np.int64).reshape(-1, 3)
    local_body = fidelity._body(v_flat, f_idx)
    dists = fidelity._distances(near_sv, local_body)
    return float(np.median(dists)), float(np.percentile(dists, 95)), float(np.max(dists))


def _rim_source_fit_ok(before, after, wire_pts, T_mesh, band_r):
    """True unless source vertices near the edge end up farther from the solid.

    `_local_rim_deviation` samples only output vertices, which are sparse on
    long straight fillets. This is the source->output direction, and rejects a
    fillet whose radius does not match the mesh.
    """
    import fidelity
    pts = np.unique(np.round(T_mesh.reshape(-1, 3), 6), axis=0)
    d_w, _ = cKDTree(wire_pts).query(pts)
    pts = pts[d_w <= band_r]
    if len(pts) == 0:
        return True
    d_before = fidelity._distances(pts, fidelity._solid_body(before))
    d_after = fidelity._distances(pts, fidelity._solid_body(after))
    return float(np.mean(d_after)) <= float(np.mean(d_before)) + 1e-3


def _edge_outward_normal_on_face(edge_wrapped, face_wrapped, mid_pt):
    """Return outward unit normal of face_wrapped at mid_pt (respecting orientation)."""
    try:
        surf = BRepAdaptor_Surface(face_wrapped)
        sas = ShapeAnalysis_Surface(surf.Surface().Surface())
        uv = sas.ValueOfUV(gp_Pnt(float(mid_pt[0]), float(mid_pt[1]), float(mid_pt[2])), 1e-4)
        gp_face = BRepGProp_Face(face_wrapped)
        p_out = gp_Pnt()
        v_out = gp_Vec()
        gp_face.Normal(uv.X(), uv.Y(), p_out, v_out)
        n = np.array([v_out.X(), v_out.Y(), v_out.Z()], dtype=float)
        ln = float(np.linalg.norm(n))
        if ln > 1e-12:
            return n / ln
    except Exception:
        pass
    return None


def _find_cap_face(solid, ax, z_target, area_min=25.0):
    best = None
    best_area = 0.0
    for f in solid.Faces():
        if f.geomType() != "PLANE":
            continue
        ar = float(f.Area())
        if ar < area_min:
            continue
        fn = f.normalAt()
        if abs((fn.x, fn.y, fn.z)[ax]) < 0.99:
            continue
        fbb = f.BoundingBox()
        z_f = 0.5 * ((fbb.xmin, fbb.ymin, fbb.zmin)[ax] + (fbb.xmax, fbb.ymax, fbb.zmax)[ax])
        if abs(z_f - z_target) < 0.15 and ar > best_area:
            best = f
            best_area = ar
    return best


def _match_edges_on_cap(cap_face, target_specs, tol=0.5):
    """Re-find edges on cap_face matching (midpoint, length) specs."""
    all_edges = []
    for w in cap_face.Wires():
        all_edges.extend(w.Edges())
    matched = []
    used = set()
    for mid, elen in target_specs:
        best_i = None
        best_d = tol
        for i, e in enumerate(all_edges):
            if i in used:
                continue
            ec = e.Center()
            d = math.sqrt((ec.x - mid[0]) ** 2 + (ec.y - mid[1]) ** 2 + (ec.z - mid[2]) ** 2)
            if d < best_d and abs(float(e.Length()) - elen) <= max(tol, 0.25 * elen):
                best_d = d
                best_i = i
        if best_i is not None:
            used.add(best_i)
            matched.append(all_edges[best_i])
    return matched


def _partition_analytic_chains(edges, r_wire):
    """Group LINE/CIRCLE edges of length >= max(0.5, 0.5*r_wire) into contiguous chains."""
    min_len = max(0.5, 0.5 * r_wire)
    keep = []
    for idx, e in enumerate(edges):
        ct = BRepAdaptor_Curve(e.wrapped).GetType()
        if ct in (GeomAbs_Line, GeomAbs_Circle) and float(e.Length()) >= min_len:
            p0 = e.startPoint()
            p1 = e.endPoint()
            keep.append((idx, e, np.array([p0.x, p0.y, p0.z]), np.array([p1.x, p1.y, p1.z])))
    if not keep:
        return []
    n = len(keep)
    adj = [[] for _ in range(n)]
    for i in range(n):
        for j in range(i + 1, n):
            dmin = min(
                float(np.linalg.norm(keep[i][2] - keep[j][2])),
                float(np.linalg.norm(keep[i][2] - keep[j][3])),
                float(np.linalg.norm(keep[i][3] - keep[j][2])),
                float(np.linalg.norm(keep[i][3] - keep[j][3])),
            )
            if dmin < 0.05:
                adj[i].append(j)
                adj[j].append(i)
    seen = set()
    chains = []
    for i in range(n):
        if i in seen:
            continue
        comp = []
        q = deque([i])
        seen.add(i)
        while q:
            u = q.popleft()
            comp.append(keep[u][1])
            for v in adj[u]:
                if v not in seen:
                    seen.add(v)
                    q.append(v)
        chains.append(comp)
    chains.sort(key=lambda ch: sum(float(e.Length()) for e in ch), reverse=True)
    return chains


def _recover_cap_rim_edges(base, T, N, bbox, contour_axis,
                            check_manifold, solid_tessellates):
    """Detect and apply pure-analytic rolling-ball fillets along outer/inner cap wires.

    Walks every wire on planar cap faces (top and bottom along contour_axis),
    checks the source mesh's curved transition band along sharp edges to confirm
    a true circular fillet (rejecting sharp edges and flat chamfers) and fit its
    radius R = dz / (1 - n_dot), then applies OCCT BRepFilletAPI_MakeFillet with
    full-wire -> contiguous analytic chain -> individual edge fallback.
    Every accepted fillet is gated on single valid manifold solid, zero B-spline/
    Bezier surfaces, unchanged Euler characteristic, and improved local rim deviation.
    """
    if contour_axis is None or len(T) == 0:
        return base, 0
    if os.environ.get("CADREV_CAP_RIM_FILLETS", "1") == "0":
        return base, 0

    ax = int(contour_axis)
    lo = np.asarray(bbox[:3], dtype=float)
    hi = np.asarray(bbox[3:], dtype=float)
    dims = hi - lo
    if dims[ax] <= 3.0:
        return base, 0

    u_ax, v_ax = [j for j in range(3) if j != ax]
    cents = T.mean(axis=1)
    max_search_r = min(10.0, 0.35 * float(dims[ax]))

    # Find planar cap faces sitting on the outer bbox ends along contour_axis
    cap_targets = []
    for f in base.Faces():
        if f.geomType() != "PLANE" or float(f.Area()) < 25.0:
            continue
        fn = f.normalAt()
        n_vec = (fn.x, fn.y, fn.z)
        if abs(n_vec[ax]) < 0.99:
            continue
        fbb = f.BoundingBox()
        z_f = 0.5 * ((fbb.xmin, fbb.ymin, fbb.zmin)[ax] + (fbb.xmax, fbb.ymax, fbb.zmax)[ax])
        if abs(z_f - hi[ax]) < 0.5 and n_vec[ax] > 0.0:
            cap_targets.append((z_f, 1.0))
        elif abs(z_f - lo[ax]) < 0.5 and n_vec[ax] < 0.0:
            cap_targets.append((z_f, -1.0))

    if not cap_targets:
        return base, 0

    cur = base
    base_euler = _solid_euler(cur)
    n_applied = 0
    deferred_line_cuts = []

    for z_f, n_cap_sign in cap_targets:
        cap_face = _find_cap_face(cur, ax, z_f)
        if cap_face is None:
            continue

        # Pre-filter curved transition triangles tilting toward this cap
        n_dot_all = N[:, ax] * n_cap_sign
        dz_all = (z_f - cents[:, ax]) * n_cap_sign
        curv_mask = (n_dot_all > 0.02) & (n_dot_all < 0.96) & (dz_all > 0.02) & (dz_all < max_search_r)
        if int(np.count_nonzero(curv_mask)) < 12:
            continue
        curv_fids = np.flatnonzero(curv_mask)
        curv_cents = cents[curv_fids]
        curv_ndot = n_dot_all[curv_fids]
        curv_dz = dz_all[curv_fids]
        curv_vmax_dz = ((z_f - T[curv_fids, :, ax]) * n_cap_sign).max(axis=1)
        curv_tree = cKDTree(curv_cents)

        # Map edges to adjacent faces on current solid
        ef_map = TopTools_IndexedDataMapOfShapeListOfShape()
        TopExp.MapShapesAndAncestors_s(cur.wrapped, TopAbs_EDGE, TopAbs_FACE, ef_map)
        n_cap = np.zeros(3, dtype=float)
        n_cap[ax] = n_cap_sign

        # Sort wires: inner wires first (smaller perimeter), outer wire last
        wires = list(cap_face.Wires())
        wires.sort(key=lambda w: sum(float(e.Length()) for e in w.Edges()))

        wire_plans = []
        other_plans = []
        for w in wires:
            edges = list(w.Edges())
            if not edges:
                continue
            sharp_edges = []
            for e in edges:
                if not ef_map.Contains(e.wrapped):
                    continue
                flist = ef_map.FindFromKey(e.wrapped)
                adj_face = None
                for ff_shape in flist:
                    ff = TopoDS.Face_s(ff_shape)
                    if not ff.IsSame(cap_face.wrapped):
                        adj_face = ff
                        break
                if adj_face is None:
                    continue
                ec = e.Center()
                n_adj = _edge_outward_normal_on_face(e.wrapped, adj_face, (ec.x, ec.y, ec.z))
                if n_adj is None:
                    continue
                dot_na = float(np.dot(n_cap, n_adj))
                # Skip already-tangent (filleted) edges (dot > 0.85 -> < 32 deg)
                if dot_na > 0.85 or dot_na < -0.5:
                    continue
                sharp_edges.append((e, max(0.0, dot_na)))

            if not sharp_edges:
                continue

            # Measure fillet evidence per sharp edge
            search_r = min(4.5, 0.25 * float(dims[ax]))
            edge_r = {}
            edge_pts_map = {}
            short_supported = set()
            for ei, (e, adj_ndot) in enumerate(sharp_edges):
                elen = max(float(e.Length()), 1e-3)
                n_s = max(3, min(30, int(elen / 3.0) + 1))
                spts = []
                for k in range(n_s):
                    p = e.positionAt((k + 0.5) / n_s)
                    spts.append([p.x, p.y, p.z])
                spts = np.asarray(spts, dtype=float)
                edge_pts_map[ei] = spts

                hits = 0
                nd_vals = []
                dz_vals = []
                vdz_vals = []
                for pt in spts:
                    nbs = curv_tree.query_ball_point(pt, search_r)
                    if not nbs:
                        continue
                    nb_idx = np.asarray(nbs, dtype=np.int64)
                    d_xy = np.hypot(curv_cents[nb_idx, u_ax] - pt[u_ax],
                                    curv_cents[nb_idx, v_ax] - pt[v_ax])
                    nd_nb = curv_ndot[nb_idx]
                    dz_nb = curv_dz[nb_idx]
                    r_nb = dz_nb / np.maximum(1.0 - nd_nb, 1e-4)
                    ok_nb = (r_nb >= 0.20) & (r_nb <= max_search_r) & (d_xy <= 1.35 * r_nb + 0.5)
                    if np.any(ok_nb):
                        hits += 1
                        nd_vals.extend(nd_nb[ok_nb].tolist())
                        dz_vals.extend(dz_nb[ok_nb].tolist())
                        vdz_vals.extend(curv_vmax_dz[nb_idx[ok_nb]].tolist())

                cov = hits / float(n_s)
                if hits > 0 and elen < 3.0:
                    short_supported.add(ei)
                if cov < 0.50 or len(nd_vals) < 6:
                    continue
                nd_arr = np.asarray(nd_vals, dtype=float)
                dz_arr = np.asarray(dz_vals, dtype=float)
                vdz_arr = np.asarray(vdz_vals, dtype=float)
                # Confirm round fillet (spread of n_dot), rejecting flat chamfers
                if float(np.percentile(nd_arr, 85) - np.percentile(nd_arr, 15)) < 0.25:
                    continue
                # Vertex-depth radius estimate (immune to centroid chordal bias):
                # exact for vertical walls (adj_ndot=0) and tapered cones (adj_ndot=sin(alpha))
                r_est = float(np.percentile(vdz_arr, 98)) / max(1.0 - adj_ndot, 0.2)
                if not (0.25 <= r_est <= min(10.0, 0.30 * float(dims[ax]))):
                    continue
                # Circular-arc residual check: dz should match r_est * (1 - n_dot)
                # A nearby larger fillet can own the depth percentile. When the
                # typical triangle implies a clearly different radius, use that.
                r_med = float(np.median(dz_arr / np.maximum(1.0 - nd_arr, 1e-4)))
                if adj_ndot < 0.05 and abs(r_med - r_est) > 0.25 * r_est:
                    r_est = round(r_med * 20.0) / 20.0
                    if not (0.25 <= r_est <= min(10.0, 0.30 * float(dims[ax]))):
                        continue
                arc_err = float(np.median(np.abs(dz_arr - r_est * (1.0 - nd_arr)))) / r_est
                if arc_err > 0.18:
                    continue
                edge_r[ei] = r_est

            if not edge_r:
                continue

            # Length-weighted median radius across supported edges of this wire
            r_pairs = sorted((r_val, float(sharp_edges[ei][0].Length())) for ei, r_val in edge_r.items())
            tot_w = sum(w_len for _, w_len in r_pairs)
            acc_w = 0.0
            r_wire = r_pairs[0][0]
            for r_val, w_len in r_pairs:
                acc_w += w_len
                if acc_w >= 0.5 * tot_w:
                    r_wire = r_val
                    break
            r_wire = round(r_wire * 20.0) / 20.0
            if not (0.25 <= r_wire <= min(10.0, 0.30 * float(dims[ax]))):
                continue

            # Select edges consistent with r_wire (plus short bridged edges with curved support)
            r_tol = max(0.25, 0.25 * r_wire)
            sel_edges = []
            sel_pts = []
            for ei, (e, _) in enumerate(sharp_edges):
                if ei in edge_r and abs(edge_r[ei] - r_wire) <= r_tol:
                    sel_edges.append(e)
                    sel_pts.append(edge_pts_map[ei])
                elif ei in short_supported and float(e.Length()) < 3.0 * r_wire:
                    sel_edges.append(e)
                    sel_pts.append(edge_pts_map[ei])

            if not sel_edges:
                continue
            if sum(float(e.Length()) for e in sel_edges) < max(3.0, 2.0 * r_wire):
                continue
            specs = [((e.Center().x, e.Center().y, e.Center().z), float(e.Length())) for e in sel_edges]
            wire_plans.append((r_wire, specs, np.vstack(sel_pts), 0.5))

            # Long edges on the same wire can carry a different radius
            for ei, r_val in edge_r.items():
                if abs(r_val - r_wire) <= r_tol:
                    continue
                e = sharp_edges[ei][0]
                r_own = round(r_val * 20.0) / 20.0
                if r_own < 0.25 or float(e.Length()) < max(3.0, 2.0 * r_own):
                    continue
                other_plans.append((
                    r_own,
                    [((e.Center().x, e.Center().y, e.Center().z), float(e.Length()))],
                    edge_pts_map[ei],
                    # fillets on neighboring edges trim this one and shift its center
                    max(0.5, 0.6 * r_wire)))

        # Execute wire plans sequentially, re-matching edges on cur each time
        for r_wire, specs, wire_pts, match_tol in wire_plans + other_plans:
            cap_now = _find_cap_face(cur, ax, z_f)
            if cap_now is None:
                break
            matched = _match_edges_on_cap(cap_now, specs, tol=match_tol)
            if not matched:
                continue

            band_r = max(2.0, r_wire + 1.5)

            def _try_edge_set(solid_in, edge_list, r_val, pts_check):
                if not edge_list:
                    return solid_in, False
                try:
                    mk = BRepFilletAPI_MakeFillet(solid_in.wrapped)
                    for ee in edge_list:
                        mk.Add(r_val, ee.wrapped)
                    mk.Build()
                    if not mk.IsDone():
                        return solid_in, False
                    cand = cq.Shape(mk.Shape())
                    if not _accept_candidate(cand, check_manifold, solid_tessellates):
                        return solid_in, False
                    if base_euler is not None:
                        ce = _solid_euler(cand)
                        if ce is None or ce != base_euler:
                            return solid_in, False
                    db = _local_rim_deviation(solid_in, pts_check, T, band_r)
                    da = _local_rim_deviation(cand, pts_check, T, band_r)
                    if db is not None and da is not None:
                        # Require local rim deviation (median or p95) to strictly improve
                        if not (da[0] < db[0] - 1e-3 or da[1] < db[1] - 1e-3):
                            return solid_in, False
                        if da[2] > db[2] + 0.15:
                            return solid_in, False
                    if not _rim_source_fit_ok(solid_in, cand, pts_check, T, band_r):
                        return solid_in, False
                    return cand, True
                except Exception:
                    return solid_in, False

            # 1. Try full wire in one operation
            cand, ok = _try_edge_set(cur, matched, r_wire, wire_pts)
            if ok:
                cur = cand
                n_applied += 1
                continue

            # 2. Fallback: partition into contiguous analytic LINE/CIRCLE chains
            chains = _partition_analytic_chains(matched, r_wire)
            wire_applied = 0
            for ch in chains:
                ch_specs = [((e.Center().x, e.Center().y, e.Center().z), float(e.Length())) for e in ch]
                cap_c = _find_cap_face(cur, ax, z_f)
                if cap_c is None:
                    break
                ch_matched = _match_edges_on_cap(cap_c, ch_specs)
                if not ch_matched:
                    continue
                ch_pts = np.asarray(
                    [[e.positionAt((k + 0.5) / max(3, min(20, int(e.Length() / 3.0) + 1))).x,
                      e.positionAt((k + 0.5) / max(3, min(20, int(e.Length() / 3.0) + 1))).y,
                      e.positionAt((k + 0.5) / max(3, min(20, int(e.Length() / 3.0) + 1))).z]
                     for e in ch_matched
                     for k in range(max(3, min(20, int(e.Length() / 3.0) + 1)))],
                    dtype=float,
                )
                cand_ch, ok_ch = _try_edge_set(cur, ch_matched, r_wire, ch_pts)
                if ok_ch:
                    cur = cand_ch
                    wire_applied += 1
                    continue
                # 3. Per-edge fallback inside a failed chain
                for sp_one in ch_specs:
                    cap_e = _find_cap_face(cur, ax, z_f)
                    if cap_e is None:
                        break
                    one_m = _match_edges_on_cap(cap_e, [sp_one])
                    if not one_m:
                        continue
                    e1 = one_m[0]
                    n_s1 = max(3, min(20, int(e1.Length() / 3.0) + 1))
                    pts1 = np.asarray(
                        [[e1.positionAt((k + 0.5) / n_s1).x,
                          e1.positionAt((k + 0.5) / n_s1).y,
                          e1.positionAt((k + 0.5) / n_s1).z] for k in range(n_s1)],
                        dtype=float,
                    )
                    ok_e = False
                    if len(ch_specs) > 1:
                        cand_e, ok_e = _try_edge_set(cur, one_m, r_wire, pts1)
                        if ok_e:
                            cur = cand_e
                            wire_applied += 1
                    if not ok_e and float(e1.Length()) >= max(2.0, 2.0 * r_wire):
                        if BRepAdaptor_Curve(e1.wrapped).GetType() == GeomAbs_Line:
                            deferred_line_cuts.append((z_f, n_cap.copy(), r_wire, sp_one, band_r))
            if wire_applied > 0:
                n_applied += wire_applied

    # 4. Pure-analytic LINE+PLANE quarter-cylinder Boolean fallback for straight
    # cap edges where BRepFilletAPI_MakeFillet failed (run strictly AFTER all
    # MakeFillet passes so no MakeFillet ever sees a Boolean-cut cusp).
    for z_f, n_cap, r_val, sp_one, band_r in deferred_line_cuts:
        cap_e = _find_cap_face(cur, ax, z_f)
        if cap_e is None:
            continue
        one_m = _match_edges_on_cap(cap_e, [sp_one])
        if not one_m:
            continue
        edge_e = one_m[0]
        try:
            if BRepAdaptor_Curve(edge_e.wrapped).GetType() != GeomAbs_Line:
                continue
            p0 = np.array([edge_e.startPoint().x, edge_e.startPoint().y, edge_e.startPoint().z], dtype=float)
            p1 = np.array([edge_e.endPoint().x, edge_e.endPoint().y, edge_e.endPoint().z], dtype=float)
            d_vec = p1 - p0
            L = float(np.linalg.norm(d_vec))
            if L < max(2.0, 2.0 * r_val):
                continue
            ax_e = d_vec / L
            ef_local = TopTools_IndexedDataMapOfShapeListOfShape()
            TopExp.MapShapesAndAncestors_s(cur.wrapped, TopAbs_EDGE, TopAbs_FACE, ef_local)
            if not ef_local.Contains(edge_e.wrapped):
                continue
            adj_f = None
            for ff_shape in ef_local.FindFromKey(edge_e.wrapped):
                ff = TopoDS.Face_s(ff_shape)
                if not ff.IsSame(cap_e.wrapped):
                    adj_f = ff
                    break
            if adj_f is None or BRepAdaptor_Surface(adj_f).GetType() != GeomAbs_Plane:
                continue
            ec_e = edge_e.Center()
            n_adj = _edge_outward_normal_on_face(edge_e.wrapped, adj_f, (ec_e.x, ec_e.y, ec_e.z))
            if n_adj is None or abs(float(np.dot(n_cap, n_adj))) > 0.05:
                continue
            c0 = p0 - r_val * n_cap - r_val * n_adj
            x_dir = n_cap if float(np.dot(np.cross(n_adj, n_cap), ax_e)) < 0.0 else n_adj
            wp = cq.Workplane(cq.Plane(origin=tuple(c0), xDir=tuple(x_dir), normal=tuple(ax_e)))
            pad = min(0.05, 0.1 * r_val)
            box_s = (wp.moveTo(0.0, 0.0)
                     .lineTo(r_val + pad, 0.0)
                     .lineTo(r_val + pad, r_val + pad)
                     .lineTo(0.0, r_val + pad)
                     .close().extrude(L))
            cyl_s = wp.circle(r_val).extrude(L)
            tool = box_s.cut(cyl_s).val()
            expected_v = L * (1.0 - math.pi / 4.0) * r_val * r_val
            v_before = float(cur.Volume())
            cand_c = cur.cut(tool)
            if not _accept_candidate(cand_c, check_manifold, solid_tessellates):
                continue
            dv = v_before - float(cand_c.Volume())
            if not (dv >= 0.25 * expected_v or len(cand_c.Faces()) != len(cur.Faces())):
                continue
            if base_euler is not None:
                ce = _solid_euler(cand_c)
                if ce is None or ce != base_euler:
                    continue
            n_s1 = max(3, min(20, int(L / 3.0) + 1))
            pts1 = np.asarray(
                [[edge_e.positionAt((k + 0.5) / n_s1).x,
                  edge_e.positionAt((k + 0.5) / n_s1).y,
                  edge_e.positionAt((k + 0.5) / n_s1).z] for k in range(n_s1)],
                dtype=float,
            )
            db = _local_rim_deviation(cur, pts1, T, band_r)
            da = _local_rim_deviation(cand_c, pts1, T, band_r)
            if db is not None and da is not None:
                if not (da[0] < db[0] - 1e-3 or da[1] < db[1] - 1e-3):
                    continue
                if da[2] > db[2] + 0.15:
                    continue
            if not _rim_source_fit_ok(cur, cand_c, pts1, T, band_r):
                continue
            cur = cand_c
            n_applied += 1
        except Exception:
            continue

    # 5. Pure-analytic rim-bridging pass for remaining short difficult gaps
    # bounded on both sides by recovered analytic fillets agreeing in radius
    # and tangent (run strictly AFTER all MakeFillet and deferred_line_cuts).
    bridge_mode = os.environ.get("CADREV_RIM_BRIDGE", "conservative").strip().lower()
    if bridge_mode in ("conservative", "aggressive"):
        cur, n_br = _bridge_cap_rim_gaps(
            cur, T, N, bbox, ax, cap_targets, base_euler,
            check_manifold, solid_tessellates, mode=bridge_mode,
        )
        n_applied += n_br

    return cur, n_applied


_FACE_FILLET_MODES = {
    # min_round: share of boundary length that must be a round fillet.
    # spread_*: allowed radius spread (p85 - p15) of the round samples.
    # agree_*: allowed deviation of a round edge's own radius from the face radius.
    "conservative": {"min_round": 0.90, "spread_abs": 0.15, "spread_rel": 0.15,
                     "agree_abs": 0.15, "agree_rel": 0.15},
    "aggressive": {"min_round": 0.75, "spread_abs": 0.25, "spread_rel": 0.25,
                   "agree_abs": 0.25, "agree_rel": 0.25},
}


def _face_fillet_mode():
    m = os.environ.get("CADREV_FACE_FILLETS", "conservative").strip().lower()
    return m if m in ("off", "conservative", "aggressive") else "conservative"


def _sample_edge_points(edge, spacing=1.5, n_min=3, n_max=40):
    L = float(edge.Length())
    ns = max(n_min, min(n_max, int(L / spacing) + 1))
    pts = []
    for k in range(ns):
        p = edge.positionAt((k + 0.5) / ns)
        pts.append([p.x, p.y, p.z])
    return np.asarray(pts, dtype=float)


def _pts_to_triangles_2d(p, tris):
    """Distance from 2D point p to each triangle in tris (n, 3, 2); 0 inside."""
    a, b, c = tris[:, 0], tris[:, 1], tris[:, 2]

    def seg_d(u, v):
        d = v - u
        L2 = np.maximum((d * d).sum(axis=1), 1e-18)
        t = np.clip(((p - u) * d).sum(axis=1) / L2, 0.0, 1.0)
        return np.linalg.norm(p - (u + t[:, None] * d), axis=1)

    def cross(u, v):
        return u[:, 0] * v[:, 1] - u[:, 1] * v[:, 0]

    s1 = cross(b - a, p - a)
    s2 = cross(c - b, p - b)
    s3 = cross(a - c, p - c)
    inside = ((s1 >= 0) & (s2 >= 0) & (s3 >= 0)) | ((s1 <= 0) & (s2 <= 0) & (s3 <= 0))
    d = np.minimum(seg_d(a, b), np.minimum(seg_d(b, c), seg_d(c, a)))
    return np.where(inside, 0.0, d)


def _face_boundary_fillet_evidence(face, T, N, max_r):
    """Mesh evidence for a fillet along every boundary edge of a planar face.

    Returns a list of dicts (one per edge) with length, class
    ("round" / "chamfer" / "sharp"), radius and sample points, or None.
    """
    fn = face.normalAt()
    n_f = np.array([fn.x, fn.y, fn.z], dtype=float)
    ln = float(np.linalg.norm(n_f))
    if ln < 1e-9:
        return None
    n_f /= ln
    c0 = face.Center()
    o = np.array([c0.x, c0.y, c0.z], dtype=float)
    # in-plane frame
    ref = np.array([1.0, 0.0, 0.0]) if abs(n_f[0]) < 0.9 else np.array([0.0, 1.0, 0.0])
    e_u = np.cross(n_f, ref); e_u /= np.linalg.norm(e_u)
    e_v = np.cross(n_f, e_u)

    cents = T.mean(axis=1)
    nd = N @ n_f
    depth = -(cents - o) @ n_f          # positive on the material side of the face
    band = (nd > 0.02) & (nd < 0.98) & (depth > 0.02) & (depth < max_r)
    if int(np.count_nonzero(band)) < 6:
        band_idx = np.zeros(0, dtype=np.int64)
    else:
        band_idx = np.flatnonzero(band)
    if len(band_idx):
        # Index band triangles by their vertices (in the face plane), not their
        # centroids: a straight fillet is often meshed with triangles that span
        # the full edge length, so the centroid can be far from most of the edge.
        bT = T[band_idx]
        v_uv = np.stack([bT[:, k, :] @ e_u for k in range(3)] +
                        [bT[:, k, :] @ e_v for k in range(3)], axis=1).reshape(len(band_idx), 2, 3)
        v_uv = np.transpose(v_uv, (0, 2, 1))  # (n, 3 vertices, 2)
        vtx_tree = cKDTree(v_uv.reshape(-1, 2))
        tri_reach = np.linalg.norm(v_uv - v_uv.mean(axis=1, keepdims=True), axis=2).max(axis=1)
        b_nd = nd[band_idx]
        b_depth = depth[band_idx]
        vmax = (-(bT - o) @ n_f).max(axis=1)
    search = 1.6 * max_r + 0.5

    out = []
    for wi, w in enumerate(face.Wires()):
        for e in w.Edges():
            L = float(e.Length())
            if L <= 1e-6:
                continue
            pts = _sample_edge_points(e)
            hits = 0
            nds, deps, vmaxs = [], [], []
            for p in pts:
                if not len(band_idx):
                    continue
                puv = np.array([p @ e_u, p @ e_v])
                hit_v = vtx_tree.query_ball_point(puv, search + float(tri_reach.max()))
                if not hit_v:
                    continue
                nb = np.unique(np.asarray(hit_v, dtype=np.int64) // 3)
                d_pl = _pts_to_triangles_2d(puv, v_uv[nb])
                d_pl = np.where(d_pl <= search + tri_reach[nb], d_pl, np.inf)
                r_nb = b_depth[nb] / np.maximum(1.0 - b_nd[nb], 1e-4)
                ok = (r_nb >= 0.2) & (r_nb <= max_r) & (d_pl <= 1.35 * r_nb + 0.3)
                if np.any(ok):
                    hits += 1
                    nds.extend(b_nd[nb][ok].tolist())
                    deps.extend(b_depth[nb][ok].tolist())
                    vmaxs.extend(vmax[nb][ok].tolist())
            cov = hits / float(len(pts))
            rec = {"len": L, "cls": "sharp", "r": None, "pts": pts, "cov": cov,
                   "edge": e, "spread": 0.0, "wire": wi}
            if cov >= 0.5 and len(nds) >= 4:
                nds = np.asarray(nds); deps = np.asarray(deps); vmaxs = np.asarray(vmaxs)
                spread = float(np.percentile(nds, 85) - np.percentile(nds, 15))
                rec["spread"] = spread
                if spread >= 0.25:
                    r_est = float(np.median(deps / np.maximum(1.0 - nds, 1e-4)))
                    r_v = float(np.percentile(vmaxs, 98))
                    if 0.2 <= r_est <= max_r:
                        rec["cls"] = "round"
                        rec["r"] = r_est
                        rec["r_v"] = r_v
                else:
                    rec["cls"] = "chamfer"
            out.append(rec)
    return out


def _evaluate_loop_fillet(ev, cfg, max_r):
    """Decide whether one closed boundary loop carries one constant-radius
    round fillet. ev: edge records of that loop. Returns (ok, radius, info)."""
    total = sum(d["len"] for d in ev)
    rounds = [d for d in ev if d["cls"] == "round"]
    round_len = sum(d["len"] for d in rounds)
    frac = round_len / total if total > 0 else 0.0
    info = {"total": total, "round_frac": frac,
            "chamfer_len": sum(d["len"] for d in ev if d["cls"] == "chamfer"),
            "sharp_len": sum(d["len"] for d in ev if d["cls"] == "sharp")}
    if total <= 0 or not rounds:
        info["reason"] = "round coverage %.1f%% < %.0f%%" % (100 * frac, 100 * cfg["min_round"])
        return False, None, info
    if frac < cfg["min_round"]:
        info["reason"] = "round coverage %.1f%% < %.0f%%" % (100 * frac, 100 * cfg["min_round"])
        return False, None, info
    rs = sorted((d["r"], d["len"]) for d in rounds)
    acc = 0.0
    r_loop = rs[0][0]
    for r_val, w in rs:
        acc += w
        if acc >= 0.5 * round_len:
            r_loop = r_val
            break
    info["r"] = r_loop
    tol = max(cfg["agree_abs"], cfg["agree_rel"] * r_loop)
    disagree = sum(d["len"] for d in rounds if abs(d["r"] - r_loop) > tol)
    info["disagree_len"] = disagree
    if disagree > (1.0 - cfg["min_round"]) * total:
        info["reason"] = "mixed radii (%.1f mm disagree with r=%.3f)" % (disagree, r_loop)
        return False, None, info
    r_loop = round(r_loop * 20.0) / 20.0
    if not (0.25 <= r_loop <= max_r):
        info["reason"] = "radius out of range"
        return False, None, info
    info["reason"] = "pass"
    return True, r_loop, info


def _evaluate_face_loops(face, T, N, max_r, cfg):
    """Per closed boundary loop evaluation. Returns list of dicts with
    wire index, ok, radius, info and the loop edges."""
    ev = _face_boundary_fillet_evidence(face, T, N, max_r)
    if not ev:
        return []
    wires = list(face.Wires())
    res = []
    for wi, w in enumerate(wires):
        lev = [d for d in ev if d["wire"] == wi]
        if not lev:
            continue
        ok, r, info = _evaluate_loop_fillet(lev, cfg, max_r)
        res.append({"wire": wi, "ok": ok, "r": r, "info": info,
                    "edges": [d["edge"] for d in lev]})
    return res


def _global_fit(shape, src_pts, body_stl):
    import fidelity
    b = fidelity._solid_body(shape)
    d_in = fidelity._distances(src_pts, b)
    d_out = fidelity._distances(b["v"], body_stl)
    return float(np.mean(d_in)), float(np.mean(d_out)), float(max(d_in.max(), d_out.max()))


def _quarter_cyl_edge_tool(solid, edge, face, r_val):
    """Quarter-cylinder cutter for a straight edge between planar face and a
    planar adjacent wall (any wall tilt whose plane is parallel to the edge)."""
    if BRepAdaptor_Curve(edge.wrapped).GetType() != GeomAbs_Line:
        return None
    p0 = np.array([edge.startPoint().x, edge.startPoint().y, edge.startPoint().z], dtype=float)
    p1 = np.array([edge.endPoint().x, edge.endPoint().y, edge.endPoint().z], dtype=float)
    d_vec = p1 - p0
    L = float(np.linalg.norm(d_vec))
    if L < 1e-6:
        return None
    ax_e = d_vec / L
    ef = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(solid.wrapped, TopAbs_EDGE, TopAbs_FACE, ef)
    if not ef.Contains(edge.wrapped):
        return None
    adj = None
    for ff in ef.FindFromKey(edge.wrapped):
        f2 = TopoDS.Face_s(ff)
        if not f2.IsSame(face.wrapped):
            adj = f2
            break
    if adj is None or BRepAdaptor_Surface(adj).GetType() != GeomAbs_Plane:
        return None
    fn = face.normalAt()
    n_cap = np.array([fn.x, fn.y, fn.z], dtype=float)
    ec = edge.Center()
    n_adj = _edge_outward_normal_on_face(edge.wrapped, adj, (ec.x, ec.y, ec.z))
    if n_adj is None:
        return None
    if abs(float(np.dot(n_adj, ax_e))) > 0.02:
        return None
    # rolling-ball centre: offset r along -n_cap from the cap and -n_adj from the wall
    # solve c = p - a*n_cap - b*n_adj with distances r to both planes
    A = np.array([[np.dot(n_cap, n_cap), np.dot(n_cap, n_adj)],
                  [np.dot(n_cap, n_adj), np.dot(n_adj, n_adj)]])
    if abs(np.linalg.det(A)) < 1e-6:
        return None
    a, b = np.linalg.solve(A, np.array([r_val, r_val]))
    c0 = p0 - a * n_cap - b * n_adj
    # tangent points
    t_cap = c0 + r_val * n_cap
    t_adj = c0 + r_val * n_adj
    pad = min(0.05, 0.1 * r_val)
    corner = t_cap + t_adj - c0
    x_dir = t_cap - c0
    x_dir = x_dir / np.linalg.norm(x_dir)
    y_dir = np.cross(ax_e, x_dir)
    # orient profile so the corner lies in the (+x, +y) quadrant
    if float(np.dot(corner - c0, y_dir)) < 0:
        ax_e_use = -ax_e
        start = c0 + d_vec
    else:
        ax_e_use = ax_e
        start = c0
    y_dir = np.cross(ax_e_use, x_dir)
    def loc(q):
        return (float(np.dot(q - c0, x_dir)), float(np.dot(q - c0, y_dir)))
    cc = loc(corner)
    tc = loc(t_cap)
    ta = loc(t_adj)
    if cc[0] < 0 or cc[1] < 0:
        return None
    wp = cq.Workplane(cq.Plane(origin=tuple(start), xDir=tuple(x_dir), normal=tuple(ax_e_use)))
    box_s = (wp.moveTo(0.0, 0.0)
             .lineTo(cc[0] + pad, 0.0)
             .lineTo(cc[0] + pad, cc[1] + pad)
             .lineTo(0.0, cc[1] + pad)
             .close().extrude(L))
    cyl_s = wp.circle(r_val).extrude(L)
    return box_s.cut(cyl_s).val(), L


def _cap_wire_for_loop(cap_face, loop_pts, tol):
    """Wire of cap_face whose edges lie closest to the loop sample points."""
    best, best_d = None, tol
    tree = cKDTree(loop_pts)
    for w in cap_face.Wires():
        pts = []
        for e in w.Edges():
            pts.append(_sample_edge_points(e, spacing=2.0, n_min=2, n_max=30))
        if not pts:
            continue
        pts = np.vstack(pts)
        d = float(np.median(tree.query(pts)[0]))
        if d < best_d:
            best, best_d = w, d
    return best


def _sharp_edges_of_wire(solid, cap_face, wire, n_cap):
    ef = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(solid.wrapped, TopAbs_EDGE, TopAbs_FACE, ef)
    out = []
    for e in wire.Edges():
        if not ef.Contains(e.wrapped):
            continue
        adj = None
        for ff in ef.FindFromKey(e.wrapped):
            f2 = TopoDS.Face_s(ff)
            if not f2.IsSame(cap_face.wrapped):
                adj = f2
                break
        if adj is None:
            continue
        is_fil, _r, _d, _a = _classify_cap_edge_fillet(e, cap_face, ef, n_cap, 10.0)
        if is_fil:
            continue
        ec = e.Center()
        n_adj = _edge_outward_normal_on_face(e.wrapped, adj, (ec.x, ec.y, ec.z))
        if n_adj is not None:
            dn = float(np.dot(n_cap, n_adj))
            if dn > 0.85 or dn < -0.5:
                continue
        out.append(e)
    return out


def _max_edge_tolerance(shape):
    """Return maximum BRep edge tolerance on shape."""
    mt = 0.0
    ex = TopExp_Explorer(shape.wrapped, TopAbs_EDGE)
    while ex.More():
        mt = max(mt, float(BRep_Tool.Tolerance_s(TopoDS.Edge_s(ex.Current()))))
        ex.Next()
    return mt


def _roundtrip_step_solid(solid, check_manifold, solid_tessellates):
    """Export solid to a temporary STEP file and re-import it to rebuild 2D
    pcurves and tighten loose sub-shape tolerances. Returns the reloaded solid
    only if it stays single/valid/manifold, preserves Euler characteristic and
    face count, and actually tightens max edge tolerance; else None.
    Relies on an OCCT side effect; see work/OCCT_TOLERANCE_QUIRK.md."""
    tol_before = _max_edge_tolerance(solid)
    euler_before = _solid_euler(solid)
    nfaces_before = len(solid.Faces())
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".step", delete=False) as tfp:
            tmp_path = tfp.name
        cq.exporters.export(solid, tmp_path)
        reloaded = cq.importers.importStep(tmp_path).val()
        if not _accept_candidate(reloaded, check_manifold, solid_tessellates):
            return None
        if euler_before is not None and _solid_euler(reloaded) != euler_before:
            return None
        if len(reloaded.Faces()) != nfaces_before:
            return None
        if _max_edge_tolerance(reloaded) >= tol_before:
            return None
        return reloaded
    except Exception:
        return None
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def _existing_wire_fillet_radius(solid, cap_face, wire, n_cap, r_est, tol):
    """If >=50% of wire length already carries analytic cap fillets agreeing
    with r_est within tol, return their length-weighted median radius so newly
    closed edges match their neighbours seamlessly; else return r_est."""
    ef = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(solid.wrapped, TopAbs_EDGE, TopAbs_FACE, ef)
    total_len = 0.0
    fil_rs = []
    for e in wire.Edges():
        L = float(e.Length())
        total_len += L
        is_fil, r_f, _d, _a = _classify_cap_edge_fillet(e, cap_face, ef, n_cap, 10.0)
        if is_fil and r_f is not None and abs(r_f - r_est) <= tol:
            fil_rs.append((float(r_f), L))
    fil_len = sum(w for _, w in fil_rs)
    if total_len <= 0.0 or fil_len < 0.5 * total_len or not fil_rs:
        return r_est
    fil_rs.sort(key=lambda t: t[0])
    acc = 0.0
    for rv, w in fil_rs:
        acc += w
        if acc >= 0.5 * fil_len:
            return round(rv, 4)
    return r_est


def _apply_loop_level_fillets(pre, per_edge, T, N, bbox, ax, check_manifold,
                             solid_tessellates, mode):
    """Per closed boundary loop: if the mesh shows one constant-radius round
    fillet along (almost) all of a loop, fillet every still-sharp edge of that
    loop on the per-edge result with that radius. Returns (solid, n, logs)."""
    cfg = _FACE_FILLET_MODES[mode]
    logs = []
    lo = np.asarray(bbox[:3], dtype=float)
    hi = np.asarray(bbox[3:], dtype=float)
    dims = hi - lo
    if dims[ax] <= 3.0:
        return per_edge, 0, logs, False
    max_r = min(10.0, 0.30 * float(dims[ax]))
    cands = []
    for f in pre.Faces():
        if f.geomType() != "PLANE" or float(f.Area()) < 25.0:
            continue
        fn = f.normalAt()
        if abs((fn.x, fn.y, fn.z)[ax]) < 0.99:
            continue
        fbb = f.BoundingBox()
        z_f = 0.5 * ((fbb.xmin, fbb.ymin, fbb.zmin)[ax] + (fbb.xmax, fbb.ymax, fbb.zmax)[ax])
        cands.append((float(f.Area()), z_f))
    cands.sort(key=lambda t: -t[0])
    cur = per_edge
    n_ok = 0
    used_step_rt = False
    for area, z_f in cands:
        face0 = _find_cap_face(pre, ax, z_f, area_min=0.5 * area)
        if face0 is None:
            continue
        loops = _evaluate_face_loops(face0, T, N, max_r, cfg)
        for lp in loops:
            info = lp["info"]
            lp_pts = np.vstack([_sample_edge_points(e, spacing=2.0, n_min=2, n_max=60)
                                for e in lp["edges"]])
            c = lp_pts.mean(axis=0)
            tag = "z=%.2f area=%.0f loop%d len=%.1f at (%.1f, %.1f, %.1f)" % (
                z_f, area, lp["wire"], info["total"], c[0], c[1], c[2])
            if not lp["ok"]:
                logs.append("face-fillets: %s fallback (%s; round %.1f%%)" % (
                    tag, info.get("reason"), 100 * info["round_frac"]))
                continue
            r_loop = lp["r"]
            cap_now = _find_cap_face(cur, ax, z_f, area_min=0.3 * area)
            if cap_now is None:
                logs.append("face-fillets: %s pass r=%.2f but cap face not found" % (tag, r_loop))
                continue
            w_now = _cap_wire_for_loop(cap_now, lp_pts, tol=2.5 * r_loop + 1.0)
            if w_now is None:
                logs.append("face-fillets: %s pass r=%.2f but loop not found on result" % (tag, r_loop))
                continue
            fn = cap_now.normalAt()
            n_cap = np.array([fn.x, fn.y, fn.z], dtype=float)
            r_tol = max(cfg["agree_abs"], cfg["agree_rel"] * r_loop)
            r_loop = _existing_wire_fillet_radius(cur, cap_now, w_now, n_cap, r_loop, r_tol)
            sharp = _sharp_edges_of_wire(cur, cap_now, w_now, n_cap)
            # Only edges long enough to carry the fillet on their own; shorter
            # pieces are corner/transition fragments left by neighbouring fillets.
            sharp = [e for e in sharp if float(e.Length()) >= max(1.0, 1.5 * r_loop)]
            if not sharp:
                logs.append("face-fillets: %s PASS r=%.2f round %.1f%% -> already complete" % (
                    tag, r_loop, 100 * info["round_frac"]))
                continue
            sharp_len = sum(float(e.Length()) for e in sharp)
            base_euler = _solid_euler(cur)
            band_r = max(2.0, r_loop + 1.5)
            trial = cur
            n_done = 0
            how = []
            specs = [((e.Center().x, e.Center().y, e.Center().z), float(e.Length())) for e in sharp]

            def _gates(before, c, pts):
                if not _accept_candidate(c, check_manifold, solid_tessellates):
                    return False
                if base_euler is not None and _solid_euler(c) != base_euler:
                    return False
                db = _local_rim_deviation(before, pts, T, band_r)
                da = _local_rim_deviation(c, pts, T, band_r)
                if db is not None and da is not None:
                    if not (da[0] < db[0] - 1e-3 or da[1] < db[1] - 1e-3):
                        return False
                    if da[2] > db[2] + 0.15:
                        return False
                return _rim_source_fit_ok(before, c, pts, T, band_r)

            # 1. all remaining sharp edges of the loop together
            groups = [specs] if len(specs) > 1 else []
            groups += [[sp] for sp in specs]
            done_specs = set()
            for gi, grp in enumerate(groups):
                grp = [sp for sp in grp if sp not in done_specs]
                if not grp:
                    continue
                cap_g = _find_cap_face(trial, ax, z_f, area_min=0.3 * area)
                if cap_g is None:
                    break
                m = _match_edges_on_cap(cap_g, grp, tol=0.5)
                if len(m) != len(grp):
                    continue
                pts = np.vstack([_sample_edge_points(e) for e in m])
                applied = False
                try:
                    mk = BRepFilletAPI_MakeFillet(trial.wrapped)
                    for e in m:
                        mk.Add(r_loop, e.wrapped)
                    mk.Build()
                    if mk.IsDone():
                        cnd = cq.Shape(mk.Shape())
                        if _gates(trial, cnd, pts):
                            trial = cnd
                            applied = True
                            how.append("MakeFillet(%d)" % len(m))
                except Exception:
                    pass
                if not applied and len(m) == 1:
                    def _try_qcut(src_solid, src_edge, src_cap):
                        res = _quarter_cyl_edge_tool(src_solid, src_edge, src_cap, r_loop)
                        if res is None:
                            return None
                        tool, L = res
                        exp_v = L * (1.0 - math.pi / 4.0) * r_loop * r_loop
                        v0 = float(src_solid.Volume())
                        cnd = src_solid.cut(tool)
                        if not _accept_candidate(cnd, check_manifold, solid_tessellates):
                            return None
                        dv = v0 - float(cnd.Volume())
                        max_dv = 1.8 * exp_v + max(0.1, 1e-5 * abs(v0))
                        if not (0.2 * exp_v <= dv <= max_dv):
                            return None
                        if not _gates(src_solid, cnd, pts):
                            return None
                        return cnd

                    try:
                        cnd = _try_qcut(trial, m[0], cap_g)
                        if cnd is not None:
                            trial = cnd
                            applied = True
                            how.append("quarter-cylinder cut")
                        elif _max_edge_tolerance(trial) > 0.05:
                            rt = _roundtrip_step_solid(trial, check_manifold, solid_tessellates)
                            if rt is not None:
                                cap_rt = _find_cap_face(rt, ax, z_f, area_min=0.3 * area)
                                m_rt = _match_edges_on_cap(cap_rt, grp, tol=0.5) if cap_rt is not None else []
                                if len(m_rt) == 1:
                                    cnd_rt = _try_qcut(rt, m_rt[0], cap_rt)
                                    if cnd_rt is not None:
                                        trial = cnd_rt
                                        applied = True
                                        used_step_rt = True
                                        how.append("quarter-cylinder cut (step-rt)")
                    except Exception:
                        pass
                if applied:
                    n_done += 1
                    done_specs.update(grp)
            if n_done == 0:
                logs.append("face-fillets: %s PASS r=%.2f round %.1f%% but %d sharp edge(s) (%.2f mm) not closable analytically" % (
                    tag, r_loop, 100 * info["round_frac"], len(sharp), sharp_len))
                continue
            cur = trial
            n_ok += 1
            done_len = sum(sp[1] for sp in done_specs)
            logs.append("face-fillets: %s PASS r=%.2f round %.1f%% -> closed %d/%d sharp edge(s) (%.2f/%.2f mm) via %s" % (
                tag, r_loop, 100 * info["round_frac"], len(done_specs), len(sharp), done_len, sharp_len, ", ".join(how)))
    return cur, n_ok, logs, used_step_rt


def recover_cap_rim_fillets(base, T, N, bbox, contour_axis,
                            check_manifold, solid_tessellates):
    """Cap-rim fillet recovery: existing per-edge rim-following pass, then an
    optional face-level pass that is kept only if it fits the source better."""
    cur, n_applied = _recover_cap_rim_edges(
        base, T, N, bbox, contour_axis, check_manifold, solid_tessellates)
    mode = _face_fillet_mode()
    if (mode == "off" or contour_axis is None or len(T) == 0
            or os.environ.get("CADREV_CAP_RIM_FILLETS", "1") == "0"):
        return cur, n_applied
    try:
        import fidelity
        ax = int(contour_axis)
        cand, n_ok, logs, used_step_rt = _apply_loop_level_fillets(
            base, cur, T, N, bbox, ax, check_manifold, solid_tessellates, mode)
        for ln in logs:
            print("  " + ln)
        if n_ok == 0 or cand is cur:
            return cur, n_applied
        if not _accept_candidate(cand, check_manifold, solid_tessellates):
            print("  face-fillets: result rejected (invalid)")
            return cur, n_applied
        if _solid_euler(cand) != _solid_euler(cur):
            print("  face-fillets: result rejected (Euler changed)")
            return cur, n_applied
        src_pts = np.unique(np.round(T.reshape(-1, 3), 6), axis=0)
        body_stl = fidelity._body(T.reshape(-1, 3), np.arange(3 * len(T), dtype=np.int64).reshape(-1, 3))
        fa = _global_fit(cand, src_pts, body_stl)
        cur_cmp = cur
        if used_step_rt:
            rt_cmp = _roundtrip_step_solid(cur, check_manifold, solid_tessellates)
            if rt_cmp is not None:
                cur_cmp = rt_cmp
        fp = _global_fit(cur_cmp, src_pts, body_stl)
        better = (fa[0] + fa[1] < fp[0] + fp[1] - 1e-5) and fa[2] <= fp[2] + 0.05
        print("  face-fillets: candidate mean in->out %.4f out->in %.4f max %.4f vs per-edge %.4f %.4f %.4f -> %s" % (
            fa[0], fa[1], fa[2], fp[0], fp[1], fp[2], "ACCEPT" if better else "keep per-edge"))
        if better:
            return cand, n_applied + n_ok
    except Exception as exc:
        print("  face-fillets skipped: %s" % exc)
    return cur, n_applied



_BRIDGE_MODES = {
    "conservative": {
        "max_gap_len_abs": 50.0,
        "max_gap_len_r": 40.0,
        "r_agree_abs": 0.15,
        "r_agree_rel": 0.15,
        "r_src_abs": 0.25,
        "r_src_rel": 0.20,
        "tangent_deg": 15.0,
        "end_rad_abs": 0.50,
        "end_rad_rel": 0.50,
        "end_along_abs": 6.0,
        "end_along_rel": 5.0,
        "torus_med_abs": 0.05,
        "torus_med_rel": 0.05,
        "torus_p95_abs": 0.20,
        "torus_p95_rel": 0.20,
        "min_cov": 0.50,
        "min_ndot_spread": 0.25,
    },
    "aggressive": {
        "max_gap_len_abs": 120.0,
        "max_gap_len_r": 80.0,
        "r_agree_abs": 0.30,
        "r_agree_rel": 0.25,
        "r_src_abs": 0.40,
        "r_src_rel": 0.30,
        "tangent_deg": 35.0,
        "end_rad_abs": 1.00,
        "end_rad_rel": 1.00,
        "end_along_abs": 12.0,
        "end_along_rel": 10.0,
        "torus_med_abs": 0.10,
        "torus_med_rel": 0.10,
        "torus_p95_abs": 0.35,
        "torus_p95_rel": 0.35,
        "min_cov": 0.35,
        "min_ndot_spread": 0.20,
    },
}


def _edge_end_tangent_at(edge, target_pt):
    """Return unit tangent of edge at whichever endpoint is closer to target_pt."""
    c = BRepAdaptor_Curve(edge.wrapped)
    u0, u1 = c.FirstParameter(), c.LastParameter()
    p0, v0 = gp_Pnt(), gp_Vec()
    p1, v1 = gp_Pnt(), gp_Vec()
    c.D1(u0, p0, v0)
    c.D1(u1, p1, v1)
    q0 = np.array([p0.X(), p0.Y(), p0.Z()], dtype=float)
    q1 = np.array([p1.X(), p1.Y(), p1.Z()], dtype=float)
    if float(np.linalg.norm(q0 - target_pt)) <= float(np.linalg.norm(q1 - target_pt)):
        v = np.array([v0.X(), v0.Y(), v0.Z()], dtype=float)
    else:
        v = np.array([v1.X(), v1.Y(), v1.Z()], dtype=float)
    ln = float(np.linalg.norm(v))
    return v / ln if ln > 1e-12 else None


def _classify_cap_edge_fillet(edge, cap_face, ef_map, n_cap, max_r):
    """Return (is_fillet, r_fil, dot_na, adj_face) for an edge on cap_face."""
    if not ef_map.Contains(edge.wrapped):
        return False, None, 0.0, None
    adj_f = None
    for ff_s in ef_map.FindFromKey(edge.wrapped):
        ff = TopoDS.Face_s(ff_s)
        if not ff.IsSame(cap_face.wrapped):
            adj_f = ff
            break
    if adj_f is None:
        return False, None, 0.0, None
    ec = edge.Center()
    n_adj = _edge_outward_normal_on_face(edge.wrapped, adj_f, (ec.x, ec.y, ec.z))
    dot_na = float(np.dot(n_cap, n_adj)) if n_adj is not None else 0.0
    surf = BRepAdaptor_Surface(adj_f)
    st = surf.GetType()
    if st == GeomAbs_Cylinder:
        cyl = surf.Cylinder()
        r_c = float(cyl.Radius())
        c_ax = cyl.Axis().Direction()
        c_vec = np.array([c_ax.X(), c_ax.Y(), c_ax.Z()], dtype=float)
        if 0.20 <= r_c <= max_r and abs(float(np.dot(c_vec, n_cap))) < 0.15 and dot_na > 0.70:
            return True, r_c, dot_na, adj_f
    elif st == GeomAbs_Torus:
        tor = surf.Torus()
        r_m = float(tor.MinorRadius())
        t_ax = tor.Axis().Direction()
        t_vec = np.array([t_ax.X(), t_ax.Y(), t_ax.Z()], dtype=float)
        if 0.20 <= r_m <= max_r and abs(float(np.dot(t_vec, n_cap))) > 0.95:
            return True, r_m, dot_na, adj_f
    return False, None, dot_na, adj_f


def _fit_cap_torus_uv(pts_uv, pts_z, z_cap, r_fixed):
    """Fit a cap-normal-axis torus (cu, cv, R) tangent to z_cap with minor radius r_fixed."""
    from scipy.optimize import least_squares
    u, v = pts_uv[:, 0], pts_uv[:, 1]
    A = np.column_stack([2.0 * u, 2.0 * v, np.ones_like(u)])
    b = u * u + v * v
    sol, _, _, _ = np.linalg.lstsq(A, b, rcond=None)
    cu0, cv0 = float(sol[0]), float(sol[1])
    R0 = math.sqrt(max(float(sol[2]) + cu0 * cu0 + cv0 * cv0, 1.0))
    if not (0.3 <= R0 <= 500.0):
        cu0, cv0 = float(np.mean(u)), float(np.mean(v))
        R0 = max(1.0, float(np.median(np.hypot(u - cu0, v - cv0))))
    cz = z_cap - r_fixed

    def _res(p):
        cu, cv, R = p
        rho = np.hypot(u - cu, v - cv)
        return np.hypot(rho - abs(R), pts_z - cz) - r_fixed

    out = least_squares(_res, [cu0, cv0, R0], loss="soft_l1", f_scale=0.05, max_nfev=250)
    cu, cv, R = float(out.x[0]), float(out.x[1]), abs(float(out.x[2]))
    errs = np.abs(_res(out.x))
    return cu, cv, R, float(np.median(errs)), float(np.percentile(errs, 95)), float(np.max(errs))


def _build_torus_bridge_cutter(cu, cv, z_cap, R, r_val, a_start_deg, span_deg,
                               is_concave, alpha_cut_deg, e_u, e_v, n_cap):
    """Build a pure-analytic revolved torus fillet cutter in frame (e_u, e_v, n_cap)."""
    a0_rad = math.radians(a_start_deg)
    r_hat = math.cos(a0_rad) * e_u + math.sin(a0_rad) * e_v
    pl_norm = np.cross(r_hat, n_cap)
    origin = cu * e_u + cv * e_v
    pl = cq.Plane(
        origin=tuple(origin.tolist()),
        xDir=tuple(r_hat.tolist()),
        normal=tuple(pl_norm.tolist()),
    )
    pad = min(0.05, 0.1 * r_val)
    margin = max(2.5, 3.0 * r_val)
    cz = z_cap - r_val
    if is_concave:
        rho_in = max(0.05, R - r_val - margin)
        if rho_in >= R - 0.1 * r_val:
            return None
        ang_end = math.radians(180.0 + alpha_cut_deg)
        p_mid = (R - r_val, cz)
        p_end = (R + r_val * math.cos(ang_end), cz + r_val * math.sin(ang_end))
        if p_end[0] <= rho_in + 1e-3:
            rho_in = max(0.02, p_end[0] - 0.5 * r_val)
        wp = (cq.Workplane(pl)
              .moveTo(rho_in, z_cap + pad)
              .lineTo(R, z_cap + pad)
              .lineTo(R, z_cap)
              .threePointArc(p_mid, p_end)
              .lineTo(rho_in, p_end[1])
              .close())
    else:
        rho_out = R + r_val + margin
        ang_end = math.radians(-alpha_cut_deg)
        p_mid = (R + r_val, cz)
        p_end = (R + r_val * math.cos(ang_end), cz + r_val * math.sin(ang_end))
        wp = (cq.Workplane(pl)
              .moveTo(R, z_cap + pad)
              .lineTo(rho_out, z_cap + pad)
              .lineTo(rho_out, p_end[1])
              .lineTo(p_end[0], p_end[1])
              .threePointArc(p_mid, (R, z_cap))
              .close())
    tool = wp.revolve(span_deg, (0, 0, 0), (0, 1, 0)).val()
    return tool if tool.isValid() else None


def _collect_neighbor_vertical_wall_planes(nb_list, cap_face, ef_map, n_cap,
                                           cu, cv, e_u, e_v, r_val):
    """Find vertical planar walls adjacent to filleted neighbor faces on the solid side."""
    planes = []
    tor_axis_pt = cu * e_u + cv * e_v
    for nbd in nb_list:
        fil_f = nbd.get("adj_f")
        if fil_f is None:
            continue
        if BRepAdaptor_Curve(nbd["e"].wrapped).GetType() != GeomAbs_Line:
            continue
        d_nb = nbd["p1"] - nbd["p0"]
        ln_nb = float(np.linalg.norm(d_nb))
        if ln_nb < 1e-6:
            continue
        d_nb = d_nb / ln_nb
        for we in cq.Face(fil_f).Edges():
            if we.wrapped.IsSame(nbd["e"].wrapped):
                continue
            if BRepAdaptor_Curve(we.wrapped).GetType() != GeomAbs_Line:
                continue
            wp0 = np.array([we.startPoint().x, we.startPoint().y, we.startPoint().z], dtype=float)
            wp1 = np.array([we.endPoint().x, we.endPoint().y, we.endPoint().z], dtype=float)
            d_we = wp1 - wp0
            ln_we = float(np.linalg.norm(d_we))
            if ln_we < 1e-6 or abs(float(np.dot(d_we / ln_we, d_nb))) < 0.95:
                continue
            if not ef_map.Contains(we.wrapped):
                continue
            for fs in ef_map.FindFromKey(we.wrapped):
                wf = TopoDS.Face_s(fs)
                if wf.IsSame(fil_f) or wf.IsSame(cap_face.wrapped):
                    continue
                if BRepAdaptor_Surface(wf).GetType() != GeomAbs_Plane:
                    continue
                wmid = 0.5 * (wp0 + wp1)
                n_w = _edge_outward_normal_on_face(we.wrapped, wf, wmid)
                if n_w is None or abs(float(np.dot(n_w, n_cap))) > 0.05:
                    continue
                n_w = n_w - float(np.dot(n_w, n_cap)) * n_cap
                ln_nw = float(np.linalg.norm(n_w))
                if ln_nw < 0.5:
                    continue
                n_w = n_w / ln_nw
                if float(np.dot(tor_axis_pt - wmid, n_w)) <= 0.2 * r_val:
                    continue
                dup = False
                for pw_old, nw_old in planes:
                    if float(np.dot(nw_old, n_w)) > 0.999 and abs(float(np.dot(wmid - pw_old, nw_old))) < 1e-2:
                        dup = True
                        break
                if not dup:
                    planes.append((wmid, n_w))
    return planes


def _clip_concave_torus_cutter_below_cz(tool, z_cap, r_val, n_cap, wall_planes):
    """Clip a concave torus bridge cutter below z_cap - r_val against vertical neighbor walls.

    Below the torus equator (dot(p, n_cap) < z_cap - r_val), a concave torus arc
    curves back outward (rho = R - r cos(alpha) > R - r). Where the revolved span
    overlaps a vertical planar neighbor wall, that lower lip would otherwise
    protrude behind the wall plane and carve a disconnected triangular pocket.
    """
    if not wall_planes:
        return tool
    cz = z_cap - r_val
    bb = tool.BoundingBox()
    corners = np.array([
        [x, y, z]
        for x in (bb.xmin, bb.xmax)
        for y in (bb.ymin, bb.ymax)
        for z in (bb.zmin, bb.zmax)
    ], dtype=float)
    min_ncap = float(np.min(corners @ n_cap))
    if min_ncap >= cz - 1e-4:
        return tool
    c_tool = corners.mean(axis=0)
    diag = max(20.0, float(np.linalg.norm(corners[7] - corners[0])) * 2.5)
    h_below = max(5.0, (cz - min_ncap) + 2.0)
    eps = min(2e-3, 0.01 * r_val)
    out = tool
    for p_w, n_w in wall_planes:
        p_proj = c_tool - float(np.dot(c_tool - p_w, n_w)) * n_w
        p_orig = p_proj + (cz - float(np.dot(p_proj, n_cap))) * n_cap
        pl = cq.Plane(
            origin=tuple(p_orig.tolist()),
            xDir=tuple((-n_w).tolist()),
            normal=tuple(n_cap.tolist()),
        )
        clip_box = (cq.Workplane(pl)
                    .moveTo(-eps, -diag)
                    .lineTo(diag, -diag)
                    .lineTo(diag, diag)
                    .lineTo(-eps, diag)
                    .close()
                    .extrude(-h_below)).val()
        cand = out.cut(clip_box)
        if cand is not None and cand.isValid() and float(cand.Volume()) > 1e-4:
            out = cand
    return out


def _build_tilted_line_cutter(p0, ax_e, L, n_cap, n_adj, r_val):
    """Build a pure-analytic rolling-ball cylinder cutter for a straight edge on any planar tilt."""
    d = float(np.dot(n_cap, n_adj))
    if not (-0.75 <= d <= 0.75):
        return None
    u_vec = n_adj - d * n_cap
    s = float(np.linalg.norm(u_vec))
    if s < 0.25:
        return None
    u_out = u_vec / s
    # Ball center at distance r_val from both planes: c = p0 - r*n_cap - b*u_out
    b_off = r_val * (1.0 - d) / s
    c0 = p0 - r_val * n_cap - b_off * u_out
    # Tangent points on cap plane and wall plane
    q_cap = c0 + r_val * n_cap
    q_wall = c0 + r_val * n_adj
    # Midpoint of fillet arc (bisector of n_cap and n_adj)
    bis = n_cap + n_adj
    bis_len = float(np.linalg.norm(bis))
    if bis_len < 1e-6:
        return None
    q_mid = c0 + r_val * (bis / bis_len)

    # Local 2D frame perpendicular to ax_e: xDir = u_out, yDir = n_cap (adjust sign so xDir x yDir == ax_e)
    pl_n = np.cross(u_out, n_cap)
    if float(np.dot(pl_n, ax_e)) < 0.0:
        x_dir = n_cap
        y_dir = u_out
        ext_dir = ax_e
    else:
        x_dir = u_out
        y_dir = n_cap
        ext_dir = ax_e
    pl = cq.Plane(origin=tuple(c0.tolist()), xDir=tuple(x_dir.tolist()), normal=tuple(ext_dir.tolist()))

    def _to2d(pt):
        dv = pt - c0
        return (float(np.dot(dv, x_dir)), float(np.dot(dv, y_dir)))

    pad = min(0.05, 0.1 * r_val)
    p_corner = p0 + pad * (n_cap + u_out)
    p_cap_ext = q_cap + pad * n_cap
    p_wall_ext = q_wall + pad * n_adj

    wp = (cq.Workplane(pl)
          .moveTo(*_to2d(q_cap))
          .lineTo(*_to2d(p_cap_ext))
          .lineTo(*_to2d(p_corner))
          .lineTo(*_to2d(p_wall_ext))
          .lineTo(*_to2d(q_wall))
          .threePointArc(_to2d(q_mid), _to2d(q_cap))
          .close())
    tool = wp.extrude(L).val()
    return tool if tool.isValid() else None


def _bridge_cap_rim_gaps(cur, T, N, bbox, ax, cap_targets, base_euler,
                         check_manifold, solid_tessellates, mode="conservative"):
    """Bridge remaining short difficult rim gaps between recovered analytic fillets.

    Walks ordered cap wires after all MakeFillet and deferred_line_cuts passes,
    finds contiguous sharp gaps bounded on both sides by recovered analytic
    fillets agreeing in radius and tangent, confirms a rounded fillet in the
    source mesh, and applies a pure-analytic torus or tilted-cylinder Boolean
    cutter gated on all validity, zero-B-spline, Euler, and deviation checks.
    """
    cfg = _BRIDGE_MODES.get(mode)
    if cfg is None or len(T) == 0:
        return cur, 0

    lo = np.asarray(bbox[:3], dtype=float)
    hi = np.asarray(bbox[3:], dtype=float)
    dims = hi - lo
    max_search_r = min(10.0, 0.35 * float(dims[ax]))
    cents = T.mean(axis=1)
    n_bridged = 0

    for z_f, n_cap_sign in cap_targets:
        cap_face = _find_cap_face(cur, ax, z_f)
        if cap_face is None:
            continue

        # Right-handed frame (e_u, e_v, n_cap) with e_u x e_v = n_cap
        u_ax, v_ax = [j for j in range(3) if j != ax]
        e_u = np.zeros(3, dtype=float); e_u[u_ax] = 1.0
        e_v = np.zeros(3, dtype=float); e_v[v_ax] = 1.0
        n_cap = np.zeros(3, dtype=float); n_cap[ax] = n_cap_sign
        if float(np.dot(np.cross(e_u, e_v), n_cap)) < 0.0:
            u_ax, v_ax = v_ax, u_ax
            e_u, e_v = e_v, e_u
        z_cap = z_f * n_cap_sign

        # Curved transition triangles tilting toward this cap
        n_dot_all = N[:, ax] * n_cap_sign
        dz_all = (z_f - cents[:, ax]) * n_cap_sign
        curv_mask = (n_dot_all > 0.02) & (n_dot_all < 0.96) & (dz_all > 0.02) & (dz_all < max_search_r)
        if int(np.count_nonzero(curv_mask)) < 12:
            continue
        curv_fids = np.flatnonzero(curv_mask)
        curv_cents = cents[curv_fids]
        curv_ndot = n_dot_all[curv_fids]
        curv_dz = dz_all[curv_fids]
        curv_tree = cKDTree(curv_cents)

        # Snapshot gaps on the current cap face (re-walk after each successful cut)
        max_passes = 24
        tried_keys = set()
        for _ in range(max_passes):
            cap_now = _find_cap_face(cur, ax, z_f)
            if cap_now is None:
                break
            ef_map = TopTools_IndexedDataMapOfShapeListOfShape()
            TopExp.MapShapesAndAncestors_s(cur.wrapped, TopAbs_EDGE, TopAbs_FACE, ef_map)

            found_new = False
            for w in cap_now.Wires():
                wexp = BRepTools_WireExplorer(w.wrapped, cap_now.wrapped)
                ordered = []
                while wexp.More():
                    e = cq.Edge(wexp.Current())
                    is_fil, r_fil, dot_na, adj_f = _classify_cap_edge_fillet(
                        e, cap_now, ef_map, n_cap, max_search_r
                    )
                    p0 = np.array([e.startPoint().x, e.startPoint().y, e.startPoint().z], dtype=float)
                    p1 = np.array([e.endPoint().x, e.endPoint().y, e.endPoint().z], dtype=float)
                    ordered.append({
                        "e": e, "len": float(e.Length()), "is_fil": is_fil,
                        "r_fil": r_fil, "dot_na": dot_na, "adj_f": adj_f,
                        "p0": p0, "p1": p1,
                    })
                    wexp.Next()

                n_ord = len(ordered)
                if n_ord < 3:
                    continue
                fil_indices = [i for i, d in enumerate(ordered) if d["is_fil"]]
                if not fil_indices or len(fil_indices) == n_ord:
                    continue

                # Rotate so index 0 is a filleted edge
                rot = fil_indices[0]
                ordered = ordered[rot:] + ordered[:rot]

                # Extract contiguous sharp gaps bounded by filleted neighbors
                gaps = []
                i = 0
                while i < n_ord:
                    if ordered[i]["is_fil"]:
                        i += 1
                        continue
                    nb_prev = ordered[(i - 1) % n_ord]
                    j = i
                    while j < n_ord and not ordered[j]["is_fil"]:
                        j += 1
                    nb_next = ordered[j % n_ord]
                    gaps.append((nb_prev, ordered[i:j], nb_next))
                    i = j

                for nb_prev, gap_list, nb_next in gaps:
                    # Identify gap by rounded midpoint & length so we don't retry failed gaps
                    gap_len = sum(d["len"] for d in gap_list)
                    g_mid = np.mean([0.5 * (d["p0"] + d["p1"]) for d in gap_list], axis=0)
                    g_key = (round(float(g_mid[0]), 1), round(float(g_mid[1]), 1),
                             round(float(g_mid[2]), 1), round(gap_len, 1))
                    if g_key in tried_keys:
                        continue
                    tried_keys.add(g_key)

                    # 1. Neighbor radius agreement
                    r_prev = nb_prev["r_fil"]
                    r_next = nb_next["r_fil"]
                    if r_prev is None or r_next is None:
                        continue
                    r_avg = 0.5 * (r_prev + r_next)
                    if abs(r_prev - r_next) > max(cfg["r_agree_abs"], cfg["r_agree_rel"] * r_avg):
                        continue
                    r_br = round(r_avg * 20.0) / 20.0
                    if not (0.25 <= r_br <= min(10.0, 0.30 * float(dims[ax]))):
                        continue
                    if gap_len > max(cfg["max_gap_len_abs"], cfg["max_gap_len_r"] * r_br):
                        continue

                    # Find exact junction vertices shared with nb_prev and nb_next
                    def _shared_pt(da, db):
                        best_d, best_p = 1e9, da["p1"]
                        for pa in (da["p0"], da["p1"]):
                            for pb in (db["p0"], db["p1"]):
                                dd = float(np.linalg.norm(pa - pb))
                                if dd < best_d:
                                    best_d, best_p = dd, 0.5 * (pa + pb)
                        return best_p

                    p_junc_prev = _shared_pt(nb_prev, gap_list[0])
                    p_junc_next = _shared_pt(gap_list[-1], nb_next)
                    t_prev_3d = _edge_end_tangent_at(nb_prev["e"], p_junc_prev)
                    t_next_3d = _edge_end_tangent_at(nb_next["e"], p_junc_next)
                    if t_prev_3d is None or t_next_3d is None:
                        continue
                    t_prev_uv = np.array([float(np.dot(t_prev_3d, e_u)), float(np.dot(t_prev_3d, e_v))], dtype=float)
                    t_next_uv = np.array([float(np.dot(t_next_3d, e_u)), float(np.dot(t_next_3d, e_v))], dtype=float)
                    if np.linalg.norm(t_prev_uv) < 0.5 or np.linalg.norm(t_next_uv) < 0.5:
                        continue
                    t_prev_uv /= float(np.linalg.norm(t_prev_uv))
                    t_next_uv /= float(np.linalg.norm(t_next_uv))

                    # 2. Sample points along gap (and exclude tiny setback stubs at ends for fitting)
                    core_edges = list(gap_list)
                    if len(core_edges) > 1 and core_edges[0]["len"] <= 1.25 * r_br:
                        core_edges = core_edges[1:]
                    if len(core_edges) > 1 and core_edges[-1]["len"] <= 1.25 * r_br:
                        core_edges = core_edges[:-1]

                    def _sample_list(dlist):
                        pts = []
                        for d in dlist:
                            ns = max(3, min(30, int(d["len"] / 1.5) + 1))
                            for k in range(ns):
                                p = d["e"].positionAt((k + 0.5) / ns)
                                pts.append([p.x, p.y, p.z])
                        return np.asarray(pts, dtype=float)

                    gap_pts = _sample_list(gap_list)
                    core_pts = _sample_list(core_edges)
                    if len(core_pts) == 0:
                        continue

                    # Confirm source mesh curved fillet along core_pts
                    search_r = max(2.5, 2.0 * r_br + 1.0)
                    hits = 0
                    nd_vals, dz_vals = [], []
                    near_fids = set()
                    for pt in core_pts:
                        nbs = curv_tree.query_ball_point(pt, search_r)
                        if not nbs:
                            continue
                        nb_idx = np.asarray(nbs, dtype=np.int64)
                        d_uv = np.hypot(curv_cents[nb_idx, u_ax] - pt[u_ax],
                                        curv_cents[nb_idx, v_ax] - pt[v_ax])
                        nd_nb = curv_ndot[nb_idx]
                        dz_nb = curv_dz[nb_idx]
                        r_nb = dz_nb / np.maximum(1.0 - nd_nb, 1e-4)
                        ok_nb = (r_nb >= 0.20) & (r_nb <= max_search_r) & (d_uv <= 1.6 * r_br + 0.8)
                        if np.any(ok_nb):
                            hits += 1
                            sel = nb_idx[ok_nb]
                            nd_vals.extend(nd_nb[ok_nb].tolist())
                            dz_vals.extend(dz_nb[ok_nb].tolist())
                            for fi in curv_fids[sel]:
                                near_fids.add(int(fi))

                    cov = hits / float(len(core_pts))
                    if cov < cfg["min_cov"] or len(nd_vals) < 6:
                        continue
                    nd_arr = np.asarray(nd_vals, dtype=float)
                    dz_arr = np.asarray(dz_vals, dtype=float)
                    if float(np.percentile(nd_arr, 85) - np.percentile(nd_arr, 15)) < cfg["min_ndot_spread"]:
                        continue
                    r_src = float(np.median(dz_arr / np.maximum(1.0 - nd_arr, 1e-4)))
                    if abs(r_src - r_br) > max(cfg["r_src_abs"], cfg["r_src_rel"] * r_br):
                        continue

                    band_r = max(2.5, r_br + 1.5)
                    applied_here = False

                    # Strategy A: Pure-analytic TORUS bridge for curved/ellipse/faceted gaps
                    if len(near_fids) >= 8:
                        raw_v = np.unique(np.round(T[sorted(near_fids)].reshape(-1, 3), 5), axis=0)
                        v_dz = (z_f - raw_v[:, ax]) * n_cap_sign
                        v_mask = (v_dz > 0.02 * r_br) & (v_dz < 2.2 * r_br)
                        f_verts = raw_v[v_mask]
                        # Exclude vertices closer to neighbor interiors than to core_pts
                        if len(f_verts) >= 12:
                            nb_int_pts = []
                            for nbd in (nb_prev, nb_next):
                                ns = max(3, min(20, int(nbd["len"] / 2.0) + 1))
                                for k in range(ns):
                                    frac = (k + 0.5) / ns
                                    p = nbd["e"].positionAt(frac)
                                    pt3 = np.array([p.x, p.y, p.z], dtype=float)
                                    if (float(np.linalg.norm(pt3 - p_junc_prev)) > 0.75 * r_br
                                            and float(np.linalg.norm(pt3 - p_junc_next)) > 0.75 * r_br):
                                        nb_int_pts.append(pt3)
                            if nb_int_pts:
                                d_core, _ = cKDTree(core_pts).query(f_verts)
                                d_nb, _ = cKDTree(np.asarray(nb_int_pts, dtype=float)).query(f_verts)
                                keep_v = d_core <= d_nb + 0.15
                                if int(np.count_nonzero(keep_v)) >= 12:
                                    f_verts = f_verts[keep_v]

                        if len(f_verts) >= 12:
                            f_uv = np.column_stack([f_verts[:, u_ax], f_verts[:, v_ax]])
                            f_z = f_verts[:, ax] * n_cap_sign
                            cu, cv, R_tor, t_med, t_p95, _ = _fit_cap_torus_uv(f_uv, f_z, z_cap, r_br)
                            if (0.5 * r_br <= R_tor <= 500.0
                                    and t_med <= max(cfg["torus_med_abs"], cfg["torus_med_rel"] * r_br)
                                    and t_p95 <= max(cfg["torus_p95_abs"], cfg["torus_p95_rel"] * r_br)):
                                rho_v = np.hypot(f_uv[:, 0] - cu, f_uv[:, 1] - cv)
                                is_concave = float(np.median(rho_v)) < R_tor
                                tor_errs = np.abs(np.hypot(rho_v - R_tor, f_z - (z_cap - r_br)) - r_br)
                                inlier_m = tor_errs <= max(0.08, 0.08 * r_br)
                                f_uv_in = f_uv[inlier_m] if int(np.count_nonzero(inlier_m)) >= 8 else f_uv
                                angs = np.degrees(np.arctan2(f_uv_in[:, 1] - cv, f_uv_in[:, 0] - cu))
                                a_mean = math.degrees(math.atan2(
                                    float(np.mean(np.sin(np.radians(angs)))),
                                    float(np.mean(np.cos(np.radians(angs)))),
                                ))
                                da = ((angs - a_mean + 180.0) % 360.0) - 180.0
                                a_lo = a_mean + float(da.min())
                                a_hi = a_mean + float(da.max())
                                span = a_hi - a_lo
                                if 3.0 <= span <= 355.0:
                                    # Check tangent & radial alignment at both ends
                                    q_lo = np.array([cu + R_tor * math.cos(math.radians(a_lo)),
                                                     cv + R_tor * math.sin(math.radians(a_lo))])
                                    q_hi = np.array([cu + R_tor * math.cos(math.radians(a_hi)),
                                                     cv + R_tor * math.sin(math.radians(a_hi))])
                                    t_lo = np.array([-math.sin(math.radians(a_lo)), math.cos(math.radians(a_lo))])
                                    t_hi = np.array([-math.sin(math.radians(a_hi)), math.cos(math.radians(a_hi))])
                                    p_prev_uv = np.array([p_junc_prev[u_ax], p_junc_prev[v_ax]])
                                    p_next_uv = np.array([p_junc_next[u_ax], p_junc_next[v_ax]])

                                    # Pair (a_lo, a_hi) with (prev, next) and trim any overshoot past
                                    # the exact tangency angle where the torus circle meets a straight neighbor
                                    d_direct = float(np.linalg.norm(q_lo - p_prev_uv) + np.linalg.norm(q_hi - p_next_uv))
                                    d_swap = float(np.linalg.norm(q_hi - p_prev_uv) + np.linalg.norm(q_lo - p_next_uv))
                                    end_tol = max(cfg["end_rad_abs"], cfg["end_rad_rel"] * r_br)
                                    along_tol = max(cfg["end_along_abs"], cfg["end_along_rel"] * r_br)

                                    def _trim_to_tangency(a_end, is_hi, pj_uv, t_nb):
                                        # Two angles on circle whose tangent is parallel to t_nb
                                        base_a = math.degrees(math.atan2(t_nb[0], -t_nb[1]))
                                        for cand_a in (base_a, base_a + 180.0):
                                            # Unwrap cand_a near a_end
                                            ca = a_end + (((cand_a - a_end + 180.0) % 360.0) - 180.0)
                                            # Only trim inward (removing overshoot into the neighbor)
                                            inward = (a_lo < ca < a_end) if is_hi else (a_end < ca < a_hi)
                                            if not inward or abs(ca - a_end) > 40.0:
                                                continue
                                            qc = np.array([cu + R_tor * math.cos(math.radians(ca)),
                                                           cv + R_tor * math.sin(math.radians(ca))])
                                            dv = qc - pj_uv
                                            if (abs(float(dv[0] * t_nb[1] - dv[1] * t_nb[0])) <= end_tol
                                                    and abs(float(np.dot(dv, t_nb))) <= along_tol):
                                                return ca + (1.0 if is_hi else -1.0)
                                        return a_end

                                    if d_direct <= d_swap:
                                        a_lo = _trim_to_tangency(a_lo, False, p_prev_uv, t_prev_uv)
                                        a_hi = _trim_to_tangency(a_hi, True, p_next_uv, t_next_uv)
                                    else:
                                        a_hi = _trim_to_tangency(a_hi, True, p_prev_uv, t_prev_uv)
                                        a_lo = _trim_to_tangency(a_lo, False, p_next_uv, t_next_uv)
                                    span = a_hi - a_lo
                                    if not (3.0 <= span <= 355.0):
                                        continue
                                    q_lo = np.array([cu + R_tor * math.cos(math.radians(a_lo)),
                                                     cv + R_tor * math.sin(math.radians(a_lo))])
                                    q_hi = np.array([cu + R_tor * math.cos(math.radians(a_hi)),
                                                     cv + R_tor * math.sin(math.radians(a_hi))])
                                    t_lo = np.array([-math.sin(math.radians(a_lo)), math.cos(math.radians(a_lo))])
                                    t_hi = np.array([-math.sin(math.radians(a_hi)), math.cos(math.radians(a_hi))])
                                    if d_direct <= d_swap:
                                        pairs = [(q_lo, t_lo, p_prev_uv, t_prev_uv), (q_hi, t_hi, p_next_uv, t_next_uv)]
                                    else:
                                        pairs = [(q_hi, t_hi, p_prev_uv, t_prev_uv), (q_lo, t_lo, p_next_uv, t_next_uv)]

                                    ends_ok = True
                                    for q_uv, t_tor, pj_uv, t_nb in pairs:
                                        ang_mis = math.degrees(math.acos(min(1.0, abs(float(np.dot(t_tor, t_nb))))))
                                        diff_uv = q_uv - pj_uv
                                        perp_d = abs(float(diff_uv[0] * t_nb[1] - diff_uv[1] * t_nb[0]))
                                        along_d = abs(float(np.dot(diff_uv, t_nb)))
                                        if (ang_mis > cfg["tangent_deg"]
                                                or perp_d > max(cfg["end_rad_abs"], cfg["end_rad_rel"] * r_br)
                                                or along_d > max(cfg["end_along_abs"], cfg["end_along_rel"] * r_br)):
                                            ends_ok = False
                                            break

                                    if ends_ok:
                                        # Max downward wall tilt along core edges
                                        alpha_max = 0.0
                                        for d in core_edges:
                                            if d["dot_na"] < 0.0:
                                                alpha_max = max(alpha_max, math.degrees(math.asin(min(0.85, -d["dot_na"]))))
                                        alpha_cut = min(60.0, alpha_max + 2.0)
                                        try:
                                            tool = _build_torus_bridge_cutter(
                                                cu, cv, z_cap, R_tor, r_br, a_lo, span,
                                                is_concave, alpha_cut, e_u, e_v, n_cap,
                                            )
                                            if tool is not None and is_concave and alpha_cut > 0.5:
                                                nb_walls = _collect_neighbor_vertical_wall_planes(
                                                    (nb_prev, nb_next), cap_now, ef_map, n_cap,
                                                    cu, cv, e_u, e_v, r_br,
                                                )
                                                if nb_walls:
                                                    tool = _clip_concave_torus_cutter_below_cz(
                                                        tool, z_cap, r_br, n_cap, nb_walls,
                                                    )
                                            if tool is not None:
                                                v0 = float(cur.Volume())
                                                cand = cur.cut(tool)
                                                if (_accept_candidate(cand, check_manifold, solid_tessellates)
                                                        and (base_euler is None or _solid_euler(cand) == base_euler)
                                                        and (v0 - float(cand.Volume()) > 1e-4
                                                             or len(cand.Faces()) != len(cur.Faces()))):
                                                        db = _local_rim_deviation(cur, core_pts, T, band_r)
                                                        da = _local_rim_deviation(cand, core_pts, T, band_r)
                                                        dev_ok = (db is None or da is None or (
                                                            (da[0] < db[0] - 1e-3 or da[1] < db[1] - 1e-3)
                                                            and da[2] <= db[2] + 0.15
                                                        ))
                                                        if dev_ok and _rim_source_fit_ok(cur, cand, core_pts, T, band_r):
                                                            cur = cand
                                                            n_bridged += 1
                                                            applied_here = True
                                                            found_new = True
                                                            break
                                        except Exception:
                                            pass

                    # Strategy B: Pure-analytic tilted-cylinder bridge for straight LINE+PLANE gaps
                    if (not applied_here and len(core_edges) == 1
                            and core_edges[0]["len"] >= max(1.5, 1.5 * r_br)
                            and core_edges[0]["adj_f"] is not None
                            and BRepAdaptor_Curve(core_edges[0]["e"].wrapped).GetType() == GeomAbs_Line
                            and BRepAdaptor_Surface(core_edges[0]["adj_f"]).GetType() == GeomAbs_Plane):
                        ed = core_edges[0]
                        d_vec = ed["p1"] - ed["p0"]
                        L = float(np.linalg.norm(d_vec))
                        ax_e = d_vec / max(L, 1e-12)
                        t_line_uv = np.array([float(np.dot(ax_e, e_u)), float(np.dot(ax_e, e_v))], dtype=float)
                        if np.linalg.norm(t_line_uv) > 0.5:
                            t_line_uv /= float(np.linalg.norm(t_line_uv))
                            ang_p = math.degrees(math.acos(min(1.0, abs(float(np.dot(t_line_uv, t_prev_uv))))))
                            ang_n = math.degrees(math.acos(min(1.0, abs(float(np.dot(t_line_uv, t_next_uv))))))
                            if ang_p <= cfg["tangent_deg"] and ang_n <= cfg["tangent_deg"]:
                                ec_e = ed["e"].Center()
                                n_adj = _edge_outward_normal_on_face(ed["e"].wrapped, ed["adj_f"], (ec_e.x, ec_e.y, ec_e.z))
                                if n_adj is not None:
                                    try:
                                        tool = _build_tilted_line_cutter(ed["p0"], ax_e, L, n_cap, n_adj, r_br)
                                        if tool is not None:
                                            v0 = float(cur.Volume())
                                            cand = cur.cut(tool)
                                            if (_accept_candidate(cand, check_manifold, solid_tessellates)
                                                    and (base_euler is None or _solid_euler(cand) == base_euler)
                                                    and (v0 - float(cand.Volume()) > 1e-4
                                                         or len(cand.Faces()) != len(cur.Faces()))):
                                                    db = _local_rim_deviation(cur, core_pts, T, band_r)
                                                    da = _local_rim_deviation(cand, core_pts, T, band_r)
                                                    dev_ok = (db is None or da is None or (
                                                        (da[0] < db[0] - 1e-3 or da[1] < db[1] - 1e-3)
                                                        and da[2] <= db[2] + 0.15
                                                    ))
                                                    if dev_ok and _rim_source_fit_ok(cur, cand, core_pts, T, band_r):
                                                        cur = cand
                                                        n_bridged += 1
                                                        applied_here = True
                                                        found_new = True
                                                        break
                                    except Exception:
                                        pass
                if found_new:
                    break
            if not found_new:
                break

    return cur, n_bridged


def recover_tilted_and_floor_features(base, faces, comp_fids, bbox, contour_axis,
                                      component_triangles_fn, check_manifold,
                                      solid_tessellates, skip_fillets=False):
    """Run all data-driven pure-analytic passes on an outer-contour solid."""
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

    if not skip_fillets:
        base, n_cr = recover_cap_rim_fillets(
            base, T, N, bbox, contour_axis, check_manifold, solid_tessellates
        )
        if n_cr:
            stats["cap_rim_fillets"] = n_cr

    return base, stats
