#!/usr/bin/env python3
"""Generate revolved regression fixtures -> fixtures/synthetic_revolved/.

Each shape has a STEP ground truth and a binary STL. Meshes use the compact
tessellation of tests/test_revolved.py, without the plate fixtures' forced
subdivision. Metadata is stored in the separate "synthetic_revolved" section
of fixtures/manifest.json, leaving the legacy fixture suite unchanged.

Usage: .venv/bin/python make_synthetic_revolved.py [--out-dir DIR]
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
import numpy as np
import trimesh

import make_fixtures as mf
import stl_io
from make_synthetic_plates import degenerate_edges, write_json
from solids import face_hist

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "fixtures", "synthetic_revolved")
MANIFEST = os.path.join(ROOT, "fixtures", "manifest.json")
LEVEL, TOL, ANG = "medium", 0.03, 0.15
ROTATION = (47, [1, 2, 3])
CAPSULE_ROTATION = (79, [0.3, -1, 2])
TRANSLATION = [13, -7, 21]


def revolved(points):
    """Revolve an (r, z) profile; ("arc", mid, end) denotes a circular arc."""
    def vec(p):
        return cq.Vector(float(p[0]), 0.0, float(p[1]))

    edges = []
    cur = points[0]
    for item in points[1:]:
        if item[0] == "arc":
            edges.append(cq.Edge.makeThreePointArc(vec(cur), vec(item[1]),
                                                   vec(item[2])))
            cur = item[2]
        else:
            edges.append(cq.Edge.makeLine(vec(cur), vec(item)))
            cur = item
    if np.linalg.norm(np.asarray(cur, float) - np.asarray(points[0], float)) > 1e-9:
        edges.append(cq.Edge.makeLine(vec(cur), vec(points[0])))
    return cq.Solid.revolve(cq.Wire.assembleEdges(edges), [], 360.0,
                            cq.Vector(0, 0, 0), cq.Vector(0, 0, 1))


def full_sphere(radius, center=(0, 0, 0)):
    return cq.Solid.makeSphere(radius, cq.Vector(*center),
                               angleDegrees1=-90, angleDegrees2=90)


def sphere_point(degrees, radius=12.0, z=20.0):
    angle = math.radians(degrees)
    return (float(radius * math.cos(angle)), float(z + radius * math.sin(angle)))


def transform(rotation):
    matrix = np.eye(4)
    if rotation is not None:
        angle, axis = rotation
        matrix = trimesh.transformations.rotation_matrix(np.radians(angle), axis)
        matrix[:3, 3] = TRANSLATION
    return matrix


def build_shapes():
    shapes = {}

    def add(name, shape, description, category, euler=2, rotation=None,
            profile=None):
        params = {"units": "mm", "axis": "Z", "type": name,
                  "description": description, "category": category}
        if profile is not None:
            params["profile_rz"] = [
                ["arc", [float(x) for x in item[1]], [float(x) for x in item[2]]]
                if item[0] == "arc" else [float(x) for x in item]
                for item in profile]
        if rotation is not None:
            matrix = transform(rotation)
            params.update({
                "axis": matrix[:3, :3].dot([0.0, 0.0, 1.0]).tolist(),
                "rotation_axis": rotation[1],
                "rotation_deg": rotation[0],
                "translation": TRANSLATION,
                "transform": matrix.tolist(),
            })
        shapes[name] = (shape, params, euler, rotation)

    def add_profile(name, profile, description, category, euler=2, rotation=None):
        add(name, revolved(profile), description, category, euler, rotation,
            profile)

    d5 = 5.0 / np.sqrt(2.0)
    outer = [(20, 0), (20, 12),
             ("arc", (15 + d5, 12 + d5), (15, 17)),
             (15, 30), (12, 33)]
    solid = [(0, 0)] + outer + [(0, 33)]
    through = [(5, 0)] + outer + [(5, 33)]
    add_profile("tiered_solid", solid,
                "Axis-aligned tiered solid without holes; subtractive retry.",
                "axis_aligned")
    add_profile("tiered_through_bore", through,
                "Tiered solid with a coaxial through-bore.", "coaxial_bore", 0)
    add_profile("tiered_blind_bore",
                [(0, 0)] + outer + [(5, 33), (5, 10), (0, 10)],
                "Tiered solid with a coaxial flat-bottomed blind bore.",
                "coaxial_bore")
    add_profile("tiered_stepped_bore",
                [(4, 0)] + outer + [(8, 33), (8, 25), (4, 25)],
                "Tiered solid with a coaxial stepped bore.", "coaxial_bore", 0)
    add_profile("cylinder_through_bore",
                [(5, 0), (20, 0), (20, 20),
                 ("arc", (15 + d5, 20 + d5), (15, 25)), (5, 25)],
                "Single cylinder with a toroidal rim and a coaxial through-bore.",
                "coaxial_bore", 0)
    add_profile("tiered_solid_rotated", solid,
                "Arbitrarily rotated and translated tiered solid.",
                "rotated", rotation=ROTATION)
    add_profile("tiered_through_bore_rotated", through,
                "Arbitrarily rotated and translated tiered through-bore.",
                "rotated", 0, ROTATION)

    cone_torus = [(0, 0), (10, 0), (18, 10),
                  ("arc", (18, 16), (12, 20)), (5, 28), (0, 28)]
    add_profile("cone_torus", cone_torus,
                "Two cones joined by a toroidal arc, without an outer cylinder.",
                "cylinder_free")
    add_profile("cone_torus_rotated", cone_torus,
                "Rotated and translated cone-torus profile without a cylinder.",
                "cylinder_free", rotation=ROTATION)
    add("hemisphere", cq.Solid.makeSphere(12),
        "Hemisphere of radius 12 with a planar base.", "cylinder_free")
    cap_r = math.sqrt(100.0 - 16.0)
    cap_angle = math.atan2(4.0, cap_r)
    mid_angle = (cap_angle + math.pi / 2) / 2
    add_profile("spherical_cap",
                [(0, 4), (cap_r, 4),
                 ("arc", (10 * math.cos(mid_angle), 10 * math.sin(mid_angle)),
                  (0, 10))],
                "Spherical cap of height 6 cut from a sphere of radius 10.",
                "cylinder_free")

    add("hollow_sphere", full_sphere(12).cut(full_sphere(7)),
        "Sphere of radius 12 with a closed concentric spherical cavity.",
        "cavity", 4)
    add("cylinder_cylindrical_cavity",
        cq.Solid.makeCylinder(15, 30).cut(
            cq.Solid.makeCylinder(5, 14, cq.Vector(0, 0, 8))),
        "Cylinder enclosing a closed cylindrical cavity.", "cavity", 4)
    tiered = revolved([(0, 0), (15, 0), (15, 12), (10, 20), (10, 30), (0, 30)])
    add("tiered_spherical_cavity",
        tiered.cut(full_sphere(4, (0, 0, 10))),
        "Tiered solid enclosing a closed spherical cavity.", "cavity", 4)
    ring = revolved([(24, 0), (28, 0), (34, 10), (28, 28), (24, 28)])
    add("nested_cone_torus_ring",
        cq.Compound.makeCompound([revolved(cone_torus), ring]),
        "Two separate coaxial bodies: a cone-torus core inside a conical ring.",
        "multi_loop", 2)

    p = sphere_point
    d = 12.0 / np.sqrt(2.0)
    dome = [(0, 0), (12, 0), (12, 20), ("arc", p(45), (0, 32))]
    add_profile("cylinder_dome", dome,
                "Cylinder with a tangent hemispherical dome.", "spherical_segment")
    add_profile("cylinder_dome_rotated", dome,
                "Rotated cylinder with a tangent hemispherical dome.",
                "spherical_segment", rotation=ROTATION)
    add_profile("capsule_rotated",
                [(0, -12), ("arc", (d, -d), (12, 0)), (12, 20),
                 ("arc", (d, 20 + d), (0, 32))],
                "Rotated capsule: a cylinder with two tangent hemispherical domes.",
                "spherical_segment", rotation=CAPSULE_ROTATION)
    add_profile("stepped_dome_rotated",
                [(0, 0), (14, 0), (14, 5), (12, 5), (12, 20),
                 ("arc", (d, 20 + d), (0, 32))],
                "Rotated stepped cylinder with a tangent hemispherical dome.",
                "spherical_segment", rotation=ROTATION)
    lower, upper = p(-40), p(40)
    add_profile("cylinder_spherical_zone",
                [(0, 0), (lower[0], 0), lower, ("arc", p(0), upper),
                 (upper[0], 36), (0, 36)],
                "Spherical zone between two cylinders.", "spherical_segment")
    add_profile("cone_spherical_cap_rotated",
                [(0, 0), (16, 0), p(30), ("arc", p(60), (0, 32))],
                "Rotated cone topped by a spherical cap.",
                "spherical_segment", rotation=ROTATION)
    add_profile("torus_fillet_spherical_dome_rotated",
                [(0, 0), (12, 0), (12, 3),
                 ("arc", (14 - np.sqrt(2), 3 + np.sqrt(2)), (14, 5)),
                 (14, 18), (12, 18), (12, 20),
                 ("arc", p(45), (0, 32))],
                "Rotated multi-feature solid with a toroidal fillet and a spherical dome.",
                "spherical_segment", rotation=ROTATION)
    add_profile("cylinder_dome_through_bore_rotated",
                [(3, 0), (12, 0), (12, 20),
                 ("arc", p(60), (3, 20 + np.sqrt(144 - 9)))],
                "Rotated cylinder and spherical dome with a coaxial through-bore.",
                "spherical_segment", 0, ROTATION)
    return shapes


def export_mesh(shape, path, rotation=None):
    # Tessellate before rotating, as the regression tests do.
    cq.exporters.export(shape, path, tolerance=TOL, angularTolerance=ANG)
    mesh = trimesh.load(path, file_type="stl", process=True)
    v = np.asarray(mesh.vertices, dtype=np.float64)
    f = np.asarray(mesh.faces, dtype=np.int64)
    # OCCT emits collapsed triangles at cone and sphere poles.
    f = f[(f[:, 0] != f[:, 1]) & (f[:, 1] != f[:, 2])
          & (f[:, 2] != f[:, 0])]
    matrix = transform(rotation)
    if rotation is not None:
        v = v @ matrix[:3, :3].T + matrix[:3, 3]
    stl_io.write_binary_stl(path, v, f)
    with open(path, "rb") as fh:
        data = fh.read()
    count = struct.unpack_from("<I", data, 80)[0]
    if len(data) != 84 + 50 * count:
        raise ValueError(f"{path}: not a complete binary STL")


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

    for name, (shape, params, euler, rotation) in build_shapes().items():
        filename = f"{name}__{LEVEL}.stl"
        path = os.path.join(out, filename)
        export_mesh(shape, path, rotation)

        placed = shape
        if rotation is not None:
            angle, axis = rotation
            placed = shape.rotate((0, 0, 0), tuple(axis), angle).translate(
                tuple(TRANSLATION))
        step_path = os.path.join(out, name + ".step")
        cq.exporters.export(placed, step_path)
        with open(step_path, "r", encoding="utf-8") as fh:
            text = fh.read()
        text = re.sub(r"(FILE_NAME\('[^']*',\s*')[^']*(')",
                      r"\g<1>1970-01-01T00:00:00\g<2>", text, count=1)
        with open(step_path, "w", encoding="utf-8") as fh:
            fh.write(text)

        imported = cq.importers.importStep(step_path)
        got = imported.solids().vals()
        expected = sum(mf.volume(s) for s in shape.Solids())
        measured = sum(mf.volume(s) for s in got)
        rel = abs(measured - expected) / expected
        valid = (len(got) == len(shape.Solids()) and len(got) > 0
                 and all(mf.is_valid(s) for s in got) and mf.is_valid(placed))
        bad = sum(mf.non_manifold_edges(s) for s in got)
        apex_edges = sum(degenerate_edges(s) for s in got)
        types = face_hist(placed.wrapped)

        st = stl_io.mesh_stats(stl_io.read_faces(path))
        mesh = trimesh.load(path, file_type="stl", process=True)
        mesh_rel = abs(st["volume"] - expected) / expected
        boxes = [s.BoundingBox() for s in got]
        step_bounds = np.array([
            [min(b.xmin for b in boxes), min(b.ymin for b in boxes),
             min(b.zmin for b in boxes)],
            [max(b.xmax for b in boxes), max(b.ymax for b in boxes),
             max(b.zmax for b in boxes)]])
        bounds_ok = bool(np.max(np.abs(mesh.bounds - step_bounds)) < 0.1)
        mesh_ok = (st["watertight"] and st["euler"] == euler
                   and mesh.is_watertight and mesh.is_winding_consistent
                   and mesh.volume > 0 and mesh_rel < 0.005 and bounds_ok)
        ok = bool(valid and bad in (0, apex_edges) and rel < 1e-6 and mesh_ok)
        print(f"{name}: vol={measured:.4f} valid={valid} nonmanifold={bad} "
              f"types={dict(types)} triangles={st['triangles']} "
              f"watertight={st['watertight']} euler={st['euler']} "
              f"bounds_ok={bounds_ok} {'OK' if ok else 'FAIL'}", flush=True)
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
            "shells": sum(len(s.Shells()) for s in got),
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
                "tolerance": TOL, "angular_tolerance": ANG,
                "file": relpath(path), "format": "binary",
                "subdivisions": 0,
                "triangles": st["triangles"], "vertices": st["vertices"],
                "volume": st["volume"], "rel_vol_error": mesh_rel,
                "watertight": bool(st["watertight"]), "euler": st["euler"],
            }
        }

    if default:
        with open(MANIFEST) as fh:
            manifest = json.load(fh)
        manifest["synthetic_revolved"] = section
        write_json(MANIFEST, manifest)
    else:
        write_json(os.path.join(out, "manifest.json"), section)
    print(f"ALL FIXTURES VALID -> {out}")


if __name__ == "__main__":
    main()
