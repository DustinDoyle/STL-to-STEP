#!/usr/bin/env python3
"""stl_io.py -- STL mesh reading + diagnostics for the mesh->parametric path.

STL files are unitless triangle soups (we assume mm, matching the STEP path).
Reading goes through OCP's StlAPI_Reader, which converts each triangle into a
planar BRep face -- the same face objects the STEP path produces -- so
hinge.py / planes.py / reconstruct.py consume meshes without further changes.

Orientation contract (important):
  Real-world STLs frequently carry mixed triangle winding (some facets wound
  inward).  We do NOT trust the file's winding or its stored normals: we
  normalise orientation topologically (orient_faces: BFS over welded-edge
  adjacency so shared edges are traversed oppositely, then flip each connected
  component to positive volume).  Downstream code therefore always sees a
  consistently-outward mesh.

  cq's Face.Vertices() returns vertices in TopExp order, NOT wire-traversal
  order, so signed-volume-from-vertex-order is meaningless.  mesh_volume uses
  the orientation-aware formula instead:  V = (1/3) * sum (centroid.n)*Area,
  which is independent of vertex ordering.

Contracts:
  * face order is deterministic per file (+ OCP version), same guarantee the
    STEP path gives for face_ids in the patch JSONs;
  * STL has no solids: plane patches derived from an STL all carry solid=-1,
    and reconstruct.py guards boxes with the mesh volume (divergence theorem)
    in place of per-solid B-Rep volumes.

Usage: python stl_io.py file.stl [dec]
"""
import os
import sys
from collections import Counter, deque

import numpy as np


def is_stl(path):
    return os.path.splitext(str(path))[1].lower() == ".stl"


def read_faces(path):
    """STL -> list of cq.Face (one per triangle, in file order, unoriented)."""
    import cadquery as cq
    from OCP.StlAPI import StlAPI_Reader
    from OCP.TopoDS import TopoDS_Shape
    shp = TopoDS_Shape()
    if not StlAPI_Reader().Read(shp, str(path)):
        raise RuntimeError(f"StlAPI_Reader failed on {path}")
    return cq.Shape.cast(shp).Faces()


def load_faces(path):
    """Deterministic face list for a source file (STEP or STL).

    STL faces come back orientation-normalised (see module docstring); STEP
    faces come back in importStep order.
    """
    import cadquery as cq
    if is_stl(path):
        return orient_faces(read_faces(path))[0]
    return cq.importers.importStep(path).faces().vals()


_OCP = None


def _ocp():
    """Lazily import OCP symbols once to avoid per-face import overhead."""
    global _OCP
    if _OCP is None:
        from OCP.TopExp import TopExp
        from OCP.TopAbs import TopAbs_VERTEX
        from OCP.TopoDS import TopoDS
        from OCP.BRep import BRep_Tool
        from OCP.TopTools import TopTools_IndexedMapOfShape
        from OCP.BRepGProp import BRepGProp, BRepGProp_Face
        from OCP.BRepTools import BRepTools
        from OCP.GProp import GProp_GProps
        from OCP.gp import gp_Pnt, gp_Vec
        _OCP = (TopExp, TopAbs_VERTEX, TopoDS, BRep_Tool,
                TopTools_IndexedMapOfShape, BRepGProp, BRepGProp_Face,
                BRepTools, GProp_GProps, gp_Pnt, gp_Vec)
    return _OCP


def _face_verts(f):
    """Vertex centres of a face as (x, y, z) tuples (any order).

    Same TopExp indexed-map order and BRep_Tool.Pnt coordinates as
    cq Face.Vertices() / Vertex.Center(), without the CadQuery wrappers.
    """
    TopExp, TopAbs_VERTEX, TopoDS, BRep_Tool, IndexedMap = _ocp()[:5]
    m = IndexedMap()
    TopExp.MapShapes_s(f.wrapped, TopAbs_VERTEX, m)
    pts = []
    for k in range(1, m.Extent() + 1):
        p = BRep_Tool.Pnt_s(TopoDS.Vertex_s(m.FindKey(k)))
        pts.append((p.X(), p.Y(), p.Z()))
    return pts


def _face_normal_xyz(f):
    """Face normal at the UV centre, identical to cq Face.normalAt()."""
    BRepGProp_Face, BRepTools, _GProps, gp_Pnt, gp_Vec = _ocp()[6:]
    w = f.wrapped
    umin, umax, vmin, vmax = BRepTools.UVBounds_s(w)
    p = gp_Pnt()
    vn = gp_Vec()
    BRepGProp_Face(w).Normal(0.5 * (umin + umax), 0.5 * (vmin + vmax), p, vn)
    nn = vn.Normalized()
    return nn.X(), nn.Y(), nn.Z()


