#!/usr/bin/env python3
"""Generate eight medium-difficulty plate fixtures -> fixtures/synthetic_plates/.

Uses the same CadQuery ground-truth and binary STL conventions as
make_fixtures.py. Metadata is stored in the separate "synthetic_plates"
section of fixtures/manifest.json, leaving the legacy fixture suite unchanged.

Usage: .venv/bin/python make_synthetic_plates.py [--out-dir DIR]
"""
import argparse
import json
import math
import os
import re
import struct

for _v in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_v, "1")

import cadquery as cq
from OCP.BRep import BRep_Tool
from OCP.TopAbs import TopAbs_ShapeEnum
from OCP.TopExp import TopExp
from OCP.TopoDS import TopoDS
from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape
import numpy as np
import trimesh

import make_fixtures as mf
import stl_io
from solids import face_hist

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "fixtures", "synthetic_plates")
MANIFEST = os.path.join(ROOT, "fixtures", "manifest.json")
LEVEL, TOL, ANG = next(x for x in mf.STL_LEVELS if x[0] == "fine")
MIN_TRIANGLES = 5000
# Doubly curved toroidal blends become extremely dense at the default fine
# setting; use a still-detailed tessellation for this plate only.
TESSELLATION_OVERRIDES = {"plate_varied_fillets": (0.05, 0.05)}
SPANDREL = 1.0 - math.pi / 4.0


def plate(L, W, H):
    return cq.Solid.makeBox(L, W, H, cq.Vector(-L / 2, -W / 2, 0))


def cylinder(x, y, r, z, h):
    return cq.Solid.makeCylinder(r, h, cq.Vector(x, y, z))


def polygon_cut(pts, H):
    return mf.prism_from_profile(pts, H + 2).translate(cq.Vector(0, 0, -1))


def fillet_edge(solid, point, radius):
    """Fillet the single edge whose centre is nearest to point."""
    p = cq.Vector(*point)
    edge = min(solid.Edges(), key=lambda e: (e.Center() - p).Length)
    if (edge.Center() - p).Length > 1e-5:
        raise ValueError(f"no edge centred at {point}")
    return mf.as_solid(solid.fillet(radius, [edge]))


def polygon_area(pts):
    return abs(sum(x0 * y1 - x1 * y0
                   for (x0, y0), (x1, y1) in zip(pts, pts[1:] + pts[:1]))) / 2


