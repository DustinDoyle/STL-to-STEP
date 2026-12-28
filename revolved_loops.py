"""Group enclosed cavity shells and recover multi-loop solids of revolution."""
import numpy as np


def signed_volume(T):
    T = np.asarray(T, dtype=float).reshape(-1, 3, 3)
    if not len(T):
        return 0.0
    Q = T - T[0, 0]
    return float(np.einsum("ij,ij->i", Q[:, 0],
                           np.cross(Q[:, 1], Q[:, 2])).sum() / 6.0)


def _winding(T, p):
    """Generalized winding number of a closed triangle mesh around a point."""
    total = 0.0
    for start in range(0, len(T), 20000):
        Q = np.asarray(T[start:start + 20000], float) - p
        a, b, c = Q[:, 0], Q[:, 1], Q[:, 2]
        la, lb, lc = (np.linalg.norm(x, axis=1) for x in (a, b, c))
        det = np.einsum("ij,ij->i", a, np.cross(b, c))
        den = (la * lb * lc
               + np.einsum("ij,ij->i", a, b) * lc
               + np.einsum("ij,ij->i", b, c) * la
               + np.einsum("ij,ij->i", c, a) * lb)
        total += float(np.sum(2.0 * np.arctan2(det, den)))
    return total / (4.0 * np.pi)


def cavity_groups(shells):
    """Return groups of shell indices, attaching inward cavities to their body.

    Each shell is an (n, 3, 3) triangle array. Outward-oriented nested bodies
    remain separate. The first index of every group is its outer shell.
    """
    shells = [np.asarray(T, float).reshape(-1, 3, 3) for T in shells]
    groups = [[i] for i in range(len(shells))]
    if len(shells) < 2:
        return groups
    volumes = [signed_volume(T) for T in shells]
    if not (any(v < 0 for v in volumes) and any(v > 0 for v in volumes)):
        return groups

    import fidelity

    bounds = [(T.reshape(-1, 3).min(axis=0), T.reshape(-1, 3).max(axis=0))
              if len(T) else (np.zeros(3), np.zeros(3)) for T in shells]
    bodies = {}

    def body(i):
        if i not in bodies:
            try:
                bodies[i] = fidelity._body(*fidelity._mesh(shells[i]))
            except ValueError:
                bodies[i] = None
        return bodies[i]

    attached = set()
    for i, inner in enumerate(shells):
        if volumes[i] >= 0 or len(inner) < 4:
            continue
        ib = body(i)
        if ib is None or not ib["closed"]:
            continue
        lo, hi = bounds[i]
        point = inner[0].mean(axis=0)
        enclosing = []
        for j, outer in enumerate(shells):
            if i == j or len(outer) < 4:
                continue
            if abs(volumes[j]) <= abs(volumes[i]):
                continue
            olo, ohi = bounds[j]
            if np.any(lo < olo) or np.any(hi > ohi):
                continue
            ob = body(j)
            if ob is None or not ob["closed"]:
                continue
            if abs(_winding(outer, point)) > 0.5:
                enclosing.append(j)
        if not enclosing:
            continue
        parent = min(enclosing, key=lambda j: abs(volumes[j]))
        if volumes[parent] <= 0:
            continue
        # A cavity must be strictly inside its parent, without touching it.
        samples = np.vstack([ib["v"], inner.mean(axis=1)])
        if len(samples) > 4000:
            samples = samples[np.linspace(0, len(samples) - 1, 4000).astype(int)]
        diag = body(parent)["diag"]
        distance = fidelity._distances(samples, body(parent))
        if float(distance.min()) <= max(1e-6, diag * 1e-7):
            continue
        groups[parent].append(i)
        attached.add(i)
    return [g for i, g in enumerate(groups) if i not in attached]


def split_shells(T):
    """Split triangles into connected shells, retaining their orientation."""
    import fidelity
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components

    T = np.asarray(T, float).reshape(-1, 3, 3)
    v, f = fidelity._mesh(T)
    n = len(f)
    _, _, inv, _ = fidelity._edges(f)
    order = np.argsort(inv, kind="stable")
    same = inv[order[1:]] == inv[order[:-1]]
    a = order[:-1][same] % n
    b = order[1:][same] % n
    graph = coo_matrix((np.ones(len(a), dtype=np.int8), (a, b)), shape=(n, n))
    count, labels = connected_components(graph, directed=False)
    return [v[f[labels == c]] for c in range(count)]


def _accepted(T, shape):
    import revolved
    from reconstruct import check_manifold

    if shape is None:
        return False
    try:
        result = revolved.compare(T, shape)
        return bool(result is not None and result["passed"]
                    and shape.isValid() and check_manifold(shape) == 0)
    except Exception:
        return False


