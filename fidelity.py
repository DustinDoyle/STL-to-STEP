"""Per-body comparison of reconstructed STEP solids with the source geometry."""
import os
import struct
import time

import numpy as np

MAX_VOLUME_ERROR = 0.02          # 2% of the input body's volume
MAX_DEVIATION_REL = 0.005        # 0.5% of the input body's bounding-box diagonal
MIN_DEVIATION_ABS = 0.02         # mm
SAMPLES = 2000                   # vertices and centroids each, per direction


def _mesh(tris):
    tris = np.asarray(tris, dtype=np.float64).reshape(-1, 3, 3)
    if not len(tris):
        raise ValueError("empty triangle mesh")
    if not np.isfinite(tris).all():
        raise ValueError("mesh contains non-finite coordinates")
    pts = tris.reshape(-1, 3).copy()
    pts[pts == 0] = 0.0
    keys = np.ascontiguousarray(pts).view(np.dtype((np.void, 24))).ravel()
    _, first, inv = np.unique(keys, return_index=True, return_inverse=True)
    v = pts[first]
    f = inv.reshape(-1, 3).astype(np.int64, copy=False)
    # OCCT emits collapsed triangles at sphere and cone poles.
    good = ((f[:, 0] != f[:, 1]) & (f[:, 1] != f[:, 2])
            & (f[:, 2] != f[:, 0]))
    f = f[good]
    if not len(f):
        raise ValueError("mesh contains no non-degenerate triangles")
    return v, f


def _edges(f):
    directed = np.concatenate([f[:, [0, 1]], f[:, [1, 2]], f[:, [2, 0]]])
    lo = np.minimum(directed[:, 0], directed[:, 1])
    hi = np.maximum(directed[:, 0], directed[:, 1])
    width = int(hi.max()) + 1
    if width * width < 2 ** 63:
        keys = lo * width + hi
    else:
        pairs = np.ascontiguousarray(np.column_stack([lo, hi]))
        keys = pairs.view(np.dtype((np.void, 16))).ravel()
    unique, inv, counts = np.unique(keys, return_inverse=True, return_counts=True)
    return directed, len(unique), inv.reshape(-1), counts


def _compact(v, f):
    used = np.zeros(len(v), dtype=bool)
    used[f.ravel()] = True
    if used.all():
        return v, f
    mapping = np.cumsum(used) - 1
    return v[used], mapping[f]


def _volume(v, f, edge_data):
    """Absolute volume, repairing inconsistent STL winding when necessary."""
    n = len(f)
    directed, _, inv, counts, order = edge_data
    starts = np.concatenate(([0], np.cumsum(counts)[:-1]))
    pairs = starts[counts == 2]
    a = order[pairs]
    b = order[pairs + 1]
    same = directed[a, 0] == directed[b, 0]
    signs = np.ones(n, dtype=np.float64)
    if np.any(same):
        from collections import deque
        adj = [[] for _ in range(n)]
        for x, y, flip in zip((a % n).tolist(), (b % n).tolist(), same.tolist()):
            adj[x].append((y, flip))
            adj[y].append((x, flip))
        seen = np.zeros(n, dtype=bool)
        for root in range(n):
            if seen[root]:
                continue
            seen[root] = True
            q = deque([root])
            while q:
                x = q.popleft()
                for y, flip in adj[x]:
                    if not seen[y]:
                        seen[y] = True
                        signs[y] = -signs[x] if flip else signs[x]
                        q.append(y)
    t = v[f] - v[0]
    vol = np.einsum("ij,ij->i", t[:, 0], np.cross(t[:, 1], t[:, 2])) / 6.0
    return abs(float(np.dot(signs, vol)))


def _body(v, f, volume=None):
    v, f = _compact(v, f)
    directed, ne, inv, counts = _edges(f)
    euler = int(len(v) - ne + len(f))
    closed = bool(np.all(counts == 2))
    lo, hi = v.min(axis=0), v.max(axis=0)
    if volume is None:
        order = np.argsort(inv, kind="stable")
        volume = _volume(v, f, (directed, ne, inv, counts, order))
    return dict(v=v, f=f, lo=lo, hi=hi, center=(lo + hi) / 2.0,
                diag=float(np.linalg.norm(hi - lo)),
                volume=abs(float(volume)), euler=euler, closed=closed)


