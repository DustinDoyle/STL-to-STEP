"""Chamfer simplification for --skip-chamfers (post-process on the written STEP).

The faithful reconstruction is produced first.  This module then looks at the
resulting B-Rep solids and removes simple convex edge chamfers:

* planar chamfer strips on prismatic parts: a planar face bounded on its two
  long sides by two larger planar support faces whose outward normals differ
  by about 60-135 degrees, with both long edges convex, and whose width is
  small compared with both supports;
* planar corner chamfer facets whose neighbours are all such chamfer strips;
* conical rim chamfers on revolved parts: a short convex cone between an
  external coaxial cylinder and a planar end face perpendicular to the axis,
  where the radius shrinks toward the end face.

Countersinks and hole-mouth cones (radius grows toward the face), concave
chamfers, tapers, cones and structural angled faces (wedges, polygon sides)
are kept.  Removal uses OCC defeaturing, which extends the neighbouring faces
to their sharp intersection.
"""

import math

import numpy as np

LEVELS = ("off", "low", "med", "high")

# Planar chamfer strip limits (Low).
_SUPPORT_ANGLE_MIN_DEG = 60.0
_SUPPORT_ANGLE_MAX_DEG = 135.0
_MAX_AREA_RATIO = 0.6
_PARALLEL_TOL = 0.02
_CONVEX_MIN = 0.05


def normalize_skip_chamfers(value):
    """Map a --skip-chamfers setting to "off", "low", "med" or "high".

    False/None -> off, True -> low, strings off/low/med/medium/high are
    accepted case-insensitively.  Med and High currently behave like Low.
    """
    if value is None or value is False:
        return "off"
    if value is True:
        return "low"
    if isinstance(value, str):
        level = value.strip().lower()
        if level == "medium":
            level = "med"
        if level in LEVELS:
            return level
    raise ValueError(f"invalid skip-chamfers level: {value!r}")


def _unit(v):
    n = float(np.linalg.norm(v))
    return v / n if n > 1e-12 else v


def _oriented_normal(face, pnt):
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepLProp import BRepLProp_SLProps
    from OCP.ShapeAnalysis import ShapeAnalysis_Surface
    from OCP.TopAbs import TopAbs_REVERSED

    ad = BRepAdaptor_Surface(getattr(face, "wrapped", face))
    uv = ShapeAnalysis_Surface(ad.Surface().Surface()).ValueOfUV(pnt, 1e-6)
    pr = BRepLProp_SLProps(ad, uv.X(), uv.Y(), 1, 1e-6)
    if not pr.IsNormalDefined():
        return None
    n = pr.Normal()
    v = np.array([n.X(), n.Y(), n.Z()], float)
    if getattr(face, "wrapped", face).Orientation() == TopAbs_REVERSED:
        v = -v
    return _unit(v)


def _edge_records(solid):
    """-> list of dicts: edge, faces (indices), convexity sign, length, dir."""
    import cadquery as cq
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_REVERSED
    from OCP.TopExp import TopExp, TopExp_Explorer
    from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape
    from OCP.TopoDS import TopoDS

    faces = solid.Faces()

    def fid(fs):
        for i, f in enumerate(faces):
            if f.wrapped.IsSame(fs):
                return i
        return None

    m = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(solid.wrapped, TopAbs_EDGE, TopAbs_FACE, m)
    out = []
    for k in range(1, m.Extent() + 1):
        e = TopoDS.Edge_s(m.FindKey(k))
        adj = list(m.FindFromIndex(k))
        if len(adj) != 2:
            continue
        f1 = TopoDS.Face_s(adj[0])
        f2 = TopoDS.Face_s(adj[1])
        c = BRepAdaptor_Curve(e)
        u = 0.5 * (c.FirstParameter() + c.LastParameter())
        p = c.Value(u)
        t = c.DN(u, 1)
        d = _unit(np.array([t.X(), t.Y(), t.Z()], float))
        i, j = fid(f1), fid(f2)
        if i is None or j is None or i == j:
            out.append({"faces": (i, j), "sign": 0.0, "len": cq.Edge(e).Length(),
                        "dir": d, "p": np.array([p.X(), p.Y(), p.Z()])})
            continue
        e1 = None
        ex = TopExp_Explorer(f1, TopAbs_EDGE)
        while ex.More():
            if ex.Current().IsSame(e):
                e1 = TopoDS.Edge_s(ex.Current())
                break
            ex.Next()
        tv = d.copy()
        if e1 is not None and e1.Orientation() == TopAbs_REVERSED:
            tv = -tv
        n1 = _oriented_normal(f1, p)
        n2 = _oriented_normal(f2, p)
        sign = 0.0 if n1 is None or n2 is None else float(np.dot(tv, np.cross(n1, n2)))
        out.append({"faces": (i, j), "sign": sign, "len": cq.Edge(e).Length(),
                    "dir": d, "p": np.array([p.X(), p.Y(), p.Z()])})
    return faces, out


