#!/usr/bin/env python3
"""
reconstruct.py -- rebuild parametric primitives from segmentation JSON.

Consumes the patch lists exported by hinge.py (cylinders) and planes.py
(planes) and rebuilds analytic geometry with cadquery:

  * cylinder patches -> full cylinder or angular-sector solid, placed by
    axis / on-axis point / axial span / angular start+span

Angle convention: angle_start_deg/span are measured in the perp_basis frame
of the patch axis (e1 = a x t, e2 = a x e1; counter-clockwise from e1
toward e2), the same frame hinge.py fits in -- so a sector patch rebuilt
here covers exactly the source faces' angular extent. axial_span values are
offsets from the patch's on-axis point, not absolute coordinates.
  * plane patches    -> axis-aligned boxes, per solid, conservatively:
    within one solid, a box is emitted only when all three axis families
    carry exactly two distinct offset levels each AND the box volume matches
    the source solid's volume within 1% (rejects faceted-cylinder false
    positives, holes and notches)

Validation (AGENTS.md): per-solid manifold/watertight check on the output,
volume comparison vs the source STEP, and vertex deviation of the source
faces against the reconstructed surfaces. STEP sources get a pre-flight
geomType histogram: faceted/mesh-in-STEP inputs are flagged, because their
"analytic" rebuilds are fits to a mesh approximation, not exact geometry.

Usage:
  python reconstruct.py cyl.json [plane.json ...] [-o out.step] [--full-span 350]

face_ids in the JSON index the source STEP's importStep face order; the
deviation check re-opens the source and relies on that order being stable
for the same file + OCP version.
"""
import json
import os
import sys
from collections import Counter, defaultdict

import numpy as np

from hinge import perp_basis
from solids import static


def load_patches(paths):
    """-> list of patch dicts, each tagged with '_source' (the JSON's source)."""
    patches = []
    for p in paths:
        with open(p) as fh:
            doc = json.load(fh)
        if doc.get("schema") != 1:
            raise ValueError(f"unexpected schema in {p}: {doc.get('schema')}")
        for pt in doc["patches"]:
            pt["_source"] = doc["source"]
            patches.append(pt)
    return patches


# ---------- cylinder patches ----------

def build_cylinder(pt, full_span=350.0):
    """One cylinder patch dict -> (cq.Solid, kind) with kind in {full, sector}."""
    import cadquery as cq
    a = np.asarray(pt["axis"], float)
    a = a / np.linalg.norm(a)
    R = float(pt["radius"])
    t0, t1 = (float(x) for x in pt["axial_span"])
    h = abs(t1 - t0)
    base = np.asarray(pt["point"], float) + a * min(t0, t1)
    span = float(pt["angle_span_deg"])
    if span >= full_span or pt.get("full_circle", False):
        return cq.Solid.makeCylinder(R, h, cq.Vector(*base), cq.Vector(*a), 360.0), "full"
    # sector: arc + two radial edges on the plane (origin=base, x=e1, y=e2)
    e1, _ = perp_basis(a)
    pl = cq.Plane(cq.Vector(*base), cq.Vector(*e1), cq.Vector(*a))
    t_start = np.radians(float(pt.get("angle_start_deg", 0.0)))
    t_end = t_start + np.radians(span)
    t_mid = 0.5 * (t_start + t_end)
    p0 = (R * np.cos(t_start), R * np.sin(t_start))
    pm = (R * np.cos(t_mid), R * np.sin(t_mid))
    p1 = (R * np.cos(t_end), R * np.sin(t_end))
    wp = (cq.Workplane(pl).moveTo(*p0).threePointArc(pm, p1)
          .lineTo(0, 0).close().extrude(h))
    solid = wp.val()
    if isinstance(solid, cq.Compound):
        solid = solid.Solids()[0]
    return solid, "sector"


# ---------- plane patches -> axis-aligned boxes ----------

def solid_group_key(p):
    """Group key for per-solid analysis: (source file, solid index). Solid
    indices are per-file, so they must never be pooled across sources."""
    return (p.get("_source"), p.get("solid", -1))


