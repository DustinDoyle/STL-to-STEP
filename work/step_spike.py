#!/usr/bin/env python3
"""Spike: can we build a valid faceted/planar B-Rep solid from a triangle
mesh via OCP, export STEP, and round-trip it?

Scenario: over-tessellated box (each face split into a 4x4 quad grid),
planar patches merged back to single faces (one per box side), sewn into a
solid, exported to STEP, re-imported, volume compared.
"""
import os
import sys
import tempfile

os.environ.setdefault("OMP_NUM_THREADS", "1")
sys.path.insert(0, "/home/dustin/cadrev-planar-decimation")

import numpy as np

from OCP.BRepBuilderAPI import (
    BRepBuilderAPI_MakeFace,
    BRepBuilderAPI_Sewing,
    BRepBuilderAPI_MakeVertex,
)
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.GProp import GProp_GProps
from OCP.BRepGProp import BRepGProp
from OCP.TopExp import TopExp_Explorer
from OCP.TopAbs import TopAbs_ShapeEnum
from OCP.TopoDS import TopoDS
from OCP.gp import gp_Pnt, gp_Dir, gp_Pln, gp_Ax3
from OCP.BRepBuilderAPI import (BRepBuilderAPI_MakePolygon,
                                BRepBuilderAPI_MakeWire,
                                BRepBuilderAPI_MakeSolid)

import cadquery as cq
from cadquery import exporters

# ---------------------------------------------------------------- mesh
def subdivided_box(L, W, H, n):
    """Box [0,L]x[0,W]x[0,H]; each face split into n*n quads -> 2 tris each.
    Returns (verts Nx3, tris Mx3) with CCW-outward winding."""
    verts = []
    tris = []
    idx = {}

    def vid(p):
        key = tuple(np.round(p, 9))
        if key not in idx:
            idx[key] = len(verts)
            verts.append(p)
        return idx[key]

    def quad_face(p00, p10, p11, p01):
        # corners around the face; p00->p10 and p00->p01 are the two edge
        # directions (s and t). Proper bilinear (s,t) grid: every quad
        # shares EXACT edge vertices with its neighbours, so the mesh is
        # watertight (the old lerp chain ran the top corners backwards,
        # mirroring each face's strip parameterization -> cracked mesh).
        def B(s, t):
            return ((1 - s) * (1 - t) * p00 + s * (1 - t) * p10
                    + (1 - s) * t * p01 + s * t * p11)
        for i in range(n):
            for j in range(n):
                q = [B(i / n, j / n), B((i + 1) / n, j / n),
                     B((i + 1) / n, (j + 1) / n), B(i / n, (j + 1) / n)]
                i00, i10, i11, i01 = [vid(p) for p in q]
                tris.append((i00, i10, i11))
                tris.append((i00, i11, i01))

    # z=0 bottom (outward -z): CCW seen from below
    quad_face(np.array([0, 0, 0]), np.array([L, 0, 0]),
              np.array([L, W, 0]), np.array([0, W, 0]))
    # z=H top (outward +z)
    quad_face(np.array([0, W, H]), np.array([L, W, H]),
              np.array([L, 0, H]), np.array([0, 0, H]))
    # y=0 front (outward -y)
    quad_face(np.array([0, 0, 0]), np.array([0, 0, H]),
              np.array([L, 0, H]), np.array([L, 0, 0]))
    # y=W back (outward +y)
    quad_face(np.array([L, W, 0]), np.array([L, W, H]),
              np.array([0, W, H]), np.array([0, W, 0]))
    # x=0 left (outward -x)
    quad_face(np.array([0, 0, 0]), np.array([0, W, 0]),
              np.array([0, W, H]), np.array([0, 0, H]))
    # x=L right (outward +x)
    quad_face(np.array([L, 0, 0]), np.array([L, 0, H]),
              np.array([L, W, H]), np.array([L, W, 0]))
    # With the corner orderings above the bilinear grid winds every face
    # inward; flip to this function's CCW-outward contract.
    return np.array(verts), np.array(tris)[:, ::-1]


