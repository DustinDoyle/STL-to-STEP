"""Recover precise revolution axes and cylinder patches on rotated meshes."""
import numpy as np

import hinge


def _unit(v):
    v = np.asarray(v, dtype=float)
    n = float(np.linalg.norm(v))
    return v / n if n > 0 else v


def is_axis_aligned(axis):
    return bool(np.max(np.abs(_unit(axis))) > 1.0 - 1e-10)


def fit_cylinder_axis(points, axis, point=None, radius=None):
    """Refine a cylinder to its source vertices; return axis, point, radius, rms."""
    from scipy.optimize import least_squares

    P = np.unique(np.asarray(points, float).reshape(-1, 3), axis=0)
    if len(P) < 6:
        return None
    if len(P) > 1500:
        P = P[np.linspace(0, len(P) - 1, 1500).astype(int)]
    a = _unit(axis)
    mu = P.mean(axis=0)
    e1, e2 = hinge.perp_basis(a)
    Q = P - mu
    if point is None or radius is None:
        cu, cv, radius, _ = hinge.circle_fit(np.column_stack([Q @ e1, Q @ e2]))
    else:
        cu = float((np.asarray(point, float) - mu) @ e1)
        cv = float((np.asarray(point, float) - mu) @ e2)
    if not np.all(np.isfinite([cu, cv, radius])) or radius <= 0:
        return None

    def unpack(x):
        ax = _unit(a + x[0] * e1 + x[1] * e2)
        return ax, x[2] * e1 + x[3] * e2, float(x[4])

    def residual(x):
        ax, c, r = unpack(x)
        d = Q - c
        d = d - (d @ ax)[:, None] * ax
        return np.linalg.norm(d, axis=1) - r

    result = least_squares(residual, [0.0, 0.0, cu, cv, float(radius)],
                           xtol=1e-12, ftol=1e-12, gtol=1e-12, max_nfev=40)
    ax, c, r = unpack(result.x)
    rms = float(np.sqrt(np.mean(result.fun ** 2)))
    if not np.all(np.isfinite(result.x)) or r <= 0:
        return None
    return ax, mu + c, r, rms


def _refine_direction(a, hinges):
    """Average nearby tessellation hinges to remove histogram quantization."""
    a = _unit(a)
    if not len(hinges):
        return a
    for degrees in (2.0, 1.0, 0.5, 0.25):
        dots = hinges @ a
        mask = np.abs(dots) >= np.cos(np.radians(degrees))
        if np.count_nonzero(mask) < 3:
            break
        H = hinges[mask]
        _, vec = np.linalg.eigh(H.T @ H)
        refined = vec[:, -1]
        a = -refined if np.dot(refined, a) < 0 else refined
    return _unit(a)


def _classify(pt, T, N, local):
    ids = [local[int(i)] for i in pt["face_ids"] if int(i) in local]
    if not ids:
        return None
    a = _unit(pt["axis"])
    d = T[ids].mean(axis=1) - np.asarray(pt["point"], float)
    radial = d - (d @ a)[:, None] * a
    length = np.linalg.norm(radial, axis=1)
    good = length > 1e-9
    if not np.any(good):
        return None
    score = float(np.mean(np.einsum(
        "ij,ij->i", N[ids][good], radial[good] / length[good, None])))
    return "hole" if score < 0 else "boss"