def build_shapes():
    shapes = {}

    def add(name, solid, params, vol, genus=0):
        params = {"units": "mm", "axis": "Z", **params, "genus": genus}
        shapes[name] = (mf.as_solid(solid.clean()), params, vol, 2 - 2 * genus)

    # 1. Each vertical edge has a different fillet radius.
    L, W, H = 100.0, 70.0, 12.0
    corners = [(-50.0, -35.0, 4.0), (50.0, -35.0, 6.0),
               (50.0, 35.0, 10.0), (-50.0, 35.0, 8.0)]
    p = plate(L, W, H)
    for x, y, r in corners:
        p = fillet_edge(p, (x, y, H / 2), r)
    vol = L * W * H - H * SPANDREL * sum(r * r for _, _, r in corners)
    p = p.cut(cylinder(0, 0, 6, -1, H + 2))
    vol -= math.pi * 36 * H
    add("plate_mixed_fillets", p,
        {"type": "plate_mixed_fillets", "dims": [L, W, H],
         "vertical_corner_fillets": [{"corner_xy": [x, y], "radius": r}
                                     for x, y, r in corners],
         "circular_hole": {"centre_xy": [0, 0], "radius": 6}}, vol, 1)

    # 2. Stepped outline on the upper right and a rectangular notch cut into
    # the lower edge, with two circular mounting holes.
    H = 10.0
    outline = [(-50, -35), (-10, -35), (-10, -20), (10, -20), (10, -35),
               (50, -35), (50, 0), (30, 0), (30, 15), (10, 15),
               (10, 35), (-50, 35)]
    p = mf.prism_from_profile(outline, H)
    holes = [[-32, 15, 5], [-30, -15, 4]]
    vol = polygon_area(outline) * H
    for x, y, r in holes:
        p = p.cut(cylinder(x, y, r, -1, H + 2))
        vol -= math.pi * r * r * H
    add("plate_stepped_notched", p,
        {"type": "plate_stepped_notched", "dims": [100, 70, H],
         "outline_xy": [list(q) for q in outline],
         "circular_holes_xyr": holes}, vol, 2)

    # 3. Circular, square and equilateral triangular through-holes.
    L, W, H = 120.0, 70.0, 10.0
    p = plate(L, W, H)
    square = [(-7, -7), (7, -7), (7, 7), (-7, 7)]
    tri_r = 10.0
    triangle = [(35 + tri_r * math.cos(math.pi / 2 + k * 2 * math.pi / 3),
                 tri_r * math.sin(math.pi / 2 + k * 2 * math.pi / 3))
                for k in range(3)]
    p = p.cut(cylinder(-35, 0, 8, -1, H + 2))
    p = p.cut(polygon_cut(square, H))
    p = p.cut(polygon_cut(triangle, H))
    vol = (L * W - math.pi * 64 - polygon_area(square)
           - polygon_area(triangle)) * H
    add("plate_mixed_holes", p,
        {"type": "plate_mixed_holes", "dims": [L, W, H],
         "circular_hole": {"centre_xy": [-35, 0], "radius": 8},
         "square_hole": {"centre_xy": [0, 0], "side": 14},
         "triangular_hole": {"centre_xy": [35, 0],
                             "circumradius": tri_r}}, vol, 3)

    # 4. Blind conical recess opening on the top face, plus two mounting holes.
    L, W, H = 100.0, 70.0, 12.0
    p = plate(L, W, H)
    R, depth = 12.0, 8.0
    recess = cq.Solid.makeCone(0, R, depth, cq.Vector(-15, 0, H - depth))
    p = p.cut(recess)
    vol = L * W * H - math.pi * R * R * depth / 3
    holes = [[25, -18, 4], [25, 18, 4]]
    for x, y, r in holes:
        p = p.cut(cylinder(x, y, r, -1, H + 2))
        vol -= math.pi * r * r * H
    add("plate_blind_cone", p,
        {"type": "plate_blind_cone", "dims": [L, W, H],
         "conical_recess": {"centre_xy": [-15, 0], "top_radius": R,
                            "depth": depth, "bottom_radius": 0},
         "circular_holes_xyr": holes}, vol, 2)

    # 5. Same corner style as Body1 of 4_Squares_Medium_Difficulty.3mf:
    # cylindrical top-edge rounds meet along sharp diagonal mitres. There
    # are no spherical or toroidal corner blends.
    L, W, H, R = 90.0, 70.0, 16.0, 8.0
    p = plate(L, W, H)
    for sx in (-1, 1):
        for axis in (0, 1):
            # Build a cutting prism in local (u, v, z), where u is the
            # inward distance from the selected side.
            sign = sx
            def pt(u, v, z):
                if axis == 0:
                    return cq.Vector(sign * (L / 2 - u), v, z)
                return cq.Vector(v, sign * (W / 2 - u), z)
            span = (W if axis == 0 else L) / 2 + 2
            z0 = H - R
            a = pt(0, -span, z0)
            b = pt(R, -span, H)
            mid = pt(R - R / math.sqrt(2), -span, z0 + R / math.sqrt(2))
            outer1 = pt(-2, -span, H)
            outer2 = pt(-2, -span, H + 2)
            outer3 = pt(R, -span, H + 2)
            wire = cq.Wire.assembleEdges([
                cq.Edge.makeThreePointArc(a, mid, b),
                cq.Edge.makeLine(b, outer3),
                cq.Edge.makeLine(outer3, outer2),
                cq.Edge.makeLine(outer2, outer1),
                cq.Edge.makeLine(outer1, a),
            ])
            direction = pt(0, 1, 0) - pt(0, 0, 0)
            tool = cq.Solid.extrudeLinear(cq.Face.makeFromWires(wire),
                                    direction * (2 * span))
            p = p.cut(tool)
    # Cross-section at each height is an inset rectangle.
    int_d = SPANDREL * R ** 2
    int_d2 = (5.0 / 3.0 - math.pi / 2.0) * R ** 3
    vol = (L * W * H - 2 * (L + W) * int_d + 4 * int_d2)
    recess_r, depth = 5.0, 10.0
    p = p.cut(cq.Solid.makeCone(0, recess_r, depth,
                                cq.Vector(0, 0, H - depth)))
    vol -= math.pi * recess_r ** 2 * depth / 3
    add("plate_mitered_rounds", p,
        {"type": "plate_mitered_rounds", "dims": [L, W, H],
         "top_edge_radius": R, "corner_style": "mitered_cylindrical",
         "reference": "fixtures/3mf/4_Squares_Medium_Difficulty.3mf: Body1",
         "conical_recess": {"centre_xy": [0, 0], "top_radius": recess_r,
                            "depth": depth, "bottom_radius": 0}}, vol, 0)
    # 6. Asymmetric vertical corners plus a smaller round around the entire
    # top perimeter, which blends the corners with toroidal surfaces.
    L, W, H = 110.0, 60.0, 14.0
    corners = [(-55.0, -30.0, 3.0), (55.0, -30.0, 7.0),
               (55.0, 30.0, 12.0), (-55.0, 30.0, 5.0)]
    p = plate(L, W, H)
    for x, y, r in corners:
        p = fillet_edge(p, (x, y, H / 2), r)
    top_r = 2.0
    top_edges = [e for e in p.Edges()
                 if all(abs(v.Z - H) < 1e-6 for v in e.Vertices())]
    p = mf.as_solid(p.fillet(top_r, top_edges))
    vol = L * W * H - H * SPANDREL * sum(r * r for _, _, r in corners)
    int_d = SPANDREL * top_r ** 2
    int_d2 = (5.0 / 3.0 - math.pi / 2.0) * top_r ** 3
    straight = 2 * (L + W) - 2 * sum(r for _, _, r in corners)
    vol -= straight * int_d
    for _, _, r in corners:
        vol -= math.pi / 2 * (r * int_d - 0.5 * int_d2)
    p = p.cut(cylinder(10, 0, 5, -1, H + 2))
    vol -= math.pi * 25 * H
    add("plate_varied_fillets", p,
        {"type": "plate_varied_fillets", "dims": [L, W, H],
         "vertical_corner_fillets": [{"corner_xy": [x, y], "radius": r}
                                     for x, y, r in corners],
         "top_perimeter_fillet_radius": top_r,
         "circular_hole": {"centre_xy": [10, 0], "radius": 5}}, vol, 1)

    # 7. Rotated obround through-slot and two circular mounting holes.
    L, W, H = 110.0, 60.0, 10.0
    p = plate(L, W, H)
    length, width, angle = 36.0, 12.0, 30.0
    sx, sy = -12.0, 0.0
    half = (length - width) / 2
    slot = cq.Solid.makeBox(2 * half, width, H + 2,
                            cq.Vector(-half, -width / 2, -1))
    for x in (-half, half):
        slot = slot.fuse(cylinder(x, 0, width / 2, -1, H + 2))
    slot = mf.as_solid(slot.clean())
    slot = slot.rotate(cq.Vector(0, 0, 0), cq.Vector(0, 0, 1), angle)
    slot = slot.translate(cq.Vector(sx, sy, 0))
    p = p.cut(slot)
    vol = L * W * H - (2 * half * width + math.pi * (width / 2) ** 2) * H
    holes = [[-43, 0, 4], [38, 0, 5]]
    for x, y, r in holes:
        p = p.cut(cylinder(x, y, r, -1, H + 2))
        vol -= math.pi * r * r * H
    add("plate_slot_hole", p,
        {"type": "plate_slot_hole", "dims": [L, W, H],
         "slot": {"centre_xy": [sx, sy], "length": length, "width": width,
                  "end_radius": width / 2, "angle_deg": angle},
         "circular_holes_xyr": holes}, vol, 3)

    # 8. Shallow blind rectangular pocket opening on the top face, with
    # two circular through-holes.
    L, W, H = 100.0, 60.0, 12.0
    p = plate(L, W, H)
    px, py, pl, pw, depth = -15.0, 0.0, 30.0, 20.0, 4.0
    pocket = cq.Solid.makeBox(pl, pw, depth + 1,
                              cq.Vector(px - pl / 2, py - pw / 2, H - depth))
    p = p.cut(pocket)
    vol = L * W * H - pl * pw * depth
    holes = [[25, -15, 4], [25, 15, 4]]
    for x, y, r in holes:
        p = p.cut(cylinder(x, y, r, -1, H + 2))
        vol -= math.pi * r * r * H
    add("plate_pocket_step", p,
        {"type": "plate_pocket_step", "dims": [L, W, H],
         "rectangular_pocket": {"centre_xy": [px, py], "dims": [pl, pw],
                                "depth": depth, "opening": "top"},
         "circular_holes_xyr": holes}, vol, 2)

    return shapes


