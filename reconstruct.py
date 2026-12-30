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
  python reconstruct.py cyl.json [plane.json ...] [cones.json ...] [-o out.step] [--full-span 350]
  python reconstruct.py --route cyl.json [plane.json ...] [-o out.step]

Routing (choose_route / route_main, opt-in):
  This additive rebuild compounds disjoint primitives, so a hole is rebuilt
  as the hole-wall cylinder instead of being cut out of the body.  Parts
  with holes are accurate on assemble.py's subtractive path (base box or
  boss cylinder minus the hole/fillet tools).  The routing rule is:
    * "assemble"    when any cylinder patch is a hole
    * "reconstruct" when no hole is detected (additive primitives)
  A cylinder patch is a hole when it already carries feature_class "hole"
  (feature_classify.py), otherwise when assemble.classify_patch labels it
  "hole" (full-circle cylinder whose source normals point toward the axis).
  If the source cannot be re-opened and the patch has no feature_class,
  it is not counted as a hole.
  main() stays additive unless auto_route=True, so existing callers
  (test_fixtures.py calls reconstruct.main on plate_holes and twobody_cyl
  and checks the additive cylinder-sum volume) are unchanged.  CLI --route
  and route_main(json_paths, out_path=...) apply the rule.

cone_fit.py JSON (a "cones" list) may be passed alongside or instead of the
hinge/planes patch JSON. Each cone is rebuilt as a cone or frustum solid
along its fitted axis and axial span.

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
        # hinge.py / planes.py write "patches"; cone_fit.py writes "cones";
        # primitives.py writes "spheres" and "tori".
        if "patches" in doc:
            for pt in doc["patches"]:
                pt["_source"] = doc["source"]
                patches.append(pt)
        if "cones" in doc:
            for c in doc["cones"]:
                c = dict(c)
                c["_source"] = doc["source"]
                c.setdefault("type", "cone")
                patches.append(c)
        if "spheres" in doc:
            for s in doc["spheres"]:
                s = dict(s)
                s["_source"] = doc["source"]
                s.setdefault("type", "sphere")
                patches.append(s)
        if "tori" in doc:
            for t in doc["tori"]:
                t = dict(t)
                t["_source"] = doc["source"]
                t.setdefault("type", "torus")
                patches.append(t)
        if not any(k in doc for k in ("patches", "cones", "spheres", "tori")):
            raise KeyError(f"{p}: missing 'patches' (and no 'cones'/'spheres')")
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


# ---------- cone patches ----------

_CONE_R_EPS = 1e-7


def build_cone(pt):
    """One cone_fit dict -> cq.Solid cone or frustum.

    axial_span is measured from the on-axis ``point`` along ``axis``.
    radius_start belongs to axial_span[0], radius_end to axial_span[1].
    Radii smaller than 1e-7 (including a fitted apex slightly below zero)
    are clamped to 0 so OCCT can build a full cone. Equal positive radii
    fall back to a cylinder; OCCT MakeCone requires R1 != R2.
    """
    import cadquery as cq
    a = np.asarray(pt["axis"], float)
    a = a / np.linalg.norm(a)
    t0, t1 = (float(x) for x in pt["axial_span"])
    r0 = abs(float(pt["radius_start"]))
    r1 = abs(float(pt["radius_end"]))
    if t1 < t0:
        t0, t1 = t1, t0
        r0, r1 = r1, r0
    h = t1 - t0
    if h <= 1e-9:
        raise ValueError(f"cone axial span is degenerate: {pt['axial_span']}")
    if r0 < _CONE_R_EPS:
        r0 = 0.0
    if r1 < _CONE_R_EPS:
        r1 = 0.0
    if r0 == 0.0 and r1 == 0.0:
        raise ValueError("cone has zero radius at both ends")
    base = np.asarray(pt["point"], float) + a * t0
    if abs(r0 - r1) <= _CONE_R_EPS:
        return cq.Solid.makeCylinder(max(r0, r1), h, cq.Vector(*base), cq.Vector(*a), 360.0)
    return cq.Solid.makeCone(r0, r1, h, cq.Vector(*base), cq.Vector(*a), 360.0)


# ---------- sphere patches & optional solid fusion ----------

def build_sphere(pt):
    """One primitives.py sphere dict -> cq.Solid full sphere."""
    import cadquery as cq
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeSphere
    from OCP.gp import gp_Pnt
    c = np.asarray(pt["center"], float)
    r = float(pt["radius"])
    if r <= 0:
        raise ValueError(f"sphere patch has non-positive radius: {r}")
    return cq.Solid(BRepPrimAPI_MakeSphere(gp_Pnt(float(c[0]), float(c[1]), float(c[2])), r).Solid())


