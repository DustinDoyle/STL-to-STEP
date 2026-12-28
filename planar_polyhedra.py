"""Fallback reconstruction of closed, sharp-edged planar polyhedra."""
import os
import shutil
import tempfile
from collections import defaultdict, deque

import numpy as np

MAX_TRIANGLES = 5000
MIN_SHARP_ANGLE = 30.0


def _build(body):
    import cadquery as cq
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeSolid, BRepBuilderAPI_Sewing
    from OCP.ShapeFix import ShapeFix_Solid
    from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain
    from OCP.TopAbs import TopAbs_SHELL
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    if not body["closed"]:
        return None
    v = np.asarray(body["v"], float)
    f = np.asarray(body["f"], np.int64)
    T = v[f]
    cross = np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0])
    lengths = np.linalg.norm(cross, axis=1)
    if np.any(lengths <= 0):
        return None

    # Repair inconsistent STL winding without optional graph dependencies.
    f = f.copy()
    shared = defaultdict(list)
    for i, tri in enumerate(f.tolist()):
        for k in range(3):
            a, b = tri[k], tri[(k + 1) % 3]
            shared[(min(a, b), max(a, b))].append(i)
    seen = np.zeros(len(f), dtype=bool)
    seen[0] = True
    queue = deque([0])
    while queue:
        i = queue.popleft()
        tri = f[i].tolist()
        for k in range(3):
            a, b = tri[k], tri[(k + 1) % 3]
            pair = shared[(min(a, b), max(a, b))]
            if len(pair) != 2:
                return None
            j = pair[0] if pair[1] == i else pair[1]
            if seen[j]:
                continue
            other = f[j].tolist()
            if any(other[m] == a and other[(m + 1) % 3] == b for m in range(3)):
                f[j] = f[j, ::-1]
            seen[j] = True
            queue.append(j)
    if not np.all(seen):
        return None

    import revolved_loops
    volume = revolved_loops.signed_volume(v[f])
    if volume < 0:
        f = f[:, ::-1].copy()
        volume = -volume
    if volume <= 0:
        return None
    T = v[f]
    cross = np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0])
    normals = cross / np.linalg.norm(cross, axis=1)[:, None]

    edges = defaultdict(list)
    for i, tri in enumerate(f.tolist()):
        for k in range(3):
            a, b = tri[k], tri[(k + 1) % 3]
            edges[(min(a, b), max(a, b))].append((i, a, b))
    adj = defaultdict(list)
    for pair in edges.values():
        if len(pair) != 2:
            return None
        (i, a, b), (j, c, d) = pair
        if a != d or b != c:
            return None
        adj[i].append(j)
        adj[j].append(i)

    tol = max(1e-5, body["diag"] * 1e-6)
    sharp = np.cos(np.deg2rad(MIN_SHARP_ANGLE))
    labels = -np.ones(len(f), dtype=np.int64)
    regions = 0
    for seed in range(len(f)):
        if labels[seed] >= 0:
            continue
        labels[seed] = regions
        origin = v[f[seed, 0]]
        normal = normals[seed]
        queue = deque([seed])
        while queue:
            i = queue.popleft()
            for j in adj[i]:
                if labels[j] >= 0:
                    continue
                if (np.dot(normal, normals[j]) > 0
                        and np.max(np.abs((v[f[j]] - origin) @ normal)) <= tol):
                    labels[j] = regions
                    queue.append(j)
        regions += 1

    # Shallow angles between distinct planes usually indicate a tessellated
    # curve. Leave those inputs declined rather than exporting facets.
    for i in range(len(f)):
        for j in adj[i]:
            if labels[i] != labels[j] and np.dot(normals[i], normals[j]) > sharp:
                return None

    # Build one polygonal face per connected planar region. This avoids
    # leaving separate triangles when rotated STL coordinates carry float32
    # rounding noise.
    sew = BRepBuilderAPI_Sewing(tol)
    for region in range(regions):
        ids = np.flatnonzero(labels == region)
        directed = set()
        for i in ids.tolist():
            tri = f[i].tolist()
            for k in range(3):
                directed.add((tri[k], tri[(k + 1) % 3]))
        outgoing = {}
        for a, b in sorted(directed):
            if (b, a) in directed:
                continue
            if a in outgoing:
                return None  # boundary loops touch at a vertex
            outgoing[a] = b

        normal = cross[ids].sum(axis=0)
        normal /= np.linalg.norm(normal)
        loops = []
        while outgoing:
            start = next(iter(outgoing))
            loop = [start]
            current = outgoing.pop(start)
            while current != start:
                loop.append(current)
                if current not in outgoing:
                    return None
                current = outgoing.pop(current)
            if len(loop) < 3:
                return None
            pts = v[loop]
            q = pts - pts[0]
            area = 0.5 * np.dot(
                np.cross(q, np.roll(q, -1, axis=0)).sum(axis=0), normal)
            loops.append((area, loop))

        outer = [loop for area, loop in loops if area > 0]
        inner = [loop for area, loop in loops if area < 0]
        if len(outer) != 1:
            return None

        def wire(loop):
            pts = [cq.Vector(*map(float, v[k])) for k in loop]
            return cq.Wire.makePolygon(pts, close=True)

        try:
            face = cq.Face.makeFromWires(wire(outer[0]), [wire(loop) for loop in inner])
        except ValueError:
            # Rotated binary STLs can leave a planar region a few float32
            # ulps off its best-fit plane.
            from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
            from OCP.ShapeFix import ShapeFix_Face
            from OCP.gp import gp_Dir, gp_Pln, gp_Pnt

            center = v[np.unique(f[ids])].mean(axis=0)
            plane = gp_Pln(gp_Pnt(*map(float, center)),
                           gp_Dir(*map(float, normal)))
            maker = BRepBuilderAPI_MakeFace(plane, wire(outer[0]).wrapped, True)
            for loop in inner:
                maker.Add(wire(loop).wrapped)
            if not maker.IsDone():
                return None
            fix_face = ShapeFix_Face(maker.Face())
            fix_face.Perform()
            face = cq.Face(fix_face.Face())
        sew.Add(face.wrapped)
    sew.Perform()
    exp = TopExp_Explorer(sew.SewedShape(), TopAbs_SHELL)
    shells = []
    while exp.More():
        shells.append(TopoDS.Shell_s(exp.Current()))
        exp.Next()
    if len(shells) != 1:
        return None
    mk = BRepBuilderAPI_MakeSolid(shells[0])
    if not mk.IsDone():
        return None
    fixer = ShapeFix_Solid(mk.Solid())
    fixer.Perform()
    unify = ShapeUpgrade_UnifySameDomain(fixer.Solid(), True, True, True)
    unify.Build()
    solid = cq.Shape.cast(unify.Shape())
    if abs(solid.Volume() - volume) > max(1e-6, volume * 1e-5):
        return None
    return solid


