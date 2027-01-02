"""Analytic multi-slab section-contour recovery for prismatic / stepped bodies.

Given a single connected component triangle array T (shape (N, 3, 3)),
slices the mesh perpendicular to a principal axis at its dominant planar
levels (with bounded 1-level adaptive subdivision where the cross-section area
changes markedly), fits each closed 2D cross-section loop strictly to analytic
line segments and circular arcs (0 BSplines), extrudes and fuses the slabs,
and optionally cuts detected conical features (e.g. countersinks).

All work is performed in component-local coordinates shifted by the bounding
box minimum so parts far from the world origin do not suffer float precision
loss, then translated back to world coordinates.
"""

import collections
import numpy as np

# Cross-slab loop canonicalization (see _canonicalize_loop).
_CANONICALIZE_LOOPS = True


def _poly_area_2d(p):
    p = np.asarray(p, dtype=float)
    return 0.5 * float(
        np.dot(p[:, 0], np.roll(p[:, 1], -1))
        - np.dot(p[:, 1], np.roll(p[:, 0], -1))
    )


def _point_in_poly_2d(pt, poly):
    x, y = float(pt[0]), float(pt[1])
    a = poly
    b = np.roll(poly, -1, axis=0)
    cond = (a[:, 1] > y) != (b[:, 1] > y)
    aa = a[cond]
    bb = b[cond]
    if not len(aa):
        return False
    xx = aa[:, 0] + (y - aa[:, 1]) * (bb[:, 0] - aa[:, 0]) / (bb[:, 1] - aa[:, 1])
    return bool(np.count_nonzero(x < xx) % 2)


def _mesh_from_triangles(T):
    """Deduplicate vertices of triangle array T (N,3,3) -> local body dict."""
    T = np.asarray(T, dtype=float)
    origin = T.reshape(-1, 3).min(axis=0).copy()
    Tloc = T - origin
    pts = Tloc.reshape(-1, 3)
    keys = np.round(pts * 1e5).astype(np.int64)
    _, first, inv = np.unique(keys, axis=0, return_index=True, return_inverse=True)
    v = pts[first]
    f = inv.reshape(-1, 3)
    deg = (f[:, 0] == f[:, 1]) | (f[:, 1] == f[:, 2]) | (f[:, 2] == f[:, 0])
    if np.any(deg):
        f = f[~deg]
    lo = v.min(axis=0)
    hi = v.max(axis=0)
    tri = v[f]
    vol = abs(float(
        np.einsum("ij,ij->i", tri[:, 0], np.cross(tri[:, 1], tri[:, 2])).sum()
    ) / 6.0)
    e01 = np.sort(f[:, [0, 1]], axis=1)
    e12 = np.sort(f[:, [1, 2]], axis=1)
    e20 = np.sort(f[:, [2, 0]], axis=1)
    edges = np.vstack([e01, e12, e20])
    n_edges = len(np.unique(edges, axis=0))
    euler = int(len(v) - n_edges + len(f))
    return {
        "v": v,
        "f": f,
        "lo": lo,
        "hi": hi,
        "volume": vol,
        "euler": euler,
        "origin": origin,
        "diag": float(np.linalg.norm(hi - lo)),
    }


def _face_normals_areas(body):
    tri = body["v"][body["f"]]
    cr = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    ln = np.linalg.norm(cr, axis=1)
    N = cr / np.maximum(ln[:, None], 1e-30)
    return tri, N, 0.5 * ln


def _slice_sections(body, axis, level):
    """Slice local mesh at coord[axis] == level -> list of closed 2D loops."""
    v = body["v"]
    f = body["f"]
    dims = [d for d in range(3) if d != axis]
    z = v[:, axis] - level
    eps = 1e-7
    z = np.where(np.abs(z) < eps, eps, z)
    above = z > 0
    fa = above[f]
    cross = np.any(fa, axis=1) & ~np.all(fa, axis=1)
    fs = f[cross]
    if not len(fs):
        return []
    adj = collections.defaultdict(list)
    pts = {}
    for tri in fs.tolist():
        keys = []
        for a, b in ((tri[0], tri[1]), (tri[1], tri[2]), (tri[2], tri[0])):
            if above[a] != above[b]:
                k = (a, b) if a < b else (b, a)
                if k not in pts:
                    t = z[a] / (z[a] - z[b])
                    pts[k] = (v[a] + t * (v[b] - v[a]))[dims]
                keys.append(k)
        if len(keys) == 2:
            a, b = keys
            adj[a].append(b)
            adj[b].append(a)
    loops = []
    seen = set()
    for st in adj:
        if st in seen:
            continue
        ring = []
        cur = st
        prev = None
        closed = False
        while cur not in seen:
            seen.add(cur)
            ring.append(pts[cur])
            ns = adj[cur]
            if len(ns) != 2:
                break
            nxt = ns[0] if ns[0] != prev else ns[1]
            prev, cur = cur, nxt
            if cur == st:
                closed = True
                break
        if closed and len(ring) >= 3:
            p = np.asarray(ring, dtype=float)
            keep = np.linalg.norm(p - np.roll(p, 1, axis=0), axis=1) > 1e-6
            p = p[keep]
            if len(p) >= 3 and abs(_poly_area_2d(p)) > 1e-5:
                loops.append(p)
    loops.sort(key=lambda p: -abs(_poly_area_2d(p)))
    return loops


def _section_net_area(body, axis, level):
    loops = _slice_sections(body, axis, level)
    if not loops:
        return 0.0, 0
    depths = [
        sum(_point_in_poly_2d(p[0], q) for q in loops[:i])
        for i, p in enumerate(loops)
    ]
    net = sum(
        abs(_poly_area_2d(p)) if depths[i] % 2 == 0 else -abs(_poly_area_2d(p))
        for i, p in enumerate(loops)
    )
    n_holes = sum(1 for d in depths if d % 2 == 1)
    return net, n_holes


def _fit_circle_2d(p):
    p = np.asarray(p, dtype=float)
    if len(p) < 3:
        return None
    mu = p.mean(axis=0)
    q = p - mu
    A = np.column_stack([2.0 * q, np.ones(len(q))])
    b = np.sum(q * q, axis=1)
    try:
        sol, _, rank, _ = np.linalg.lstsq(A, b, rcond=None)
    except np.linalg.LinAlgError:
        return None
    if rank < 3:
        return None
    c = sol[:2]
    r2 = float(sol[2] + np.dot(c, c))
    if r2 <= 0.0:
        return None
    r = float(np.sqrt(r2))
    c = c + mu
    err = float(np.max(np.abs(np.linalg.norm(p - c, axis=1) - r)))
    return c, r, err


def _fit_line_2d(p):
    mu = p.mean(axis=0)
    _, _, vt = np.linalg.svd(p - mu, full_matrices=False)
    d = vt[0]
    if float(np.dot(p[-1] - p[0], d)) < 0.0:
        d = -d
    n = np.array([-d[1], d[0]])
    return mu, d, float(np.max(np.abs((p - mu) @ n)))


def _arc_ok(p, tol):
    fit = _fit_circle_2d(p)
    if fit is None:
        return None
    c, r, err = fit
    if err > tol:
        return None
    length = float(np.linalg.norm(np.diff(p, axis=0), axis=1).sum())
    if r > max(1000.0, 20.0 * length) or r < tol * 2.0:
        return None
    ang = np.unwrap(np.arctan2(p[:, 1] - c[1], p[:, 0] - c[0]))
    da = np.diff(ang)
    span = float(ang[-1] - ang[0])
    if abs(span) < np.radians(25.0) or abs(span) > np.radians(350.0):
        return None
    if float(np.sum(np.abs(da))) > abs(span) + np.radians(25.0):
        return None
    chord = p[-1] - p[0]
    cl = float(np.linalg.norm(chord))
    if cl > 1e-9:
        n = np.array([-chord[1], chord[0]]) / cl
        if float(np.max(np.abs((p - p[0]) @ n))) < tol * 1.5:
            return None
    return fit


def _arc_status(p, tol):
    """Classify a candidate arc run as ("ok", fit), ("short", None) or ("bad", None).

    "short" means the points still lie on a circle but the run is not yet long
    enough (angular span < 25 deg) or not curved enough (sagitta small) to be
    accepted as an arc; extending the run may still succeed, so it must not
    count as an arc failure.  "bad" means the points genuinely leave the circle.
    """
    fit = _fit_circle_2d(p)
    if fit is None:
        return "short", None
    c, r, err = fit
    if err > tol:
        return "bad", None
    length = float(np.linalg.norm(np.diff(p, axis=0), axis=1).sum())
    if r > max(1000.0, 20.0 * length):
        return "short", None
    if r < tol * 2.0:
        return "bad", None
    ang = np.unwrap(np.arctan2(p[:, 1] - c[1], p[:, 0] - c[0]))
    da = np.diff(ang)
    span = float(ang[-1] - ang[0])
    if abs(span) > np.radians(350.0):
        return "bad", None
    if float(np.sum(np.abs(da))) > abs(span) + np.radians(25.0):
        return "bad", None
    if abs(span) < np.radians(25.0):
        return "short", None
    chord = p[-1] - p[0]
    cl = float(np.linalg.norm(chord))
    if cl > 1e-9:
        n = np.array([-chord[1], chord[0]]) / cl
        if float(np.max(np.abs((p - p[0]) @ n))) < tol * 1.5:
            return "short", None
    return "ok", fit


def _segment_contour(p, tol):
    """Minimum-segment decomposition of a closed 2D contour into lines and arcs."""
    p = np.asarray(p, dtype=float)
    fit = _fit_circle_2d(p)
    if len(p) >= 8 and fit is not None and fit[2] <= tol:
        return [("circle", fit[0], fit[1])]
    n = len(p)
    prev = p - np.roll(p, 1, axis=0)
    nxt = np.roll(p, -1, axis=0) - p
    turns = np.abs(
        np.arctan2(
            prev[:, 0] * nxt[:, 1] - prev[:, 1] * nxt[:, 0],
            np.sum(prev * nxt, axis=1),
        )
    )
    start = int(np.argmax(turns))
    p = np.roll(p, -start, axis=0)
    q = np.vstack([p, p[:1]])

    cost = np.full(n + 1, np.inf)
    cost[0] = 0.0
    back = [None] * (n + 1)
    for i in range(n):
        if not np.isfinite(cost[i]):
            continue
        line_alive = True
        arc_alive = True
        line_fail = 0
        arc_fail = 0
        for j in range(i + 1, n + 1):
            s = q[i : j + 1]
            if j == i + 1:
                typ = "line"
                penalty = 1.0
            else:
                isline = False
                if line_alive:
                    d = q[j] - q[i]
                    ln = float(np.linalg.norm(d))
                    if ln > 1e-10:
                        dist = np.abs(
                            (s[:, 0] - q[i, 0]) * d[1]
                            - (s[:, 1] - q[i, 1]) * d[0]
                        ) / ln
                        md = float(np.max(dist))
                        if md <= tol:
                            isline = True
                        elif md <= 2.0 * tol:
                            isline = _fit_line_2d(s)[2] <= tol
                    if isline:
                        line_fail = 0
                    else:
                        line_fail += 1
                        if line_fail >= 2:
                            line_alive = False
                if isline:
                    typ = "line"
                    penalty = 1.0
                else:
                    typ = None
                    if arc_alive and (j - i) >= 3:
                        status, _ = _arc_status(s, tol)
                        if status == "ok":
                            typ = "arc"
                            penalty = 1.15
                            arc_fail = 0
                        elif status == "bad":
                            arc_fail += 1
                            if (j - i) > 5 and arc_fail >= 3:
                                arc_alive = False
            if typ is not None:
                c = cost[i] + penalty
                if c < cost[j] - 1e-9:
                    cost[j] = c
                    back[j] = (typ, i)
            if not line_alive and not arc_alive:
                break
    segs = []
    j = n
    while j > 0:
        typ, i = back[j]
        segs.append((typ, i, j))
        j = i
    segs.reverse()
    return q, segs


