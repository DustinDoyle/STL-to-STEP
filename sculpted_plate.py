"""Fallback recovery for filleted plates with sculpted cap/side reliefs.

Handles single-body prismatic plates that have:
  * 4 axial outer corner fillets (radius R_vert) meeting 4 convex quarter-tori
    on one cap plane (R_maj + R_min == R_vert, R_cap == R_min);
  * analytic cylindrical holes (through or counterbored) and optional coaxial
    hole-rim tori; and
  * sculpted cap reliefs (e.g., transverse grip grooves extruded across the
    short axis) and/or side-wall bevel reliefs (e.g., tapered underside side
    bevels) that cause standard prismatic assembly and section-slab recovery
    to fail the fidelity gate.

Only invoked from main.py after the standard pipeline fails fidelity.
Never replaces the retained output unless the recovered solid passes fidelity
or strictly improves BOTH volume error and surface deviation.
"""
from collections import defaultdict
import os
import shutil

import numpy as np


def _unit(v):
    v = np.asarray(v, dtype=float)
    n = float(np.linalg.norm(v))
    return v / n if n > 0.0 else v


def _rdp(pts, eps):
    """Ramer-Douglas-Peucker simplification of an (N, 2) polyline."""
    if len(pts) <= 2:
        return pts
    a, b = pts[0], pts[-1]
    ab = b - a
    lab = float(np.hypot(ab[0], ab[1]))
    if lab < 1e-12:
        return pts[[0, -1]]
    d = np.abs(ab[0] * (pts[:, 1] - a[1]) - ab[1] * (pts[:, 0] - a[0])) / lab
    idx = int(np.argmax(d))
    if d[idx] > eps:
        left = _rdp(pts[:idx + 1], eps)
        right = _rdp(pts[idx:], eps)
        return np.vstack([left[:-1], right])
    return pts[[0, -1]]


def detect_cap_fillet_spec(fillets, tori, bbox):
    """Detect a single cap-perimeter fillet evidenced by 4 convex quarter-tori.

    Returns (ax_idx, side, r_cap, r_vert, matched_fillets) or None.
    Requires 4 distinct rectangular outer corners of bbox and 4 matching
    90-degree axial corner fillets terminating at r_cap from the cap plane.
    """
    if bbox is None or not fillets or not tori or len(tori) < 4:
        return None
    bmin = np.asarray(bbox[:3], dtype=float)
    bmax = np.asarray(bbox[3:], dtype=float)

    groups = defaultdict(list)
    for t in tori:
        if t.get("orientation") != "convex":
            continue
        if t.get("full_major") or t.get("full_minor"):
            continue
        u_span = float(t.get("major_span_deg", t.get("u_span_deg", 0.0)))
        v_span = float(t.get("minor_span_deg", t.get("v_span_deg", 0.0)))
        if not (70.0 <= u_span <= 110.0 and 70.0 <= v_span <= 110.0):
            continue
        r_maj = float(t.get("major_radius", 0.0))
        r_min = float(t.get("minor_radius", 0.0))
        if r_maj <= 1e-6 or r_min <= 1e-6:
            continue
        ax = _unit(t["axis"])
        ax_idx = int(np.argmax(np.abs(ax)))
        if abs(float(ax[ax_idx])) < 0.999:
            continue
        c = np.asarray(t["center"], dtype=float)
        tol_w = max(0.05, 0.02 * r_min)
        side = None
        if abs(c[ax_idx] - (bmax[ax_idx] - r_min)) <= tol_w:
            side = 1
        elif abs(c[ax_idx] - (bmin[ax_idx] + r_min)) <= tol_w:
            side = -1
        if side is not None:
            groups[(ax_idx, side)].append((t, c, r_maj, r_min))

    candidates = []
    for (ax_idx, side), items in groups.items():
        if len(items) != 4:
            continue
        r_mins = [it[3] for it in items]
        r_cap = float(np.median(r_mins))
        tol_r = max(0.05, 0.02 * r_cap)
        if any(abs(rm - r_cap) > tol_r for rm in r_mins):
            continue
        other = [j for j in range(3) if j != ax_idx]
        matched = []
        used = set()
        for _t, c, r_maj, r_min in items:
            r_vert = r_maj + r_min
            tol_v = max(0.05, 0.02 * r_vert)
            tol_uv = max(0.10, 0.02 * r_vert)
            found = None
            for fi, pt in enumerate(fillets):
                if fi in used:
                    continue
                fa = _unit(pt["axis"])
                if abs(float(fa[ax_idx])) < 0.999:
                    continue
                if abs(float(pt["radius"]) - r_vert) > tol_v:
                    continue
                if abs(float(pt.get("angle_span_deg", 0.0)) - 90.0) > 1.0:
                    continue
                fp = np.asarray(pt["point"], dtype=float)
                if float(np.hypot(fp[other[0]] - c[other[0]],
                                  fp[other[1]] - c[other[1]])) <= tol_uv:
                    found = fi
                    break
            if found is None:
                matched = []
                break
            used.add(found)
            matched.append(fillets[found])
        if len(matched) != 4:
            continue

        cap_coord = float(bmax[ax_idx] if side > 0 else bmin[ax_idx])
        corners = set()
        r_verts = []
        valid = True
        for (_t, c, r_maj, r_min), pt in zip(items, matched):
            r_vert = r_maj + r_min
            r_verts.append(r_vert)
            tol = max(0.10, 0.02 * r_vert)
            corner = []
            for j in other:
                if abs(c[j] - (bmin[j] + r_vert)) <= tol:
                    corner.append(0)
                elif abs(c[j] - (bmax[j] - r_vert)) <= tol:
                    corner.append(1)
                else:
                    valid = False
                    corner.append(-1)
            corners.add(tuple(corner))
            fa = _unit(pt["axis"])
            fp = np.asarray(pt["point"], dtype=float)
            ends = [float(fp[ax_idx] + fa[ax_idx] * float(t))
                    for t in pt["axial_span"]]
            cap_end = max(ends) if side > 0 else min(ends)
            if abs(cap_end - (cap_coord - side * r_min)) > max(0.15, 0.05 * r_min):
                valid = False
        if valid and len(corners) == 4:
            candidates.append((ax_idx, side, r_cap, float(np.median(r_verts)), matched))

    if len(candidates) != 1:
        return None
    return candidates[0]