def build_torus(pt):
    """One primitives.py torus dict -> cq.Solid full torus.

    Partial major/minor patches are rebuilt as the full torus surface, the
    same way a partial spherical cap is rebuilt as a full sphere.  The
    deviation check still measures source vertices against that surface.
    """
    import cadquery as cq
    c = np.asarray(pt["center"], float)
    a = np.asarray(pt["axis"], float)
    n = float(np.linalg.norm(a))
    if n < 1e-12:
        raise ValueError("torus patch has a degenerate axis")
    a = a / n
    R = float(pt["major_radius"])
    r = float(pt["minor_radius"])
    if R <= 0 or r <= 0:
        raise ValueError(f"torus patch has non-positive radii: R={R}, r={r}")
    return cq.Solid.makeTorus(R, r, cq.Vector(*c), cq.Vector(*a))


def _bboxes_overlap(a, b, tol=1e-4):
    ba, bb = a.BoundingBox(), b.BoundingBox()
    return (
        ba.xmin <= bb.xmax + tol and bb.xmin <= ba.xmax + tol
        and ba.ymin <= bb.ymax + tol and bb.ymin <= ba.ymax + tol
        and ba.zmin <= bb.zmax + tol and bb.zmin <= ba.zmax + tol
    )


def fuse_solids(solids, tol=1e-4):
    """Iteratively fuse touching/overlapping solids, verifying BRepCheck validity.

    Disjoint solids stay separate. If a pairwise fuse produces an invalid or
    non-manifold result, the pair is left unfused rather than corrupting output.
    """
    if len(solids) <= 1:
        return list(solids)
    import cadquery as cq
    from OCP.BRepCheck import BRepCheck_Analyzer

    pool = list(solids)
    merged = True
    while merged and len(pool) > 1:
        merged = False
        for i in range(len(pool)):
            for j in range(i + 1, len(pool)):
                if not _bboxes_overlap(pool[i], pool[j], tol=tol):
                    continue
                try:
                    res = pool[i].fuse(pool[j])
                    res_solids = (res.Solids() if isinstance(res, cq.Compound)
                                  else [res])
                    if len(res_solids) == 1:
                        cand = res_solids[0]
                        if (BRepCheck_Analyzer(cand.wrapped).IsValid()
                                and check_manifold(cand) == 0):
                            pool[i] = cand
                            pool.pop(j)
                            merged = True
                            break
                except Exception:
                    continue
            if merged:
                break
    return pool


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
    from OCP.BRep import BRep_Tool
    from OCP.TopExp import TopExp
    from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape
    from OCP.TopAbs import TopAbs_ShapeEnum
    from OCP.TopoDS import TopoDS
    m = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(shape.wrapped, TopAbs_ShapeEnum.TopAbs_EDGE,
                                    TopAbs_ShapeEnum.TopAbs_FACE, m)
    bad = 0
    for i in range(1, m.Extent() + 1):
        edge = TopoDS.Edge_s(m.FindKey(i))
        if BRep_Tool.Degenerated_s(edge):
            continue
        if m.FindFromIndex(i).Extent() != 2:
            bad += 1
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