def _split(tris):
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components

    v, f = _mesh(tris)
    n = len(f)
    _, _, inv, _ = _edges(f)
    order = np.argsort(inv, kind="stable")
    same = inv[order[1:]] == inv[order[:-1]]
    a = order[:-1][same] % n
    b = order[1:][same] % n
    graph = coo_matrix((np.ones(len(a), dtype=np.int8), (a, b)), shape=(n, n))
    count, labels = connected_components(graph, directed=False)
    if count == 1:
        return [_body(v, f)]
    order = np.argsort(labels, kind="stable")
    cuts = np.cumsum(np.bincount(labels, minlength=count))[:-1]
    return [_body(v, f[ids]) for ids in np.split(order, cuts)]


def _group_cavities(bodies):
    """Combine inward-oriented cavity shells with their enclosing bodies."""
    if len(bodies) < 2:
        return bodies
    import revolved_loops

    shells = [b["v"][b["f"]] for b in bodies]
    groups = revolved_loops.cavity_groups(shells)
    if len(groups) == len(bodies):
        return bodies
    result = []
    for g in groups:
        if len(g) == 1:
            result.append(bodies[g[0]])
            continue
        volume = sum(revolved_loops.signed_volume(shells[i]) for i in g)
        combined = np.concatenate([shells[i] for i in g])
        result.append(_body(*_mesh(combined), volume=volume))
    return result


def _face_triangulation(face):
    """Read the face's current triangulation; (None, loc) when absent."""
    from OCP.BRep import BRep_Tool
    from OCP.TopLoc import TopLoc_Location
    loc = TopLoc_Location()
    tri = BRep_Tool.Triangulation_s(face.wrapped, loc)
    return tri, loc


# Refinement ladder for _retessellate_face: successive deflection divisors
# (base deflection divided by each), plus an absolute floor.
_TESS_REFINE_STEPS = (10.0, 100.0, 1000.0, 10000.0)
_BRIDGE_REFINE_STEPS = (2.0, 5.0, 10.0)
_TESS_MIN_DEFLECTION = 1e-7


def _retessellate_face(face, linear):
    """Retry a mesher-refused face on a refinement ladder.

    OCCT's incremental mesher can refuse a valid B-Rep face at one linear
    deflection (its wire/pcurve configuration is inconsistent with that
    chord height) while succeeding once the deflection is small enough --
    e.g. Spring Winder Top's section-slab caps.  Cleaning the face and
    meshing it alone at successively finer deflections recovers those
    faces; whole-solid re-meshing at finer deflection does not.

    Returns (triangulation, location, deflection) on success, else
    (None, None, None).
    """
    from OCP.BRepMesh import BRepMesh_IncrementalMesh
    from OCP.BRepTools import BRepTools
    for div in _TESS_REFINE_STEPS:
        lin = max(linear / div, _TESS_MIN_DEFLECTION)
        BRepTools.Clean_s(face.wrapped)
        BRepMesh_IncrementalMesh(face.wrapped, lin, False, 0.2, False)
        tri, loc = _face_triangulation(face)
        if tri is not None:
            return tri, loc, lin
        if lin <= _TESS_MIN_DEFLECTION:
            break
    return None, None, None


def _extract_face_triangles(tri, loc):
    """Extract (tris[N,3,3], tidx[N,3] 1-based) from an OCCT Poly_Triangulation."""
    tr = loc.Transformation()
    nb_nodes = tri.NbNodes()
    nodes = np.empty((nb_nodes, 3), dtype=np.float64)
    for i in range(1, nb_nodes + 1):
        p = tri.Node(i).Transformed(tr)
        nodes[i - 1] = (p.X(), p.Y(), p.Z())
    nb_tris = tri.NbTriangles()
    faces = np.empty((nb_tris, 3), dtype=np.int64)
    for i in range(1, nb_tris + 1):
        faces[i - 1] = tri.Triangle(i).Get()
    return nodes[faces - 1], faces


def _out_of_face_uv_mask(face, uv_points, tol_3d):
    """Return boolean mask of UV points classifying strictly outside *face*."""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepTopAdaptor import BRepTopAdaptor_FClass2d
    from OCP.TopAbs import TopAbs_OUT
    from OCP.gp import gp_Pnt2d

    uv_points = np.asarray(uv_points, dtype=np.float64).reshape(-1, 2)
    if not len(uv_points):
        return np.zeros(0, dtype=bool)
    try:
        surf = BRepAdaptor_Surface(face.wrapped, False)
        uv_tol = max(surf.UResolution(tol_3d), surf.VResolution(tol_3d), 1e-7)
        fclass = BRepTopAdaptor_FClass2d(face.wrapped, uv_tol)
    except Exception:
        return np.zeros(len(uv_points), dtype=bool)
    out = np.empty(len(uv_points), dtype=bool)
    for k, (u, v) in enumerate(uv_points.tolist()):
        out[k] = (fclass.Perform(gp_Pnt2d(u, v)) == TopAbs_OUT)
    return out