def _build_analytic_base(bbox, ax_idx, side, r_cap, corner_fillets, holes, tori):
    """Build the pure-analytic rounded-corner plate with holes and rim tori."""
    import cadquery as cq
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.BRepFilletAPI import BRepFilletAPI_MakeFillet
    from OCP.BRepTools import BRepTools
    from OCP.GeomAbs import GeomAbs_Circle
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS
    import assemble
    from reconstruct import check_manifold

    bmin = np.asarray(bbox[:3], dtype=float)
    bmax = np.asarray(bbox[3:], dtype=float)
    other = [j for j in range(3) if j != ax_idx]

    base = cq.Solid.makeBox(
        float(bmax[0] - bmin[0]),
        float(bmax[1] - bmin[1]),
        float(bmax[2] - bmin[2]),
        cq.Vector(float(bmin[0]), float(bmin[1]), float(bmin[2])),
    )

    # Extend the 4 outer corner fillets across the full axial height.
    for pt in corner_fillets:
        ext = dict(pt)
        fa = _unit(ext["axis"])
        fp = np.asarray(ext["point"], dtype=float)
        t_a = (float(bmin[ax_idx]) - float(fp[ax_idx])) / float(fa[ax_idx])
        t_b = (float(bmax[ax_idx]) - float(fp[ax_idx])) / float(fa[ax_idx])
        ext["axial_span"] = [min(t_a, t_b) - 0.5, max(t_a, t_b) + 0.5]
        base = base.cut(assemble.build_fillet_tool(ext), tol=assemble.FUZZ_TOL)
        base = assemble._clean_fillet_cut_result(base)

    # Collect coaxial hole-rim tori for axial span extension and rim filleting.
    rim_tori = []
    for t in (tori or []):
        if not t.get("full_major") or t.get("full_minor"):
            continue
        ta = _unit(t["axis"])
        if abs(float(ta[ax_idx])) < 0.999:
            continue
        v_span = float(t.get("minor_span_deg", t.get("v_span_deg", 0.0)))
        if not (65.0 <= v_span <= 115.0):
            continue
        r_min = float(t.get("minor_radius", 0.0))
        r_maj = float(t.get("major_radius", 0.0))
        if r_min > 1e-4 and r_maj > 1e-4:
            rim_tori.append(t)

    # Propagate rim tori across identical-radius axial holes whose axial span
    # stops at the same rim offset (when primitives.py detects a rim torus on
    # one of several identical counterbored holes).
    if rim_tori:
        extra_tori = []
        for h in holes:
            ha = _unit(h["axis"])
            if abs(float(ha[ax_idx])) < 0.999:
                continue
            hp = np.asarray(h["point"], dtype=float)
            R = float(h["radius"])
            t0, t1 = (float(x) for x in h["axial_span"])
            lo_h, hi_h = min(float(hp[ax_idx] + ha[ax_idx] * t0),
                             float(hp[ax_idx] + ha[ax_idx] * t1)), max(
                             float(hp[ax_idx] + ha[ax_idx] * t0),
                             float(hp[ax_idx] + ha[ax_idx] * t1))
            for t in rim_tori:
                tc = np.asarray(t["center"], dtype=float)
                if np.hypot(tc[other[0]] - hp[other[0]],
                            tc[other[1]] - hp[other[1]]) <= max(0.15, 0.05 * R):
                    continue
                rmaj = float(t["major_radius"])
                rmin = float(t["minor_radius"])
                tol_r = max(0.05, 0.03 * R)
                r_exp = (rmaj - rmin) if t.get("orientation") == "convex" else (rmaj + rmin)
                if abs(r_exp - R) > tol_r:
                    continue
                # Check if this hole's axial span ends right at tc[ax_idx]
                if abs(lo_h - float(tc[ax_idx])) <= 0.15 or abs(hi_h - float(tc[ax_idx])) <= 0.15:
                    # Avoid duplicating an already-present torus on this hole.
                    dup = any(
                        np.hypot(np.asarray(et["center"])[other[0]] - hp[other[0]],
                                 np.asarray(et["center"])[other[1]] - hp[other[1]]) <= 0.2
                        and abs(float(et["center"][ax_idx]) - float(tc[ax_idx])) <= 0.2
                        for et in rim_tori + extra_tori
                    )
                    if not dup:
                        nt = dict(t)
                        nc = tc.copy()
                        nc[other[0]] = float(hp[other[0]])
                        nc[other[1]] = float(hp[other[1]])
                        nt["center"] = nc.tolist()
                        extra_tori.append(nt)
        rim_tori.extend(extra_tori)

    # Prepare axial holes (group coaxial counterbored bores so no thin step
    # membrane remains between a through-bore and its counterbore).
    hole_specs = []
    for h in holes:
        ha = _unit(h["axis"])
        hp = np.asarray(h["point"], dtype=float)
        R = float(h["radius"])
        t0, t1 = (float(x) for x in h["axial_span"])
        w0 = float(hp[ax_idx] + ha[ax_idx] * t0)
        w1 = float(hp[ax_idx] + ha[ax_idx] * t1)
        lo_w, hi_w = min(w0, w1), max(w0, w1)
        if abs(float(ha[ax_idx])) >= 0.999:
            for t in rim_tori:
                tc = np.asarray(t["center"], dtype=float)
                if np.hypot(tc[other[0]] - hp[other[0]],
                            tc[other[1]] - hp[other[1]]) > max(0.15, 0.05 * R):
                    continue
                rmaj = float(t["major_radius"])
                rmin = float(t["minor_radius"])
                tol_r = max(0.05, 0.03 * R)
                if abs((rmaj - rmin) - R) <= tol_r or abs((rmaj + rmin) - R) <= tol_r:
                    lo_w = min(lo_w, float(tc[ax_idx]) - rmin)
                    hi_w = max(hi_w, float(tc[ax_idx]) + rmin)
            if lo_w - float(bmin[ax_idx]) <= 0.6:
                lo_w = float(bmin[ax_idx]) - 1.0
            if float(bmax[ax_idx]) - hi_w <= 0.6:
                hi_w = float(bmax[ax_idx]) + 1.0
            hole_specs.append([hp, ha, R, lo_w, hi_w, True])
        else:
            hole_specs.append([hp, ha, R, t0, t1, False])

    # Bridge small axial gaps between coaxial axial holes (e.g., counterbore step).
    for i in range(len(hole_specs)):
        if not hole_specs[i][5]:
            continue
        for j in range(i + 1, len(hole_specs)):
            if not hole_specs[j][5]:
                continue
            p_i, _, r_i, lo_i, hi_i, _ = hole_specs[i]
            p_j, _, r_j, lo_j, hi_j, _ = hole_specs[j]
            if np.hypot(p_i[other[0]] - p_j[other[0]],
                        p_i[other[1]] - p_j[other[1]]) > max(0.15, 0.05 * min(r_i, r_j)):
                continue
            # Extend smaller bore into the larger bore to ensure clean union of voids.
            small, big = (i, j) if r_i < r_j else (j, i)
            s_lo, s_hi = hole_specs[small][3], hole_specs[small][4]
            b_lo, b_hi = hole_specs[big][3], hole_specs[big][4]
            if 0.0 <= b_lo - s_hi <= 1.2:
                hole_specs[small][4] = b_lo + 0.2
            elif 0.0 <= s_lo - b_hi <= 1.2:
                hole_specs[small][3] = b_hi - 0.2

    for hp, ha, R, lo_v, hi_v, is_axial in hole_specs:
        if is_axial:
            ax_vec = np.zeros(3)
            ax_vec[ax_idx] = 1.0
            origin = hp.copy()
            origin[ax_idx] = lo_v
            cyl = cq.Solid.makeCylinder(
                R, float(hi_v - lo_v),
                cq.Vector(float(origin[0]), float(origin[1]), float(origin[2])),
                cq.Vector(float(ax_vec[0]), float(ax_vec[1]), float(ax_vec[2])),
                360.0,
            )
        else:
            origin = hp + ha * min(lo_v, hi_v)
            cyl = cq.Solid.makeCylinder(
                R, abs(float(hi_v - lo_v)),
                cq.Vector(float(origin[0]), float(origin[1]), float(origin[2])),
                cq.Vector(float(ha[0]), float(ha[1]), float(ha[2])),
                360.0,
            )
        base = base.cut(cyl, tol=assemble.FUZZ_TOL)

    # Apply native OCCT OuterWire fillet of radius r_cap on the evidenced cap.
    cap_coord = float(bmax[ax_idx] if side > 0 else bmin[ax_idx])
    tol_c = max(0.05, 0.02 * r_cap)
    cap_face = None
    for f in base.Faces():
        if f.geomType() != "PLANE":
            continue
        nv = f.normalAt()
        if side * (nv.x, nv.y, nv.z)[ax_idx] < 0.999:
            continue
        bb = f.BoundingBox()
        fc = (bb.xmax if side > 0 else bb.xmin,
              bb.ymax if side > 0 else bb.ymin,
              bb.zmax if side > 0 else bb.zmin)[ax_idx]
        if abs(fc - cap_coord) <= tol_c:
            cap_face = f
            break
    if cap_face is None:
        return None

    ow = BRepTools.OuterWire_s(cap_face.wrapped)
    mk = BRepFilletAPI_MakeFillet(base.wrapped)
    exp = TopExp_Explorer(ow, TopAbs_EDGE)
    n_edges = 0
    while exp.More():
        mk.Add(float(r_cap), TopoDS.Edge_s(exp.Current()))
        n_edges += 1
        exp.Next()
    if n_edges < 4:
        return None
    mk.Build()
    if not mk.IsDone():
        return None
    cand = cq.Shape.cast(mk.Shape()).clean()
    sols = cand.Solids() if isinstance(cand, cq.Compound) else [cand]
    if len(sols) != 1 or not sols[0].isValid() or check_manifold(sols[0]) != 0:
        return None
    base = sols[0]

    # Apply native fillets for coaxial hole-rim tori.
    if rim_tori:
        mk_rim = BRepFilletAPI_MakeFillet(base.wrapped)
        n_rim = 0
        for e in base.Edges():
            c = BRepAdaptor_Curve(e.wrapped)
            if c.GetType() != GeomAbs_Circle:
                continue
            circ = c.Circle()
            er = float(circ.Radius())
            eloc = circ.Location()
            ep = np.array([eloc.X(), eloc.Y(), eloc.Z()], dtype=float)
            for t in rim_tori:
                tc = np.asarray(t["center"], dtype=float)
                rmaj = float(t["major_radius"])
                rmin = float(t["minor_radius"])
                if np.hypot(ep[other[0]] - tc[other[0]],
                            ep[other[1]] - tc[other[1]]) > max(0.15, 0.05 * er):
                    continue
                r_expected = (rmaj - rmin) if t.get("orientation") == "convex" else (rmaj + rmin)
                if abs(er - r_expected) > max(0.05, 0.03 * er):
                    continue
                if abs(abs(ep[ax_idx] - tc[ax_idx]) - rmin) <= max(0.08, 0.1 * rmin):
                    mk_rim.Add(rmin, e.wrapped)
                    n_rim += 1
                    break
        if n_rim:
            try:
                mk_rim.Build()
                if mk_rim.IsDone():
                    c2 = cq.Shape.cast(mk_rim.Shape()).clean()
                    s2 = c2.Solids() if isinstance(c2, cq.Compound) else [c2]
                    if len(s2) == 1 and s2[0].isValid() and check_manifold(s2[0]) == 0:
                        base = s2[0]
            except Exception:
                pass

    return base


