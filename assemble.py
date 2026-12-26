#!/usr/bin/env python3
"""
assemble.py -- subtractive (FILLETS.md section 3 option B) feature assembly.

reconstruct.py's additive rebuild compounds DISJOINT primitives: holes and
fillets are SUBTRACTIVE features, so that output is geometrically wrong for
filleted/holed parts (plate_holes recon vol ratio 0.091; FILLETS.md 2b).
This module assembles one correct solid per connected component of the source
mesh:

  base body     component bounding box (box-like parts: holes/fillets never
                extend the bbox, so it IS the enclosing box) -- or the boss
                cylinder itself when the component has a full-circumference
                convex patch (rotated_cyl, twobody_cyl's cylinder body) --
                or, when the component has >=2 COAXIAL boss patches (a tiered
                solid of revolution, e.g. Funnel_Cake: R50 base / R37.5 mid /
                R25 / R12.5 tower), the fused tier stack: every boss cylinder
                is kept, axial gaps between consecutive tiers are bridged with
                straight cone frusta, and the extreme tiers are extended to the
                component bbox along the axis. The cone bridge approximates
                whatever transition surface (chamfer/fillet/cove) the source
                has there -- Funnel_Cake measures +0.99% volume vs source;
                exact blends need plane/cone/torus patches hinge.py does not
                emit yet (see work/STATE.md ideas log)
  hole tools    full-circle CONCAVE cylinder patches -> cut cylinder
  fillet tools  partial-span CONVEX patches -> (R x R square - quarter
                circle) spandrel prism along the edge (FILLETS.md 3 B)
  corner tools  three mutually-perpendicular fillets whose axis lines meet
                at one point Q -> (cube - sphere octant) cut at Q
                (filleted_box_all's spherical corner blends)

Patch classification (FILLETS.md 3 B: "boss vs hole vs fillet"): angular
span + outward orientation. Outward normals point TOWARD the patch axis =>
concave (hole); AWAY => convex (boss wall / outer edge fillet). Span >=
BOSS_MIN_SPAN_DEG separates the full-circumference classes from partial-span
edge fillets. Concavity is measured from the SOURCE face normals (re-opened
via stl_io.load_faces -- same deterministic face order the patch face_ids
index).

Scope limits (documented, not silently wrong):
  * components with NO cylinder patch are skipped (plane-only bodies belong
    to reconstruct.py's additive box path);
  * concave partial-span fillets (inner-corner blends) are reported and
    skipped -- no fixture exercises them yet;
  * toroidal blends (filleted_cyl's rim fillet) are invisible to hinge.py,
    so filleted_cyl assembles as a plain boss cylinder (h=27 truncated);
  * tiered solids of revolution (>=2 coaxial boss patches) approximate any
    transition surface between tiers (chamfer cones, cove fillets, shelves)
    with straight cone frusta -- Funnel_Cake assembles to +0.99% volume;
  * corner tools require the three meeting fillet axes to be concurrency
    candidates within CORNER_CONC_TOL; non-orthogonal corners are skipped.

Usage:
  python assemble.py <hinge.json> [...] [-o out.step]
"""
import json
import os
import sys
from collections import defaultdict

import numpy as np

import stl_io
from hinge import adjacency, components, perp_basis

