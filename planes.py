#!/usr/bin/env python3
import sys
from collections import defaultdict

from hinge import write_patches_json


def val(x): return x() if callable(x) else x


def canon(n, prec=5):
    r = [round(float(c), prec) for c in n]
    best = max(range(3), key=lambda i: abs(r[i]))
    if r[best] < 0: r = [-x for x in r]
    return tuple(r)


_BBOX_OPS = None


def face_bbox(f):
    """OCP-level bounding box of a face -> (xmin,ymin,zmin,xmax,ymax,zmax)."""
    global _BBOX_OPS
    if _BBOX_OPS is None:
        from OCP.Bnd import Bnd_Box
        from OCP.BRepBndLib import BRepBndLib
        fn = getattr(BRepBndLib, "Add_s", None) or getattr(BRepBndLib, "Add")
        _BBOX_OPS = (Bnd_Box, fn)
    Bnd_Box, fn = _BBOX_OPS
    b = Bnd_Box()
    fn(f.wrapped, b)
    return b.Get()


class _FaceCache:
    """Lazy, per-run cache of exact OCCT geometry, indexed by face order."""

    def __init__(self, faces):
        import stl_io
        self.faces = faces
        self._normal = stl_io._face_normal_xyz
        self._area_center = stl_io._face_area_center
        n = len(faces)
        self.normals = [None] * n
        self.props = [None] * n
        self.bboxes = [None] * n

    def normal(self, i):
        v = self.normals[i]
        if v is None:
            f = self.faces[i]
            try:
                v = self._normal(f)
            except Exception:
                n = f.normalAt()
                v = (n.x, n.y, n.z)
            self.normals[i] = v
        return v

    def area_center(self, i):
        """Area and centre from a single OCCT surface-properties query."""
        v = self.props[i]
        if v is None:
            f = self.faces[i]
            try:
                v = self._area_center(f)
            except Exception:
                c = f.Center()
                v = (val(f.Area), (c.x, c.y, c.z))
            self.props[i] = v
        return v

    def bbox(self, i):
        v = self.bboxes[i]
        if v is None:
            v = self.bboxes[i] = face_bbox(self.faces[i])
        return v


def face_solid_index(shape, faces):
    """For each face (in s.faces().vals() order), the index of the solid that
    contains it; -1 when the face belongs to no solid (free faces).
    Accepts a cadquery Workplane or Shape."""
    from OCP.TopExp import TopExp
    from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape
    from OCP.TopAbs import TopAbs_ShapeEnum
    if hasattr(shape, "val"):          # Workplane -> underlying shape
        shape = shape.val()
    m = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(shape.wrapped, TopAbs_ShapeEnum.TopAbs_FACE,
                                    TopAbs_ShapeEnum.TopAbs_SOLID, m)
    solids = shape.Solids()
    out = []
    for f in faces:
        try:
            lst = m.FindFromKey(f.wrapped)
        except Exception:
            out.append(-1)
            continue
        if lst.Extent() == 0:
            out.append(-1)
            continue
        sol = lst.First()
        idx = next((k for k, s in enumerate(solids)
                    if sol.IsEqual(s.wrapped)), -1)
        out.append(idx)
    return out


# Strict axis alignment: dominant |normal component| >= this (reconstruct.py
# uses the same axis_tol).  acos(0.999) ~ 2.56 deg.
AXIS_STRICT = 0.999
# Relaxed normal clustering tolerance (degrees) for faces that are NOT
# strictly axis-aligned.
ANGLE_TOL_DEG = 2.0
# A wall counts as "near-vertical" (draft candidate) when its normal is
# within this many degrees of horizontal, i.e. of the nearest X or Y axis.
NEAR_VERTICAL_DEG = 15.0


def _unit(n):
    import math
    L = math.sqrt(sum(float(c) * float(c) for c in n))
    if L == 0.0:
        return (0.0, 0.0, 0.0)
    return tuple(float(c) / L for c in n)


def _canon_dir(n):
    """Unit normal with the dominant component made positive (same sign
    convention as canon(), but unrounded)."""
    u = _unit(n)
    # sign convention decided on the ROUNDED components, exactly as canon()
    # does, so ties (e.g. 45-degree normals) flip the same way and faces
    # that canon() treats as one normal stay one direction here too
    r = [round(float(c), 5) for c in n]
    best = max(range(3), key=lambda i: abs(r[i]))
    if r[best] < 0:
        u = tuple(-c for c in u)
    return u


