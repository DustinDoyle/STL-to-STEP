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
from solids import face_hist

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

    def add(name, solid, params, expected_vol, expected_euler=2):
        shapes[name] = ([as_solid(solid)], params, expected_vol, expected_euler)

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

    # ---- adversarial shapes (open items #2/#3): holes, fillets, chamfers,
    # off-origin/rotated placement, multi-body.  Exact expected volumes:
    #   plate_holes   = L*W*H - n*pi*hr^2*H            (genus n -> euler 2-2n)
    #   filleted_box4 = L*W*H - 4*(1-pi/4)*r^2*H       (4 vertical edges)
    #   filleted_box_all: Minkowski sum of core box (L-2r,W-2r,H-2r) with a
    #     ball r -> Steiner formula: abc + 2(ab+bc+ca)r + pi*r^2*(a+b+c)
    #     + (4/3)*pi*r^3
    #   chamfered_box = L*W*H - 4*(c^2/2)*H
    #   rotated_cyl   = pi*R^2*H (placement must not change volume)
    #   twobody_cyl   = plate_holes + pi*R^2*H, euler = (2-2*4) + 2 = -4

    def plate_holes_solid():
        p = cq.Solid.makeBox(60, 40, 10, cq.Vector(-30, -20, 0))
        for hx, hy in ((15, 10), (15, -10), (-15, 10), (-15, -10)):
            p = p.cut(cq.Solid.makeCylinder(4, 10, cq.Vector(hx, hy, 0)))
        return as_solid(p)

    plate_vol = 60 * 40 * 10 - 4 * math.pi * 16 * 10
    add("plate_holes", plate_holes_solid(),
        {"type": "plate_holes", "dims": [60, 40, 10], "hole_R": 4.0,
         "hole_centres_xy": [[15, 10], [15, -10], [-15, 10], [-15, -10]],
         "genus": 4}, plate_vol, expected_euler=2 - 2 * 4)

    box = cq.Workplane("XY").box(60, 40, 20, centered=(True, True, False))
    # 4 vertical edges filleted r=5: removal 4*(1-pi/4)*25*20 = 0.90% of the
    # box volume -- just UNDER reconstruct.py's 1% vol_tol, so the box rule
    # accepts this shape as a pure box (documented tolerance edge case; see
    # work/FILLETS.md). filleted_box_all removes 5.0% -> rejected.
    add("filleted_box4", as_solid(box.edges("|Z").fillet(5)),
        {"type": "filleted_box", "edges": "4_vertical", "fillet_R": 5.0,
         "dims": [60, 40, 20]}, 48000 - 4 * (1 - math.pi / 4) * 25 * 20)
    add("filleted_box_all", as_solid(box.edges().fillet(5)),
        {"type": "filleted_box", "edges": "all_12", "fillet_R": 5.0,
         "dims": [60, 40, 20]},
        50 * 30 * 10 + 2 * (50 * 30 + 30 * 10 + 10 * 50) * 5
        + math.pi * 25 * 90 + (4.0 / 3.0) * math.pi * 125)

    add("chamfered_box", as_solid(box.edges("|Z").chamfer(5)),
        {"type": "chamfered_box", "edges": "4_vertical", "chamfer": 5.0,
         "dims": [60, 40, 20]}, 48000 - 4 * 12.5 * 20)

    # cylinder with a non-axis-aligned axis + off-origin base: exercises hinge
    # axis quantisation (dec=3), the perp_basis angle frame, and cq placement.
    add("rotated_cyl",
        cq.Solid.makeCylinder(8, 40, cq.Vector(10, -5, 7), cq.Vector(1, 1, 1)),
        {"type": "cylinder_rotated", "R": 8.0, "H": 40.0,
         "axis": [1, 1, 1], "base": [10, -5, 7]}, math.pi * 64 * 40)

    # cylinder with a filleted top rim: the rim fillet is a TORUS band (the
    # only toroidal case in the fixture set -- fillets on curved edges of
    # real parts look like this).  Closed form for R=10, H=30, fillet r=3:
    #   z in [0, H-r]: full disc of radius R   -> pi*R^2*(H-r) = 2700*pi
    #   z in [H-r, H]: radius (R-r)+sqrt(r^2-u^2), u = z-(H-r) in [0, r]
    #     -> pi * int_0^r (7+sqrt(9-u^2))^2 du = pi*(165 + 31.5*pi)
    #        (int_0^3 sqrt(9-u^2) du = quarter-disc area 9*pi/4)
    #   V = 2865*pi + 31.5*pi^2  (generator cross-checks vs measured)
    add("filleted_cyl",
        as_solid(cq.Workplane("XY").circle(10).extrude(30)
                 .edges(">Z").fillet(3)),
        {"type": "filleted_cylinder", "R": 10.0, "H": 30.0, "fillet_r": 3.0,
         "band": "torus"}, 2865 * math.pi + 31.5 * math.pi ** 2)

    # two disjoint solids (MP5 v1 analogue) WITH a cylindrical feature:
    # holed plate + R10xH30 cylinder, 20 mm air gap -> euler -6 + 2 = -4.
    shapes["twobody_cyl"] = (
        [plate_holes_solid(),
         cq.Solid.makeCylinder(10, 30, cq.Vector(60, 0, 0))],
        {"type": "two_solids", "members": ["plate_holes", "cyl_R10_H30"],
         "gap_mm": 20}, plate_vol + math.pi * 100 * 30,
        (2 - 2 * 4) + 2)

    return shapes