def _out_of_face_mask(face, tri, tidx, tol_3d):
    """Flag triangulation triangles whose UV centroid lies outside *face*.

    OCCT's incremental mesher can emit phantom triangles bridging across
    concave cutouts or inner wires on valid B-Rep faces.  Using a 2x-linear
    3D tolerance keeps normal chord approximations along curved arcs while
    catching genuine bridging triangles in UV space.
    """
    if not tri.HasUVNodes() or not len(tidx):
        return np.zeros(len(tidx), dtype=bool)
    nb_nodes = tri.NbNodes()
    uvs = np.empty((nb_nodes, 2), dtype=np.float64)
    for i in range(1, nb_nodes + 1):
        uv = tri.UVNode(i)
        uvs[i - 1, 0] = uv.X()
        uvs[i - 1, 1] = uv.Y()
    c_uv = uvs[tidx - 1].mean(axis=1)
    return _out_of_face_uv_mask(face, c_uv, tol_3d)


def _tessellate(solid):
    from OCP.BRep import BRep_Tool
    from OCP.BRepMesh import BRepMesh_IncrementalMesh
    from OCP.BRepTools import BRepTools

    bb = solid.BoundingBox()
    diag = float(np.linalg.norm([bb.xlen, bb.ylen, bb.zlen]))
    linear = max(diag * 2e-4, 1e-7)
    BRepMesh_IncrementalMesh(solid.wrapped, linear, False, 0.2, False)
    chunks = []
    fixed_faces = 0
    refined_faces = 0
    dropped_tris = 0
    for face in solid.Faces():
        tri, loc = _face_triangulation(face)
        if tri is None:
            tri, loc, lin = _retessellate_face(face, linear)
            if tri is None:
                raise ValueError("could not tessellate a B-Rep face")
            print(f"fidelity: re-tessellated a face at {lin:.3e} mm "
                  f"deflection (base {linear:.3e})")
        tris, tidx = _extract_face_triangles(tri, loc)
        tol_3d = max(BRep_Tool.Tolerance_s(face.wrapped), linear * 2.0, 1e-5)
        out = _out_of_face_mask(face, tri, tidx, tol_3d)
        if out.any():
            fixed_faces += 1
            best_tris, best_out = tris, out
            for div in _BRIDGE_REFINE_STEPS:
                lin = max(linear / div, _TESS_MIN_DEFLECTION)
                BRepTools.Clean_s(face.wrapped)
                BRepMesh_IncrementalMesh(face.wrapped, lin, False, 0.2, False)
                tri2, loc2 = _face_triangulation(face)
                if tri2 is None or tri2.NbTriangles() == 0:
                    continue
                tris2, tidx2 = _extract_face_triangles(tri2, loc2)
                out2 = _out_of_face_mask(face, tri2, tidx2, tol_3d)
                if out2.sum() < best_out.sum():
                    best_tris, best_out = tris2, out2
                    if not best_out.any():
                        break
            if best_tris is not tris:
                refined_faces += 1
            tris, out = best_tris, best_out
            if out.any():
                dropped_tris += int(out.sum())
                tris = tris[~out]
        if len(tris):
            chunks.append(tris)
    if fixed_faces:
        print(f"fidelity: cleaned concave-face triangulation on {fixed_faces} "
              f"face(s) (refined {refined_faces}, dropped {dropped_tris} "
              f"out-of-face triangle(s))")
    if not chunks:
        raise ValueError("solid contains no faces")
    return np.concatenate(chunks)


def _solid_body(solid):
    v, f = _mesh(_tessellate(solid))
    body = _body(v, f, volume=solid.Volume())
    # Use B-Rep topology for analytic solids: tessellation can create
    # non-manifold artifacts where distinct vertices nearly coincide.
    # Each inner wire removes one disk from its face. OCCT stores seam
    # edges once, so periodic cylinders, spheres and tori are handled too.
    faces = solid.Faces()
    inner = sum(max(0, len(face.Wires()) - 1) for face in faces)
    body["euler"] = int(len(solid.Vertices()) - len(solid.Edges())
                        + len(faces) - inner)
    shells = solid.Shells()
    body["closed"] = bool(shells and all(sh.Closed() for sh in shells)
                          and solid.isValid())
    return body