def draft_angle_deg(n, near_vertical_deg=NEAR_VERTICAL_DEG):
    """Draft angle (degrees) of a near-vertical wall, else None.

    A near-vertical wall has a nearly horizontal normal whose dominant
    component lies on X or Y.  The draft is the tilt of that normal out of
    the horizontal plane: asin(|n_z|) for a unit normal, which equals the
    angle between the normal and the nearest horizontal axis when the wall
    is drafted about the vertical (pull) direction Z.
    """
    import math
    u = _unit(n)
    dom = max(range(3), key=lambda i: abs(u[i]))
    if dom == 2:
        return None                      # horizontal face (top/bottom), not a wall
    tilt = math.degrees(math.asin(min(1.0, abs(u[2]))))
    if tilt > near_vertical_deg:
        return None
    return float(tilt)


def _cluster_normals_linear(items, angle_tol_deg, *, _cache=None):
    """Original linear scan, used for small inputs and unusual tolerances."""
    import math
    cos_tol = math.cos(math.radians(angle_tol_deg))
    if _cache is None:
        order = sorted(range(len(items)),
                       key=lambda k: (-float(val(items[k][1].Area)), items[k][0]))
    else:
        props = _cache.area_center
        order = sorted(range(len(items)),
                       key=lambda k: (-float(props(items[k][0])[0]), items[k][0]))
    clusters = []   # [seed_dir, [items], sum_dir]
    for k in order:
        it = items[k]
        d = _canon_dir(it[2])
        best, best_dot = None, cos_tol
        for cl in clusters:
            dot = sum(a * b for a, b in zip(d, cl[0]))
            if dot >= best_dot:
                best, best_dot = cl, dot
        if best is None:
            clusters.append([d, [it], list(d)])
        else:
            best[1].append(it)
            for j in range(3):
                best[2][j] += d[j]
    out = []
    for seed, members, acc in clusters:
        members.sort(key=lambda t: t[0])
        out.append((_canon_dir(acc), members))
    return out


def _cluster_normals(items, angle_tol_deg, *, _cache=None):
    """Group (index, face, normal) items whose canonical directions lie
    within angle_tol_deg of a cluster's seed direction.

    Seed-based (not chained) so a cluster cannot drift past the tolerance
    along a curved surface.  Items are visited largest-area first so the
    seed is the dominant face of the cluster.  -> list of (mean_dir, items)
    """

    import math
    if len(items) < 64 or not (0.0 <= angle_tol_deg <= 180.0):
        return _cluster_normals_linear(items, angle_tol_deg, _cache=_cache)
    try:
        import numpy as np
        from scipy.spatial import cKDTree
    except ImportError:
        return _cluster_normals_linear(items, angle_tol_deg, _cache=_cache)

    cos_tol = math.cos(math.radians(angle_tol_deg))
    if _cache is None:
        order = sorted(range(len(items)),
                       key=lambda k: (-float(val(items[k][1].Area)), items[k][0]))
    else:
        props = _cache.area_center
        order = sorted(range(len(items)),
                       key=lambda k: (-float(props(items[k][0])[0]), items[k][0]))
    dirs = [_canon_dir(items[k][2]) for k in order]
    if not all(math.isfinite(c) for d in dirs for c in d):
        return _cluster_normals_linear(items, angle_tol_deg, _cache=_cache)

    # Slightly enlarge the search radius; the original scalar dot product
    # below makes the final, bit-exact membership decision.
    radius = 2.0 * math.sin(math.radians(angle_tol_deg) / 2.0) + 1e-10

    # Logarithmic collection of trees: each cluster is indexed a logarithmic
    # number of times, while every query checks only a few trees.
    clusters = []
    trees = []  # (cKDTree, start, end), consecutive ranges
    tail_start = 0

    def flush_tail():
        nonlocal tail_start
        start, end = tail_start, len(clusters)
        if start == end:
            return
        while trees:
            _, a, b = trees[-1]
            if (b - a) <= (end - start):
                trees.pop()
                start = a
            else:
                break
        pts = np.asarray([cl[0] for cl in clusters[start:end]], dtype=float)
        trees.append((cKDTree(pts, balanced_tree=False, compact_nodes=False), start, end))
        tail_start = end

    # Cache assignments for repeated identical directions. A cached result
    # remains valid until a later cluster seed could improve the match.
    cache = {}
    for k, d in zip(order, dirs):
        it = items[k]
        best, best_dot = None, cos_tol
        cached = cache.get(d)
        checked = 0
        if cached is not None:
            best, best_dot, checked = cached

        if cached is None:
            if len(clusters) <= 16:
                candidates = range(len(clusters))
            else:
                candidates = []
                for tree, start, end in trees:
                    for j in tree.query_ball_point(d, radius, workers=1):
                        candidates.append(start + j)
                candidates.sort()
                candidates.extend(range(tail_start, len(clusters)))
        else:
            candidates = []
            for tree, start, end in trees:
                if end <= checked:
                    continue
                for j in tree.query_ball_point(d, radius, workers=1):
                    idx = start + j
                    if idx >= checked:
                        candidates.append(idx)
            candidates.sort()
            candidates.extend(range(max(checked, tail_start), len(clusters)))

        for idx in candidates:
            cl = clusters[idx]
            dot = sum(a * b for a, b in zip(d, cl[0]))
            if dot >= best_dot:
                best, best_dot = cl, dot

        if best is None:
            best = [d, [it], list(d)]
            clusters.append(best)
            # The new cluster itself is the best match for this exact
            # direction only if its self-dot is >= cos_tol. Do not cache
            # until a subsequent occurrence recomputes it.
            cache.pop(d, None)
            if len(clusters) - tail_start >= 16:
                flush_tail()
        else:
            best[1].append(it)
            for j in range(3):
                best[2][j] += d[j]
            cache[d] = (best, best_dot, len(clusters))

    out = []
    for seed, members, acc in clusters:
        members.sort(key=lambda t: t[0])
        out.append((_canon_dir(acc), members))
    return out


