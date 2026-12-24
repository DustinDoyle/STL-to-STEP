#!/usr/bin/env python3
"""Generate ground-truth test shapes with exactly known dimensions -> fixtures/.

Each shape is built analytically with cadquery, exported as STEP, re-imported
and validated (watertight/manifold per AGENTS.md; volume vs the closed-form
expectation). fixtures/manifest.json records parameters + measurements so the
pipeline tests can assert recovered geometry against ground truth.

Usage: python make_fixtures.py
"""
import json
import math
import os

import cadquery as cq
from OCP.TopExp import TopExp
from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape
from OCP.TopAbs import TopAbs_ShapeEnum
from OCP.GProp import GProp_GProps
from OCP.BRepGProp import BRepGProp

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")


def non_manifold_edges(shape):
    m = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(shape.wrapped, TopAbs_ShapeEnum.TopAbs_EDGE,
                                    TopAbs_ShapeEnum.TopAbs_FACE, m)
    return sum(1 for i in range(1, m.Extent() + 1)
               if m.FindFromIndex(i).Extent() != 2)


def volume(solid):
    g = GProp_GProps()
    BRepGProp.VolumeProperties_s(solid.wrapped, g)
    return g.Mass()


def as_solid(shape):
    if isinstance(shape, cq.Workplane):
        shape = shape.val()
    return shape.Solids()[0] if isinstance(shape, cq.Compound) else shape


def is_valid(shape):
    from OCP.BRepCheck import BRepCheck_Analyzer
    return BRepCheck_Analyzer(shape.wrapped).IsValid()


def prism_from_profile(pts, h):
    return as_solid(cq.Workplane("XY").polyline(pts).close().extrude(h))


def build_shapes():
    shapes = {}

    def add(name, solid, params, expected_vol):
        shapes[name] = (as_solid(solid), params, expected_vol)

    add("cube_20", cq.Solid.makeBox(20, 20, 20),
        {"type": "box", "dims": [20, 20, 20]}, 20 ** 3)

    add("cyl_R10_H30", cq.Solid.makeCylinder(10, 30),
        {"type": "cylinder", "R": 10, "H": 30, "axis": "Z"}, math.pi * 100 * 30)

    add("cone_R10_H25", cq.Solid.makeCone(10, 0, 25),
        {"type": "cone", "R_base": 10, "H": 25, "axis": "Z"},
        math.pi / 3 * 100 * 25)

    # pill / capsule: cylinder R=5 L=20 (Z 0..20) + outward hemispherical
    # end caps -> total length 30; V = pi*R^2*L + (4/3)*pi*R^3
    # (makeSphere latitude angles: bottom cap -90..0, top cap 0..90)
    r, L = 5.0, 20.0
    pill = (cq.Solid.makeSphere(r, cq.Vector(0, 0, 0), angleDegrees1=-90,
                                angleDegrees2=0)
            .fuse(cq.Solid.makeCylinder(r, L, cq.Vector(0, 0, 0), cq.Vector(0, 0, 1)))
            .fuse(cq.Solid.makeSphere(r, cq.Vector(0, 0, L))))
    add("pill_R5_L20", pill,
        {"type": "capsule", "R": r, "cyl_L": L, "total_L": L + 2 * r, "axis": "Z"},
        math.pi * r * r * L + (4.0 / 3.0) * math.pi * r ** 3)

    # football: prolate spheroid, semi-axes b=10 (radial) x a=30 (long, Z).
    # V = (4/3)*pi*b^2*a. Profile = half-ellipse (x>=0) in the XZ plane,
    # closed by a segment ON the revolve axis, revolved 360 deg about global Z.
    # (Revolve axis points are GLOBAL coords; revolving the full ellipse about
    # its major axis would cancel -- hence the half profile.)
    half = cq.Edge.makeEllipse(10, 30, cq.Vector(0, 0, 0), cq.Vector(0, 1, 0),
                               cq.Vector(1, 0, 0), -90, 90)
    axis_seg = cq.Edge.makeLine(cq.Vector(0, 0, -30), cq.Vector(0, 0, 30))
    prof = cq.Face.makeFromWires(cq.Wire.assembleEdges([half, axis_seg]))
    football = cq.Solid.revolve(prof, 360, cq.Vector(0, 0, 0), cq.Vector(0, 0, 1))
    add("football_b10_a30", football,
        {"type": "prolate_spheroid", "b": 10, "a": 30, "axis": "Z"},
        (4.0 / 3.0) * math.pi * 100 * 30)

    # Tetris pieces, unit cube = 20 mm
    add("tetris_L", prism_from_profile(
        [(0, 0), (40, 0), (40, 20), (20, 20), (20, 40), (0, 40)], 20),
        {"type": "tetris_L", "unit": 20, "cubes": 3, "H": 20}, 3 * 20 ** 3)
    add("tetris_T", prism_from_profile(
        [(0, 0), (60, 0), (60, 20), (40, 20), (40, 40), (20, 40),
         (20, 20), (0, 20)], 20),
        {"type": "tetris_T", "unit": 20, "cubes": 4, "H": 20}, 4 * 20 ** 3)

    # faceted cylinder: regular 96-gon prism, R_circ=5, H=40, axis Z.
    # This is what a tessellated STL cylinder looks like: hinge.py must
    # recover it as one true-cylinder patch (R=5), and the box rule must
    # NOT fire (its axis-aligned facets give 2 levels/axis; the volume
    # guard catches it: box vol is 4*cos^2(pi/96)/pi ~ 1.27x too large).
    n, R, H = 96, 5.0, 40.0
    pts = [(R * math.cos(2 * math.pi * k / n), R * math.sin(2 * math.pi * k / n))
           for k in range(n)]
    add("prism96_R5_H40", prism_from_profile(pts, H),
        {"type": "prism96", "n": n, "R_circ": R, "H": H, "axis": "Z"},
        0.5 * n * R * R * math.sin(2 * math.pi / n) * H)

    return shapes


