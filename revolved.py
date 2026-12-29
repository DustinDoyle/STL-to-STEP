"""Recover analytic revolved profiles for tiered, mostly axisymmetric meshes."""
from collections import Counter
from contextvars import ContextVar

import numpy as np

from hinge import perp_basis

_record_profile = ContextVar("record_revolved_profile", default=False)


def _unit(v):
    v = np.asarray(v, float)
    n = np.linalg.norm(v)
    return v / n if n > 0 else v


def _cross(a, b):
    return float(a[0] * b[1] - a[1] * b[0])


def _section(T, origin, axis, radial):
    """Intersect triangles with one meridional half-plane -> (r, z) segments."""
    normal = np.cross(axis, radial)
    d = (T - origin) @ normal
    d = np.where(np.abs(d) < 1e-10, 1e-10, d)
    ids = np.flatnonzero((d.min(axis=1) < 0) & (d.max(axis=1) > 0))
    if not len(ids):
        return np.empty((0, 2, 2)), ids
    tt, dd = T[ids], d[ids]
    out = np.full((len(ids), 3, 3), np.nan)
    for k in range(3):
        j = (k + 1) % 3
        m = (dd[:, k] < 0) != (dd[:, j] < 0)
        f = dd[m, k] / (dd[m, k] - dd[m, j])
        out[m, k] = tt[m, k] + f[:, None] * (tt[m, j] - tt[m, k])
    segs = out[np.isfinite(out[:, :, 0])].reshape(-1, 2, 3)
    rz = np.stack([(segs - origin) @ radial, (segs - origin) @ axis], axis=-1)

    clipped, kept = [], []
    for q, i in zip(rz, ids):
        q = q.copy()
        if q[0, 0] < 0 and q[1, 0] < 0:
            continue
        if q[0, 0] < 0 or q[1, 0] < 0:
            k = 0 if q[0, 0] < 0 else 1
            j = 1 - k
            f = q[k, 0] / (q[k, 0] - q[j, 0])
            q[k] = q[k] + f * (q[j] - q[k])
            q[k, 0] = 0.0
        if np.linalg.norm(q[1] - q[0]) > 1e-8:
            clipped.append(q)
            kept.append(int(i))
    return np.asarray(clipped, float).reshape(-1, 2, 2), np.asarray(kept, int)