def build_boxes(plane_patches, axis_tol=0.999, solid_volumes=None, vol_tol=0.01):
    """Conservative per-solid box detection: within each solid, emit one box
    only when all three axis families carry exactly two distinct offset
    levels. Concave shapes (L/Tetris pieces) and notches create extra levels
    and are rejected.

    When solid_volumes {(source, solid_id): volume} is given, a candidate box
    must also match its source solid's volume within vol_tol (relative). This
    catches the false positive the level rule alone cannot: a finely faceted
    cylinder whose axis-aligned facets collapse to 2 levels/axis (e.g. a
    96-gon prism -> box volume ~27% too large). Holes/notches that remove
    material are rejected by the same guard.
    -> (list of ((source, solid_id), x0,x1,y0,y1,z0,z1), {key: info dict})"""
    groups = defaultdict(list)
    for p in plane_patches:
        groups[solid_group_key(p)].append(p)
    boxes, infos = [], {}
    for key in sorted(groups, key=lambda k: (str(k[0]), k[1])):
        levels = {0: set(), 1: set(), 2: set()}
        skipped = 0
        for p in groups[key]:
            n = np.asarray(p["normal"], float)
            dom = int(np.argmax(np.abs(n)))
            if abs(n[dom]) < axis_tol:
                skipped += 1
                continue
            # canonical normals carry +1 on the dominant component, so the
            # patch offset *is* the coordinate along that axis
            levels[dom].add(round(float(p["offset"]), 3))
        ok = all(len(levels[k]) == 2 for k in (0, 1, 2))
        vol_ratio = float("nan")
        if ok and solid_volumes is not None:
            src_vol = solid_volumes.get(key)
            if src_vol:
                (x0, x1), (y0, y1), (z0, z1) = (sorted(levels[k]) for k in (0, 1, 2))
                vol_ratio = ((x1 - x0) * (y1 - y0) * (z1 - z0)) / src_vol
                ok = abs(vol_ratio - 1.0) <= vol_tol
        if ok:
            (x0, x1), (y0, y1), (z0, z1) = (sorted(levels[k]) for k in (0, 1, 2))
            boxes.append((key, x0, x1, y0, y1, z0, z1))
        infos[key] = {"n_patches": len(groups[key]),
                      "levels": {k: sorted(v) for k, v in levels.items()},
                      "non_axis_aligned": skipped, "box_found": ok,
                      "vol_ratio": vol_ratio}
    return boxes, infos


# ---------- validation ----------

def check_manifold(shape):
    """Every edge must be shared by exactly two faces -> closed manifold.

    main() calls this PER SOLID (not compound-wide): a compound of disjoint
    solids is only as watertight as its worst member, and per-solid counts
    say which primitive class is broken.
    """
    from OCP.TopExp import TopExp
    from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape
    from OCP.TopAbs import TopAbs_ShapeEnum
    m = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(shape.wrapped, TopAbs_ShapeEnum.TopAbs_EDGE,
                                    TopAbs_ShapeEnum.TopAbs_FACE, m)
    bad = sum(1 for i in range(1, m.Extent() + 1) if m.FindFromIndex(i).Extent() != 2)
    return bad


def preflight_geomtype(src, shape):
    """Log the geomType histogram of a STEP source (mirrors cylfit.py's
    VERDICT) and flag faceted/mesh-in-STEP inputs.

    A STEP with many faces but ZERO analytic curved surfaces
    (CYLINDER/SPHERE/TORUS/CONE) is a tessellated export: hinge.py's
    band detector still finds faceted cylinder bands in it, but the
    "reconstructed" primitives are then fits to a mesh approximation, not
    exact geometry -- exact analytic rebuild is unsupported for such files.
    The face-count guard keeps legitimately planar-only analytic parts
    (cube_20: 6 PLANE faces) from tripping the warning.
    """
    faces = shape.faces().vals()
    hist = Counter(str(f.geomType()) for f in faces)
    print(f"  preflight {os.path.basename(src)}: faces={len(faces)} "
          f"geomType={dict(hist.most_common())}")
    curved = sum(n for t, n in hist.items()
                 if any(k in t.upper() for k in ("CYL", "SPHERE", "TORUS", "CONE")))
    if len(faces) >= 100 and curved == 0:
        print(f"    WARNING: {src} looks like a faceted mesh in STEP "
              f"({len(faces)} faces, 0 analytic curved surfaces) -- exact "
              f"reconstruction unsupported; recovered primitives are fits, "
              f"not geometry")
    return hist