def recover_rotated_patches(pt_list, T, N, comp_fids, tori=None):
    """Yield refined (tiers, patches) candidates for a rotated revolved mesh.

    The returned patches use the source mesh's global face identifiers.
    """
    import assemble

    T = np.asarray(T, float)
    N = np.asarray(N, float)
    ids = np.asarray(comp_fids, dtype=np.int64)
    if len(T) < 12:
        return
    local = {int(f): i for i, f in enumerate(ids)}
    pts = T.reshape(-1, 3)
    diag = float(np.linalg.norm(np.ptp(pts, axis=0)))
    if diag <= 0:
        return
    _, first, inv = np.unique(pts, axis=0,
                              return_index=True, return_inverse=True)
    vertices = pts[first]
    # hinge.adjacency requires sorted vertex identifiers.
    vids = list(np.sort(inv.reshape(-1, 3), axis=1))
    E = hinge.adjacency(vids)
    cross = np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0])
    area2 = np.linalg.norm(cross, axis=1)
    geometric = np.divide(cross, area2[:, None], out=np.zeros_like(cross),
                          where=area2[:, None] > 0)
    UH = (hinge.hinge_dirs(geometric, E, 0.05)[0]
          if len(E) else np.zeros((0, 3)))

    hinge_candidates = []
    if len(UH):
        U, counts, _ = hinge.dir_hist(UH, dec=2)
        keep = counts >= 6
        if np.any(keep):
            U, counts, _ = hinge.merge_by_angle(U[keep], counts[keep], 1.5)
            hinge_candidates = [_refine_direction(u, UH) for u in U[:12]]

    candidates = []

    def add(a):
        a = _unit(a)
        if np.linalg.norm(a) == 0:
            return
        if not any(abs(float(np.dot(a, b))) > 1.0 - 1e-8 for b in candidates):
            candidates.append(a)

    cylinders = [p for p in pt_list if "axis" in p and p.get("type") != "plane"]
    for p in sorted(cylinders, key=lambda q: (
            _classify(q, T, N, local) != "boss", -float(q.get("radius", 0)))):
        selected = [local[int(i)] for i in p.get("face_ids", []) if int(i) in local]
        if len(selected) < 6:
            continue
        try:
            fit = fit_cylinder_axis(T[selected], p["axis"], p["point"], p["radius"])
        except (ValueError, np.linalg.LinAlgError):
            fit = None
        if fit is not None and fit[3] <= max(1e-3, diag * 2e-5, fit[2] * 1e-4):
            add(fit[0])
        else:
            add(p["axis"])
        if len(candidates) >= 3:
            break

    for tor in tori or []:
        add(tor["axis"])

    # Large planar end caps are perpendicular to the revolution axis.
    areas = area2
    remaining = np.ones(len(T), dtype=bool)
    for _ in range(4):
        if not np.any(remaining):
            break
        # Group by rounded normal to find the largest planar direction.
        keys = np.round(geometric[remaining], 2)
        unique, inverse = np.unique(keys, axis=0, return_inverse=True)
        weights = np.bincount(inverse.reshape(-1), weights=areas[remaining])
        k = int(np.argmax(weights))
        available = np.flatnonzero(remaining)
        seed = geometric[available[np.flatnonzero(inverse.reshape(-1) == k)[0]]]
        mask = remaining & (np.abs(geometric @ seed) > 0.999)
        if not np.any(mask):
            break
        remaining[mask] = False
        if float(areas[mask].sum()) < 0.01 * float(areas.sum()):
            break
        M = (geometric[mask] * areas[mask, None]).T @ geometric[mask]
        _, vec = np.linalg.eigh(M)
        add(vec[:, -1])

    for a in hinge_candidates[:3]:
        add(a)

    min_faces = 20 if len(T) < 20000 else 40
    cache = {}

    def detect(a):
        key = tuple(np.round(a, 10))
        if key in cache:
            return cache[key]
        band = np.abs(geometric @ a) < 0.002
        edges = E[band[E[:, 0]] & band[E[:, 1]]] if len(E) else E
        lab = hinge.components(len(T), edges)
        found = hinge.fit_patches(a, lab, vids, vertices, min_faces, 1e-4,
                                  min_axial_frac=0.5)
        out = []
        for q in found:
            if not (q.get("full_circle") or q["angle_span_deg"] >= assemble.BOSS_MIN_SPAN_DEG):
                continue
            q = dict(q)
            q["face_ids"] = [int(ids[i]) for i in q["face_ids"]]
            kind = _classify(q, T, N, local)
            if kind in ("boss", "hole"):
                q["_kind"] = kind
                out.append(q)
        cache[key] = out
        return out

    tried = []
    emitted = 0
    for a in candidates[:8]:
        if any(abs(float(np.dot(a, b))) > 1.0 - 1e-7 for b in tried):
            continue
        tried.append(a)
        found = detect(a)
        bosses = [q for q in found if q["_kind"] == "boss"]
        if not bosses:
            continue

        # Refine again from the largest recovered outer cylinder.
        largest = max(bosses, key=lambda q: (q["n_faces"] * q["radius"]))
        selected = [local[i] for i in largest["face_ids"]]
        fit = fit_cylinder_axis(T[selected], a, largest["point"], largest["radius"])
        if fit is not None and fit[3] <= max(1e-3, diag * 2e-5):
            refined = fit[0]
            if abs(float(np.dot(refined, a))) < 1.0 - 1e-14:
                alternative = detect(refined)
                if sum(q["_kind"] == "boss" for q in alternative) >= len(bosses):
                    a, found = refined, alternative
                    bosses = [q for q in found if q["_kind"] == "boss"]

        families = assemble.coaxial_families(bosses)
        # Prefer the family with the most tiers, then the largest radius.
        families.sort(key=lambda f: (len(f), max(float(q["radius"]) for q in f)),
                      reverse=True)
        for tiers in families[:2]:
            axis = _unit(tiers[0]["axis"])
            holes = [q for q in found if q["_kind"] == "hole"]

            # Recover cross holes whose axes differ from the revolution axis.
            used = {i for q in tiers + holes for i in q["face_ids"]}
            extra_axes = [_unit(p["axis"]) for p in cylinders
                          if _classify(p, T, N, local) == "hole"]
            extra_axes.extend(hinge_candidates)
            seen = [axis]
            for b in extra_axes:
                if any(abs(float(np.dot(b, c))) > np.cos(np.radians(1.0))
                       for c in seen):
                    continue
                seen.append(b)
                if len(seen) > 9:
                    break
                # Only probe directions with enough uncovered cylindrical faces.
                uncovered = np.array([int(i) not in used for i in ids], dtype=bool)
                if np.count_nonzero(uncovered & (np.abs(geometric @ b) < 0.002)) < min_faces:
                    continue
                for q in detect(b):
                    if q["_kind"] != "hole":
                        continue
                    overlap = sum(int(i) in used for i in q["face_ids"])
                    if overlap > 0.5 * len(q["face_ids"]):
                        continue
                    selected = [local[i] for i in q["face_ids"]]
                    fit = fit_cylinder_axis(T[selected], q["axis"], q["point"], q["radius"])
                    if fit is not None and fit[3] <= max(1e-3, diag * 2e-5):
                        qset = set(q["face_ids"])
                        q = next((r for r in detect(fit[0])
                                  if r["_kind"] == "hole"
                                  and len(qset.intersection(r["face_ids"])) >= 0.5 * len(qset)),
                                 q)
                    holes.append(q)
                    used.update(q["face_ids"])

            def clean(q):
                return {k: v for k, v in q.items() if k != "_kind"}

            clean_tiers = [clean(q) for q in tiers]
            yield clean_tiers, clean_tiers + [clean(q) for q in holes]
            emitted += 1
            if emitted >= 4:
                return