def _ordered(segs, ids, tol, allow_closed=False):
    """Order an axis-to-axis profile or, optionally, a closed hollow profile."""
    from scipy.spatial import cKDTree

    if len(segs) < 3:
        return None
    pts = segs.reshape(-1, 2)
    parent = list(range(len(pts)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i, j in cKDTree(pts).query_pairs(tol):
        x, y = find(i), find(j)
        if x != y:
            parent[y] = x
    roots, labels = {}, []
    for i in range(len(pts)):
        x = find(i)
        if x not in roots:
            roots[x] = len(roots)
        labels.append(roots[x])
    labels = np.asarray(labels).reshape(-1, 2)
    coords = np.zeros((len(roots), 2))
    coords[labels.reshape(-1)] = pts
    adj = [[] for _ in roots]
    for e, (i, j) in enumerate(labels):
        if i != j:
            adj[i].append((int(j), e))
            adj[j].append((int(i), e))
    ends = [i for i, neighbors in enumerate(adj) if len(neighbors) == 1]
    active = [i for i, neighbors in enumerate(adj) if neighbors]
    closed = (allow_closed and len(active) >= 3
              and all(len(adj[i]) == 2 for i in active))
    if closed:
        # Start at a sharp corner so a line or arc is not split across the
        # beginning and end of the cyclic profile.
        def turn(i):
            a = coords[adj[i][0][0]] - coords[i]
            b = coords[adj[i][1][0]] - coords[i]
            na, nb = np.linalg.norm(a), np.linalg.norm(b)
            if na <= 0 or nb <= 0:
                return 0.0
            c = float(np.clip(-np.dot(a, b) / (na * nb), -1.0, 1.0))
            return float(np.arccos(c))
        turns = {i: turn(i) for i in active}
        sharp = [i for i in active if turns[i] > np.radians(20.0)]
        if sharp:
            # Deterministic choice across meridional sections.
            cur = min(sharp, key=lambda i: (round(float(coords[i, 1]), 3),
                                            round(float(coords[i, 0]), 3)))
        else:
            cur = min(active, key=lambda i: (float(coords[i, 1]),
                                             float(coords[i, 0])))
    else:
        if len(ends) != 2 or any(len(neighbors) > 2 for neighbors in adj):
            return None
        if any(abs(coords[e, 0]) > max(tol, 1e-4) for e in ends):
            return None
        cur = min(ends, key=lambda e: coords[e, 1])
    path, triangles, used = [coords[cur].copy()], [], set()
    while True:
        nxt = [(j, e) for j, e in adj[cur] if e not in used]
        if not nxt:
            break
        j, e = nxt[0]
        used.add(e)
        path.append(coords[j].copy())
        triangles.append(int(ids[e]))
        cur = j
    if len(used) != sum(len(neighbors) for neighbors in adj) // 2:
        return None
    path = np.asarray(path)
    if closed:
        path[-1] = path[0].copy()
        if np.min(path[:, 0]) <= max(tol, 1e-4):
            return None
    else:
        path[0, 0] = path[-1, 0] = 0.0
    return path, np.asarray(triangles, int)


def _ordered_outer_component(segs, ids, tol, allow_closed=False):
    """Extract the largest clean outer meridional component from section segments.

    Used only by the failure-only revolved fallback when internal cuts (e.g.
    blind side bores reaching the revolution axis) inject extra fragments along
    r = 0 that prevent _ordered() from chaining all segments as one path.
    """
    from scipy.spatial import cKDTree

    if len(segs) < 3:
        return None
    pts = segs.reshape(-1, 2)
    parent = list(range(len(pts)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i, j in cKDTree(pts).query_pairs(tol):
        x, y = find(i), find(j)
        if x != y:
            parent[y] = x
    roots, labels = {}, []
    for i in range(len(pts)):
        x = find(i)
        if x not in roots:
            roots[x] = len(roots)
        labels.append(roots[x])
    labels = np.asarray(labels).reshape(-1, 2)
    coords = np.zeros((len(roots), 2))
    coords[labels.reshape(-1)] = pts
    adj = [[] for _ in roots]
    for e, (i, j) in enumerate(labels):
        if i != j:
            adj[i].append((int(j), e))
            adj[j].append((int(i), e))

    visited = set()
    best = None
    best_score = -1.0
    for start in range(len(roots)):
        if start in visited or not adj[start]:
            continue
        comp_v = []
        comp_e = set()
        stack = [start]
        visited.add(start)
        while stack:
            u = stack.pop()
            comp_v.append(u)
            for v, e in adj[u]:
                comp_e.add(e)
                if v not in visited:
                    visited.add(v)
                    stack.append(v)
        if len(comp_e) < 3 or any(len(adj[v]) > 2 for v in comp_v):
            continue
        ends = [v for v in comp_v if len(adj[v]) == 1]
        is_closed = allow_closed and len(ends) == 0
        if not is_closed:
            if len(ends) != 2:
                continue
            if any(abs(coords[e, 0]) > max(tol, 1e-4) for e in ends):
                continue
        c_pts = coords[comp_v]
        max_r = float(c_pts[:, 0].max())
        z_span = float(c_pts[:, 1].max() - c_pts[:, 1].min())
        if max_r <= max(tol, 1e-3) or z_span <= max(tol, 1e-3):
            continue
        score = max_r * z_span
        if score > best_score:
            best_score = score
            best = (sorted(comp_e), is_closed)
    if best is None:
        return None
    e_list, is_closed = best
    return _ordered(segs[e_list], ids[e_list], tol, allow_closed=is_closed)


def _line(pts):
    pts = np.asarray(pts, float)
    c = pts.mean(axis=0)
    _, _, vt = np.linalg.svd(pts - c, full_matrices=False)
    direction = vt[0]
    normal = np.array([-direction[1], direction[0]])
    residual = float(np.max(np.abs((pts - c) @ normal)))
    return {"kind": "line", "point": c, "dir": direction}, residual


def _circle(pts):
    pts = np.asarray(pts, float)
    if len(pts) < 3:
        return None, np.inf
    mean = pts.mean(axis=0)
    q = pts - mean
    mat = np.c_[2.0 * q, np.ones(len(q))]
    try:
        sol, _, rank, _ = np.linalg.lstsq(mat, np.sum(q * q, axis=1), rcond=None)
    except np.linalg.LinAlgError:
        return None, np.inf
    if rank < 3:
        return None, np.inf
    r2 = float(sol[2] + np.dot(sol[:2], sol[:2]))
    if not np.isfinite(r2) or r2 <= 0:
        return None, np.inf
    c = sol[:2] + mean
    radius = float(np.sqrt(r2))
    residual = float(np.max(np.abs(np.linalg.norm(pts - c, axis=1) - radius)))
    return {"kind": "arc", "center": c, "radius": radius}, residual


def _simplify(path, triangles, tol):
    """Merge collinear section segments while retaining source triangle ids."""
    out = [path[0]]
    groups = []
    i = 0
    n = len(path) - 1
    while i < n:
        j = i + 1
        while j < n:
            a, b = path[i], path[j + 1]
            v = b - a
            length = float(np.linalg.norm(v))
            if length <= 1e-12:
                break
            q = path[i + 1:j + 1] - a
            dist = np.abs(q[:, 0] * v[1] - q[:, 1] * v[0]) / length
            along = q @ (v / length)
            if (np.max(dist) > tol or np.any(along < -tol)
                    or np.any(along > length + tol)
                    or np.any(np.diff(along) < -tol)):
                break
            j += 1
        out.append(path[j])
        groups.append(triangles[i:j])
        i = j
    return np.asarray(out), groups


def _vertex_line(verts, pts, tol, diag):
    fit, residual = _line(verts)
    if fit is None or residual > tol:
        return None
    direction = pts[-1] - pts[0]
    length = float(np.linalg.norm(direction))
    if length <= 1e-12:
        return None
    direction /= length
    d = fit["dir"].copy()
    if np.dot(d, direction) < 0:
        d = -d
    for k in (0, 1):
        if np.max(np.abs(verts[:, k] - np.median(verts[:, k]))) <= tol:
            value = float(np.median(verts[:, k]))
            point = fit["point"].copy()
            point[k] = value
            d = np.zeros(2)
            d[1 - k] = 1.0 if direction[1 - k] >= 0 else -1.0
            fit = {"kind": "line", "point": point, "dir": d}
            break
    else:
        fit["dir"] = d
    steps = np.diff(pts, axis=0) @ fit["dir"]
    if np.any(steps < -tol):
        return None
    d = fit["dir"]
    q = pts - fit["point"]
    distance = np.abs(q[:, 0] * d[1] - q[:, 1] * d[0])
    if np.max(distance) > max(tol * 3.0, diag * 0.005):
        return None
    return fit


def _vertex_arc(verts, pts, tol, diag):
    if len(pts) < 4 or len(verts) < 4:
        return None
    v = np.diff(pts, axis=0)
    turns = np.arctan2(v[:-1, 0] * v[1:, 1] - v[:-1, 1] * v[1:, 0],
                       np.sum(v[:-1] * v[1:], axis=1))
    eps = np.radians(0.05)
    if not (np.all(turns > -eps) or np.all(turns < eps)):
        return None
    if np.max(np.abs(turns)) > np.radians(45.0):
        return None
    if abs(float(np.sum(turns))) < np.radians(5.0):
        return None
    fit, residual = _circle(verts)
    if fit is None or residual > tol or fit["radius"] > 2.0 * diag:
        return None
    # A cap can have all its mesh vertices on one circular rim. Its section,
    # however, runs across the cap and must not be absorbed into a fillet.
    c, radius = fit["center"], fit["radius"]
    lengths = np.linalg.norm(v, axis=1)
    if np.any(lengths > 0.8 * radius + tol):
        return None
    samples = np.vstack([pts, 0.5 * (pts[:-1] + pts[1:])])
    radial = np.linalg.norm(samples - c, axis=1)
    chord = max(tol * 3.0, diag * 0.005)
    if np.max(np.abs(radial - radius)) > chord:
        return None
    return fit


def _short_initial_arc(verts, pts, tol):
    # Whether an arc prefix is too short to fit but may still grow.
    v = np.diff(pts, axis=0)
    turns = np.arctan2(v[:-1, 0] * v[1:, 1] - v[:-1, 1] * v[1:, 0],
                       np.sum(v[:-1] * v[1:], axis=1))
    eps = np.radians(0.05)
    if not (np.all(turns > -eps) or np.all(turns < eps)):
        return False
    if np.max(np.abs(turns)) > np.radians(45.0):
        return False
    if len(verts) < 4:
        return True
    if abs(float(np.sum(turns))) >= np.radians(5.0):
        return False
    fit, residual = _circle(verts)
    return fit is not None and residual <= tol


def _segment(path, groups, vertex_rz, tol, diag, preserve_caps=False,
             extended=False):
    """Find a minimal sequence of lines and arcs fitted to source vertices."""
    n = len(path) - 1
    gv = [vertex_rz[g].reshape(-1, 2) for g in groups]
    cap_levels = []
    for i, g in enumerate(gv):
        level = None
        if (preserve_caps and len(g)
                and np.ptp(g[:, 1]) <= tol
                and abs(path[i + 1, 0] - path[i, 0]) > tol
                and abs(path[i + 1, 1] - path[i, 1]) <= tol):
            level = float(np.median(g[:, 1]))
        cap_levels.append(level)
    cost = [np.inf] * (n + 1)
    cost[0] = 0.0
    previous = [None] * (n + 1)

    def update(i, j, fit, weight):
        value = cost[i] + weight
        if value < cost[j] - 1e-9:
            cost[j] = value
            previous[j] = (i, fit)

    for i in range(n):
        if not np.isfinite(cost[i]):
            continue
        # Retain an individual facet if no analytic curve covers it.
        fallback, _ = _line(path[i:i + 2])
        update(i, i + 1, fallback, 3.0)
        line_ok = arc_ok = True
        collected = []
        for j in range(i + 1, n + 1):
            collected.append(gv[j - 1])
            verts = np.unique(np.round(np.concatenate(collected), 6), axis=0)
            pts = path[i:j + 1]
            if line_ok:
                fit = _vertex_line(verts, pts, tol, diag)
                if preserve_caps and fit is not None:
                    levels = [z for z in cap_levels[i:j] if z is not None]
                    if levels:
                        z = levels[0]
                        # A flat cap's vertices may all lie on its rim. Do not
                        # join it to the last facet of an adjacent fillet:
                        # those two rings define a tilted line that would
                        # turn the cap into a cone.
                        if (np.max(np.abs(verts[:, 1] - z)) > tol
                                or np.max(np.abs(pts[:, 1] - z)) > max(3 * tol, diag * 1e-4)):
                            fit = None
                        else:
                            fit = {
                                "kind": "line",
                                "point": np.array([float(np.median(verts[:, 0])), z]),
                                "dir": np.array([1.0 if pts[-1, 0] > pts[0, 0] else -1.0, 0.0]),
                            }
                if fit is None:
                    line_ok = False
                else:
                    update(i, j, fit, 1.0)
            if arc_ok and j - i >= 3:
                fit = _vertex_arc(verts, pts, tol, diag)
                # Flat caps whose vertices all lie on a single rim are planar.
                if fit is not None and any(
                    np.max(np.ptp(g, axis=0)) <= tol for g in collected
                ):
                    fit = None
                if fit is None:
                    # Near a sphere's equator or pole, the first few chords
                    # may turn by less than the minimum arc angle.
                    if not (extended and _short_initial_arc(verts, pts, tol)):
                        arc_ok = False
                else:
                    update(i, j, fit, 1.1)
            if not line_ok and not arc_ok:
                break

    result = []
    j = n
    while j > 0:
        i, fit = previous[j]
        result.append({
            "fit": fit,
            "start": path[i].copy(),
            "end": path[j].copy(),
            "points": path[i:j + 1],
            "triangles": np.concatenate(groups[i:j]),
        })
        j = i
    result.reverse()
    return result


def _fit_axis_sphere(seg, vertex_rz, tol):
    """Constrain an accurately fitted, nearly axis-centered arc to a sphere."""
    fit = seg["fit"]
    if fit["kind"] != "arc":
        return None
    c = np.asarray(fit["center"], float)
    # The center of a short arc is sensitive to mesh noise. Allow a small
    # center offset only when the resulting sphere still fits every source
    # vertex within the normal profile tolerance.
    if abs(c[0]) > max(tol * 5.0, 0.01 * fit["radius"]):
        return None
    verts = np.unique(vertex_rz[seg["triangles"]].reshape(-1, 2), axis=0)
    if len(verts) < 4:
        return None
    mean = verts.mean(axis=0)
    q = verts - mean
    mat = np.c_[2.0 * q[:, 1], np.ones(len(q))]
    # Fit r^2 + z^2 to a circle whose center lies on the revolution axis.
    sol, _, rank, _ = np.linalg.lstsq(
        mat, verts[:, 0] ** 2 + q[:, 1] ** 2, rcond=None)
    if rank < 2:
        return None
    zc = float(sol[0])
    r2 = float(sol[1] + zc * zc)
    if not np.isfinite(r2) or r2 <= 0:
        return None
    center = np.array([0.0, zc + float(mean[1])])
    radius = float(np.sqrt(r2))
    if np.max(np.abs(np.linalg.norm(verts - center, axis=1) - radius)) > tol:
        return None
    pts = seg["points"]
    samples = np.vstack([pts, 0.5 * (pts[:-1] + pts[1:])])
    original = float(np.max(np.abs(
        np.linalg.norm(samples - c, axis=1) - fit["radius"])))
    if np.max(np.abs(np.linalg.norm(samples - center, axis=1) - radius)) > max(
            tol * 3.0, original + tol):
        return None
    return {"kind": "arc", "center": center, "radius": radius}


def _distance(fit, p):
    p = np.asarray(p, float)
    if fit["kind"] == "arc":
        return np.abs(np.linalg.norm(p - fit["center"], axis=-1) - fit["radius"])
    d = fit["dir"]
    q = p - fit["point"]
    return np.abs(q[..., 0] * d[1] - q[..., 1] * d[0])


def _project(fit, p):
    p = np.asarray(p, float)
    if fit["kind"] == "line":
        d = fit["dir"]
        return fit["point"] + np.dot(p - fit["point"], d) * d
    v = p - fit["center"]
    n = np.linalg.norm(v)
    return p.copy() if n < 1e-12 else fit["center"] + fit["radius"] * v / n


def _intersections(a, b):
    if a["kind"] == "arc" and b["kind"] == "line":
        a, b = b, a
    if a["kind"] == "line" and b["kind"] == "line":
        den = _cross(a["dir"], b["dir"])
        if abs(den) < 1e-8:
            return []
        t = _cross(b["point"] - a["point"], b["dir"]) / den
        return [a["point"] + t * a["dir"]]
    if a["kind"] == "line":
        d = a["dir"]
        foot = a["point"] + np.dot(b["center"] - a["point"], d) * d
        h = float(np.linalg.norm(foot - b["center"]))
        if h > b["radius"]:
            return [foot]
        delta = np.sqrt(max(0.0, b["radius"] ** 2 - h ** 2))
        return [foot + delta * d, foot - delta * d]
    delta = b["center"] - a["center"]
    dist = float(np.linalg.norm(delta))
    if dist < 1e-12:
        return []
    u = delta / dist
    x = (a["radius"] ** 2 - b["radius"] ** 2 + dist ** 2) / (2.0 * dist)
    h2 = a["radius"] ** 2 - x ** 2
    mid = a["center"] + x * u
    if h2 <= 0:
        return [mid]
    h = np.sqrt(h2)
    v = np.array([-u[1], u[0]])
    return [mid + h * v, mid - h * v]


def _junction(a, b, original, limit):
    candidates = _intersections(a, b)
    if candidates:
        p = min(candidates, key=lambda q: np.linalg.norm(q - original))
        if np.linalg.norm(p - original) <= limit:
            return np.asarray(p, float)
    # Nearly tangent curves: average the projections onto both curves.
    p = np.asarray(original, float)
    for _ in range(8):
        p = _project(a, p)
        p = _project(b, p)
    return p


def _split_planar_caps(path, triangles, p, groups, vertex_rz, tol):
    """Keep axial planar caps separate from adjacent curved profile segments."""
    v = vertex_rz[triangles]
    axial_flat = np.ptp(v[:, :, 1], axis=1) <= tol
    seg = np.diff(path, axis=0)
    length = np.linalg.norm(seg, axis=1)
    caps = axial_flat & (length > 0) & (np.abs(seg[:, 1]) <= np.maximum(tol, 1e-3 * length))

    out = [path[0]]
    new_groups = []
    offset = 0
    for g in groups:
        start = offset
        end = offset + len(g)
        for k in range(start + 1, end):
            if caps[k] != caps[k - 1]:
                out.append(path[k])
                new_groups.append(triangles[start:k])
                start = k
        out.append(path[end])
        new_groups.append(triangles[start:end])
        offset = end
    return np.asarray(out), new_groups


def _fit_analytic(path, triangles, vertex_rz, tiers, diag, preserve_caps=False,
                  extended=False):
    snapped = []
    profile = _fit_profile(path, triangles, vertex_rz, tiers, diag,
                           preserve_caps=preserve_caps, extended=extended,
                           snapped=snapped)
    if profile is None and snapped:
        # Preserve a previously recoverable profile if constraining an arc
        # to the axis prevents the adjacent curves from joining.
        return _fit_profile(path, triangles, vertex_rz, tiers, diag,
                            preserve_caps=preserve_caps, extended=extended)
    return profile


def _fit_profile(path, triangles, vertex_rz, tiers, diag, preserve_caps=False,
                 extended=False, snapped=None):
    # Section points lie on tessellation chords. Source vertices lie on the
    # original analytic surfaces and are used to recover the exact profile.
    tol = max(1e-4, diag * 2e-5)
    if extended:
        # Full spheres and tori are single circular profiles. Fit them
        # directly instead of running the general segmentation search.
        verts = np.unique(vertex_rz[triangles].reshape(-1, 2), axis=0)
        circle, residual = _circle(verts)
        closed_path = bool(np.linalg.norm(path[0] - path[-1]) <= 1e-9
                           and path[0, 0] > tol)
        if circle is not None and residual <= tol and len(path) >= 8:
            c, radius = circle["center"], circle["radius"]
            samples = np.vstack([path, 0.5 * (path[:-1] + path[1:])])
            chord = max(tol * 3.0, diag * 0.005)
            if np.max(np.abs(np.linalg.norm(samples - c, axis=1) - radius)) <= chord:
                v = np.diff(path, axis=0)
                turns = np.arctan2(v[:-1, 0] * v[1:, 1] - v[:-1, 1] * v[1:, 0],
                                   np.sum(v[:-1] * v[1:], axis=1))
                eps = np.radians(0.05)
                consistent = np.all(turns > -eps) or np.all(turns < eps)
                direction = 1.0 if np.sum(turns) > 0 else -1.0
                if consistent and closed_path and c[0] - radius > tol:
                    a = c + np.array([radius, 0.0])
                    b = c - np.array([radius, 0.0])
                    m1 = c + np.array([0.0, direction * radius])
                    m2 = c - np.array([0.0, direction * radius])
                    return [("arc", a, m1, b), ("arc", b, m2, a.copy())]
                if (consistent and not closed_path and abs(c[0]) <= tol
                        and abs(path[0, 0]) <= tol and abs(path[-1, 0]) <= tol):
                    c = np.array([0.0, c[1]])
                    start = np.array([0.0, c[1] + np.sign(path[0, 1] - c[1]) * radius])
                    end = np.array([0.0, c[1] + np.sign(path[-1, 1] - c[1]) * radius])
                    if np.linalg.norm(start - end) > radius:
                        return [("arc", start, c + np.array([radius, 0.0]), end)]
    p, groups = _simplify(path, triangles, tol)
    if preserve_caps:
        p, groups = _split_planar_caps(path, triangles, p, groups, vertex_rz, tol)
    if extended:
        segments = _segment(p, groups, vertex_rz, tol, diag,
                            preserve_caps=preserve_caps, extended=True)
    else:
        segments = _segment(p, groups, vertex_rz, tol, diag, preserve_caps=preserve_caps)
    if preserve_caps:
        for seg in segments:
            v = vertex_rz[seg["triangles"]].reshape(-1, 2)
            pts = seg["points"]
            if (len(v) and np.ptp(v[:, 1]) <= tol
                    and np.ptp(pts[:, 1]) <= max(tol * 3.0, diag * 1e-4)
                    and abs(pts[-1, 0] - pts[0, 0]) > tol):
                seg["fit"] = {
                    "kind": "line",
                    "point": np.array([float(np.median(v[:, 0])),
                                       float(np.median(v[:, 1]))]),
                    "dir": np.array([1.0 if pts[-1, 0] > pts[0, 0] else -1.0, 0.0]),
                }
    for seg in segments:
        fit = seg["fit"]
        if fit["kind"] == "line" and abs(fit["dir"][0]) < 1e-12:
            for tier in tiers:
                radius = float(tier["radius"])
                if abs(radius - fit["point"][0]) <= max(tol * 5, 1e-4):
                    fit["point"][0] = radius
                    break

    # Merge adjacent pieces of the same analytic curve, which can arise when
    # tessellation splits a circular arc unevenly.
    merged = []
    for seg in segments:
        if merged and merged[-1]["fit"]["kind"] == seg["fit"]["kind"]:
            prev = merged[-1]
            a, b = prev["fit"], seg["fit"]
            same = False
            if a["kind"] == "line":
                same = (abs(_cross(a["dir"], b["dir"])) < 1e-4
                        and _distance(a, b["point"]) <= tol * 5)
            else:
                same = (np.linalg.norm(a["center"] - b["center"]) <= max(tol * 10, 1e-3)
                        and abs(a["radius"] - b["radius"]) <= max(tol * 10, 1e-3))
            if same:
                prev["end"] = seg["end"]
                prev["points"] = np.vstack([prev["points"], seg["points"][1:]])
                prev["triangles"] = np.concatenate([prev["triangles"], seg["triangles"]])
                continue
        merged.append(seg)
    segments = merged

    for seg in segments if snapped is not None else ():
        sphere = _fit_axis_sphere(seg, vertex_rz, tol)
        if sphere is not None:
            seg["fit"] = sphere
            snapped.append(True)

    closed = bool(np.linalg.norm(path[0] - path[-1]) <= 1e-9
                  and path[0, 0] > tol)
    axis_fit = {"kind": "line", "point": np.zeros(2), "dir": np.array([0.0, 1.0])}
    limit = max(0.1, diag * 0.01)
    if closed:
        if len(segments) < 2:
            return None
        first, last = segments[0], segments[-1]
        a, b = last["fit"], first["fit"]
        same = False
        if a["kind"] == b["kind"] == "line":
            same = (abs(_cross(a["dir"], b["dir"])) < 1e-4
                    and _distance(a, b["point"]) <= tol * 5)
        elif a["kind"] == b["kind"] == "arc":
            same = (np.linalg.norm(a["center"] - b["center"]) <= max(tol * 10, 1e-3)
                    and abs(a["radius"] - b["radius"]) <= max(tol * 10, 1e-3))
        if same and len(segments) > 2:
            last["end"] = first["end"]
            last["points"] = np.vstack([last["points"], first["points"][1:]])
            last["triangles"] = np.concatenate([last["triangles"], first["triangles"]])
            segments = segments[1:]
        start = _junction(segments[-1]["fit"], segments[0]["fit"],
                          segments[0]["start"], limit)
        joints = [start]
        for a, b in zip(segments, segments[1:]):
            joints.append(_junction(a["fit"], b["fit"], a["end"], limit))
        joints.append(start.copy())
    else:
        joints = [_junction(axis_fit, segments[0]["fit"], p[0], limit)]
        for a, b in zip(segments, segments[1:]):
            joints.append(_junction(a["fit"], b["fit"], a["end"], limit))
        joints.append(_junction(segments[-1]["fit"], axis_fit, p[-1], limit))
        joints[0][0] = joints[-1][0] = 0.0

    profile = []
    for i, seg in enumerate(segments):
        start, end = np.asarray(joints[i], float), np.asarray(joints[i + 1], float)
        if np.linalg.norm(end - start) <= 1e-7:
            continue
        if min(start[0], end[0]) < -tol:
            return None
        fit = seg["fit"]
        if fit["kind"] == "line":
            profile.append(_FittedSegment(("line", start, end), fit))
        else:
            c, radius = fit["center"], fit["radius"]
            if (abs(np.linalg.norm(start - c) - radius) > max(tol * 10, 1e-3)
                    or abs(np.linalg.norm(end - c) - radius) > max(tol * 10, 1e-3)):
                return None
            pts = seg["points"]
            angles = np.unwrap(np.arctan2(pts[:, 1] - c[1], pts[:, 0] - c[0]))
            direction = 1.0 if angles[-1] > angles[0] else -1.0
            a0 = np.arctan2(start[1] - c[1], start[0] - c[0])
            a1 = np.arctan2(end[1] - c[1], end[0] - c[0])
            span = (direction * (a1 - a0)) % (2.0 * np.pi)
            if span <= 1e-8 or span >= np.pi * 1.999:
                return None
            amid = a0 + direction * span / 2.0
            mid = c + radius * np.array([np.cos(amid), np.sin(amid)])
            if mid[0] < -tol:
                return None
            profile.append(_FittedSegment(("arc", start, mid, end), fit))
    return profile


class _FittedSegment(tuple):
    """Profile segment retaining the analytic fit used to create it."""
    def __new__(cls, values, fit):
        obj = super().__new__(cls, values)
        obj.fit = fit
        return obj


def _reconcile_spherical_profile(profile, diag):
    """Make spherical arcs and their adjacent profile curves exactly consistent.

    Near a tangent junction, tiny differences between independently fitted
    cylinder and sphere radii move the intersection along the axis. The arc
    through that junction is then slightly off-axis, and OCCT emits a generic
    surface of revolution.
    """
    n = len(profile)
    if n == 0:
        return None
    tol = max(1e-4, diag * 2e-5)
    fits = [getattr(seg, "fit", None) for seg in profile]

    def sphere(i):
        f = fits[i]
        return (f is not None and f["kind"] == "arc"
                and abs(float(f["center"][0])) <= 1e-12)

    def vertical(i):
        seg = profile[i]
        return (seg[0] == "line"
                and abs(float(seg[1][0] - seg[2][0])) <= 1e-10
                and abs(float(seg[1][1] - seg[2][1])) > 1e-7)

    spheres = [i for i in range(n) if sphere(i)]
    if not spheres:
        return None

    points = [np.array(profile[0][1], float)]
    points += [np.array(seg[-1], float) for seg in profile]
    closed = bool(np.linalg.norm(points[0] - points[-1]) <= 1e-9
                  and points[0][0] > tol)

    def index(k):
        return 0 if closed and k == n else k

    def adjacent(i, side):
        j = i - 1 if side == 0 else i + 1
        if 0 <= j < n:
            return j
        if closed:
            return j % n
        return None

    parent = list(range(n))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(i, j):
        parent[find(j)] = find(i)

    tangent = set()
    for i in spheres:
        f = fits[i]
        radius = float(f["radius"])
        zc = float(f["center"][1])
        for side in (0, 1):
            j = adjacent(i, side)
            if j is None or not vertical(j):
                continue
            k = index(i + side)
            q = points[k]
            cyl = float(profile[j][1][0])
            radial = max(tol * 3.0, 1e-4)
            axial = np.sqrt(2.0 * radius * radial + radial * radial) + tol
            if (q[0] > tol and abs(cyl - radius) <= radial
                    and abs(float(q[1]) - zc) <= axial):
                tangent.add((i, side))
                union(i, j)

    radii = {i: float(fits[i]["radius"]) for i in spheres}
    groups = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(i)
    for group in groups.values():
        ss = [i for i in group if sphere(i)]
        if not ss or len(group) == 1:
            continue
        values = [float(fits[i]["radius"]) for i in ss]
        values += [float(profile[i][1][0]) for i in group if vertical(i)]
        if max(values) - min(values) > max(tol * 3.0, 1e-4):
            return None
        common = float(np.mean([float(fits[i]["radius"]) for i in ss]))
        for i in ss:
            radii[i] = common
        for i in group:
            if vertical(i):
                for side in (0, 1):
                    points[index(i + side)][0] = common

    fixed = set()
    for i, side in tangent:
        k = index(i + side)
        points[k] = np.array([radii[i], float(fits[i]["center"][1])])
        fixed.add(k)

    for i in spheres:
        center = np.array([0.0, float(fits[i]["center"][1])])
        radius = radii[i]
        fit = {"kind": "arc", "center": center, "radius": radius}
        for side in (0, 1):
            k = index(i + side)
            if k in fixed:
                continue
            q = points[k]
            if abs(float(q[0])) <= 1e-12:
                sign = 1.0 if q[1] >= center[1] else -1.0
                points[k] = np.array([0.0, center[1] + sign * radius])
                fixed.add(k)
                continue
            if abs(float(np.linalg.norm(q - center)) - radius) <= 1e-12:
                continue
            j = adjacent(i, side)
            candidate = None
            if j is not None and profile[j][0] == "line":
                other = points[index(j + 1 if side == 1 else j)]
                a = np.asarray(profile[j][1], float)
                b = np.asarray(profile[j][2], float)
                direction = b - a
                length = float(np.linalg.norm(direction))
                if length > 1e-12:
                    direction = direction / length
                    if abs(direction[0]) <= 1e-12:
                        direction = np.array([0.0, 1.0])
                    elif abs(direction[1]) <= 1e-12:
                        direction = np.array([1.0, 0.0])
                    line = {"kind": "line", "point": other.copy(),
                            "dir": direction}
                    options = _intersections(line, fit)
                    options = [np.asarray(x, float) for x in options
                               if abs(float(np.linalg.norm(x - center)) - radius)
                               <= max(1e-9, radius * 1e-10)]
                    if options:
                        candidate = min(options, key=lambda x: np.linalg.norm(x - q))
            if candidate is None:
                candidate = _project(fit, q)
            points[k] = np.asarray(candidate, float).copy()
            fixed.add(k)

    if closed:
        points[n] = points[0].copy()

    result = []
    limit = max(0.1, diag * 0.01)
    for i, seg in enumerate(profile):
        start, end = points[i].copy(), points[i + 1].copy()
        if (np.linalg.norm(start - seg[1]) > limit
                or np.linalg.norm(end - seg[-1]) > limit
                or np.linalg.norm(end - start) <= 1e-7
                or min(start[0], end[0]) < -tol):
            return None
        if seg[0] == "line":
            result.append(("line", start, end))
        elif sphere(i):
            center = np.array([0.0, float(fits[i]["center"][1])])
            radius = radii[i]
            a0 = np.arctan2(start[1] - center[1], start[0] - center[0])
            a1 = np.arctan2(end[1] - center[1], end[0] - center[0])
            m0 = np.arctan2(seg[2][1] - center[1], seg[2][0] - center[0])
            old0 = np.arctan2(seg[1][1] - center[1], seg[1][0] - center[0])
            old1 = np.arctan2(seg[-1][1] - center[1], seg[-1][0] - center[0])
            ccw = (old1 - old0) % (2.0 * np.pi)
            direction = 1.0 if ((m0 - old0) % (2.0 * np.pi)) <= ccw else -1.0
            span = (direction * (a1 - a0)) % (2.0 * np.pi)
            if span <= 1e-8 or span >= np.pi * 1.999:
                return None
            angle = a0 + direction * span / 2.0
            mid = center + radius * np.array([np.cos(angle), np.sin(angle)])
            if mid[0] < -tol:
                return None
            result.append(("arc", start, mid, end))
        else:
            result.append(("arc", start, np.array(seg[2], float), end))
    return result


def is_coaxial(feature, axis, origin, angular_tol=1e-6, offset_tol=1e-3):
    """Whether a cylindrical or conical feature shares the revolution axis."""
    axis = _unit(axis)
    ha = _unit(feature["axis"])
    hp = np.asarray(feature["point"], float) - np.asarray(origin, float)
    offset = np.linalg.norm(hp - np.dot(hp, axis) * axis)
    return bool(abs(abs(float(np.dot(ha, axis))) - 1.0) < angular_tol
                and offset < offset_tol)


def _spherical_segment(solid):
    """Rebuild a simple spherical cap or zone as an elementary sphere."""
    import cadquery as cq
    from OCP.BRepAdaptor import BRepAdaptor_Surface

    faces = solid.Faces()
    curved = [f for f in faces if f.geomType() == "REVOLUTION"]
    planes = [f for f in faces if f.geomType() == "PLANE"]
    if len(curved) != 1 or not 2 <= len(faces) <= 3 or len(planes) != len(faces) - 1:
        return solid
    f = curved[0]
    try:
        ad = BRepAdaptor_Surface(f.wrapped)
        rev = ad.AxeOfRevolution()
        circle = ad.BasisCurve().Circle()
        center = np.array(circle.Location().Coord(), float)
        axis = _unit(rev.Direction().Coord())
        loc = np.array(rev.Location().Coord(), float)
        projected = loc + np.dot(center - loc, axis) * axis
        radius = float(circle.Radius())
        tol = max(1e-4, radius * 1e-4)
        if np.linalg.norm(center - projected) > tol:
            return solid
        center = projected
        for plane in planes:
            n = plane.normalAt()
            if abs(abs(float(np.dot(axis, n.toTuple()))) - 1.0) > 1e-6:
                return solid
        angles = []
        for vertex in f.Vertices():
            d = np.array(vertex.toTuple(), float) - center
            length = float(np.linalg.norm(d))
            if length <= 0:
                return solid
            angles.append(float(np.degrees(np.arcsin(
                np.clip(np.dot(d, axis) / length, -1.0, 1.0)))))
        if len(angles) < 2 or max(angles) - min(angles) <= 1e-6:
            return solid
        candidate = cq.Solid.makeSphere(
            radius, cq.Vector(*center), cq.Vector(*axis),
            min(angles), max(angles))
        volume = float(solid.Volume())
        if (candidate.isValid() and len(candidate.Solids()) == 1
                and abs(candidate.Volume() - volume) <= max(1e-6, volume * 1e-5)
                and abs(candidate.Area() - solid.Area()) <= max(
                    1e-5, solid.Area() * 1e-5)):
            if (candidate.Center() - solid.Center()).Length <= tol:
                return candidate
    except Exception:
        pass
    return solid



def _point_in_poly(pt, poly):
    """Ray-casting 2D point-in-polygon test."""
    x, y = float(pt[0]), float(pt[1])
    inside = False
    n = len(poly)
    for i in range(n):
        x1, y1 = float(poly[i][0]), float(poly[i][1])
        x2, y2 = float(poly[(i + 1) % n][0]), float(poly[(i + 1) % n][1])
        if (y1 > y) != (y2 > y):
            x_int = x1 + (y - y1) * (x2 - x1) / (y2 - y1)
            if x < x_int:
                inside = not inside
    return inside


def _profile_polygon(profile):
    """Sample a 2D revolved profile into a closed polygon for convexity checks."""
    pts = []
    for seg in profile:
        if seg[0] == "line":
            pts.append(np.asarray(seg[1], float))
        else:
            p1 = np.asarray(seg[1], float)
            pm = np.asarray(seg[2], float)
            p2 = np.asarray(seg[3], float)
            fit, _ = _circle(np.array([p1, pm, p2]))
            if fit is None:
                pts.extend([p1, pm])
            else:
                c, r = fit["center"], fit["radius"]
                a1 = np.arctan2(p1[1] - c[1], p1[0] - c[0])
                am = np.arctan2(pm[1] - c[1], pm[0] - c[0])
                a2 = np.arctan2(p2[1] - c[1], p2[0] - c[0])
                d12 = (a2 - a1) % (2.0 * np.pi)
                d1m = (am - a1) % (2.0 * np.pi)
                sweep = d12 if d1m <= d12 else d12 - 2.0 * np.pi
                for k in range(8):
                    ang = a1 + sweep * (k / 8.0)
                    pts.append(c + r * np.array([np.cos(ang), np.sin(ang)]))
    if profile:
        end_pt = np.asarray(profile[-1][-1], float)
        if np.linalg.norm(end_pt - np.asarray(profile[0][1], float)) > 1e-6:
            pts.append(end_pt)
    return np.asarray(pts, float)


def _classify_axis_line(seg, diag):
    """Return ('V', Rw, L) for vertical cylinder line, ('H', Zp, L) for horizontal plane, else None."""
    if seg[0] != "line":
        return None
    p1 = np.asarray(seg[1], float)
    p2 = np.asarray(seg[2], float)
    d = p2 - p1
    L = float(np.linalg.norm(d))
    if L < max(1e-3, diag * 1e-4):
        return None
    if abs(d[0]) <= 1e-3 * L:
        return ("V", 0.5 * float(p1[0] + p2[0]), L)
    if abs(d[1]) <= 1e-3 * L:
        return ("H", 0.5 * float(p1[1] + p2[1]), L)
    return None


def _find_convex_rims(profile, diag):
    """Identify candidate convex ~90 deg rims (filleted or sharp) on a 2D revolved profile."""
    n = len(profile)
    if n < 3:
        return []
    poly = _profile_polygon(profile)
    if len(poly) < 3:
        return []
    closed = np.linalg.norm(
        np.asarray(profile[-1][-1], float) - np.asarray(profile[0][1], float)
    ) <= max(1e-3, diag * 1e-4)
    min_r = max(0.5, diag * 1e-3)
    join_tol = max(1e-2, diag * 2e-4)
    rims = []

    for i in range(n):
        seg = profile[i]
        if seg[0] == "arc":
            if not closed and (i == 0 or i == n - 1):
                continue
            i_prev = (i - 1) % n
            i_nxt = (i + 1) % n
            prev, nxt = profile[i_prev], profile[i_nxt]
            if (np.linalg.norm(np.asarray(prev[-1], float) - np.asarray(seg[1], float)) > join_tol
                    or np.linalg.norm(np.asarray(seg[-1], float) - np.asarray(nxt[1], float)) > join_tol):
                continue
            c_prev = _classify_axis_line(prev, diag)
            c_nxt = _classify_axis_line(nxt, diag)
            if c_prev is None or c_nxt is None or c_prev[0] == c_nxt[0]:
                continue
            v_info, v_seg = (c_prev, prev) if c_prev[0] == "V" else (c_nxt, nxt)
            h_info, h_seg = (c_prev, prev) if c_prev[0] == "H" else (c_nxt, nxt)
            Rw, Zp = v_info[1], h_info[1]
            if Rw < min_r:
                continue
            C = np.array([Rw, Zp], float)
            h_pts = [np.asarray(h_seg[1], float), np.asarray(h_seg[2], float)]
            v_pts = [np.asarray(v_seg[1], float), np.asarray(v_seg[2], float)]
            h_far = max(h_pts, key=lambda q: abs(q[0] - Rw))
            v_far = max(v_pts, key=lambda q: abs(q[1] - Zp))
            s_r = 1.0 if h_far[0] > Rw else -1.0
            s_z = 1.0 if v_far[1] > Zp else -1.0
            len_r = abs(float(h_far[0]) - Rw)
            len_z = abs(float(v_far[1]) - Zp)
            fit, _ = _circle(np.array([seg[1], seg[2], seg[3]], float))
            if fit is None:
                continue
            f0 = float(fit["radius"])
            oc = fit["center"]
            expected_oc = np.array([Rw + s_r * f0, Zp + s_z * f0], float)
            if np.linalg.norm(oc - expected_oc) > max(0.05, 0.05 * f0):
                continue
            if f0 >= min(len_r, len_z) * 0.95:
                continue
            in_off = f0 + min(len_r - f0, len_z - f0) * 0.15
            out_off = max(0.05, f0 * 0.1)
            if not _point_in_poly(C + np.array([s_r, s_z]) * in_off, poly):
                continue
            if _point_in_poly(C - np.array([s_r, s_z]) * out_off, poly):
                continue
            rims.append({
                "kind": "arc",
                "arc_idx": i,
                "prev_idx": i_prev,
                "nxt_idx": i_nxt,
                "Rw": Rw,
                "Zp": Zp,
                "s_r": s_r,
                "s_z": s_z,
                "len_r": len_r,
                "len_z": len_z,
                "f0": f0,
            })
        elif seg[0] == "line":
            if not closed and i == n - 1:
                continue
            i_nxt = (i + 1) % n
            nxt = profile[i_nxt]
            if nxt[0] != "line":
                continue
            if np.linalg.norm(np.asarray(seg[2], float) - np.asarray(nxt[1], float)) > join_tol:
                continue
            c_prev = _classify_axis_line(seg, diag)
            c_nxt = _classify_axis_line(nxt, diag)
            if c_prev is None or c_nxt is None or c_prev[0] == c_nxt[0]:
                continue
            v_info, v_seg = (c_prev, seg) if c_prev[0] == "V" else (c_nxt, nxt)
            h_info, h_seg = (c_prev, seg) if c_prev[0] == "H" else (c_nxt, nxt)
            Rw, Zp = v_info[1], h_info[1]
            if Rw < min_r:
                continue
            C = np.array([Rw, Zp], float)
            h_pts = [np.asarray(h_seg[1], float), np.asarray(h_seg[2], float)]
            v_pts = [np.asarray(v_seg[1], float), np.asarray(v_seg[2], float)]
            h_far = max(h_pts, key=lambda q: abs(q[0] - Rw))
            v_far = max(v_pts, key=lambda q: abs(q[1] - Zp))
            s_r = 1.0 if h_far[0] > Rw else -1.0
            s_z = 1.0 if v_far[1] > Zp else -1.0
            len_r = abs(float(h_far[0]) - Rw)
            len_z = abs(float(v_far[1]) - Zp)
            in_off = min(len_r, len_z) * 0.15
            out_off = min(in_off, 0.5)
            if not _point_in_poly(C + np.array([s_r, s_z]) * in_off, poly):
                continue
            if _point_in_poly(C - np.array([s_r, s_z]) * out_off, poly):
                continue
            rims.append({
                "kind": "sharp",
                "arc_idx": None,
                "prev_idx": i,
                "nxt_idx": i_nxt,
                "Rw": Rw,
                "Zp": Zp,
                "s_r": s_r,
                "s_z": s_z,
                "len_r": len_r,
                "len_z": len_z,
                "f0": 0.0,
            })
    return rims


def _classify_rim_angle(T_sub, origin, axis, u, Rw, Zp, s_r, s_z, box_m):
    """Classify the rim cross-section at meridian direction u -> 0.0 (sharp), f>0, or None."""
    segs, _ = _section(T_sub, origin, axis, u)
    if len(segs) == 0:
        return None
    v = s_r * (segs[:, :, 0] - Rw) - s_z * (segs[:, :, 1] - Zp)
    cross = ((v[:, 0] <= 0.0) & (v[:, 1] >= 0.0)) | ((v[:, 0] >= 0.0) & (v[:, 1] <= 0.0))
    idx = np.flatnonzero(cross)
    best_t = None
    sqrt2 = float(np.sqrt(2.0))
    for i in idx:
        dv = float(v[i, 0] - v[i, 1])
        frac = 0.5 if abs(dv) < 1e-12 else float(v[i, 0]) / dv
        p = segs[i, 0] + frac * (segs[i, 1] - segs[i, 0])
        dr_in = s_r * (float(p[0]) - Rw)
        dz_in = s_z * (float(p[1]) - Zp)
        if -0.05 <= dr_in <= box_m * 0.9 and -0.05 <= dz_in <= box_m * 0.9:
            t_val = 0.5 * (dr_in + dz_in) * sqrt2
            if best_t is None or t_val < best_t:
                best_t = t_val
    if best_t is None:
        return None
    f_imp = max(0.0, best_t / (sqrt2 - 1.0))
    pts = segs.reshape(-1, 2)
    w = max(f_imp, 0.5) + 0.15
    dr_all = s_r * (pts[:, 0] - Rw)
    dz_all = s_z * (pts[:, 1] - Zp)
    in_box = (dr_all >= -0.05) & (dr_all <= w) & (dz_all >= -0.05) & (dz_all <= w)
    bpts = pts[in_box]
    if len(bpts) < 2:
        return None
    if f_imp < 0.08:
        d_wall = np.minimum(np.abs(bpts[:, 0] - Rw), np.abs(bpts[:, 1] - Zp))
        return 0.0 if float(np.max(d_wall)) < 0.05 else None
    oc = np.array([Rw + s_r * f_imp, Zp + s_z * f_imp], float)
    in_arc = (dr_all[in_box] <= f_imp + 0.02) & (dz_all[in_box] <= f_imp + 0.02)
    apts = bpts[in_arc]
    if len(apts) < 3:
        return None
    d_arc = np.abs(np.linalg.norm(apts - oc, axis=1) - f_imp)
    if float(np.max(d_arc)) < max(0.03, 0.025 * f_imp):
        return float(f_imp)
    return None


def _sample_rim_sectors(T, origin, axis, b1, b2, rim):
    """Sample a candidate convex rim densely and return variable sector cuts or None if uniform."""
    Rw, Zp = rim["Rw"], rim["Zp"]
    s_r, s_z = rim["s_r"], rim["s_z"]
    f0 = rim["f0"]
    box_m = min(max(f0 * 3.5, 4.0), rim["len_r"] * 0.85, rim["len_z"] * 0.85)
    if box_m < 0.4:
        return None

    rel = T - origin
    tz = rel @ axis
    tr = np.linalg.norm(rel - tz[:, :, None] * axis, axis=2)
    r_lo = min(Rw, Rw + s_r * box_m) - 0.5
    r_hi = max(Rw, Rw + s_r * box_m) + 0.5
    z_lo = min(Zp, Zp + s_z * box_m) - 0.5
    z_hi = max(Zp, Zp + s_z * box_m) + 0.5
    mask = (
        (tr.max(axis=1) >= r_lo) & (tr.min(axis=1) <= r_hi)
        & (tz.max(axis=1) >= z_lo) & (tz.min(axis=1) <= z_hi)
    )
    T_sub = T[mask]
    if len(T_sub) < 4:
        return None

    # Fast 36-angle (10 deg) pre-check: skip dense scan if uniform with no cutouts.
    tol_f0 = max(0.08, 0.08 * f0)
    needs_dense = False
    for k in range(36):
        ang = np.radians(k * 10.0 + 5.0)
        u = np.cos(ang) * b1 + np.sin(ang) * b2
        val = _classify_rim_angle(T_sub, origin, axis, u, Rw, Zp, s_r, s_z, box_m)
        if val is None or abs(val - f0) > tol_f0:
            needs_dense = True
            break
    if not needs_dense:
        return None

    # Dense 360-angle (1 deg) scan.
    n_ang = 360
    raw = []
    for k in range(n_ang):
        ang = np.radians(k + 0.5)
        u = np.cos(ang) * b1 + np.sin(ang) * b2
        raw.append(_classify_rim_angle(T_sub, origin, axis, u, Rw, Zp, s_r, s_z, box_m))

    valid_vals = sorted(v for v in raw if v is not None)
    if len(valid_vals) < n_ang // 2:
        return None

    # Cluster valid radii into distinct states (sharp=0.0 separated from f>0).
    clusters = []
    for v in valid_vals:
        if not clusters:
            clusters.append([v])
        else:
            rep = float(np.median(clusters[-1]))
            same_cluster = (
                (rep == 0.0 and v == 0.0)
                or (rep > 0.0 and v > 0.0 and abs(v - rep) <= max(0.08, 0.08 * max(v, rep)))
            )
            if same_cluster:
                clusters[-1].append(v)
            else:
                clusters.append([v])
    reps = [0.0 if float(np.median(c)) == 0.0 else float(np.median(c)) for c in clusters]
    if len(reps) < 2:
        return None

    labels = []
    for v in raw:
        if v is None:
            labels.append(-1)
        else:
            best_c = min(range(len(reps)), key=lambda ci: abs(v - reps[ci]))
            labels.append(best_c)

    # Extract circular contiguous runs of identical non-cutout labels.
    runs = []
    i = 0
    while i < n_ang:
        lab = labels[i]
        j = i + 1
        while j < n_ang and labels[j] == lab:
            j += 1
        runs.append([lab, float(i), float(j), j - i])
        i = j
    if len(runs) > 1 and runs[0][0] == runs[-1][0]:
        runs[-1][2] = runs[0][2] + 360.0
        runs[-1][3] += runs[0][3]
        runs.pop(0)

    # Keep only valid (non-cutout) runs with >= 3 deg support.
    valid_runs = [r for r in runs if r[0] >= 0 and r[3] >= 3]
    distinct_states = {r[0] for r in valid_runs}
    if len(distinct_states) < 2:
        return None
    if sum(r[3] for r in valid_runs) < n_ang // 2:
        return None

    # Sort runs by start angle in [0, 360).
    valid_runs.sort(key=lambda r: r[1] % 360.0)

    # Exact vertex-based radius refinement per filleted run using f = dr + dz + sqrt(2*dr*dz).
    v_sub = T_sub.reshape(-1, 3) - origin
    vx = v_sub @ b1
    vy = v_sub @ b2
    vz = v_sub @ axis
    vr = np.hypot(vx, vy)
    vth = np.degrees(np.arctan2(vy, vx)) % 360.0
    vdr = s_r * (vr - Rw)
    vdz = s_z * (vz - Zp)

    # Compute wedge boundaries at midpoints of gaps between consecutive valid runs.
    m = len(valid_runs)
    mids = []
    for idx_r in range(m):
        end_cur = valid_runs[idx_r][2] % 360.0
        start_nxt = valid_runs[(idx_r + 1) % m][1] % 360.0
        gap = (start_nxt - end_cur) % 360.0
        mids.append((end_cur + 0.5 * gap) % 360.0)

    sectors = []
    for idx_r, (lab, r_start, r_end, r_len) in enumerate(valid_runs):
        f_rough = reps[lab]
        if f_rough <= 0.0:
            continue
        trim = min(2.0, 0.2 * r_len)
        a_lo = (r_start + trim) % 360.0
        a_hi = (r_end - trim) % 360.0
        if a_lo <= a_hi:
            in_ang = (vth >= a_lo) & (vth <= a_hi)
        else:
            in_ang = (vth >= a_lo) | (vth <= a_hi)
        in_fil = (
            in_ang
            & (vdr >= 0.08 * f_rough) & (vdr <= 0.92 * f_rough)
            & (vdz >= 0.08 * f_rough) & (vdz <= 0.92 * f_rough)
        )
        if int(np.sum(in_fil)) >= 10:
            f_verts = vdr[in_fil] + vdz[in_fil] + np.sqrt(2.0 * vdr[in_fil] * vdz[in_fil])
            good = np.abs(f_verts - f_rough) <= max(0.08, 0.08 * f_rough)
            f_exact = float(np.median(f_verts[good])) if int(np.sum(good)) >= 10 else f_rough
        else:
            f_exact = f_rough
        w_start = mids[(idx_r - 1) % m]
        w_end = mids[idx_r]
        sectors.append((f_exact, w_start, w_end))

    return sectors if sectors else None


def _apply_variable_rims(profile, variable_rims, revolve_profile, origin, axis, b1, b2):
    """Sharpen variable rims in profile, revolve, and cut per-sector revolved fillet wedges."""
    import cadquery as cq
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
    from OCP.gp import gp_Trsf

    pp = [list(seg) for seg in profile]
    to_delete = []
    for rim, _ in variable_rims:
        if rim["kind"] == "arc":
            C = np.array([rim["Rw"], rim["Zp"]], float)
            pp[rim["prev_idx"]][-1] = C
            pp[rim["nxt_idx"]][1] = C
            to_delete.append(rim["arc_idx"])
    for idx in sorted(set(to_delete), reverse=True):
        del pp[idx]
    sharp_profile = [tuple(seg) for seg in pp]

    solid = revolve_profile(sharp_profile)
    if solid is None:
        return None

    M = np.column_stack([b1, b2, axis])
    tr = gp_Trsf()
    tr.SetValues(
        float(M[0, 0]), float(M[0, 1]), float(M[0, 2]), float(origin[0]),
        float(M[1, 0]), float(M[1, 1]), float(M[1, 2]), float(origin[1]),
        float(M[2, 0]), float(M[2, 1]), float(M[2, 2]), float(origin[2]),
    )
    sqrt2 = float(np.sqrt(2.0))

    for rim, sectors in variable_rims:
        Rw, Zp = rim["Rw"], rim["Zp"]
        s_r, s_z = rim["s_r"], rim["s_z"]
        for f, start_deg, end_deg in sectors:
            span = (end_deg - start_deg) % 360.0
            if span < 0.5 or span > 359.5:
                continue
            eps = max(0.2, min(0.5, 0.25 * f))

            def P(r, z):
                return cq.Vector(float(r), 0.0, float(z))

            p_h = P(Rw + s_r * f, Zp)
            p_v = P(Rw, Zp + s_z * f)
            p_mid = P(
                Rw + s_r * f * (1.0 - 1.0 / sqrt2),
                Zp + s_z * f * (1.0 - 1.0 / sqrt2),
            )
            q1 = P(Rw + s_r * f, Zp - s_z * eps)
            q2 = P(Rw - s_r * eps, Zp - s_z * eps)
            q3 = P(Rw - s_r * eps, Zp + s_z * f)
            edges = [
                cq.Edge.makeThreePointArc(p_v, p_mid, p_h),
                cq.Edge.makeLine(p_h, q1),
                cq.Edge.makeLine(q1, q2),
                cq.Edge.makeLine(q2, q3),
                cq.Edge.makeLine(q3, p_v),
            ]
            wire = cq.Wire.assembleEdges(edges)
            if not wire.IsClosed():
                return None
            tool_360 = cq.Solid.revolve(
                wire, [], 360.0, cq.Vector(0, 0, 0), cq.Vector(0, 0, 1)
            )
            if tool_360.Volume() < 0:
                tool_360 = cq.Solid(tool_360.wrapped.Reversed())

            r_w = Rw + abs(eps) + f + 5.0
            z_lo = min(Zp, Zp + s_z * f) - eps - 2.0
            z_hi = max(Zp, Zp + s_z * f) + eps + 2.0
            wedge = cq.Solid.makeCylinder(
                float(r_w), float(z_hi - z_lo),
                cq.Vector(0, 0, float(z_lo)), cq.Vector(0, 0, 1), float(span),
            ).rotate((0, 0, 0), (0, 0, 1), float(start_deg))
            tool_local = tool_360.intersect(wedge)
            if tool_local.Volume() <= 0:
                return None
            tool_world = cq.Shape.cast(
                BRepBuilderAPI_Transform(tool_local.wrapped, tr, True).Shape()
            )
            solid = solid.cut(tool_world)

    solid = solid.clean()
    solids = solid.Solids()
    if len(solids) != 1:
        return None
    solid = solids[0]
    if not solid.isValid() or solid.Volume() <= 0:
        return None
    if any(f.geomType() in ("BSPLINE", "REVOLUTION") for f in solid.Faces()):
        return None
    return solid


def build_revolved_base(tiers, holes, T, comp_fids, preserve_caps=False, axis=None,
                        extra_excluded=None):
    """Build a revolved base from source triangles, excluding cut holes.

    Returns None unless a clean meridional profile can be recovered.
    """
    import cadquery as cq

    extended = axis is not None
    if extended:
        # An explicit (direction, point) permits profiles without any
        # cylindrical tier, such as cones, spheres and tori.
        origin = np.asarray(axis[1], float)
        axis = _unit(axis[0])
    else:
        if not tiers:
            return None
        largest = max(tiers, key=lambda t: float(t["radius"]))
        axis = _unit(largest["axis"])
        origin = np.asarray(largest["point"], float)
    e1, e2 = perp_basis(axis)
    pts = T.reshape(-1, 3)
    diag = float(np.linalg.norm(pts.max(axis=0) - pts.min(axis=0)))
    if diag <= 0:
        return None

    ids = np.asarray(comp_fids, dtype=np.int64)
    excluded = set()
    coaxial = []
    for hole in holes:
        if is_coaxial(hole, axis, origin):
            # Central bores are part of the meridional profile.
            coaxial.append(hole)
        else:
            excluded.update(int(i) for i in hole["face_ids"])
    keep = np.array([int(i) not in excluded for i in ids], dtype=bool)
    source = T[keep]
    if len(source) < 4:
        return None

    rel = source - origin
    axial = rel @ axis
    radial = np.linalg.norm(rel - axial[:, :, None] * axis, axis=2)
    vertex_rz = np.stack([radial, axial], axis=-1)

    tol = max(1e-5, diag * 1e-7)

    # Prefer a profile supported by another meridional section.
    def same(a, b):
        if len(a) != len(b):
            return False
        limit = max(0.01, diag * 0.0002)
        return all(
            x[0] == y[0] and all(np.linalg.norm(p - q) <= limit
                                 for p, q in zip(x[1:], y[1:]))
            for x, y in zip(a, b)
        )

    profiles = []
    failed = 0
    early_abort = False
    # Irrational-looking offsets avoid aligning the section with mesh vertices.
    for k in range(16):
        angle = 0.137 + k * 2.0 * np.pi / 16.0
        u = np.cos(angle) * e1 + np.sin(angle) * e2
        segs, tri = _section(source, origin, axis, u)
        ordered = _ordered(segs, tri, tol, allow_closed=True)
        if ordered is None:
            continue
        if extended:
            profile = _fit_analytic(ordered[0], ordered[1], vertex_rz,
                                    list(tiers) + coaxial, diag,
                                    preserve_caps=preserve_caps, extended=True)
        else:
            profile = _fit_analytic(ordered[0], ordered[1], vertex_rz,
                                    list(tiers) + coaxial, diag,
                                    preserve_caps=preserve_caps)
        if not profile:
            if extended:
                failed += 1
                if failed >= 3 and not profiles:
                    early_abort = True
                    break
            continue
        profiles.append((profile, u))
        if len(profiles) >= 3:
            break

    chosen = None
    if not early_abort and len(profiles) >= 2:
        for profile, u in profiles:
            if sum(same(profile, other) for other, _ in profiles) >= 2:
                chosen = (profile, u)
                break

    fb_excluded = set(excluded)
    if chosen is None and not early_abort:
        for feat in (extra_excluded or []):
            if "face_ids" in feat and not is_coaxial(feat, axis, origin):
                fb_excluded.update(int(i) for i in feat["face_ids"])
    if chosen is None and not early_abort and fb_excluded:
        # Failure-only fallback (only when non-coaxial cuts are present):
        # exclude non-coaxial secondary cuts (e.g. tapered bores or partial-arc
        # transverse holes), extract the outer meridional envelope when
        # internal bores inject fragments at r = 0, and scan all 16 sections to
        # find the majority consensus profile.
        if len(fb_excluded) > len(excluded):
            fb_keep = np.array([int(i) not in fb_excluded for i in ids],
                               dtype=bool)
            fb_source = T[fb_keep]
            if len(fb_source) >= 4:
                fb_rel = fb_source - origin
                fb_axial = fb_rel @ axis
                fb_radial = np.linalg.norm(
                    fb_rel - fb_axial[:, :, None] * axis, axis=2)
                fb_vrz = np.stack([fb_radial, fb_axial], axis=-1)
            else:
                fb_source, fb_vrz = source, vertex_rz
        else:
            fb_source, fb_vrz = source, vertex_rz

        fb_profiles = []
        for k in range(16):
            angle = 0.137 + k * 2.0 * np.pi / 16.0
            u = np.cos(angle) * e1 + np.sin(angle) * e2
            segs, tri = _section(fb_source, origin, axis, u)
            ordered = _ordered(segs, tri, tol, allow_closed=True)
            if ordered is None:
                ordered = _ordered_outer_component(
                    segs, tri, tol, allow_closed=True)
            if ordered is None:
                continue
            if extended:
                profile = _fit_analytic(
                    ordered[0], ordered[1], fb_vrz,
                    list(tiers) + coaxial, diag,
                    preserve_caps=preserve_caps, extended=True)
            else:
                profile = _fit_analytic(
                    ordered[0], ordered[1], fb_vrz,
                    list(tiers) + coaxial, diag,
                    preserve_caps=preserve_caps)
            if profile:
                fb_profiles.append((profile, u))

        best_count = 1
        for profile, u in fb_profiles:
            cnt = sum(same(profile, other) for other, _ in fb_profiles)
            if cnt > best_count:
                best_count = cnt
                chosen = (profile, u)

    if chosen is None:
        return None
    profile, u = chosen

    def revolve_profile(profile):
        def world(q):
            return cq.Vector(*(origin + float(q[0]) * u + float(q[1]) * axis))

        edges = []
        for seg in profile:
            if seg[0] == "line":
                edges.append(cq.Edge.makeLine(world(seg[1]), world(seg[2])))
            else:
                edges.append(cq.Edge.makeThreePointArc(
                    world(seg[1]), world(seg[2]), world(seg[3])))
        if np.linalg.norm(np.asarray(profile[-1][-1]) - np.asarray(profile[0][1])) > 1e-7:
            edges.append(cq.Edge.makeLine(world(profile[-1][-1]), world(profile[0][1])))
        wire = cq.Wire.assembleEdges(edges)
        if not wire.IsClosed():
            return None
        solid = cq.Solid.revolve(wire, [], 360.0, cq.Vector(*origin),
                                 cq.Vector(*(origin + axis)))
        if solid.Volume() < 0:
            solid = cq.Solid(solid.wrapped.Reversed())
        if not solid.isValid() or len(solid.Solids()) != 1:
            return None
        # OCCT can label a flat cap revolved about an oblique axis as a generic
        # surface of revolution. Build the same profile about Z, where OCCT
        # recognizes elementary surfaces, and rigidly move it into place.
        if any(f.geomType() == "REVOLUTION" for f in solid.Faces()):
            def local(q):
                return cq.Vector(float(q[0]), 0.0, float(q[1]))

            local_edges = []
            for seg in profile:
                if seg[0] == "line":
                    local_edges.append(cq.Edge.makeLine(local(seg[1]), local(seg[2])))
                else:
                    local_edges.append(cq.Edge.makeThreePointArc(
                        local(seg[1]), local(seg[2]), local(seg[3])))
            if np.linalg.norm(np.asarray(profile[-1][-1]) - np.asarray(profile[0][1])) > 1e-7:
                local_edges.append(cq.Edge.makeLine(
                    local(profile[-1][-1]), local(profile[0][1])))
            from OCP.gp import gp_Trsf
            from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform

            v = np.cross(axis, u)
            M = np.column_stack([u, v, axis])
            tr = gp_Trsf()
            tr.SetValues(
                float(M[0, 0]), float(M[0, 1]), float(M[0, 2]), float(origin[0]),
                float(M[1, 0]), float(M[1, 1]), float(M[1, 2]), float(origin[1]),
                float(M[2, 0]), float(M[2, 1]), float(M[2, 2]), float(origin[2]))
            canonical = cq.Solid.revolve(
                cq.Wire.assembleEdges(local_edges), [], 360.0,
                cq.Vector(0, 0, 0), cq.Vector(0, 0, 1))
            if canonical.Volume() < 0:
                canonical = cq.Solid(canonical.wrapped.Reversed())
            moved = cq.Solid(BRepBuilderAPI_Transform(canonical.wrapped, tr, True).Shape())
            if moved.isValid() and len(moved.Solids()) == 1 and moved.Volume() > 0:
                solid = moved
        return solid

    solid = None
    try:
        cand_rims = _find_convex_rims(profile, diag)
        if cand_rims:
            b1 = _unit(e1)
            b2 = _unit(np.cross(axis, b1))
            var_rims = []
            for rim in cand_rims:
                sectors = _sample_rim_sectors(T, origin, axis, b1, b2, rim)
                if sectors:
                    var_rims.append((rim, sectors))
            if var_rims:
                solid = _apply_variable_rims(
                    profile, var_rims, revolve_profile, origin, axis, b1, b2
                )
    except Exception:
        solid = None
    variable_rims_applied = solid is not None
    if solid is None:
        solid = revolve_profile(profile)
    if solid is None:
        return None
    if extended and any(f.geomType() == "REVOLUTION" for f in solid.Faces()):
        solid = _spherical_segment(solid)
    if any(f.geomType() == "REVOLUTION" for f in solid.Faces()):
        try:
            corrected = _reconcile_spherical_profile(profile, diag)
            if corrected is not None:
                candidate = revolve_profile(corrected)
                if candidate is not None:
                    before = Counter(f.geomType() for f in solid.Faces())
                    after = Counter(f.geomType() for f in candidate.Faces())
                    volume = float(solid.Volume())
                    area = float(solid.Area())
                    if (after["REVOLUTION"] < before["REVOLUTION"]
                            and after["SPHERE"] > before["SPHERE"]
                            and abs(candidate.Volume() - volume)
                            <= max(1e-6, abs(volume) * 1e-4)
                            and abs(candidate.Area() - area)
                            <= max(1e-5, abs(area) * 1e-4)):
                        import fidelity
                        from reconstruct import check_manifold

                        fidelity._solid_body(candidate.copy())
                        if check_manifold(candidate) == 0:
                            candidate._reconciled_spheres = True
                            solid = candidate
        except Exception:
            pass
    if _record_profile.get():
        solid._profile_info = {
            "profile": profile,
            "revolve": revolve_profile,
            "variable_rims": bool(variable_rims_applied),
        }
    return solid


def _line_intersection_2d(a1, a2, b1, b2):
    """Intersection of the infinite lines through (a1, a2) and (b1, b2)."""
    d1 = np.asarray(a2, float) - np.asarray(a1, float)
    d2 = np.asarray(b2, float) - np.asarray(b1, float)
    n1 = float(np.linalg.norm(d1))
    n2 = float(np.linalg.norm(d2))
    if n1 < 1e-12 or n2 < 1e-12:
        return None
    den = _cross(d1, d2)
    if abs(den) < 1e-6 * n1 * n2:
        return None
    t = _cross(np.asarray(b1, float) - np.asarray(a1, float), d2) / den
    return np.asarray(a1, float) + t * d1


def _arc_span_deg(seg):
    p1 = np.asarray(seg[1], float)
    pm = np.asarray(seg[2], float)
    p2 = np.asarray(seg[3], float)
    fit, _ = _circle(np.array([p1, pm, p2]))
    if fit is None:
        return None, None
    c = np.asarray(fit["center"], float)
    r = float(fit["radius"])
    a1 = np.arctan2(p1[1] - c[1], p1[0] - c[0])
    am = np.arctan2(pm[1] - c[1], pm[0] - c[0])
    a2 = np.arctan2(p2[1] - c[1], p2[0] - c[0])
    d12 = (a2 - a1) % (2.0 * np.pi)
    d1m = (am - a1) % (2.0 * np.pi)
    sweep = d12 if d1m <= d12 else d12 - 2.0 * np.pi
    return abs(float(np.degrees(sweep))), r


def _line_circle_intersections_2d(a1, a2, center, radius):
    """Intersections of the infinite line through (a1, a2) with a 2D circle."""
    p = np.asarray(a1, float)
    d = np.asarray(a2, float) - p
    dn = float(np.linalg.norm(d))
    if dn < 1e-12:
        return []
    u = d / dn
    f = p - np.asarray(center, float)
    b = float(np.dot(f, u))
    c = float(np.dot(f, f)) - float(radius) ** 2
    disc = b * b - c
    if disc < -1e-6 * max(1.0, radius * radius):
        return []
    sd = float(np.sqrt(max(0.0, disc)))
    return [p + (-b - sd) * u, p + (-b + sd) * u]


def _arc_midpoint_on_circle(p1, p2, old_mid, center, radius):
    """Midpoint of the arc from p1 to p2 on (center, radius) closest to old_mid."""
    c = np.asarray(center, float)
    a1 = float(np.arctan2(p1[1] - c[1], p1[0] - c[0]))
    a2 = float(np.arctan2(p2[1] - c[1], p2[0] - c[0]))
    am = float(np.arctan2(old_mid[1] - c[1], old_mid[0] - c[0]))
    d12 = (a2 - a1) % (2.0 * np.pi)
    d1m = (am - a1) % (2.0 * np.pi)
    sweep = d12 if d1m <= d12 else d12 - 2.0 * np.pi
    mid_a = a1 + 0.5 * sweep
    return c + float(radius) * np.array([np.cos(mid_a), np.sin(mid_a)])


def _parallel_shoulder_corner(prev, seg, nxt, span, radius):
    """For a ~90 deg fillet arc between two parallel lines, return
    ('prev', hit) or ('next', hit) when the arc is tangent to one line and
    perpendicular to the other, else None."""
    if span < 75.0 or span > 105.0:
        return None
    d1 = np.asarray(prev[2], float) - np.asarray(prev[1], float)
    d2 = np.asarray(nxt[2], float) - np.asarray(nxt[1], float)
    n1, n2 = float(np.linalg.norm(d1)), float(np.linalg.norm(d2))
    if n1 < 1e-12 or n2 < 1e-12:
        return None
    u1, u2 = d1 / n1, d2 / n2
    if abs(_cross(u1, u2)) > 1e-3:
        return None
    start = np.asarray(seg[1], float)
    mid = np.asarray(seg[2], float)
    end = np.asarray(seg[3], float)
    fit, _ = _circle(np.array([start, mid, end]))
    if fit is None:
        return None
    c = np.asarray(fit["center"], float)
    vs = (start - c) / max(float(np.linalg.norm(start - c)), 1e-12)
    ve = (end - c) / max(float(np.linalg.norm(end - c)), 1e-12)
    # Radius perp to line => arc tangent to line.
    if abs(float(np.dot(vs, u1))) < 0.15 and abs(float(np.dot(ve, u2))) > 0.85:
        hit = start + float(np.dot(end - start, u1)) * u1
        side = "prev"
    elif abs(float(np.dot(vs, u1))) > 0.85 and abs(float(np.dot(ve, u2))) < 0.15:
        hit = end + float(np.dot(start - end, u2)) * u2
        side = "next"
    else:
        return None
    if hit[0] < -1e-6:
        return None
    limit = max(4.0 * radius, 1e-3)
    if (np.linalg.norm(hit - start) > limit
            or np.linalg.norm(hit - end) > limit
            or np.linalg.norm(hit - mid) > limit):
        return None
    chord = end - start
    side_mid = _cross(chord, mid - start)
    side_hit = _cross(chord, hit - start)
    if side_mid * side_hit < 0 and abs(side_hit) > 1e-8:
        return None
    return side, np.asarray(hit, float)


def sharpen_profile_fillets(profile, aggressive=False):
    """Replace simple circular fillet arcs by the sharp intersection of
    their two adjacent non-parallel line segments.

    When aggressive=True (High level), also sharpens:
    - ~90 deg tangent shoulder fillet arcs between two parallel line segments
      (replacing the arc with a sharp 90 deg step); and
    - line-to-arc fillet arcs blending a straight segment into a larger arc.

    Chamfers (straight lines), domes, caps and large profile arcs whose
    neighbours do not meet at a reasonable corner are left unchanged.
    Returns (profile, number_of_arcs_replaced).
    """
    n = len(profile)
    if n < 3:
        return profile, 0
    closed = np.linalg.norm(
        np.asarray(profile[-1][-1], float) - np.asarray(profile[0][1], float)
    ) <= 1e-4
    corners = {}
    shoulders = {}
    arc_updates = {}
    for i, seg in enumerate(profile):
        if seg[0] != "arc":
            continue
        if not closed and (i == 0 or i == n - 1):
            continue
        prev_i = (i - 1) % n
        next_i = (i + 1) % n
        prev = profile[prev_i]
        nxt = profile[next_i]
        span, radius = _arc_span_deg(seg)
        if span is None or radius is None or radius <= 1e-6:
            continue
        # Edge fillets are short corner blends, not large profile arcs.
        if span < 15.0 or span > 135.0:
            continue
        start = np.asarray(seg[1], float)
        end = np.asarray(seg[3], float)
        mid = np.asarray(seg[2], float)
        limit = max(4.0 * radius, 1e-3)
        chord = end - start
        side_mid = _cross(chord, mid - start)

        if prev[0] == "line" and nxt[0] == "line":
            hit = _line_intersection_2d(prev[1], prev[2], nxt[1], nxt[2])
            if hit is not None:
                if hit[0] < -1e-6:
                    continue
                if (np.linalg.norm(hit - start) > limit
                        or np.linalg.norm(hit - end) > limit
                        or np.linalg.norm(hit - mid) > limit):
                    continue
                # The sharp corner must stay on the same side of the chord as the arc,
                # otherwise the replacement would invert the blend.
                side_hit = _cross(chord, hit - start)
                if side_mid * side_hit < 0 and abs(side_hit) > 1e-8:
                    continue
                corners[i] = np.asarray(hit, float)
            elif aggressive:
                sh = _parallel_shoulder_corner(prev, seg, nxt, span, radius)
                if sh is not None:
                    shoulders[i] = sh
        elif aggressive and ((prev[0] == "line" and nxt[0] == "arc")
                             or (prev[0] == "arc" and nxt[0] == "line")):
            line_seg = prev if prev[0] == "line" else nxt
            arc_seg = nxt if prev[0] == "line" else prev
            arc_idx = next_i if prev[0] == "line" else prev_i
            if arc_idx in corners or arc_idx in shoulders or arc_idx in arc_updates:
                continue
            fit_nbr, _ = _circle(np.array([
                np.asarray(arc_seg[1], float),
                np.asarray(arc_seg[2], float),
                np.asarray(arc_seg[3], float),
            ]))
            if fit_nbr is None:
                continue
            c_nbr = np.asarray(fit_nbr["center"], float)
            r_nbr = float(fit_nbr["radius"])
            # Only remove a smaller blend fillet into a larger curved feature.
            if r_nbr <= 1.25 * radius:
                continue
            hits = _line_circle_intersections_2d(line_seg[1], line_seg[2], c_nbr, r_nbr)
            best = None
            best_d = float("inf")
            for h in hits:
                if h[0] < -1e-6:
                    continue
                if (np.linalg.norm(h - start) > limit
                        or np.linalg.norm(h - end) > limit
                        or np.linalg.norm(h - mid) > limit):
                    continue
                side_hit = _cross(chord, h - start)
                if side_mid * side_hit < 0 and abs(side_hit) > 1e-8:
                    continue
                dm = float(np.linalg.norm(h - mid))
                if dm < best_d:
                    best_d = dm
                    best = np.asarray(h, float)
            if best is not None:
                corners[i] = best
                arc_updates[arc_idx] = (c_nbr, r_nbr)

    n_replaced = len(corners) + len(shoulders)
    if not n_replaced:
        return profile, 0

    rebuilt = []
    for i, seg in enumerate(profile):
        if i in corners:
            continue
        if i in shoulders:
            side, hit = shoulders[i]
            if side == "prev":
                rebuilt.append(("line", hit.copy(), np.asarray(seg[3], float).copy()))
            else:
                rebuilt.append(("line", np.asarray(seg[1], float).copy(), hit.copy()))
            continue
        pts = [np.asarray(q, float).copy() for q in seg[1:]]
        prev_i = (i - 1) % n
        next_i = (i + 1) % n
        if prev_i in corners:
            pts[0] = corners[prev_i].copy()
        elif prev_i in shoulders and shoulders[prev_i][0] == "next":
            pts[0] = shoulders[prev_i][1].copy()
        if next_i in corners:
            pts[-1] = corners[next_i].copy()
        elif next_i in shoulders and shoulders[next_i][0] == "prev":
            pts[-1] = shoulders[next_i][1].copy()
        if seg[0] == "arc" and i in arc_updates:
            c_nbr, r_nbr = arc_updates[i]
            pts[1] = _arc_midpoint_on_circle(pts[0], pts[2], pts[1], c_nbr, r_nbr)
        if seg[0] == "line" and np.linalg.norm(pts[0] - pts[1]) < 1e-9:
            continue
        rebuilt.append((seg[0], *pts))
    if len(rebuilt) < 3:
        return profile, 0
    return rebuilt, n_replaced


def sharpen_revolved_solid_from_info(info, aggressive=False):
    """Sharpen a stored revolved profile. -> (solid or None, n_replaced)."""
    if not info or info.get("variable_rims"):
        return None, 0
    profile = info.get("profile")
    revolve = info.get("revolve")
    if not profile or revolve is None:
        return None, 0
    sharp, n = sharpen_profile_fillets(profile, aggressive=aggressive)
    if n <= 0:
        return None, 0
    try:
        rebuilt = revolve(sharp)
    except Exception:
        return None, 0
    if rebuilt is None or not rebuilt.isValid() or len(rebuilt.Solids()) != 1:
        return None, 0
    return rebuilt, n


def sharpen_revolved_solid(solid):
    """Rebuild a revolved base with simple profile fillet arcs sharpened.

    Returns (solid, n_replaced).  If the profile is unavailable, variable
    rim blends were applied, or no arc qualifies, the original solid is
    returned with n_replaced = 0.
    """
    info = getattr(solid, "_profile_info", None)
    if not info or info.get("variable_rims"):
        return solid, 0
    profile = info.get("profile")
    revolve = info.get("revolve")
    if not profile or revolve is None:
        return solid, 0
    sharp, n = sharpen_profile_fillets(profile)
    if n <= 0:
        return solid, 0
    try:
        rebuilt = revolve(sharp)
    except Exception:
        return solid, 0
    if rebuilt is None or not rebuilt.isValid() or len(rebuilt.Solids()) != 1:
        return solid, 0
    try:
        rebuilt._profile_info = info
    except Exception:
        pass
    return rebuilt, n


def compare(T, shape):
    """In-memory equivalent of the per-body fidelity measurements."""
    import fidelity

    source = fidelity._body(*fidelity._mesh(T))
    solids = shape.Solids()
    if len(solids) != 1:
        return None
    solid = solids[0]
    out = fidelity._solid_body(solid.copy())
    di = fidelity._distances(fidelity._sample(source), out)
    do = fidelity._distances(fidelity._sample(out), source)
    dev = float(max(di.max(), do.max()))
    volume = float(source["volume"])
    error = abs(float(out["volume"]) - volume) / volume if volume > 0 else np.inf
    limit = max(fidelity.MIN_DEVIATION_ABS,
                fidelity.MAX_DEVIATION_REL * source["diag"])
    passed = bool(
        np.isfinite(error) and error <= fidelity.MAX_VOLUME_ERROR
        and source["euler"] == out["euler"]
        and source["closed"] == out["closed"] and out["closed"]
        and np.isfinite(dev) and dev <= limit
    )
    return {"passed": passed, "deviation": dev, "volume_error": error}
