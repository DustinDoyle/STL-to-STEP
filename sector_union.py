"""Coplanar sector-union fill for flat-block / concave-fill gaps (option c).

The additive reconstruction builds one prism per cylinder patch.  When a
part is an extrusion whose profile is made of circular sectors joined by a
flat block (e.g. R10 quarter-disc + 5x5 square + R5 quarter-disc), the
sector prisms are recovered but the flat block is not: it is bounded by two
real walls and by internal interfaces with the sector prisms, and those
interfaces are not boundary faces of the part, so no plane-only box rule
can emit it.

This pass looks for that situation using only detected geometry:

* sector prisms (partial cylinders) sharing one extrusion axis and span;
* their radial planar faces (planes containing the cylinder axis);
* detected planar side walls from the mesh plane segmentation (planes
  parallel to the axis), excluding tessellation chords of the sectors.

The radial lines and wall lines are arranged in the cross-section plane.
Every bounded cell of that arrangement is a convex polygon.  A cell is a
missing flat block when it lies inside the input mesh, outside every
recovered solid, and has at least one edge on a sector radial line.  Such
cells are extruded over the sectors' axial span and boolean-unioned with
the solids; coplanar faces are merged with ShapeUpgrade_UnifySameDomain.

The union replaces the sector-only result only if it is one valid manifold
solid, has no B-spline surfaces, matches the input mesh Euler number, and
improves both the volume error and the maximum surface deviation.
Otherwise the sector-only result is kept unchanged and the existing
unfilled-volume report remains the fallback.

Set CADREV_SECTOR_UNION=0 to disable the pass.
"""
import os

import numpy as np

AXIS_TOL = 1e-4          # |n . axis| below this: plane parallel to axis
PLANE_TOL = 0.05         # mm, coplanar tolerance
ANGLE_TOL = 2e-3         # parallel-normal tolerance (1 - |cos|)
MIN_CELL_AREA = 1e-3     # mm^2


def enabled():
    return os.environ.get("CADREV_SECTOR_UNION", "1").strip().lower() not in (
        "0", "off", "false", "no")


def _canon(n, d):
    n = np.asarray(n, float)
    ln = np.linalg.norm(n)
    n = n / ln
    d = float(d) / ln
    for c in n:
        if abs(c) > 1e-9:
            if c < 0:
                n, d = -n, -d
            break
    return n, d


def _same_line(a, b, tol=PLANE_TOL):
    dot = float(a["n"] @ b["n"])
    if abs(abs(dot) - 1.0) > ANGLE_TOL:
        return False
    sign = 1.0 if dot > 0 else -1.0
    return abs(a["d"] - sign * b["d"]) <= tol


def _plane_of_face(face):
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    pl = BRepAdaptor_Surface(face.wrapped).Plane()
    nn = pl.Axis().Direction()
    q = pl.Location()
    return (np.array([nn.X(), nn.Y(), nn.Z()]),
            np.array([q.X(), q.Y(), q.Z()]))


def _verts(shape):
    return np.array([[v.X, v.Y, v.Z] for v in shape.Vertices()], float)


def _sector_info(solid):
    """Axis/origin/radius/axial span if solid is a sector prism, else None."""
    import math
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    faces = solid.Faces()
    kinds = [f.geomType() for f in faces]
    if kinds.count("CYLINDER") != 1 or any(k not in ("PLANE", "CYLINDER") for k in kinds):
        return None
    cyl = faces[kinds.index("CYLINDER")]
    surf = BRepAdaptor_Surface(cyl.wrapped)
    span = abs(surf.LastUParameter() - surf.FirstUParameter())
    if not 0.0 < span < 2.0 * math.pi - 1e-3:
        return None
    c = surf.Cylinder()
    loc, axd = c.Location(), c.Axis().Direction()
    axis = np.array([axd.X(), axd.Y(), axd.Z()])
    axis /= np.linalg.norm(axis)
    origin = np.array([loc.X(), loc.Y(), loc.Z()])
    t = _verts(solid) @ axis
    return dict(axis=axis, origin=origin, radius=float(c.Radius()),
                t0=float(t.min()), t1=float(t.max()), solid=solid)