def _refine_cap_center(T, axis, origin):
    """Center a candidate axis on the circular rim of a planar end cap."""
    T = np.asarray(T, float)
    pts = T.reshape(-1, 3)
    diag = float(np.linalg.norm(np.ptp(pts, axis=0)))
    tol = max(1e-4, diag * 2e-5)
    cross = np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0])
    area = np.linalg.norm(cross, axis=1)
    mask = (area > 0) & (np.abs(cross @ axis) > area * (1.0 - 1e-6))
    if not np.any(mask):
        return origin
    levels = (T[mask].mean(axis=1) - origin) @ axis
    weights = area[mask]
    # Group coplanar caps by rounding, then collect the largest group.
    keys = np.round(levels / tol).astype(np.int64)
    unique, inverse = np.unique(keys, return_inverse=True)
    sums = np.bincount(inverse.reshape(-1), weights=weights)
    level = float(np.median(levels[inverse.reshape(-1) == int(np.argmax(sums))]))
    cap = T[mask][np.abs(levels - level) <= tol]
    V = np.unique(cap.reshape(-1, 3), axis=0)
    if len(V) < 8:
        return origin
    e1, e2 = hinge.perp_basis(axis)
    P = np.column_stack([(V - origin) @ e1, (V - origin) @ e2])
    radii = np.linalg.norm(P, axis=1)
    outer = P[np.abs(radii - radii.max()) <= max(tol * 10, diag * 0.001)]
    if len(outer) < 8:
        return origin
    A = np.column_stack([2.0 * outer, np.ones(len(outer))])
    sol, _, rank, _ = np.linalg.lstsq(A, np.sum(outer * outer, axis=1), rcond=None)
    if rank < 3:
        return origin
    c = sol[:2]
    r2 = float(sol[2] + np.dot(c, c))
    if r2 <= 0:
        return origin
    residual = np.max(np.abs(np.linalg.norm(outer - c, axis=1) - np.sqrt(r2)))
    if residual > tol or np.linalg.norm(c) > max(0.01, diag * 0.005):
        return origin
    return origin + c[0] * e1 + c[1] * e2