def source_faces(source):
    """Face list of a source file (STEP or STL), same deterministic order
    the segmentation saw (stl_io.load_faces dispatches on extension)."""
    import stl_io
    return stl_io.load_faces(source)


def deviation_report(patches, source_cache):
    """Vertex deviation of source faces vs the reconstructed surfaces."""
    cyl_dev, pln_dev, covered = [], [], set()
    for p in patches:
        fids = p["face_ids"]
        covered.update(fids)
        # Do NOT "simplify" to source_cache.setdefault(src, source_faces(src)):
        # setdefault evaluates its default eagerly, re-reading + re-orienting
        # the whole source once per patch -- O(patches*faces) OCP calls
        # (measured: ~4 min on a 2K-tri STL, ~40 min on a 10K one,
        # effectively unbounded on 200K-tri inputs).  Explicit test instead.
        src = p["_source"]
        if src not in source_cache:
            source_cache[src] = source_faces(src)
        faces = source_cache[src]
        if fids and (min(fids) < 0 or max(fids) >= len(faces)):
            raise ValueError(f"patch face_ids out of range for {p['_source']}: "
                             f"got [{min(fids)}..{max(fids)}], have {len(faces)} faces")
        pts = []
        for i in fids:
            pts += [(v.Center().x, v.Center().y, v.Center().z)
                    for v in faces[i].Vertices()]
        if not pts:
            continue
        P = np.asarray(pts, float)
        if p["type"] == "cylinder":
            a = np.asarray(p["axis"], float); a /= np.linalg.norm(a)
            d = P - np.asarray(p["point"], float)
            radial = np.linalg.norm(d - np.outer(d @ a, a), axis=1)
            dev = np.abs(radial - float(p["radius"]))
            cyl_dev.append((float(dev.max()), float(np.sqrt((dev ** 2).mean())),
                            len(fids), float(p["radius"])))
        else:
            n = np.asarray(p["normal"], float)
            dev = np.abs(P @ n - float(p["offset"]))
            pln_dev.append((float(dev.max()), float(p["area"]), len(fids)))
    return cyl_dev, pln_dev, covered


# ---------- main ----------