def degenerate_edges(shape):
    """Count degenerate B-Rep edges, which CadQuery's Edges() omits."""
    m = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(shape.wrapped, TopAbs_ShapeEnum.TopAbs_EDGE,
                                    TopAbs_ShapeEnum.TopAbs_FACE, m)
    return sum(1 for i in range(1, m.Extent() + 1)
               if BRep_Tool.Degenerated_s(TopoDS.Edge_s(m.FindKey(i))))


def export_mesh(solid, path, tol=TOL, ang=ANG):
    solid.exportStl(path, tolerance=tol, angularTolerance=ang,
                    relative=False, parallel=False)
    mesh = trimesh.load(path, file_type="stl", process=True)
    v = np.asarray(mesh.vertices, dtype=np.float64)
    f = np.asarray(mesh.faces, dtype=np.int64)
    # OCCT emits collapsed triangles at cone apexes.
    f = f[(f[:, 0] != f[:, 1]) & (f[:, 1] != f[:, 2])
          & (f[:, 2] != f[:, 0])]
    subdivisions = 0
    while len(f) < MIN_TRIANGLES:
        # Conforming midpoint subdivision: shared edges share midpoints.
        edges = np.concatenate([f[:, [0, 1]], f[:, [1, 2]], f[:, [2, 0]]])
        unique, inv = np.unique(np.sort(edges, axis=1), axis=0,
                                return_inverse=True)
        mids = (v[unique[:, 0]] + v[unique[:, 1]]) / 2
        ab, bc, ca = (inv.reshape(3, -1) + len(v))
        a, b, c = f[:, 0], f[:, 1], f[:, 2]
        f = np.concatenate([
            np.column_stack([a, ab, ca]),
            np.column_stack([ab, b, bc]),
            np.column_stack([ca, bc, c]),
            np.column_stack([ab, bc, ca]),
        ])
        v = np.concatenate([v, mids])
        subdivisions += 1
    stl_io.write_binary_stl(path, v, f)
    with open(path, "rb") as fh:
        data = fh.read()
    count = struct.unpack_from("<I", data, 80)[0]
    if len(data) != 84 + 50 * count:
        raise ValueError(f"{path}: not a complete binary STL")
    return subdivisions