def _face_normal(face):
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.TopAbs import TopAbs_REVERSED

    ad = BRepAdaptor_Surface(face.wrapped)
    u = 0.5 * (ad.FirstUParameter() + ad.LastUParameter())
    v = 0.5 * (ad.FirstVParameter() + ad.LastVParameter())
    from OCP.gp import gp_Pnt, gp_Vec
    p = gp_Pnt()
    du = gp_Vec()
    dv = gp_Vec()
    ad.D1(u, v, p, du, dv)
    n = np.cross([du.X(), du.Y(), du.Z()], [dv.X(), dv.Y(), dv.Z()])
    if getattr(face, "wrapped", face).Orientation() == TopAbs_REVERSED:
        n = -n
    return _unit(n), np.array([p.X(), p.Y(), p.Z()])


def _plane_info(face):
    if face.geomType() != "PLANE":
        return None
    return _face_normal(face)


def _angle_deg(a, b):
    return math.degrees(math.acos(float(np.clip(np.dot(a, b), -1.0, 1.0))))


def find_chamfer_faces(solid):
    """-> (indices of chamfer faces, notes)."""
    faces, edges = _edge_records(solid)
    n = len(faces)
    nbrs = {i: [] for i in range(n)}
    for e in edges:
        i, j = e["faces"]
        if i is None or j is None or i == j:
            continue
        nbrs[i].append((j, e))
        nbrs[j].append((i, e))

    strips = set()
    for ci, c in enumerate(faces):
        if c.geomType() != "PLANE":
            continue
        nc, _ = _plane_info(c)
        cand = []
        for j, e in nbrs[ci]:
            if faces[j].geomType() != "PLANE":
                continue
            cand.append((j, e))
        found = False
        for a_i in range(len(cand)):
            for b_i in range(a_i + 1, len(cand)):
                ja, ea = cand[a_i]
                jb, eb = cand[b_i]
                if ja == jb:
                    continue
                if ea["sign"] < _CONVEX_MIN or eb["sign"] < _CONVEX_MIN:
                    continue
                na, _ = _plane_info(faces[ja])
                nb, _ = _plane_info(faces[jb])
                ang = _angle_deg(na, nb)
                if not (_SUPPORT_ANGLE_MIN_DEG <= ang <= _SUPPORT_ANGLE_MAX_DEG):
                    continue
                d = np.cross(na, nb)
                if np.linalg.norm(d) < 1e-9:
                    continue
                d = _unit(d)
                if (abs(abs(float(np.dot(ea["dir"], d))) - 1.0) > _PARALLEL_TOL
                        or abs(abs(float(np.dot(eb["dir"], d))) - 1.0) > _PARALLEL_TOL):
                    continue
                # The chamfer normal must lie between the two support normals.
                if float(np.dot(nc, na)) < 0.2 or float(np.dot(nc, nb)) < 0.2:
                    continue
                if c.Area() > _MAX_AREA_RATIO * min(faces[ja].Area(), faces[jb].Area()):
                    continue
                # Width across the strip must be small relative to its length.
                width = c.Area() / max(ea["len"], eb["len"], 1e-9)
                if width > 0.5 * max(ea["len"], eb["len"]):
                    continue
                found = True
                break
            if found:
                break
        if found:
            strips.add(ci)

    corners = set()
    for ci, c in enumerate(faces):
        if ci in strips or c.geomType() != "PLANE":
            continue
        ns = nbrs[ci]
        if len(ns) != 3:
            continue
        if all(j in strips and e["sign"] >= _CONVEX_MIN for j, e in ns):
            if c.Area() < min(faces[j].Area() for j, _ in ns):
                corners.add(ci)

    cones = set()
    for ci, c in enumerate(faces):
        if c.geomType() != "CONE":
            continue
        if _is_rim_chamfer_cone(c, ci, faces, nbrs):
            cones.add(ci)
    return sorted(strips | corners | cones), {
        "strips": len(strips), "corners": len(corners), "cones": len(cones)}