def plane_patches(path, offset_tol=0.05, min_faces=1, angle_tol=ANGLE_TOL_DEG,
                  *, faces=None, _cache=None):
    """Group faces by canonical normal, cluster plane offsets -> patch dicts.

    Strictly axis-aligned faces (dominant |n| >= AXIS_STRICT = 0.999) keep
    the original exact grouping by canon(normal) (rounded to 5 decimals).
    Faces that are not strictly axis-aligned are instead clustered by
    normal direction with an angular tolerance of angle_tol degrees
    (default 2.0), so slightly different normals of one drafted or noisy
    planar wall land in one group.  Patches of near-vertical walls (normal
    dominant on X or Y and tilted <= NEAR_VERTICAL_DEG from horizontal)
    carry an additive optional "draft_angle" key (degrees, asin of the
    vertical component of the unit patch normal); other patches are
    unchanged.

    Offsets are o = n . centre, clustered by greedy consecutive-gap chaining
    at offset_tol mm. Each cluster is split by containing solid, so every
    patch carries a "solid" index (-1 = no solid; all patches from an STL
    mesh are -1 since STL has no solids) and reconstruct.py can run box
    detection per solid. face_ids index the source's face order (STEP
    import order / STL file order; deterministic per file), so
    reconstruct.py can re-open the source for geometry.
    """
    import stl_io
    if stl_io.is_stl(path):
        if faces is None:
            faces = stl_io.load_faces(path)
        f2s = [-1] * len(faces)          # STL meshes carry no solids
    else:
        import cadquery as cq
        # ONE import: face_solid_index matches faces by TShape identity, so
        # the faces and the solid map must come from the same shape object.
        s = cq.importers.importStep(path)
        faces = s.faces().vals()
        f2s = face_solid_index(s, faces)
    if _cache is None or _cache.faces is not faces:
        _cache = _FaceCache(faces)
    groups = defaultdict(list)
    relaxed = []
    for i, f in enumerate(faces):
        try:
            nt = _cache.normal(i)
        except Exception:
            groups[("ERR",)].append((i, f, (0.0, 0.0, 0.0)))
            continue
        u = _unit(nt)
        if max(abs(c) for c in u) >= AXIS_STRICT:
            # fast path: strict axis alignment -> exact canon grouping
            groups[canon(nt)].append((i, f, nt))
        else:
            relaxed.append((i, f, nt))

    # relaxed path: angular clustering of the non-axis-aligned normals
    work = [(nrm, fl, None) for nrm, fl in groups.items()]
    for k, (mean_dir, members) in enumerate(_cluster_normals(relaxed, angle_tol, _cache=_cache)):
        work.append((("RELAXED", k), members, mean_dir))

    patches = []
    for nrm, fl, relaxed_dir in work:
        if nrm == ("ERR",):
            continue
        if relaxed_dir is not None:
            keys = {canon(n) for _, _, n in fl}
            if len(keys) == 1:
                # single exact normal: keep the original canon() value
                # (identical to the pre-relaxation output, -0.0 signs included)
                nrm = keys.pop()
            else:
                # merged cluster: canonical, rounded like canon(), from the
                # cluster's mean direction
                nrm = canon(relaxed_dir)
        # per-face offset o = n_canon.c (canonical normal, so patch's
        # (normal, offset) pair is self-consistent: n.x == offset on-plane),
        # sorted then greedy-chained into clusters
        offs = []
        for i, f, _n in fl:
            cx, cy, cz = _cache.area_center(i)[1]
            offs.append((float(nrm[0] * cx + nrm[1] * cy + nrm[2] * cz), i, f))
        offs.sort(key=lambda t: t[0])
        clusters, cur = [], [offs[0]]
        for prev, cur_item in zip(offs, offs[1:]):
            if cur_item[0] - prev[0] <= offset_tol:
                cur.append(cur_item)
            else:
                clusters.append(cur); cur = [cur_item]
        clusters.append(cur)
        for cl in clusters:
            if len(cl) < min_faces:
                continue
            # split the cluster by containing solid
            by_solid = defaultdict(list)
            for o, fi, f in cl:
                by_solid[f2s[fi]].append((o, fi, f))
            for sid, sub in by_solid.items():
                o_mean = sum(o for o, _, _ in sub) / len(sub)
                area = sum(_cache.area_center(fi)[0] for _, fi, _ in sub)
                boxes = [_cache.bbox(fi) for _, fi, _ in sub]
                bb = [min(b[k] for b in boxes) for k in range(3)] + \
                     [max(b[k] for b in boxes) for k in range(3, 6)]
                patch = {
                    "type": "plane",
                    "solid": int(sid),
                    "normal": [float(x) for x in nrm],
                    "offset": float(o_mean),
                    "n_faces": len(sub),
                    "face_ids": sorted(int(fi) for _, fi, _ in sub),
                    "area": float(area),
                    "bbox": [float(x) for x in bb],
                }
                draft = draft_angle_deg(nrm)
                # exactly axis-aligned walls (draft 0) keep the old keys only
                if draft is not None and draft > 1e-9:
                    patch["draft_angle"] = draft
                patches.append(patch)
    patches.sort(key=lambda p: -p["area"])
    n_relaxed = sum(1 for nrm, _, d in work if d is not None)
    return patches, len(groups) + n_relaxed