def _project_pt(pt, seg):
    if seg["type"] == "line":
        return seg["c"] + float(np.dot(pt - seg["c"], seg["d"])) * seg["d"]
    c = seg["c"]
    v = pt - c
    ln = float(np.linalg.norm(v))
    if ln < 1e-12:
        return pt
    return c + seg["r"] * v / ln


def _seg_intersections(a, b):
    if a["type"] == "arc" and b["type"] == "line":
        a, b = b, a
    if a["type"] == "line" and b["type"] == "line":
        M = np.column_stack([a["d"], -b["d"]])
        if abs(float(np.linalg.det(M))) < 1e-6:
            return []
        t = np.linalg.solve(M, b["c"] - a["c"])
        return [a["c"] + t[0] * a["d"]]
    if a["type"] == "line" and b["type"] == "arc":
        d = a["d"]
        v = a["c"] - b["c"]
        bb = 2.0 * float(np.dot(v, d))
        cc = float(np.dot(v, v)) - b["r"] ** 2
        disc = bb * bb - 4.0 * cc
        if disc < 0.0:
            return []
        sq = float(np.sqrt(disc))
        return [a["c"] + (-bb + s * sq) * 0.5 * d for s in (-1.0, 1.0)]
    d = b["c"] - a["c"]
    dist = float(np.linalg.norm(d))
    if dist < 1e-9:
        return []
    x = (a["r"] ** 2 - b["r"] ** 2 + dist ** 2) / (2.0 * dist)
    h2 = a["r"] ** 2 - x * x
    if h2 < 0.0:
        return []
    e = d / dist
    mid = a["c"] + x * e
    n = np.array([-e[1], e[0]])
    h = float(np.sqrt(h2))
    return [mid + s * h * n for s in (-1.0, 1.0)]


def _arc_within_samples(edge, s, axis, margin=0.35):
    """True unless an arc edge bulges outside the bounding box of its samples.

    A three-point arc built from joints that were moved by intersection can
    take the complementary (long) way round and extend far beyond the contour.
    """
    try:
        bb = edge.BoundingBox()
    except Exception:
        return True
    dims = [d for d in range(3) if d != axis]
    lo = (bb.xmin, bb.ymin, bb.zmin)
    hi = (bb.xmax, bb.ymax, bb.zmax)
    s_lo = s.min(axis=0)
    s_hi = s.max(axis=0)
    for k, d in enumerate(dims):
        if lo[d] < s_lo[k] - margin or hi[d] > s_hi[k] + margin:
            return False
    return True


def _canonicalize_segments(fitted, seg_registry):
    """Snap newly fitted 2D line/arc segments to an earlier slab's matching
    parameters so adjacent slabs share wall planes, cylinder axes/radii, and
    arc-to-line breakpoints, allowing ShapeUpgrade_UnifySameDomain to merge
    co-domain faces across slab seams."""
    if seg_registry is None:
        return
    for sg in fitted:
        s = sg["s"]
        if sg["type"] == "line":
            c, d = sg["c"], sg["d"]
            matched = False
            for c0, d0 in seg_registry["lines"]:
                dot = float(np.dot(d, d0))
                if abs(dot) < 0.9998:
                    continue
                n0 = np.array([-d0[1], d0[0]])
                if abs(float(np.dot(c - c0, n0))) > 0.05:
                    continue
                if float(np.max(np.abs(np.dot(s - c0, n0)))) <= 0.06:
                    sg["c"] = c0
                    sg["d"] = d0 if dot > 0.0 else -d0
                    matched = True
                    break
            if not matched:
                seg_registry["lines"].append((c, d))
        else:
            c, r = sg["c"], sg["r"]
            matched = False
            for c0, r0 in seg_registry["arcs"]:
                if float(np.linalg.norm(c - c0)) <= 0.25 and abs(r - r0) <= 0.25:
                    if float(np.max(np.abs(np.linalg.norm(s - c0, axis=1) - r0))) <= 0.10:
                        sg["c"] = c0
                        sg["r"] = r0
                        matched = True
                        break
            if not matched:
                seg_registry["arcs"].append((c, r))