def build_multi_loop(T, axis=None):
    """Recover a revolved body with sealed cavities or separate coaxial loops.

    Returns a solid for one body, or a compound for several outward bodies.
    """
    import cadquery as cq
    import revolved
    import revolved_axes

    T = np.asarray(T, float).reshape(-1, 3, 3)
    shells = split_shells(T)
    if len(shells) < 2:
        return None
    groups = cavity_groups(shells)
    axes = []
    if axis is not None:
        axes.append((np.asarray(axis[0], float), np.asarray(axis[1], float)))
    else:
        axes.extend(revolved_axes.revolution_axes(T))
        # A spherical outer body does not define a unique axis; prefer the
        # axis of a non-spherical cavity or another coaxial loop.
        for shell in shells:
            if len(axes) >= 8:
                break
            for candidate in revolved_axes.revolution_axes(shell)[:1]:
                if not any(
                    abs(abs(float(np.dot(revolved._unit(candidate[0]),
                                         revolved._unit(a)))) - 1.0) < 1e-10
                    and revolved.is_coaxial(
                        {"axis": candidate[0], "point": candidate[1]}, a, o)
                    for a, o in axes
                ):
                    axes.append(candidate)

    for a, o in axes:
        a = revolved._unit(a)
        o = np.asarray(o, float)
        recovered = []
        try:
            for g in groups:
                parts = []
                for k, i in enumerate(g):
                    shell = shells[i]
                    part = revolved.build_revolved_base(
                        [], [], shell, np.arange(len(shell)),
                        preserve_caps=True, axis=(a, o))
                    if part is None and k > 0:
                        # A spherical cavity is rotationally symmetric about
                        # every axis through its center. Use its own axis if
                        # the common axis is still consistent with the body.
                        for own in revolved_axes.revolution_axes(shell)[:1]:
                            part = revolved.build_revolved_base(
                                [], [], shell, np.arange(len(shell)),
                                preserve_caps=True, axis=own)
                            if part is not None:
                                break
                    if part is None:
                        break
                    if not _accepted(shell, part):
                        break
                    parts.append(part)
                if len(parts) != len(g):
                    break
                result = parts[0]
                for inner in parts[1:]:
                    common = result.intersect(inner)
                    if abs(common.Volume() - inner.Volume()) > max(
                            1e-5, abs(inner.Volume()) * 1e-6):
                        result = None
                        break
                    cut = result.cut(inner)
                    solids = cut.Solids()
                    if len(solids) != 1:
                        result = None
                        break
                    result = solids[0]
                if result is None:
                    break
                combined = np.concatenate([shells[i] for i in g])
                if not _accepted(combined, result):
                    break
                recovered.append(result)
        except Exception:
            continue
        if len(recovered) != len(groups):
            continue
        if len(recovered) == 1:
            return recovered[0]
        return cq.Compound.makeCompound(recovered)
    return None


def _nearly_spherical_revolution(shape):
    """Whether a generic revolved face is generated by a nearly axial circle."""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    import revolved

    for face in shape.Faces():
        if face.geomType() != "REVOLUTION":
            continue
        try:
            ad = BRepAdaptor_Surface(face.wrapped)
            circle = ad.BasisCurve().Circle()
            rev = ad.AxeOfRevolution()
            axis = revolved._unit(rev.Direction().Coord())
            d = np.asarray(circle.Location().Coord()) - np.asarray(rev.Location().Coord())
            offset = np.linalg.norm(d - np.dot(d, axis) * axis)
            if offset <= max(1e-4, 0.01 * float(circle.Radius())):
                return True
        except Exception:
            continue
    return False


def _recover_from_caps(T, axes):
    """Retry spherical profiles using axes refined from planar end caps."""
    import revolved
    import revolved_axes

    tried = []
    pts = T.reshape(-1, 3)
    diag = float(np.linalg.norm(np.ptp(pts, axis=0)))
    for a, o in axes:
        try:
            refined = revolved_axes.cap_refined_axis(T, a, o)
            if refined is None:
                continue
            b, q = refined
            duplicate = False
            for c, v in tried:
                d = q - v
                if (abs(float(np.dot(b, c))) > 1.0 - 1e-12
                        and np.linalg.norm(d - np.dot(d, c) * c)
                        <= max(1e-4, diag * 1e-5)):
                    duplicate = True
                    break
            if duplicate:
                continue
            tried.append((b, q))
            if not revolved_axes.is_rotationally_symmetric(T, b, q):
                continue
            candidate = revolved.build_revolved_base(
                [], [], T, np.arange(len(T)), preserve_caps=True, axis=(b, q))
            if (candidate is not None
                    and any(f.geomType() == "SPHERE" for f in candidate.Faces())
                    and not any(f.geomType() == "REVOLUTION"
                                for f in candidate.Faces())
                    and _accepted(T, candidate)):
                return candidate, (b, q)
        except Exception:
            continue
        if len(tried) >= 3:
            break
    return None, None


def recover_revolved(T):
    """Recover and verify a fully axisymmetric mesh without requiring cylinders."""
    import revolved
    import revolved_axes

    T = np.asarray(T, float).reshape(-1, 3, 3)
    if len(T) < 12:
        return None, None
    symmetric = []
    for a, o in revolved_axes.revolution_axes(T):
        if not revolved_axes.is_rotationally_symmetric(T, a, o):
            continue
        symmetric.append((a, o))
        try:
            candidate = revolved.build_revolved_base(
                [], [], T, np.arange(len(T)), preserve_caps=True, axis=(a, o))
        except Exception:
            continue
        if _accepted(T, candidate):
            if (_nearly_spherical_revolution(candidate)
                    or getattr(candidate, "_reconciled_spheres", False)):
                # Prefer the more accurate end-cap axis when one is available.
                refined, axis = _recover_from_caps(T, [(a, o)] + symmetric)
                if refined is not None:
                    return refined, axis
            return candidate, (a, o)
        if candidate is None:
            # Constraining a spherical arc to the axis can prevent a profile
            # from closing on a slightly off-center detected axis. Retry from
            # the planar end cap, accepting only a verified spherical result.
            refined, axis = _recover_from_caps(T, [(a, o)] + symmetric)
            if refined is not None:
                return refined, axis
    return None, None