def main(json_paths, out_path="reconstructed.step", full_span=350.0, axis_tol=0.999):
    import cadquery as cq
    from OCP.GProp import GProp_GProps
    from OCP.BRepGProp import BRepGProp

    patches = load_patches(json_paths)
    cyl = [p for p in patches if p["type"] == "cylinder"]
    pln = [p for p in patches if p["type"] == "plane"]
    print(f"loaded {len(patches)} patches: {len(cyl)} cylinder, {len(pln)} plane")

    solids = []
    for pt in cyl:
        sol, kind = build_cylinder(pt, full_span)
        solids.append(sol)
        print(f"  cylinder R={pt['radius']:.4f} span={pt['angle_span_deg']:.1f}deg "
              f"h={abs(pt['axial_span'][1]-pt['axial_span'][0]):.3f} -> {kind} solid "
              f"(vol={sol.Volume():.4f})")
    # per-source solid volumes for the box volume cross-check (same
    # file+OCP-version determinism contract as the face_ids order).
    # STL sources have no solids: the welded-mesh volume (divergence
    # theorem) stands in for the solid volume under key (src, -1), which
    # is exactly the group key STL plane patches carry.
    import stl_io
    solid_volumes = {}
    for src in sorted({p["_source"] for p in patches}, key=str):
        if stl_io.is_stl(src):
            st = stl_io.mesh_stats(stl_io.read_faces(src))
            solid_volumes[(src, -1)] = st["volume"]
            print(f"  mesh input {os.path.basename(src)}: triangles={st['triangles']}"
                  f"  watertight={st['watertight']}"
                  f"  non-manifold edges={st['non_manifold_edges']}"
                  f"  signed volume={st['volume']:.4f}")
        else:
            s = cq.importers.importStep(src)
            preflight_geomtype(src, s)
            for i, sol in enumerate(s.solids().vals()):
                g = GProp_GProps(); static(BRepGProp, "VolumeProperties", sol.wrapped, g)
                solid_volumes[(src, i)] = g.Mass()
    boxes, infos = build_boxes(pln, axis_tol, solid_volumes=solid_volumes)
    for (key, x0, x1, y0, y1, z0, z1) in boxes:
        solids.append(cq.Solid.makeBox(x1 - x0, y1 - y0, z1 - z0,
                                       cq.Vector(x0, y0, z0)))
    n_box_solids = sum(1 for i in infos.values() if i["box_found"])
    print(f"  plane patches: {len(pln)} across {len(infos)} solid group(s) "
          f"-> boxes in {n_box_solids} solid(s)")
    for key in sorted(infos, key=lambda k: (str(k[0]), k[1])):
        i = infos[key]
        vr = i["vol_ratio"]
        print(f"    solid {key[1]:>4d} [{key[0] or '-'}]: "
              f"patches={i['n_patches']:6d}  "
              f"levels/axis={[len(i['levels'][k]) for k in (0, 1, 2)]}  "
              f"non-axis-aligned={i['non_axis_aligned']:6d}  "
              f"vol_ratio={vr:.6f}  box={'YES' if i['box_found'] else 'no'}")

    if not solids:
        print(f"\nSUMMARY: 0 solids reconstructed (cylinders={len(cyl)}, "
              f"boxes={n_box_solids}) -- NOTHING TO RECONSTRUCT, no output written")
        return
    comp = cq.Compound.makeCompound(solids)
    cq.exporters.export(comp, out_path)

    # --- validation: per-solid manifold check (AGENTS.md) ---
    bad_per_solid = [check_manifold(s) for s in solids]
    bad = sum(bad_per_solid)
    n_bad_solids = sum(1 for b in bad_per_solid if b)
    print(f"\nSUMMARY: output={out_path}  solids={len(solids)} "
          f"(cylinders={len(cyl)}, boxes={n_box_solids})  "
          f"non-manifold: {n_bad_solids}/{len(solids)} solid(s), {bad} edge(s) "
          f"-> {'WATERTIGHT/MANIFOLD' if bad == 0 else 'NOT MANIFOLD'}")
    out_vol = sum(s.Volume() for s in solids)
    src_vol = sum(solid_volumes.values())
    print(f"volume: source={src_vol:.4f}  reconstructed={out_vol:.4f}  "
          f"ratio={out_vol / src_vol if src_vol else float('nan'):.6f}")

    cache = {}
    cyl_dev, pln_dev, covered = deviation_report(patches, cache)
    if cyl_dev:
        worst = max(cyl_dev, key=lambda t: t[0])
        print(f"cylinder deviation (source verts -> fitted surface): "
              f"max={worst[0]:.3e} rms~{np.mean([t[1] for t in cyl_dev]):.3e} "
              f"over {len(cyl_dev)} patches")
    if pln_dev:
        worst = max(pln_dev, key=lambda t: t[0])
        print(f"plane deviation: max={worst[0]:.3e} over {len(pln_dev)} patches")
    n_src = sum(len(f) for f in cache.values())
    print(f"face coverage: {len(covered)} / {n_src} source faces "
          f"({100.0 * len(covered) / max(n_src, 1):.1f}%)")


if __name__ == "__main__":
    args = sys.argv[1:]
    out_path, full_span, json_paths = "reconstructed.step", 350.0, []
    i = 0
    while i < len(args):
        if args[i] == "-o":
            out_path = args[i + 1]; i += 2
        elif args[i] == "--full-span":
            full_span = float(args[i + 1]); i += 2
        else:
            json_paths.append(args[i]); i += 1
    if not json_paths:
        sys.exit(__doc__)
    main(json_paths, out_path, full_span)