def main():
    os.makedirs(OUT, exist_ok=True)
    shapes = build_shapes()
    manifest = {"generator": os.path.basename(__file__), "shapes": {}}
    all_ok = True
    for name, (solid, params, expected_vol) in shapes.items():
        path = os.path.join(OUT, name + ".step")
        cq.exporters.export(cq.Compound.makeCompound([solid]), path)
        s = cq.importers.importStep(path)
        sol = s.solids().vals()[0]
        v = volume(sol)
        bad = non_manifold_edges(sol)
        valid = is_valid(sol)
        rel = abs(v - expected_vol) / expected_vol
        ok = valid and rel < 1e-6
        all_ok &= ok
        manifest["shapes"][name] = {
            "params": params,
            "expected_volume": expected_vol,
            "measured_volume": v,
            "rel_vol_error": rel,
            "faces": len(s.faces().vals()),
            "edges": len(s.edges().vals()),
            "verts": len(s.vertices().vals()),
            "valid": valid,
            "edges_with_incidence_ne_2": bad,
            "ok": ok,
        }
        print(f"{name:20s} vol={v:12.4f} expected={expected_vol:12.4f} "
              f"rel_err={rel:.2e} valid={valid} inc!=2 edges={bad} "
              f"faces={manifest['shapes'][name]['faces']} {'OK' if ok else 'FAIL'}")
    manifest["stl_exports"] = export_stls(shapes)
    all_ok &= export_stls_ok(manifest)
    with open(os.path.join(OUT, "manifest.json"), "w") as fh:
        json.dump(manifest, fh, indent=1)
    print(f"\n{'ALL FIXTURES VALID' if all_ok else 'SOME FIXTURES FAILED'} "
          f"-> {OUT}")


# (tag, linear_tol, angular_tol) levels for the mesh path:
# coarse/medium/fine tessellation.  Both must DECREASE together:
# BRepMesh_IncrementalMesh re-meshes when the linear deflection tightens
# (applying the angular tolerance current at that call), but ignores
# angular-only changes -- so a sweep varying only one knob stalls.
# NOTE: relative=True (cadquery's exportStl default) scales the deflection
# by edge size and collapses the football's mesh to 146 degenerate
# triangles at tol=1.0; absolute deflection is predictable.
STL_LEVELS = [("coarse", 1.0, 0.5), ("medium", 0.1, 0.1),
              ("fine", 0.01, 0.02)]


def export_stls(shapes):
    """Export every shape as binary STL at three deflection levels into
    fixtures/stl/; return the manifest section (measured per export)."""
    import stl_io
    stl_dir = os.path.join(OUT, "stl")
    os.makedirs(stl_dir, exist_ok=True)
    section = {}
    for name, (solid, params, expected_vol) in shapes.items():
        entries = {}
        for tag, tol, ang in STL_LEVELS:
            path = os.path.join(stl_dir, f"{name}__{tag}.stl")
            solid.exportStl(path, tolerance=tol, angularTolerance=ang,
                            relative=False)
            st = stl_io.mesh_stats(stl_io.read_faces(path))
            rel = abs(st["volume"] - expected_vol) / expected_vol
            entries[tag] = {"tolerance": tol, "angular_tolerance": ang,
                           "file": os.path.basename(path),
                           "triangles": st["triangles"],
                           "vertices": st["vertices"],
                           "volume": st["volume"], "rel_vol_error": rel,
                           "watertight": st["watertight"],
                           "euler": st["euler"]}
            print(f"  stl {name:20s} {tag:6s} tol={tol:<5g} ang={ang:<5g} "
                  f"tri={st['triangles']:6d} vol={st['volume']:12.4f} "
                  f"rel_err={rel:.2e} watertight={st['watertight']} "
                  f"euler={st['euler']}")
        section[name] = entries
    return section


def export_stls_ok(manifest):
    """Mesh-path sanity: every exported STL must be watertight with Euler
    characteristic 2 (genus 0) -- these shapes are all simply-connected."""
    ok = True
    for name, entries in manifest["stl_exports"].items():
        for tag, e in entries.items():
            if not (e["watertight"] and e["euler"] == 2):
                print(f"  STL FAIL {name} {tag}: watertight={e['watertight']} "
                      f"euler={e['euler']}")
                ok = False
    return ok


if __name__ == "__main__":
    main()