def _points_in_mesh(points, tris):
    """Ray-parity point-in-mesh test (no rtree dependency)."""
    pts = np.atleast_2d(np.asarray(points, float))
    direction = np.array([0.3713907, 0.5570860, 0.7427813])
    direction /= np.linalg.norm(direction)
    a = tris[:, 0]
    e1 = tris[:, 1] - a
    e2 = tris[:, 2] - a
    pvec = np.cross(direction, e2)
    det = np.einsum("ij,ij->i", e1, pvec)
    ok = np.abs(det) > 1e-14
    inv = np.where(ok, 1.0 / np.where(ok, det, 1.0), 0.0)
    out = np.zeros(len(pts), bool)
    for i, p in enumerate(pts):
        tv = p - a
        u = np.einsum("ij,ij->i", tv, pvec) * inv
        qv = np.cross(tv, e1)
        v = (qv @ direction) * inv
        t = np.einsum("ij,ij->i", qv, e2) * inv
        hit = ok & (u >= -1e-12) & (v >= -1e-12) & (u + v <= 1 + 1e-12) & (t > 1e-9)
        out[i] = (int(hit.sum()) % 2) == 1
    return out


def _inside_solid(solid, p, tol=1e-6):
    from OCP.BRepClass3d import BRepClass3d_SolidClassifier
    from OCP.gp import gp_Pnt
    from OCP.TopAbs import TopAbs_State
    cl = BRepClass3d_SolidClassifier(solid.wrapped, gp_Pnt(*map(float, p)), tol)
    return cl.State() == TopAbs_State.TopAbs_IN


def _arrangement_cells(lines):
    """Bounded convex cells of an arrangement of 2D lines.

    Returns list of (polygon vertices CCW, set of line indices on boundary).
    """
    n = len(lines)
    verts = []
    for i in range(n):
        for j in range(i + 1, n):
            A = np.array([lines[i]["n"], lines[j]["n"]])
            if abs(np.linalg.det(A)) < 1e-9:
                continue
            p = np.linalg.solve(A, [lines[i]["d"], lines[j]["d"]])
            if not any(np.linalg.norm(p - q) < 1e-7 for q in verts):
                verts.append(p)
    if len(verts) < 3:
        return []
    verts = np.array(verts)
    hedges = []
    for li, L in enumerate(lines):
        dirn = np.array([-L["n"][1], L["n"][0]])
        on = [k for k in range(len(verts))
              if abs(float(verts[k] @ L["n"]) - L["d"]) < 1e-6]
        on.sort(key=lambda k: float(verts[k] @ dirn))
        for a, b in zip(on[:-1], on[1:]):
            hedges.append((a, b, li))
            hedges.append((b, a, li))
    out_edges = {}
    for hi, (a, b, li) in enumerate(hedges):
        out_edges.setdefault(a, []).append(hi)
    twin = {}
    for hi, (a, b, li) in enumerate(hedges):
        for hj, (c, e, lj) in enumerate(hedges):
            if c == b and e == a and lj == li:
                twin[hi] = hj
    # rotational order (CCW) of outgoing half-edges at each vertex
    order_index = {}
    for v, hs in out_edges.items():
        hs_sorted = sorted(hs, key=lambda hi: np.arctan2(
            *(verts[hedges[hi][1]] - verts[v])[::-1]))
        for k, hi in enumerate(hs_sorted):
            order_index[hi] = (hs_sorted, k)
    visited = set()
    cells = []
    for start in range(len(hedges)):
        if start in visited:
            continue
        cyc = []
        h = start
        while h not in visited:
            visited.add(h)
            cyc.append(h)
            t = twin[h]
            hs_sorted, k = order_index[t]
            # clockwise neighbour of the twin keeps the face on the left
            h = hs_sorted[(k - 1) % len(hs_sorted)]
            if len(cyc) > len(hedges) + 1:
                break
        if h != start or len(cyc) < 3:
            continue
        poly = np.array([verts[hedges[k][0]] for k in cyc])
        area = 0.5 * float(np.sum(poly[:, 0] * np.roll(poly[:, 1], -1)
                                  - poly[:, 1] * np.roll(poly[:, 0], -1)))
        if area <= MIN_CELL_AREA:
            continue  # clockwise cycle = unbounded face, or degenerate
        cells.append((poly, {hedges[k][2] for k in cyc}))
    uniq, seen = [], set()
    for poly, ls in cells:
        key = tuple(sorted((round(float(x), 6), round(float(y), 6)) for x, y in poly))
        if key in seen:
            continue
        seen.add(key)
        uniq.append((poly, ls))
    return uniq