def _deviation_source(source):
    import stl_io
    mesh = stl_io.try_load_binary_mesh(source)
    return source_faces(source) if mesh is None else mesh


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
            source_cache[src] = _deviation_source(src)
        faces = source_cache[src]
        if fids and (min(fids) < 0 or max(fids) >= len(faces)):
            raise ValueError(f"patch face_ids out of range for {p['_source']}: "
                             f"got [{min(fids)}..{max(fids)}], have {len(faces)} faces")
        import stl_io
        if isinstance(faces, stl_io.BinaryMesh):
            if len(fids) == 0:
                continue
            idx = np.asarray(fids)
            if idx.dtype.kind not in "iu":
                idx = np.array([range(len(faces))[i] for i in fids], dtype=np.int64)
            P = np.asarray(faces.face_vertices(idx), float).reshape(-1, 3)
            if len(P) == 0:
                continue
        else:
            pts = []
            for i in fids:
                pts += [(v.Center().x, v.Center().y, v.Center().z)
                        for v in faces[i].Vertices()]
            if not pts:
                continue
            P = np.asarray(pts, float)
        if p["type"] == "cone":
            a = np.asarray(p["axis"], float); a /= np.linalg.norm(a)
            d = P - np.asarray(p["point"], float)
            tt = d @ a
            radial = np.linalg.norm(d - np.outer(tt, a), axis=1)
            t0, t1 = (float(x) for x in p["axial_span"])
            rs, re = float(p["radius_start"]), float(p["radius_end"])
            if abs(t1 - t0) > 1e-12:
                r_exp = rs + (re - rs) * (tt - t0) / (t1 - t0)
            else:
                r_exp = np.full_like(tt, rs)
            dev = np.abs(radial - np.abs(r_exp))
            cyl_dev.append((float(dev.max()), float(np.sqrt((dev ** 2).mean())),
                            len(fids), float(max(abs(rs), abs(re)))))
        elif p["type"] == "torus":
            a = np.asarray(p["axis"], float); a /= np.linalg.norm(a)
            d = P - np.asarray(p["center"], float)
            z = d @ a
            rho = np.linalg.norm(d - np.outer(z, a), axis=1)
            dev = np.abs(np.sqrt((rho - float(p["major_radius"])) ** 2 + z ** 2)
                         - float(p["minor_radius"]))
            cyl_dev.append((float(dev.max()), float(np.sqrt((dev ** 2).mean())),
                            len(fids), float(p["minor_radius"])))
        elif p["type"] == "sphere":
            c = np.asarray(p["center"], float)
            dev = np.abs(np.linalg.norm(P - c, axis=1) - float(p["radius"]))
            cyl_dev.append((float(dev.max()), float(np.sqrt((dev ** 2).mean())),
                            len(fids), float(p["radius"])))
        elif p["type"] == "cylinder":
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



# ---------- routing: holes -> assemble, primitives -> reconstruct ----------

def _hole_label(pt, faces_cache):
    """-> True when cylinder patch pt is a hole.

    Prefers an existing feature_class tag.  Otherwise uses
    assemble.classify_patch, which reads the patch's source faces.
    """
    fc = pt.get("feature_class")
    if fc is not None:
        return fc == "hole"
    src = pt.get("_source")
    if not src:
        return False
    if src not in faces_cache:
        try:
            import stl_io
            faces_cache[src] = _deviation_source(src)
        except Exception:
            faces_cache[src] = None
    faces = faces_cache[src]
    if faces is None:
        return False
    import assemble
    try:
        return assemble.classify_patch(pt, faces) == "hole"
    except Exception:
        return False


def choose_route(json_paths):
    """Decide the reconstruction route for segmentation JSON files.

    Rule: "assemble" (subtractive base body minus features) when any
    cylinder patch is a hole; "reconstruct" (additive primitives)
    otherwise.  See the module docstring for how a hole is recognized.

    Returns {"route", "reason", "holes", "cylinders", "patches"}.
    """
    if isinstance(json_paths, (str, os.PathLike)):
        json_paths = [json_paths]
    patches = load_patches(list(json_paths))
    # Only cylinder patches can be holes. Plane patches (planes.py) have
    # type "plane" and no "axis"; never hand those to classify_patch.
    cyls = [p for p in patches
            if p.get("type", "cylinder") == "cylinder" and "axis" in p]
    cache = {}
    holes = sum(1 for p in cyls if _hole_label(p, cache))
    if holes:
        route = "assemble"
        reason = f"{holes} hole cylinder patch(es) -> subtractive assemble"
    else:
        route = "reconstruct"
        reason = "no hole features -> additive reconstruct"
    return {
        "route": route,
        "reason": reason,
        "holes": holes,
        "cylinders": len(cyls),
        "patches": len(patches),
    }


def route_main(json_paths, out_path="reconstructed.step", full_span=350.0,
               axis_tol=0.999, fuse=False):
    """Apply choose_route, then assemble.assemble_main or main.

    Prints the chosen route.  Returns the decision dict.
    """
    decision = choose_route(json_paths)
    print(f"route: {decision['route']} ({decision['reason']})")
    if decision["route"] == "assemble":
        import assemble
        assemble.assemble_main(json_paths, out_path=out_path)
    else:
        main(json_paths, out_path, full_span, axis_tol, auto_route=False, fuse=fuse)
    return decision


# ---------- main ----------