# span (deg) above which a cylinder patch is a full-circumference feature
# (hole wall or boss body wall) rather than a partial-span edge fillet
BOSS_MIN_SPAN_DEG = 300.0
# axis-line concurrency tolerance (mm) for corner-tool detection
CORNER_CONC_TOL = 1e-2
# axis-line coincidence tolerance (mm) for grouping coaxial boss patches
# into a tiered solid of revolution (Funnel_Cake's R50/R37.5/R25/R12.5)
COAX_TOL = 1e-3
# OCC fuzzy-boolean tolerance (mm) for every cut in assemble_component.
# The filleted-box geometry is INTRINSICALLY degenerate for the boolean
# engine: spandrel-prism side faces are exactly coplanar with the base's
# face planes, fillet cylinders are tangent to those planes along the
# tangent lines, and corner-tool cube faces are coplanar with the base too.
# Measured without fuzzy mode: cut chains accumulate non-manifold edges
# (4- and 6-ancestor) and can null out a cut entirely (filleted_box_all
# coarse: corner 0 removed the WHOLE box); with tol=1e-5 every fixture
# assembles to its exact expected volume, BRepCheck-valid, and the
# in-memory edge-ancestor histogram matches the real fixture STEP
# (filleted_box_all: 8 one-ancestor SEAM edges of the sphere faces,
# in the real STEP as well). 1e-5 mm is 4 orders below the smallest
# real feature, so it cannot merge anything measurable.
FUZZ_TOL = 1e-5


def unit(v):
    v = np.asarray(v, float)
    n = np.linalg.norm(v)
    return v / n if n > 0 else v


def classify_patch(pt, faces):
    """-> 'hole' | 'boss' | 'fillet' | 'concave_fillet'.

    Concavity: mean outward-normal radial component over the patch's source
    faces. < 0 => normals point toward the axis (concave: hole wall or
    inner-corner fillet); > 0 => away (convex: boss wall or outer edge
    fillet). Span >= BOSS_MIN_SPAN_DEG (or the full_circle flag) makes it
    a full-circumference class.
    """
    # Plane patches (planes.py) have no axis. They are not cylinder
    # features, so return None instead of raising KeyError: 'axis'.
    if pt.get("type") == "plane" or "axis" not in pt:
        return None
    a = unit(pt["axis"])
    p0 = np.asarray(pt["point"], float)
    span = float(pt["angle_span_deg"])
    full = bool(pt.get("full_circle", False)) or span >= BOSS_MIN_SPAN_DEG
    dots = []
    for i in pt["face_ids"]:
        f = faces[i]
        n = f.normalAt()
        c = f.Center()
        d = np.array([c.x, c.y, c.z]) - p0
        rad = d - np.dot(d, a) * a
        nr = np.linalg.norm(rad)
        if nr > 1e-9:
            dots.append(float(np.dot([n.x, n.y, n.z], rad / nr)))
    concave = bool(dots) and float(np.mean(dots)) < 0.0
    if full:
        return "hole" if concave else "boss"
    return "concave_fillet" if concave else "fillet"


def mesh_face_components(faces, dec=6):
    """-> component id per face index (welded-vertex adjacency).

    hinge.adjacency keys faces by vertex-ID PAIRS IN POSITION ORDER, so the
    per-face id lists must be sorted+deduped first (hinge.load_faces does
    exactly this); stl_io._weld hands back raw file-order ids, which would
    make the keys winding-dependent and fragment the mesh.
    """
    V, fidx = stl_io._weld(faces, dec)
    vids = [np.array(sorted(set(ids)), dtype=np.int64) for ids in fidx]
    E = adjacency(vids)
    return components(len(faces), E)


def patch_component(patch, lab):
    """Component id a patch belongs to: majority vote over its face_ids.
    Returns -1 when the patch spans >1 component (unexpected: a band is one
    connected surface)."""
    cids = [int(lab[i]) for i in patch["face_ids"] if 0 <= i < len(lab)]
    if not cids:
        return -1
    cnt = defaultdict(int)
    for c in cids:
        cnt[c] += 1
    best = max(cnt, key=lambda c: (cnt[c], -c))
    return best if cnt[best] == len(cids) else -1