def revolution_axes(T):
    """Candidate (direction, point) revolution axes independent of cylinders.

    A closed solid of revolution has its center of mass on the axis, and the
    axis is one of its principal axes of inertia.
    """
    import trimesh

    T = np.asarray(T, float)
    if len(T) < 12:
        return []
    pts = T.reshape(-1, 3)
    lo, hi = pts.min(axis=0), pts.max(axis=0)
    diag = float(np.linalg.norm(hi - lo))
    if diag <= 0:
        return []
    center = (lo + hi) / 2.0
    Q = (T - center) / diag
    out = []

    def add(direction, point):
        a = _unit(direction)
        point = np.asarray(point, float)
        if not np.all(np.isfinite(a)) or not np.all(np.isfinite(point)):
            return
        if np.linalg.norm(a) == 0:
            return
        k = int(np.argmax(np.abs(a)))
        if abs(a[k]) > 1.0 - 1e-10:
            a = np.eye(3)[k]
        elif a[k] < 0:
            a = -a
        # Use the point on the axis closest to the bounding-box center.
        point = _refine_cap_center(T, a, point)
        point = point + float(np.dot(center - point, a)) * a
        for b, q in out:
            if (abs(float(np.dot(a, b))) > 1.0 - 1e-10
                    and np.linalg.norm(point - q) <= max(1e-4, diag * 1e-5)):
                return
        out.append((a, point))

    try:
        vertices, inverse = np.unique(Q.reshape(-1, 3), axis=0, return_inverse=True)
        mesh = trimesh.Trimesh(vertices=vertices, faces=inverse.reshape(-1, 3),
                               process=False)
        volume = float(mesh.volume)
        if abs(volume) > 1e-12:
            origin = np.asarray(mesh.center_mass, float)
            inertia = np.asarray(mesh.moment_inertia, float) * np.sign(volume)
            ev, vec = np.linalg.eigh(inertia)
            scale = max(float(np.max(np.abs(ev))), 1e-30)
            if np.all(np.isfinite(ev)) and np.all(np.isfinite(origin)):
                world = center + origin * diag
                # Tessellation can shift the center of mass slightly. Fit
                # the source vertices when the whole mesh lies on a sphere.
                A = np.column_stack([2.0 * vertices, np.ones(len(vertices))])
                sol, _, rank, _ = np.linalg.lstsq(
                    A, np.sum(vertices * vertices, axis=1), rcond=None)
                spherical = False
                if rank == 4:
                    c = sol[:3]
                    r2 = float(sol[3] + np.dot(c, c))
                    if r2 > 0:
                        residual = np.abs(np.linalg.norm(vertices - c, axis=1)
                                          - np.sqrt(r2))
                        if float(residual.max()) <= max(2e-5, 1e-4 / diag):
                            world = center + c * diag
                            spherical = True
                if spherical or (ev[-1] - ev[0]) / scale < 1e-5:
                    # Spheres and other isotropic bodies: prefer world axes.
                    for k in (2, 0, 1):
                        add(np.eye(3)[k], world)
                order = sorted(range(3), key=lambda k: abs(
                    ev[(k + 1) % 3] - ev[(k + 2) % 3]))
                for k in order:
                    add(vec[:, k], world)
    except (ValueError, ZeroDivisionError, np.linalg.LinAlgError):
        pass

    # Every normal of a surface of revolution intersects its axis. Solve
    # this linear condition in Plucker coordinates as an additional estimate.
    cross = np.cross(Q[:, 1] - Q[:, 0], Q[:, 2] - Q[:, 0])
    area = np.linalg.norm(cross, axis=1)
    good = area > 1e-14
    if np.count_nonzero(good) >= 12:
        N = cross[good] / area[good, None]
        C = Q[good].mean(axis=1)
        A = np.column_stack([np.cross(C, N), N])
        w = area[good]
        _, vec = np.linalg.eigh((A * w[:, None]).T @ A)
        a = vec[:3, 0]
        m = vec[3:, 0]
        norm = float(np.linalg.norm(a))
        if norm > 1e-6:
            a, m = a / norm, m / norm
            add(a, center + np.cross(a, m) * diag)
    return out[:5]