def _load_input(path):
    ext = os.path.splitext(path)[1].lower()
    if ext in (".step", ".stp"):
        import cadquery as cq
        return [_solid_body(s) for s in
                cq.importers.importStep(path).solids().vals()]
    with open(path, "rb") as fh:
        data = fh.read()
    if len(data) >= 84:
        n = struct.unpack_from("<I", data, 80)[0]
        if len(data) == 84 + 50 * n and any(b > 126 for b in data[:134]):
            dt = np.dtype([("normal", "<f4", (3,)),
                           ("vertices", "<f4", (3, 3)), ("attr", "<u2")])
            tris = np.frombuffer(data, dtype=dt, count=n, offset=84)["vertices"]
            return _split(tris)
    import trimesh
    m = trimesh.load(path, file_type="stl", process=False)
    return _split(np.asarray(m.triangles))


def _sample(body):
    v, f = body["v"], body["f"]

    def take(a):
        if len(a) <= SAMPLES:
            return a
        return a[np.linspace(0, len(a) - 1, SAMPLES, dtype=np.int64)]

    extremes = np.concatenate([v.argmin(axis=0), v.argmax(axis=0)])
    return np.concatenate([take(v), v[extremes], take(v[f].mean(axis=1))])


def _point_triangles(p, t):
    """Distances from points to corresponding triangles, vectorized."""
    a, b, c = t[..., 0, :], t[..., 1, :], t[..., 2, :]
    ab, ac = b - a, c - a
    n = np.cross(ab, ac)
    nn = np.einsum("...i,...i->...", n, n)
    ap = p - a
    plane = np.einsum("...i,...i->...", ap, n)
    safe = np.where(nn > 0, nn, 1.0)
    proj = p - (plane / safe)[..., None] * n

    def side(x, y):
        return np.einsum("...i,...i->...", np.cross(y - x, proj - x), n)

    inside = ((side(a, b) >= 0) & (side(b, c) >= 0)
              & (side(c, a) >= 0) & (nn > 0))
    best = np.where(inside, plane * plane / safe, np.inf)
    for x, y in ((a, b), (b, c), (c, a)):
        e = y - x
        ee = np.einsum("...i,...i->...", e, e)
        u = np.einsum("...i,...i->...", p - x, e) / np.where(ee > 0, ee, 1.0)
        q = x + np.clip(u, 0.0, 1.0)[..., None] * e
        best = np.minimum(best, np.sum((p - q) ** 2, axis=-1))
    return np.sqrt(best)