def line_closest_dist(p1, d1, p2, d2):
    """Distance between two infinite lines (parallel-safe)."""
    d1, d2 = unit(d1), unit(d2)
    r = np.asarray(p1, float) - np.asarray(p2, float)
    a = float(np.dot(d1, d1))
    b = float(np.dot(d1, d2))
    c = float(np.dot(d2, d2))
    d = float(np.dot(d1, r))
    e = float(np.dot(d2, r))
    den = a * c - b * b
    if den < 1e-12:
        # parallel: distance = |r - (r.d1)d1|
        perp = r - d / a * d1 if a > 0 else r
        return float(np.linalg.norm(perp))
    sc = (b * e - c * d) / den
    tc = (a * e - b * d) / den
    q1 = np.asarray(p1, float) + sc * d1
    q2 = np.asarray(p2, float) + tc * d2
    return float(np.linalg.norm(q1 - q2))


def find_corner_triples(fillet_patches, tol=CORNER_CONC_TOL):
    """Groups of three fillet patches (one per dominant axis family) whose
    axis lines are concurrent -> corner-tool candidate points Q.

    Returns list of (Q, [pt, pt, pt]) sorted by Q. Only axis-aligned-ish
    families are considered (the fixture corner blends are); a family is a
    patch whose dominant axis direction is +/- that of the coordinate axis.
    """
    fam = defaultdict(list)
    for pt in fillet_patches:
        a = unit(pt["axis"])
        j = int(np.argmax(np.abs(a)))
        fam[j].append(pt)
    if len(fam) < 3:
        return []
    triples = []
    # keep family lists small; the fixtures have <=4 per family
    for px in fam.get(0, []):
        for py in fam.get(1, []):
            for pz in fam.get(2, []):
                trio = (px, py, pz)
                ok = True
                for i in range(3):
                    for j in range(i + 1, 3):
                        p = np.asarray(trio[i]["point"], float)
                        q = np.asarray(trio[j]["point"], float)
                        if line_closest_dist(p, trio[i]["axis"], q, trio[j]["axis"]) > tol:
                            ok = False
                            break
                    if not ok:
                        break
                if ok:
                    # Q = least-squares intersection of the three axis lines:
                    # minimise sum_i dist(p, line_i)^2 -> (sum M_i) p = sum M_i p_i
                    # with M_i = I - d_i d_i^T.  For concurrent mutually
                    # perpendicular lines this is the exact crossing point (the
                    # sphere-centre of the corner blend; verified against the
                    # filleted_box_all STEP: SPHERE centres sit exactly there).
                    A = np.zeros((3, 3)); b = np.zeros(3)
                    for t in trio:
                        d = unit(t["axis"])
                        p = np.asarray(t["point"], float)
                        M = np.eye(3) - np.outer(d, d)
                        A += M; b += M @ p
                    Q = np.linalg.solve(A, b)
                    triples.append((Q, trio))
    triples.sort(key=lambda t: tuple(np.round(t[0], 6)))
    return triples


def octant_signs(trio):
    """-> (s0, s1, s2) signs of the octant from the concurrency point Q
    toward the part corner. Each fillet patch's two sector radial edge
    directions point from its axis toward the two tangent faces; for an
    axis-aligned corner those radials are +/- coordinate unit vectors and
    their signs ARE the octant signs (each face direction appears in
    exactly two of the three patches)."""
    signs = defaultdict(list)
    for pt in trio:
        a = unit(pt["axis"])
        e1, e2 = perp_basis(a)
        t0 = np.radians(float(pt.get("angle_start_deg", 0.0)))
        span = float(pt["angle_span_deg"])
        for ang in (t0, t0 + np.radians(span)):
            u = np.cos(ang) * e1 + np.sin(ang) * e2
            for j in range(3):
                if abs(abs(u[j]) - 1.0) < 1e-3:
                    signs[j].append(1.0 if u[j] > 0 else -1.0)
    out = []
    for j in range(3):
        vals = signs.get(j, [])
        if vals and all(v == vals[0] for v in vals):
            out.append(vals[0])
        else:
            out.append(1.0)  # fallback: positive octant
    return tuple(out)