def main(json_paths, out_path="reconstructed.step", full_span=350.0, axis_tol=0.999,
         auto_route=False, fuse=False):
    import cadquery as cq
    from OCP.GProp import GProp_GProps
    from OCP.BRepGProp import BRepGProp

    # Default False: callers that check the additive result stay additive.
    if auto_route:
        return route_main(json_paths, out_path, full_span, axis_tol, fuse=fuse)

    patches = load_patches(json_paths)
    cyl = [p for p in patches if p["type"] == "cylinder"]
    pln = [p for p in patches if p["type"] == "plane"]
    cones = [p for p in patches if p["type"] == "cone"]
    spheres = [p for p in patches if p["type"] == "sphere"]
    tori = [p for p in patches if p["type"] == "torus"]
    extras = []
    if cones:
        extras.append(f"{len(cones)} cone")
    if spheres:
        extras.append(f"{len(spheres)} sphere")
    if tori:
        extras.append(f"{len(tori)} torus")
    extra = (", " + ", ".join(extras)) if extras else ""
    print(f"loaded {len(patches)} patches: {len(cyl)} cylinder, {len(pln)} plane{extra}")

    solids = []
    n_sector = 0
    for pt in cyl:
        sol, kind = build_cylinder(pt, full_span)
        solids.append(sol)
        if kind == "sector":
            n_sector += 1
        print(f"  cylinder R={pt['radius']:.4f} span={pt['angle_span_deg']:.1f}deg "
              f"h={abs(pt['axial_span'][1]-pt['axial_span'][0]):.3f} -> {kind} solid "
              f"(vol={sol.Volume():.4f})")
    for pt in cones:
        sol = build_cone(pt)
        solids.append(sol)
        print(f"  cone r=[{float(pt['radius_start']):.4f},{float(pt['radius_end']):.4f}] "
              f"h={abs(pt['axial_span'][1]-pt['axial_span'][0]):.3f} -> cone solid "
              f"(vol={sol.Volume():.4f})")
    for pt in spheres:
        sol = build_sphere(pt)
        solids.append(sol)
        c = pt["center"]
        print(f"  sphere center=({float(c[0]):.4f},{float(c[1]):.4f},{float(c[2]):.4f}) "
              f"R={float(pt['radius']):.4f} -> sphere solid "
              f"(vol={sol.Volume():.4f})")
    for pt in tori:
        sol = build_torus(pt)
        solids.append(sol)
        c = pt["center"]
        print(f"  torus center=({float(c[0]):.4f},{float(c[1]):.4f},{float(c[2]):.4f}) "
              f"R={float(pt['major_radius']):.4f} r={float(pt['minor_radius']):.4f} "
              f"-> torus solid (vol={sol.Volume():.4f})")
    # per-source solid volumes for the box volume cross-check (same
    # file+OCP-version determinism contract as the face_ids order).
    # STL sources have no solids: the welded-mesh volume (divergence
    # theorem) stands in for the solid volume under key (src, -1), which
    # is exactly the group key STL plane patches carry.
    import stl_io
    solid_volumes = {}
    cache = {}
    for src in sorted({p["_source"] for p in patches}, key=str):
        if stl_io.is_stl(src):
            mesh = stl_io.try_load_binary_mesh(src)
            if mesh is not None:
                cache[src] = mesh
            if mesh is not None and mesh.stats is not None:
                st = stl_io.mesh_stats(mesh)
            else:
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
    if fuse and len(solids) > 1:
        before = len(solids)
        solids = fuse_solids(solids)
        print(f"  fused solids: {before} -> {len(solids)}")
    # Coplanar sector-union fill (flat-block / concave-fill option c): join
    # sector prisms across a missing flat block bounded by their radial faces
    # and detected walls.  Accepted only when the union is a single valid
    # analytic solid that improves volume and deviation; otherwise the
    # sector-only solids (and their unfilled-volume report) are kept.
    if any(True for _ in solids):
        try:
            import sector_union
            solids, _filled = sector_union.fill_sector_gaps(solids, patches)
        except Exception:
            pass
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
    try:
        import fidelity
        gap = fidelity.unfilled_volume_message(
            abs(src_vol), out_vol, stage="additive reconstruction",
            sector_count=n_sector, output_solids=len(solids))
        if gap:
            print(gap)
    except Exception:
        # Optional diagnostics must not change reconstruction behavior.
        pass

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
    auto_route = False
    fuse = False
    i = 0
    while i < len(args):
        if args[i] == "-o":
            out_path = args[i + 1]; i += 2
        elif args[i] == "--full-span":
            full_span = float(args[i + 1]); i += 2
        elif args[i] == "--route":
            auto_route = True; i += 1
        elif args[i] == "--fuse":
            fuse = True; i += 1
        else:
            json_paths.append(args[i]); i += 1
    if not json_paths:
        sys.exit(__doc__)
    if auto_route:
        route_main(json_paths, out_path, full_span, fuse=fuse)
    else:
        main(json_paths, out_path, full_span, fuse=fuse)