def _extrude(poly2, e1, e2, axis, t0, t1):
    import cadquery as cq
    pts = [cq.Vector(*(p[0] * e1 + p[1] * e2 + t0 * axis)) for p in poly2]
    wire = cq.Wire.makePolygon(pts, close=True)
    face = cq.Face.makeFromWires(wire)
    from OCP.BRepPrimAPI import BRepPrimAPI_MakePrism
    from OCP.gp import gp_Vec
    v = axis * (t1 - t0)
    prism = BRepPrimAPI_MakePrism(face.wrapped, gp_Vec(*map(float, v)))
    return cq.Solid(prism.Shape())


def _fuzzy_fuse(pieces, tol):
    """Boolean union with a small fuzzy tolerance so nearly coincident
    sector interfaces (tessellation-fit noise) merge cleanly."""
    import cadquery as cq
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Fuse
    from OCP.TopTools import TopTools_ListOfShape
    if len(pieces) == 1:
        return pieces[0]
    args = TopTools_ListOfShape()
    tools = TopTools_ListOfShape()
    args.Append(pieces[0].wrapped)
    for q in pieces[1:]:
        tools.Append(q.wrapped)
    op = BRepAlgoAPI_Fuse()
    op.SetArguments(args)
    op.SetTools(tools)
    op.SetFuzzyValue(tol)
    op.Build()
    return cq.Shape.cast(op.Shape())


def _unify(shape):
    from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain
    import cadquery as cq
    up = ShapeUpgrade_UnifySameDomain(shape.wrapped, True, True, False)
    up.Build()
    return cq.Shape.cast(up.Shape())


def _metrics(input_path, solids):
    """Volume error, max deviation (both directions), Euler."""
    import fidelity
    inputs = fidelity._load_input(input_path)
    if os.path.splitext(input_path)[1].lower() not in (".step", ".stp"):
        inputs = fidelity._group_cavities(inputs)
    vin = sum(b["volume"] for b in inputs)
    vout = sum(s.Volume() for s in solids)
    out_bodies = [fidelity._solid_body(s) for s in solids]
    d_in_out = d_out_in = 0.0
    for b in inputs:
        pts = fidelity._sample(b)
        d = np.min([fidelity._distances(pts, ob) for ob in out_bodies], axis=0)
        d_in_out = max(d_in_out, float(d.max()))
    for ob in out_bodies:
        pts = fidelity._sample(ob)
        d = np.min([fidelity._distances(pts, b) for b in inputs], axis=0)
        d_out_in = max(d_out_in, float(d.max()))
    return dict(vol_err=abs(vout - vin) / vin if vin else float("inf"),
                dev=max(d_in_out, d_out_in), d_in_out=d_in_out, d_out_in=d_out_in,
                n_in=len(inputs),
                euler_in=inputs[0]["euler"] if len(inputs) == 1 else None,
                euler_out=[ob["euler"] for ob in out_bodies], vin=vin, vout=vout)


def fill_sector_gaps(solids, patches):
    """Try to fill flat-block gaps between sector prisms.

    Returns (solids, filled); filled is True only if a union was accepted.
    """
    if not enabled() or len(solids) < 1:
        return solids, False
    try:
        return _fill(solids, patches)
    except Exception as exc:  # never break the additive path
        print(f"  sector-union fill: skipped ({type(exc).__name__}: {exc})")
        return solids, False