def _axis_coord(face):
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    ad = BRepAdaptor_Surface(face.wrapped)
    if face.geomType() == "CYLINDER":
        ax = ad.Cylinder().Axis()
    elif face.geomType() == "CONE":
        ax = ad.Cone().Axis()
    else:
        return None
    d = _unit(np.array(ax.Direction().Coord(), float))
    o = np.array(ax.Location().Coord(), float)
    return d, o


def _radius_at(face, p):
    info = _axis_coord(face)
    if info is None:
        return None
    d, o = info
    v = p - o
    return float(np.linalg.norm(v - np.dot(v, d) * d))


def _is_rim_chamfer_cone(c, ci, faces, nbrs):
    from OCP.BRepAdaptor import BRepAdaptor_Surface

    info = _axis_coord(c)
    if info is None:
        return False
    d, o = info
    semi = abs(math.degrees(BRepAdaptor_Surface(c.wrapped).Cone().SemiAngle()))
    if not (15.0 <= semi <= 75.0):
        return False
    neigh = [(j, e) for j, e in nbrs[ci] if j != ci]
    if len(neigh) != 2:
        return False
    if any(e["sign"] < _CONVEX_MIN for _, e in neigh):
        return False
    cyl = [(j, e) for j, e in neigh if faces[j].geomType() == "CYLINDER"]
    pln = [(j, e) for j, e in neigh if faces[j].geomType() == "PLANE"]
    if len(cyl) != 1 or len(pln) != 1:
        return False
    jc, ec = cyl[0]
    jp, ep = pln[0]
    dc, oc = _axis_coord(faces[jc])
    if abs(abs(float(np.dot(dc, d))) - 1.0) > 1e-4:
        return False
    # coaxial
    v = oc - o
    if np.linalg.norm(v - np.dot(v, d) * d) > 1e-3:
        return False
    npn, _ = _plane_info(faces[jp])
    if abs(abs(float(np.dot(npn, d))) - 1.0) > 1e-4:
        return False
    # External cylinder: outward normal points away from the axis.
    nn, pc = _face_normal(faces[jc])
    radial = pc - oc - np.dot(pc - oc, dc) * dc
    if float(np.dot(nn, radial)) <= 0:
        return False
    r_cyl = _radius_at(c, ec["p"])
    r_end = _radius_at(c, ep["p"])
    if r_cyl is None or r_end is None:
        return False
    # Rim chamfer: radius shrinks toward the end face.  Countersinks grow.
    if not (r_end < r_cyl - 1e-6):
        return False
    # Short chamfer compared with the cylinder it sits on.
    bb = faces[jc].BoundingBox()
    cyl_len = abs(float(np.dot(np.array([bb.xlen, bb.ylen, bb.zlen]), np.abs(dc))))
    cone_len = abs(float(np.dot(ec["p"] - ep["p"], d)))
    if cyl_len > 0 and cone_len > 0.5 * cyl_len:
        return False
    return True


def _defeature(solid, ids):
    import cadquery as cq
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Defeaturing

    faces = solid.Faces()
    d = BRepAlgoAPI_Defeaturing()
    d.SetShape(solid.wrapped)
    for i in ids:
        d.AddFaceToRemove(faces[i].wrapped)
    d.Build()
    if not d.IsDone():
        return None
    sols = cq.Shape.cast(d.Shape()).Solids()
    if len(sols) != 1:
        return None
    return sols[0]


def simplify_solid(solid):
    """-> (solid, counts dict).  Returns the input solid when nothing qualifies."""
    ids, counts = find_chamfer_faces(solid)
    if not ids:
        return solid, counts
    res = _defeature(solid, ids)
    if res is None:
        counts["failed"] = True
        return solid, counts
    counts["removed"] = len(ids)
    return res, counts