def cap_refined_axis(T, axis, origin):
    """Refine a revolution axis from a planar end cap and its circular rim."""
    T = np.asarray(T, float)
    axis = _unit(axis)
    origin = np.asarray(origin, float)
    cross = np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0])
    area = np.linalg.norm(cross, axis=1)
    mask = ((area > 1e-14)
            & (np.abs(cross @ axis) >= area * np.cos(np.radians(1.0))))
    if not np.any(mask):
        return None
    normals = cross[mask] / area[mask, None]
    normals *= np.where(normals @ axis < 0, -1.0, 1.0)[:, None]
    weights = area[mask]
    caps = T[mask]
    # Select the largest cap plane, ignoring individual tessellation facets
    # that happen to be nearly perpendicular to the candidate axis.
    pts = T.reshape(-1, 3)
    diag = float(np.linalg.norm(np.ptp(pts, axis=0)))
    tol = max(1e-4, diag * 2e-5)
    best = None
    best_area = 0.0
    remaining = np.ones(len(caps), dtype=bool)
    for _ in range(8):
        if not np.any(remaining):
            break
        ids = np.flatnonzero(remaining)
        i = ids[np.argmax(weights[ids])]
        n = normals[i]
        level = np.abs((caps.mean(axis=1) - caps[i, 0]) @ n)
        group = (remaining & (normals @ n >= 1.0 - 1e-8)
                 & (level <= tol))
        remaining[group] = False
        total = float(weights[group].sum())
        if total > best_area:
            best_area = total
            best = group
    if best is None or np.count_nonzero(best) < 3:
        return None
    normal = _unit((normals[best] * weights[best, None]).sum(axis=0))
    k = int(np.argmax(np.abs(normal)))
    if abs(normal[k]) > 1.0 - 1e-12:
        normal = np.eye(3)[k] * np.sign(normal[k])
    V = np.unique(caps[best].reshape(-1, 3), axis=0)
    if len(V) < 8:
        return None
    e1, e2 = hinge.perp_basis(normal)
    mu = V.mean(axis=0)
    P = np.column_stack([(V - origin) @ e1, (V - origin) @ e2])
    radii = np.linalg.norm(P, axis=1)
    outer = P[np.abs(radii - radii.max()) <= max(tol * 10, diag * 0.002)]
    if len(outer) < 8:
        return None
    A = np.column_stack([2.0 * outer, np.ones(len(outer))])
    sol, _, rank, _ = np.linalg.lstsq(A, np.sum(outer * outer, axis=1), rcond=None)
    if rank < 3:
        return None
    c = sol[:2]
    r2 = float(sol[2] + np.dot(c, c))
    if not np.isfinite(r2) or r2 <= 0:
        return None
    if np.max(np.abs(np.linalg.norm(outer - c, axis=1) - np.sqrt(r2))) > tol:
        return None
    center = origin + c[0] * e1 + c[1] * e2
    center += float(np.dot(mu - center, normal)) * normal
    return normal, center


def is_rotationally_symmetric(T, axis, origin):
    """Check that rotating surface samples about an axis preserves the mesh."""
    import fidelity

    T = np.asarray(T, dtype=float)
    if len(T) < 12:
        return False
    a = _unit(axis)
    o = np.asarray(origin, float)
    pts = T.reshape(-1, 3)
    diag = float(np.linalg.norm(np.ptp(pts, axis=0)))
    if diag <= 0 or np.linalg.norm(a) == 0:
        return False
    try:
        body = fidelity._body(*fidelity._mesh(T))
    except ValueError:
        return False
    samples = T.mean(axis=1)
    if len(samples) > 300:
        samples = samples[np.linspace(0, len(samples) - 1, 300).astype(int)]
    limit = max(fidelity.MIN_DEVIATION_ABS, 0.01 * diag)
    for degrees in (73.0, 151.0):
        angle = np.radians(degrees)
        q = samples - o
        rotated = (q * np.cos(angle) + np.cross(a, q) * np.sin(angle)
                   + (q @ a)[:, None] * a * (1.0 - np.cos(angle)))
        distance = fidelity._distances(rotated + o, body)
        if not np.all(np.isfinite(distance)) or float(distance.max()) > limit:
            return False
    return True