def _distances(points, body):
    v, f = body["v"], body["f"]
    try:
        from vtkmodules.vtkCommonCore import vtkPoints, reference
        from vtkmodules.vtkCommonDataModel import vtkCellArray, vtkPolyData
        from vtkmodules.vtkCommonDataModel import vtkStaticCellLocator
        from vtkmodules.util.numpy_support import numpy_to_vtk, numpy_to_vtkIdTypeArray
    except ImportError:
        # Exact fallback: visit triangles in chunks, bounding memory usage.
        tris = v[f]
        out = np.full(len(points), np.inf)
        step = max(1, 20000 // max(1, len(points)))
        for start in range(0, len(tris), step):
            t = tris[start:start + step]
            d = _point_triangles(points[:, None, :], t[None, :, :])
            out = np.minimum(out, d.min(axis=1))
        return out

    pts = vtkPoints()
    pts.SetData(numpy_to_vtk(np.ascontiguousarray(v, dtype=np.float64), deep=True))
    cells = vtkCellArray()
    arr = np.column_stack([np.full(len(f), 3), f]).astype(np.int64).ravel()
    cells.ImportLegacyFormat(numpy_to_vtkIdTypeArray(arr, deep=True))
    poly = vtkPolyData()
    poly.SetPoints(pts)
    poly.SetPolys(cells)
    loc = vtkStaticCellLocator()
    loc.SetDataSet(poly)
    loc.BuildLocator()
    out = np.empty(len(points), dtype=np.float64)
    cp = [0.0, 0.0, 0.0]
    cid, sub, d2 = reference(0), reference(0), reference(0.0)
    for i, p in enumerate(points.tolist()):
        loc.FindClosestPoint(p, cp, cid, sub, d2)
        out[i] = max(0.0, float(d2)) ** 0.5
    return out


def _genus(body):
    if body["closed"] and body["euler"] <= 2 and body["euler"] % 2 == 0:
        return str((2 - body["euler"]) // 2)
    return "?"


def check(input_path, solids, collector=None):
    """Print per-body diagnostics; return True only if every body matches."""
    from scipy.optimize import linear_sum_assignment

    start = time.perf_counter()
    inputs = _load_input(input_path)
    if os.path.splitext(input_path)[1].lower() not in (".step", ".stp"):
        inputs = _group_cavities(inputs)
    outputs = [_solid_body(s) for s in solids]
    ok = True
    if collector is not None:
        reasons, worst, worst_score = set(), None, None
    print(f"fidelity: input bodies={len(inputs)} output solids={len(outputs)}")
    if len(inputs) != len(outputs):
        print(f"WARNING: fidelity body-count mismatch: input={len(inputs)} "
              f"output={len(outputs)}")
        ok = False
        if collector is not None:
            reasons.add("count")
    if not inputs or not outputs:
        print("WARNING: fidelity check found no bodies to compare")
        if collector is not None:
            reasons.add("empty")
            collector.clear()
            collector.update(reasons=sorted(reasons), worst=None)
        return False

    cost = np.empty((len(inputs), len(outputs)), dtype=np.float64)
    for i, a in enumerate(inputs):
        for j, b in enumerate(outputs):
            scale = max(a["diag"], b["diag"], 1e-12)
            cost[i, j] = (np.linalg.norm(a["lo"] - b["lo"])
                          + np.linalg.norm(a["hi"] - b["hi"])
                          + np.linalg.norm(a["center"] - b["center"])) / scale
    rows, cols = linear_sum_assignment(cost)
    matched_in, matched_out = set(rows.tolist()), set(cols.tolist())

    for i, j in zip(rows.tolist(), cols.tolist()):
        a, b = inputs[i], outputs[j]
        if a["volume"] > 0:
            verr = abs(b["volume"] - a["volume"]) / a["volume"]
        else:
            verr = np.inf
        d_in = _distances(_sample(a), b)
        d_out = _distances(_sample(b), a)
        dev = float(max(d_in.max(), d_out.max()))
        limit = max(MIN_DEVIATION_ABS, MAX_DEVIATION_REL * a["diag"])
        issues = []
        if not np.isfinite(verr) or verr > MAX_VOLUME_ERROR:
            issues.append(f"volume error {verr * 100:.3f}% > "
                          f"{MAX_VOLUME_ERROR * 100:.3f}%")
            if collector is not None:
                reasons.add("volume")
        topo = a["euler"] == b["euler"] and a["closed"] == b["closed"]
        if not topo:
            issues.append(f"topology mismatch Euler {a['euler']} -> {b['euler']}, "
                          f"closed {a['closed']} -> {b['closed']}")
            if collector is not None:
                reasons.add("topology")
        if not b["closed"]:
            issues.append("output surface is not closed/manifold")
            if collector is not None:
                reasons.add("manifold")
        if not np.isfinite(dev) or dev > limit:
            issues.append(f"surface deviation {dev:.4f} mm > {limit:.4f} mm")
            if collector is not None:
                reasons.add("deviation")
        if collector is not None and issues:
            # Worst failing body: largest normalized volume or deviation error.
            score = max(float(verr) / MAX_VOLUME_ERROR, dev / limit)
            if not np.isfinite(score):
                score = float("inf")
            if worst is None or score > worst_score:
                worst_score = score
                worst = dict(volume_error=float(verr), deviation=dev, limit=float(limit),
                             euler_in=a["euler"], euler_out=b["euler"])
        status = "FAIL" if issues else "PASS"
        print(f"fidelity: body {i} -> solid {j}: {status} "
              f"volume={a['volume']:.4f} -> {b['volume']:.4f} mm3 "
              f"(error {verr * 100:.3f}%) "
              f"Euler={a['euler']} -> {b['euler']} "
              f"genus={_genus(a)} -> {_genus(b)} "
              f"topology={'match' if topo else 'MISMATCH'} "
              f"deviation max={dev:.4f} mm "
              f"(in->out {d_in.max():.4f}, out->in {d_out.max():.4f}, "
              f"limit {limit:.4f})")
        for issue in issues:
            print(f"WARNING: fidelity body {i}: {issue}")
        if issues:
            ok = False

    for i in range(len(inputs)):
        if i not in matched_in:
            a = inputs[i]
            print(f"WARNING: fidelity body {i}: no matching output solid "
                  f"(input volume={a['volume']:.4f} mm3, Euler={a['euler']})")
    for j in range(len(outputs)):
        if j not in matched_out:
            b = outputs[j]
            print(f"WARNING: fidelity solid {j}: extra output solid "
                  f"(output volume={b['volume']:.4f} mm3, Euler={b['euler']})")
    print(f"fidelity: {'PASS' if ok else 'FAIL'} "
          f"({time.perf_counter() - start:.3f} s)")
    if collector is not None:
        collector.clear()
        collector.update(reasons=sorted(reasons), worst=worst)
    return ok


def unfilled_volume_message(input_volume, output_volume, stage="final output",
                            sector_count=0, input_bodies=None,
                            output_solids=None, topology=None):
    """Describe a net volume deficit beyond the existing fidelity tolerance.

    This is diagnostic only. The value is the difference between total input
    and output volumes, not a boolean measurement of individual missing regions.
    """
    import math

    a, b = float(input_volume), float(output_volume)
    if not (math.isfinite(a) and math.isfinite(b)) or a <= 0 or b < 0:
        return None
    missing = a - b
    if missing <= 0 or missing / a <= MAX_VOLUME_ERROR:
        return None
    msg = (f"WARNING: unfilled volume ({stage}): {missing:.4f} mm3 "
           f"({100.0 * missing / a:.3f}% of input); "
           f"input={a:.4f} mm3 output={b:.4f} mm3")
    if output_solids is not None:
        if input_bodies is not None:
            msg += f"; input bodies={input_bodies} output solids={output_solids}"
            if input_bodies != output_solids:
                msg += " (residual topology gap: body-count mismatch)"
        else:
            msg += f"; output solids={output_solids}"
    if topology:
        msg += f"; {topology}"
    if sector_count:
        msg += (f"; {sector_count} sector/arc prism(s): possible missing "
                "flat-block/concave-fill region bounded by walls and interfaces "
                "with arc/sector prisms")
    else:
        msg += "; output contains less material than the input"
    return msg + ". No additional fill applied."


def count_sector_prisms(solids):
    """Count standalone partial-cylinder prisms with two radial side faces."""
    import math
    from OCP.BRepAdaptor import BRepAdaptor_Surface

    count = 0
    for solid in solids:
        faces = solid.Faces()
        kinds = [f.geomType() for f in faces]
        if len(faces) != 5 or kinds.count("CYLINDER") != 1 or kinds.count("PLANE") != 4:
            continue
        cyl = faces[kinds.index("CYLINDER")]
        surf = BRepAdaptor_Surface(cyl.wrapped)
        span = abs(surf.LastUParameter() - surf.FirstUParameter())
        if not 0.0 < span < 2.0 * math.pi - 1e-3:
            continue
        cylinder = surf.Cylinder()
        loc, axis = cylinder.Location(), cylinder.Axis().Direction()
        origin = np.array([loc.X(), loc.Y(), loc.Z()])
        direction = np.array([axis.X(), axis.Y(), axis.Z()])
        radial = 0
        for face in faces:
            if face.geomType() != "PLANE":
                continue
            plane = BRepAdaptor_Surface(face.wrapped).Plane()
            n = plane.Axis().Direction()
            normal = np.array([n.X(), n.Y(), n.Z()])
            q = plane.Location()
            point = np.array([q.X(), q.Y(), q.Z()])
            if (abs(float(np.dot(normal, direction))) < 1e-5
                    and abs(float(np.dot(normal, origin - point))) < 1e-4):
                radial += 1
        if radial == 2:
            count += 1
    return count


def final_unfilled_volume_message(input_path, solids):
    """Build the diagnostic for the retained output of a failed fidelity run."""
    inputs = _load_input(input_path)
    if os.path.splitext(input_path)[1].lower() not in (".step", ".stp"):
        inputs = _group_cavities(inputs)
    a = sum(body["volume"] for body in inputs)
    b = sum(solid.Volume() for solid in solids)
    # Avoid surface inspection when there is no material deficit.
    if unfilled_volume_message(a, b) is None:
        return None
    topology = None
    if len(inputs) == 1 and len(solids) == 1:
        out = _solid_body(solids[0])
        inp = inputs[0]
        if inp["euler"] != out["euler"] or inp["closed"] != out["closed"]:
            topology = (f"residual topology gap: Euler {inp['euler']} -> "
                        f"{out['euler']}, closed {inp['closed']} -> {out['closed']}")
    return unfilled_volume_message(
        a, b, stage="final output", sector_count=count_sector_prisms(solids),
        input_bodies=len(inputs), output_solids=len(solids), topology=topology)