def build_hole_tool(pt):
    """Full through cylinder spanning the patch's axial span."""
    import cadquery as cq
    a = unit(pt["axis"])
    R = float(pt["radius"])
    t0, t1 = (float(x) for x in pt["axial_span"])
    h = abs(t1 - t0)
    base = np.asarray(pt["point"], float) + a * min(t0, t1)
    return cq.Solid.makeCylinder(R, h, cq.Vector(*base), cq.Vector(*a), 360.0)


def build_fillet_tool(pt):
    """Spandrel prism: (R x R square - quarter circle) along a convex
    90-deg edge fillet. The square has one corner on the patch axis and
    edges along the sector's two radial boundary directions; the tool is the
    region between the quarter-circle arc and the square's far corner --
    exactly the material an edge fillet removes from the enclosing box.

    Only 90-deg spans are supported (the box edge fillets); other spans are
    rejected loudly rather than silently mis-cut. Profile points are
    expressed as local workplane coordinates via dot products with
    (u1, yDir), so the sector's actual handedness (u2 = +/- a x u1) is
    handled, not assumed.
    """
    import cadquery as cq
    a = unit(pt["axis"])
    R = float(pt["radius"])
    t0, t1 = (float(x) for x in pt["axial_span"])
    h = abs(t1 - t0)
    base = np.asarray(pt["point"], float) + a * min(t0, t1)
    span = float(pt["angle_span_deg"])
    # Tessellation can report a quarter fillet a few hundredths off 90 deg
    # (e.g. 89.9813). Accept within 0.5 deg and snap the profile to an exact
    # quarter circle; spans genuinely far from 90 stay a loud rejection.
    if abs(span - 90.0) > 0.5:
        raise ValueError(f"fillet tool: span {span:.4f} deg != 90 (unsupported)")
    span = 90.0
    e1, e2 = perp_basis(a)
    t_start = np.radians(float(pt.get("angle_start_deg", 0.0)))
    u1 = np.cos(t_start) * e1 + np.sin(t_start) * e2
    u2 = np.cos(t_start + np.radians(span)) * e1 + np.sin(t_start + np.radians(span)) * e2
    t_mid = t_start + np.radians(span) / 2.0
    um = np.cos(t_mid) * e1 + np.sin(t_mid) * e2
    # workplane frame: x-axis = u1, y-axis = a x u1 (right-handed w.r.t. a).
    # local coords of base + R*v are (R*v.u1, R*v.yDir); u1.u2 = 0 for 90 deg
    ydir = np.cross(a, u1)
    s = 1.0 if float(np.dot(u2, ydir)) >= 0 else -1.0
    p0 = (R, 0.0)                                   # sector edge 1
    pm = (float(R * np.dot(um, u1)), float(R * np.dot(um, ydir)))  # arc mid
    p1 = (0.0, s * R)                                 # sector edge 2
    corner = (R, s * R)                                 # square far corner
    pl = cq.Plane(cq.Vector(*base), cq.Vector(*u1), cq.Vector(*a))
    wp = (cq.Workplane(pl).moveTo(*p0).threePointArc(pm, p1)
          .lineTo(*corner).lineTo(*p0).close().extrude(h))
    solid = wp.val()
    if isinstance(solid, cq.Compound):
        solid = solid.Solids()[0]
    return solid


def build_corner_tool(Q, signs, R):
    """(cube - sphere octant) at a three-fillet corner: the axis-aligned
    R x R x R box from Q into the octant, minus the sphere of radius R
    centred at Q. The sphere intersected with that box is exactly the
    spherical corner blend OCC builds where three edge fillets meet.

    The cube's outer faces are coplanar with the base's face planes --
    the degenerate configuration FUZZ_TOL exists for; do NOT "fix" it by
    shrinking the cube (that would leave a sliver of unremoved material)."""
    import cadquery as cq
    s = np.asarray(signs, float)
    lo = np.asarray(Q, float) + np.minimum(0.0, R * s)
    box = cq.Solid.makeBox(R, R, R, cq.Vector(*lo))
    sph = cq.Solid.makeSphere(R, cq.Vector(*np.asarray(Q, float)),
                              angleDegrees1=-90, angleDegrees2=90,
                              angleDegrees3=360)
    return box.cut(sph)