def recover(in_path, out_path):
    """Return verified solids for a declined planar mesh, otherwise None."""
    import cadquery as cq
    import fidelity
    from reconstruct import check_manifold
    import revolved_loops
    import stl_io

    ext = os.path.splitext(in_path)[1].lower()
    if ext not in (".stl", ".3mf"):
        return None
    with tempfile.TemporaryDirectory(prefix="cadrev_planar_") as td:
        work = in_path
        if ext == ".3mf":
            import io3mf
            verts, faces = io3mf.load(in_path)
            if not len(faces):
                return None
            work = os.path.join(td, "input.stl")
            stl_io.write_binary_stl(work, verts, faces)
        elif stl_io.count_triangles(in_path) > MAX_TRIANGLES:
            return None

        bodies = fidelity._load_input(work)
        if not bodies or sum(len(b["f"]) for b in bodies) > MAX_TRIANGLES:
            return None
        if any(not b["closed"] for b in bodies):
            return None
        # Internal cavities are handled by the cavity reconstruction path.
        shells = [b["v"][b["f"]] for b in bodies]
        if len(bodies) > 1 and len(revolved_loops.cavity_groups(shells)) < len(bodies):
            return None

        built = []
        for body in bodies:
            solid = _build(body)
            if solid is None:
                return None
            built.append(solid)

        candidate = os.path.join(td, "planar.step")
        shape = built[0] if len(built) == 1 else cq.Compound.makeCompound(built)
        cq.exporters.export(shape, candidate)
        solids = cq.importers.importStep(candidate).solids().vals()
        if len(solids) != len(bodies):
            return None
        for s in solids:
            if (not s.isValid() or s.Volume() <= 0 or check_manifold(s) != 0
                    or any(face.geomType() != "PLANE" for face in s.Faces())):
                return None
        print("main: checking planar polyhedron fallback")
        if not fidelity.check(work, solids):
            return None
        shutil.copyfile(candidate, out_path)
        return solids