def _face_area_center(f):
    """(area, centroid xyz) identical to cq Face.Area() and Face.Center()."""
    BRepGProp, _Face, _BRepTools, GProp_GProps = _ocp()[5:9]
    props = GProp_GProps()
    BRepGProp.SurfaceProperties_s(f.wrapped, props)
    c = props.CentreOfMass()
    return props.Mass(), (c.X(), c.Y(), c.Z())


def _weld(faces, dec):
    """-> (vertex coord array, per-face index lists). Coordinates rounded to
    `dec` decimals weld the duplicated vertices STL stores per triangle.
    Degenerate faces (repeated vertices / zero area) keep their index lists
    but are skipped by topology consumers."""
    seen, vlist = {}, []
    fidx = []
    for f in faces:
        ids = []
        for p in _face_verts(f):
            k = (round(p[0], dec), round(p[1], dec), round(p[2], dec))
            j = seen.get(k)
            if j is None:
                j = len(vlist); seen[k] = j; vlist.append(p)
            ids.append(j)
        fidx.append(ids)
    return np.asarray(vlist, float).reshape(-1, 3), fidx


def mesh_volume(faces):
    """Signed volume of an oriented triangle mesh, independent of vertex
    ordering: V = (1/3) * sum_f (centroid_f . normal_f) * area_f.

    Requires consistently-oriented faces (use orient_faces / load_faces).
    For open/scanned meshes this is only a diagnostic."""
    tot = 0.0
    for f in faces:
        try:
            a, cxyz = _face_area_center(f)
        except Exception:
            continue
        if a <= 0.0:
            continue
        nx, ny, nz = _face_normal_xyz(f)
        tot += (cxyz[0] * nx + cxyz[1] * ny + cxyz[2] * nz) * float(a)
    return tot / 3.0


def orient_faces(faces, dec=6):
    """Normalise triangle orientation topologically.

    Vertex ordering is NOT the winding: cq returns Face.Vertices() in TopExp
    order, so directed edges derived from it are meaningless.  The reliable
    orientation signal is normalAt(): for a face with normal n, the boundary
    direction it induces on edge {P,Q} (opposite vertex W) follows the right-
    hand rule, i.e. its sign is that of the triple product (Q-P)x(W-P).n.
    Two faces sharing an edge are consistently wound iff their induced
    directions on that edge are opposite.

    BFS over face adjacency propagates relative flip states:
        flip[j] = flip[i] XOR (s_i*s_j > 0)
    (flip j exactly when the two windings disagree on the shared edge), then
    each connected component is flipped to positive signed volume.  Degenerate
    (zero-area) faces carry no orientation information and are dropped.

    -> (oriented_faces, n_flipped).  Face order of the kept faces is
    preserved (so face_ids indexing stays consistent).
    """
    vxyz, fidx = _weld(faces, dec)
    n_f = len(faces)
    normals = []
    for f in faces:
        try:
            normals.append(np.array(_face_normal_xyz(f)))
        except Exception:
            normals.append(None)
    # per-face signed triple product per undirected edge: s_of[i][(u,v)]
    s_of = [None] * n_f
    # undirected edge -> incident (non-degenerate) face ids
    edge_faces = {}
    for i, ids in enumerate(fidx):
        if len(ids) != 3 or len(set(ids)) != 3 or normals[i] is None:
            continue  # degenerate / unnormalable: drop from topology
        a, b, c = ids
        nrm = normals[i]
        nx, ny, nz = float(nrm[0]), float(nrm[1]), float(nrm[2])
        si = {}
        for u, v, w in ((a, b, c), (b, c, a), (c, a, b)):
            if u == v:
                continue
            e = (min(u, v), max(u, v))
            # canonical edge direction: sorted vertex ids.  Using the TopExp
            # cyclic order instead would give each face an arbitrary edge
            # direction and corrupt the s_i*s_j sign comparison.
            p0 = vxyz[e[0]]; p1 = vxyz[e[1]]; pw = vxyz[w]
            ex = float(p1[0] - p0[0]); ey = float(p1[1] - p0[1]); ez = float(p1[2] - p0[2])
            dx = float(pw[0] - p0[0]); dy = float(pw[1] - p0[1]); dz = float(pw[2] - p0[2])
            si[e] = ((ey * dz - ez * dy) * nx
                     + (ez * dx - ex * dz) * ny
                     + (ex * dy - ey * dx) * nz)
        s_of[i] = si
        for e in si:
            edge_faces.setdefault(e, []).append(i)
    flip = [False] * n_f
    keep = [True] * n_f
    seen = [False] * n_f
    comps = []
    for start in range(n_f):
        if not keep[start] or seen[start]:
            continue
        q = deque([start])
        seen[start] = True
        comp = []
        while q:
            i = q.popleft()
            if not keep[i] or s_of[i] is None:
                keep[i] = False
                continue
            comp.append(i)
            si = s_of[i]
            for e in si:
                for j in edge_faces.get(e, ()):
                    if j == i or seen[j] or not keep[j] or s_of[j] is None:
                        continue
                    # flip j iff the two windings agree on this shared edge
                    flip[j] = flip[i] ^ (1 if si[e] * s_of[j][e] > 0 else 0)
                    seen[j] = True
                    q.append(j)
        comps.append(comp)
    out = [None] * n_f
    n_flipped = 0
    for i, f in enumerate(faces):
        if not keep[i]:
            continue
        if flip[i]:
            out[i] = cq_face_reversed(f)
            n_flipped += 1
        else:
            out[i] = f
    # BFS gave consistent *relative* orientation; the absolute sign is
    # arbitrary -- flip each component whose signed volume is negative.
    for comp in comps:
        if mesh_volume([out[i] for i in comp]) < 0.0:
            for i in comp:
                out[i] = cq_face_reversed(out[i])
                n_flipped += 1
    return [f for f in out if f is not None], n_flipped