def _slice_axis_profile(mesh, slice_axis, slice_val, sample_axis, sample_vals,
                        val_axis, take_max=True):
    """Intersect mesh with plane x[slice_axis]=slice_val and return extreme
    x[val_axis] at each coordinate along sample_axis."""
    import trimesh

    normal = np.zeros(3)
    normal[slice_axis] = 1.0
    origin = np.zeros(3)
    origin[slice_axis] = float(slice_val)
    seg = trimesh.intersections.mesh_plane(mesh, normal, origin)
    out = np.full(len(sample_vals), np.nan)
    if len(seg) == 0:
        return out
    a, b = seg[:, 0], seg[:, 1]
    sa, sb = a[:, sample_axis], b[:, sample_axis]
    va, vb = a[:, val_axis], b[:, val_axis]
    diff = sb - sa
    nonzero = diff != 0.0
    sa, sb, va, vb, diff = sa[nonzero], sb[nonzero], va[nonzero], vb[nonzero], diff[nonzero]
    for i, sv in enumerate(sample_vals):
        mask = (sa - sv) * (sb - sv) <= 0.0
        if mask.any():
            vals = va[mask] + (sv - sa[mask]) / diff[mask] * (vb[mask] - va[mask])
            out[i] = float(vals.max() if take_max else vals.min())
    return out


