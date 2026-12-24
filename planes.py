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


def face_bbox(f):
    """OCP-level bounding box of a face -> (xmin,ymin,zmin,xmax,ymax,zmax)."""
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib
    b = Bnd_Box()
    fn = getattr(BRepBndLib, "Add_s", None) or getattr(BRepBndLib, "Add")
    fn(f.wrapped, b)
    return b.Get()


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


def plane_patches(path, offset_tol=0.05, min_faces=1):
    """Group faces by canonical normal, cluster plane offsets -> patch dicts.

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
        faces = stl_io.load_faces(path)
        f2s = [-1] * len(faces)          # STL meshes carry no solids
    else:
        import cadquery as cq
        # ONE import: face_solid_index matches faces by TShape identity, so
        # the faces and the solid map must come from the same shape object.
        s = cq.importers.importStep(path)
        faces = s.faces().vals()
        f2s = face_solid_index(s, faces)
    groups = defaultdict(list)
    for i, f in enumerate(faces):
        try:
            n = f.normalAt()
            groups[canon((n.x, n.y, n.z))].append((i, f, (n.x, n.y, n.z)))
        except Exception:
            groups[("ERR",)].append((i, f, (0.0, 0.0, 0.0)))

    patches = []
    for nrm, fl in groups.items():
        if nrm == ("ERR",):
            continue
        # per-face offset o = n_canon.c (canonical normal, so patch's
        # (normal, offset) pair is self-consistent: n.x == offset on-plane),
        # sorted then greedy-chained into clusters
        offs = []
        for i, f, _n in fl:
            c = f.Center()
            offs.append((float(nrm[0] * c.x + nrm[1] * c.y + nrm[2] * c.z), i, f))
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
                area = sum(val(f.Area) for _, _, f in sub)
                bb = [min(face_bbox(f)[k] for _, _, f in sub) for k in range(3)] + \
                     [max(face_bbox(f)[k] for _, _, f in sub) for k in range(3, 6)]
                patches.append({
                    "type": "plane",
                    "solid": int(sid),
                    "normal": [float(x) for x in nrm],
                    "offset": float(o_mean),
                    "n_faces": len(sub),
                    "face_ids": sorted(int(fi) for _, fi, _ in sub),
                    "area": float(area),
                    "bbox": [float(x) for x in bb],
                })
    patches.sort(key=lambda p: -p["area"])
    return patches, len(groups)

def main(path, json_out=None):
    import stl_io
    faces = stl_io.load_faces(path)
    g = defaultdict(list)
    for f in faces:
        try:
            n = f.normalAt(); c = f.Center()
            g[canon((n.x, n.y, n.z))].append(
                (float(n.x*c.x + n.y*c.y + n.z*c.z), val(f.Area)))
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
        patches, n_groups = plane_patches(path)
        import stl_io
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