def build_single_boss(pt):
    """Legacy base body: one full-circumference boss cylinder spanning the
    patch's axial span (rotated_cyl, twobody_cyl's cylinder body)."""
    import cadquery as cq
    a = unit(pt["axis"])
    t0, t1 = (float(x) for x in pt["axial_span"])
    return cq.Solid.makeCylinder(
        float(pt["radius"]), abs(t1 - t0),
        cq.Vector(*(np.asarray(pt["point"], float) + a * min(t0, t1))),
        cq.Vector(*a), 360.0)


def coaxial_families(bosses):
    """Group boss patches whose axis lines coincide -> coaxial families.

    Two bosses are coaxial when their axes are parallel and their axis lines
    coincide to within COAX_TOL mm. A family with >= 2 members is a tiered
    solid of revolution (Funnel_Cake: R50/R37.5/R25/R12.5 all on the Z
    axis); singletons keep the legacy single-cylinder base path. Largest
    family first.
    """
    fams = []
    for pt in bosses:
        a = unit(pt["axis"])
        p = np.asarray(pt["point"], float)
        for fam in fams:
            b = unit(fam[0]["axis"])
            if (abs(abs(float(np.dot(a, b))) - 1.0) < 1e-9
                    and line_closest_dist(p, a, fam[0]["point"], b) < COAX_TOL):
                fam.append(pt)
                break
        else:
            fams.append([pt])
    fams.sort(key=len, reverse=True)
    return fams


def build_tier_stack(tiers, bbox):
    """Fused tiered solid of revolution from >= 2 coaxial boss patches.

    Every boss cylinder is kept; axial gaps between consecutive tiers (sorted
    along the common axis) are bridged with straight cone frusta; the extreme
    tiers are extended to the component bbox along the axis (the bbox is the
    part's true extent -- holes/fillets never extend it). Whatever transition
    surface the source actually has in a gap (chamfer cone, cove fillet, flat
    shelf) is approximated by the straight cone -- exact blends need
    plane/cone/torus patches hinge.py does not emit yet.

    tiers: coaxial boss patches. bbox: (xmin,ymin,zmin,xmax,ymax,zmax) or
    None (no bbox -> no end extension).
    """
    import cadquery as cq

    a = unit(tiers[0]["axis"])
    O = np.asarray(tiers[0]["point"], float)  # a point ON the common axis

    # s-coordinates along the axis, relative to O: a tier patch occupies
    # [off_i + t0, off_i + t1] with off_i = (point_i - O) . a
    rows = []
    for pt in tiers:
        off = float(np.dot(np.asarray(pt["point"], float) - O, a))
        t0, t1 = (float(x) for x in pt["axial_span"])
        rows.append((off + min(t0, t1), off + max(t0, t1), float(pt["radius"])))
    rows.sort()

    pieces = [cq.Solid.makeCylinder(
        R, s_hi - s_lo, cq.Vector(*(O + a * s_lo)), cq.Vector(*a), 360.0)
        for s_lo, s_hi, R in rows]
    # cone frusta bridging axial gaps between consecutive tiers
    for (s0_lo, s0_hi, R0), (s1_lo, s1_hi, R1) in zip(rows, rows[1:]):
        if s0_hi < s1_lo - 1e-9:
            pieces.append(cq.Solid.makeCone(
                R0, R1, s1_lo - s0_hi,
                cq.Vector(*(O + a * s0_hi)), cq.Vector(*a), 360.0))
    # extend the extreme tiers to the component bbox along the axis
    if bbox is not None:
        lo_s, hi_s = rows[0][0], rows[-1][1]
        corners = np.array([[x, y, z] for x in (bbox[0], bbox[3])
                            for y in (bbox[1], bbox[4])
                            for z in (bbox[2], bbox[5])])
        s_proj = (corners - O) @ a
        b_lo, b_hi = float(s_proj.min()), float(s_proj.max())
        if lo_s > b_lo + 1e-9:  # bottom end short of the bbox
            R_end = max(r[2] for r in rows if abs(r[0] - lo_s) < 1e-9)
            pieces.append(cq.Solid.makeCylinder(
                R_end, lo_s - b_lo, cq.Vector(*(O + a * b_lo)),
                cq.Vector(*a), 360.0))
        if hi_s < b_hi - 1e-9:  # top end short of the bbox
            R_end = max(r[2] for r in rows if abs(r[1] - hi_s) < 1e-9)
            pieces.append(cq.Solid.makeCylinder(
                R_end, b_hi - hi_s, cq.Vector(*(O + a * hi_s)),
                cq.Vector(*a), 360.0))

    base = pieces[0]
    for p in pieces[1:]:
        base = base.fuse(p, tol=FUZZ_TOL)
    return base