def _apply_transverse_cap_relief(solid, mesh, bbox, ax_idx, side, r_cap, r_vert, holes):
    """Cut a consistent transverse relief (e.g. grip grooves) on the cap face."""
    import cadquery as cq
    from reconstruct import check_manifold

    bmin = np.asarray(bbox[:3], dtype=float)
    bmax = np.asarray(bbox[3:], dtype=float)
    other = [j for j in range(3) if j != ax_idx]
    # Extrude along the shorter in-plane axis u; profile varies along longer axis v.
    u_ax, v_ax = sorted(other, key=lambda j: float(bmax[j] - bmin[j]))
    cap_coord = float(bmax[ax_idx] if side > 0 else bmin[ax_idx])

    # Choose two interior u-lines on the flat cap that stay clear of all holes.
    u_lo = float(bmin[u_ax]) + r_cap + 0.5
    u_hi = float(bmax[u_ax]) - r_cap - 0.5
    if u_hi - u_lo < 2.0:
        return solid, False

    hole_u_ranges = []
    for h in holes:
        hp = np.asarray(h["point"], dtype=float)
        hr = float(h["radius"]) + 0.6
        hole_u_ranges.append((float(hp[u_ax]) - hr, float(hp[u_ax]) + hr))

    u_cands = np.linspace(u_lo + 0.5, u_hi - 0.5, 17)
    clear_u = [float(u) for u in u_cands
               if all(not (lo_h <= u <= hi_h) for lo_h, hi_h in hole_u_ranges)]
    if len(clear_u) < 2:
        return solid, False
    u_a, u_b = clear_u[0], clear_u[-1]

    v_lo = float(bmin[v_ax]) + r_vert
    v_hi = float(bmax[v_ax]) - r_vert
    if v_hi - v_lo < 4.0:
        return solid, False
    n_v = max(120, int(round((v_hi - v_lo) / 0.10)) + 1)
    v_samples = np.linspace(v_lo, v_hi, n_v)

    p_a = _slice_axis_profile(mesh, u_ax, u_a, v_ax, v_samples, ax_idx, take_max=(side > 0))
    p_b = _slice_axis_profile(mesh, u_ax, u_b, v_ax, v_samples, ax_idx, take_max=(side > 0))
    valid = np.isfinite(p_a) & np.isfinite(p_b)
    if np.count_nonzero(valid) < 20:
        return solid, False

    # Require transverse consistency across the flat cap.
    if float(np.max(np.abs(p_a[valid] - p_b[valid]))) > 0.10:
        return solid, False

    prof = 0.5 * (p_a + p_b)
    depth = (cap_coord - prof) if side > 0 else (prof - cap_coord)
    dep = np.where(valid & (depth > 0.02))[0]
    if len(dep) < 5 or float(np.nanmax(depth[valid])) < 0.15:
        return solid, False

    i0 = max(0, int(dep[0]) - 2)
    i1 = min(len(v_samples) - 1, int(dep[-1]) + 2)
    vs = v_samples[i0:i1 + 1]
    ws = prof[i0:i1 + 1]
    if not np.all(np.isfinite(ws)):
        return solid, False
    if side > 0:
        ws = np.minimum(ws, cap_coord + 0.05)
        w_out = cap_coord + 1.0
    else:
        ws = np.maximum(ws, cap_coord - 0.05)
        w_out = cap_coord - 1.0

    pts_vw = _rdp(np.column_stack([vs, ws]), 0.04)
    if len(pts_vw) < 3:
        return solid, False

    # Build extruded cutting solid along u_ax in world coordinates.
    u_start = float(bmin[u_ax]) - 1.0
    u_len = float(bmax[u_ax] - bmin[u_ax]) + 2.0
    x_dir = np.zeros(3); x_dir[v_ax] = 1.0
    n_dir = np.zeros(3); n_dir[u_ax] = 1.0
    # Ensure right-handed plane so local y maps cleanly to +w_ax or -w_ax.
    y_dir = np.cross(n_dir, x_dir)
    y_sign = float(y_dir[ax_idx])
    origin = np.zeros(3); origin[u_ax] = u_start
    plane = cq.Plane(
        origin=cq.Vector(*origin),
        xDir=cq.Vector(*x_dir),
        normal=cq.Vector(*n_dir),
    )
    loop = [(float(v), float(y_sign * w)) for v, w in pts_vw]
    loop.append((float(pts_vw[-1, 0]), float(y_sign * w_out)))
    loop.append((float(pts_vw[0, 0]), float(y_sign * w_out)))
    tool = cq.Workplane(plane).polyline(loop).close().extrude(u_len).val()
    cand = solid.cut(tool)
    sols = cand.Solids() if isinstance(cand, cq.Compound) else [cand]
    if len(sols) == 1 and sols[0].isValid() and check_manifold(sols[0]) == 0:
        return sols[0], True
    return solid, False