# ------------------------------------------------- patch grouping (toy)
def group_planar(verts, tris, tol=1e-6):
    """Union-find on shared edges with same-plane test (toy version of the
    real engine; the real one lives in decimate.py)."""
    nt = len(tris)
    v0, v1, v2 = verts[tris[:, 0]], verts[tris[:, 1]], verts[tris[:, 2]]
    nrm = np.cross(v1 - v0, v2 - v0)
    ln = np.linalg.norm(nrm, axis=1, keepdims=True)
    nrm = nrm / np.where(ln > 0, ln, 1.0)
    offs = np.einsum("ij,ij->i", nrm, v0)

    ef = {}
    for fi in range(nt):
        f = tris[fi]
        for a, b in ((f[0], f[1]), (f[1], f[2]), (f[2], f[0])):
            k = (a, b) if a < b else (b, a)
            ef.setdefault(k, []).append(fi)

    parent = list(range(nt))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for (a, b), fl in ef.items():
        if len(fl) != 2:
            continue
        i, j = fl
        if np.linalg.norm(np.cross(nrm[i], nrm[j])) > 1e-3:
            continue
        if (np.abs(verts[tris[i]] @ nrm[j] - offs[j]).max() <= tol
                and np.abs(verts[tris[j]] @ nrm[i] - offs[i]).max() <= tol):
            ri, rj = find(i), find(j)
            if ri != rj:
                parent[ri] = rj

    groups = {}
    for fi in range(nt):
        groups.setdefault(find(fi), []).append(fi)
    return list(groups.values())


# ------------------------------------------------------- B-Rep building
def boundary_loops(verts, tris, tol=1e-6):
    """Given one planar patch's triangles, return (plane, [loop vertex
    indices]) where loop 0 is the outer boundary and the rest are holes."""
    f0 = tris[0]
    n = np.cross(verts[f0[1]] - verts[f0[0]], verts[f0[2]] - verts[f0[0]])
    n = n / np.linalg.norm(n)
    d = float(n @ verts[f0[0]])

    cnt = {}
    for f in tris:
        for a, b in ((f[0], f[1]), (f[1], f[2]), (f[2], f[0])):
            k = (int(a), int(b)) if a < b else (int(b), int(a))
            cnt[k] = cnt.get(k, 0) + 1
    bnd = [k for k, c in cnt.items() if c == 1]

    adj = {}
    for a, b in bnd:
        adj.setdefault(a, []).append(b)
        adj.setdefault(b, []).append(a)

    seen = set()
    loops = []
    for v in adj:
        if v in seen:
            continue
        # walk the loop
        loop = [v]
        seen.add(v)
        prev, cur = None, v
        while True:
            nxts = [w for w in adj[cur] if w != prev]
            # pick the unvisited successor (single loop assumption)
            cand = [w for w in nxts if w not in seen]
            if not cand:
                break
            prev, cur = cur, cand[0]
            loop.append(cur)
            seen.add(cur)
        loops.append(loop)

    # order loops by projected angle around centroid on the plane
    out = []
    for loop in loops:
        pts = verts[loop]
        c = pts.mean(axis=0)
        # build an orthonormal basis on the plane
        e1 = np.cross(n, [0, 0, 1.0])
        if np.linalg.norm(e1) < 1e-9:
            e1 = np.cross(n, [1.0, 0, 0])
        e1 /= np.linalg.norm(e1)
        e2 = np.cross(n, e1)
        ang = np.arctan2((pts - c) @ e2, (pts - c) @ e1)
        order = np.argsort(ang)
        out.append([loop[i] for i in order])
    return n, d, out