def write_json(path, doc):
    with open(path, "w") as fh:
        json.dump(doc, fh, indent=1)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out-dir", default=OUT,
                    help="output directory; an alternate directory gets its "
                         "own manifest and leaves the repo manifest unchanged")
    args = ap.parse_args()
    out = os.path.abspath(args.out_dir)
    os.makedirs(out, exist_ok=True)
    default = out == os.path.abspath(OUT)
    section = {"generator": os.path.basename(__file__), "shapes": {},
               "stl_exports": {}}

    for name, (solid, params, expected, euler) in build_shapes().items():
        step_path = os.path.join(out, name + ".step")
        cq.exporters.export(solid, step_path)
        # Normalise the timestamp so repeated generation is reproducible.
        with open(step_path, "r", encoding="utf-8") as fh:
            text = fh.read()
        text = re.sub(r"(FILE_NAME\('[^']*',\s*')[^']*(')",
                      r"\g<1>1970-01-01T00:00:00\g<2>", text, count=1)
        with open(step_path, "w", encoding="utf-8") as fh:
            fh.write(text)
        imported = cq.importers.importStep(step_path)
        got = imported.solids().vals()
        measured = sum(mf.volume(s) for s in got)
        rel = abs(measured - expected) / expected
        valid = (len(got) == 1 and all(mf.is_valid(s) for s in got)
                 and mf.is_valid(solid))
        bad = mf.non_manifold_edges(got[0]) if got else -1
        types = face_hist(solid.wrapped)

        filename = f"{name}__{LEVEL}.stl"
        path = os.path.join(out, filename)
        tol, ang = TESSELLATION_OVERRIDES.get(name, (TOL, ANG))
        subdivisions = export_mesh(solid, path, tol, ang)
        st = stl_io.mesh_stats(stl_io.read_faces(path))
        mesh = trimesh.load(path, file_type="stl", process=True)
        mesh_rel = abs(st["volume"] - expected) / expected
        mesh_ok = (st["watertight"] and st["euler"] == euler
                   and mesh.is_watertight and mesh.is_winding_consistent
                   and mesh.volume > 0 and mesh_rel < 0.002)
        # Cone apexes have a degenerate B-Rep edge (as in cone_R10_H25).
        # The exported mesh must still be closed and manifold.
        apex_edges = degenerate_edges(got[0]) if got else 0
        ok = bool(valid and bad in (0, apex_edges)
                  and rel < 1e-6 and mesh_ok)
        print(f"{name}: vol={measured:.4f} expected={expected:.4f} "
              f"rel_err={rel:.3e} valid={valid} nonmanifold={bad} "
              f"types={dict(types)} triangles={st['triangles']} "
              f"watertight={st['watertight']} euler={st['euler']} "
              f"{'OK' if ok else 'FAIL'}")
        if not ok:
            raise RuntimeError(f"{name}: fixture validation failed")

        def relpath(p):
            return (os.path.relpath(p, ROOT) if default
                    else os.path.basename(p))

        section["shapes"][name] = {
            "params": params,
            "step_file": relpath(step_path),
            "expected_volume": expected,
            "measured_volume": measured,
            "rel_vol_error": rel,
            "expected_euler": euler,
            "solids": len(got),
            "surface_types": {k: types[k] for k in sorted(types)},
            "faces": len(imported.faces().vals()),
            "edges": len(imported.edges().vals()),
            "verts": len(imported.vertices().vals()),
            "valid": valid,
            "edges_with_incidence_ne_2": bad,
            "ok": ok,
        }
        section["stl_exports"][name] = {
            LEVEL: {
                "tolerance": tol, "angular_tolerance": ang,
                "file": relpath(path), "format": "binary",
                "subdivisions": subdivisions,
                "triangles": st["triangles"], "vertices": st["vertices"],
                "volume": st["volume"], "rel_vol_error": mesh_rel,
                "watertight": bool(st["watertight"]), "euler": st["euler"],
            }
        }

    if default:
        with open(MANIFEST) as fh:
            manifest = json.load(fh)
        manifest["synthetic_plates"] = section
        write_json(MANIFEST, manifest)
    else:
        write_json(os.path.join(out, "manifest.json"), section)
    print(f"ALL FIXTURES VALID -> {out}")


if __name__ == "__main__":
    main()