def _apply_side_bevel_reliefs(solid, mesh, bbox, ax_idx, side, r_cap, r_vert):
    """Cut tapered side-wall reliefs (e.g. underside bevels) via ruled lofts."""
    import cadquery as cq
    from OCP.BRepOffsetAPI import BRepOffsetAPI_ThruSections
    from reconstruct import check_manifold

    bmin = np.asarray(bbox[:3], dtype=float)
    bmax = np.asarray(bbox[3:], dtype=float)
    other = [j for j in range(3) if j != ax_idx]
    u_ax, v_ax = sorted(other, key=lambda j: float(bmax[j] - bmin[j]))

    # Search on the side opposite the filleted cap.
    w_opp = float(bmin[ax_idx] if side > 0 else bmax[ax_idx])
    w_lim = float((bmax[ax_idx] - r_cap - 0.5) if side > 0 else (bmin[ax_idx] + r_cap + 0.5))
    w_dir = 1.0 if side > 0 else -1.0  # points from opposite cap toward filleted cap
    w_span = (w_lim - w_opp) * w_dir
    if w_span < 1.0:
        return solid, 0

    v_lo_all = float(bmin[v_ax]) + r_vert
    v_hi_all = float(bmax[v_ax]) - r_vert
    if v_hi_all - v_lo_all < 4.0:
        return solid, 0
    v_dense = np.linspace(v_lo_all, v_hi_all, max(160, int(round((v_hi_all - v_lo_all) / 0.20))))

    n_applied = 0
    for u_side, u_wall in ((-1, float(bmin[u_ax])), (1, float(bmax[u_ax]))):
        # Probe near the opposite cap to check for an inward wall recess.
        w_base = w_opp + w_dir * 0.02
        u0 = _slice_axis_profile(mesh, ax_idx, w_base, v_ax, v_dense, u_ax,
                                 take_max=(u_side > 0))
        valid0 = np.isfinite(u0)
        if np.count_nonzero(valid0) < 20:
            continue
        recess0 = ((u0 - u_wall) if u_side < 0 else (u_wall - u0))
        active = np.where(valid0 & (recess0 > 0.05))[0]
        if len(active) < 8 or float(np.nanmax(recess0[valid0])) < 0.25:
            continue

        # Find the axial extent of the bevel by probing along w.
        w_probes = np.linspace(0.02, w_span, 24)
        max_h = 0.0
        for dh in w_probes:
            uq = _slice_axis_profile(mesh, ax_idx, w_opp + w_dir * float(dh),
                                     v_ax, v_dense[active], u_ax,
                                     take_max=(u_side > 0))
            vq = np.isfinite(uq)
            if vq.any():
                rq = (uq[vq] - u_wall) if u_side < 0 else (u_wall - uq[vq])
                if float(rq.max()) > 0.05:
                    max_h = float(dh)
        if max_h < 0.5:
            continue
        # Refine upper w bound slightly above max_h.
        h_top = min(w_span, max_h + 0.35)
        v_lo = float(v_dense[max(0, int(active[0]) - 8)])
        v_hi = float(v_dense[min(len(v_dense) - 1, int(active[-1]) + 8)])
        sub = valid0 & (v_dense >= v_lo) & (v_dense <= v_hi)
        knots = _rdp(np.column_stack([v_dense[sub], u0[sub]]), 0.04)[:, 0]
        t_len = min(10.0, 0.25 * (v_hi - v_lo))
        v_grid = np.unique(np.concatenate([
            knots,
            np.linspace(v_lo, v_lo + t_len, 8),
            np.linspace(v_hi - t_len, v_hi, 8),
        ]))
        v_grid.sort()

        # Non-uniform heights concentrated slightly toward the bottom curve.
        fracs = np.array([0.0, 0.07, 0.16, 0.28, 0.44, 0.62, 0.82, 0.96, 1.0])
        h_levels = [-0.5] + [max(0.02, float(f * h_top)) for f in fracs]

        u_outer = u_wall + u_side * 1.0
        x_dir = np.zeros(3); x_dir[u_ax] = 1.0
        n_dir = np.zeros(3); n_dir[ax_idx] = 1.0
        y_dir = np.cross(n_dir, x_dir)
        y_sign = float(y_dir[v_ax])

        loft = BRepOffsetAPI_ThruSections(True, True)
        for dh in h_levels:
            w_actual = w_opp + w_dir * dh
            w_query = w_opp + w_dir * max(0.02, dh)
            us = _slice_axis_profile(mesh, ax_idx, w_query, v_ax, v_grid, u_ax,
                                     take_max=(u_side > 0))
            us = np.where(np.isfinite(us), us, u_wall)
            us = np.maximum(us, u_wall) if u_side < 0 else np.minimum(us, u_wall)
            origin = np.zeros(3); origin[ax_idx] = w_actual
            plane = cq.Plane(
                origin=cq.Vector(*origin),
                xDir=cq.Vector(*x_dir),
                normal=cq.Vector(*n_dir),
            )
            pts = ([(float(u_outer), float(y_sign * v_grid[0]))]
                   + [(float(uu), float(y_sign * vv)) for vv, uu in zip(v_grid, us)]
                   + [(float(u_outer), float(y_sign * v_grid[-1]))])
            wire = cq.Workplane(plane).polyline(pts).close().val()
            loft.AddWire(wire.wrapped)
        try:
            loft.Build()
            if not loft.IsDone():
                continue
            tool = cq.Shape.cast(loft.Shape())
            cand = solid.cut(tool)
            sols = cand.Solids() if isinstance(cand, cq.Compound) else [cand]
            if len(sols) == 1 and sols[0].isValid() and check_manifold(sols[0]) == 0:
                solid = sols[0]
                n_applied += 1
        except Exception as exc:
            print(f"  sculpted_plate: side {u_side} bevel skipped: {exc}")

    return solid, n_applied