def main(path, json_out=None):
    import stl_io
    faces = stl_io.load_faces(path)
    cache = _FaceCache(faces)
    g = defaultdict(list)
    for i in range(len(faces)):
        try:
            nx, ny, nz = cache.normal(i)
            area, (cx, cy, cz) = cache.area_center(i)
            g[canon((nx, ny, nz))].append(
                (float(nx*cx + ny*cy + nz*cz), area))
        except Exception:
            g[('ERR',)].append((0.0, 0.0))

    rows = []
    for nrm, v in g.items():
        offs = {round(o / 0.05) for o, _ in v}
        rows.append((sum(a for _, a in v), len(v), len(offs), nrm))

    rows.sort(reverse=True)
    print(f"{'area':>12s} {'faces':>7s} {'planes':>7s} {'ratio':>7s}  normal")
    flat_area = fac_area = 0.0
    for area, nf, np_, nrm in rows[:20]:
        print(f"{area:12.2f} {nf:7d} {np_:7d} {nf/max(np_,1):7.1f}  {nrm}")

    for area, nf, np_, nrm in rows:
        if np_ <= 4: flat_area += area
        else: fac_area += area
    print(f"\nplanar-recoverable area (<=4 planes/group): {flat_area:.1f} mm^2")
    print(f"faceted area (needs fitting):               {fac_area:.1f} mm^2")
    print(f"faceted fraction: {fac_area/(flat_area+fac_area):.1%}")

    if json_out:
        if stl_io.is_stl(path):
            patches, n_groups = plane_patches(path, faces=faces, _cache=cache)
        else:
            patches, n_groups = plane_patches(path)
        if stl_io.is_stl(path):
            n_solids = 0                     # STL meshes carry no solids
        else:
            import cadquery as cq
            n_solids = len(cq.importers.importStep(path).solids().vals())
        write_patches_json(json_out, path, patches,
                           stats={"faces": sum(p["n_faces"] for p in patches),
                                  "normal_families": n_groups,
                                  "solids": n_solids,
                                  "plane_area": sum(p["area"] for p in patches)})

if __name__ == "__main__":
    main(sys.argv[1], json_out=sys.argv[2] if len(sys.argv) > 2 else None)