def main():
    os.makedirs(OUT, exist_ok=True)
    shapes = build_shapes()
    manifest = {"generator": os.path.basename(__file__), "shapes": {}}
    all_ok = True
    for name, (shape_solids, params, expected_vol, expected_euler) in shapes.items():
        path = os.path.join(OUT, name + ".step")
        comp = cq.Compound.makeCompound(shape_solids)
        cq.exporters.export(comp, path)
        s = cq.importers.importStep(path)
        got = s.solids().vals()
        v = sum(volume(sol) for sol in got)
        bad = non_manifold_edges(comp)
        valid = is_valid(comp) and len(got) == len(shape_solids)
        rel = abs(v - expected_vol) / expected_vol
        ok = valid and rel < 1e-6
        all_ok &= ok
        types = face_hist(comp.wrapped)
        manifest["shapes"][name] = {
            "params": params,
            "expected_volume": expected_vol,
            "measured_volume": v,
            "rel_vol_error": rel,
            "expected_euler": expected_euler,
            "solids": len(got),
            "surface_types": {k: types[k] for k in sorted(types)},
            "faces": len(s.faces().vals()),
            "edges": len(s.edges().vals()),
            "verts": len(s.vertices().vals()),
            "valid": valid,
            "edges_with_incidence_ne_2": bad,
            "ok": ok,
        }
        print(f"{name:20s} vol={v:12.4f} expected={expected_vol:12.4f} "
              f"rel_err={rel:.2e} valid={valid} inc!=2 edges={bad} "
              f"faces={manifest['shapes'][name]['faces']} "
              f"types={manifest['shapes'][name]['surface_types']} "
              f"{'OK' if ok else 'FAIL'}")
    manifest["stl_exports"] = export_stls(shapes)
    all_ok &= export_stls_ok(manifest)
    manifest_path = os.path.join(OUT, "manifest.json")
    if os.path.isfile(manifest_path):
        with open(manifest_path) as fh:
            previous = json.load(fh)
        # Preserve top-level sections this script does not produce itself:
        # synthetic_plates / synthetic_revolved (other generators) and
        # user_stl (hand-added ground truth, e.g. the Angle_Bracket_Fillet
        # family). setdefault keeps the freshly generated values for keys
        # this script owns (generator, shapes, stl_exports).
        for key, value in previous.items():
            manifest.setdefault(key, value)
    with open(manifest_path, "w") as fh:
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
    for name, (shape_solids, params, expected_vol, expected_euler) in shapes.items():
        comp = cq.Compound.makeCompound(shape_solids)
        entries = {}
        for tag, tol, ang in STL_LEVELS:
            path = os.path.join(stl_dir, f"{name}__{tag}.stl")
            comp.exportStl(path, tolerance=tol, angularTolerance=ang,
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
    """Mesh-path sanity: every exported STL must be watertight with the Euler
    characteristic expected for its topology (euler = 2 - 2*genus per closed
    component; disjoint components add).  Most fixtures are genus 0 (euler 2);
    plate_holes is genus 4 (euler -6) and twobody_cyl is plate+cylinder
    (euler -4 + 2 = -4)."""
    ok = True
    for name, entries in manifest["stl_exports"].items():
        exp_euler = manifest["shapes"][name].get("expected_euler", 2)
        for tag, e in entries.items():
            if not (e["watertight"] and e["euler"] == exp_euler):
                print(f"  STL FAIL {name} {tag}: watertight={e['watertight']} "
                      f"euler={e['euler']} (want {exp_euler})")
                ok = False
    return ok


if __name__ == "__main__":
    main()