def _measure_solid(in_path, solid):
    """Return (passed, volume_error, max_deviation, topo_ok) against in_path."""
    import fidelity

    inputs = fidelity._load_input(in_path)
    if len(inputs) != 1:
        return False, float("inf"), float("inf"), False
    a = inputs[0]
    b = fidelity._solid_body(solid)
    verr = abs(b["volume"] - a["volume"]) / a["volume"] if a["volume"] > 0 else float("inf")
    d_in = fidelity._distances(fidelity._sample(a), b)
    d_out = fidelity._distances(fidelity._sample(b), a)
    dev = float(max(d_in.max(), d_out.max()))
    limit = max(fidelity.MIN_DEVIATION_ABS, fidelity.MAX_DEVIATION_REL * a["diag"])
    topo = bool(a["euler"] == b["euler"] and a["closed"] == b["closed"] and b["closed"])
    passed = bool(
        topo and np.isfinite(verr) and verr <= fidelity.MAX_VOLUME_ERROR
        and np.isfinite(dev) and dev <= limit
    )
    return passed, float(verr), dev, topo


def recover(in_path, out_path, hinge_json, tori, existing_solids=None, td=None,
            collector=None):
    """Attempt sculpted-plate fallback recovery after a fidelity failure.

    Returns (solids, faithful) if accepted, else (None, False).
    Never accepts a candidate with worse volume error than existing_solids.
    """
    import json
    import tempfile
    import cadquery as cq
    import trimesh
    import assemble
    import fidelity
    import stl_io
    from reconstruct import check_manifold

    if not tori or len(tori) < 4 or not os.path.isfile(hinge_json):
        return None, False

    mesh = trimesh.load(in_path, file_type="stl")
    if not isinstance(mesh, trimesh.Trimesh) or not mesh.is_watertight:
        return None, False
    lo, hi = np.asarray(mesh.bounds, dtype=float)
    bbox = tuple(float(x) for x in [*lo, *hi])

    with open(hinge_json, encoding="utf-8") as fh:
        doc = json.load(fh)
    patches = [p for p in doc.get("patches", []) if p.get("type") != "plane" and "axis" in p]
    if not patches:
        return None, False

    faces = stl_io.load_faces(in_path)
    classes = defaultdict(list)
    for pt in patches:
        classes[assemble.classify_patch(pt, faces)].append(pt)
    if classes.get("boss"):
        return None, False

    spec = detect_cap_fillet_spec(classes.get("fillet", []), tori, bbox)
    if spec is None:
        return None, False
    ax_idx, side, r_cap, r_vert, corner_fillets = spec
    holes = assemble._dedup_hole_patches(classes.get("hole", []))

    base = _build_analytic_base(bbox, ax_idx, side, r_cap, corner_fillets, holes, tori)
    if base is None:
        return None, False

    def _try_candidate(cand_solid, label):
        if cand_solid is None or not cand_solid.isValid() or check_manifold(cand_solid) != 0:
            return None, False
        cand_path = os.path.join(td, f"sculpted_plate_{label}.step")
        cq.exporters.export(cand_solid, cand_path)
        alt = cq.importers.importStep(cand_path).solids().vals()
        if len(alt) != 1:
            return None, False
        cand_pass, cand_verr, cand_dev, cand_topo = _measure_solid(in_path, alt[0])
        if not cand_topo:
            return None, False
        accept = False
        if cand_pass:
            accept = True
        elif existing_solids and len(existing_solids) == 1:
            _, old_verr, old_dev, _ = _measure_solid(in_path, existing_solids[0])
            # Strict improvement on BOTH volume error and surface deviation.
            if cand_verr < old_verr and cand_dev < old_dev:
                accept = True
        if not accept:
            return None, False
        faithful = (fidelity.check(in_path, alt) if collector is None else
                    fidelity.check(in_path, alt, collector=collector))
        shutil.copyfile(cand_path, out_path)
        return alt, faithful

    own_td = None
    if td is None:
        own_td = tempfile.TemporaryDirectory(prefix="cadrev_sculpted_")
        td = own_td.name
    try:
        # 1) Preferred pure-analytic relief path: general cylindrical groove
        #    patterns + general lengthwise tangent fillets (and optional chamfers).
        try:
            import analytic_relief

            planes = analytic_relief.detect_major_planes(mesh)
            groove_pats = analytic_relief.detect_cylindrical_grooves(mesh, planes=planes)
            a_solid = base
            n_grooves = 0
            n_groove_fillets = 0
            for pat in groove_pats:
                if pat.get("edge_fillet_radius"):
                    fil_solid, n_fil = analytic_relief.cut_cylindrical_grooves(
                        a_solid, pat, include_edge_fillets=True)
                    sharp_solid, n_sh = analytic_relief.cut_cylindrical_grooves(
                        a_solid, pat, include_edge_fillets=False)
                    use_fil = False
                    if n_fil == n_sh and n_fil > 0:
                        _, v_sh, d_sh, t_sh = _measure_solid(in_path, sharp_solid)
                        _, v_fl, d_fl, t_fl = _measure_solid(in_path, fil_solid)
                        if t_fl and (not t_sh or (v_fl <= v_sh + 1e-4 and d_fl <= d_sh + 1e-4)):
                            use_fil = True
                    if use_fil:
                        a_solid = fil_solid
                        n_grooves += n_fil
                        n_groove_fillets += n_fil
                    else:
                        a_solid = sharp_solid
                        n_grooves += n_sh
                else:
                    a_solid, n_cut = analytic_relief.cut_cylindrical_grooves(a_solid, pat)
                    n_grooves += n_cut

            cap_n = np.zeros(3)
            cap_n[ax_idx] = float(side)
            n_fillets = 0
            for f in analytic_relief.detect_lengthwise_fillets(mesh, planes=planes):
                if f.get("adjacent_plane") is None:
                    continue
                adj_n = f["adjacent_plane"]["normal"]
                if float(np.dot(adj_n, cap_n)) > 0.5 and abs(f["radius"] - r_cap) <= 0.20 * r_cap:
                    continue
                cand, ok = analytic_relief.cut_lengthwise_fillet(a_solid, f)
                if ok and cand.Volume() < a_solid.Volume() - 0.5:
                    a_solid = cand
                    n_fillets += 1

            n_toroidal = 0
            for tf in analytic_relief.detect_toroidal_fillets(mesh, planes=planes):
                if tf.get("convexity") != "convex":
                    continue
                # Skip tori already built on the analytic base (cap corners or hole rims)
                tc = np.asarray(tf["center_3d"], dtype=float)
                tr_min = float(tf["minor_radius"])
                already = False
                for bt in tori:
                    bc = np.asarray(bt["center"], dtype=float)
                    if (float(np.linalg.norm(tc - bc)) <= max(0.5, 0.25 * tr_min)
                            and abs(tr_min - float(bt["minor_radius"])) <= max(0.15, 0.15 * tr_min)):
                        already = True
                        break
                if already:
                    continue
                cand, ok = analytic_relief.cut_toroidal_fillet(a_solid, tf)
                if ok and cand.Volume() < a_solid.Volume() - 0.5:
                    _, cur_v, cur_d, _ = _measure_solid(in_path, a_solid)
                    _, new_v, new_d, new_t = _measure_solid(in_path, cand)
                    if new_t and new_v <= cur_v + 1e-4 and new_d <= cur_d + 1e-4:
                        a_solid = cand
                        n_toroidal += 1

            if n_grooves > 0 or n_fillets > 0 or n_toroidal > 0:
                alt, faithful = _try_candidate(a_solid, "analytic")
                if alt is not None:
                    print(f"main: accepted analytic sculpted-plate fallback "
                          f"(grooves={n_grooves}, groove_fillets={n_groove_fillets}, lengthwise_fillets={n_fillets}, toroidal_fillets={n_toroidal}, "
                          f"faithful={faithful})")
                    return alt, faithful
        except Exception as exc:
            print(f"  sculpted_plate: analytic relief path skipped: {exc}")

        # 2) Last-resort polyline/loft sculpted fallback (only when analytic
        #    detectors found nothing or could not beat the standard baseline).
        solid, got_cap_relief = _apply_transverse_cap_relief(
            base, mesh, bbox, ax_idx, side, r_cap, r_vert, holes)
        solid, n_bevels = _apply_side_bevel_reliefs(
            solid, mesh, bbox, ax_idx, side, r_cap, r_vert)
        if not got_cap_relief and n_bevels == 0:
            return None, False

        alt, faithful = _try_candidate(solid, "sculpted")
        if alt is not None:
            print(f"main: accepted sculpted-plate fallback "
                  f"(cap_relief={int(got_cap_relief)}, side_bevels={n_bevels}, "
                  f"faithful={faithful})")
            return alt, faithful
        return None, False
    finally:
        if own_td is not None:
            own_td.cleanup()