def _make_wire(p, axis, level, tol=0.04, seg_registry=None):
    import cadquery as cq

    dims = [d for d in range(3) if d != axis]

    def vec(q):
        v = np.zeros(3)
        v[axis] = level
        v[dims] = q
        return cq.Vector(float(v[0]), float(v[1]), float(v[2]))

    res = _segment_contour(p, tol)
    if isinstance(res, list):
        _, c, r = res[0]
        normal = np.zeros(3)
        normal[axis] = 1.0
        edge = cq.Edge.makeCircle(
            float(r), vec(c), cq.Vector(float(normal[0]), float(normal[1]), float(normal[2]))
        )
        return cq.Wire.assembleEdges([edge])

    q, segs = res
    fitted = []
    for typ, i, j in segs:
        s = q[i : j + 1]
        if typ == "line":
            if len(s) == 2:
                d = s[-1] - s[0]
                ln = float(np.linalg.norm(d))
                d = d / max(ln, 1e-12)
                c = s[0]
            else:
                c, d, _ = _fit_line_2d(s)
            for k in range(2):
                if abs(d[k]) < np.sin(np.radians(0.3)):
                    d = np.zeros(2)
                    d[1 - k] = 1.0 if s[-1, 1 - k] > s[0, 1 - k] else -1.0
            fitted.append({"type": "line", "c": c, "d": d, "s": s})
        else:
            fit = _fit_circle_2d(s)
            if fit is None:
                c, d, _ = _fit_line_2d(s)
                fitted.append({"type": "line", "c": c, "d": d, "s": s})
            else:
                fitted.append({"type": "arc", "c": fit[0], "r": fit[1], "s": s})

    _canonicalize_segments(fitted, seg_registry)
    m = len(fitted)
    joints = []
    for k in range(m):
        a = fitted[k - 1]
        b = fitted[k]
        pt = b["s"][0]
        cand = _seg_intersections(a, b)
        cand = [x for x in cand if float(np.linalg.norm(x - pt)) <= max(4.0 * tol, 0.15)]
        if cand:
            joint = min(cand, key=lambda x: float(np.linalg.norm(x - pt)))
        else:
            joint = 0.5 * (_project_pt(pt, a) + _project_pt(pt, b))
        joints.append(joint)

    edges = []
    for k, sg in enumerate(fitted):
        a = joints[k]
        b = joints[(k + 1) % m]
        if float(np.linalg.norm(b - a)) < 1e-5:
            continue
        if sg["type"] == "line":
            edges.append(cq.Edge.makeLine(vec(a), vec(b)))
        else:
            c = sg["c"]
            r = sg["r"]
            s = sg["s"]
            aa = float(np.arctan2(a[1] - c[1], a[0] - c[0]))
            bb = float(np.arctan2(b[1] - c[1], b[0] - c[0]))
            angles = np.unwrap(np.arctan2(s[:, 1] - c[1], s[:, 0] - c[0]))
            sample_span = float(angles[-1] - angles[0])
            direction = 1.0 if sample_span > 0.0 else -1.0
            if direction > 0.0:
                span = (bb - aa) % (2.0 * np.pi)
            else:
                span = -((aa - bb) % (2.0 * np.pi))
            if abs(span - sample_span) > np.radians(60.0) or abs(span) > np.radians(350.0):
                mid_s = s[len(s) // 2]
                v_mid = mid_s - c
                ln_mid = float(np.linalg.norm(v_mid))
                chord_d = b - a
                cl = float(np.linalg.norm(chord_d))
                if ln_mid > 1e-9 and cl > 1e-5:
                    mm = c + r * v_mid / ln_mid
                    n_ch = np.array([-chord_d[1], chord_d[0]]) / cl
                    sag = abs(float(np.dot(mm - a, n_ch)))
                    if sag > 1e-4 and float(np.linalg.norm(mm - a)) < cl and float(np.linalg.norm(mm - b)) < cl:
                        arc_e = cq.Edge.makeThreePointArc(vec(a), vec(mm), vec(b))
                        if _arc_within_samples(arc_e, s, axis):
                            edges.append(arc_e)
                        else:
                            edges.append(cq.Edge.makeLine(vec(a), vec(b)))
                    else:
                        edges.append(cq.Edge.makeLine(vec(a), vec(b)))
                else:
                    edges.append(cq.Edge.makeLine(vec(a), vec(b)))
            else:
                am = aa + 0.5 * span
                mm = c + r * np.array([np.cos(am), np.sin(am)])
                arc_e = cq.Edge.makeThreePointArc(vec(a), vec(mm), vec(b))
                if _arc_within_samples(arc_e, s, axis):
                    edges.append(arc_e)
                else:
                    edges.append(cq.Edge.makeLine(vec(a), vec(b)))
    return cq.Wire.assembleEdges(edges)


def _make_poly_wire(p, axis, level):
    import cadquery as cq

    dims = [d for d in range(3) if d != axis]

    def vec(q):
        v = np.zeros(3)
        v[axis] = level
        v[dims] = q
        return cq.Vector(float(v[0]), float(v[1]), float(v[2]))

    # Simplify collinear points slightly to keep face count clean.
    pts = [p[0]]
    for pt in p[1:]:
        if float(np.linalg.norm(pt - pts[-1])) > 1e-4:
            pts.append(pt)
    if len(pts) >= 2 and float(np.linalg.norm(pts[-1] - pts[0])) <= 1e-4:
        pts.pop()
    if len(pts) < 3:
        return None
    edges = [
        cq.Edge.makeLine(vec(pts[k]), vec(pts[(k + 1) % len(pts)]))
        for k in range(len(pts))
    ]
    return cq.Wire.assembleEdges(edges)


def _build_validated_face(p_outer, p_inners, axis, low, tol, seg_registry=None):
    import cadquery as cq

    expected_area = abs(_poly_area_2d(p_outer)) - sum(
        abs(_poly_area_2d(q)) for q in p_inners
    )
    for try_tol in (tol, 0.015, None):
        try:
            if try_tol is None:
                outer = _make_poly_wire(p_outer, axis, low)
                inner = [_make_poly_wire(q, axis, low) for q in p_inners]
            else:
                outer = _make_wire(p_outer, axis, low, try_tol, seg_registry=seg_registry)
                inner = [_make_wire(q, axis, low, try_tol, seg_registry=seg_registry) for q in p_inners]
            if outer is None or any(w is None for w in inner):
                continue
            face = cq.Face.makeFromWires(outer, inner)
            if expected_area > 1e-3 and abs(face.Area() - expected_area) > max(2.0, 0.10 * expected_area):
                continue
            return face
        except Exception:
            continue
    return None


def _poly_hausdorff_2d(p, q):
    """Exact symmetric Hausdorff distance between two closed 2D polylines.

    Measuring point-to-segment distance rather than vertex-to-vertex distance
    avoids false mismatches when two slices of the same straight wall hit
    triangle diagonals at different positions along the edge.
    """
    def _one_way(pts, poly):
        a = poly
        b = np.roll(poly, -1, axis=0)
        ab = b - a
        ab2 = (ab * ab).sum(axis=1)
        ab2_safe = np.where(ab2 > 1e-12, ab2, 1.0)
        ap = pts[:, None, :] - a[None, :, :]
        t = np.clip((ap * ab[None, :, :]).sum(axis=2) / ab2_safe[None, :], 0.0, 1.0)
        proj = a[None, :, :] + t[:, :, None] * ab[None, :, :]
        d2 = ((pts[:, None, :] - proj) ** 2).sum(axis=2)
        return float(np.sqrt(d2.min(axis=1).max()))
    return max(_one_way(p, q), _one_way(q, p))


def _canonicalize_loop(poly, registry):
    """Reuse an earlier slab's loop when this loop is the same contour.

    Adjacent slabs are sliced and fitted independently, so a wall that runs
    straight through a slab boundary can come out a few 1e-3 mm different on
    each side; fusing those near-coincident faces leaves slivers or invalid
    solids.  Two loops are the same contour when their areas agree within
    0.5 %, their bounding boxes within 0.08 mm and their vertex Hausdorff
    distance is below 0.25 mm.
    """
    if registry is None:
        return poly
    p = np.asarray(poly, dtype=float)
    a = abs(_poly_area_2d(p))
    lo = p.min(axis=0)
    hi = p.max(axis=0)
    for cp, ca, clo, chi in registry:
        if abs(a - ca) > max(0.05, 0.005 * max(a, ca)):
            continue
        if np.max(np.abs(lo - clo)) >= 0.08 or np.max(np.abs(hi - chi)) >= 0.08:
            continue
        if _poly_hausdorff_2d(p, cp) < 0.25:
            return cp
    registry.append((p, a, lo, hi))
    return p


def _extrude_section(body, axis, level, low, high, tol=0.04, registry=None, seg_registry=None):
    import cadquery as cq

    loops = _slice_sections(body, axis, level)
    if not loops:
        return None
    depths = [
        sum(_point_in_poly_2d(p[0], q) for q in loops[:i])
        for i, p in enumerate(loops)
    ]
    solids = []
    for i, p in enumerate(loops):
        if depths[i] % 2:
            continue
        inner_loops = []
        for j, q in enumerate(loops):
            if depths[j] != depths[i] + 1:
                continue
            if not _point_in_poly_2d(q[0], p):
                continue
            parents = [
                k for k in range(i + 1, j)
                if depths[k] == depths[i] and _point_in_poly_2d(q[0], loops[k])
            ]
            if parents:
                continue
            from contour_cleanup import clean_loop
            inner_loops.append(_canonicalize_loop(clean_loop(q), registry))
        face = _build_validated_face(
            _canonicalize_loop(p, registry), inner_loops, axis, low, tol,
            seg_registry=seg_registry)
        if face is None:
            return None
        ext = np.zeros(3)
        ext[axis] = high - low
        sol = cq.Solid.extrudeLinear(
            face, cq.Vector(float(ext[0]), float(ext[1]), float(ext[2]))
        )
        if sol.Volume() < 0.0:
            sol = cq.Solid(sol.wrapped.Reversed())
        solids.append(sol)
    if not solids:
        return None
    if len(solids) == 1:
        return solids[0]
    return cq.Compound.makeCompound(solids)


def _planar_levels(body, axis, min_area=10.0, merge=0.15):
    tri, N, A = _face_normals_areas(body)
    mask = np.abs(N[:, axis]) > 0.995
    cs = tri[mask, :, axis].mean(axis=1)
    aa = A[mask]
    order = np.argsort(cs)
    groups = []
    for k in order:
        c = float(cs[k])
        a = float(aa[k])
        if groups and abs(c - groups[-1][0] / groups[-1][1]) <= merge:
            groups[-1][0] += c * a
            groups[-1][1] += a
        else:
            groups.append([c * a, a])
    lo = float(body["lo"][axis])
    hi = float(body["hi"][axis])
    out = [lo]
    for ca, a in groups:
        c = ca / a
        if a >= min_area and (c - lo) > merge and (hi - c) > merge:
            out.append(c)
    out.append(hi)
    return out


def _adaptive_levels(body, axis, min_area=10.0, max_depth=1, min_span=1.5):
    ls = _planar_levels(body, axis, min_area=min_area)

    def refine(lo, hi, depth):
        if depth >= max_depth or (hi - lo) < min_span:
            return [lo, hi]
        a_lo, _ = _section_net_area(body, axis, lo + 0.15 * (hi - lo))
        a_hi, _ = _section_net_area(body, axis, hi - 0.15 * (hi - lo))
        a_mid, _ = _section_net_area(body, axis, 0.5 * (lo + hi))
        amax = max(a_lo, a_hi, a_mid, 1e-6)
        if (max(a_lo, a_hi, a_mid) - min(a_lo, a_hi, a_mid)) / amax > 0.12:
            mid = 0.5 * (lo + hi)
            left = refine(lo, mid, depth + 1)
            right = refine(mid, hi, depth + 1)
            return left[:-1] + right
        return [lo, hi]

    out = [ls[0]]
    for lo, hi in zip(ls[:-1], ls[1:]):
        out.extend(refine(lo, hi, 0)[1:])
    return out


def _fuse_shapes(shapes):
    shapes = [s for s in shapes if s is not None]
    if not shapes:
        return None
    if len(shapes) == 1:
        return shapes[0]
    # A slab built from several disjoint islands is a Compound; unpack it so
    # every island takes part in the fuse.
    flat = []
    for sh in shapes:
        subs = sh.Solids()
        if len(subs) > 1:
            flat.extend(subs)
        else:
            flat.append(sh)
    shapes = flat
    if len(shapes) == 1:
        return shapes[0]
    sol = shapes[0].fuse(*shapes[1:])
    try:
        sol = sol.clean()
    except Exception:
        pass
    return sol

def _unify_same_domain(solid, ltol=1e-3, atol=1e-3):
    """Gated ShapeUpgrade_UnifySameDomain (faces + edges) to merge coplanar and
    co-cylindrical split walls across slab seams.  Returns the original solid
    if validity, manifoldness, Euler characteristic, 0-BSpline invariant, or
    volume (within 0.2%) is not preserved."""
    import cadquery as cq
    from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain
    from reconstruct import check_manifold

    try:
        up = ShapeUpgrade_UnifySameDomain(solid.wrapped, True, True, False)
        up.SetLinearTolerance(ltol)
        up.SetAngularTolerance(atol)
        up.Build()
        sols = cq.Shape(up.Shape()).Solids()
        if len(sols) != 1:
            return solid
        cand = sols[0]
        if not cand.isValid() or check_manifold(cand) != 0:
            return solid
        if any(f.geomType() in ("BSPLINE", "BEZIER", "OTHER") for f in cand.Faces()):
            return solid
        if abs(cand.Volume() - solid.Volume()) > 0.002 * max(solid.Volume(), 1.0):
            return solid
        if _solid_euler(cand) != _solid_euler(solid):
            return solid
        return cand
    except Exception:
        return solid


def _apply_cap_chamfers(solid, body, axis):
    """General mesh-verified per-loop cap-face chamfer recovery.

    For each planar cap face perpendicular to axis, inspects every boundary
    wire (outer and inner) for sharp perpendicular-wall edges backed by ~45 deg
    chamfer triangles in body.  When a consistent chamfer width d_med is
    supported along a wire, applies BRepFilletAPI_MakeChamfer to the loop (or
    its supported edge chains) and accepts only if valid, manifold, 0 BSplines,
    and Euler unchanged.
    """
    import cadquery as cq
    from scipy.spatial import cKDTree
    from OCP.BRepAdaptor import BRepAdaptor_Surface, BRepAdaptor_Curve
    from OCP.GeomAbs import GeomAbs_Plane, GeomAbs_Cylinder
    from OCP.BRepFilletAPI import BRepFilletAPI_MakeChamfer
    from OCP.TopExp import TopExp
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_REVERSED
    from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape
    from OCP.TopoDS import TopoDS
    from reconstruct import check_manifold

    tri, N, A = _face_normals_areas(body)
    cents = tri.mean(axis=1)
    na = N[:, axis]
    sloped = (np.abs(na) > 0.50) & (np.abs(na) < 0.88) & (A > 1e-5)
    if not np.any(sloped):
        return solid
    s_tri = tri[sloped]
    s_cents = cents[sloped]
    s_na = na[sloped]
    s_y_lo = s_tri[:, :, axis].min(axis=1)
    s_y_hi = s_tri[:, :, axis].max(axis=1)
    tree = cKDTree(s_cents)

    cur = solid
    base_euler = _solid_euler(cur)

    cap_levels = []
    for f in cur.Faces():
        surf = BRepAdaptor_Surface(f.wrapped)
        if surf.GetType() == GeomAbs_Plane:
            d = surf.Plane().Axis().Direction()
            n_f = np.array([d.X(), d.Y(), d.Z()])
            if abs(n_f[axis]) > 0.99 and f.Area() >= 100.0:
                bb = f.BoundingBox()
                y_cap = 0.5 * (
                    (bb.xmin, bb.ymin, bb.zmin)[axis]
                    + (bb.xmax, bb.ymax, bb.zmax)[axis]
                )
                s_cap = 1.0 if n_f[axis] > 0.0 else -1.0
                if f.wrapped.Orientation() == TopAbs_REVERSED:
                    s_cap = -s_cap
                cap_levels.append((f.Area(), y_cap, s_cap))
    cap_levels.sort(key=lambda x: -x[0])

    uniq_caps = []
    for area, y_cap, s_cap in cap_levels:
        if all(abs(y_cap - yc) > 0.05 or s_cap != sc for _, yc, sc in uniq_caps):
            uniq_caps.append((area, y_cap, s_cap))

    for _, y_cap, s_cap in uniq_caps:
        cap = None
        for f in cur.Faces():
            surf = BRepAdaptor_Surface(f.wrapped)
            if surf.GetType() == GeomAbs_Plane:
                d = surf.Plane().Axis().Direction()
                n_f = np.array([d.X(), d.Y(), d.Z()])
                if abs(n_f[axis]) > 0.99 and f.Area() >= 100.0:
                    bb = f.BoundingBox()
                    yc = 0.5 * (
                        (bb.xmin, bb.ymin, bb.zmin)[axis]
                        + (bb.xmax, bb.ymax, bb.zmax)[axis]
                    )
                    if abs(yc - y_cap) < 0.05 and (cap is None or f.Area() > cap.Area()):
                        cap = f
        if cap is None:
            continue

        ef_map = TopTools_IndexedDataMapOfShapeListOfShape()
        TopExp.MapShapesAndAncestors_s(cur.wrapped, TopAbs_EDGE, TopAbs_FACE, ef_map)

        wires = [cap.outerWire()] + list(cap.innerWires())
        for w in wires:
            edges = list(w.Edges())
            perim = sum(e.Length() for e in edges)
            if perim < 30.0:
                continue

            edge_info = []
            for e in edges:
                elen = e.Length()
                if elen < 0.2:
                    continue
                flist = ef_map.FindFromKey(e.wrapped)
                adj_perp = False
                if flist.Extent() == 2:
                    f1 = TopoDS.Face_s(flist.First())
                    f2 = TopoDS.Face_s(flist.Last())
                    other = f2 if f1.IsSame(cap.wrapped) else f1
                    osurf = BRepAdaptor_Surface(other)
                    ot = osurf.GetType()
                    if ot == GeomAbs_Plane:
                        od = osurf.Plane().Axis().Direction()
                        on = np.array([od.X(), od.Y(), od.Z()])
                        adj_perp = abs(on[axis]) < 0.15
                    elif ot == GeomAbs_Cylinder:
                        od = osurf.Cylinder().Axis().Direction()
                        on = np.array([od.X(), od.Y(), od.Z()])
                        adj_perp = abs(on[axis]) > 0.98
                if not adj_perp:
                    edge_info.append((e, elen, False, None))
                    continue

                c_ad = BRepAdaptor_Curve(e.wrapped)
                u0, u1 = c_ad.FirstParameter(), c_ad.LastParameter()
                us = np.linspace(u0 + 0.15 * (u1 - u0), u1 - 0.15 * (u1 - u0), 5)
                pts = np.array([
                    [c_ad.Value(float(u)).X(), c_ad.Value(float(u)).Y(), c_ad.Value(float(u)).Z()]
                    for u in us
                ])
                d_vals = []
                for pt in pts:
                    idxs = tree.query_ball_point(pt, 2.5)
                    if not idxs:
                        continue
                    ii = np.array(idxs)
                    ok = (s_na[ii] * s_cap > 0.55) & (s_na[ii] * s_cap < 0.85)
                    if s_cap > 0.0:
                        ok &= (s_y_hi[ii] >= y_cap - 0.35) & (s_y_lo[ii] < y_cap - 0.25)
                        heights = y_cap - s_y_lo[ii][ok]
                    else:
                        ok &= (s_y_lo[ii] <= y_cap + 0.35) & (s_y_hi[ii] > y_cap + 0.25)
                        heights = s_y_hi[ii][ok] - y_cap
                    if len(heights):
                        heights = heights[(heights >= 0.3) & (heights <= 3.0)]
                        if len(heights):
                            d_vals.append(float(np.median(heights)))
                if len(d_vals) >= 3:
                    d_e = round(float(np.median(d_vals)) * 20.0) / 20.0
                    edge_info.append((e, elen, True, d_e))
                else:
                    edge_info.append((e, elen, True, None))

            perp_len = sum(el for _, el, perp, _ in edge_info if perp)
            supp = [(e, el, de) for e, el, perp, de in edge_info if perp and de is not None]
            supp_len = sum(el for _, el, _ in supp)
            if not supp or supp_len < 15.0:
                continue
            d_med = round(float(np.median([de for _, _, de in supp])) * 20.0) / 20.0
            cons = [(e, el, de) for e, el, de in supp if abs(de - d_med) <= 0.30 * d_med]
            cons_len = sum(el for _, el, _ in cons)

            cand_edge_sets = []
            all_perp = [e for e, _, perp, _ in edge_info if perp]
            if perp_len > 0.0 and cons_len >= 0.65 * perp_len and len(all_perp) == len(edge_info):
                cand_edge_sets.append([(e, d_med) for e in all_perp])
            if cons:
                cand_edge_sets.append([(e, d_med) for e, _, _ in cons])

            for pairs in cand_edge_sets:
                try:
                    mk = BRepFilletAPI_MakeChamfer(cur.wrapped)
                    for e, dv in pairs:
                        mk.Add(float(dv), e.wrapped)
                    mk.Build()
                    if not mk.IsDone():
                        continue
                    sols = cq.Shape(mk.Shape()).Solids()
                    if len(sols) != 1:
                        continue
                    cand = sols[0]
                    if not cand.isValid() or check_manifold(cand) != 0:
                        continue
                    if any(f.geomType() in ("BSPLINE", "BEZIER", "OTHER") for f in cand.Faces()):
                        continue
                    if _solid_euler(cand) != base_euler:
                        continue
                    cur = cand
                    break
                except Exception:
                    continue
    return cur



def _cut_local_cones(sol, body, cones):
    """Cut any detected cone patches whose axis/point lies in this component."""
    if not cones or sol is None:
        return sol
    import cadquery as cq
    from reconstruct import check_manifold

    origin = body["origin"]
    lo = body["lo"]
    hi = body["hi"]
    cur = sol
    for c in cones:
        pt = np.asarray(c["point"], dtype=float) - origin
        if not (np.all(pt >= lo - 1.0) and np.all(pt <= hi + 1.0)):
            continue
        ax = np.asarray(c["axis"], dtype=float)
        aln = float(np.linalg.norm(ax))
        if aln < 1e-9:
            continue
        ax = ax / aln
        s0, s1 = float(c["axial_span"][0]), float(c["axial_span"][1])
        r0, r1 = float(c["radius_start"]), float(c["radius_end"])
        span = s1 - s0
        if span <= 1e-6:
            continue
        slope = (r1 - r0) / span
        pad = 0.2
        p0 = pt + (s0 - pad) * ax
        r0e = max(1e-3, r0 - slope * pad)
        r1e = max(1e-3, r1 + slope * pad)
        try:
            cone_sol = cq.Solid.makeCone(
                float(r0e), float(r1e), float(span + 2.0 * pad),
                cq.Vector(float(p0[0]), float(p0[1]), float(p0[2])),
                cq.Vector(float(ax[0]), float(ax[1]), float(ax[2])),
            )
            cand = cur.cut(cone_sol)
            try:
                cand = cand.clean()
            except Exception:
                pass
            ss = cand.Solids()
            if (len(ss) == 1 and ss[0].isValid()
                    and check_manifold(ss[0]) == 0
                    and abs(ss[0].Volume() - body["volume"]) < abs(cur.Volume() - body["volume"])):
                cur = ss[0]
        except Exception:
            continue
    return cur


def _solid_euler(solid):
    fs = solid.Faces()
    return (
        len(solid.Vertices())
        - len(solid.Edges())
        + len(fs)
        - sum(max(0, len(f.Wires()) - 1) for f in fs)
    )


def _score_axis_fast(body, axis, cones=None):
    """Cheap volume & hole-count estimate for ranking candidate axes."""
    ls = _planar_levels(body, axis, min_area=max(2.0, 0.002 * body["diag"] ** 2))
    # Chamfer-band edges are bounded by tilted faces that _planar_levels
    # cannot see, so an axis whose true slab structure needs those edges is
    # under-scored without them (e.g. a prism chamfered at both ends scores
    # far better along its extrusion axis than along a plain side). Merge
    # the band edges into the level set before estimating the volume.
    ls = list(ls)
    for y0, y1, _ang in _find_chamfer_bands(body, axis, cones=cones):
        for y in (y0, y1):
            if all(abs(y - z) > 0.15 for z in ls):
                ls.append(y)
    ls = sorted(ls)
    vol_est = 0.0
    max_holes = 0
    for lo, hi in zip(ls[:-1], ls[1:]):
        a, nh = _section_net_area(body, axis, 0.5 * (lo + hi))
        vol_est += a * (hi - lo)
        if nh > max_holes:
            max_holes = nh
    rel_err = abs(vol_est - body["volume"]) / max(body["volume"], 1e-6)
    need_holes = body["euler"] < 2
    hole_penalty = 0.0 if (not need_holes or max_holes > 0) else 1.0
    return (hole_penalty, rel_err)



def _dist_to_poly_2d(pt, poly):
    """Minimum Euclidean distance from 2D point pt to closed 2D polygon poly."""
    p = np.asarray(poly, dtype=float)
    b = np.roll(p, -1, axis=0)
    ab = b - p
    t = np.clip(
        ((pt - p) * ab).sum(axis=1) / np.maximum((ab * ab).sum(axis=1), 1e-18),
        0.0, 1.0,
    )
    proj = p + t[:, None] * ab
    return float(np.sqrt(((proj - pt) ** 2).sum(axis=1)).min())


def _find_chamfer_bands(body, axis, cones=None):
    """Detect outer-rim sloped bands [(y0, y1, angle_deg), ...] along axis.

    Excludes triangles lying on small detected local cones (e.g. countersinks)
    so internal conical cuts are not mistaken for outer-rim chamfer bands.
    """
    tri, N, A = _face_normals_areas(body)
    na = np.abs(N[:, axis])
    ids = np.where((na > 0.15) & (na < 0.95))[0]
    if len(ids) == 0:
        return []
    origin = body["origin"]
    cen = tri[ids].mean(axis=1)
    keep = np.ones(len(ids), dtype=bool)
    if cones:
        for c in cones:
            pt = np.asarray(c["point"], dtype=float) - origin
            ax = np.asarray(c["axis"], dtype=float)
            aln = float(np.linalg.norm(ax))
            if aln < 1e-9:
                continue
            ax = ax / aln
            s0, s1 = float(c["axial_span"][0]), float(c["axial_span"][1])
            r0, r1 = float(c["radius_start"]), float(c["radius_end"])
            if max(r0, r1) > 0.25 * body["diag"]:
                continue
            d = cen - pt
            s = d @ ax
            rad = np.sqrt(np.maximum(0.0, (d * d).sum(axis=1) - s * s))
            t = np.clip((s - s0) / max(s1 - s0, 1e-9), 0.0, 1.0)
            rexp = r0 + t * (r1 - r0)
            on_cone = (s >= s0 - 0.2) & (s <= s1 + 0.2) & (np.abs(rad - rexp) < 0.35)
            keep &= ~on_cone
    ids = ids[keep]
    if len(ids) == 0:
        return []
    groups = {}
    for i in ids:
        y0 = float(tri[i][:, axis].min())
        y1 = float(tri[i][:, axis].max())
        key = (round(y0, 1), round(y1, 1))
        g = groups.setdefault(key, [0.0, [], [], []])
        g[0] += float(A[i])
        g[1].append(y0)
        g[2].append(y1)
        g[3].append(float(np.degrees(np.arcsin(min(1.0, float(na[i]))))))
    min_band_area = max(20.0, 0.003 * body["diag"] ** 2)
    max_band_h = min(6.0, 0.25 * float(body["hi"][axis] - body["lo"][axis]))
    out = []
    for _, (a, y0s, y1s, angs) in groups.items():
        y0 = float(np.median(y0s))
        y1 = float(np.median(y1s))
        h = y1 - y0
        if a < min_band_area or h < 0.3 or h > max_band_h:
            continue
        ang_med = float(np.median(angs))
        ang_frac = float(np.mean(np.abs(np.asarray(angs) - ang_med) < 5.0))
        if ang_frac >= 0.85 and 5.0 < ang_med < 85.0:
            out.append((y0, y1, ang_med))
    return sorted(out)


def _split_section_loops(body, axis, level, registry=None):
    """Return (outer_loops, inner_hole_loops) sliced at level and canonicalized."""
    from contour_cleanup import clean_loop

    loops = _slice_sections(body, axis, level)
    if not loops:
        return [], []
    depths = [
        sum(_point_in_poly_2d(p[0], q) for q in loops[:i])
        for i, p in enumerate(loops)
    ]
    outers = []
    holes = []
    for i, p in enumerate(loops):
        if depths[i] % 2:
            continue
        inner = []
        for j, q in enumerate(loops):
            if depths[j] != depths[i] + 1:
                continue
            if not _point_in_poly_2d(q[0], p):
                continue
            if any(
                depths[k] == depths[i] and _point_in_poly_2d(q[0], loops[k])
                for k in range(i + 1, j)
            ):
                continue
            inner.append(_canonicalize_loop(clean_loop(q), registry))
        outers.append(_canonicalize_loop(p, registry))
        holes.extend(inner)
    return outers, holes


def _extrude_face_along_axis(face, axis, lo, hi):
    import cadquery as cq

    ext = [0.0, 0.0, 0.0]
    ext[axis] = float(hi - lo)
    sol = cq.Solid.extrudeLinear(face, cq.Vector(ext[0], ext[1], ext[2]))
    if sol.Volume() < 0.0:
        sol = cq.Solid(sol.wrapped.Reversed())
    return sol


def _loft_band(body, axis, lo, hi, wide_lo, tol=0.04, seg_registry=None):
    """Ruled loft between a chamfer band's own end sections.

    DraftAngle needs one fixed neutral plane and cannot represent a band
    whose end contours differ in shape (corner rounds whose centres/radii
    change across the band, or a horizontal ledge between the adjacent
    slab's profile and the chamfer start). A ruled loft between the band's
    wide-end and narrow-end sections reproduces any linear-inset chamfer:
    planar chamfer faces stay planar, corner rounds become conical ruled
    patches, matching the source mesh. Sections are sampled eps inside the
    band ends, so end profiles carry <= eps of inset error.
    """
    import cadquery as cq

    eps = min(0.05, 0.1 * (hi - lo))
    wide_lv = lo + eps if wide_lo else hi - eps
    narrow_lv = hi - eps if wide_lo else lo + eps
    w_outers, _w_holes = _split_section_loops(body, axis, wide_lv, registry=None)
    n_outers, _n_holes = _split_section_loops(body, axis, narrow_lv, registry=None)
    if len(w_outers) != 1 or len(n_outers) != 1:
        return None
    w_wire = _make_wire(w_outers[0], axis, lo, tol, seg_registry=seg_registry)
    n_wire = _make_wire(n_outers[0], axis, hi, tol, seg_registry=seg_registry)
    if w_wire is None or n_wire is None:
        return None
    try:
        sol = cq.Solid.makeLoft([w_wire, n_wire], ruled=True)
    except Exception:
        return None
    ss = sol.Solids()
    if len(ss) != 1 or not ss[0].isValid():
        return None
    sol = ss[0]
    # Volume sanity: a linearly tapered band lies between the narrow and the
    # wide prism over the same height (slack covers the eps end offset).
    a_wide, _ = _section_net_area(body, axis, wide_lv)
    a_narrow, _ = _section_net_area(body, axis, narrow_lv)
    h = hi - lo
    vol = sol.Volume()
    if not (min(a_wide, a_narrow) * h * 0.9 <= vol
            <= max(a_wide, a_narrow) * h * 1.1):
        return None
    return sol


def _band_mesh_volume(body, axis, lo, hi, n_slices=None):
    """Mesh-integrated volume of the slab between lo and hi (midpoint rule).

    Ground-truth reference used to gate analytic band builds.
    """
    if n_slices is None:
        n_slices = int(max(12, min(48, round((hi - lo) * 12.0))))
    h = (hi - lo) / n_slices
    tot = 0.0
    for k in range(n_slices):
        net, _ = _section_net_area(body, axis, lo + (k + 0.5) * h)
        tot += abs(net) * h
    return tot


def _fit_band_profile(pts, tol):
    """Fit a section loop into line/arc entities.

    Returns a list of dicts {"type", "c", "d"|"r", "s"} (same shape the
    _project_pt/_seg_intersections helpers expect), or None on failure.
    """
    res = _segment_contour(np.asarray(pts, dtype=float), tol)
    if isinstance(res, list):
        return None
    q, segs = res
    fitted = []
    for typ, i, j in segs:
        s = np.asarray(q[i:j + 1], dtype=float)
        if typ == "line":
            if len(s) == 2:
                d = s[-1] - s[0]
                ln = float(np.linalg.norm(d))
                d = d / max(ln, 1e-12)
                c = s[0]
            else:
                c, d, _ = _fit_line_2d(s)
            # snap near-axis-aligned directions so wall normals are exact
            for k in range(2):
                if abs(d[k]) < np.sin(np.radians(0.3)):
                    d = np.zeros(2)
                    d[1 - k] = 1.0 if s[-1, 1 - k] > s[0, 1 - k] else -1.0
            fitted.append({"type": "line", "c": c, "d": d, "s": s})
        else:
            f = _fit_circle_2d(s)
            if f is None:
                c, d, _ = _fit_line_2d(s)
                fitted.append({"type": "line", "c": c, "d": d, "s": s})
            else:
                fitted.append({"type": "arc", "c": f[0], "r": f[1], "s": s})
    return fitted


def _band_ray_hit(origin, direction, pts):
    """Nearest forward ray-hit distance against a closed 2D polyline."""
    direction = np.asarray(direction, dtype=float)
    ln = float(np.linalg.norm(direction))
    if ln < 1e-12:
        return None
    direction = direction / ln
    pts = np.asarray(pts, dtype=float)
    best = None
    n = len(pts)
    for k in range(n):
        a = pts[k]
        b = pts[(k + 1) % n]
        e = b - a
        denom = direction[0] * e[1] - direction[1] * e[0]
        if abs(denom) < 1e-12:
            continue
        M = np.array([[direction[0], -e[0]], [direction[1], -e[1]]])
        rhs = a - origin
        try:
            t, s = np.linalg.solve(M, rhs)
        except np.linalg.LinAlgError:
            continue
        if t >= -1e-9 and -1e-9 <= s <= 1 + 1e-9:
            t = max(t, 0.0)
            if best is None or t < best:
                best = t
    return best


def _band_offset_profile(fitted, wide_pts, orient, expected):
    """Per-feature outward offset, snapped to `expected` when a ray-cast
    against the wide-end section confirms it (else 0)."""
    lo_ok, hi_ok = 0.3 * expected, 1.8 * expected
    offs = []
    for sg in fitted:
        s = sg["s"]
        mid = s[len(s) // 2]
        if sg["type"] == "line":
            nrm = np.array([sg["d"][1], -sg["d"][0]]) * orient
        else:
            v = mid - sg["c"]
            nrm = v / max(float(np.linalg.norm(v)), 1e-12)
        off = _band_ray_hit(mid, nrm, wide_pts)
        offs.append(off if (off is not None and lo_ok <= off <= hi_ok) else 0.0)
    return offs


def _band_joints(fitted):
    """Joint points between consecutive fitted features (2D)."""
    m = len(fitted)
    joints = []
    for k in range(m):
        a = fitted[k - 1]
        b = fitted[k]
        pt = b["s"][0]
        cand = [x for x in _seg_intersections(a, b)
                if float(np.linalg.norm(x - pt)) <= 0.16]
        if cand:
            joints.append(min(cand, key=lambda x: float(np.linalg.norm(x - pt))))
        else:
            joints.append(0.5 * (_project_pt(pt, a) + _project_pt(pt, b)))
    return joints


def _band_wedge_tool(c, d, nrm, t0, t1, expected, lo, hi, wide_lo, axis):
    """Prism removing material outward of one chamfered wall.

    Cross-section in (xi, z): xi = outward displacement from the narrow wall
    line, and the chamfer line xi(z) runs from `expected` at the wide end to
    0 at the narrow end.  The tool spans xi in [xi(z), expected + BIG] over
    [lo - ez, hi + ez], extruded along the wall by wall length + margin, so
    it removes exactly the chamfer wedge and never touches material inside
    the narrow wall line.
    """
    import cadquery as cq

    h = hi - lo
    BIG = expected + 30.0
    ez = min(0.05, 0.1 * h)
    margin = 2.0
    u, v = [k for k in range(3) if k != axis]

    def xi_line(z):
        if wide_lo:
            return expected * (hi - z) / h
        return expected * (z - lo) / h

    def P(xi, z, t):
        p = [0.0, 0.0, 0.0]
        p[axis] = z
        p[u] = c[0] + nrm[0] * xi + d[0] * t
        p[v] = c[1] + nrm[1] * xi + d[1] * t
        return cq.Vector(p[0], p[1], p[2])

    t_start = t0 - margin
    quad = [P(expected + BIG, lo - ez, t_start),
            P(xi_line(lo - ez), lo - ez, t_start),
            P(xi_line(hi + ez), hi + ez, t_start),
            P(expected + BIG, hi + ez, t_start)]
    wire = cq.Wire.makePolygon(quad + [quad[0]])
    face = cq.Face.makeFromWires(wire)
    dv = [0.0, 0.0, 0.0]
    ln = t1 - t0 + 2 * margin
    dv[u] = d[0] * ln
    dv[v] = d[1] * ln
    return cq.Solid.extrudeLinear(face, cq.Vector(dv[0], dv[1], dv[2]))


def _band_corner_tool(c_k, n1, n2, Rn, expected, lo, hi, wide_lo, axis):
    """Corner chamfer tool: quadrant box minus cone.

    Near a convex corner the material is {dist from c_k <= R} in the corner
    quadrant; a chamfer interpolates the arc radius linearly from Rn (narrow
    end) to Rn + expected (wide end) -- a cone with its apex on the corner-
    arc axis.  Cutting sector_box - cone_solid from the band leaves the
    conical corner chamfer.
    """
    import cadquery as cq

    h = hi - lo
    BIG2 = Rn + expected + 10.0
    ez = min(0.05, 0.1 * h)
    u, v = [k for k in range(3) if k != axis]
    z0 = lo - ez

    def P2(a, b):
        p = [0.0, 0.0, 0.0]
        p[axis] = z0
        p[u] = c_k[0] + n1[0] * a + n2[0] * b
        p[v] = c_k[1] + n1[1] * a + n2[1] * b
        return p

    sq = [P2(0, 0), P2(BIG2, 0), P2(BIG2, BIG2), P2(0, BIG2)]
    wpts = [cq.Vector(p[0], p[1], p[2]) for p in sq]
    wire = cq.Wire.makePolygon(wpts + [wpts[0]])
    face = cq.Face.makeFromWires(wire)
    ext = [0.0, 0.0, 0.0]
    ext[axis] = h + 2 * ez
    box = cq.Solid.extrudeLinear(face, cq.Vector(ext[0], ext[1], ext[2]))

    slope = expected / h
    if wide_lo:
        z_apex = hi + Rn * h / expected
        sgn = -1.0
        z_far = lo - ez
    else:
        z_apex = lo - Rn * h / expected
        sgn = 1.0
        z_far = hi + ez
    height = abs(z_far - z_apex)
    r2 = slope * height
    cpos = [c_k[0], c_k[1], 0.0]
    cpos[axis] = z_apex
    dirv = [0.0, 0.0, 0.0]
    dirv[axis] = sgn
    cone = cq.Solid.makeCone(0.0, r2, height,
                             cq.Vector(cpos[0], cpos[1], cpos[2]),
                             cq.Vector(dirv[0], dirv[1], dirv[2]))
    return box.cut(cone)


def _build_band_analytic(body, axis, lo, hi, ang_deg, wide_lo, narrow_level,
                         tol=0.04, registry=None, seg_registry=None):
    """Build a chamfer band solid analytically via booleans (0 BSPLINE faces).

    Used when DraftAngle cannot represent the band (its end contours differ
    in shape -- corner rounds whose centres/radii change across the band, or
    a ledge between the adjacent slab's profile and the chamfer start) and
    the ruled-loft fallback cannot either (a loft of straight oblique edges
    yields BSPLINE side faces, which the BRep face contract rejects).

    Construction: extrude the mesh's wide-end section into a prism, then cut
      * one triangular-section wedge prism per chamfered wall (planar
        chamfer faces), and
      * one corner tool = quadrant box minus cone per corner whose two
        adjacent walls are both chamfered (conical corner chamfers).
    Every face is PLANE/CYLINDER/CONE.  Chamfered walls are identified by
    ray-casting each narrow-profile feature outward against the wide-end
    section: features whose outward offset snaps to (hi-lo)*tan(ang) are
    chamfered.  The result is gated against a mesh-integrated band volume
    (2 %) and rejected outright if any non-analytic face type appears.
    """
    import math

    expected = (hi - lo) * math.tan(math.radians(ang_deg))
    if expected <= 1e-6:
        return None
    eps = min(0.05, 0.1 * (hi - lo))
    wide_lv = lo + eps if wide_lo else hi - eps
    w_outers, w_holes = _split_section_loops(body, axis, wide_lv, registry=None)
    if narrow_level is None:
        narrow_level = hi - eps if wide_lo else lo + eps
    n_outers, _ = _split_section_loops(body, axis, narrow_level, registry=None)
    if len(w_outers) != 1 or len(n_outers) != 1:
        return None
    wide_pts = np.asarray(w_outers[0], dtype=float)
    narrow_pts = np.asarray(n_outers[0], dtype=float)
    # Share canonical geometry with the adjacent slabs: the band's seam
    # faces (wedge cut planes, corner cones, wide-prism walls) must use
    # exactly the same wall planes / cylinder axes as the slabs they fuse
    # with, otherwise the fuse leaves sliver faces at the seam planes.
    wide_pts = _canonicalize_loop(wide_pts, registry)
    narrow_pts = _canonicalize_loop(narrow_pts, registry)
    orient = 1.0 if _poly_area_2d(narrow_pts) > 0 else -1.0
    fitted = _fit_band_profile(narrow_pts, tol)
    if not fitted:
        return None
    _canonicalize_segments(fitted, seg_registry)
    offs = _band_offset_profile(fitted, wide_pts, orient, expected)
    n = len(fitted)
    wall_tol = max(0.3, 0.3 * expected)
    wall_ch = [
        k for k, sg in enumerate(fitted)
        if sg["type"] == "line" and abs(offs[k] - expected) < wall_tol
    ]
    if not wall_ch:
        return None
    joints = _band_joints(fitted)
    corner_idx = [
        k for k in range(n)
        if fitted[k]["type"] == "arc"
        and (k - 1) % n in wall_ch and (k + 1) % n in wall_ch
        and abs(offs[k] - expected) < wall_tol
    ]
    face = _build_validated_face(wide_pts, w_holes, axis, lo, 0.015,
                                 seg_registry=seg_registry)
    if face is None:
        return None
    prism = _extrude_face_along_axis(face, axis, lo, hi)
    tools = []
    for k in wall_ch:
        sg = fitted[k]
        a = joints[k]
        b = joints[(k + 1) % n]
        c = sg["c"]
        d = sg["d"]
        t0 = float((a - c) @ d)
        t1 = float((b - c) @ d)
        if t1 < t0:
            t0, t1 = t1, t0
        nrm = np.array([d[1], -d[0]]) * orient
        tools.append(_band_wedge_tool(c, d, nrm, t0, t1, expected, lo, hi,
                                      wide_lo, axis))
    for k in corner_idx:
        sgc = fitted[k]
        dprev = fitted[(k - 1) % n]["d"]
        dnext = fitted[(k + 1) % n]["d"]
        n1 = np.array([dprev[1], -dprev[0]]) * orient
        n2 = np.array([dnext[1], -dnext[0]]) * orient
        tools.append(_band_corner_tool(sgc["c"], n1, n2, sgc["r"], expected,
                                       lo, hi, wide_lo, axis))
    try:
        band = prism.cut(*tools).clean()
    except Exception:
        return None
    solids = band.Solids()
    if len(solids) != 1 or not solids[0].isValid():
        return None
    band = solids[0]
    n_cone = 0
    for f in band.Faces():
        gt = f.geomType()
        if gt not in ("PLANE", "CYLINDER", "CONE"):
            return None
        if gt == "CONE":
            n_cone += 1
    if corner_idx and n_cone < 1:
        # corner tools were built but left no conical face: the boolean
        # did not take -- reject rather than emit a wrong band
        return None
    vol = band.Volume()
    if vol <= 0:
        return None
    ref = _band_mesh_volume(body, axis, lo, hi)
    if ref <= 0 or abs(vol - ref) > 0.02 * ref:
        return None
    return band


def _build_drafted_band(body, axis, lo, hi, ang_deg, sample_level, wide_lo,
                        registry=None, tol=0.04, seg_registry=None,
                        narrow_level=None):
    """Build a tapered/chamfered slab on [lo, hi] via BRepOffsetAPI_DraftAngle.

    Extrudes the outer contour sampled at sample_level, selects outer wall
    faces whose neutral-end edge inset to the narrow end matches (hi-lo)*tan(ang),
    drafts those faces inward, then cuts the band's inner hole loops.
    """
    import math
    import cadquery as cq
    from OCP.BRepOffsetAPI import BRepOffsetAPI_DraftAngle
    from OCP.gp import gp_Dir, gp_Pln, gp_Pnt

    eps = min(0.05, 0.1 * (hi - lo))
    neutral = lo if wide_lo else hi
    narrow_lv = hi - eps if wide_lo else lo + eps
    outers, holes = _split_section_loops(body, axis, sample_level, registry=registry)
    narrows, _ = _split_section_loops(body, axis, narrow_lv, registry=None)
    if len(outers) != 1 or not narrows:
        return None
    face = _build_validated_face(outers[0], [], axis, lo, tol, seg_registry=seg_registry)
    if face is None:
        return None
    raw = _extrude_face_along_axis(face, axis, lo, hi)
    expected = (hi - lo) * math.tan(math.radians(ang_deg))
    u, v = [k for k in range(3) if k != axis]
    walls = []
    for f in raw.Faces():
        fb = f.BoundingBox()
        fspan = [fb.xmax, fb.ymax, fb.zmax][axis] - [fb.xmin, fb.ymin, fb.zmin][axis]
        if fspan < 1e-6:
            continue
        pts = []
        for e in f.Edges():
            eb = e.BoundingBox()
            el = [eb.xmin, eb.ymin, eb.zmin][axis]
            eh = [eb.xmax, eb.ymax, eb.zmax][axis]
            if eh - el < 1e-6 and abs(el - neutral) < 1e-3:
                for t in np.linspace(0.05, 0.95, 9):
                    p = e.positionAt(float(t))
                    pts.append([p.x, p.y, p.z])
        if not pts:
            continue
        ds = [min(_dist_to_poly_2d(np.array(p)[[u, v]], q) for q in narrows) for p in pts]
        p80 = float(np.percentile(ds, 80))
        if abs(p80 - expected) < max(0.3, 0.3 * expected):
            walls.append(f)
    if not walls:
        return None

    pd = [0.0, 0.0, 0.0]
    pd[axis] = 1.0 if wide_lo else -1.0
    pp = [0.0, 0.0, 0.0]
    pp[axis] = float(neutral)
    best = None
    for sgn in (1.0, -1.0):
        draft = BRepOffsetAPI_DraftAngle(raw.wrapped)
        try:
            for f in walls:
                draft.Add(
                    f.wrapped,
                    gp_Dir(pd[0], pd[1], pd[2]),
                    sgn * math.radians(ang_deg),
                    gp_Pln(gp_Pnt(pp[0], pp[1], pp[2]), gp_Dir(pd[0], pd[1], pd[2])),
                )
            draft.Build()
            if not draft.IsDone():
                continue
            cand = cq.Shape(draft.Shape()).clean()
        except Exception:
            continue
        if cand.isValid() and cand.Volume() < raw.Volume() - 1e-3:
            if best is None or cand.Volume() < best.Volume():
                best = cand
    analytic = False
    if best is None:
        # DraftAngle found no valid candidate (typically: the band's end
        # contours differ in shape, so no fixed neutral-plane draft
        # represents them).  Try the analytic boolean build (planar wall
        # wedges + conical corner tools, 0 BSPLINE faces); it cuts the
        # band's own wide-end hole loops into the extruded face itself.
        best = _build_band_analytic(
            body, axis, lo, hi, ang_deg, wide_lo, narrow_level, tol=tol,
            registry=registry, seg_registry=seg_registry
        )
        analytic = best is not None
    if best is None:
        # Fall back to a ruled loft between the band's own end sections.
        best = _loft_band(body, axis, lo, hi, wide_lo, tol=tol,
                          seg_registry=seg_registry)
    if best is None:
        return None
    if not analytic:
        cutters = []
        for h in holes:
            hf = _build_validated_face(h, [], axis, lo - 0.5, tol)
            if hf is not None:
                cutters.append(_extrude_face_along_axis(hf, axis, lo - 0.5, hi + 0.5))
        if cutters:
            try:
                best = best.cut(*cutters).clean()
            except Exception:
                return None
    ss = best.Solids()
    if len(ss) != 1 or not ss[0].isValid():
        return None
    return ss[0]


def _build_along_axis_drafted(body, axis, bands, cones=None):
    """Build slabs along axis with DraftAngle applied to detected chamfer bands."""
    from reconstruct import check_manifold

    min_area = max(2.0, min(10.0, 0.005 * body["diag"] ** 2))
    ls = list(_planar_levels(body, axis, min_area=min_area))
    for y0, y1, _ in bands:
        for y in (y0, y1):
            if all(abs(y - z) > 0.15 for z in ls):
                ls.append(y)
    ls = sorted(ls)
    if len(ls) - 1 > 16:
        return None, ls

    band_map = {}
    for idx, (lo, hi) in enumerate(zip(ls[:-1], ls[1:])):
        for y0, y1, ang in bands:
            if abs(lo - y0) < 0.2 and abs(hi - y1) < 0.2:
                eps = min(0.05, 0.1 * (hi - lo))
                a_lo, _ = _section_net_area(body, axis, lo + eps)
                a_hi, _ = _section_net_area(body, axis, hi - eps)
                if abs(a_lo - a_hi) > 0.01 * max(a_lo, a_hi, 1e-6):
                    band_map[idx] = (ang, a_lo >= a_hi)
    if not band_map:
        return None, ls

    # Extend each adjacent narrower slab across the chamfer band so any boss
    # sitting on top of the chamfered flange restores its unchamfered wall.
    extend_lo = {}
    extend_hi = {}
    for idx, (_, wide_lo) in band_map.items():
        lo, hi = ls[idx], ls[idx + 1]
        if wide_lo and idx + 1 < len(ls) - 1:
            extend_lo[idx + 1] = lo
        elif not wide_lo and idx - 1 >= 0:
            extend_hi[idx - 1] = hi

    registry = [] if _CANONICALIZE_LOOPS else None
    seg_registry = {"lines": [], "arcs": []} if _CANONICALIZE_LOOPS else None
    intervals = list(enumerate(zip(ls[:-1], ls[1:])))
    order = sorted(
        intervals,
        key=lambda item: (0 if item[0] in band_map else 1, -(item[1][1] - item[1][0])),
    )
    parts = []
    any_drafted = False
    for idx, (lo, hi) in order:
        if idx in band_map:
            ang, wide_lo = band_map[idx]
            eps = min(0.05, 0.1 * (hi - lo))
            if wide_lo and idx > 0:
                sample = 0.5 * (ls[idx - 1] + lo)
            elif not wide_lo and idx + 2 < len(ls):
                sample = 0.5 * (hi + ls[idx + 2])
            else:
                sample = lo + eps if wide_lo else hi - eps
            # Narrow-side reference for the analytic band build: midpoint of
            # the nearest non-band slab on the narrow side of the band (a
            # clean waist; the wide-side neighbour can differ in shape --
            # e.g. a ledge between an adjacent collar and the chamfer start).
            j = idx + 1 if wide_lo else idx - 1
            while 0 <= j < len(ls) - 1 and j in band_map:
                j += 1 if wide_lo else -1
            narrow_level = (
                0.5 * (ls[j] + ls[j + 1]) if 0 <= j < len(ls) - 1 else None
            )
            s = _build_drafted_band(
                body, axis, lo, hi, ang, sample, wide_lo, registry=registry,
                seg_registry=seg_registry, narrow_level=narrow_level
            )
            if s is not None:
                any_drafted = True
            else:
                s = _extrude_section(body, axis, 0.5 * (lo + hi), lo, hi, registry=registry)
        else:
            mid = 0.5 * (lo + hi)
            elo = extend_lo.get(idx, lo)
            ehi = extend_hi.get(idx, hi)
            s = _extrude_section(body, axis, mid, elo, ehi, registry=registry, seg_registry=seg_registry)
        if s is None:
            return None, ls
        parts.append(s)

    if not any_drafted:
        return None, ls
    sol = _fuse_shapes(parts)
    if sol is None:
        return None, ls
    ss = sol.Solids()
    if len(ss) != 1 or not ss[0].isValid() or check_manifold(ss[0]) != 0:
        return None, ls
    sol = ss[0]
    if cones:
        sol = _cut_local_cones(sol, body, cones)
    sol = _unify_same_domain(sol)
    if any(f.Area() < 1e-6 for f in sol.Faces()):
        return None, ls
    return sol, ls



def _find_oblique_planes(body, axis, min_area=None):
    """Find connected coplanar oblique triangle patches along axis.

    Returns a list of dicts {area, n, d, pmin, pmax, pts} sorted by descending
    area, where n is the outward unit normal and d = n . c is the plane offset.
    """
    tri, N, A = _face_normals_areas(body)
    if min_area is None:
        min_area = max(35.0, 0.002 * body["diag"] ** 2)
    na = np.abs(N[:, axis])
    idxs = np.where((na > 0.05) & (na < 0.99))[0]
    if len(idxs) == 0:
        return []
    fc = tri[idxs].mean(axis=1)
    fn = N[idxs]
    fa = A[idxs]
    # Face adjacency among oblique triangles via quantized shared edges
    v_all = np.round(tri[idxs] * 1e4).astype(np.int64)
    edge_map = {}
    adj = [[] for _ in range(len(idxs))]
    for li in range(len(idxs)):
        pts = [tuple(v_all[li, k]) for k in range(3)]
        for a, b in ((pts[0], pts[1]), (pts[1], pts[2]), (pts[2], pts[0])):
            ek = (a, b) if a < b else (b, a)
            prev = edge_map.get(ek)
            if prev is None:
                edge_map[ek] = li
            else:
                adj[li].append(prev)
                adj[prev].append(li)
    visited = np.zeros(len(idxs), dtype=bool)
    planes = []
    for seed in np.argsort(-fa):
        if visited[seed]:
            continue
        n0 = fn[seed]
        d0 = float(np.dot(n0, fc[seed]))
        stack = [int(seed)]
        visited[seed] = True
        comp = []
        while stack:
            u = stack.pop()
            comp.append(u)
            for nb in adj[u]:
                if (not visited[nb]
                        and float(np.dot(fn[nb], n0)) > 0.9985
                        and abs(float(np.dot(fc[nb], n0)) - d0) < 0.2):
                    visited[nb] = True
                    stack.append(nb)
        sub = np.asarray(comp, dtype=int)
        a_tot = float(fa[sub].sum())
        if a_tot < min_area:
            continue
        n_avg = (fn[sub] * fa[sub, None]).sum(axis=0)
        n_len = float(np.linalg.norm(n_avg))
        if n_len < 1e-9:
            continue
        n_avg = n_avg / n_len
        d_avg = float(((fc[sub] @ n_avg) * fa[sub]).sum() / a_tot)
        sub_tri = tri[idxs[sub]].reshape(-1, 3)
        planes.append({
            "area": a_tot,
            "n": n_avg,
            "d": d_avg,
            "pmin": sub_tri.min(axis=0),
            "pmax": sub_tri.max(axis=0),
            "pts": sub_tri,
        })
    planes.sort(key=lambda p: -p["area"])
    return planes


def _make_halfspace_solid(n, d, size):
    import cadquery as cq
    from OCP.gp import gp_Dir, gp_Pln, gp_Pnt
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeHalfSpace

    pt = n * d
    pln = gp_Pln(
        gp_Pnt(float(pt[0]), float(pt[1]), float(pt[2])),
        gp_Dir(float(n[0]), float(n[1]), float(n[2])),
    )
    face = BRepBuilderAPI_MakeFace(pln, -size, size, -size, size).Face()
    ref = pt + n * max(5.0, 0.05 * size)
    return cq.Solid(
        BRepPrimAPI_MakeHalfSpace(
            face, gp_Pnt(float(ref[0]), float(ref[1]), float(ref[2]))
        ).Solid()
    )


def _make_oblique_cut_box(pmin, pmax, ns, axis, body, is_large, pad_tan=0.25):
    import cadquery as cq

    lo = pmin.copy() - pad_tan
    hi = pmax.copy() + pad_tan
    span = body["hi"] - body["lo"]
    if is_large:
        for k in range(3):
            edge_tol = min(2.5, 0.04 * float(span[k]))
            if pmin[k] - float(body["lo"][k]) <= edge_tol:
                lo[k] = float(body["lo"][k]) - 5.0
            if float(body["hi"][k]) - pmax[k] <= edge_tol:
                hi[k] = float(body["hi"][k]) + 5.0
    for n in ns:
        for k in range(3):
            if k == axis:
                if n[k] > 0.05:
                    hi[k] = max(hi[k], float(body["hi"][k]) + 5.0) if is_large else (hi[k] + 4.0)
                elif n[k] < -0.05:
                    lo[k] = min(lo[k], float(body["lo"][k]) - 5.0) if is_large else (lo[k] - 4.0)
            elif not is_large:
                if n[k] > 0.05:
                    hi[k] += 4.0
                elif n[k] < -0.05:
                    lo[k] -= 4.0
    sz = hi - lo
    if np.any(sz <= 0.05):
        return None
    return cq.Solid.makeBox(
        float(sz[0]), float(sz[1]), float(sz[2]),
        cq.Vector(float(lo[0]), float(lo[1]), float(lo[2])),
    )



def _make_oblique_cut_prism(pts, pmin, pmax, ns, axis, body, is_large, pad_tan=0.25):
    """Build a cluster-bounded cut volume along axis.

    When a large oblique planar cluster has a non-rectangular 2D footprint in
    the cross-sectional plane (convex-hull area < 88% of 2D bbox area), extrude
    its snapped 2D convex hull along axis instead of an axis-aligned box so the
    cut does not over-trim adjacent curved blends or walls.  Pure analytic
    planar faces (0 BSplines); falls back to _make_oblique_cut_box otherwise.
    """
    import cadquery as cq

    u, v_ax = [k for k in range(3) if k != axis]
    pts2 = pts[:, [u, v_ax]]
    bbox_a = float((pmax[u] - pmin[u]) * (pmax[v_ax] - pmin[v_ax]))
    use_hull = False
    hull = None
    if is_large and len(pts2) >= 6 and bbox_a > 1e-3:
        try:
            from scipy.spatial import ConvexHull
            hull = ConvexHull(pts2)
            if hull.volume < 0.88 * bbox_a:
                use_hull = True
        except Exception:
            use_hull = False
    if not use_hull or hull is None:
        return _make_oblique_cut_box(pmin, pmax, ns, axis, body, is_large, pad_tan)

    try:
        from scipy.spatial import ConvexHull
        span = body["hi"] - body["lo"]
        hp = pts2[hull.vertices]
        edge_tol_u = min(2.5, 0.04 * float(span[u]))
        edge_tol_v = min(2.5, 0.04 * float(span[v_ax]))
        hp_out = hp.copy()
        cen2 = hp.mean(axis=0)
        for k in range(len(hp_out)):
            d = hp_out[k] - cen2
            dl = float(np.linalg.norm(d))
            if dl > 1e-9:
                hp_out[k] = hp_out[k] + pad_tan * (d / dl)
            if hp[k, 0] - float(body["lo"][u]) <= edge_tol_u:
                hp_out[k, 0] = float(body["lo"][u]) - 5.0
            elif float(body["hi"][u]) - hp[k, 0] <= edge_tol_u:
                hp_out[k, 0] = float(body["hi"][u]) + 5.0
            if hp[k, 1] - float(body["lo"][v_ax]) <= edge_tol_v:
                hp_out[k, 1] = float(body["lo"][v_ax]) - 5.0
            elif float(body["hi"][v_ax]) - hp[k, 1] <= edge_tol_v:
                hp_out[k, 1] = float(body["hi"][v_ax]) + 5.0
        hp_final = hp_out[ConvexHull(hp_out).vertices]

        ax_lo = float(pmin[axis]) - pad_tan
        ax_hi = float(pmax[axis]) + pad_tan
        edge_tol_a = min(2.5, 0.04 * float(span[axis]))
        if float(pmin[axis]) - float(body["lo"][axis]) <= edge_tol_a:
            ax_lo = float(body["lo"][axis]) - 5.0
        if float(body["hi"][axis]) - float(pmax[axis]) <= edge_tol_a:
            ax_hi = float(body["hi"][axis]) + 5.0
        for n in ns:
            if n[axis] > 0.05:
                ax_hi = max(ax_hi, float(body["hi"][axis]) + 5.0)
            elif n[axis] < -0.05:
                ax_lo = min(ax_lo, float(body["lo"][axis]) - 5.0)

        wire = _make_poly_wire(hp_final, axis, ax_lo)
        face = cq.Face.makeFromWires(wire, [])
        return _extrude_face_along_axis(face, axis, ax_lo, ax_hi)
    except Exception:
        return _make_oblique_cut_box(pmin, pmax, ns, axis, body, is_large, pad_tan)


def _build_oblique_cut_tools(planes, axis, body):
    """Build cluster-bounded half-space tools, intersecting concave plane pairs."""
    large_thr = max(100.0, 0.004 * body["diag"] ** 2)
    large = [i for i, p in enumerate(planes) if p["area"] >= large_thr]
    if not large:
        return []
    hs_size = max(500.0, 4.0 * float(body["diag"]))
    concave_with = {i: [] for i in large}
    for ai in range(len(large)):
        i = large[ai]
        pi = planes[i]
        for bi in range(ai + 1, len(large)):
            j = large[bi]
            pj = planes[j]
            if (np.any(pi["pmin"] > pj["pmax"] + 2.0)
                    or np.any(pj["pmin"] > pi["pmax"] + 2.0)):
                continue
            vi_in_j = float((pi["pts"] @ pj["n"] - pj["d"]).max())
            vj_in_i = float((pj["pts"] @ pi["n"] - pi["d"]).max())
            if vi_in_j > 0.5 and vj_in_i > 0.5:
                concave_with[i].append(j)
                concave_with[j].append(i)

    seen = set()
    tools = []
    for i in large:
        if i in seen:
            continue
        if concave_with[i]:
            comp = []
            st = [i]
            seen.add(i)
            while st:
                u = st.pop()
                comp.append(u)
                for nb in concave_with[u]:
                    if nb not in seen:
                        seen.add(nb)
                        st.append(nb)
            uniq = []
            for idx in comp:
                p = planes[idx]
                if not any(
                    float(np.dot(p["n"], q["n"])) > 0.999 and abs(p["d"] - q["d"]) < 0.15
                    for q in uniq
                ):
                    uniq.append(p)
            pmin = np.min([planes[idx]["pmin"] for idx in comp], axis=0)
            pmax = np.max([planes[idx]["pmax"] for idx in comp], axis=0)
            c_pts = np.vstack([planes[idx]["pts"] for idx in comp])
            box = _make_oblique_cut_prism(
                c_pts, pmin, pmax, [p["n"] for p in uniq], axis, body, is_large=True
            )
            if box is None:
                continue
            hs = _make_halfspace_solid(uniq[0]["n"], uniq[0]["d"], hs_size)
            for p in uniq[1:]:
                hs = hs.intersect(_make_halfspace_solid(p["n"], p["d"], hs_size))
            tools.append((sum(planes[idx]["area"] for idx in comp), hs.intersect(box)))
        else:
            seen.add(i)
            p = planes[i]
            box = _make_oblique_cut_prism(
                p["pts"], p["pmin"], p["pmax"], [p["n"]], axis, body, is_large=True
            )
            if box is not None:
                hs = _make_halfspace_solid(p["n"], p["d"], hs_size).intersect(box)
                tools.append((p["area"], hs))
    for i, p in enumerate(planes):
        if i in seen:
            continue
        box = _make_oblique_cut_box(
            p["pmin"], p["pmax"], [p["n"]], axis, body, is_large=False
        )
        if box is not None:
            hs = _make_halfspace_solid(p["n"], p["d"], hs_size).intersect(box)
            tools.append((p["area"], hs))
    tools.sort(key=lambda x: -x[0])
    return [t for _, t in tools]


def _build_along_axis_oblique(body, axis, planes, cones=None):
    """Build slabs with multi-height sampling and cluster-bounded oblique cuts."""
    from reconstruct import check_manifold

    major_planes = [
        p for p in planes
        if (float(p["pmax"][axis] - p["pmin"][axis]) > 2.5 or p["area"] > 150.0)
    ]
    use_planes = major_planes if major_planes else planes
    tools = _build_oblique_cut_tools(use_planes, axis, body)
    if not tools:
        return None, []
    # Tight planar-level threshold (0.999) avoids spurious cylinder-tangent
    # levels while keeping genuine small planar steps.
    tri, N, A = _face_normals_areas(body)
    mask = np.abs(N[:, axis]) > 0.999
    cs = tri[mask, :, axis].mean(axis=1)
    aa = A[mask]
    order = np.argsort(cs)
    groups = []
    for k in order:
        c = float(cs[k])
        a = float(aa[k])
        if groups and abs(c - groups[-1][0] / groups[-1][1]) <= 0.15:
            groups[-1][0] += c * a
            groups[-1][1] += a
        else:
            groups.append([c * a, a])
    lo_b = float(body["lo"][axis])
    hi_b = float(body["hi"][axis])
    min_area = max(2.0, min(6.0, 0.003 * body["diag"] ** 2))
    ls = [lo_b]
    for ca, a in groups:
        c = ca / a
        if a >= min_area and (c - lo_b) > 0.15 and (hi_b - c) > 0.15:
            ls.append(c)
    ls.append(hi_b)
    if len(ls) - 1 > 16:
        return None, ls

    registry = [] if _CANONICALIZE_LOOPS else None
    seg_registry = {"lines": [], "arcs": []} if _CANONICALIZE_LOOPS else None
    parts = []
    for lo, hi in zip(ls[:-1], ls[1:]):
        h = hi - lo
        eps = min(0.3, 0.1 * h)
        cands = [lo + eps, lo + 0.25 * h, 0.5 * (lo + hi), hi - 0.25 * h, hi - eps]
        scored = [(_section_net_area(body, axis, lv)[0], lv) for lv in cands]
        a_min = min(x[0] for x in scored)
        a_max = max(x[0] for x in scored)
        if a_max > 1.08 * max(a_min, 1e-6):
            sample = max(scored, key=lambda x: x[0])[1]
        else:
            sample = 0.5 * (lo + hi)
        s = _extrude_section(body, axis, sample, lo, hi, registry=registry, seg_registry=seg_registry)
        if s is None:
            return None, ls
        parts.append(s)
        # If an underside oblique plane (n[axis] < -0.05) cuts through [lo, hi],
        # also extrude the un-cut upper section clipped to the plane's 3D bbox
        # so the oblique cutter trims a full solid without recessed grooves.
        for p in use_planes:
            if (float(p["n"][axis]) < -0.05
                    and float(p["pmax"][axis]) > lo + 0.05
                    and float(p["pmin"][axis]) < hi - 0.05):
                uncut = (
                    (hi + 0.10)
                    if hi + 0.15 < float(p["pmax"][axis])
                    else (hi - min(0.08, 0.05 * h))
                )
                if abs(uncut - sample) > 0.15:
                    su = _extrude_section(
                        body, axis, uncut, lo, hi,
                        registry=registry, seg_registry=seg_registry,
                    )
                    if su is not None:
                        import cadquery as cq
                        p0 = p["pmin"] - 1.0
                        p1 = p["pmax"] + 1.0
                        p0[axis] = lo - 1.0
                        p1[axis] = hi + 1.0
                        cbox = cq.Solid.makeBox(
                            float(p1[0] - p0[0]),
                            float(p1[1] - p0[1]),
                            float(p1[2] - p0[2]),
                            cq.Vector(float(p0[0]), float(p0[1]), float(p0[2])),
                        )
                        try:
                            su_clip = su.intersect(cbox)
                            if su_clip is not None and su_clip.Solids():
                                parts.append(su_clip)
                        except Exception:
                            pass
                break

    sol = _fuse_shapes(parts)
    if sol is None:
        return None, ls
    ss = sol.Solids()
    if len(ss) != 1 or not ss[0].isValid() or check_manifold(ss[0]) != 0:
        return None, ls
    cur = ss[0]
    any_cut = False
    for tool in tools:
        try:
            cand = cur.cut(tool)
            try:
                cand = cand.clean()
            except Exception:
                pass
            css = cand.Solids()
            if (len(css) == 1 and css[0].isValid()
                    and check_manifold(css[0]) == 0
                    and css[0].Volume() < cur.Volume() - 1e-2):
                cur = css[0]
                any_cut = True
        except Exception:
            continue
    if not any_cut:
        return None, ls
    if cones:
        cur = _cut_local_cones(cur, body, cones)
    cur = _unify_same_domain(cur)
    cur_ch = _apply_cap_chamfers(cur, body, axis)
    if cur_ch is not cur:
        cur = _unify_same_domain(cur_ch)
    if any(f.Area() < 1e-6 for f in cur.Faces()):
        return None, ls
    return cur, ls


def _build_along_axis(body, axis, cones=None, max_depth=1):
    from reconstruct import check_manifold

    min_area = max(2.0, min(10.0, 0.005 * body["diag"] ** 2))
    ls = _adaptive_levels(body, axis, min_area=min_area, max_depth=max_depth)
    if len(ls) - 1 > 16:
        ls = _planar_levels(body, axis, min_area=min_area)
        if len(ls) - 1 > 16:
            return None, ls
    parts = []
    registry = [] if _CANONICALIZE_LOOPS else None
    for lo, hi in zip(ls[:-1], ls[1:]):
        mid = 0.5 * (lo + hi)
        s = _extrude_section(body, axis, mid, lo, hi, registry=registry)
        if s is None:
            return None, ls
        parts.append(s)
    sol = _fuse_shapes(parts)
    if sol is None:
        return None, ls
    ss = sol.Solids()
    if len(ss) != 1 or not ss[0].isValid() or check_manifold(ss[0]) != 0:
        return None, ls
    sol = ss[0]
    if cones:
        sol = _cut_local_cones(sol, body, cones)
    if any(f.Area() < 1e-6 for f in sol.Faces()):
        return None, ls
    return sol, ls


def recover_component(T, cones=None):
    """Attempt pure-analytic multi-slab section-contour recovery on component T.

    Returns (world_solid, info_dict) or (None, None).
    The returned solid is guaranteed to be a single valid watertight manifold
    solid with only analytic faces (0 BSplines).
    """
    import cadquery as cq
    import revolved

    T = np.asarray(T, dtype=float)
    if len(T) < 12:
        return None, None
    body = _mesh_from_triangles(T)
    if body["volume"] <= 1e-6 or body["diag"] <= 1e-3:
        return None, None

    axes = sorted((0, 1, 2), key=lambda a: _score_axis_fast(body, a, cones=cones))
    best = None
    origin = body["origin"]

    for axis in axes:
        for max_depth in (1, 0):
            try:
                sol, ls = _build_along_axis(body, axis, cones=cones, max_depth=max_depth)
            except Exception:
                sol = None
                ls = []
            if sol is None:
                continue
            if any(f.geomType() in ("BSPLINE", "BEZIER", "OTHER") for f in sol.Faces()):
                continue
            world_sol = sol.translate(
                cq.Vector(float(origin[0]), float(origin[1]), float(origin[2]))
            )
            try:
                cmp = revolved.compare(T, world_sol)
            except Exception as exc:
                print(f"  section-slab candidate axis={axis} "
                      f"depth={max_depth} discarded: "
                      f"{type(exc).__name__}: {exc}")
                continue
            euler_ok = _solid_euler(world_sol) == body["euler"]
            key = (
                0 if cmp["passed"] else 1,
                0 if euler_ok else 1,
                round(cmp["volume_error"], 4) + 0.5 * (cmp["deviation"] / max(body["diag"], 1e-6)),
            )
            info = {
                "axis": axis,
                "n_slabs": len(ls) - 1,
                "compare": cmp,
                "euler_match": euler_ok,
            }
            if best is None or key < best[0]:
                best = (key, world_sol, info)
            if cmp["passed"]:
                return world_sol, info
            # Gated tapered/chamfered slab-band refinement: only run when the
            # undrafted candidate did not pass, and adopt only if valid, 0
            # BSplines, Euler not worse, and global fit improves.
            bands = _find_chamfer_bands(body, axis, cones=cones)
            if bands:
                try:
                    dsol, dls = _build_along_axis_drafted(
                        body, axis, bands, cones=cones
                    )
                except Exception:
                    dsol, dls = None, []
                if (dsol is not None
                        and not any(
                            f.geomType() in ("BSPLINE", "BEZIER", "OTHER")
                            for f in dsol.Faces()
                        )):
                    dwsol = dsol.translate(
                        cq.Vector(float(origin[0]), float(origin[1]), float(origin[2]))
                    )
                    try:
                        dcmp = revolved.compare(T, dwsol)
                    except Exception:
                        dcmp = None
                    if dcmp is not None:
                        deul = _solid_euler(dwsol)
                        deul_ok = deul == body["euler"]
                        beul_err = abs(_solid_euler(world_sol) - body["euler"])
                        deul_err = abs(deul - body["euler"])
                        improved = (
                            dcmp["passed"]
                            or (
                                dcmp["deviation"] < cmp["deviation"]
                                and dcmp["volume_error"] <= cmp["volume_error"] + 0.005
                            )
                        )
                        if deul_err <= beul_err and improved:
                            dkey = (
                                0 if dcmp["passed"] else 1,
                                0 if deul_ok else 1,
                                round(dcmp["volume_error"], 4)
                                + 0.5 * (dcmp["deviation"] / max(body["diag"], 1e-6)),
                            )
                            dinfo = {
                                "axis": axis,
                                "n_slabs": len(dls) - 1,
                                "compare": dcmp,
                                "euler_match": deul_ok,
                            }
                            if best is None or dkey < best[0]:
                                best = (dkey, dwsol, dinfo)
                            if dcmp["passed"]:
                                return dwsol, dinfo
            # Gated oblique-plane half-space cutter: only run when the undrafted
            # slab candidate did not pass and large oblique planar clusters exist.
            oplanes = _find_oblique_planes(body, axis)
            if oplanes:
                try:
                    osol, ols = _build_along_axis_oblique(
                        body, axis, oplanes, cones=cones
                    )
                except Exception:
                    osol, ols = None, []
                if (osol is not None
                        and not any(
                            f.geomType() in ("BSPLINE", "BEZIER", "OTHER")
                            for f in osol.Faces()
                        )):
                    owsol = osol.translate(
                        cq.Vector(float(origin[0]), float(origin[1]), float(origin[2]))
                    )
                    try:
                        ocmp = revolved.compare(T, owsol)
                    except Exception:
                        ocmp = None
                    if ocmp is not None:
                        oeul = _solid_euler(owsol)
                        oeul_ok = oeul == body["euler"]
                        beul_err = abs(_solid_euler(world_sol) - body["euler"])
                        oeul_err = abs(oeul - body["euler"])
                        oimproved = (
                            ocmp["passed"]
                            or (
                                ocmp["deviation"] < cmp["deviation"]
                                and ocmp["volume_error"] <= cmp["volume_error"] + 0.01
                            )
                            or (oeul_ok and not euler_ok and ocmp["deviation"] < cmp["deviation"])
                        )
                        if oeul_err <= beul_err and oimproved:
                            okey = (
                                0 if ocmp["passed"] else 1,
                                0 if oeul_ok else 1,
                                round(ocmp["volume_error"], 4)
                                + 0.5 * (ocmp["deviation"] / max(body["diag"], 1e-6)),
                            )
                            oinfo = {
                                "axis": axis,
                                "n_slabs": len(ols) - 1,
                                "compare": ocmp,
                                "euler_match": oeul_ok,
                            }
                            if best is None or okey < best[0]:
                                best = (okey, owsol, oinfo)
                            if ocmp["passed"]:
                                return owsol, oinfo
            if euler_ok and cmp["volume_error"] < 0.03:
                break
        if best is not None and best[2]["euler_match"] and best[2]["compare"]["volume_error"] < 0.03:
            break

    if best is None:
        return None, None
    return best[1], best[2]