def _sew_repair_solid(shape, sew_tol):
    """Sew `shape` and rebuild a solid. -> cq.Shape or None."""
    import cadquery as cq
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Sewing, BRepBuilderAPI_MakeSolid
    from OCP.ShapeFix import ShapeFix_Solid
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopAbs import TopAbs_ShapeEnum
    from OCP.TopoDS import TopoDS

    sew = BRepBuilderAPI_Sewing(sew_tol)
    sew.Add(shape.wrapped)
    sew.Perform()
    sewn = sew.SewedShape()
    mk = BRepBuilderAPI_MakeSolid()
    exp = TopExp_Explorer(sewn, TopAbs_ShapeEnum.TopAbs_SHELL)
    n_shells = 0
    while exp.More():
        mk.Add(TopoDS.Shell_s(exp.Current()))
        n_shells += 1
        exp.Next()
    if n_shells == 0:
        return None
    mk.Build()
    if not mk.IsDone():
        return None
    fixer = ShapeFix_Solid(mk.Solid())
    fixer.Perform()
    fixed = fixer.Solid()
    if fixed.IsNull():
        return None
    return cq.Shape.cast(fixed)


def _clean_fillet_cut_result(shape, min_abs_vol=0.1, min_rel_vol=1e-4):
    """Drop tiny sliver solids left by a fillet cut, and sew only if the
    survivor is still non-manifold.

    Fast path: a single solid that is already manifold is returned
    untouched, so clean fillet cuts keep their exact geometry.

    Otherwise, when the cut produced several solids, fragments smaller
    than max(min_abs_vol, min_rel_vol * main volume) are dropped (the
    largest solid is always kept). If what remains is still non-manifold,
    a sewing repair is accepted only when it is BRepCheck-valid, reduces
    the bad-edge count, and keeps the volume within 0.5%.
    """
    import cadquery as cq
    from reconstruct import check_manifold
    from OCP.BRepCheck import BRepCheck_Analyzer

    solids = list(shape.Solids())
    if len(solids) <= 1:
        target = solids[0] if solids else shape
        if check_manifold(target) == 0:
            return shape
    else:
        target = shape

    dropped = 0
    if len(solids) > 1:
        vols = [abs(s.Volume()) for s in solids]
        main_vol = max(vols)
        thresh = max(min_abs_vol, min_rel_vol * main_vol)
        largest = max(range(len(solids)), key=lambda i: vols[i])
        kept = [s for i, s in enumerate(solids)
                if vols[i] >= thresh or i == largest]
        dropped = len(solids) - len(kept)
        if dropped:
            print(f"  fillet cleanup: dropped {dropped} sliver solid(s) "
                  f"below {thresh:.4g} mm^3")
            if len(kept) == 1:
                shape = kept[0]
            else:
                shape = cq.Compound.makeCompound(kept)
        target = shape

    bad = check_manifold(target)
    if bad == 0:
        return shape

    before_vol = abs(target.Volume())
    for sew_tol in (1e-4, 1e-3):
        try:
            cand = _sew_repair_solid(target, sew_tol)
        except Exception:
            cand = None
        if cand is None:
            continue
        try:
            valid = BRepCheck_Analyzer(cand.wrapped).IsValid()
            cand_bad = check_manifold(cand)
            cand_vol = abs(cand.Volume())
        except Exception:
            continue
        vol_ok = (before_vol == 0.0 or
                  abs(cand_vol - before_vol) <= 0.005 * before_vol)
        if valid and cand_bad < bad and vol_ok:
            print(f"  fillet cleanup: sewed non-manifold seam "
                  f"({bad} -> {cand_bad} bad edge(s), tol={sew_tol:g})")
            return cand
    return shape