def _fill(solids, patches):
    from OCP.BRepCheck import BRepCheck_Analyzer
    import reconstruct

    sectors = [info for info in (_sector_info(s) for s in solids) if info is not None]
    if not sectors:
        return solids, False
    sources = sorted({p.get("_source") for p in patches if p.get("_source")}, key=str)
    if len(sources) != 1 or not os.path.isfile(sources[0]):
        return solids, False
    src = sources[0]

    axis = sectors[0]["axis"]
    if any(abs(abs(float(s["axis"] @ axis)) - 1) > 1e-6 for s in sectors):
        return solids, False
    t0, t1 = sectors[0]["t0"], sectors[0]["t1"]
    span_tol = max(PLANE_TOL, 1e-3 * (t1 - t0))
    if any(abs(s["t0"] - t0) > span_tol or abs(s["t1"] - t1) > span_tol for s in sectors):
        return solids, False

    from hinge import perp_basis
    e1, e2 = perp_basis(axis)

    def to2(p):
        p = np.asarray(p, float)
        return np.array([p @ e1, p @ e2])

    lines = []
    radial_lines = []
    for s in sectors:
        for f in s["solid"].Faces():
            if f.geomType() != "PLANE":
                continue
            n, q = _plane_of_face(f)
            if abs(float(n @ axis)) > AXIS_TOL:
                continue
            if abs(float((s["origin"] - q) @ n)) > 1e-3:
                continue
            n2, d = _canon([n @ e1, n @ e2], float(q @ n))
            L = dict(n=n2, d=d, kind="radial")
            if not any(_same_line(L, R) for R in radial_lines):
                radial_lines.append(L)
                lines.append(L)
    if not radial_lines:
        return solids, False

    import trimesh
    tris = np.asarray(trimesh.load(src, force="mesh").triangles, float)
    if len(tris) == 0:
        return solids, False

    n_walls = 0
    for p in patches:
        if p.get("type") != "plane":
            continue
        n = np.asarray(p["normal"], float)
        if abs(float(n @ axis)) > 1e-3:
            continue
        ids = list(p.get("face_ids") or [])
        if not ids or max(ids) >= len(tris):
            continue
        verts = tris[ids].reshape(-1, 3)
        chord = False
        for s in sectors:
            a = s["axis"]
            rel = verts - s["origin"]
            rad = np.linalg.norm(rel - np.outer(rel @ a, a), axis=1)
            if np.all(np.abs(rad - s["radius"]) <= max(1e-3, 0.01 * s["radius"])):
                chord = True
                break
        if chord:
            continue
        nn = n / np.linalg.norm(n)
        n2, d = _canon([nn @ e1, nn @ e2], float(np.mean(verts @ nn)))
        W = dict(n=n2, d=d, kind="wall", wall=True)
        merged = False
        for L in lines:
            if _same_line(W, L):
                L["wall"] = True
                merged = True
        if not merged:
            lines.append(W)
        n_walls += 1
    # Policy key: at least one sector radial face coplanar with a detected wall.
    if n_walls == 0 or not any(L.get("wall") for L in radial_lines):
        return solids, False

    cells = _arrangement_cells(lines)
    fills = []
    tm = 0.5 * (t0 + t1)
    for poly, ls in cells:
        c2 = poly.mean(axis=0)
        p3 = c2[0] * e1 + c2[1] * e2 + tm * axis
        if any(_inside_solid(s, p3) for s in solids):
            continue
        if not bool(_points_in_mesh([p3], tris)[0]):
            continue
        if not any(lines[i]["kind"] == "radial" for i in ls):
            continue
        fills.append(poly)
    if not fills:
        return solids, False

    pieces = list(solids) + [_extrude(poly, e1, e2, axis, t0, t1) for poly in fills]
    fused = _fuzzy_fuse(pieces, 1e-4)
    fused = _unify(fused)
    cand = list(fused.Solids())
    if len(cand) != 1:
        print(f"  sector-union fill: rejected (union has {len(cand)} solids); "
              "keeping sector-only output")
        return solids, False
    cand_solid = cand[0]
    if (not BRepCheck_Analyzer(cand_solid.wrapped).IsValid()
            or reconstruct.check_manifold(cand_solid) != 0):
        print("  sector-union fill: rejected (union not a valid manifold solid); "
              "keeping sector-only output")
        return solids, False
    if any(f.geomType() in ("BSPLINE", "BEZIER") for f in cand_solid.Faces()):
        print("  sector-union fill: rejected (non-analytic surface); "
              "keeping sector-only output")
        return solids, False

    before = _metrics(src, solids)
    after = _metrics(src, [cand_solid])
    ok = (after["vol_err"] < before["vol_err"] and after["dev"] < before["dev"]
          and after["n_in"] == 1 and after["euler_out"] == [after["euler_in"]])
    if not ok:
        print("  sector-union fill: rejected (no improvement or topology mismatch: "
              f"vol err {100 * before['vol_err']:.3f}% -> {100 * after['vol_err']:.3f}%, "
              f"max dev {before['dev']:.4f} -> {after['dev']:.4f} mm, "
              f"Euler {after['euler_in']} -> {after['euler_out']}); "
              "keeping sector-only output")
        return solids, False
    print(f"  sector-union fill: accepted {len(fills)} flat-block cell(s) bounded by "
          f"sector radial faces and detected walls; solids {len(solids)} -> 1; "
          f"volume error {100 * before['vol_err']:.3f}% -> {100 * after['vol_err']:.3f}%, "
          f"max deviation {before['dev']:.4f} -> {after['dev']:.4f} mm")
    return [cand_solid], True