def cq_face_reversed(f):
    import cadquery as cq
    return cq.Shape.cast(f.wrapped.Reversed())


def mesh_stats(faces, dec=6):
    """Diagnostics dict for a triangle list: triangles, welded vertices,
    signed volume, watertight (all edges have exactly 2 faces),
    non-manifold edge count, Euler characteristic, bbox, degenerate count.
    Degenerate (zero-area) faces are excluded from topology counts."""
    vxyz, fidx = _weld(faces, dec)
    edge_cnt = Counter()
    n_degen = 0
    for ids in fidx:
        if len(ids) != 3 or len(set(ids)) != 3:
            n_degen += 1
            continue
        a, b, c = ids
        for u, v in ((a, b), (b, c), (c, a)):
            if u != v:
                edge_cnt[(min(u, v), max(u, v))] += 1
    inc = Counter(edge_cnt.values())
    watertight = all(k == 2 for k in edge_cnt.values())
    non_manifold = sum(c for c in edge_cnt.values() if c != 2)
    V, E, F = len(vxyz), len(edge_cnt), len(faces) - n_degen
    bb = None
    if V:
        lo, hi = vxyz.min(axis=0), vxyz.max(axis=0)
        bb = [float(x) for x in lo] + [float(x) for x in hi]
    return {"triangles": len(faces), "degenerate": n_degen,
            "vertices": V, "edges": E,
            "volume": mesh_volume(faces), "watertight": watertight,
            "edge_incidence_hist": dict(sorted(inc.items())),
            "non_manifold_edges": non_manifold,
            "euler": V - E + F, "bbox": bb}


def main(path, dec=6):
    stl = is_stl(path)
    faces = read_faces(path) if stl else load_faces(path)
    st = mesh_stats(faces, dec)
    kind = "STL" if stl else "STEP"
    print(f"{kind}: {path}")
    print(f"  triangles={st['triangles']} (degenerate={st['degenerate']})  "
          f"vertices={st['vertices']}  edges={st['edges']}  "
          f"euler=V-E+F={st['euler']}")
    print(f"  signed volume={st['volume']:.6f}  watertight={st['watertight']}  "
          f"non-manifold edges={st['non_manifold_edges']}  "
          f"edge-incidence hist={st['edge_incidence_hist']}")
    if stl:
        oriented, n_flipped = orient_faces(faces, dec)
        ost = mesh_stats(oriented, dec)
        print(f"  oriented: flipped={n_flipped} dropped_degenerate={st['degenerate']} "
              f"volume={ost['volume']:.6f} watertight={ost['watertight']}")
    if st["bbox"]:
        bb = st["bbox"]
        print(f"  bbox: [{bb[0]:.3f},{bb[1]:.3f},{bb[2]:.3f}] -> "
              f"[{bb[3]:.3f},{bb[4]:.3f},{bb[5]:.3f}]  "
              f"size=({bb[3]-bb[0]:.3f},{bb[4]-bb[1]:.3f},{bb[5]-bb[2]:.3f})")


if __name__ == "__main__":
    main(sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 6)