def assemble_component(pt_list, faces, bbox):
    """One connected component -> (cq.Solid, report dict) or (None, report).

    pt_list: cylinder patches whose face_ids fall in this component.
    bbox: (xmin,ymin,zmin,xmax,ymax,zmax) of the component's source faces.
    """
    import cadquery as cq
    from reconstruct import check_manifold

    classes = defaultdict(list)
    for pt in pt_list:
        # Plane patches carry no cylinder axis; assemble builds from
        # cylinders only, so skip them rather than classifying them.
        if pt.get("type") == "plane" or "axis" not in pt:
            continue
        classes[classify_patch(pt, faces)].append(pt)
    report = {k: len(v) for k, v in classes.items()}

    # base body: boss cylinder(s) when present, else the component bbox box.
    # >= 2 coaxial bosses in one component = a tiered solid of revolution
    # (Funnel_Cake): fuse the whole tier stack, bridge axial gaps with cone
    # frusta, extend the extreme tiers to the bbox (build_tier_stack).
    bosses = classes.get("boss", [])
    if bosses:
        fams = coaxial_families(bosses)
        base = None
        for fam in fams:
            part = (build_tier_stack(fam, bbox) if len(fam) >= 2
                    else build_single_boss(fam[0]))
            base = part if base is None else base.fuse(part, tol=FUZZ_TOL)
        report["base"] = (f"tiered stack ({len(fams[0])} coaxial tiers)"
                          if len(fams[0]) >= 2 else "boss cylinder")
    elif bbox is not None:
        x0, y0, z0, x1, y1, z1 = bbox
        base = cq.Solid.makeBox(x1 - x0, y1 - y0, z1 - z0, cq.Vector(x0, y0, z0))
        report["base"] = "bbox box"
    else:
        report["base"] = "none"
        return None, report

    n_cut = 0
    for pt in classes.get("hole", []):
        base = base.cut(build_hole_tool(pt), tol=FUZZ_TOL)
        n_cut += 1
    for pt in classes.get("fillet", []):
        base = base.cut(build_fillet_tool(pt), tol=FUZZ_TOL)
        base = _clean_fillet_cut_result(base)
        n_cut += 1
    triples = find_corner_triples(classes.get("fillet", []))
    for Q, trio in triples:
        R = max(float(t["radius"]) for t in trio)
        base = base.cut(build_corner_tool(Q, octant_signs(trio), R), tol=FUZZ_TOL)
        n_cut += 1
    report["cuts"] = n_cut
    report["corner_triples"] = len(triples)
    report["volume"] = base.Volume()
    report["manifold_bad_edges"] = check_manifold(base)
    return base, report


def component_bboxes(faces, lab, n_comp):
    """-> {comp_id: (xmin,ymin,zmin,xmax,ymax,zmax)} of face groups."""
    pts = defaultdict(list)
    for i, f in enumerate(faces):
        c = int(lab[i])
        for v in f.Vertices():
            pts[c].append((v.Center().x, v.Center().y, v.Center().z))
    out = {}
    for c, P in pts.items():
        P = np.asarray(P, float)
        out[c] = tuple(P.min(axis=0)) + tuple(P.max(axis=0))
    return out