def build_solid_from_patches(verts, tris, patches, tol=1e-6):
    """One planar face per patch + one face per remaining triangle, sewn
    into a solid. Returns (solid_shape, stats)."""
    covered = set()
    for p in patches:
        covered.update(p)

    faces = []
    n_faces = 0
    n_patch_faces = 0
    for p in patches:
        n_, d_, loops = boundary_loops(verts, np.asarray(tris)[p], tol)
        if not loops:
            continue
        pln = gp_Pln(gp_Ax3(gp_Pnt(*(n_ * d_)), gp_Dir(*n_)))
        wires = []
        for loop in loops:
            poly = BRepBuilderAPI_MakePolygon()
            for vi in loop:
                poly.Add(gp_Pnt(*verts[vi]))
            poly.Close()
            wires.append(poly.Wire())
        mk = BRepBuilderAPI_MakeFace(pln, wires[0])
        for w in wires[1:]:
            mk.Add(w)
        if not mk.IsDone():
            raise RuntimeError("MakeFace failed for a patch")
        faces.append(mk.Face())
        n_faces += 1
        n_patch_faces += 1

    # remaining (non-planar or untouched) triangles: individual faces
    for fi in range(len(tris)):
        if fi in covered:
            continue
        f = tris[fi]
        poly = BRepBuilderAPI_MakePolygon()
        for vi in f:
            poly.Add(gp_Pnt(*verts[vi]))
        poly.Close()
        mk = BRepBuilderAPI_MakeFace(poly.Wire())
        faces.append(mk.Face())
        n_faces += 1

    sew = BRepBuilderAPI_Sewing(tol)
    for f in faces:
        sew.Add(f)
    sew.Perform()
    sewn = sew.SewedShape()
    if sewn.ShapeType() != TopAbs_ShapeEnum.TopAbs_SHELL:
        raise RuntimeError(
            f"sewing produced {sewn.ShapeType()}, expected a shell "
            f"(free edges: {sew.NbFreeEdges()}, boundaries: {sew.NbBoundaries()})")
    shell = TopoDS.Shell_s(sewn)
    mk_solid = BRepBuilderAPI_MakeSolid(shell)
    if not mk_solid.IsDone():
        raise RuntimeError("MakeSolid failed")
    return mk_solid.Solid(), {"faces": n_faces, "patch_faces": n_patch_faces}


def vol_of(shape):
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, props)
    return props.Mass()


def main():
    L, W, H, n = 20.0, 15.0, 10.0, 4
    verts, tris = subdivided_box(L, W, H, n)
    print(f"mesh: {len(verts)} verts, {len(tris)} tris")
    patches = group_planar(verts, tris)
    sizes = sorted((len(p) for p in patches), reverse=True)
    print(f"planar patches: {len(patches)}  sizes(top6): {sizes[:6]}")

    solid, stats = build_solid_from_patches(verts, tris, patches)
    print(f"B-Rep: {stats}")
    ana = BRepCheck_Analyzer(solid)
    print(f"valid: {ana.IsValid()}")
    v = vol_of(solid)
    print(f"volume: {v:.6f} mm3   expected: {L*W*H:.6f}")

    with tempfile.TemporaryDirectory() as td:
        step_path = os.path.join(td, "spike.step")
        shp = cq.Shape.cast(solid)
        exporters.export(shp, step_path)
        print(f"exported {step_path} ({os.path.getsize(step_path)} bytes)")
        re_imp = cq.importers.importStep(step_path)
        solids = re_imp.solids().vals()
        print(f"re-imported solids: {len(solids)}")
        v2 = vol_of(solids[0].wrapped)
        print(f"re-imported volume: {v2:.6f}  delta: {abs(v2 - v):.2e}")
        # face count after round trip
        exp = TopExp_Explorer(solids[0].wrapped, TopAbs_ShapeEnum.TopAbs_FACE)
        nf = 0
        while exp.More():
            nf += 1
            exp.Next()
        print(f"re-imported faces: {nf} (expected ~{stats['faces']})")


if __name__ == "__main__":
    main()