def assemble_main(json_paths, out_path="assembled.step", verbose=True):
    """Load hinge patch JSONs, assemble one solid per patch-bearing mesh
    component, export a compound. -> (n_solids, ok)."""
    import cadquery as cq

    patches = []
    for p in json_paths:
        with open(p) as fh:
            doc = json.load(fh)
        if doc.get("schema") != 1:
            raise ValueError(f"unexpected schema in {p}: {doc.get('schema')}")
        # cone_fit.py documents carry "cones", not hinge "patches".
        # Assembly does not build cones; ignore those files so a mixed
        # input list does not crash. Hinge/planes docs still require patches.
        if "patches" not in doc:
            if "cones" in doc or "spheres" in doc or "tori" in doc:
                continue
            raise KeyError(f"{p}: missing 'patches'")
        for pt in doc["patches"]:
            pt["_source"] = doc["source"]
            patches.append(pt)
    if not patches:
        print("SUMMARY: 0 patches -- NOTHING TO ASSEMBLE, no output written")
        return 0, True

    by_source = defaultdict(list)
    for pt in patches:
        by_source[pt["_source"]].append(pt)

    solids = []
    for src in sorted(by_source, key=str):
        faces = stl_io.load_faces(src)
        lab = mesh_face_components(faces)
        bboxes = component_bboxes(faces, lab, int(lab.max()) + 1 if len(lab) else 0)
        groups = defaultdict(list)
        n_orphan = 0
        for pt in by_source[src]:
            c = patch_component(pt, lab)
            if c < 0:
                n_orphan += 1
                continue
            groups[c].append(pt)
        if verbose:
            print(f"source {os.path.basename(str(src))}: {len(faces)} faces, "
                  f"{len(groups)} patch-bearing component(s)"
                  + (f", {n_orphan} orphan/multi-component patch(es)" if n_orphan else ""))
        for c in sorted(groups):
            sol, rep = assemble_component(groups[c], faces, bboxes.get(c))
            if sol is None:
                print(f"  component {c}: NO BASE ({rep}) -- skipped")
                continue
            solids.append(sol)
            if verbose:
                print(f"  component {c}: base={rep['base']} "
                      f"holes={rep.get('hole', 0)} fillets={rep.get('fillet', 0)} "
                      f"concave_fillets={rep.get('concave_fillet', 0)} "
                      f"bosses={rep.get('boss', 0)} corner_triples={rep['corner_triples']} "
                      f"-> vol={rep['volume']:.4f} "
                      f"manifold={'YES' if rep['manifold_bad_edges'] == 0 else 'NO'}")

    if not solids:
        print("SUMMARY: 0 solids assembled -- NOTHING TO ASSEMBLE, no output written")
        return 0, True

    comp = cq.Compound.makeCompound(solids)
    cq.exporters.export(comp, out_path)
    from reconstruct import check_manifold
    bad_per = [check_manifold(s) for s in solids]
    bad = sum(bad_per)
    print(f"\nSUMMARY: output={out_path}  solids={len(solids)}  "
          f"non-manifold: {sum(1 for b in bad_per if b)}/{len(solids)} solid(s), "
          f"{bad} edge(s) -> {'WATERTIGHT/MANIFOLD' if bad == 0 else 'NOT MANIFOLD'}")
    print(f"volume: assembled={sum(s.Volume() for s in solids):.4f}")
    return len(solids), bad == 0


if __name__ == "__main__":
    args = sys.argv[1:]
    out_path, json_paths = "assembled.step", []
    i = 0
    while i < len(args):
        if args[i] == "-o":
            out_path = args[i + 1]; i += 2
        else:
            json_paths.append(args[i]); i += 1
    if not json_paths:
        sys.exit(__doc__)
    n, ok = assemble_main(json_paths, out_path)
    sys.exit(0 if ok else 1)
