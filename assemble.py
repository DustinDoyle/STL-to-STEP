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
    so hinge-only filleted_cyl assembles as a plain boss cylinder (h=27
    truncated); passing the primitives.py JSON alongside the hinge JSON
    supplies the torus, and the rim is cut exactly (see below);
  * optional primitives.py spheres/tori (only when that JSON is passed
    next to the hinge JSON; hinge-only runs are unchanged):
      sphere corner  convex partial sphere whose centre is one radius
                     inside all three faces of a bbox corner -> cut the
                     (octant box - sphere) tool, unless a corner-triple
                     tool already cut that corner (centre within 1e-2 of Q)
      torus rim      convex full-major / partial-minor torus coaxial with a
                     single boss cylinder of radius R+r -> extend the boss
                     to the component bbox on the rim side and cut the
                     (annular ring - torus) tool
      sphere cap     convex partial sphere of the boss radius centred on a
                     boss cylinder end and bulging past it (pill) -> fuse
                     the hemisphere
    A primitives.py JSON on its own has no base solid and still reports
    NOTHING TO ASSEMBLE;
  * tiered solids of revolution (>=2 coaxial boss patches) approximate any
    transition surface between tiers (chamfer cones, cove fillets, shelves)
    with straight cone frusta -- Funnel_Cake assembles to +0.99% volume;
  * corner tools require the three meeting fillet axes to be concurrency
    candidates within CORNER_CONC_TOL; non-orthogonal corners are skipped.

Usage:
  python assemble.py <hinge.json> [...] [-o out.step]
  python assemble.py <hinge.json> <primitives.json> [-o out.step]
"""
import json
import os
import sys
from collections import defaultdict
from contextvars import ContextVar

import numpy as np

_skip_fillets_applied = ContextVar("skip_fillets_applied", default=None)
# Aggression level of the simplification rebuild in progress: "low", "med" or "high".
# Only consulted while a --skip-fillets rebuild runs; the faithful pass and
# the flag-off path never read it.
_skip_fillets_level = ContextVar("skip_fillets_level", default="low")
_med_contour_rounds = ContextVar("med_contour_rounds", default=None)
# True only while the Med/High simplification rebuild of a component whose
# faithful result was an outer-contour solid is running.  The faithful
# first pass never sees it, so its path selection is unchanged.
_med_contour_rebuild = ContextVar("med_contour_rebuild", default=False)
_SKIP_FILLET_LEVELS = ("off", "low", "med", "high")


def normalize_skip_fillets(value):
    """Map a --skip-fillets setting to "off", "low", "med" or "high".

    False/None -> off, True -> low (the original boolean flag), and the
    strings off/low/med/medium/high are accepted case-insensitively.
    """
    if value is None or value is False:
        return "off"
    if value is True:
        return "low"
    if isinstance(value, str):
        level = value.strip().lower()
        if level == "medium":
            level = "med"
        if level in _SKIP_FILLET_LEVELS:
            return level
    raise ValueError(f"invalid skip-fillets level: {value!r}")


def _med_level(level):
    return level in ("med", "high")


def _high_level(level):
    return level == "high"

import stl_io
from contour_cleanup import clean_loop, strip_needles, log_rejected_cut, dedupe_rejection_logs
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
    if isinstance(faces, stl_io.BinaryMesh):
        fids = pt["face_ids"]
        if len(fids):
            idx = np.asarray(fids)
            if idx.dtype.kind not in "iu":
                # Preserve Python sequence indexing for other index types.
                idx = np.array([range(len(faces))[i] for i in fids], dtype=np.int64)
            d = faces.C[idx] - p0
            rad = d - (d @ a)[:, None] * a
            nr = np.linalg.norm(rad, axis=1)
            mask = nr > 1e-9
            radial = rad[mask] / nr[mask, None]
            normals = faces.N[idx][mask]
            dots = (normals[:, 0] * radial[:, 0] + normals[:, 1] * radial[:, 1]
                    + normals[:, 2] * radial[:, 2])
    else:
        for i in pt["face_ids"]:
            f = faces[i]
            n = f.normalAt()
            c = f.Center()
            d = np.array([c.x, c.y, c.z]) - p0
            rad = d - np.dot(d, a) * a
            nr = np.linalg.norm(rad)
            if nr > 1e-9:
                dots.append(float(np.dot([n.x, n.y, n.z], rad / nr)))
    concave = len(dots) > 0 and float(np.mean(dots)) < 0.0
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
    if isinstance(faces, stl_io.BinaryMesh):
        if dec == faces.dec:
            vids = faces.vids
        else:
            if faces.triangles is None:
                raise ValueError("binary mesh does not retain triangles for rewelding")
            _, ids = stl_io._weld_arrays(faces.triangles, dec)
            vids = [np.array(sorted(set(row)), dtype=np.int64) for row in ids.tolist()]
        return components(len(faces), adjacency(vids))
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


def _dedup_hole_patches(holes):
    """Collapse reversed-axis / duplicate hole patches representing the same bore."""
    if len(holes) <= 1:
        return list(holes)
    order = sorted(
        range(len(holes)),
        key=lambda i: (len(holes[i].get("face_ids", ())),
                       abs(float(holes[i]["axial_span"][1]) - float(holes[i]["axial_span"][0]))),
        reverse=True,
    )
    kept = []
    for idx in order:
        pt = holes[idx]
        a = unit(pt["axis"])
        p0 = np.asarray(pt["point"], float)
        R = float(pt["radius"])
        t0, t1 = sorted(float(x) for x in pt["axial_span"])
        dup = False
        for k in kept:
            ak = unit(k["axis"])
            if abs(float(np.dot(a, ak))) < 0.999:
                continue
            Rk = float(k["radius"])
            if abs(R - Rk) > max(1e-2, 0.01 * max(R, Rk)):
                continue
            pk = np.asarray(k["point"], float)
            dp = p0 - pk
            perp = dp - ak * float(np.dot(dp, ak))
            if float(np.linalg.norm(perp)) > max(1e-2, 0.02 * max(R, Rk)):
                continue
            e_lo = p0 + a * t0
            e_hi = p0 + a * t1
            u0, u1 = sorted([float(np.dot(e_lo - pk, ak)), float(np.dot(e_hi - pk, ak))])
            k0, k1 = sorted(float(x) for x in k["axial_span"])
            ov = min(u1, k1) - max(u0, k0)
            shorter = min(u1 - u0, k1 - k0)
            if shorter <= 1e-6 or ov >= 0.5 * shorter:
                dup = True
                break
        if not dup:
            kept.append(pt)
    return kept


def _hole_end_is_open(p0, a, R, t_mid, d, T):
    """Return True iff 9 axial rays (center + 8 at r=0.85*R) from t_mid along d
    exit the mesh with zero triangle intersections.

    Rejects blind bottoms (flat, conical, spherical) and counterbore steps down
    to smaller concentric bores (whose annular floor blocks the 0.85*R ring).
    """
    e1, e2 = perp_basis(a)
    origin_mid = p0 + a * t_mid
    rel = T - origin_mid
    s_tri = np.einsum("ijk,k->ij", rel, d)
    ahead = np.max(s_tri, axis=1) > 1e-6
    if not np.any(ahead):
        return True
    sub = T[ahead]
    rel_sub = rel[ahead]
    u_sub = np.einsum("ijk,k->ij", rel_sub, e1)
    v_sub = np.einsum("ijk,k->ij", rel_sub, e2)
    r_pad = 0.90 * R + 1e-5
    in_box = ((np.max(u_sub, axis=1) >= -r_pad) & (np.min(u_sub, axis=1) <= r_pad) &
              (np.max(v_sub, axis=1) >= -r_pad) & (np.min(v_sub, axis=1) <= r_pad))
    if not np.any(in_box):
        return True
    cand = sub[in_box]
    edge1 = cand[:, 1] - cand[:, 0]
    edge2 = cand[:, 2] - cand[:, 0]
    h = np.cross(d, edge2)
    det = np.einsum("ij,ij->i", edge1, h)
    valid_det = np.abs(det) > 1e-12
    if not np.any(valid_det):
        return True
    cand = cand[valid_det]
    edge1 = edge1[valid_det]
    edge2 = edge2[valid_det]
    h = h[valid_det]
    inv_det = 1.0 / det[valid_det]

    offsets = [np.zeros(3)] + [
        0.85 * R * (np.cos(th) * e1 + np.sin(th) * e2)
        for th in np.linspace(0.0, 2.0 * np.pi, 8, endpoint=False)
    ]
    for off in offsets:
        orig = origin_mid + off
        s = orig - cand[:, 0]
        u = inv_det * np.einsum("ij,ij->i", s, h)
        m = (u >= -1e-7) & (u <= 1.0 + 1e-7)
        if not np.any(m):
            continue
        q = np.cross(s[m], edge1[m])
        v = inv_det[m] * np.einsum("ij,j->i", q, d)
        m2 = (v >= -1e-7) & (u[m] + v <= 1.0 + 1e-7)
        if not np.any(m2):
            continue
        t_hit = inv_det[m][m2] * np.einsum("ij,ij->i", edge2[m][m2], q[m2])
        if np.any(t_hit > 1e-6):
            return False
    return True


def _has_coaxial_cone_at_end(p0, a, R, t_end, d, cones, faces):
    """True if cones already includes a full-circle concave cone at this end."""
    if not cones:
        return False
    p_end = p0 + a * t_end
    for rec in cones:
        span_deg = rec.get("angle_span_deg")
        if span_deg is not None and float(span_deg) < 300.0:
            continue
        if faces is not None and classify_cone(rec, faces) != "concave":
            continue
        ac = unit(rec["axis"])
        if abs(float(np.dot(a, ac))) < 0.999:
            continue
        pc = np.asarray(rec["point"], float)
        dp = pc - p0
        perp = dp - a * float(np.dot(dp, a))
        if float(np.linalg.norm(perp)) > max(0.05, 0.1 * R):
            continue
        tc0, tc1 = (float(x) for x in rec["axial_span"])
        s0 = float(np.dot((pc + ac * tc0) - p_end, d))
        s1 = float(np.dot((pc + ac * tc1) - p_end, d))
        s_lo, s_hi = min(s0, s1), max(s0, s1)
        if s_hi > 0.05 and s_lo < max(0.5, 0.25 * R):
            return True
    return False


def _fit_hole_mouth_flare(pt, p0, a, R, t_end, d, T, N, comp_fids):
    """Detect an analytic fillet or chamfer mouth flare connected to an open hole end.

    Returns ('fillet', rf, s_max), ('chamfer', slope_k, s_max), or None.
    """
    p_end = p0 + a * t_end
    max_flare = min(2.5 * R, 12.0)
    rel = T - p_end
    s_all = np.einsum("ijk,k->ij", rel, d)
    t_all = np.einsum("ijk,k->ij", T - p0, a)
    radial_vec = (T - p0) - t_all[:, :, None] * a[None, None, :]
    r_all = np.linalg.norm(radial_vec, axis=2)

    near = ((np.max(s_all, axis=1) > -0.2) & (np.min(s_all, axis=1) < max_flare + 0.2) &
            (np.min(r_all, axis=1) >= R - 0.15) & (np.max(r_all, axis=1) <= R + max_flare + 0.2))
    local_idx = np.flatnonzero(near)
    if len(local_idx) < 8:
        return None

    hole_global = set(int(f) for f in pt.get("face_ids", ()))
    if comp_fids is None or not hole_global:
        return None
    comp_arr = np.asarray(comp_fids, dtype=np.int64)
    v_to_f = defaultdict(list)
    local_keys = []
    seed_keys = set()
    visited = set()
    for pos, ti in enumerate(local_idx):
        tri = T[ti]
        keys = [tuple(np.round(tri[j], 4).tolist()) for j in range(3)]
        local_keys.append(keys)
        is_hole = int(comp_arr[ti]) in hole_global
        if is_hole:
            visited.add(pos)
            for j, k in enumerate(keys):
                if abs(float(s_all[ti, j])) < max(0.15, 0.05 * R):
                    seed_keys.add(k)
        else:
            for k in keys:
                v_to_f[k].append(pos)
    if not seed_keys:
        return None

    flare_pos = set()
    frontier = set(seed_keys)
    for _ in range(30):
        next_frontier = set()
        for k in frontier:
            for pos in v_to_f.get(k, ()):
                if pos in visited:
                    continue
                ti = local_idx[pos]
                if float(s_all[ti].max()) <= 0.01 or float(s_all[ti].min()) < -0.1:
                    continue
                if float(r_all[ti].min()) < R - 0.05 or float(r_all[ti].max()) > R + max_flare:
                    continue
                cm = T[ti].mean(axis=0) - p0
                rad = cm - float(np.dot(cm, a)) * a
                rn = float(np.linalg.norm(rad))
                if rn < 1e-6:
                    continue
                rad /= rn
                n = N[ti]
                if float(np.dot(n, rad)) < -0.15 and float(np.dot(n, d)) > 0.05:
                    visited.add(pos)
                    flare_pos.add(pos)
                    for kk in local_keys[pos]:
                        next_frontier.add(kk)
        if not next_frontier:
            break
        frontier = next_frontier

    if len(flare_pos) < 8:
        return None

    pts = np.vstack([T[local_idx[pos]] for pos in flare_pos])
    pts = np.unique(np.round(pts, 5), axis=0)
    s_v = (pts - p_end) @ d
    rel_p = pts - p0
    t_v = rel_p @ a
    rad_v = rel_p - np.outer(t_v, a)
    r_v = np.linalg.norm(rad_v, axis=1)
    m = (s_v > 0.05) & (r_v > R + 0.02)
    if int(np.sum(m)) < 12:
        return None
    sv = s_v[m]
    rv = r_v[m]
    s_max = float(sv.max())
    dr_max = float(rv.max() - R)
    if s_max < 0.15 or dr_max < 0.10:
        return None

    e1, e2 = perp_basis(a)
    th = np.arctan2(rad_v[m] @ e2, rad_v[m] @ e1)
    th_sorted = np.sort(th)
    gaps = np.diff(np.concatenate([th_sorted, [th_sorted[0] + 2.0 * np.pi]]))
    if float(2.0 * np.pi - gaps.max()) < np.pi:
        return None

    n_bins = min(12, max(4, int(np.sum(m)) // 8))
    edges = np.linspace(float(rv.min()), float(rv.max()), n_bins + 1)
    env_r, env_s = [], []
    for b0, b1 in zip(edges[:-1], edges[1:]):
        bm = (rv >= b0) & (rv <= b1)
        if int(np.sum(bm)) >= 3:
            env_r.append(float(np.median(rv[bm])))
            env_s.append(float(np.percentile(sv[bm], 95)))
    if len(env_r) < 3:
        return None
    env_r = np.asarray(env_r, float)
    env_s = np.asarray(env_s, float)
    dr = env_r - R

    rf_est = float(np.median((dr * dr + env_s * env_s) / (2.0 * dr)))
    err_f = float(np.median(np.abs(np.hypot(env_r - (R + rf_est), env_s) - rf_est)))
    k_est = float(np.median(dr / env_s))
    err_c = float(np.median(np.abs(dr - k_est * env_s) / np.hypot(1.0, k_est)))

    tol_f = 0.05 * max(rf_est, 1.0)
    tol_c = 0.05 * max(s_max, 1.0)
    if 0.1 <= rf_est <= 3.0 * R and err_f <= tol_f and err_f < err_c:
        return ("fillet", rf_est, s_max)
    if 0.1 <= k_est <= 5.0 and err_c <= tol_c:
        return ("chamfer", k_est, s_max)
    return None


def _build_open_hole_tool(pt, base, T, N, comp_fids, bbox, cones=None, faces=None):
    """If a hole patch ends inside base at an open mesh mouth, build a unified
    revolved cut tool extending cleanly through the outer surface (including any
    analytic fillet or chamfer mouth flare).

    Returns (revolved_tool, plain_extended_tool) or None if no extension is needed.
    """
    import cadquery as cq

    a = unit(pt["axis"])
    p0 = np.asarray(pt["point"], float)
    R = float(pt["radius"])
    t_lo, t_hi = sorted(float(x) for x in pt["axial_span"])
    t_mid = 0.5 * (t_lo + t_hi)

    def end_blocked(t_end, d):
        for eps in (0.05, 0.25):
            q = p0 + a * t_end + d * eps
            if base.isInside(cq.Vector(*q), 1e-4):
                return True
        return False

    lo_need = end_blocked(t_lo, -a) and _hole_end_is_open(p0, a, R, t_mid, -a, T)
    hi_need = end_blocked(t_hi, +a) and _hole_end_is_open(p0, a, R, t_mid, +a, T)
    if not (lo_need or hi_need):
        return None

    if bbox is not None:
        xmin, ymin, zmin, xmax, ymax, zmax = bbox
        corners = np.array([
            [x, y, z] for x in (xmin, xmax) for y in (ymin, ymax) for z in (zmin, zmax)
        ], float)
        proj = (corners - p0) @ a
        t_bbox_lo = float(proj.min()) - PRIM_EPS
        t_bbox_hi = float(proj.max()) + PRIM_EPS
    else:
        t_bbox_lo = t_lo - max(2.0 * R, 5.0)
        t_bbox_hi = t_hi + max(2.0 * R, 5.0)

    t_plain_lo = min(t_lo, t_bbox_lo) if lo_need else t_lo
    t_plain_hi = max(t_hi, t_bbox_hi) if hi_need else t_hi
    plain_tool = cq.Solid.makeCylinder(
        R, t_plain_hi - t_plain_lo,
        cq.Vector(*(p0 + a * t_plain_lo)), cq.Vector(*a), 360.0)

    lo_flare = None
    if lo_need and not _has_coaxial_cone_at_end(p0, a, R, t_lo, -a, cones, faces):
        lo_flare = _fit_hole_mouth_flare(pt, p0, a, R, t_lo, -a, T, N, comp_fids)
    hi_flare = None
    if hi_need and not _has_coaxial_cone_at_end(p0, a, R, t_hi, +a, cones, faces):
        hi_flare = _fit_hole_mouth_flare(pt, p0, a, R, t_hi, +a, T, N, comp_fids)

    if lo_flare is None and hi_flare is None:
        return plain_tool, plain_tool

    e1, e2 = perp_basis(a)
    wp = cq.Workplane(cq.Plane(origin=tuple(p0), xDir=tuple(e1), normal=tuple(np.cross(e1, a))))
    over = max(0.5, 0.1 * R)

    if lo_flare is not None:
        kind, val, s_max = lo_flare
        if kind == "fillet":
            rf = val
            t_cap_lo = t_lo - max(rf, s_max) - over
            wp = wp.moveTo(0.0, t_cap_lo).lineTo(R + rf, t_cap_lo).lineTo(R + rf, t_lo - rf)
            mid_r = R + rf - rf * np.cos(np.pi / 4.0)
            mid_t = t_lo - rf * np.sin(np.pi / 4.0)
            wp = wp.threePointArc((float(mid_r), float(mid_t)), (float(R), float(t_lo)))
        else:
            k = val
            s_cap = s_max + over
            t_cap_lo = t_lo - s_cap
            wp = wp.moveTo(0.0, t_cap_lo).lineTo(float(R + k * s_cap), float(t_cap_lo))
            wp = wp.lineTo(float(R), float(t_lo))
    else:
        wp = wp.moveTo(0.0, float(t_plain_lo)).lineTo(float(R), float(t_plain_lo))

    if hi_flare is not None:
        kind, val, s_max = hi_flare
        wp = wp.lineTo(float(R), float(t_hi))
        if kind == "fillet":
            rf = val
            t_cap_hi = t_hi + max(rf, s_max) + over
            mid_r = R + rf - rf * np.cos(np.pi / 4.0)
            mid_t = t_hi + rf * np.sin(np.pi / 4.0)
            wp = wp.threePointArc((float(mid_r), float(mid_t)), (float(R + rf), float(t_hi + rf)))
            wp = wp.lineTo(float(R + rf), float(t_cap_hi)).lineTo(0.0, float(t_cap_hi))
        else:
            k = val
            s_cap = s_max + over
            t_cap_hi = t_hi + s_cap
            wp = wp.lineTo(float(R + k * s_cap), float(t_cap_hi)).lineTo(0.0, float(t_cap_hi))
    else:
        wp = wp.lineTo(float(R), float(t_plain_hi)).lineTo(0.0, float(t_plain_hi))

    rev_tool = wp.close().revolve(360, (0, 0, 0), (0, 1, 0)).val()
    return rev_tool, plain_tool


def build_fillet_tool(pt):
    """Spandrel prism along a convex edge fillet of arbitrary span (1, 175) deg.

    The tool is bounded by the circular fillet arc from p0 to p1 and the two
    tangent lines at p0 and p1 meeting at their exact intersection corner
    at distance R / cos(span / 2) along the sector bisector -- reducing to
    the exact (R x R square - quarter circle) spandrel for 90-deg fillets.

    Spans within 0.5 deg of 90 are snapped to exact 90.0 deg for backward
    compatibility; degenerate or near-180-deg spans are rejected loudly.
    Profile points are expressed in local workplane coordinates via dot
    products with (u1, yDir), so either sector handedness is handled.
    """
    import cadquery as cq
    a = unit(pt["axis"])
    R = float(pt["radius"])
    t0, t1 = (float(x) for x in pt["axial_span"])
    h = abs(t1 - t0)
    base = np.asarray(pt["point"], float) + a * min(t0, t1)
    span = float(pt["angle_span_deg"])
    if abs(span - 90.0) <= 0.5:
        span = 90.0
    elif span <= 1.0 or span >= 175.0:
        raise ValueError(
            f"fillet tool: span {span:.4f} deg out of supported range (1, 175)")
    rad_span = np.radians(span)
    e1, e2 = perp_basis(a)
    t_start = np.radians(float(pt.get("angle_start_deg", 0.0)))
    u1 = np.cos(t_start) * e1 + np.sin(t_start) * e2
    u2 = np.cos(t_start + rad_span) * e1 + np.sin(t_start + rad_span) * e2
    t_mid = t_start + 0.5 * rad_span
    um = np.cos(t_mid) * e1 + np.sin(t_mid) * e2
    # workplane frame: x-axis = u1, y-axis = a x u1 (right-handed w.r.t. a).
    # local coords of base + v are (v.u1, v.yDir).
    ydir = np.cross(a, u1)
    p0 = (R, 0.0)                                   # sector edge 1
    pm = (float(R * np.dot(um, u1)), float(R * np.dot(um, ydir)))  # arc mid
    if span == 90.0:
        s = 1.0 if float(np.dot(u2, ydir)) >= 0 else -1.0
        p1 = (0.0, s * R)
        corner = (R, s * R)
    else:
        p1 = (float(R * np.dot(u2, u1)), float(R * np.dot(u2, ydir)))
        c_dist = R / float(np.cos(0.5 * rad_span))
        corner = (float(c_dist * np.dot(um, u1)),
                  float(c_dist * np.dot(um, ydir)))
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


# ---------------------------------------------------------------------------
# Optional primitives.py spheres / tori (sphere corner blends, torus rim
# fillets, hemisphere caps).  Only active when a primitives.py JSON is passed
# alongside the hinge JSON; hinge-only assembly never reaches this code.
# ---------------------------------------------------------------------------
# outward extension (mm) of a primitive cut tool past the exterior faces
PRIM_EPS = 1e-2
# tangency / coincidence tolerance (mm) for matching primitives to the base
PRIM_MATCH_TOL = 1e-2
# sphere centre vs corner-triple point Q dedup distance (mm)
CORNER_DEDUP_TOL = 1e-2


def _bbox_corners(bb):
    return np.array([[x, y, z] for x in (bb[0], bb[3])
                     for y in (bb[1], bb[4]) for z in (bb[2], bb[5])])


def _prim_component(rec, lab):
    ids = rec.get("face_ids") or []
    if not ids or lab is None or len(lab) == 0:
        return -1
    return patch_component({"face_ids": ids}, lab)


def sphere_corner_signs(sph, bbox, tol=PRIM_MATCH_TOL):
    """-> octant signs (one per axis) if a convex partial sphere is a box
    corner blend: its centre sits exactly one radius inside each of the
    three bbox faces of that corner, and the patch bbox lies on the corner
    side of the centre on every axis.  None otherwise (e.g. pill caps)."""
    if bbox is None:
        return None
    if sph.get("orientation", "convex") != "convex" or sph.get("full_sphere"):
        return None
    c = np.asarray(sph["center"], float)
    r = float(sph["radius"])
    sb = sph.get("bbox")
    if r <= 0 or sb is None:
        return None
    signs = []
    for j in range(3):
        d_lo = c[j] - bbox[j]
        d_hi = bbox[3 + j] - c[j]
        lo_ok = abs(d_lo - r) <= tol
        hi_ok = abs(d_hi - r) <= tol
        if lo_ok and hi_ok:
            # box only 2r thick on this axis: use the patch extent
            if sb[j] < c[j] - 0.25 * r and sb[3 + j] <= c[j] + tol:
                signs.append(-1.0)
            elif sb[3 + j] > c[j] + 0.25 * r and sb[j] >= c[j] - tol:
                signs.append(1.0)
            else:
                return None
        elif lo_ok:
            signs.append(-1.0)
        elif hi_ok:
            signs.append(1.0)
        else:
            return None
        s = signs[-1]
        # patch must lie on the corner side of the centre
        if s < 0 and sb[3 + j] > c[j] + tol:
            return None
        if s > 0 and sb[j] < c[j] - tol:
            return None
    return tuple(signs)


def build_sphere_corner_tool(sph, signs, eps=PRIM_EPS):
    """(octant box - sphere) at a spherical box corner.

    The octant box spans [centre .. corner] on each axis, extended by eps
    past the three exterior faces so the boolean overlaps cleanly."""
    import cadquery as cq
    c = np.asarray(sph["center"], float)
    r = float(sph["radius"])
    s = np.asarray(signs, float)
    lo = c + np.minimum(0.0, (r + eps) * s)
    hi = c + np.maximum(0.0, (r + eps) * s)
    box = cq.Solid.makeBox(*(hi - lo), cq.Vector(*lo))
    sph_solid = cq.Solid.makeSphere(r, cq.Vector(*c), angleDegrees1=-90,
                                    angleDegrees2=90, angleDegrees3=360)
    return box.cut(sph_solid)


def _torus_is_rim(t):
    if t.get("orientation", "convex") != "convex":
        return False
    maj = t.get("major_span_deg", t.get("u_span_deg"))
    mnr = t.get("minor_span_deg", t.get("v_span_deg"))
    full_major = t.get("full_major", maj is not None and float(maj) >= 330.0)
    full_minor = t.get("full_minor", mnr is not None and float(mnr) >= 330.0)
    return bool(full_major) and not bool(full_minor)


def match_rim_torus(t, boss, bbox, tol=PRIM_MATCH_TOL):
    """-> rim side (+1/-1 along the boss axis) if torus t is a convex rim
    fillet of the single boss cylinder, else None.

    Requires: full-major / partial-minor convex torus, axis parallel to and
    coincident with the boss axis, boss radius == R + r (outer tangency),
    and the torus patch lying between its centre plane and one bbox end."""
    if bbox is None or not _torus_is_rim(t) or t.get("bbox") is None:
        return None
    a = unit(boss["axis"])
    ta = unit(t["axis"])
    if abs(abs(float(np.dot(a, ta))) - 1.0) > 1e-6:
        return None
    if line_closest_dist(t["center"], ta, boss["point"], a) > tol:
        return None
    R, r = float(t["major_radius"]), float(t["minor_radius"])
    if abs(float(boss["radius"]) - (R + r)) > tol:
        return None
    c = np.asarray(t["center"], float)
    rel = (_bbox_corners(t["bbox"]) - c) @ a
    lo, hi = float(rel.min()), float(rel.max())
    if hi > 0.25 * r and lo >= -tol:
        side = 1.0
    elif -lo > 0.25 * r and hi <= tol:
        side = -1.0
    else:
        return None
    proj = (_bbox_corners(bbox) - c) @ a
    end = float(proj.max()) if side > 0 else float(proj.min())
    if side * end < 0.5 * r:
        return None
    return side


def build_torus_rim_tool(t, boss_axis, side, end_axial, eps=PRIM_EPS):
    """Annular ring [R .. R+r+eps] over the axial span from the torus centre
    plane to the rim end cap (+eps), minus the torus: the material a convex
    rim fillet removes from the full-height cylinder."""
    import cadquery as cq
    a = unit(boss_axis)
    c = np.asarray(t["center"], float)
    R, r = float(t["major_radius"]), float(t["minor_radius"])
    s_c = float(np.dot(c, a))
    length = side * (end_axial - s_c) + eps
    if length <= eps:
        raise ValueError("torus rim tool: non-positive axial length")
    start = c if side > 0 else c + a * (end_axial - eps)
    direction = a if side > 0 else -a
    outer = cq.Solid.makeCylinder(R + r + eps, length, cq.Vector(*start),
                                  cq.Vector(*direction), 360.0)
    inner = cq.Solid.makeCylinder(R, length + 2.0 * eps,
                                  cq.Vector(*(start - direction * eps)),
                                  cq.Vector(*direction), 360.0)
    ring = outer.cut(inner)
    torus = cq.Solid.makeTorus(R, r, cq.Vector(*c), cq.Vector(*a))
    return ring.cut(torus)


def match_cap_sphere(sph, boss, tol=PRIM_MATCH_TOL):
    """-> cap side (+1/-1) if a convex partial sphere is a hemisphere cap on
    the boss cylinder end (pill_R5_L20): same radius, centre on the axis at
    a cylinder end, patch extending beyond that end."""
    if sph.get("orientation", "convex") != "convex" or sph.get("full_sphere"):
        return None
    if sph.get("bbox") is None:
        return None
    r = float(sph["radius"])
    if abs(float(boss["radius"]) - r) > tol:
        return None
    a = unit(boss["axis"])
    c = np.asarray(sph["center"], float)
    p0 = np.asarray(boss["point"], float)
    d = c - p0
    if np.linalg.norm(d - np.dot(d, a) * a) > tol:
        return None
    s_c = float(np.dot(d, a))
    t0, t1 = (float(x) for x in boss["axial_span"])
    rel = (_bbox_corners(sph["bbox"]) - c) @ a
    lo, hi = float(rel.min()), float(rel.max())
    if abs(s_c - max(t0, t1)) <= tol and hi > 0.5 * r and lo >= -tol:
        return 1.0
    if abs(s_c - min(t0, t1)) <= tol and -lo > 0.5 * r and hi <= tol:
        return -1.0
    return None


def build_hemisphere_cap(sph, boss_axis, side):
    """Half sphere on the cap side of the plane through the centre."""
    import cadquery as cq
    a = unit(boss_axis)
    c = np.asarray(sph["center"], float)
    r = float(sph["radius"])
    sph_solid = cq.Solid.makeSphere(r, cq.Vector(*c), angleDegrees1=-90,
                                    angleDegrees2=90, angleDegrees3=360)
    L = 4.0 * r
    # box covering the half-space on the cylinder side of the centre plane
    o = c - L * (np.abs(perp_basis(a)[0]) + np.abs(perp_basis(a)[1]))
    o = o - a * L if side > 0 else o
    box = cq.Solid.makeBox(2 * L, 2 * L, L, cq.Vector(*o), cq.Vector(*a))
    return sph_solid.cut(box)


def _apply_primitives(base, bosses, bbox, triples, spheres, tori, report,
                      skip_fillets=False):
    """Apply optional primitives.py spheres/tori to an assembled component.

    * torus rim fillets: a single boss cylinder is extended to the component
      bbox on the rim side, then the annular (ring - torus) tool is cut;
    * spherical box corners: (octant box - sphere) is cut, unless a
      corner-triple tool already cut that corner (centre within
      CORNER_DEDUP_TOL of the triple point Q);
    * hemisphere caps on a boss cylinder end (pill) are fused on.

    -> (base, number of boolean operations applied)."""
    import cadquery as cq
    n_ops = 0
    n_rim = n_corner = n_cap = n_dup = 0

    # --- torus rim fillets on a single boss cylinder ---
    if len(bosses) == 1 and bbox is not None:
        boss = bosses[0]
        a = unit(boss["axis"])
        p0 = np.asarray(boss["point"], float)
        Rb = float(boss["radius"])
        t0, t1 = (float(x) for x in boss["axial_span"])
        s_lo, s_hi = min(t0, t1), max(t0, t1)
        proj = (_bbox_corners(bbox) - p0) @ a
        b_lo, b_hi = float(proj.min()), float(proj.max())
        rims = [(t, match_rim_torus(t, boss, bbox)) for t in tori]
        rims = [(t, sd) for t, sd in rims if sd is not None]
        # Extend the boss to the component bbox on each rim side.  The
        # extension is REBUILT as one cylinder over the full span rather
        # than fused on: a fused extension leaves a seam edge around the
        # cylinder, and cutting the rim tool across that seam splits the
        # removed spandrel off as a separate solid instead of deleting it.
        # Only done while the base is still the untouched boss cylinder.
        if rims and not report.get("hole") and not report.get("fillet") \
                and not report.get("concave_fillet"):
            n_lo, n_hi = s_lo, s_hi
            for _, sd in rims:
                if sd > 0:
                    n_hi = max(n_hi, b_hi)
                else:
                    n_lo = min(n_lo, b_lo)
            if n_hi > s_hi + 1e-9 or n_lo < s_lo - 1e-9:
                base = cq.Solid.makeCylinder(
                    Rb, n_hi - n_lo, cq.Vector(*(p0 + a * n_lo)),
                    cq.Vector(*a), 360.0)
        for t, side in rims:
            if skip_fillets:
                report["skipped_torus_rims"] = report.get("skipped_torus_rims", 0) + 1
                continue
            end_axial = float(np.dot(p0, a)) + (b_hi if side > 0 else b_lo)
            try:
                tool = build_torus_rim_tool(t, a, side, end_axial)
                base = base.cut(tool, tol=FUZZ_TOL)
                base = _clean_fillet_cut_result(base)
                n_ops += 1
                n_rim += 1
            except Exception as exc:
                print(f"  torus rim tool skipped: {exc}")

    # --- spherical box corners ---
    caps = []
    triple_pts = [np.asarray(Q, float) for Q, _ in triples]
    done_centres = []
    for sph in spheres:
        signs = sphere_corner_signs(sph, bbox)
        if signs is None:
            caps.append(sph)
            continue
        c = np.asarray(sph["center"], float)
        if any(np.linalg.norm(c - Q) < CORNER_DEDUP_TOL for Q in triple_pts) or \
                any(np.linalg.norm(c - d) < CORNER_DEDUP_TOL for d in done_centres):
            n_dup += 1
            continue
        if skip_fillets:
            report["skipped_sphere_corners"] = report.get("skipped_sphere_corners", 0) + 1
            continue
        try:
            base = base.cut(build_sphere_corner_tool(sph, signs), tol=FUZZ_TOL)
            base = _clean_fillet_cut_result(base)
            done_centres.append(c)
            n_ops += 1
            n_corner += 1
        except Exception as exc:
            print(f"  sphere corner tool skipped: {exc}")

    # --- hemisphere caps on a boss cylinder (pill) ---
    if len(bosses) == 1:
        for sph in caps:
            side = match_cap_sphere(sph, bosses[0])
            if side is None:
                continue
            try:
                cap = build_hemisphere_cap(sph, bosses[0]["axis"], side)
                base = base.fuse(cap, tol=FUZZ_TOL)
                sols = base.Solids() if isinstance(base, cq.Compound) else [base]
                if len(sols) == 1:
                    base = sols[0]
                n_ops += 1
                n_cap += 1
            except Exception as exc:
                print(f"  hemisphere cap skipped: {exc}")

    report["torus_rims"] = n_rim
    report["sphere_corners"] = n_corner
    report["sphere_corners_dedup"] = n_dup
    report["sphere_caps"] = n_cap
    if n_rim or n_corner or n_dup or n_cap:
        print(f"  primitives: torus_rims={n_rim} sphere_corners={n_corner} "
              f"dedup_corners={n_dup} sphere_caps={n_cap}")
    return base, n_ops


def _prepare_torus_cap_fillets(remaining_fillets, tori, bbox):
    """Detect cap-perimeter fillets evidenced by 4 convex quarter-tori.

    When a rectangular plate/block has 4 axial corner fillets (radius R_vert)
    and a cap perimeter fillet (radius R_cap < R_vert) rolling around them,
    the axial corner cylinders terminate at R_cap from the cap plane and 4
    convex quarter-tori (major = R_vert - R_cap, minor = R_cap) sit at the
    corners.  Cutting the axial fillets only to their truncated span leaves
    overhanging sharp corner blocks on the cap.

    Returns (updated_fillets, cap_specs), where each cap_spec is
    (ax_idx, side, r_cap).  The matched axial corner fillets are copied with
    their axial_span extended to the cap plane, and any horizontal fillets on
    that same cap plane with radius ~ r_cap are omitted so native OCCT
    OuterWire filleting produces all 4 straight fillets and all 4 corner tori
    as exact analytic surfaces in one manifold operation.
    """
    if bbox is None or not remaining_fillets or not tori or len(tori) < 4:
        return remaining_fillets, []
    bmin = np.asarray(bbox[:3], dtype=float)
    bmax = np.asarray(bbox[3:], dtype=float)

    groups = defaultdict(list)
    for t in tori:
        if t.get("orientation") != "convex":
            continue
        if t.get("full_major") or t.get("full_minor"):
            continue
        u_span = float(t.get("major_span_deg", t.get("u_span_deg", 0.0)))
        v_span = float(t.get("minor_span_deg", t.get("v_span_deg", 0.0)))
        if not (70.0 <= u_span <= 110.0 and 70.0 <= v_span <= 110.0):
            continue
        r_maj = float(t.get("major_radius", 0.0))
        r_min = float(t.get("minor_radius", 0.0))
        if r_maj <= 1e-6 or r_min <= 1e-6:
            continue
        ax = unit(t["axis"])
        ax_idx = int(np.argmax(np.abs(ax)))
        if abs(float(ax[ax_idx])) < 0.999:
            continue
        c = np.asarray(t["center"], dtype=float)
        tol_z = max(0.05, 0.02 * r_min)
        side = None
        if abs(c[ax_idx] - (bmax[ax_idx] - r_min)) <= tol_z:
            side = 1
        elif abs(c[ax_idx] - (bmin[ax_idx] + r_min)) <= tol_z:
            side = -1
        if side is not None:
            groups[(ax_idx, side)].append((t, c, r_maj, r_min))

    if not groups:
        return remaining_fillets, []

    fillets_out = [dict(pt) for pt in remaining_fillets]
    drop_indices = set()
    cap_specs = []

    for (ax_idx, side), items in groups.items():
        if len(items) != 4:
            continue
        r_mins = [it[3] for it in items]
        r_cap = float(np.median(r_mins))
        tol_r = max(0.05, 0.02 * r_cap)
        if any(abs(rm - r_cap) > tol_r for rm in r_mins):
            continue
        other = [j for j in range(3) if j != ax_idx]
        matched_fidx = []
        used = set()
        for _t, c, r_maj, r_min in items:
            r_vert = r_maj + r_min
            tol_v = max(0.05, 0.02 * r_vert)
            tol_xy = max(0.10, 0.02 * r_vert)
            found = None
            for fi, pt in enumerate(fillets_out):
                if fi in used:
                    continue
                fa = unit(pt["axis"])
                if abs(float(fa[ax_idx])) < 0.999:
                    continue
                if abs(float(pt["radius"]) - r_vert) > tol_v:
                    continue
                fp = np.asarray(pt["point"], dtype=float)
                if float(np.hypot(fp[other[0]] - c[other[0]],
                                  fp[other[1]] - c[other[1]])) <= tol_xy:
                    found = fi
                    break
            if found is None:
                matched_fidx = []
                break
            used.add(found)
            matched_fidx.append(found)
        if len(matched_fidx) != 4:
            continue

        # Only a complete rectangular set of outer corners qualifies.
        cap_coord = float(bmax[ax_idx] if side > 0 else bmin[ax_idx])
        corners = set()
        valid = True
        for (_t, c, r_maj, r_min), fi in zip(items, matched_fidx):
            r_vert = r_maj + r_min
            tol = max(0.10, 0.02 * r_vert)
            corner = []
            for j in other:
                if abs(c[j] - (bmin[j] + r_vert)) <= tol:
                    corner.append(0)
                elif abs(c[j] - (bmax[j] - r_vert)) <= tol:
                    corner.append(1)
                else:
                    valid = False
                    corner.append(-1)
            corners.add(tuple(corner))
            pt = fillets_out[fi]
            fa = unit(pt["axis"])
            fp = np.asarray(pt["point"], dtype=float)
            ends = [float(fp[ax_idx] + fa[ax_idx] * float(t))
                    for t in pt["axial_span"]]
            cap_end = max(ends) if side > 0 else min(ends)
            if (abs(cap_end - (cap_coord - side * r_min)) > max(0.10, 0.05 * r_min)
                    or abs(float(pt.get("angle_span_deg", 0.0)) - 90.0) > 0.5):
                valid = False
        if not valid or len(corners) != 4:
            continue

        for fi in matched_fidx:
            pt = fillets_out[fi]
            fa = unit(pt["axis"])
            fp = np.asarray(pt["point"], dtype=float)
            t0, t1 = (float(x) for x in pt["axial_span"])
            t_lo, t_hi = min(t0, t1), max(t0, t1)
            t_cap = (cap_coord - float(fp[ax_idx])) / float(fa[ax_idx])
            pt["axial_span"] = [min(t_lo, t_cap), max(t_hi, t_cap)]

        plane_coord = cap_coord - side * r_cap
        for fi, pt in enumerate(fillets_out):
            if fi in used:
                continue
            fa = unit(pt["axis"])
            if abs(float(fa[ax_idx])) > 0.05:
                continue
            if abs(float(pt["radius"]) - r_cap) > tol_r:
                continue
            fp = np.asarray(pt["point"], dtype=float)
            if abs(float(fp[ax_idx]) - plane_coord) <= max(0.05, 0.02 * r_cap):
                horizontal = abs(float(fa[other[0]])) > 0.999 or abs(float(fa[other[1]])) > 0.999
                if not horizontal:
                    continue
                across = other[1] if abs(float(fa[other[0]])) > 0.999 else other[0]
                tol = max(0.05, 0.02 * r_cap)
                if (abs(float(fp[across]) - (bmin[across] + r_cap)) <= tol
                        or abs(float(fp[across]) - (bmax[across] - r_cap)) <= tol):
                    drop_indices.add(fi)

        cap_specs.append((ax_idx, side, r_cap))

    # Keep the change scoped to a single evidenced cap.
    if len(cap_specs) != 1:
        return remaining_fillets, []
    fillets_out = [pt for fi, pt in enumerate(fillets_out) if fi not in drop_indices]
    return fillets_out, cap_specs


def _apply_torus_cap_fillets(base, bbox, cap_specs):
    """Apply native OCCT OuterWire fillets for torus-evidenced cap perimeters."""
    if not cap_specs or bbox is None:
        return base, 0
    import cadquery as cq
    from reconstruct import check_manifold
    from OCP.BRepFilletAPI import BRepFilletAPI_MakeFillet
    from OCP.BRepTools import BRepTools
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    bmin = np.asarray(bbox[:3], dtype=float)
    bmax = np.asarray(bbox[3:], dtype=float)
    n_applied = 0
    for ax_idx, side, r_cap in cap_specs:
        cap_coord = float(bmax[ax_idx] if side > 0 else bmin[ax_idx])
        tol_c = max(0.05, 0.02 * r_cap)
        cap_face = None
        for f in base.Faces():
            if f.geomType() != "PLANE":
                continue
            nv = f.normalAt()
            n_arr = (nv.x, nv.y, nv.z)
            if side * n_arr[ax_idx] < 0.999:
                continue
            bb = f.BoundingBox()
            fc = (bb.xmax if side > 0 else bb.xmin,
                  bb.ymax if side > 0 else bb.ymin,
                  bb.zmax if side > 0 else bb.zmin)[ax_idx]
            if abs(fc - cap_coord) <= tol_c:
                cap_face = f
                break
        if cap_face is None:
            continue
        try:
            ow = BRepTools.OuterWire_s(cap_face.wrapped)
            outer = cq.Wire(ow)
            outer_edges = outer.Edges()
            if sorted(e.geomType() for e in outer_edges) != ["CIRCLE"] * 4 + ["LINE"] * 4:
                continue
            ob = outer.BoundingBox()
            olo = (ob.xmin, ob.ymin, ob.zmin)
            ohi = (ob.xmax, ob.ymax, ob.zmax)
            other = [j for j in range(3) if j != ax_idx]
            radii = [e.radius() for e in outer_edges if e.geomType() == "CIRCLE"]
            radius = float(np.mean(radii))
            tol = max(0.10, 0.02 * radius)
            if any(abs(olo[j] - bmin[j]) > tol or abs(ohi[j] - bmax[j]) > tol
                   for j in other):
                continue
            if any(abs(r - radius) > tol for r in radii):
                continue
            expected_area = ((bmax[other[0]] - bmin[other[0]])
                             * (bmax[other[1]] - bmin[other[1]])
                             - (4.0 - np.pi) * radius ** 2)
            actual_area = cq.Face.makeFromWires(outer).Area()
            if abs(actual_area - expected_area) > max(0.01, 0.005 * expected_area):
                continue
            mk = BRepFilletAPI_MakeFillet(base.wrapped)
            exp = TopExp_Explorer(ow, TopAbs_EDGE)
            n_edges = 0
            while exp.More():
                mk.Add(float(r_cap), TopoDS.Edge_s(exp.Current()))
                n_edges += 1
                exp.Next()
            if n_edges < 4:
                continue
            mk.Build()
            if not mk.IsDone():
                continue
            cand = cq.Shape.cast(mk.Shape()).clean()
            sols = cand.Solids() if isinstance(cand, cq.Compound) else [cand]
            if len(sols) != 1:
                continue
            cand = sols[0]
            if (cand.isValid() and check_manifold(cand) == 0
                    and _solid_tessellates(cand)):
                base = cand
                n_applied += 1
        except Exception as exc:
            print(f"  torus cap fillet skipped: {exc}")
    return base, n_applied


# ---------------------------------------------------------------------------
# Non-circular (planar-walled / inner-loop) through-hole extraction
# ---------------------------------------------------------------------------

def _poly_area_2d(pts):
    """Unsigned area of a 2D polygon given as an (N, 2) array."""
    x = pts[:, 0]
    y = pts[:, 1]
    return 0.5 * abs(float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1))))


def _point_in_poly_2d(pt, poly):
    """Ray-casting point-in-polygon test for 2D point (x, y) and (N, 2) poly."""
    px, py = float(pt[0]), float(pt[1])
    inside = False
    n = len(poly)
    for i in range(n):
        x1, y1 = float(poly[i, 0]), float(poly[i, 1])
        x2, y2 = float(poly[(i + 1) % n, 0]), float(poly[(i + 1) % n, 1])
        if (y1 > py) != (y2 > py):
            x_int = x1 + (py - y1) * (x2 - x1) / (y2 - y1)
            if px < x_int:
                inside = not inside
    return inside


def _simplify_collinear_2d(pts, tol=1e-4):
    """Remove redundant collinear intermediate vertices from a closed 2D loop."""
    pts = [np.asarray(p, float) for p in pts]
    if len(pts) <= 3:
        return np.asarray(pts, float)
    changed = True
    while changed and len(pts) > 3:
        changed = False
        out = []
        n = len(pts)
        for i in range(n):
            p_prev = out[-1] if out else pts[i - 1]
            p_cur = pts[i]
            p_next = pts[(i + 1) % n]
            seg = p_next - p_prev
            seg_len = float(np.linalg.norm(seg))
            if seg_len < 1e-12:
                changed = True
                continue
            d1 = p_cur - p_prev
            d2 = p_next - p_cur
            # Perpendicular distance from p_cur to line p_prev -> p_next
            cross = abs(float(seg[0] * d1[1] - seg[1] * d1[0]))
            if cross <= tol * seg_len and float(np.dot(d1, d2)) >= -1e-12:
                changed = True
                continue
            out.append(p_cur)
        if len(out) >= 3:
            pts = out
        else:
            break
    return np.asarray(pts, float)


def _extract_planar_inner_loops(tris_2d, dec=4):
    """Extract inner boundary loops from an (M, 3, 2) array of coplanar triangles.

    Returns a list of dicts {pts, area, bbox, centroid} for each closed inner
    loop strictly enclosed by a larger outer boundary loop.
    """
    if len(tris_2d) == 0:
        return []
    key_sum = {}
    key_cnt = {}
    edge_cnt = {}
    for tri in tris_2d:
        ks = []
        for k in range(3):
            u, v = float(tri[k, 0]), float(tri[k, 1])
            key = (round(u, dec), round(v, dec))
            ks.append(key)
            if key in key_sum:
                key_sum[key][0] += u
                key_sum[key][1] += v
                key_cnt[key] += 1
            else:
                key_sum[key] = [u, v]
                key_cnt[key] = 1
        if ks[0] == ks[1] or ks[1] == ks[2] or ks[2] == ks[0]:
            continue
        for i in range(3):
            a, b = ks[i], ks[(i + 1) % 3]
            ek = (a, b) if a < b else (b, a)
            edge_cnt[ek] = edge_cnt.get(ek, 0) + 1

    adj = defaultdict(list)
    for (a, b), cnt in edge_cnt.items():
        if cnt == 1:
            adj[a].append(b)
            adj[b].append(a)
    if not adj:
        return []

    key_xy = {k: (key_sum[k][0] / key_cnt[k], key_sum[k][1] / key_cnt[k])
              for k in adj}

    visited = set()
    loops = []
    for start in adj:
        if start in visited:
            continue
        # Only trace clean simple degree-2 boundary cycles
        comp_verts = []
        q = [start]
        visited.add(start)
        clean = True
        while q:
            u = q.pop()
            comp_verts.append(u)
            if len(adj[u]) != 2:
                clean = False
            for nb in adj[u]:
                if nb not in visited:
                    visited.add(nb)
                    q.append(nb)
        if not clean or len(comp_verts) < 3:
            continue
        ordered = []
        cur = start
        prev = None
        for _ in range(len(comp_verts)):
            ordered.append(key_xy[cur])
            nbs = adj[cur]
            nxt = nbs[0] if nbs[0] != prev else nbs[1]
            prev, cur = cur, nxt
        pts = np.asarray(ordered, float)
        area = _poly_area_2d(pts)
        if area <= 1e-6:
            continue
        bb = (float(pts[:, 0].min()), float(pts[:, 1].min()),
              float(pts[:, 0].max()), float(pts[:, 1].max()))
        centroid = (float(pts[:, 0].mean()), float(pts[:, 1].mean()))
        loops.append({"pts": pts, "area": area, "bbox": bb, "centroid": centroid})

    if len(loops) < 2:
        return []
    loops.sort(key=lambda lp: -lp["area"])
    outers = []
    inners = []
    for lp in loops:
        # Test whether this loop is enclosed by an already-accepted outer loop
        probe = lp["pts"][0]
        enclosed = any(
            lp["bbox"][0] >= o["bbox"][0] - 1e-3
            and lp["bbox"][1] >= o["bbox"][1] - 1e-3
            and lp["bbox"][2] <= o["bbox"][2] + 1e-3
            and lp["bbox"][3] <= o["bbox"][3] + 1e-3
            and _point_in_poly_2d(probe, o["pts"])
            for o in outers
        )
        if enclosed:
            inners.append(lp)
        else:
            outers.append(lp)
    return inners


def _loop_matches_cyl_hole(lp, axis, cyl_holes):
    """True if 2D inner loop lp on a plane normal to axis matches an
    already-classified circular cylinder hole patch."""
    if not cyl_holes:
        return False
    e_axis = np.zeros(3)
    e_axis[axis] = 1.0
    axes2d = [j for j in range(3) if j != axis]
    pts = lp["pts"]
    for pt in cyl_holes:
        a = unit(pt["axis"])
        if abs(float(np.dot(a, e_axis))) < 0.99:
            continue
        R = float(pt["radius"])
        if R <= 0:
            continue
        c3 = np.asarray(pt["point"], float)
        c2 = np.array([c3[axes2d[0]], c3[axes2d[1]]], float)
        radii = np.linalg.norm(pts - c2, axis=1)
        tol = max(0.1, 0.05 * R)
        if float(np.max(np.abs(radii - R))) <= tol:
            return True
    return False


def _planar_through_hole_loops(faces, comp_fids, bbox, cyl_holes):
    """Find non-circular through-hole inner loops on opposite bbox slab faces.

    Returns list of (axis, lo_val, hi_val, simplified_pts_2d).
    """
    if bbox is None or comp_fids is None or len(comp_fids) == 0:
        return []
    comp_fids = np.asarray(comp_fids, dtype=np.int64)
    is_bm = isinstance(faces, stl_io.BinaryMesh)
    if is_bm:
        N_all = faces.N[comp_fids]
        P_all = faces.face_vertices()[comp_fids]
    else:
        # OCCT fallback: only inspect triangle faces (e.g. ASCII STL); skip
        # analytic STEP faces whose holes are already handled or B-Rep wires.
        N_list = []
        P_list = []
        for fid in comp_fids:
            f = faces[int(fid)]
            verts = stl_io._face_verts(f)
            if len(verts) != 3:
                return []
            try:
                N_list.append(stl_io._face_normal_xyz(f))
            except Exception:
                return []
            P_list.append(verts)
        if not P_list:
            return []
        N_all = np.asarray(N_list, float)
        P_all = np.asarray(P_list, float)

    found = []
    for axis in range(3):
        lo_val = float(bbox[axis])
        hi_val = float(bbox[3 + axis])
        span = hi_val - lo_val
        if span <= 1e-6:
            continue
        tol_plane = max(1e-2, 1e-4 * span)
        axes2d = [j for j in range(3) if j != axis]

        lo_mask = (N_all[:, axis] < -0.999) & np.all(
            np.abs(P_all[:, :, axis] - lo_val) <= tol_plane, axis=1)
        hi_mask = (N_all[:, axis] > 0.999) & np.all(
            np.abs(P_all[:, :, axis] - hi_val) <= tol_plane, axis=1)
        if not np.any(lo_mask) or not np.any(hi_mask):
            continue

        lo_tris = P_all[lo_mask][:, :, axes2d]
        hi_tris = P_all[hi_mask][:, :, axes2d]
        lo_inners = _extract_planar_inner_loops(lo_tris)
        if not lo_inners:
            continue
        hi_inners = _extract_planar_inner_loops(hi_tris)
        if not hi_inners:
            continue

        used_hi = set()
        for lp_lo in lo_inners:
            if _loop_matches_cyl_hole(lp_lo, axis, cyl_holes):
                continue
            bb0 = lp_lo["bbox"]
            dim0 = max(bb0[2] - bb0[0], bb0[3] - bb0[1], 1e-6)
            pos_tol = max(0.05, 0.02 * dim0)
            match_idx = None
            for idx, lp_hi in enumerate(hi_inners):
                if idx in used_hi:
                    continue
                bb1 = lp_hi["bbox"]
                if max(abs(bb0[k] - bb1[k]) for k in range(4)) > pos_tol:
                    continue
                if abs(lp_lo["area"] - lp_hi["area"]) > max(
                        1e-2, 0.05 * max(lp_lo["area"], lp_hi["area"])):
                    continue
                if np.hypot(lp_lo["centroid"][0] - lp_hi["centroid"][0],
                            lp_lo["centroid"][1] - lp_hi["centroid"][1]) > pos_tol:
                    continue
                match_idx = idx
                break
            if match_idx is None:
                continue
            used_hi.add(match_idx)
            pts_simp = _simplify_collinear_2d(lp_lo["pts"])
            if len(pts_simp) >= 3 and _poly_area_2d(pts_simp) > 1e-6:
                found.append((axis, lo_val, hi_val, pts_simp))
    return found


def _arc_contour_solid(axis, low, high, poly, tol=0.005):
    """Extrude a closed contour, replacing circular facet chains with arcs.

    Return None when no circular chain is found or the analytic solid is
    invalid, allowing the caller to retain the original polygonal prism.
    """
    import cadquery as cq

    try:
        p = np.asarray(poly, float)
        n = len(p)
        if n < 6:
            return None
        incoming = p - np.roll(p, 1, axis=0)
        outgoing = np.roll(p, -1, axis=0) - p
        l0 = np.linalg.norm(incoming, axis=1)
        l1 = np.linalg.norm(outgoing, axis=1)
        if np.any(l0 <= 1e-9):
            return None
        cross = incoming[:, 0] * outgoing[:, 1] - incoming[:, 1] * outgoing[:, 0]
        dot = np.sum(incoming * outgoing, axis=1)
        turn = np.degrees(np.arctan2(cross, dot))
        ratio = np.maximum(l0, l1) / np.minimum(l0, l1)
        smooth = (np.abs(turn) > 0.05) & (np.abs(turn) < 35.0) & (ratio < 3.0)

        def linked(i, j):
            return bool(smooth[i] and smooth[j] and turn[i] * turn[j] > 0)

        start = next((i for i in range(n) if not linked((i - 1) % n, i)), None)
        arcs = {}
        if start is None:
            fit = _fit_corner_circle(p)
            if fit is None or fit[2] > tol:
                return None
            c, r, _ = fit
            v = (p[0] - c) / np.linalg.norm(p[0] - c)
            orient = 1.0 if _signed_poly_area_2d(p) > 0 else -1.0
            w = orient * np.array([-v[1], v[0]])
            segments = [
                ("arc", [c + r * v, c + r * w, c - r * v]),
                ("arc", [c - r * v, c - r * w, c + r * v]),
            ]
        else:
            p = np.roll(p, -start, axis=0)
            turn = np.roll(turn, -start)
            smooth = np.roll(smooth, -start)

            i = 0
            while i < n:
                j = i
                if smooth[i]:
                    while j + 1 < n and linked(j, j + 1):
                        j += 1
                chain = p[i:j + 1]
                if len(chain) >= 4:
                    fit = _fit_corner_circle(chain)
                    if fit is not None and fit[2] <= tol:
                        c, r, _ = fit
                        typical = float(np.median(np.linalg.norm(
                            np.diff(chain, axis=0), axis=1)))
                        direction = np.sign(turn[i])

                        def extends(end, neighbor):
                            a, b = p[end % n], p[neighbor % n]
                            length = float(np.linalg.norm(b - a))
                            if length > 1.5 * typical or length < typical / 3.0:
                                return False
                            if abs(float(np.linalg.norm(b - c)) - r) > tol:
                                return False
                            # The added vertex must continue around the same
                            # circle in the same direction.
                            va, vb = a - c, b - c
                            cr = va[0] * vb[1] - va[1] * vb[0]
                            signed = cr if neighbor > end else -cr
                            return bool(signed * direction > 0)

                        left, right = i, j
                        # Include the tangent junctions with adjacent straight
                        # edges, which are not themselves smooth-chain vertices.
                        if extends(i, i - 1):
                            left -= 1
                        if extends(j, j + 1):
                            right += 1
                        idx = np.arange(left, right + 1) % n
                        chain = p[idx]
                        refit = _fit_corner_circle(chain)
                        if refit is not None and refit[2] <= tol:
                            c, r, _ = refit
                        else:
                            left, right = i, j
                            chain = p[i:j + 1]
                            c, r, _ = fit
                        angles = np.unwrap(np.arctan2(
                            chain[:, 1] - c[1], chain[:, 0] - c[0]))
                        span = float(angles[-1] - angles[0])
                        if (abs(span) < np.radians(350.0)
                                and np.all(np.diff(angles) * direction > 0)):
                            amid = 0.5 * (angles[0] + angles[-1])
                            mid = c + r * np.array([np.cos(amid), np.sin(amid)])
                            arcs[left % n] = (
                                right - left, [chain[0], mid, chain[-1]])
                i = j + 1

            if not arcs:
                return None
            segments = []
            covered = set()
            for begin, (count, _) in arcs.items():
                for t in range(count):
                    edge = (begin + t) % n
                    if edge in covered:
                        return None
                    covered.add(edge)
            # Start walking at an edge that is not inside an arc.
            walk = next((k for k in range(n) if k not in covered), None)
            if walk is None:
                return None
            done = 0
            k = walk
            while done < n:
                if k in arcs:
                    count, pts = arcs[k]
                    segments.append(("arc", pts))
                else:
                    count = 1
                    segments.append(("line", [p[k], p[(k + 1) % n]]))
                k = (k + count) % n
                done += count
            if done != n:
                return None

        axes = [j for j in range(3) if j != axis]

        def vec(q):
            v = [0.0, 0.0, 0.0]
            v[axis] = float(low)
            v[axes[0]] = float(q[0])
            v[axes[1]] = float(q[1])
            return cq.Vector(*v)

        edges = []
        for kind, pts in segments:
            if kind == "arc":
                edges.append(cq.Edge.makeThreePointArc(*[vec(q) for q in pts]))
            else:
                edges.append(cq.Edge.makeLine(vec(pts[0]), vec(pts[1])))
        wire = cq.Wire.assembleEdges(edges)
        if not wire.IsClosed():
            return None
        face = cq.Face.makeFromWires(wire)
        ext = [0.0, 0.0, 0.0]
        ext[axis] = float(high - low)
        solid = cq.Solid.extrudeLinear(face, cq.Vector(*ext))
        if not solid.isValid() or len(solid.Solids()) != 1:
            return None
        if solid.Volume() < 0:
            solid = cq.Solid(solid.wrapped.Reversed())
        return solid
    except Exception:
        return None


def build_planar_hole_tool(axis, lo_val, hi_val, pts_2d, eps=PRIM_EPS):
    """Build an extruded prismatic through-hole tool from a 2D closed polygon."""
    import cadquery as cq
    axes2d = [j for j in range(3) if j != axis]
    t_start = lo_val - eps
    length = (hi_val - lo_val) + 2.0 * eps
    vecs = []
    for u, v in pts_2d:
        p = [0.0, 0.0, 0.0]
        p[axis] = t_start
        p[axes2d[0]] = float(u)
        p[axes2d[1]] = float(v)
        vecs.append(cq.Vector(*p))
    wire = cq.Wire.makePolygon(vecs, close=True)
    face = cq.Face.makeFromWires(wire)
    ext = [0.0, 0.0, 0.0]
    ext[axis] = length
    return cq.Solid.extrudeLinear(face, cq.Vector(*ext))



# ---------------------------------------------------------------------------
# Conical recess / hole cuts (cone_fit.py JSON)
# ---------------------------------------------------------------------------

def classify_cone(rec, faces):
    """-> 'concave' (recess/hole) or 'convex' (outer cone boss) from source
    outward face normals relative to the cone axis."""
    ids = rec.get("face_ids") or []
    if not ids:
        return "convex"
    a = unit(rec["axis"])
    p0 = np.asarray(rec["point"], float)
    if isinstance(faces, stl_io.BinaryMesh):
        idx = np.asarray([int(i) for i in ids if 0 <= int(i) < len(faces)],
                         dtype=np.int64)
        if len(idx) == 0:
            return "convex"
        d = faces.C[idx] - p0
        radial = d - np.outer(d @ a, a)
        rnorm = np.linalg.norm(radial, axis=1)
        keep = rnorm > 1e-9
        if not np.any(keep):
            return "convex"
        dots = np.einsum("ij,ij->i", faces.N[idx[keep]],
                         radial[keep] / rnorm[keep, None])
        return "concave" if float(np.median(dots)) < 0.0 else "convex"
    dots = []
    for i in ids:
        i = int(i)
        if i < 0 or i >= len(faces):
            continue
        f = faces[i]
        try:
            _area, cxyz = stl_io._face_area_center(f)
            nxyz = stl_io._face_normal_xyz(f)
        except Exception:
            continue
        d = np.asarray(cxyz, float) - p0
        radial = d - float(np.dot(d, a)) * a
        rn = float(np.linalg.norm(radial))
        if rn > 1e-9:
            dots.append(float(np.dot(nxyz, radial / rn)))
    if not dots:
        return "convex"
    return "concave" if float(np.median(dots)) < 0.0 else "convex"


def _cone_disk_is_clear(p0, a, t_lo, t_hi, r_inner, T):
    """True when no source triangle enters the interior disk r < r_inner
    strictly between axial coordinates t_lo and t_hi."""
    margin = min(0.05, 0.1 * (t_hi - t_lo))
    if t_hi - t_lo <= 2.0 * margin:
        return True
    lo_b, hi_b = t_lo + margin, t_hi - margin
    D = T - p0
    tt = D @ a
    # Triangles overlapping (lo_b, hi_b) axially
    ov = (tt.max(axis=1) > lo_b) & (tt.min(axis=1) < hi_b)
    if not np.any(ov):
        return True
    Dc = D[ov].mean(axis=1)
    tc = tt[ov].mean(axis=1)
    rc = np.linalg.norm(Dc - np.outer(tc, a), axis=1)
    if np.any((tc > lo_b) & (tc < hi_b) & (rc < r_inner)):
        return False
    Dv = D[ov].reshape(-1, 3)
    tv = tt[ov].reshape(-1)
    rv = np.linalg.norm(Dv - np.outer(tv, a), axis=1)
    return not bool(np.any((tv > lo_b) & (tv < hi_b) & (rv < r_inner)))


def _cone_end_extension(p0, a, t_end, r_end, k, side_sign, b_limit, T, N, eps):
    """Extend a filleted concave cone end across a rim fillet to b_limit or
    across a bottom fillet to a flat floor inside the cone disk."""
    if r_end <= 1e-6:
        return t_end, r_end
    max_gap = min(0.35 * r_end, 10.0)
    # 1. Open end separated from outer cap by a rim fillet
    gap_cap = side_sign * (b_limit - t_end)
    if PRIM_MATCH_TOL < gap_cap <= max_gap:
        t_lo, t_hi = (t_end, b_limit) if side_sign > 0 else (b_limit, t_end)
        if _cone_disk_is_clear(p0, a, t_lo, t_hi, 0.85 * r_end, T):
            t_new = b_limit + side_sign * eps
            r_new = max(0.0, r_end + k * (t_new - t_end))
            return t_new, r_new
    # 2. Blind end separated from a flat floor by a bottom fillet
    C = T.mean(axis=1)
    Dc = C - p0
    tc = Dc @ a
    # Floor normal opposes the outward extension direction (-side_sign * a)
    floor_mask = ((N @ a) * (-side_sign) > 0.99)
    dist = side_sign * (tc - t_end)
    floor_mask &= (dist > 0.05) & (dist <= max_gap)
    if not np.any(floor_mask):
        return t_end, r_end
    rc = np.linalg.norm(Dc[floor_mask] - np.outer(tc[floor_mask], a), axis=1)
    in_disk = rc < r_end
    if not np.any(in_disk):
        return t_end, r_end
    ids = np.flatnonzero(floor_mask)[in_disk]
    t_vals = tc[ids]
    areas = 0.5 * np.linalg.norm(np.cross(
        T[ids, 1] - T[ids, 0], T[ids, 2] - T[ids, 0]), axis=1)
    order = np.argsort(t_vals)
    groups = []
    start = 0
    for j in range(1, len(order) + 1):
        if j == len(order) or t_vals[order[j]] - t_vals[order[j - 1]] > 0.05:
            groups.append(order[start:j])
            start = j
    best = max(groups, key=lambda g: float(areas[g].sum()))
    floor_area = float(areas[best].sum())
    if floor_area < 0.25 * np.pi * r_end * r_end:
        return t_end, r_end
    t_floor = float(np.average(t_vals[best], weights=areas[best]))
    t_lo, t_hi = (t_end, t_floor) if side_sign > 0 else (t_floor, t_end)
    if not _cone_disk_is_clear(p0, a, t_lo, t_hi, 0.85 * r_end, T):
        return t_end, r_end
    r_new = max(0.0, r_end + k * (t_floor - t_end))
    return t_floor, r_new


def build_cone_cut_tool(rec, bbox, eps=PRIM_EPS, T=None, N=None):
    """Build a solid cone/frustum cut tool for a concave cone recess/hole.

    Any end flush with the component bbox along the cone axis is extended
    outward by eps (continuing the cone slope) to avoid coplanar boolean
    slivers, while a blind tip inside the body keeps its exact depth.
    When source triangles (T, N) are supplied, ends separated from an outer
    cap or flat floor by a rim/bottom fillet are extended to that boundary.
    """
    import cadquery as cq
    a = unit(rec["axis"])
    p0 = np.asarray(rec["point"], float)
    t0, t1 = float(rec["axial_span"][0]), float(rec["axial_span"][1])
    r0, r1 = float(rec["radius_start"]), float(rec["radius_end"])
    if t0 > t1:
        t0, t1 = t1, t0
        r0, r1 = r1, r0
    r0 = max(0.0, r0)
    r1 = max(0.0, r1)
    h = t1 - t0
    if h <= 1e-9 or (r0 <= 1e-9 and r1 <= 1e-9):
        raise ValueError("degenerate cone span or radii")
    k = (r1 - r0) / h
    t0_ext, r0_ext = t0, r0
    t1_ext, r1_ext = t1, r1
    if bbox is not None:
        proj = (_bbox_corners(bbox) - p0) @ a
        b_lo, b_hi = float(proj.min()), float(proj.max())
        if abs(t0 - b_lo) <= PRIM_MATCH_TOL:
            t0_ext = t0 - eps
            r0_ext = max(0.0, r0 - k * eps)
        elif T is not None and N is not None:
            t0_ext, r0_ext = _cone_end_extension(
                p0, a, t0, r0, k, -1.0, b_lo, T, N, eps)
        if abs(t1 - b_hi) <= PRIM_MATCH_TOL:
            t1_ext = t1 + eps
            r1_ext = max(0.0, r1 + k * eps)
        elif T is not None and N is not None:
            t1_ext, r1_ext = _cone_end_extension(
                p0, a, t1, r1, k, 1.0, b_hi, T, N, eps)
    # OCCT rejects tiny nonzero radii at a fitted cone apex.
    if r0_ext <= 1e-6:
        r0_ext = 0.0
    if r1_ext <= 1e-6:
        r1_ext = 0.0
    base_pt = p0 + a * t0_ext
    return cq.Solid.makeCone(
        r0_ext, r1_ext, t1_ext - t0_ext,
        cq.Vector(*base_pt), cq.Vector(*a))


# ---------------------------------------------------------------------------
# Rounded outer corners: constant vertical rounds and freeform corner blends
# ---------------------------------------------------------------------------

def _corner_cap_loops(tris_2d):
    """Closed boundary loops of coplanar cap triangles, largest first."""
    if len(tris_2d) == 0:
        return []
    flat = np.asarray(tris_2d, float).reshape(-1, 2)
    _, idx, inv = np.unique(np.round(flat, 4), axis=0,
                            return_index=True, return_inverse=True)
    ids = np.asarray(inv).reshape(-1, 3)
    coords = flat[idx]
    edges = defaultdict(int)
    for a, b, c in ids.tolist():
        if a == b or b == c or c == a:
            continue
        for p, q in ((a, b), (b, c), (c, a)):
            edges[(p, q) if p < q else (q, p)] += 1
    adj = defaultdict(list)
    for (a, b), cnt in edges.items():
        if cnt == 1:
            adj[a].append(b)
            adj[b].append(a)
    seen = set()
    loops = []
    for start in adj:
        if start in seen:
            continue
        comp = []
        stack = [start]
        seen.add(start)
        while stack:
            u = stack.pop()
            comp.append(u)
            for v in adj[u]:
                if v not in seen:
                    seen.add(v)
                    stack.append(v)
        if len(comp) < 3 or any(len(adj[u]) != 2 for u in comp):
            continue
        ordered = []
        prev, cur = None, start
        for _ in range(len(comp)):
            ordered.append(coords[cur])
            nbs = adj[cur]
            nxt = nbs[0] if nbs[0] != prev else nbs[1]
            prev, cur = cur, nxt
        loops.append(np.asarray(ordered, float))
    loops.sort(key=lambda lp: -_poly_area_2d(lp))
    return loops


def _corner_merge_loop(loop, tol):
    """Merge consecutive collinear edges of a closed loop."""
    pts = [np.asarray(p, float) for p in loop]
    n = len(pts)
    if n < 3:
        return np.asarray(pts, float)

    def collinear(a, b, c):
        d = c - a
        length = float(np.linalg.norm(d))
        if length <= 1e-12:
            return False
        ab = b - a
        return (abs(float(d[0] * ab[1] - d[1] * ab[0])) <= tol * length
                and float(np.dot(b - a, c - b)) >= 0)

    start = None
    for i in range(n):
        if not collinear(pts[i - 1], pts[i], pts[(i + 1) % n]):
            start = i
            break
    if start is None:
        return np.asarray(pts, float)
    pts = pts[start:] + pts[:start]
    out = [pts[0]]
    i = 1
    while i < n:
        # Extend a straight run while every intermediate point stays on it.
        j = i
        while j + 1 <= n:
            nxt = pts[(j + 1) % n] if j + 1 < n else pts[0]
            a = out[-1]
            if all(collinear(a, pts[m], nxt) for m in range(i, j + 1)):
                j += 1
                if j == n:
                    break
            else:
                break
        if j >= n:
            break
        out.append(pts[j])
        i = j + 1
    return np.asarray(out, float)


def _fit_corner_circle(pts):
    """Algebraic circle fit -> (center, radius, max residual) or None."""
    pts = np.asarray(pts, float)
    if len(pts) < 3:
        return None
    A = np.c_[2.0 * pts[:, 0], 2.0 * pts[:, 1], np.ones(len(pts))]
    b = np.sum(pts * pts, axis=1)
    try:
        sol, _, rank, _ = np.linalg.lstsq(A, b, rcond=None)
    except np.linalg.LinAlgError:
        return None
    if rank < 3:
        return None
    c = sol[:2]
    r2 = float(sol[2] + np.dot(c, c))
    if r2 <= 0:
        return None
    r = float(np.sqrt(r2))
    resid = float(np.max(np.abs(np.linalg.norm(pts - c, axis=1) - r)))
    return c, r, resid


def _rounded_loop_corners(loop, lo2, hi2, tol):
    """Find rounded corners of a rectangular-plate outer boundary.

    Returns {(su, sv): dict} with corner extents measured inward from the
    bounding-box corner. Sharp corners and straight chamfers are omitted.
    """
    p = _corner_merge_loop(loop, min(tol * 0.1, 1e-3))
    n = len(p)
    if n < 4:
        return {}
    mid = 0.5 * (p.min(axis=0) + p.max(axis=0))
    sides = {}
    for i in range(n):
        a, b = p[i], p[(i + 1) % n]
        d = b - a
        length = float(np.linalg.norm(d))
        if length <= tol:
            continue
        m = 0.5 * (a + b)
        for fixed in (0, 1):
            if abs(float(d[fixed])) <= max(1e-4, 1e-3 * length):
                side = int(m[fixed] > mid[fixed])
                key = (fixed, side)
                if key not in sides or length > sides[key][1]:
                    sides[key] = (i, length)
    if len(sides) != 4:
        return {}
    order = sorted((v[0], key) for key, v in sides.items())
    out = {}
    for s in range(4):
        ia, ka = order[s]
        ib, kb = order[(s + 1) % 4]
        if ka[0] == kb[0]:
            return {}
        chain_idx = [(ia + 1) % n]
        while chain_idx[-1] != ib:
            chain_idx.append((chain_idx[-1] + 1) % n)
            if len(chain_idx) > n:
                return {}
        chain = p[chain_idx]
        if len(chain) < 3:
            continue  # sharp corner or single-segment chamfer
        su = ka[1] if ka[0] == 0 else kb[1]
        sv = ka[1] if ka[0] == 1 else kb[1]
        q = chain.copy()
        q[:, 0] = q[:, 0] - lo2[0] if su == 0 else hi2[0] - q[:, 0]
        q[:, 1] = q[:, 1] - lo2[1] if sv == 0 else hi2[1] - q[:, 1]
        # Orient chain from the u-side wall (small u) to the v-side wall.
        if ka[0] == 1:
            q = q[::-1]
        lx = float(q[-1, 0])
        ly = float(q[0, 1])
        if lx <= tol or ly <= tol:
            continue
        # Allow small tessellation irregularities while rejecting notches
        # and concave corner boundaries.
        noise = max(tol, 0.03 * min(lx, ly))
        if (np.any(np.maximum.accumulate(q[:, 0]) - q[:, 0] > noise)
                or np.any(q[:, 1] - np.minimum.accumulate(q[:, 1]) > noise)):
            continue
        # Convex outer corner: every intermediate point lies between the
        # bounding-box corner and the chord joining the two endpoints.
        a, b = q[0], q[-1]
        chord = b - a
        cl = float(np.linalg.norm(chord))
        if cl <= tol:
            continue
        normal = np.array([chord[1], -chord[0]]) / cl
        if float(np.dot(-a, normal)) < 0:
            normal = -normal
        dev = (q - a) @ normal
        if np.any(dev < -noise) or float(dev.max()) <= max(tol, 0.01 * min(lx, ly)):
            continue
        # Compare the chain with its convex hull to reject local concavities.
        from scipy.spatial import ConvexHull, QhullError
        hull_input = np.vstack([q, [lx, ly]])
        try:
            hull = ConvexHull(hull_input)
        except QhullError:
            continue
        # The hull's outer chain runs from q[0] to q[-1] without passing
        # through the inner point (lx, ly).
        hv = hull.vertices.tolist()
        inner_idx = len(q)
        if inner_idx not in hv:
            continue
        pos = hv.index(inner_idx)
        ring = hv[pos + 1:] + hv[:pos]
        outer = hull_input[ring]
        if len(outer) < 2:
            continue
        A = outer[:-1]
        E = outer[1:] - A
        ee = np.sum(E * E, axis=1)
        W = q[:, None, :] - A[None, :, :]
        w = np.divide(np.sum(W * E[None, :, :], axis=2), ee[None, :],
                      out=np.zeros(W.shape[:2]), where=ee[None, :] > 1e-20)
        w = np.clip(w, 0.0, 1.0)
        dist = np.linalg.norm(W - w[:, :, None] * E[None, :, :], axis=2).min(axis=1)
        if float(dist.max()) > noise:
            continue

        # Recover the tangent extent of a circular arc when tessellation
        # ends the arc slightly before its exact tangent point.
        fit = _fit_corner_circle(q)
        if fit is not None:
            c, r, resid = fit
            fit_tol = max(tol, 0.005 * r)
            if (resid <= fit_tol
                    and abs(float(c[0] - r - q[0, 0])) <= fit_tol
                    and abs(float(c[1] - r - q[-1, 1])) <= fit_tol
                    and abs(float(c[0] - lx)) <= max(fit_tol, 0.03 * r)
                    and abs(float(c[1] - ly)) <= max(fit_tol, 0.03 * r)):
                lx = max(lx, float(c[0]))
                ly = max(ly, float(c[1]))
        out[(su, sv)] = {"extent": np.array([lx, ly], float), "chain": q}
    return out


def _corner_mesh_section(T, z):
    """Intersection segments of local triangles with the plane z=constant."""
    d = T[:, :, 2] - z
    mask = (d.min(axis=1) < 0) & (d.max(axis=1) >= 0)
    A = T[mask]
    d = d[mask]
    if len(A) == 0:
        return np.empty((0, 2, 2), float)
    P = np.zeros((len(A), 3, 2), float)
    C = np.zeros((len(A), 3), bool)
    for e, (a, b) in enumerate(((0, 1), (1, 2), (2, 0))):
        c = (d[:, a] < 0) != (d[:, b] < 0)
        C[:, e] = c
        if np.any(c):
            w = d[c, a] / (d[c, a] - d[c, b])
            P[c, e] = A[c, a, :2] + w[:, None] * (A[c, b, :2] - A[c, a, :2])
    ok = C.sum(axis=1) == 2
    return P[ok][C[ok]].reshape(-1, 2, 2)


def _corner_ray_profile(seg, L, angles):
    """Cast rays from the inner corner (Lx, Ly) toward the outer boundary."""
    if len(seg) == 0:
        raise ValueError("empty corner cross-section")
    O = np.asarray(L, float)
    D = -np.c_[L[0] * np.cos(angles), L[1] * np.sin(angles)]
    A = seg[:, 0]
    E = seg[:, 1] - seg[:, 0]
    Q = A - O
    den = -D[:, None, 0] * E[None, :, 1] + D[:, None, 1] * E[None, :, 0]
    numt = -Q[None, :, 0] * E[None, :, 1] + Q[None, :, 1] * E[None, :, 0]
    numw = D[:, None, 0] * Q[None, :, 1] - D[:, None, 1] * Q[None, :, 0]
    ok = np.abs(den) > 1e-12
    t = np.divide(numt, den, out=np.full_like(den, np.inf), where=ok)
    w = np.divide(numw, den, out=np.full_like(den, np.inf), where=ok)
    good = ok & (t >= -1e-8) & (w >= -1e-7) & (w <= 1 + 1e-7)
    best = np.where(good, t, np.inf).min(axis=1)
    if not np.all(np.isfinite(best)):
        raise ValueError("corner cross-section is not star-shaped")
    pts = O + best[:, None] * D
    pts[0, 1] = L[1]
    pts[-1, 0] = L[0]
    return pts


def _corner_segments_overlap_rect(poly, L, tol):
    """Whether a closed 2D polygon overlaps the local rectangle [0,L]."""
    poly = np.asarray(poly, float)
    if len(poly) == 0:
        return False
    inside = ((poly[:, 0] > tol) & (poly[:, 0] < L[0] - tol)
              & (poly[:, 1] > tol) & (poly[:, 1] < L[1] - tol))
    if np.any(inside):
        return True
    rect = np.array([[0, 0], [L[0], 0], [L[0], L[1]], [0, L[1]]], float)
    if any(_point_in_poly_2d(p, poly) for p in rect):
        return True

    def cross(a, b):
        return a[..., 0] * b[..., 1] - a[..., 1] * b[..., 0]

    A = poly
    B = np.roll(poly, -1, axis=0)
    for i in range(4):
        C = rect[i]
        D = rect[(i + 1) % 4]
        d1 = cross(B - A, C - A)
        d2 = cross(B - A, D - A)
        d3 = cross(D - C, A - C)
        d4 = cross(D - C, B - C)
        if np.any((d1 * d2 < 0) & (d3 * d4 < 0)):
            return True
    return False


def _corner_replacement_error(s, check_manifold, diag, step=False,
                              volume=None):
    """Validate a corner replacement in memory, optionally after STEP export.

    When volume is supplied, the caller has already checked that s is a
    valid single solid and computed that volume.
    """
    import tempfile
    import cadquery as cq
    from OCP.BRepMesh import BRepMesh_IncrementalMesh
    from OCP.BRep import BRep_Tool
    from OCP.TopLoc import TopLoc_Location

    def topology_error(shape, known_volume=None):
        if shape is None:
            return "empty replacement solid"
        if known_volume is None:
            solids = shape.Solids()
            if len(solids) != 1:
                return "replacement is not a single solid"
            if not shape.isValid():
                return "invalid replacement solid"
        if check_manifold(shape) != 0:
            return "non-manifold replacement solid"
        v = float(shape.Volume()) if known_volume is None else known_volume
        if not np.isfinite(v) or v <= 0:
            return "replacement solid has no volume"
        return None

    def tessellation_error(shape):
        # Mesh a copy so validation leaves the accepted solid unchanged.
        copied = shape.copy()
        BRepMesh_IncrementalMesh(copied.wrapped, max(diag * 2e-4, 1e-7),
                                 False, 0.2, False)
        for face in copied.Faces():
            tri = BRep_Tool.Triangulation_s(face.wrapped, TopLoc_Location())
            if tri is None or tri.NbTriangles() == 0:
                return "replacement solid could not be tessellated"
        return None

    try:
        err = topology_error(s, volume)
        if err:
            return err
        err = tessellation_error(s)
        if err:
            return err
        if not step:
            return None
        with tempfile.TemporaryDirectory(prefix="rounded_corner_") as tmp:
            path = os.path.join(tmp, "corner.step")
            cq.exporters.export(s.Solids()[0], path)
            exported = cq.importers.importStep(path).solids().vals()
        if len(exported) != 1:
            return "exported replacement is not a single solid"
        err = topology_error(exported[0]) or tessellation_error(exported[0])
        if err:
            return "STEP export: " + err
    except Exception as exc:
        return f"replacement validation failed: {exc}"
    return None


def _corner_tool_deviation(keep, locator, local, extent, diag, tol):
    """Maximum distance from the exposed corner tool surface to the source."""
    from OCP.BRepMesh import BRepMesh_IncrementalMesh
    from OCP.BRep import BRep_Tool
    from OCP.TopLoc import TopLoc_Location

    copied = keep.copy()
    BRepMesh_IncrementalMesh(copied.wrapped, max(diag * 2e-4, 1e-7),
                             False, 0.2, False)
    samples = []
    margin = max(tol, 1e-4)
    for face in copied.Faces():
        loc = TopLoc_Location()
        tri = BRep_Tool.Triangulation_s(face.wrapped, loc)
        if tri is None or tri.NbTriangles() == 0:
            return float("inf")
        tr = loc.Transformation()
        n = tri.NbNodes()
        ids = np.unique(np.linspace(1, n, min(n, 80), dtype=int))
        pts = []
        for i in ids:
            p = tri.Node(int(i)).Transformed(tr)
            pts.append((p.X(), p.Y(), p.Z()))
        if not pts:
            continue
        pts = np.asarray(pts, float)
        q = local(pts)
        # The two inner cutting planes are hidden after fusion.
        hidden = ((np.abs(q[:, 0] - extent[0]) <= margin)
                  | (np.abs(q[:, 1] - extent[1]) <= margin))
        pts = pts[~hidden]
        if len(pts):
            samples.append(pts)
    if not samples:
        return 0.0
    import fidelity
    return float(np.max(fidelity._distances(np.concatenate(samples), locator)))


def _analytic_corner_distance(P, Rv, bottom, top, H):
    """Distance from local points to a cylinder/torus/sphere corner surface."""
    P = np.asarray(P, float).reshape(-1, 3)
    # Outside the quarter-corner, measure against the adjacent side walls.
    dx = np.maximum(Rv - P[:, 0], 0.0)
    dy = np.maximum(Rv - P[:, 1], 0.0)
    rho = np.hypot(dx, dy)
    z = P[:, 2]
    z0, z1 = bottom, H - top
    dz = z - np.clip(z, z0, z1)
    dist = np.hypot(rho - Rv, dz)
    if bottom > 0:
        cr, cz = Rv - bottom, bottom
        a, b = rho - cr, cz - z
        arc = np.abs(np.hypot(a, b) - bottom)
        ends = np.minimum(np.hypot(rho - cr, z),
                          np.hypot(rho - Rv, z - bottom))
        arc = np.where((a >= 0) & (b >= 0), arc, ends)
        dist = np.minimum(dist, arc)
    if top > 0:
        cr, cz = Rv - top, H - top
        a, b = rho - cr, z - cz
        arc = np.abs(np.hypot(a, b) - top)
        ends = np.minimum(np.hypot(rho - cr, z - H),
                          np.hypot(rho - Rv, z - (H - top)))
        arc = np.where((a >= 0) & (b >= 0), arc, ends)
        dist = np.minimum(dist, arc)
    return dist


def _fit_analytic_corner(zs, profiles, L, H, tol, side_fillets,
                         vertical_radius=None, region=None):
    """Fit a vertical quarter-cylinder ending in toroidal or spherical blends.

    side_fillets maps (side, end) to a detected fillet radius, where side is
    the local horizontal coordinate and end is 0 (bottom) or 1 (top).
    """
    P = np.asarray(profiles, float)
    fit_tol = max(0.01, 3.0 * tol, 0.004 * float(np.min(L)))
    ends = []
    for end in (0, 1):
        idx = 0 if end == 0 else -1
        vals = []
        for side in (0, 1):
            measured = float(P[idx, 0, 0] if side == 0 else P[idx, -1, 1])
            detected = side_fillets.get((side, end))
            if detected is not None:
                vals.append(float(detected))
            else:
                vals.append(0.0 if measured <= fit_tol else measured)
        if abs(vals[0] - vals[1]) > fit_tol:
            return None
        ends.append(float(np.mean(vals)))
    bottom, top = ends
    if bottom <= tol and top <= tol:
        return None
    if bottom + top > H + tol:
        return None

    # The middle of the cylindrical span determines the vertical radius.
    mid = 0.5 * (bottom + H - top)
    idx = int(np.argmin(np.abs(np.asarray(zs) - mid)))
    if vertical_radius is not None:
        Rv = float(vertical_radius)
    else:
        p = P[idx]
        curved = p[(p[:, 0] > fit_tol) & (p[:, 1] > fit_tol)]
        if len(curved) < 3:
            return None
        x, y = curved[:, 0], curved[:, 1]
        Rv = float(np.median(x + y + np.sqrt(2.0 * x * y)))
    if Rv <= tol:
        return None

    # Equal radii produce a sphere; avoid a numerically degenerate torus.
    if abs(Rv - bottom) <= max(tol, 1e-4 * Rv):
        bottom = Rv
    if abs(Rv - top) <= max(tol, 1e-4 * Rv):
        top = Rv
    if bottom > Rv + tol or top > Rv + tol:
        return None
    if np.any(np.abs(np.asarray(L, float) - Rv) > max(fit_tol, 0.03 * Rv)):
        return None

    samples = np.concatenate([
        np.c_[p, np.full(len(p), z)] for z, p in zip(zs, P)
    ], axis=0)
    dev = _analytic_corner_distance(samples, Rv, bottom, top, H)
    if not np.all(np.isfinite(dev)) or float(dev.max()) > fit_tol:
        return None

    # Check source vertices and centroids between the sampled sections.
    if region is not None and len(region):
        pts = np.concatenate([region.reshape(-1, 3), region.mean(axis=1)])
        inside = ((pts[:, 0] >= -tol) & (pts[:, 1] >= -tol)
                  & (pts[:, 0] <= Rv + tol) & (pts[:, 1] <= Rv + tol)
                  & (pts[:, 2] > tol) & (pts[:, 2] < H - tol))
        pts = pts[inside]
        if len(pts):
            dev2 = _analytic_corner_distance(pts, Rv, bottom, top, H)
            if float(dev2.max()) > fit_tol:
                return None

    # Compare integrated cross-sectional areas with the analytic model.
    z = np.asarray(zs, float)
    inset = np.zeros_like(z)
    if bottom > 0:
        m = z < bottom
        inset[m] = bottom - np.sqrt(np.maximum(0.0, bottom**2 - (bottom-z[m])**2))
    if top > 0:
        m = z > H-top
        inset[m] = top - np.sqrt(np.maximum(0.0, top**2 - (z[m]-(H-top))**2))
    area = np.array([_poly_area_2d(np.vstack([p, L])) for p in P])
    analytic_area = np.pi * np.maximum(Rv - inset, 0.0)**2 / 4.0
    # Account for a small difference between the sampled and analytic regions.
    region_diff = abs(float(L[0] * L[1]) - Rv * Rv)
    source_corner = float(np.trapezoid(area, z)) if hasattr(np, "trapezoid") else float(np.trapz(area, z))
    model_corner = float(np.trapezoid(analytic_area, z)) if hasattr(np, "trapezoid") else float(np.trapz(analytic_area, z))
    if abs(source_corner - model_corner) > max(
            0.01 * abs(source_corner), fit_tol * Rv * H * 2.0,
            region_diff * H):
        return None
    return {"radius": Rv, "bottom": float(bottom), "top": float(top),
            "deviation": float(dev.max())}


def _build_analytic_corner(model, H, world):
    """Revolve an exact radial profile through the corner quadrant."""
    import cadquery as cq

    Rv = model["radius"]
    bottom, top = model["bottom"], model["top"]

    def p(radius, z):
        return world(Rv - radius, Rv, z)

    edges = []

    def line(a, b):
        if (a - b).Length > 1e-8:
            edges.append(cq.Edge.makeLine(a, b))

    def arc(a, b, c):
        edges.append(cq.Edge.makeThreePointArc(a, b, c))

    q = float(np.sqrt(0.5))
    line(p(0.0, 0.0), p(Rv - bottom, 0.0))
    if bottom > 0:
        arc(p(Rv - bottom, 0.0),
            p(Rv - bottom + bottom * q, bottom - bottom * q),
            p(Rv, bottom))
    line(p(Rv, bottom), p(Rv, H - top))
    if top > 0:
        arc(p(Rv, H - top),
            p(Rv - top + top * q, H - top + top * q),
            p(Rv - top, H))
    line(p(Rv - top, H), p(0.0, H))
    line(p(0.0, H), p(0.0, 0.0))
    wire = cq.Wire.assembleEdges(edges)
    o = world(0, 0, 0)
    basis = np.array([(world(*e) - o).toTuple()
                      for e in ((1, 0, 0), (0, 1, 0), (0, 0, 1))])
    angle = 90.0 if np.linalg.det(basis) > 0 else -90.0
    return cq.Solid.revolve(wire, [], angle, world(Rv, Rv, 0),
                            world(Rv, Rv, H))


def _apply_rounded_outer_corners(base, faces, comp_fids, bbox, classes,
                                 triples, spheres, cones=None,
                                 _strict_step=False):
    """Replace uncovered rounded outer corners with mesh-derived lofts.

    Each corner is applied independently; any failure retains the solid
    from before that corner. -> (solid, number of recovered corners).
    """
    import cadquery as cq
    from reconstruct import check_manifold

    if bbox is None or comp_fids is None or len(comp_fids) == 0:
        return base, 0
    ids = np.asarray(comp_fids, dtype=np.int64)
    if isinstance(faces, stl_io.BinaryMesh):
        T = np.asarray(faces.face_vertices(ids), float)
        N = np.asarray(faces.N[ids], float)
    else:
        P_list, N_list = [], []
        for fid in ids:
            f = faces[int(fid)]
            verts = stl_io._face_verts(f)
            if len(verts) != 3:
                return base, 0
            try:
                N_list.append(stl_io._face_normal_xyz(f))
            except Exception:
                return base, 0
            P_list.append(verts)
        T = np.asarray(P_list, float)
        N = np.asarray(N_list, float)
    if T.ndim != 3 or T.shape[1:] != (3, 3) or len(T) == 0:
        return base, 0

    lo = np.asarray(bbox[:3], float)
    hi = np.asarray(bbox[3:], float)
    dims = hi - lo
    if np.any(dims <= 1e-6):
        return base, 0
    scale = float(dims.max())
    tol = max(1e-3, 1e-5 * scale)
    fillets = classes.get("fillet", [])

    def patch_vertices(pt):
        fids = [int(i) for i in pt.get("face_ids", []) if 0 <= int(i) < len(faces)]
        if not fids:
            return np.empty((0, 3), float)
        if isinstance(faces, stl_io.BinaryMesh):
            return np.asarray(faces.face_vertices(np.asarray(fids, dtype=np.int64)),
                              float).reshape(-1, 3)
        return np.asarray([v for i in fids for v in stl_io._face_verts(faces[i])],
                          float).reshape(-1, 3)

    covered = []
    for sph in spheres or []:
        signs = sphere_corner_signs(sph, bbox)
        if signs is not None:
            covered.append(tuple(int(s > 0) for s in signs))
    for _, trio in triples:
        covered.append(tuple(int(s > 0) for s in octant_signs(trio)))

    source_vol = abs(float(np.einsum(
        "ij,ij->i", T[:, 0] - lo,
        np.cross(T[:, 1] - lo, T[:, 2] - lo)).sum()) / 6.0)

    caps_by_axis = {}
    for k in range(3):
        axes = [j for j in range(3) if j != k]
        caps = []
        area = 0.0
        for side in (0, 1):
            val = lo[k] if side == 0 else hi[k]
            outward = -1.0 if side == 0 else 1.0
            mask = ((N[:, k] * outward > 0.999)
                    & np.all(np.abs(T[:, :, k] - val) <= tol, axis=1))
            loops = _corner_cap_loops(T[mask][:, :, axes])
            if loops:
                caps.append(loops)
                area += _poly_area_2d(loops[0])
        if caps:
            caps_by_axis[k] = (caps, area)

    count = 0
    replaced = []  # world-space bounding boxes of recovered corner regions
    # Avoid repeated optimal bounding-box calculations on freeform surfaces.
    validation_diag = float(np.linalg.norm(dims))
    original_base = base
    cached_volume = None
    source_locator = None
    preferred_tolerances = {}
    needs_step_check = False

    for k in sorted(caps_by_axis, key=lambda ax: -caps_by_axis[ax][1]):
        caps, _ = caps_by_axis[k]
        u, v = [j for j in range(3) if j != k]
        axes = [u, v]
        detected = defaultdict(list)
        for loops in caps:
            outer = loops[0]
            # A plate cap spans most of both in-plane dimensions.
            if np.any(np.ptp(outer, axis=0) < 0.5 * dims[axes]):
                continue
            found = _rounded_loop_corners(outer, lo[axes], hi[axes], tol)
            for key, info in found.items():
                detected[key].append(info)

        for (su, sv), infos in sorted(detected.items()):
            if any(c[u] == su and c[v] == sv for c in covered):
                continue
            origin = np.zeros(3)
            direction = np.ones(3)
            for ax, side in ((u, su), (v, sv)):
                origin[ax] = lo[ax] if side == 0 else hi[ax]
                direction[ax] = 1.0 if side == 0 else -1.0
            origin[k] = lo[k]

            def local(P):
                P = np.asarray(P, float)
                return ((P - origin) * direction)[..., [u, v, k]]

            def world(x, y, z):
                p = origin.copy()
                p[u] += direction[u] * float(x)
                p[v] += direction[v] * float(y)
                p[k] += float(z)
                return cq.Vector(*[float(t) for t in p])

            L = np.max([info["extent"] for info in infos], axis=0)
            H = float(dims[k])

            # Existing vertical fillets already define this corner.
            vertical_covered = False
            vertical_radius = None
            for pt in fillets:
                a = unit(pt["axis"])
                if abs(float(a[k])) < 0.99:
                    continue
                c = local(np.asarray(pt["point"], float))
                r = float(pt["radius"])
                mt = max(0.05, 0.02 * r, tol)
                if abs(c[0] - r) <= mt and abs(c[1] - r) <= mt:
                    vertical_covered = True
                    vertical_radius = r
                    break
            # A detected vertical round may still need a toroidal or
            # spherical transition to the top or bottom edge fillets.
            # Only the analytic path is enabled for such corners.
            if vertical_covered:
                horizontal = False
                for pt in fillets:
                    a = unit(pt["axis"])
                    j = int(np.argmax(np.abs(a)))
                    if j in axes and abs(float(a[j])) >= 0.99:
                        horizontal = True
                        break
                if not horizontal:
                    # Top/bottom blends can also be inferred from the mesh,
                    # but only when the two caps differ in extent.
                    extents = [np.asarray(info["extent"], float) for info in infos]
                    chains = [np.asarray(info["chain"], float) for info in infos]
                    starts = [float(min(ch[0, 0], ch[-1, 1])) for ch in chains]
                    if not any(v > max(tol, 0.01) for v in starts):
                        continue

            try:
                # Align the replacement boundary with the ends of adjacent
                # edge fillets when those ends agree with the cap geometry.
                levels = []
                side_fillets = {}
                for pt in fillets:
                    a = unit(pt["axis"])
                    j = int(np.argmax(np.abs(a)))
                    if j not in axes or abs(float(a[j])) < 0.99:
                        continue
                    c = local(np.asarray(pt["point"], float))
                    r = float(pt["radius"])
                    oi = 1 if j == u else 0
                    ji = 0 if j == u else 1
                    # The fillet must lie on the side wall adjacent to this corner.
                    if abs(c[oi] - r) > max(0.05, 0.02 * r, tol):
                        continue
                    levels.append(float(c[2]))
                    end_tol = max(0.05, 0.02 * r, tol)
                    at_bottom = abs(float(c[2]) - r) <= end_tol
                    at_top = abs(float(c[2]) - (H - r)) <= end_tol
                    # When the fillet radius is half the plate thickness,
                    # its axis is equally compatible with either end.
                    # Use the angular sector to distinguish them.
                    if at_bottom and at_top and "angle_start_deg" in pt:
                        e1, e2 = perp_basis(a)
                        mid_angle = np.radians(
                            float(pt["angle_start_deg"])
                            + 0.5 * float(pt.get("angle_span_deg", 90.0)))
                        outward = np.cos(mid_angle) * e1 + np.sin(mid_angle) * e2
                        at_bottom = bool(outward[k] < 0)
                        at_top = bool(outward[k] > 0)
                    if at_bottom:
                        side_fillets[(oi, 0)] = r
                    elif at_top:
                        side_fillets[(oi, 1)] = r
                    ends = [np.asarray(pt["point"], float) + a * float(t)
                            for t in pt["axial_span"]]
                    end_local = [float(local(e)[ji]) for e in ends]
                    near = min(end_local, key=lambda e: abs(e - L[ji]))
                    if near > L[ji] and near - L[ji] <= max(0.05, 0.03 * L[ji]):
                        L[ji] = near
                L = np.asarray(L, float)
                # Recover the exact tangency of cap arcs whose tessellation
                # stops slightly before the adjacent inset side.
                if side_fillets:
                    tangent_extents = []
                    for info in infos:
                        chain = np.asarray(info["chain"], float)
                        ext = np.asarray(info["extent"], float)
                        measured = np.array([chain[0, 0], chain[-1, 1]], float)
                        for end in (0, 1):
                            ins = np.array([side_fillets.get((side, end), 0.0)
                                            for side in (0, 1)], float)
                            ft = max(tol, 0.005 * float(np.max(ext)))
                            if np.any(np.abs(measured - ins) > max(ft, 0.03)):
                                continue
                            q = chain - ins
                            q = q[np.all(q > ft, axis=1)]
                            if len(q) < 3:
                                continue
                            # Robust radius of a circle tangent to
                            # both adjacent (possibly inset) side planes.
                            radius = float(np.median(
                                q[:, 0] + q[:, 1]
                                + np.sqrt(2.0 * q[:, 0] * q[:, 1])))
                            if radius <= tol:
                                continue
                            center = ins + radius
                            resid = np.abs(np.linalg.norm(q + ins - center, axis=1) - radius)
                            if float(np.median(resid)) > ft:
                                continue
                            if np.mean(resid <= 3.0 * ft) < 0.8:
                                continue
                            if np.all(np.abs(center - ext) <= max(ft, 0.03 * radius)):
                                tangent_extents.append(center)
                    if tangent_extents:
                        tangent = np.max(tangent_extents, axis=0)
                        for side in (0, 1):
                            # Extend only to a nearby tangency; do not shrink
                            # the region and leave part of the corner behind.
                            if 0.0 < float(tangent[side] - L[side]) <= max(
                                    tol, 0.03 * float(L[side])):
                                L[side] = float(tangent[side])
                L = np.asarray(L, float)
                if np.any(L <= tol) or np.any(L > 0.5 * dims[axes] + tol):
                    continue

                LT = local(T)
                # Do not overwrite holes, recesses or another recovered corner.
                blocked = False
                for loops in caps:
                    for inner in loops[1:]:
                        q = inner.copy()
                        q[:, 0] = (q[:, 0] - origin[u]) * direction[u]
                        q[:, 1] = (q[:, 1] - origin[v]) * direction[v]
                        if _corner_segments_overlap_rect(q, L, tol):
                            blocked = True
                feature_sets = list(classes.get("hole", [])) + list(cones or [])
                for rec in feature_sets:
                    fv = patch_vertices(rec)
                    if len(fv):
                        q = local(fv)
                        if (np.all(q[:, :2].max(axis=0) > tol)
                                and np.all(q[:, :2].min(axis=0) < L - tol)):
                            blocked = True
                if blocked:
                    continue

                corners_w = [world(x, y, z).toTuple()
                             for x in (0, L[0]) for y in (0, L[1])
                             for z in (0, H)]
                rlo = np.min(corners_w, axis=0)
                rhi = np.max(corners_w, axis=0)
                if any(np.all(np.minimum(rhi, b) - np.maximum(rlo, a) > tol)
                       for a, b in replaced):
                    continue

                # Keep triangles that can intersect the corner region.
                margin = max(tol, 1e-3)
                region = LT[(LT[:, :, 0].min(axis=1) <= L[0] + margin)
                            & (LT[:, :, 1].min(axis=1) <= L[1] + margin)]
                angles = np.linspace(0.0, np.pi / 2.0, 25)

                def profile(z):
                    delta = min(1e-5, H * 1e-6)
                    zz = min(max(float(z), delta), H - delta)
                    pts = _corner_ray_profile(
                        _corner_mesh_section(region, zz), L, angles)
                    if (np.any(pts < -max(tol, 0.01))
                            or np.any(pts > L + max(tol, 0.01))):
                        raise ValueError("corner cross-section leaves replacement region")
                    pts = np.minimum(np.maximum(pts, 0.0), L)
                    pts[0, 1] = L[1]
                    pts[-1, 0] = L[0]
                    # Put both seam endpoints exactly on the adjacent
                    # planar wall or cylindrical edge fillet.
                    for side, idx in ((0, 0), (1, -1)):
                        if not any((side, end) in side_fillets for end in (0, 1)):
                            continue
                        expected = 0.0
                        rb = side_fillets.get((side, 0), 0.0)
                        rt = side_fillets.get((side, 1), 0.0)
                        if rb > 0 and z < rb:
                            expected = rb - float(np.sqrt(max(0.0, rb * rb - (rb - z) ** 2)))
                        elif rt > 0 and z > H - rt:
                            dz = z - (H - rt)
                            expected = rt - float(np.sqrt(max(0.0, rt * rt - dz * dz)))
                        snap = max(tol, 0.01, 0.002 * float(L[side]))
                        if abs(float(pts[idx, side]) - expected) <= snap:
                            pts[idx, side] = expected
                            # Avoid tiny reversals between the snapped
                            # endpoint and its immediate neighbours.
                            order = range(1, len(pts) - 1) if side == 0 else range(len(pts) - 2, 0, -1)
                            for m in order:
                                if pts[m, side] >= expected:
                                    break
                                if expected - pts[m, side] > snap:
                                    break
                                pts[m, side] = expected
                    dp = np.diff(pts, axis=0)
                    if np.any(dp[:, 0] < -max(tol, 0.01)) or np.any(
                            dp[:, 1] > max(tol, 0.01)):
                        raise ValueError("corner cross-section is not monotone")
                    return pts

                zs = list(H * (1.0 - np.cos(np.linspace(0.0, np.pi, 21))) / 2.0)
                for lev in levels:
                    if tol < lev < H - tol and min(abs(lev - z) for z in zs) > H * 0.01:
                        zs.append(float(lev))
                zs = np.asarray(sorted(zs), float)
                profiles = [profile(z) for z in zs]

                # Reject internal features crossed by the replacement region:
                # section segments lying strictly inside the retained profile
                # indicate holes or recesses not visible on the caps.
                for z, pts in zip(zs[::4], profiles[::4]):
                    delta = min(1e-5, H * 1e-6)
                    seg = _corner_mesh_section(
                        region, min(max(float(z), delta), H - delta))
                    if not len(seg):
                        continue
                    mids = seg.mean(axis=1)
                    inside = ((mids[:, 0] > tol) & (mids[:, 0] < L[0] - tol)
                              & (mids[:, 1] > tol) & (mids[:, 1] < L[1] - tol))
                    if not np.any(inside):
                        continue
                    poly = np.vstack([pts, L])
                    for m in mids[inside]:
                        if not _point_in_poly_2d(m, poly):
                            continue
                        # Distance to the sampled outer profile.
                        A = pts[:-1]
                        E = pts[1:] - A
                        ee = np.sum(E * E, axis=1)
                        w = np.divide(np.sum((m - A) * E, axis=1), ee,
                                      out=np.zeros(len(A)), where=ee > 1e-20)
                        w = np.clip(w, 0.0, 1.0)
                        dist = np.linalg.norm(A + w[:, None] * E - m, axis=1).min()
                        if dist > max(0.1, 0.02 * float(L.min())):
                            raise ValueError("internal feature intersects rounded corner")

                def make_wire(pts, z, circular=False):
                    keep = [pts[0]]
                    for p in pts[1:]:
                        if np.linalg.norm(p - keep[-1]) > 1e-6:
                            keep.append(p)
                    if len(keep) < 3:
                        raise ValueError("degenerate corner cross-section")
                    vecs = [world(p[0], p[1], z) for p in keep]
                    curve = None
                    if circular:
                        fit = _fit_corner_circle(np.asarray(keep))
                        if fit is not None and fit[2] <= max(tol, 0.002 * fit[1]):
                            curve = cq.Edge.makeThreePointArc(
                                vecs[0], vecs[len(vecs) // 2], vecs[-1])
                    if curve is None:
                        curve = cq.Edge.makeSpline(vecs)
                    inner = world(L[0], L[1], z)
                    return cq.Wire.assembleEdges([
                        curve,
                        cq.Edge.makeLine(vecs[-1], inner),
                        cq.Edge.makeLine(inner, vecs[0]),
                    ])

                constant = all(float(np.max(np.abs(p - profiles[0]))) <= tol
                               for p in profiles[1:])
                analytic = None
                if not constant:
                    try:
                        analytic = _fit_analytic_corner(
                            zs, profiles, L, H, tol, side_fillets,
                            vertical_radius=vertical_radius, region=region)
                    except (ValueError, np.linalg.LinAlgError):
                        analytic = None
                if vertical_covered and analytic is None:
                    continue

                candidates = []
                if analytic is not None:
                    candidates.append(("analytic", lambda model=analytic:
                                       _build_analytic_corner(model, H, world)))
                if constant:
                    wire = make_wire(profiles[len(profiles) // 2], 0.0, circular=True)
                    vec = [0.0, 0.0, 0.0]
                    vec[k] = H
                    candidates.append(("extrude", lambda wire=wire, vec=vec:
                                       cq.Solid.extrudeLinear(wire, [], cq.Vector(*vec))))
                elif not vertical_covered:
                    def build_loft(ruled=False):
                        wires = [make_wire(p, z) for p, z in zip(profiles, zs)]
                        return cq.Solid.makeLoft(wires, ruled=ruled)
                    candidates.append(("smooth", lambda: build_loft(False)))
                    candidates.append(("ruled", lambda: build_loft(True)))

                eps = max(1.0, 0.01 * scale)
                bc = [world(x, y, z).toTuple()
                      for x in (-eps, L[0]) for y in (-eps, L[1])
                      for z in (-eps, H + eps)]
                blo = np.min(bc, axis=0)
                bhi = np.max(bc, axis=0)
                box = cq.Solid.makeBox(*[float(t) for t in (bhi - blo)],
                                       cq.Vector(*[float(t) for t in blo]))
                before = base
                before_vol = (float(before.Volume()) if cached_volume is None
                              else cached_volume)
                accepted = None
                last_error = "invalid replacement solid"
                # Fuzzy booleans can leave narrow seam slivers that fail
                # tessellation after STEP export. Prefer OCCT's default
                # tolerance and retry with fuzzy tolerances only if needed.
                default_tolerances = list(dict.fromkeys([None, FUZZ_TOL, 1e-4, 1e-3]))
                for kind, build in candidates:
                    # Similar corners on the same component often need the
                    # same boolean tolerance. Try the last successful one
                    # first, retaining every other tolerance as a fallback.
                    tolerances = default_tolerances
                    if kind in preferred_tolerances:
                        tolerances = list(dict.fromkeys(
                            [preferred_tolerances[kind]] + default_tolerances))
                    cut_box = box
                    if kind == "analytic":
                        Rv = float(analytic["radius"])
                        if np.any(np.abs(L - Rv) > 1e-9):
                            ac = [world(x, y, z).toTuple()
                                  for x in (-eps, Rv) for y in (-eps, Rv)
                                  for z in (-eps, H + eps)]
                            alo = np.min(ac, axis=0)
                            ahi = np.max(ac, axis=0)
                            cut_box = cq.Solid.makeBox(
                                *[float(t) for t in (ahi - alo)],
                                cq.Vector(*[float(t) for t in alo]))
                    try:
                        keep = build()
                        if not keep.isValid() or len(keep.Solids()) != 1:
                            last_error = "invalid corner loft"
                            continue
                        if source_locator is None:
                            import fidelity
                            vmesh, fmesh = fidelity._mesh(T)
                            source_locator = {"v": vmesh, "f": fmesh}
                        extent = (np.array([float(analytic["radius"])] * 2)
                                  if kind == "analytic" else L)
                        deviation = _corner_tool_deviation(
                            keep, source_locator, local, extent,
                            validation_diag, tol)
                        limit = max(0.02, 0.005 * validation_diag)
                        if not np.isfinite(deviation) or deviation > limit:
                            last_error = (
                                f"corner surface deviates {deviation:.4f} mm "
                                f"from source (limit {limit:.4f} mm)")
                            continue
                    except Exception as exc:
                        last_error = str(exc)
                        continue
                    for boolean_tol in tolerances:
                        try:
                            # Work on copies so a failed boolean cannot alter
                            # the previously accepted solid used as fallback.
                            cut = before.copy().cut(cut_box.copy(), tol=boolean_tol)
                            fused = cut.fuse(keep.copy(), tol=boolean_tol)
                            options = []
                            try:
                                options.append(fused.copy().clean())
                            except Exception:
                                pass
                            options.append(fused)
                            for res in options:
                                if (res is None or len(res.Solids()) != 1
                                        or not res.isValid()):
                                    last_error = "invalid replacement solid"
                                    continue
                                vol = float(res.Volume())
                                if vol >= before_vol - 1e-6:
                                    last_error = "replacement did not remove material"
                                    continue
                                if source_vol > 0:
                                    old_err = abs(before_vol - source_vol)
                                    new_err = abs(vol - source_vol)
                                    if new_err > old_err + max(1e-3, 1e-5 * source_vol):
                                        last_error = "replacement increased source volume error"
                                        continue
                                err = _corner_replacement_error(
                                    res, check_manifold, validation_diag,
                                    step=_strict_step, volume=vol)
                                if err:
                                    last_error = err
                                    continue
                                accepted = res.Solids()[0]
                                cached_volume = vol
                                preferred_tolerances[kind] = boolean_tol
                                if (kind == "ruled" or boolean_tol is not None
                                        or any(f.Area() < 0.1 for f in accepted.Faces())):
                                    needs_step_check = True
                                break
                            if accepted is not None:
                                break
                        except Exception as exc:
                            last_error = str(exc)
                    if accepted is not None:
                        break
                if accepted is None:
                    raise ValueError(last_error)
                base = accepted
                count += 1
                if kind == "analytic":
                    Rv = float(analytic["radius"])
                    ac = [world(x, y, z).toTuple()
                          for x in (0, Rv) for y in (0, Rv)
                          for z in (0, H)]
                    rlo = np.min(ac, axis=0)
                    rhi = np.max(ac, axis=0)
                replaced.append((rlo, rhi))
                print(f"  rounded outer corner recovered (axis {k}, "
                      f"corner {su}{sv}): {kind}")
            except Exception as exc:
                if vertical_covered:
                    continue
                print(f"  rounded outer corner skipped (axis {k}, "
                      f"corner {su}{sv}): {exc}")
    # Verify export once for the completed component, and only when a
    # fallback or borderline corner was used. Clean default-tolerance
    # corners need only the in-memory checks.
    if count and needs_step_check and not _strict_step:
        err = _corner_replacement_error(
            base, check_manifold, validation_diag, step=True,
            volume=cached_volume)
        if err:
            print(f"  rounded outer corners: {err}; retrying with STEP checks")
            return _apply_rounded_outer_corners(
                original_base.copy(), faces, comp_fids, bbox, classes,
                triples, spheres, cones=cones, _strict_step=True)
    return base, count


# ---------------------------------------------------------------------------
# Non-rectangular outer contours and partial-depth edge steps
# ---------------------------------------------------------------------------

def _component_triangles(faces, comp_fids):
    """Triangle coordinates and outward normals of one mesh component."""
    if comp_fids is None or len(comp_fids) == 0:
        return None
    ids = np.asarray(comp_fids, dtype=np.int64)
    if isinstance(faces, stl_io.BinaryMesh):
        T = np.asarray(faces.face_vertices(ids), float)
        N = np.asarray(faces.N[ids], float)
    else:
        P_list, N_list = [], []
        for fid in ids:
            f = faces[int(fid)]
            verts = stl_io._face_verts(f)
            if len(verts) != 3:
                return None
            P_list.append(verts)
            N_list.append(stl_io._face_normal_xyz(f))
        T = np.asarray(P_list, float)
        N = np.asarray(N_list, float)
    if T.ndim != 3 or T.shape[1:] != (3, 3) or len(T) == 0:
        return None
    return T, N


def _polygon_relation_2d(points, poly, tol):
    """Vectorized (inside or on boundary, on boundary) for 2D points."""
    points = np.asarray(points, float).reshape(-1, 2)
    poly = np.asarray(poly, float)
    inside = np.zeros(len(points), dtype=bool)
    boundary = np.zeros(len(points), dtype=bool)
    if len(points) == 0:
        return inside, boundary
    A = poly
    B = np.roll(poly, -1, axis=0)
    E = B - A
    ee = np.sum(E * E, axis=1)
    chunk = max(1, 200000 // max(1, len(poly)))
    for start in range(0, len(points), chunk):
        P = points[start:start + chunk]
        x = P[:, 0:1]
        y = P[:, 1:2]
        crosses = (A[None, :, 1] > y) != (B[None, :, 1] > y)
        dy = np.where(np.abs(E[:, 1]) > 1e-15, E[:, 1], 1.0)
        xi = A[None, :, 0] + (y - A[None, :, 1]) * E[None, :, 0] / dy
        inside[start:start + chunk] = (
            np.count_nonzero(crosses & (x < xi), axis=1) % 2 == 1)
        W = P[:, None, :] - A[None, :, :]
        t = np.divide(np.sum(W * E[None, :, :], axis=2), ee[None, :],
                      out=np.zeros((len(P), len(poly))), where=ee[None, :] > 1e-15)
        t = np.clip(t, 0.0, 1.0)
        dx = W[:, :, 0] - t * E[None, :, 0]
        dy2 = W[:, :, 1] - t * E[None, :, 1]
        boundary[start:start + chunk] = np.any(
            dx * dx + dy2 * dy2 <= tol * tol, axis=1)
    return inside | boundary, boundary


def _signed_poly_area_2d(p):
    return 0.5 * float(np.dot(p[:, 0], np.roll(p[:, 1], -1))
                       - np.dot(p[:, 1], np.roll(p[:, 0], -1)))


def _restore_contour_fillets(poly, axis, fillets, tol):
    """Replace detected vertical fillet arcs by their sharp tangent corners,
    so the normal fillet cuts retain analytic cylindrical surfaces."""
    p = np.asarray(poly, float)
    axes = [j for j in range(3) if j != axis]
    for pt in fillets or []:
        a = unit(pt["axis"])
        if abs(float(a[axis])) < 0.999:
            continue
        span = float(pt.get("angle_span_deg", 0.0))
        if abs(span - 90.0) > 0.5 or "angle_start_deg" not in pt:
            continue
        R = float(pt["radius"])
        c = np.asarray(pt["point"], float)[axes]
        e1, e2 = perp_basis(a)
        t0 = np.radians(float(pt["angle_start_deg"]))
        u1 = np.cos(t0) * e1 + np.sin(t0) * e2
        u2 = np.cos(t0 + np.pi / 2) * e1 + np.sin(t0 + np.pi / 2) * e2
        corner = c + R * (u1[axes] + u2[axes])
        ft = max(tol, 0.01 * R, 0.002)
        rel = p - c
        on = np.abs(np.linalg.norm(rel, axis=1) - R) <= ft
        on &= (rel @ u1[axes] >= -ft) & (rel @ u2[axes] >= -ft)
        n = len(p)
        if np.count_nonzero(on) < 2 or np.all(on):
            continue
        starts = [i for i in range(n) if on[i] and not on[i - 1]]
        if len(starts) != 1:
            continue
        s = starts[0]
        count = 0
        while count < n and on[(s + count) % n]:
            count += 1
        end = (s + count - 1) % n
        prev = p[(s - 1) % n]
        nxt = p[(end + 1) % n]

        def aligned(q0, q1, q2):
            d = q2 - q0
            length = float(np.linalg.norm(d))
            if length <= 1e-12:
                return False
            w = q1 - q0
            return (abs(float(d[0] * w[1] - d[1] * w[0])) <= ft * length
                    and float(np.dot(q1 - q0, q2 - q1)) >= -ft * ft)

        # Both neighbouring edges must continue through the sharp corner.
        if not (aligned(prev, p[s], corner) and aligned(corner, p[end], nxt)):
            continue
        rest = [p[(end + 1 + j) % n] for j in range(n - count)]
        p = np.asarray([corner] + rest, float)
    return _corner_merge_loop(p, tol=min(tol, 1e-3))


def _contour_is_rectangular_style(p, lo2, hi2, tol):
    """Rectangles, including inset ones, and convex rounded/chamfered
    rectangles are already handled by the bounding-box assembly path."""
    p = np.asarray(p, float)
    if len(p) < 3:
        return True
    d0 = p - np.roll(p, 1, axis=0)
    d1 = np.roll(p, -1, axis=0) - p
    cross = d0[:, 0] * d1[:, 1] - d0[:, 1] * d1[:, 0]
    orient = 1.0 if _signed_poly_area_2d(p) > 0 else -1.0
    lengths = np.linalg.norm(d0, axis=1) + np.linalg.norm(d1, axis=1)
    concave = np.any(orient * cross < -tol * np.maximum(lengths, 1e-9))
    if concave:
        return False
    plo, phi = p.min(axis=0), p.max(axis=0)
    area = float(np.prod(phi - plo))
    if area > 0 and abs(_poly_area_2d(p) - area) <= max(tol * tol, 1e-6 * area):
        return True
    # A convex outline retaining all four sides of its bounding rectangle
    # differs only at its corners (rounds or chamfers).
    q = np.roll(p, -1, axis=0)
    sides = 0
    for j in range(2):
        for val in (plo[j], phi[j]):
            edge = (np.abs(p[:, j] - val) <= tol) & (np.abs(q[:, j] - val) <= tol)
            if np.any(edge & (np.linalg.norm(q - p, axis=1) > tol)):
                sides += 1
    return sides == 4


def _extrude_contour_with_arcs(axis, low, high, poly, arc_patches, tol):
    """Extrude a closed 2D cap contour, replacing detected parallel cylindrical
    fillet patches (convex or concave, any span < 300 deg) with exact analytic
    circular arcs in the profile wire.

    Returns (solid, baked_patch_ids) or (None, set()) if no patches match or
    the resulting B-Rep solid is invalid.
    """
    import cadquery as cq

    p = np.asarray(poly, float)
    n = len(p)
    if n < 3 or not arc_patches:
        return None, set()
    axes = [j for j in range(3) if j != axis]

    arcs = {}       # start_vertex -> (edge_count, [p_start, p_mid, p_end], pt)
    covered = set() # polygon edge indices already replaced by an arc
    for pt in arc_patches:
        a = unit(pt["axis"])
        if abs(float(a[axis])) < 0.999 or "angle_start_deg" not in pt:
            continue
        span = float(pt.get("angle_span_deg", 0.0))
        if span <= 1.0 or span >= 300.0:
            continue
        R = float(pt["radius"])
        if R <= 1e-6:
            continue
        c = np.asarray(pt["point"], float)[axes]
        e1, e2 = perp_basis(a)
        e1_2 = e1[axes]
        e2_2 = e2[axes]
        t0 = np.radians(float(pt["angle_start_deg"]))
        rad_span = np.radians(span)
        ft = max(tol, 0.01 * R, 0.005)
        ang_tol = max(np.radians(1.5), ft / R)

        rel = p - c
        dists = np.linalg.norm(rel, axis=1)
        on = np.abs(dists - R) <= ft
        if np.count_nonzero(on) < 2 or np.all(on):
            continue
        ang = np.arctan2(rel @ e2_2, rel @ e1_2)
        delta = (ang - t0) % (2.0 * np.pi)
        on &= (delta <= rad_span + ang_tol) | (delta >= 2.0 * np.pi - ang_tol)
        if np.count_nonzero(on) < 2 or np.all(on):
            continue
        starts = [i for i in range(n) if on[i] and not on[i - 1]]
        if len(starts) != 1:
            continue
        s = starts[0]
        count = 0
        while count < n and on[(s + count) % n]:
            count += 1
        if count < 2 or count >= n:
            continue
        edge_count = count - 1
        edges_idx = [(s + t) % n for t in range(edge_count)]
        if any(e in covered for e in edges_idx):
            continue
        end = (s + edge_count) % n
        p_start = p[s]
        p_end = p[end]
        if float(np.linalg.norm(p_end - p_start)) <= 1e-6:
            continue
        u_mid = (np.cos(t0 + 0.5 * rad_span) * e1_2
                 + np.sin(t0 + 0.5 * rad_span) * e2_2)
        p_mid = c + R * u_mid
        if (float(np.linalg.norm(p_mid - p_start)) <= 1e-6
                or float(np.linalg.norm(p_mid - p_end)) <= 1e-6):
            continue
        arcs[s] = (edge_count, [p_start, p_mid, p_end], pt)
        covered.update(edges_idx)

    if not arcs:
        return None, set()

    walk = next((k for k in range(n) if k not in covered), None)
    if walk is None:
        return None, set()

    segments = []
    baked_ids = set()
    done = 0
    k = walk
    while done < n:
        if k in arcs:
            edge_count, pts, pt = arcs[k]
            segments.append(("arc", pts))
            baked_ids.add(id(pt))
            k = (k + edge_count) % n
            done += edge_count
        else:
            segments.append(("line", [p[k], p[(k + 1) % n]]))
            k = (k + 1) % n
            done += 1
    if done != n:
        return None, set()

    # Merge consecutive collinear line segments so planar walls stay single faces.
    line_tol = min(tol, 1e-3)

    def _collinear_lines(a0, a1, b1):
        d = b1 - a0
        length = float(np.linalg.norm(d))
        if length <= 1e-12:
            return False
        w = a1 - a0
        cross = abs(float(d[0] * w[1] - d[1] * w[0]))
        return (cross <= line_tol * length
                and float(np.dot(a1 - a0, b1 - a1)) >= -line_tol * line_tol)

    merged = []
    for kind, pts in segments:
        if (kind == "line" and merged and merged[-1][0] == "line"
                and _collinear_lines(merged[-1][1][0], merged[-1][1][1], pts[1])):
            merged[-1] = ("line", [merged[-1][1][0], pts[1]])
        else:
            merged.append((kind, pts))
    if (len(merged) >= 2 and merged[0][0] == "line" and merged[-1][0] == "line"
            and _collinear_lines(merged[-1][1][0], merged[-1][1][1], merged[0][1][1])):
        merged[0] = ("line", [merged[-1][1][0], merged[0][1][1]])
        merged.pop()

    def vec(q):
        v = [0.0, 0.0, 0.0]
        v[axis] = float(low)
        v[axes[0]] = float(q[0])
        v[axes[1]] = float(q[1])
        return cq.Vector(*v)

    try:
        edges = []
        for kind, pts in merged:
            if kind == "arc":
                edges.append(cq.Edge.makeThreePointArc(*[vec(q) for q in pts]))
            else:
                if float(np.linalg.norm(pts[1] - pts[0])) <= 1e-9:
                    continue
                edges.append(cq.Edge.makeLine(vec(pts[0]), vec(pts[1])))
        wire = cq.Wire.assembleEdges(edges)
        if not wire.IsClosed():
            return None, set()
        face = cq.Face.makeFromWires(wire)
        ext = [0.0, 0.0, 0.0]
        ext[axis] = float(high - low)
        solid = cq.Solid.extrudeLinear(face, cq.Vector(*ext))
        if not solid.isValid() or len(solid.Solids()) != 1:
            return None, set()
        if solid.Volume() < 0:
            solid = cq.Solid(solid.wrapped.Reversed())
        return solid, baked_ids
    except Exception:
        return None, set()


def _line_intersection_2d(a1, a2, b1, b2):
    d1 = np.asarray(a2, float) - np.asarray(a1, float)
    d2 = np.asarray(b2, float) - np.asarray(b1, float)
    n1 = float(np.linalg.norm(d1))
    n2 = float(np.linalg.norm(d2))
    if n1 < 1e-12 or n2 < 1e-12:
        return None
    den = d1[0] * d2[1] - d1[1] * d2[0]
    if abs(den) < 1e-6 * n1 * n2:
        return None
    w = np.asarray(b1, float) - np.asarray(a1, float)
    t = (w[0] * d2[1] - w[1] * d2[0]) / den
    return np.asarray(a1, float) + t * d1


# Med aggression: contour-baked corner rounds wider than this are treated as
# profile arcs (rounded ends, lobes), not corner fillets.
_MED_CONTOUR_MAX_SPAN_DEG = 150.0


def _sharpen_contour_polygon(axis, poly, arc_patches, tol, aggressive=False):
    """Replace contour-baked corner-round arcs by the sharp corner where the
    straight edges on either side of each arc meet.

    Only arcs bounded on both sides by straight polygon edges, with span
    <= 150 deg, whose neighbouring edges are not parallel, are replaced.
    When aggressive=True (High level), ~90 deg tangent shoulder rounds
    between parallel straight edges are also replaced with a sharp 90 deg
    step.  Returns (sharpened polygon, number of arcs replaced) or (None, 0).
    """
    p = np.asarray(poly, float)
    n = len(p)
    if n < 3 or not arc_patches:
        return None, 0
    axes = [j for j in range(3) if j != axis]
    runs = []
    covered = set()
    for pt in arc_patches:
        a = unit(pt["axis"])
        if abs(float(a[axis])) < 0.999 or "angle_start_deg" not in pt:
            continue
        span = float(pt.get("angle_span_deg", 0.0))
        if span <= 1.0 or span > _MED_CONTOUR_MAX_SPAN_DEG:
            continue
        R = float(pt["radius"])
        if R <= 1e-6:
            continue
        c = np.asarray(pt["point"], float)[axes]
        e1, e2 = perp_basis(a)
        e1_2 = e1[axes]
        e2_2 = e2[axes]
        t0 = np.radians(float(pt["angle_start_deg"]))
        rad_span = np.radians(span)
        ft = max(tol, 0.01 * R, 0.005)
        ang_tol = max(np.radians(1.5), ft / R)
        rel = p - c
        dists = np.linalg.norm(rel, axis=1)
        on = np.abs(dists - R) <= ft
        if np.count_nonzero(on) < 2 or np.all(on):
            continue
        ang = np.arctan2(rel @ e2_2, rel @ e1_2)
        delta = (ang - t0) % (2.0 * np.pi)
        on &= (delta <= rad_span + ang_tol) | (delta >= 2.0 * np.pi - ang_tol)
        if np.count_nonzero(on) < 2 or np.all(on):
            continue
        starts = [i for i in range(n) if on[i] and not on[i - 1]]
        if len(starts) != 1:
            continue
        s = starts[0]
        count = 0
        while count < n and on[(s + count) % n]:
            count += 1
        if count < 2 or count >= n:
            continue
        edges_idx = [(s + t) % n for t in range(count - 1)]
        if any(e in covered for e in edges_idx):
            continue
        covered.update(edges_idx)
        runs.append((s, count, R, span, c))
    if not runs:
        return None, 0
    drop = set()
    corner_at = {}
    replaced = 0
    for s, count, R, span, c in runs:
        end = (s + count - 1) % n
        prev_edge = (s - 1) % n
        next_edge = end
        if prev_edge in covered or next_edge in covered:
            continue
        hit = _line_intersection_2d(p[prev_edge], p[s], p[end], p[(end + 1) % n])
        if hit is not None:
            limit = max(4.0 * R, 1e-3)
            if (np.linalg.norm(hit - p[s]) > limit
                    or np.linalg.norm(hit - p[end]) > limit):
                continue
            for k in range(count):
                drop.add((s + k) % n)
            corner_at[s] = [hit]
            replaced += 1
        elif aggressive and 75.0 <= span <= 105.0:
            d1 = p[s] - p[prev_edge]
            d2 = p[(end + 1) % n] - p[end]
            n1, n2 = float(np.linalg.norm(d1)), float(np.linalg.norm(d2))
            if n1 < 1e-12 or n2 < 1e-12:
                continue
            u1, u2 = d1 / n1, d2 / n2
            if abs(float(u1[0] * u2[1] - u1[1] * u2[0])) > 1e-3:
                continue
            vs = (p[s] - c) / max(float(np.linalg.norm(p[s] - c)), 1e-12)
            ve = (p[end] - c) / max(float(np.linalg.norm(p[end] - c)), 1e-12)
            if abs(float(np.dot(vs, u1))) < 0.15 and abs(float(np.dot(ve, u2))) > 0.85:
                sh_hit = p[s] + float(np.dot(p[end] - p[s], u1)) * u1
                pts_rep = [sh_hit, p[end]]
            elif abs(float(np.dot(vs, u1))) > 0.85 and abs(float(np.dot(ve, u2))) < 0.15:
                sh_hit = p[end] + float(np.dot(p[s] - p[end], u2)) * u2
                pts_rep = [p[s], sh_hit]
            else:
                continue
            limit = max(4.0 * R, 1e-3)
            if (np.linalg.norm(sh_hit - p[s]) > limit
                    or np.linalg.norm(sh_hit - p[end]) > limit):
                continue
            mid_pt = p[(s + count // 2) % n]
            chord = p[end] - p[s]
            sm = float(chord[0] * (mid_pt[1] - p[s][1]) - chord[1] * (mid_pt[0] - p[s][0]))
            sh = float(chord[0] * (sh_hit[1] - p[s][1]) - chord[1] * (sh_hit[0] - p[s][0]))
            if sm * sh < 0 and abs(sh) > 1e-8:
                continue
            for k in range(count):
                drop.add((s + k) % n)
            corner_at[s] = pts_rep
            replaced += 1
    if not replaced:
        return None, 0
    out = []
    for i in range(n):
        if i in corner_at:
            out.extend(corner_at[i])
        if i in drop:
            continue
        out.append(p[i])
    if len(out) < 3:
        return None, 0
    return np.asarray(out, float), replaced


def _med_sharpen_outer_contour(cand, axis, low, high, poly, bake_patches,
                               baked_ids, tol):
    """Med rebuild only: sharpen baked corner rounds of an outer contour.

    Returns (solid, remaining baked ids, number sharpened).  When nothing
    qualifies or the sharp extrusion is not a valid manifold solid, the
    input contour solid is returned unchanged.
    """
    if (cand is None or axis is None or not baked_ids
            or not _med_contour_rebuild.get()):
        return cand, baked_ids, 0
    try:
        from reconstruct import check_manifold

        patches = [pt for pt in (bake_patches or []) if id(pt) in baked_ids]
        sharp, k = _sharpen_contour_polygon(
            axis, poly, patches, tol,
            aggressive=_high_level(_skip_fillets_level.get()))
        if sharp is None or k <= 0:
            return cand, baked_ids, 0
        built = build_planar_hole_tool(axis, float(low), float(high), sharp, eps=0.0)
        sols = built.Solids()
        if len(sols) != 1:
            return cand, baked_ids, 0
        built = sols[0]
        if not built.isValid() or check_manifold(built) != 0:
            return cand, baked_ids, 0
        remaining = set() if k >= len(patches) else set(baked_ids)
        return built, remaining, k
    except Exception as exc:
        print(f"  skip-fillets med: contour sharpening skipped: {exc}")
        return cand, baked_ids, 0


def _section_outer_loop(T, axis, level, tol):
    """Largest closed loop of a mesh cross-section normal to axis."""
    from scipy.spatial import cKDTree

    axes = [j for j in range(3) if j != axis]
    seg = _corner_mesh_section(T[:, :, axes + [axis]], level)
    if len(seg) < 3:
        return None
    flat = np.asarray(seg, float).reshape(-1, 2)
    # Merge shared intersection endpoints without rounding-boundary splits.
    eps = max(1e-5, min(1e-3, 0.1 * tol))
    _, idx, inv = np.unique(np.round(flat / eps).astype(np.int64), axis=0,
                            return_index=True, return_inverse=True)
    coords = flat[idx]
    parent = np.arange(len(coords))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i, j in cKDTree(coords).query_pairs(eps):
        ri, rj = find(i), find(j)
        if ri != rj:
            parent[max(ri, rj)] = min(ri, rj)
    roots = np.array([find(i) for i in range(len(coords))], dtype=np.int64)
    ids = roots[np.asarray(inv).reshape(-1, 2)]
    adj = defaultdict(set)
    for a, b in ids.tolist():
        if a != b:
            adj[a].add(b)
            adj[b].add(a)

    seen = set()
    best = None
    best_area = 0.0
    for start in adj:
        if start in seen:
            continue
        comp = []
        stack = [start]
        seen.add(start)
        while stack:
            u = stack.pop()
            comp.append(u)
            for v in adj[u]:
                if v not in seen:
                    seen.add(v)
                    stack.append(v)
        if len(comp) < 3 or any(len(adj[u]) != 2 for u in comp):
            continue
        ordered = []
        prev, cur = None, start
        for _ in comp:
            ordered.append(coords[cur])
            nbs = sorted(adj[cur])
            nxt = nbs[0] if nbs[0] != prev else nbs[1]
            prev, cur = cur, nxt
        loop = np.asarray(ordered, float)
        area = _poly_area_2d(loop)
        if area > best_area:
            best, best_area = loop, area
    return best


def _contour_agreement(p, q, tol):
    """Length-weighted fraction of p's boundary lying on q's boundary."""
    nxt = np.roll(p, -1, axis=0)
    lengths = np.linalg.norm(nxt - p, axis=1)
    total = float(lengths.sum())
    if total <= 1e-12:
        return 0.0
    matched = np.ones(len(p), dtype=bool)
    for w in (0.25, 0.5, 0.75):
        _, on = _polygon_relation_2d(p + w * (nxt - p), q, tol)
        matched &= on
    return float(lengths[matched].sum()) / total


def _mid_section_contour_base(base, faces, T, N, bbox, fillets=None,
                              concave_fillets=None):
    """Fallback extrusion from consistent mid-height sections when both end
    caps are inset by rim fillets or chamfers."""
    from reconstruct import check_manifold

    lo = np.asarray(bbox[:3], float)
    hi = np.asarray(bbox[3:], float)
    dims = hi - lo
    tol = max(1e-3, 2e-5 * float(dims.max()))
    match_tol = max(tol * 3.0, 0.02)
    all_patches = list(fillets or []) + list(concave_fillets or [])
    if not all_patches:
        return None

    areas = 0.5 * np.linalg.norm(
        np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0]), axis=1)
    V = np.unique(T.reshape(-1, 3), axis=0)
    C = T.mean(axis=1)
    source_vol = abs(float(np.einsum(
        "ij,ij->i", T[:, 0] - lo,
        np.cross(T[:, 1] - lo, T[:, 2] - lo)).sum()) / 6.0)
    base_vol = float(base.Volume())

    # Dominant extrusion axis: large perpendicular planar faces and parallel
    # cylindrical profile arcs, especially semicircular profile ends.
    scores = []
    for axis in range(3):
        parallel = [pt for pt in all_patches
                    if abs(float(unit(pt["axis"])[axis])) >= 0.999]
        if not parallel:
            continue
        cap_area = float(areas[np.abs(N[:, axis]) > 0.999].sum())
        wide = sum(1 for pt in parallel
                   if 175.0 <= float(pt.get("angle_span_deg", 0.0)) < 300.0)
        scores.append((wide, cap_area, axis))
    scores.sort(key=lambda s: (-s[0], -s[1], -s[2]))

    candidates = []
    for _, _, axis in scores:
        axes = [j for j in range(3) if j != axis]
        sections = []
        for frac in (0.5, 0.3, 0.4, 0.6, 0.7):
            level = float(lo[axis] + frac * dims[axis])
            loop = _section_outer_loop(T, axis, level, tol)
            if loop is None:
                level += 1e-3 * float(dims[axis])
                loop = _section_outer_loop(T, axis, level, tol)
            if loop is not None:
                loop = _corner_merge_loop(loop, tol=min(tol, 1e-3))
                if len(loop) >= 3:
                    sections.append((frac, loop))
        if len(sections) < 3:
            continue

        # Prefer the middle section; otherwise the largest sampled outline.
        ordered = sorted(sections, key=lambda s: (
            0 if s[0] == 0.5 else 1, -_poly_area_2d(s[1])))
        for frac, p in ordered[:2]:
            if _contour_is_rectangular_style(p, lo[axes], hi[axes], tol):
                continue
            axial_tol = max(tol * 10.0, 0.05)
            if (np.any(p.min(axis=0) > lo[axes] + axial_tol)
                    or np.any(p.max(axis=0) < hi[axes] - axial_tol)):
                continue

            strict_count = 1
            relaxed_count = 1
            hull = _convex_hull_2d(p)
            hull_area = _poly_area_2d(hull)
            for other_frac, q in sections:
                if other_frac == frac:
                    continue
                a0 = _contour_agreement(p, q, match_tol)
                a1 = _contour_agreement(q, p, match_tol)
                if a0 >= 0.999 and a1 >= 0.999:
                    strict_count += 1
                    relaxed_count += 1
                    continue
                # A tapered or drafted side channel can change locally while
                # the outer envelope remains a constant extrusion.
                if min(a0, a1) < 0.80:
                    continue
                qhull = _convex_hull_2d(q)
                h0, _ = _polygon_relation_2d(qhull, hull, match_tol)
                h1, _ = _polygon_relation_2d(hull, qhull, match_tol)
                if (np.all(h0) and np.all(h1)
                        and abs(_poly_area_2d(p) - _poly_area_2d(q))
                        <= 0.05 * _poly_area_2d(p)):
                    relaxed_count += 1
            if relaxed_count < 3:
                continue

            contained, _ = _polygon_relation_2d(V[:, axes], p, match_tol)
            c_cont, _ = _polygon_relation_2d(C[:, axes], p, match_tol)
            strict = bool(strict_count >= 3 and np.all(contained)
                          and np.all(c_cont))
            if not strict:
                # Only permit localized material inside concave recesses
                # (for example a lip above a tapered mounting channel).
                if hull_area - _poly_area_2d(p) <= match_tol * match_tol:
                    continue
                outside = []
                if not np.all(contained):
                    outside.append(V[~contained][:, axes])
                if not np.all(c_cont):
                    outside.append(C[~c_cont][:, axes])
                if outside:
                    out = np.vstack(outside)
                    in_hull, _ = _polygon_relation_2d(out, hull, match_tol)
                    if not np.all(in_hull):
                        continue
                    if len(out) > 0.25 * (len(V) + len(C)):
                        continue

            # The fallback is intended for inset end caps. Require that the
            # end caps do not already reproduce this outer contour.
            equivalent_cap = False
            for side in (0, 1):
                val = lo[axis] if side == 0 else hi[axis]
                sign = -1.0 if side == 0 else 1.0
                mask = ((N[:, axis] * sign > 0.999)
                        & np.all(np.abs(T[:, :, axis] - val) <= tol, axis=1))
                if not np.any(mask):
                    continue
                caps = _corner_cap_loops(T[mask][:, :, axes])
                if caps and _contour_agreement(
                        np.asarray(caps[0], float), p, match_tol) >= 0.999                         and _contour_agreement(
                        p, np.asarray(caps[0], float), match_tol) >= 0.999:
                    equivalent_cap = True
            if equivalent_cap:
                continue

            middle = float(lo[axis] + frac * dims[axis])
            bake = []
            for pt in all_patches:
                a = unit(pt["axis"])
                if abs(float(a[axis])) < 0.999 or "angle_start_deg" not in pt:
                    continue
                span = float(pt.get("angle_span_deg", 0.0))
                if not (1.0 < span < 300.0):
                    continue
                t0, t1 = (float(x) for x in pt["axial_span"])
                p0 = float(np.asarray(pt["point"], float)[axis])
                z0 = p0 + float(a[axis]) * t0
                z1 = p0 + float(a[axis]) * t1
                zlo, zhi = min(z0, z1), max(z0, z1)
                if (zlo - axial_tol <= middle <= zhi + axial_tol
                        and zhi - zlo >= 0.4 * float(dims[axis])):
                    bake.append(pt)
            if not bake:
                continue
            bake.sort(key=lambda pt: -float(pt.get("angle_span_deg", 0.0)))
            candidates.append((int(strict), axis, p, bake))
            break
        # Prefer the dominant axis when it yields a strict candidate.
        if candidates and candidates[-1][0]:
            break

    candidates.sort(key=lambda c: -c[0])
    for _, axis, p, bake in candidates:
        try:
            cand, baked = _extrude_contour_with_arcs(
                axis, float(lo[axis]), float(hi[axis]), p, bake, tol)
            if cand is None or not baked:
                continue
            vol = float(cand.Volume())
            if (not cand.isValid() or len(cand.Solids()) != 1
                    or check_manifold(cand) != 0
                    or vol >= base_vol - max(1e-6, 1e-6 * base_vol)
                    or vol < 0.8 * source_vol
                    or abs(vol - source_vol) >= abs(base_vol - source_vol)):
                continue

            # Consume duplicate or split detections of the same baked walls.
            axes = [j for j in range(3) if j != axis]
            baked = set(baked)
            baked_patches = [pt for pt in bake if id(pt) in baked]
            for pt in all_patches:
                if id(pt) in baked:
                    continue
                a = unit(pt["axis"])
                if abs(float(a[axis])) < 0.999:
                    continue
                fids = pt.get("face_ids")
                if fids is None or len(fids) == 0:
                    continue
                for bp in baked_patches:
                    if abs(float(pt["radius"]) - float(bp["radius"])) > match_tol:
                        continue
                    c0 = np.asarray(pt["point"], float)[axes]
                    c1 = np.asarray(bp["point"], float)[axes]
                    if float(np.linalg.norm(c0 - c1)) > match_tol:
                        continue
                    data = _component_triangles(faces, fids)
                    if data is None:
                        continue
                    _, on = _polygon_relation_2d(
                        data[0].mean(axis=1)[:, axes], p,
                        max(match_tol, 0.01 * float(pt["radius"])))
                    if np.all(on):
                        baked.add(id(pt))
                        break
            print(f"  outer contour recovered from mid-height sections "
                  f"(axis {axis}, {len(baked)} baked arcs)")
            if baked and _med_level(_skip_fillets_level.get()):
                cand, _rem, n_sharp = _med_sharpen_outer_contour(
                    cand, axis, float(lo[axis]), float(hi[axis]), p,
                    bake, baked, tol)
                if n_sharp:
                    counter = _med_contour_rounds.get()
                    if counter is not None:
                        counter.append(n_sharp)
            return cand, axis, baked
        except Exception as exc:
            print(f"  mid-height outer contour skipped: {exc}")
    return None

def _solid_tessellates(shape):
    """Return True if every face of shape tessellates cleanly via fidelity."""
    try:
        import fidelity
        fidelity._tessellate(shape)
        return True
    except Exception:
        return False


def _near_cap_contour_base(base, T, N, bbox):
    """Recover an extruded outer silhouette from near-cap sections when both
    end caps are inset by perimeter fillets/chamfers and interior bays/slots
    prevent fixed mid-height sections from matching."""
    from reconstruct import check_manifold

    lo = np.asarray(bbox[:3], float)
    hi = np.asarray(bbox[3:], float)
    dims = hi - lo
    if np.any(dims <= 1e-6):
        return None
    tol = max(1e-3, 2e-5 * float(dims.max()))
    match_tol = max(tol * 3.0, 0.02)
    axial_tol = max(tol * 10.0, 0.05)

    areas = 0.5 * np.linalg.norm(
        np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0]), axis=1)
    V = np.unique(T.reshape(-1, 3), axis=0)
    C = T.mean(axis=1)
    source_vol = abs(float(np.einsum(
        "ij,ij->i", T[:, 0] - lo,
        np.cross(T[:, 1] - lo, T[:, 2] - lo)).sum()) / 6.0)
    base_vol = float(base.Volume())

    axes_ordered = sorted(
        range(3),
        key=lambda ax: -float(areas[np.abs(N[:, ax]) > 0.999].sum()),
    )
    for axis in axes_ordered:
        axes = [j for j in range(3) if j != axis]
        cap_insets = []
        for side in (0, 1):
            val = lo[axis] if side == 0 else hi[axis]
            sign = -1.0 if side == 0 else 1.0
            mask = ((N[:, axis] * sign > 0.999)
                    & np.all(np.abs(T[:, :, axis] - val) <= tol, axis=1))
            if not np.any(mask):
                cap_insets = []
                break
            loops = _corner_cap_loops(T[mask][:, :, axes])
            if not loops:
                cap_insets = []
                break
            cp = np.asarray(loops[0], float)
            inset = float(max(
                np.max(cp.min(axis=0) - lo[axes]),
                np.max(hi[axes] - cp.max(axis=0)),
            ))
            cap_insets.append(inset)
        if len(cap_insets) != 2 or min(cap_insets) <= axial_tol:
            continue

        offset = min(max(max(cap_insets) * 1.5, 0.01 * float(dims[axis])),
                     0.05 * float(dims[axis]))
        if lo[axis] + offset >= hi[axis] - offset:
            continue

        def _sample_near(level, direction):
            for nudge in (0.0, 0.0013, 0.0029, -0.0013):
                lv = float(level + direction * nudge * float(dims[axis]))
                if not (lo[axis] + tol < lv < hi[axis] - tol):
                    continue
                lp = _section_outer_loop(T, axis, lv, tol)
                if lp is not None and len(lp) >= 3:
                    return _simplify_collinear_2d(lp, tol=min(tol, 1e-3))
            return None

        p_lo = _sample_near(lo[axis] + offset, 1.0)
        p_hi = _sample_near(hi[axis] - offset, -1.0)
        if p_lo is None or p_hi is None:
            continue
        if (_contour_agreement(p_lo, p_hi, match_tol) < 0.999
                or _contour_agreement(p_hi, p_lo, match_tol) < 0.999):
            continue
        if _contour_is_rectangular_style(p_lo, lo[axes], hi[axes], tol):
            continue
        if (np.any(p_lo.min(axis=0) > lo[axes] + axial_tol)
                or np.any(p_lo.max(axis=0) < hi[axes] - axial_tol)):
            continue
        contained, _ = _polygon_relation_2d(V[:, axes], p_lo, match_tol)
        c_cont, _ = _polygon_relation_2d(C[:, axes], p_lo, match_tol)
        if not (np.all(contained) and np.all(c_cont)):
            continue

        try:
            cand = build_planar_hole_tool(
                axis, float(lo[axis]), float(hi[axis]), p_lo, eps=0.0)
            sols = cand.Solids()
            if len(sols) != 1:
                continue
            cand = sols[0]
            vol = float(cand.Volume())
            if (not cand.isValid() or check_manifold(cand) != 0
                    or vol >= base_vol - max(1e-6, 1e-6 * base_vol)
                    or vol < source_vol - max(0.01, 0.002 * source_vol)):
                continue
            print(f"  outer contour recovered from near-cap sections (axis {axis})")
            return cand, axis, set()
        except Exception as exc:
            print(f"  near-cap outer contour skipped: {exc}")
    return None


def _extract_planar_cc_loops(tris_2d, dec=4):
    """Extract the outer boundary polygon for each vertex-connected component
    of planar 2D triangles, handling degree-4 pinch vertices cleanly."""
    from collections import Counter
    if len(tris_2d) == 0:
        return []
    v_to_t = {}
    for ti, tri in enumerate(tris_2d):
        for p in tri:
            k = (round(float(p[0]), dec), round(float(p[1]), dec))
            v_to_t.setdefault(k, []).append(ti)
    vis = [False] * len(tris_2d)
    result = []
    for st in range(len(tris_2d)):
        if vis[st]:
            continue
        comp, stk = [], [st]
        vis[st] = True
        while stk:
            c = stk.pop()
            comp.append(c)
            for p in tris_2d[c]:
                for nb in v_to_t[(round(float(p[0]), dec), round(float(p[1]), dec))]:
                    if not vis[nb]:
                        vis[nb] = True
                        stk.append(nb)
        sub = tris_2d[comp]
        ec = Counter()
        directed = []
        for tri in sub:
            pts = [(round(float(p[0]), dec), round(float(p[1]), dec)) for p in tri]
            if len(set(pts)) < 3:
                continue
            ax, ay = pts[0]
            bx, by = pts[1]
            cx, cy = pts[2]
            if (bx - ax) * (cy - ay) - (by - ay) * (cx - ax) < 0.0:
                pts = [pts[0], pts[2], pts[1]]
            for i in range(3):
                a, b = pts[i], pts[(i + 1) % 3]
                key = (a, b) if a < b else (b, a)
                ec[key] += 1
                directed.append((a, b, key))
        adj = {}
        edges = []
        for a, b, key in directed:
            if ec[key] == 1:
                adj.setdefault(a, []).append(b)
                edges.append((a, b))
        used = set()
        cycles = []
        for e0 in edges:
            if e0 in used:
                continue
            a, b = e0
            ring = [a]
            used.add((a, b))
            cur, prev = b, a
            for _ in range(len(edges) + 5):
                if cur == ring[0] and len(ring) >= 3:
                    # Strip any interior self-touching pinch sub-cycles
                    cleaned = []
                    pos = {}
                    for pt in ring:
                        if pt in pos:
                            idx = pos[pt]
                            sub_c = np.asarray(cleaned[idx:], float)
                            if len(sub_c) >= 3:
                                cycles.append((_poly_area_2d(sub_c), sub_c))
                            for old in cleaned[idx + 1:]:
                                pos.pop(old, None)
                            cleaned = cleaned[:idx + 1]
                        else:
                            pos[pt] = len(cleaned)
                            cleaned.append(pt)
                    if len(cleaned) >= 3:
                        arr = np.asarray(cleaned, float)
                        cycles.append((_poly_area_2d(arr), arr))
                    break
                ring.append(cur)
                cands = [v for v in adj.get(cur, []) if (cur, v) not in used]
                if not cands:
                    break
                if len(cands) == 1:
                    nxt = cands[0]
                else:
                    ang0 = np.arctan2(cur[1] - prev[1], cur[0] - prev[0])
                    def _turn(v):
                        ang1 = np.arctan2(v[1] - cur[1], v[0] - cur[0])
                        return (ang1 - ang0 + np.pi) % (2.0 * np.pi)
                    nxt = max(cands, key=_turn)
                used.add((cur, nxt))
                prev, cur = cur, nxt
        if cycles:
            cycles.sort(key=lambda item: -item[0])
            e1 = sub[:, 1] - sub[:, 0]
            e2 = sub[:, 2] - sub[:, 0]
            ta = 0.5 * np.abs(e1[:, 0] * e2[:, 1] - e1[:, 1] * e2[:, 0])
            tri_order = np.argsort(-ta)
            tri_cents = sub.mean(axis=1)
            kept = []
            for cyc_area, cyc_arr in cycles:
                if cyc_area <= 1.0:
                    continue
                # Skip inner hole cycles contained inside an already-kept outer cycle
                if any(bool(_polygon_relation_2d(cyc_arr[:1], prev_arr, 1e-3)[0][0])
                       for prev_arr in kept):
                    continue
                seed = None
                for ti in tri_order[:min(len(tri_order), 40)]:
                    c = tri_cents[int(ti)]
                    ins, bnd = _polygon_relation_2d(c[None, :], cyc_arr, 1e-4)
                    if bool(ins[0]) and not bool(bnd[0]):
                        seed = c
                        break
                if seed is None:
                    seed = cyc_arr.mean(axis=0)
                kept.append(cyc_arr)
                result.append((cyc_area, cyc_arr, seed))
    return result


@dedupe_rejection_logs
def _cut_transverse_bays(base, faces, comp_fids, bbox, axis):
    """Reconstruct multi-bay / transverse-divider extruded solids partitioned
    by opposing interior planar walls perpendicular to the extrusion axis.

    Returns (solid, n_bays, outer_area, bay_wall_levels).
    """
    from reconstruct import check_manifold

    data = _component_triangles(faces, comp_fids)
    if data is None:
        return base, 0, 0.0, []
    T, N = data
    lo = np.asarray(bbox[:3], float)
    hi = np.asarray(bbox[3:], float)
    dims = hi - lo
    if np.any(dims <= 1e-6):
        return base, 0, 0.0, []
    tol = max(1e-3, 2e-5 * float(dims.max()))
    axial_tol = max(tol * 10.0, 0.05)
    match_tol = max(tol * 3.0, 0.02)
    source_vol = abs(float(np.einsum(
        "ij,ij->i", T[:, 0] - lo,
        np.cross(T[:, 1] - lo, T[:, 2] - lo)).sum()) / 6.0)
    outer_area = float(base.Volume()) / float(dims[axis])
    if outer_area <= 1e-6:
        return base, 0, 0.0, []

    # Find large interior planar walls perpendicular to axis
    areas = 0.5 * np.linalg.norm(
        np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0]), axis=1)
    wall_events = []
    for sign in (-1.0, 1.0):
        mask = N[:, axis] * sign > 0.999
        if not np.any(mask):
            continue
        idxs = np.flatnonzero(mask)
        vals = T[idxs, :, axis].mean(axis=1)
        ar = areas[idxs]
        keep = (vals > lo[axis] + axial_tol) & (vals < hi[axis] - axial_tol)
        idxs, vals, ar = idxs[keep], vals[keep], ar[keep]
        if len(vals) == 0:
            continue
        order = np.argsort(vals)
        clusters = []
        for k in order:
            v, a = float(vals[k]), float(ar[k])
            if clusters and abs(v - clusters[-1][0]) <= axial_tol:
                cv, ca = clusters[-1]
                clusters[-1] = ((cv * ca + v * a) / (ca + a), ca + a)
            else:
                clusters.append((v, a))
        for cv, ca in clusters:
            if ca >= 0.15 * outer_area:
                wall_events.append((cv, sign, ca))
    if len(wall_events) < 2:
        return base, 0, outer_area, []

    wall_events.sort(key=lambda e: e[0])
    bays = []
    i = 0
    while i + 1 < len(wall_events):
        lv0, s0, _ = wall_events[i]
        lv1, s1, _ = wall_events[i + 1]
        if s0 > 0 and s1 < 0 and lv1 - lv0 > max(0.5, 4.0 * axial_tol):
            bays.append((lv0, lv1))
            i += 2
        else:
            i += 1
    if not bays:
        return base, 0, outer_area, []

    # Build wall slab intervals covering [lo[axis], hi[axis]]  bays
    wall_slabs = []
    cur = float(lo[axis])
    for b0, b1 in bays:
        if b0 - cur > axial_tol:
            wall_slabs.append((cur, b0))
        cur = b1
    if float(hi[axis]) - cur > axial_tol:
        wall_slabs.append((cur, float(hi[axis])))
    if len(wall_slabs) < 2:
        return base, 0, outer_area, []

    # Sample each wall slab's own outer contour (e.g. end walls with raised
    # flanges vs recessed interior divider walls), then deduplicate matching
    # wall contours using the cleanest (fewest-vertex) representative.
    wall_polys = []
    for w0, w1 in wall_slabs:
        wp = None
        for frac in (0.43, 0.57, 0.5, 0.35, 0.65):
            lp = _section_outer_loop(T, axis, w0 + frac * (w1 - w0), tol)
            if lp is not None and len(lp) >= 3:
                wp = _simplify_collinear_2d(lp, tol=min(tol, 1e-3))
                break
        wall_polys.append(wp)
    p_wall = next((wp for wp in wall_polys if wp is not None), None)
    if p_wall is None:
        return base, 0, outer_area, []
    wall_polys = [wp if wp is not None else p_wall for wp in wall_polys]
    wall_groups = []
    for wi, wp in enumerate(wall_polys):
        placed = False
        for grp in wall_groups:
            ref = wall_polys[grp[0]]
            if (_contour_agreement(ref, wp, max(match_tol, 0.15)) >= 0.96
                    and _contour_agreement(wp, ref, max(match_tol, 0.15)) >= 0.96):
                grp.append(wi)
                placed = True
                break
        if not placed:
            wall_groups.append([wi])
    for grp in wall_groups:
        rep_i = min(grp, key=lambda idx: len(wall_polys[idx]))
        for idx in grp:
            wall_polys[idx] = wall_polys[rep_i]
    p_wall = wall_polys[0]

    # Detect opposing slanted planar V-notches inside each bay so rails with
    # V-notches are extruded at their full end-of-bay envelope and then cleanly
    # cut with analytic planes instead of sliced flat at one mid-bay section.
    cents = T.mean(axis=1)
    bay_notches = [
        _find_bay_slanted_notches(T, N, areas, cents, axis, b0, b1)
        for b0, b1 in bays
    ]

    # Sample surviving rail loops inside each bay (cleanly past wall-bay fillets)
    bay_loops_list = []
    for (b0, b1), notches in zip(bays, bay_notches):
        bw = b1 - b0
        lps = []
        for frac in (0.263, 0.223, 0.737, 0.777, 0.513):
            cand_lps = _section_loops_2d(T, axis, b0 + frac * bw, tol)
            if cand_lps:
                lps = cand_lps
                break
        if not lps:
            return base, 0, outer_area, []
        bay_area = sum(a for a, _ in lps)
        if bay_area >= 0.85 * outer_area:
            return base, 0, outer_area, []
        # Verify all surviving bay loops lie inside the outer wall contour
        for _, lp in lps:
            cont, _ = _polygon_relation_2d(lp, p_wall, max(match_tol, 0.05))
            if not np.all(cont):
                return base, 0, outer_area, []
        bay_loops_list.append(lps)

    # Check if all bays share matching rail loops (continuous rails)
    ref_lps = bay_loops_list[0]
    all_match = all(len(lps) == len(ref_lps) for lps in bay_loops_list[1:])
    if all_match and len(bay_loops_list) > 1:
        for lps in bay_loops_list[1:]:
            for (_, r_lp), (_, b_lp) in zip(ref_lps, lps):
                if (_contour_agreement(r_lp, b_lp, max(match_tol, 0.1)) < 0.95
                        or _contour_agreement(b_lp, r_lp, max(match_tol, 0.1)) < 0.95):
                    all_match = False
                    break
            if not all_match:
                break

    def _extend_rail_for_notches(lp_s, notches):
        if not notches:
            return lp_s
        axes = [j for j in range(3) if j != axis]
        out_lp = lp_s.copy()
        for nc in notches:
            u_col = axes.index(nc["u_idx"])
            v_col = axes.index(nc["v_idx"])
            if out_lp[:, v_col].max() < nc["v_lo"] or out_lp[:, v_col].min() > nc["v_hi"]:
                continue
            if nc["u_sign"] < 0:
                u_base = min(nc["u_b0"], nc["u_b1"])
                cur_u = float(out_lp[:, u_col].min())
                if cur_u > u_base:
                    out_lp[out_lp[:, u_col] <= cur_u + 0.2, u_col] = u_base
            else:
                u_base = max(nc["u_b0"], nc["u_b1"])
                cur_u = float(out_lp[:, u_col].max())
                if cur_u < u_base:
                    out_lp[out_lp[:, u_col] >= cur_u - 0.2, u_col] = u_base
        return out_lp

    min_wall_w = min(w1 - w0 for w0, w1 in wall_slabs)
    overlap = min(0.5, 0.25 * min_wall_w)
    try:
        sol = build_planar_hole_tool(
            axis, wall_slabs[0][0], wall_slabs[0][1], wall_polys[0], eps=0.0).Solids()[0]
        for (w0, w1), wp in zip(wall_slabs[1:], wall_polys[1:]):
            w_sol = build_planar_hole_tool(
                axis, w0, w1, wp, eps=0.0).Solids()[0]
            sol = sol.fuse(w_sol, tol=FUZZ_TOL)
        if all_match:
            r_lo = float(lo[axis]) + overlap
            r_hi = float(hi[axis]) - overlap
            ref_notches = bay_notches[0]
            for _, lp in ref_lps:
                lp_s = _simplify_collinear_2d(lp, tol=min(tol, 1e-3))
                lp_s = _extend_rail_for_notches(lp_s, ref_notches)
                r_sol = build_planar_hole_tool(
                    axis, r_lo, r_hi, lp_s, eps=0.0).Solids()[0]
                sol = sol.fuse(r_sol, tol=FUZZ_TOL)
        else:
            for (b0, b1), lps, notches in zip(bays, bay_loops_list, bay_notches):
                r_lo = max(float(lo[axis]) + 0.1 * overlap, b0 - overlap)
                r_hi = min(float(hi[axis]) - 0.1 * overlap, b1 + overlap)
                for _, lp in lps:
                    lp_s = _simplify_collinear_2d(lp, tol=min(tol, 1e-3))
                    lp_s = _extend_rail_for_notches(lp_s, notches)
                    r_sol = build_planar_hole_tool(
                        axis, r_lo, r_hi, lp_s, eps=0.0).Solids()[0]
                    sol = sol.fuse(r_sol, tol=FUZZ_TOL)
        sols = sol.Solids()
        if len(sols) != 1:
            return base, 0, outer_area, []
        sol = sols[0]
        # Cut any detected slanted V-notches in each bay with pure analytic planes
        n_vcut = 0
        for (b0, b1), notches in zip(bays, bay_notches):
            for nc in notches:
                u_idx, v_idx, u_sign = nc["u_idx"], nc["v_idx"], nc["u_sign"]
                apex_a, apex_u = nc["apex"]
                u_far = ((min(nc["u_b0"], nc["u_b1"]) - 2.0) if u_sign < 0
                         else (max(nc["u_b0"], nc["u_b1"]) + 2.0))
                other = [j for j in range(3) if j != v_idx]
                pts_au = [
                    (b0, u_far), (b0, nc["u_b0"]),
                    (apex_a, apex_u),
                    (b1, nc["u_b1"]), (b1, u_far),
                ]
                poly2d = np.array(
                    pts_au if other == [axis, u_idx] else [(u, a) for a, u in pts_au],
                    float)
                try:
                    poly2d = clean_loop(poly2d)
                    v_tool = build_planar_hole_tool(
                        v_idx, nc["v_lo"] - 1.0, nc["v_hi"] + 1.0, poly2d, eps=0.0)
                    cand = sol.cut(v_tool, tol=FUZZ_TOL)
                    c_sols = cand.Solids()
                    if len(c_sols) > 1:
                        log_rejected_cut(axis=v_idx, span=(nc["v_lo"], nc["v_hi"]),
                                         poly=poly2d, base=sol, cand=cand, solids=len(c_sols))
                    if len(c_sols) == 1:
                        c0 = c_sols[0]
                        if (c0.isValid() and check_manifold(c0) == 0
                                and float(c0.Volume()) >= source_vol * 0.98):
                            sol = c0
                            n_vcut += 1
                except Exception:
                    continue
        vol = float(sol.Volume())
        if (not sol.isValid() or check_manifold(sol) != 0
                or not _solid_tessellates(sol)
                or vol >= float(base.Volume()) - max(1e-3, 1e-4 * float(base.Volume()))
                or vol < source_vol * 0.98):
            return base, 0, outer_area, []
        wall_levels = [lv for lv, _, _ in wall_events]
        notch_msg = f", {n_vcut} V-notch(es)" if n_vcut else ""
        print(f"  transverse bays recovered: {len(bays)} bay(s), "
              f"{len(wall_slabs)} wall(s){notch_msg} -> vol={vol:.2f}")
        return sol, len(bays), outer_area, wall_levels
    except Exception as exc:
        print(f"  transverse bays skipped: {exc}")
        return base, 0, outer_area, []


def _find_bay_slanted_notches(T, N, areas, cents, axis, b0, b1):
    """Detect opposing slanted planar V-notch pairs inside a bay [b0, b1]."""
    axes = [j for j in range(3) if j != axis]
    m_bay = (cents[:, axis] > b0 + 0.05) & (cents[:, axis] < b1 - 0.05)
    notches = []
    for u_idx, v_idx in ((axes[0], axes[1]), (axes[1], axes[0])):
        m_sl = (m_bay & (np.abs(N[:, v_idx]) < 0.05)
                & (np.abs(N[:, axis]) > 0.2) & (np.abs(N[:, u_idx]) > 0.2))
        if not np.any(m_sl):
            continue
        idxs = np.flatnonzero(m_sl)
        planes = []
        used = np.zeros(len(idxs), dtype=bool)
        for oi in np.argsort(areas[idxs])[::-1]:
            if used[oi]:
                continue
            n0 = N[idxs[oi]]
            d0 = float(T[idxs[oi], 0] @ n0)
            same = ((~used) & (N[idxs] @ n0 > 0.998)
                    & (np.abs(np.einsum("ij,j->i", T[idxs, 0], n0) - d0) < 0.15))
            sub = idxs[same]
            used[same] = True
            tot_a = float(areas[sub].sum())
            if tot_a < 15.0:
                continue
            w = areas[sub]
            n_avg = (N[sub] * w[:, None]).sum(axis=0)
            n_norm = float(np.linalg.norm(n_avg))
            if n_norm < 1e-8:
                continue
            n_avg /= n_norm
            d_avg = float(np.average(T[sub, 0] @ n_avg, weights=w))
            pts = T[sub].reshape(-1, 3)
            planes.append({
                "n": n_avg, "d": d_avg, "area": tot_a,
                "v_lo": float(pts[:, v_idx].min()),
                "v_hi": float(pts[:, v_idx].max()),
            })
        for i in range(len(planes)):
            for j in range(i + 1, len(planes)):
                p1, p2 = planes[i], planes[j]
                if p1["n"][axis] * p2["n"][axis] >= -0.05:
                    continue
                if p1["n"][u_idx] * p2["n"][u_idx] <= 0.05:
                    continue
                if min(p1["v_hi"], p2["v_hi"]) - max(p1["v_lo"], p2["v_lo"]) < 0.5:
                    continue
                M = np.array([
                    [p1["n"][axis], p1["n"][u_idx]],
                    [p2["n"][axis], p2["n"][u_idx]],
                ])
                if abs(float(np.linalg.det(M))) < 1e-4:
                    continue
                apex_a, apex_u = np.linalg.solve(M, np.array([p1["d"], p2["d"]]))
                if not (b0 < apex_a < b1):
                    continue
                u_sign = 1.0 if p1["n"][u_idx] > 0 else -1.0
                pL, pR = (p1, p2) if p1["n"][axis] > 0 else (p2, p1)
                notches.append({
                    "u_idx": u_idx, "v_idx": v_idx, "u_sign": u_sign,
                    "apex": (float(apex_a), float(apex_u)),
                    "u_b0": float((pL["d"] - pL["n"][axis] * b0) / pL["n"][u_idx]),
                    "u_b1": float((pR["d"] - pR["n"][axis] * b1) / pR["n"][u_idx]),
                    "v_lo": min(p1["v_lo"], p2["v_lo"]),
                    "v_hi": max(p1["v_hi"], p2["v_hi"]),
                })
    return notches


def _poly_to_2d_face(ax, level, poly):
    """Build a right-handed planar OCCT Face from a 2D polygon at x_ax == level."""
    from OCP.BRepBuilderAPI import (
        BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakeWire)
    from OCP.gp import gp_Dir, gp_Pln, gp_Pnt

    axes = [j for j in range(3) if j != ax]
    p2 = np.asarray(poly, float)
    if len(p2) < 3:
        return None
    if _signed_poly_area_2d(p2) < 0:
        p2 = p2[::-1]
    pts = []
    for uv in p2:
        p = [0.0, 0.0, 0.0]
        p[ax] = float(level)
        p[axes[0]] = float(uv[0])
        p[axes[1]] = float(uv[1])
        pts.append(gp_Pnt(*p))
    clean = [pts[0]]
    for pt in pts[1:]:
        if pt.Distance(clean[-1]) > 1e-5:
            clean.append(pt)
    if len(clean) >= 3 and clean[-1].Distance(clean[0]) <= 1e-5:
        clean.pop()
    if len(clean) < 3:
        return None
    wb = BRepBuilderAPI_MakeWire()
    for i in range(len(clean)):
        p0, p1 = clean[i], clean[(i + 1) % len(clean)]
        if p0.Distance(p1) > 1e-6:
            wb.Add(BRepBuilderAPI_MakeEdge(p0, p1).Edge())
    if not wb.IsDone():
        return None
    nvec = [0.0, 0.0, 0.0]
    # e_{axes[0]} x e_{axes[1]} points along -e_1 for ax == 1, +e_ax otherwise
    nvec[ax] = -1.0 if ax == 1 else 1.0
    pln = gp_Pln(
        gp_Pnt(*(float(level) if j == ax else 0.0 for j in range(3))),
        gp_Dir(*nvec))
    fb = BRepBuilderAPI_MakeFace(pln, wb.Wire(), True)
    return fb.Face() if fb.IsDone() else None


def _extract_face_outer_poly(face, ax):
    """Extract the largest-area 2D wire polygon from an OCCT planar Face."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepTools import BRepTools_WireExplorer
    from OCP.TopAbs import TopAbs_WIRE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    axes = [j for j in range(3) if j != ax]
    face_t = TopoDS.Face_s(face)
    exp = TopExp_Explorer(face_t, TopAbs_WIRE)
    best_pts, best_area = None, -1.0
    while exp.More():
        w = TopoDS.Wire_s(exp.Current())
        wexp = BRepTools_WireExplorer(w, face_t)
        pts = []
        while wexp.More():
            p = BRep_Tool.Pnt_s(wexp.CurrentVertex())
            coords = [p.X(), p.Y(), p.Z()]
            pts.append([coords[axes[0]], coords[axes[1]]])
            wexp.Next()
        if len(pts) >= 3:
            arr = np.asarray(pts, float)
            a = abs(_signed_poly_area_2d(arr))
            if a > best_area:
                best_area, best_pts = a, arr
        exp.Next()
    return best_pts, best_area


def _refine_interior_pocket_loop(base_sol, base_T, T, ax, level, open_level,
                                 lp, lp_area, seed, tol):
    """Refine a blind pocket's flat floor loop using a 2D slice just past
    any floor-wall fillet so filleted floors do not under-cut the pocket walls
    and open-edged pockets clear slanted outer boundaries without sliver roofs."""
    import cadquery as cq
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Common, BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
    from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp_Explorer

    axes = [j for j in range(3) if j != ax]
    depth = abs(open_level - level)
    sign = 1.0 if open_level > level else -1.0
    t_loops, b_loops, h_slice = [], [], None
    for d_try in (min(1.05, 0.45 * depth), min(1.25, 0.35 * depth),
                  0.53 * depth, 0.41 * depth):
        h_try = level + sign * d_try
        tl = _section_loops_2d(T, ax, h_try, tol)
        bl = _section_loops_2d(base_T, ax, h_try, tol)
        if tl and bl:
            t_loops, b_loops, h_slice = tl, bl, h_try
            break
    if h_slice is None:
        return None

    pmin, pmax = lp.min(axis=0), lp.max(axis=0)
    pad = min(2.0, max(1.2, 0.25 * float(min(pmax[0] - pmin[0], pmax[1] - pmin[1]))))
    box_poly = np.array([
        [pmin[0] - pad, pmin[1] - pad],
        [pmax[0] + pad, pmin[1] - pad],
        [pmax[0] + pad, pmax[1] + pad],
        [pmin[0] - pad, pmax[1] + pad],
    ])
    box_face = _poly_to_2d_face(ax, h_slice, box_poly)
    if box_face is None:
        return None

    base_slice = None
    for ba, blp in b_loops:
        if ba < 1.0:
            continue
        if blp[:, 0].max() < pmin[0] - pad or blp[:, 0].min() > pmax[0] + pad:
            continue
        if blp[:, 1].max() < pmin[1] - pad or blp[:, 1].min() > pmax[1] + pad:
            continue
        bf = _poly_to_2d_face(ax, h_slice, _simplify_collinear_2d(blp, tol=min(tol, 1e-3)))
        if bf is None:
            continue
        cm = BRepAlgoAPI_Common(box_face, bf)
        cm.Build()
        if cm.IsDone():
            if base_slice is None:
                base_slice = cm.Shape()
            else:
                fu = BRepAlgoAPI_Fuse(base_slice, cm.Shape())
                fu.Build()
                if fu.IsDone():
                    base_slice = fu.Shape()
    if base_slice is None:
        return None

    void_shape = base_slice
    for ta, tlp in t_loops:
        if ta < 1.0:
            continue
        if tlp[:, 0].max() < pmin[0] - pad or tlp[:, 0].min() > pmax[0] + pad:
            continue
        if tlp[:, 1].max() < pmin[1] - pad or tlp[:, 1].min() > pmax[1] + pad:
            continue
        tf = _poly_to_2d_face(ax, h_slice, _simplify_collinear_2d(tlp, tol=min(tol, 1e-3)))
        if tf is None:
            continue
        cut = BRepAlgoAPI_Cut(void_shape, tf)
        cut.Build()
        if cut.IsDone():
            void_shape = cut.Shape()

    lp_face = _poly_to_2d_face(ax, h_slice, _simplify_collinear_2d(lp, tol=min(tol, 1e-3)))
    if lp_face is not None:
        fu = BRepAlgoAPI_Fuse(void_shape, lp_face)
        fu.Build()
        if fu.IsDone():
            usd = ShapeUpgrade_UnifySameDomain(fu.Shape(), True, True, False)
            usd.Build()
            void_shape = usd.Shape()

    exp = TopExp_Explorer(void_shape, TopAbs_FACE)
    best_poly, best_area = None, 0.0
    while exp.More():
        poly, f_area = _extract_face_outer_poly(exp.Current(), ax)
        if poly is not None and f_area >= lp_area * 0.95:
            ins, _ = _polygon_relation_2d(seed[None, :], poly, 0.05)
            if bool(ins[0]):
                if best_poly is None or f_area < best_area:
                    best_poly, best_area = poly, f_area
        exp.Next()
    if best_poly is None:
        return None

    out_poly = best_poly.copy()
    if _signed_poly_area_2d(out_poly) < 0:
        out_poly = out_poly[::-1].copy()
    ext_shape = _poly_to_2d_face(ax, h_slice, out_poly)
    added_ext = False
    if ext_shape is not None:
        n_p = len(out_poly)
        for i in range(n_p):
            a, b = out_poly[i], out_poly[(i + 1) % n_p]
            e = b - a
            el = float(np.linalg.norm(e))
            if el < 0.05:
                continue
            n_out = np.array([e[1], -e[0]]) / el
            mid = 0.5 * (a + b) + 0.15 * n_out
            pt3 = [0.0, 0.0, 0.0]
            pt3[ax] = float(h_slice)
            pt3[axes[0]] = float(mid[0])
            pt3[axes[1]] = float(mid[1])
            if not base_sol.isInside(cq.Vector(*pt3), 1e-5):
                p_dist = abs(h_slice - level) + 0.35
                pt3_lvl = list(pt3)
                pt3_lvl[ax] = float(level + sign * 0.1)
                if not base_sol.isInside(cq.Vector(*pt3_lvl), 1e-5):
                    p_dist = 0.35
                rect = np.array([
                    a - 0.05 * n_out,
                    b - 0.05 * n_out,
                    b + p_dist * n_out,
                    a + p_dist * n_out,
                ])
                rf = _poly_to_2d_face(ax, h_slice, rect)
                if rf is not None:
                    fu = BRepAlgoAPI_Fuse(ext_shape, rf)
                    fu.Build()
                    if fu.IsDone():
                        ext_shape = fu.Shape()
                        added_ext = True
    if added_ext:
        usd2 = ShapeUpgrade_UnifySameDomain(ext_shape, True, True, False)
        usd2.Build()
        exp2 = TopExp_Explorer(usd2.Shape(), TopAbs_FACE)
        while exp2.More():
            poly2, a2 = _extract_face_outer_poly(exp2.Current(), ax)
            if poly2 is not None and a2 >= best_area * 0.95:
                ins2, _ = _polygon_relation_2d(seed[None, :], poly2, 0.05)
                if bool(ins2[0]):
                    return poly2
            exp2.Next()
    if best_area <= lp_area * 1.02 and not added_ext:
        return None
    return out_poly



def _rdp_closed_2d(poly, tol):
    """Douglas-Peucker simplification of a closed 2D polygon."""
    p = np.asarray(poly, float)
    if len(p) <= 4 or tol <= 0:
        return p

    def dp(a):
        if len(a) <= 2:
            return list(range(len(a)))
        e = a[-1] - a[0]
        ll = float(np.dot(e, e))
        if ll < 1e-18:
            d = np.linalg.norm(a - a[0], axis=1)
        else:
            t = np.clip(((a - a[0]) @ e) / ll, 0.0, 1.0)
            d = np.linalg.norm(a - (a[0] + t[:, None] * e), axis=1)
        i = int(np.argmax(d))
        if d[i] <= tol:
            return [0, len(a) - 1]
        return dp(a[:i + 1])[:-1] + [i + j for j in dp(a[i:])]

    j = int(np.argmax(np.linalg.norm(p - p[0], axis=1)))
    idx = dp(p[:j + 1])[:-1] + [j + k for k in dp(np.vstack([p[j:], p[:1]]))][:-1]
    return p[idx]


def _drop_polygon_needles(poly, width=0.25, min_tip=0.25):
    """Compatibility alias for the shared contour needle removal."""
    return strip_needles(poly, width=width, min_tip=min_tip)


def _simplified_refined_pocket_loops(poly):
    """Fallback outlines of a refined pocket profile that keep its shape
    but drop tessellation needles that can change Euler characteristic."""
    base = _simplify_collinear_2d(poly, tol=1e-3)
    out = []
    seen = set()

    def add(q):
        q = np.asarray(q, float)
        if len(q) < 3:
            return
        key = (len(q), round(float(abs(_signed_poly_area_2d(q))), 3))
        if key in seen:
            return
        seen.add(key)
        out.append(q)

    cleaned = _drop_polygon_needles(base)
    add(cleaned)
    for tol in (0.05, 0.12, 0.25):
        simp = _rdp_closed_2d(base, tol)
        add(simp)
        add(_drop_polygon_needles(simp))
    return out


@dedupe_rejection_logs
def _cut_interior_blind_pockets(base, faces, comp_fids, bbox, bay_axis,
                                outer_area, bay_wall_levels):
    """Cut blind pockets whose planar floors open onto interior walls of a
    multi-bay solid (for example back-wall slots and divider-wall recesses)."""
    import cadquery as cq
    from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain
    import fidelity
    from reconstruct import check_manifold

    data = _component_triangles(faces, comp_fids)
    if data is None:
        return base, 0
    T, N = data
    lo = np.asarray(bbox[:3], float)
    hi = np.asarray(bbox[3:], float)
    dims = hi - lo
    tol = max(1e-3, 2e-5 * float(dims.max()))
    axial_tol = max(tol * 10.0, 0.05)
    source_vol = abs(float(np.einsum(
        "ij,ij->i", T[:, 0] - lo,
        np.cross(T[:, 1] - lo, T[:, 2] - lo)).sum()) / 6.0)
    areas = 0.5 * np.linalg.norm(
        np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0]), axis=1)

    try:
        base_body = fidelity._solid_body(base)
        base_euler = base_body["euler"]
        base_T = base_body["v"][base_body["f"]]
    except Exception:
        base_euler = None
        base_T = None

    n_cut = 0
    for ax in range(3):
        axes = [j for j in range(3) if j != ax]
        max_depth = 0.5 * float(dims[ax])
        for sign in (-1.0, 1.0):
            mask = N[:, ax] * sign > 0.999
            if not np.any(mask):
                continue
            idxs = np.flatnonzero(mask)
            vals = T[idxs, :, ax].mean(axis=1)
            ar = areas[idxs]
            keep = (vals > lo[ax] + 0.1) & (vals < hi[ax] - 0.1)
            idxs, vals, ar = idxs[keep], vals[keep], ar[keep]
            if len(vals) == 0:
                continue
            order = np.argsort(vals)
            clusters = []
            for k in order:
                v, a, fid = float(vals[k]), float(ar[k]), int(idxs[k])
                if clusters and abs(v - clusters[-1][0]) <= axial_tol:
                    cv, ca, cids = clusters[-1]
                    cids.append(fid)
                    clusters[-1] = ((cv * ca + v * a) / (ca + a), ca + a, cids)
                else:
                    clusters.append((v, a, [fid]))
            for level, total_a, cids in clusters:
                if total_a < 10.0 or total_a >= 0.5 * outer_area:
                    continue
                if ax == bay_axis and any(abs(level - wl) <= 0.15 for wl in bay_wall_levels):
                    continue
                sub_2d = T[cids][:, :, axes]
                cc_loops = _extract_planar_cc_loops(sub_2d, dec=4)
                for lp_area, lp, seed in cc_loops:
                    if lp_area < 10.0 or lp_area >= 0.5 * outer_area:
                        continue
                    # Verify solid exists behind floor and unremoved material exists in front
                    p_behind = np.zeros(3)
                    p_behind[axes] = seed
                    p_behind[ax] = level - sign * 0.25
                    p_front = np.zeros(3)
                    p_front[axes] = seed
                    p_front[ax] = level + sign * 0.25
                    if not (base.isInside(cq.Vector(*[float(x) for x in p_behind]), 1e-6)
                            and base.isInside(cq.Vector(*[float(x) for x in p_front]), 1e-6)):
                        continue
                    # Fast axis-aligned forward ray check against source mesh:
                    # find nearest triangle hit strictly in front of floor (+sign).
                    su, sv = float(seed[0]), float(seed[1])
                    t2 = T[:, :, axes]
                    cand_m = (
                        (t2[:, :, 0].min(axis=1) <= su)
                        & (t2[:, :, 0].max(axis=1) >= su)
                        & (t2[:, :, 1].min(axis=1) <= sv)
                        & (t2[:, :, 1].max(axis=1) >= sv)
                    )
                    mesh_hit_d = None
                    if np.any(cand_m):
                        c_idx = np.flatnonzero(cand_m)
                        ct2 = t2[c_idx]
                        a0 = ct2[:, 0]
                        v0 = ct2[:, 1] - a0
                        v1 = ct2[:, 2] - a0
                        vp = np.array([su, sv]) - a0
                        denom = v0[:, 0] * v1[:, 1] - v0[:, 1] * v1[:, 0]
                        ok_d = np.abs(denom) > 1e-12
                        if np.any(ok_d):
                            c_idx = c_idx[ok_d]
                            v0, v1, vp, denom = v0[ok_d], v1[ok_d], vp[ok_d], denom[ok_d]
                            b1 = (vp[:, 0] * v1[:, 1] - vp[:, 1] * v1[:, 0]) / denom
                            b2 = (v0[:, 0] * vp[:, 1] - v0[:, 1] * vp[:, 0]) / denom
                            in_t = (b1 >= -1e-6) & (b2 >= -1e-6) & (b1 + b2 <= 1.0 + 1e-6)
                            if np.any(in_t):
                                hi_idx = c_idx[in_t]
                                b1, b2 = b1[in_t], b2[in_t]
                                z_t = T[hi_idx, :, ax]
                                z_h = (1.0 - b1 - b2) * z_t[:, 0] + b1 * z_t[:, 1] + b2 * z_t[:, 2]
                                dists = sign * (z_h - level)
                                fwd = dists[dists > 0.1]
                                if len(fwd):
                                    mesh_hit_d = float(fwd.min())
                    search_lim = max_depth
                    if mesh_hit_d is not None:
                        search_lim = min(search_lim, mesh_hit_d + 0.1)
                    if search_lim < 0.3:
                        continue
                    # Exponential march + binary search for exposed opening face
                    d_in, d_out = 0.25, None
                    d = 0.5
                    while d <= search_lim:
                        pt = np.zeros(3)
                        pt[axes] = seed
                        pt[ax] = level + sign * d
                        if not base.isInside(cq.Vector(*[float(x) for x in pt]), 1e-6):
                            d_out = d
                            break
                        d_in = d
                        d = min(search_lim + 1.0, d * 2.0) if d < search_lim else search_lim + 1.0
                    if d_out is None:
                        pt = np.zeros(3)
                        pt[axes] = seed
                        pt[ax] = level + sign * search_lim
                        if not base.isInside(cq.Vector(*[float(x) for x in pt]), 1e-6):
                            d_out = search_lim
                        else:
                            continue
                    for _ in range(9):
                        dm = 0.5 * (d_in + d_out)
                        pt = np.zeros(3)
                        pt[axes] = seed
                        pt[ax] = level + sign * dm
                        if base.isInside(cq.Vector(*[float(x) for x in pt]), 1e-6):
                            d_in = dm
                        else:
                            d_out = dm
                    if mesh_hit_d is not None and mesh_hit_d < d_out - 0.15:
                        continue
                    open_level = level + sign * d_out
                    lo_c, hi_c = min(level, open_level), max(level, open_level)
                    if hi_c - lo_c < 0.2:
                        continue
                    lo_v, hi_v = lo_c, hi_c
                    if sign > 0:
                        hi_v += 0.5
                    else:
                        lo_v -= 0.5
                    cand_lps = [lp]
                    if base_T is not None:
                        try:
                            lp_mid = _refine_interior_pocket_loop(
                                base, base_T, T, ax, level, open_level,
                                lp, lp_area, seed, tol)
                            if lp_mid is not None:
                                mid_a = abs(_signed_poly_area_2d(lp_mid))
                                if lp_area * 0.95 < mid_a < lp_area * 2.5:
                                    cand_lps = [lp_mid, lp]
                        except Exception:
                            pass
                    did_cut = False
                    trial_lps = list(cand_lps)
                    refined_used = len(cand_lps) > 1 and cand_lps[0] is not lp
                    if refined_used:
                        # If the dense mid-depth profile is rejected (often an
                        # Euler change from tessellation needles), retry a
                        # simplified copy of that same profile before the
                        # original floor loop.
                        trial_lps = [cand_lps[0]]
                        trial_lps.extend(_simplified_refined_pocket_loops(cand_lps[0]))
                        trial_lps.append(cand_lps[-1])
                    for use_lp in trial_lps:
                        lp_s = _simplify_collinear_2d(use_lp, tol=min(tol, 1e-3))
                        lp_s = clean_loop(lp_s)
                        for try_arcs in (True, False):
                            try:
                                tool = (_arc_contour_solid(ax, lo_v, hi_v, lp_s)
                                        if try_arcs else None)
                                if tool is None:
                                    tool = build_planar_hole_tool(
                                        ax, lo_v, hi_v, lp_s, eps=0.0)
                                cand = base.cut(tool, tol=FUZZ_TOL)
                                sols = cand.Solids()
                                if len(sols) != 1:
                                    if len(sols) > 1:
                                        log_rejected_cut(axis=ax, level=level, poly=lp_s,
                                                         base=base, cand=cand,
                                                         euler_before=base_euler,
                                                         solids=len(sols))
                                    continue
                                cand = sols[0]
                                after = float(cand.Volume())
                                if (not cand.isValid() or check_manifold(cand) != 0
                                        or after >= float(base.Volume()) - 1.0
                                        or after < source_vol * 0.98):
                                    continue
                                body = fidelity._solid_body(cand)
                                if base_euler is not None and body["euler"] != base_euler:
                                    log_rejected_cut(axis=ax, level=level, poly=lp_s,
                                                     euler_before=base_euler,
                                                     euler_after=body["euler"])
                                    continue
                                base = cand
                                n_cut += 1
                                did_cut = True
                                break
                            except Exception:
                                continue
                        if did_cut:
                            break
    if n_cut:
        try:
            usd = ShapeUpgrade_UnifySameDomain(base.wrapped, True, True, True)
            usd.Build()
            u_sols = cq.Shape(usd.Shape()).Solids()
            if len(u_sols) == 1:
                u0 = u_sols[0]
                if (u0.isValid() and check_manifold(u0) == 0
                        and (base_euler is None
                             or fidelity._solid_body(u0)["euler"] == base_euler)):
                    base = u0
        except Exception:
            pass
        print(f"  interior blind pockets cut: {n_cut} -> vol={base.Volume():.2f}")
    return base, n_cut



def _outer_contour_base(base, faces, comp_fids, bbox, fillets=None,
                        concave_fillets=None, return_cap=False, mid_section_fallback=True):
    """Extrude a non-rectangular cap outline that encloses the whole component.

    Returns (solid, axis or None, baked_fillet_ids), or with return_cap=True
    (solid, axis or None, baked_fillet_ids, protruding_cap_poly or None).
    Existing rectangular-style components return base unchanged.
    """
    from reconstruct import check_manifold
    def _ret(sol, ax, baked, cap=None):
        return (sol, ax, baked, cap) if return_cap else (sol, ax, baked)

    data = _component_triangles(faces, comp_fids)
    if data is None:
        return _ret(base, None, set())
    T, N = data
    lo = np.asarray(bbox[:3], float)
    hi = np.asarray(bbox[3:], float)
    dims = hi - lo
    if np.any(dims <= 1e-6):
        return _ret(base, None, set())
    tol = max(1e-3, 2e-5 * float(dims.max()))
    V = np.unique(T.reshape(-1, 3), axis=0)
    candidates = []
    for axis in range(3):
        axes = [j for j in range(3) if j != axis]
        axial_tol = max(tol * 10.0, 0.05)
        has_other_axis_fillets = any(
            abs(float(unit(pt["axis"])[axis])) < 0.999
            for pt in (fillets or []))

        def _is_full_height_parallel(pt):
            a = unit(pt["axis"])
            if abs(float(a[axis])) < 0.999 or "angle_start_deg" not in pt:
                return False
            span = float(pt.get("angle_span_deg", 0.0))
            if span <= 1.0 or span >= 300.0:
                return False
            t0, t1 = (float(x) for x in pt["axial_span"])
            p0 = float(np.asarray(pt["point"], float)[axis])
            z0 = p0 + float(a[axis]) * t0
            z1 = p0 + float(a[axis]) * t1
            zlo, zhi = (z0, z1) if z0 <= z1 else (z1, z0)
            return (abs(zlo - float(lo[axis])) <= axial_tol
                    and abs(zhi - float(hi[axis])) <= axial_tol)

        bake_patches = []
        restore_fillets = []
        for pt in (fillets or []):
            is_90 = abs(float(pt.get("angle_span_deg", 0.0)) - 90.0) <= 0.5
            if _is_full_height_parallel(pt) and (not is_90 or not has_other_axis_fillets):
                bake_patches.append(pt)
            else:
                restore_fillets.append(pt)
        for pt in (concave_fillets or []):
            if _is_full_height_parallel(pt):
                bake_patches.append(pt)

        caps = []
        for side in (0, 1):
            val = lo[axis] if side == 0 else hi[axis]
            sign = -1.0 if side == 0 else 1.0
            mask = ((N[:, axis] * sign > 0.999)
                    & np.all(np.abs(T[:, :, axis] - val) <= tol, axis=1))
            if not np.any(mask):
                continue
            loops = _corner_cap_loops(T[mask][:, :, axes])
            if not loops:
                continue
            p = (_restore_contour_fillets(loops[0], axis, restore_fillets, tol)
                 if restore_fillets else np.asarray(loops[0], float))
            if len(p) < 3 or _contour_is_rectangular_style(p, lo[axes], hi[axes], tol):
                continue
            caps.append((side, p))
        if not caps:
            continue
        # Prefer the larger outline when the opposite cap is inset by fillets.
        caps.sort(key=lambda item: -_poly_area_2d(item[1]))
        C_all = T.mean(axis=1)
        for side, p in caps:
            contained, _ = _polygon_relation_2d(V[:, axes], p, max(tol, 0.005))
            c_cont, _ = _polygon_relation_2d(C_all[:, axes], p, max(tol, 0.005))
            all_contained = bool(np.all(contained) and np.all(c_cont))
            matching = False
            for other_side, other in caps:
                if other_side == side:
                    continue
                _, b0 = _polygon_relation_2d(p, other, max(tol, 0.005))
                _, b1 = _polygon_relation_2d(other, p, max(tol, 0.005))
                if np.all(b0) and np.all(b1):
                    matching = True
            p_lo = p.min(axis=0)
            p_hi = p.max(axis=0)
            spans_bbox = not (
                np.any(p_lo > lo[axes] + axial_tol)
                or np.any(p_hi < hi[axes] - axial_tol)
            )
            protrusion_ok = matching and spans_bbox
            if not all_contained:
                # Allow localized additive interior protrusions (e.g., ribs
                # inside an extruded bracket) only when both end caps match,
                # every protruding vertex lies strictly in the axial interior,
                # and the cap outline spans the component's 2D bounding box
                # (excluding stepped solids, bossed plates, and outer flanges).
                if not protrusion_ok:
                    continue
                out_pts = []
                if not np.all(contained):
                    out_pts.append(V[~contained])
                if not np.all(c_cont):
                    out_pts.append(C_all[~c_cont])
                z_out = np.vstack(out_pts)[:, axis]
                if (np.any(z_out <= lo[axis] + tol)
                        or np.any(z_out >= hi[axis] - tol)):
                    continue
            area = _poly_area_2d(p)
            candidates.append(
                (int(all_contained), int(matching), area, axis, p,
                 bake_patches, not protrusion_ok))
            break
    def _fallback():
        if mid_section_fallback:
            try:
                fallback = _mid_section_contour_base(
                    base, faces, T, N, bbox, fillets, concave_fillets)
                if fallback is not None:
                    return _ret(*fallback)
            except Exception as exc:
                print(f"  mid-height outer contour skipped: {exc}")
            try:
                fallback = _near_cap_contour_base(base, T, N, bbox)
                if fallback is not None:
                    return _ret(*fallback)
            except Exception as exc:
                print(f"  near-cap outer contour skipped: {exc}")
        return _ret(base, None, set())

    if not candidates:
        return _fallback()
    candidates.sort(key=lambda c: (-c[0], -c[1], -c[2]))
    source_vol = abs(float(np.einsum(
        "ij,ij->i", T[:, 0] - lo,
        np.cross(T[:, 1] - lo, T[:, 2] - lo)).sum()) / 6.0)
    base_vol = float(base.Volume())
    PROTRUSION_MAX_VOL_FRAC = 0.20

    def _vol_ok(vol, strict):
        if vol >= base_vol - max(1e-6, 1e-6 * base_vol):
            return False
        if strict:
            return vol >= source_vol - max(0.01, 0.002 * source_vol)
        return (vol >= (1.0 - PROTRUSION_MAX_VOL_FRAC) * source_vol
                and abs(vol - source_vol) < abs(base_vol - source_vol))

    for all_cont, _, _, axis, p, bake_patches, strict in candidates:
        try:
            baked_ids = set()
            cand = None
            if bake_patches:
                cand, baked_ids = _extrude_contour_with_arcs(
                    axis, float(lo[axis]), float(hi[axis]), p,
                    bake_patches, tol)
                if cand is not None:
                    vol = float(cand.Volume())
                    if (not cand.isValid() or check_manifold(cand) != 0
                            or not _vol_ok(vol, strict)):
                        cand = None
                        baked_ids = set()
            if cand is None:
                cand = build_planar_hole_tool(axis, float(lo[axis]), float(hi[axis]),
                                              p, eps=0.0)
                solids = cand.Solids()
                if len(solids) != 1:
                    continue
                cand = solids[0]
                vol = float(cand.Volume())
                if (not cand.isValid() or check_manifold(cand) != 0
                        or not _vol_ok(vol, strict)):
                    continue
            if baked_ids and _med_level(_skip_fillets_level.get()):
                cand, _remaining, n_sharp = _med_sharpen_outer_contour(
                    cand, axis, float(lo[axis]), float(hi[axis]), p,
                    bake_patches, baked_ids, tol)
                if n_sharp:
                    counter = _med_contour_rounds.get()
                    if counter is not None:
                        counter.append(n_sharp)
            return _ret(cand, axis, baked_ids, None if all_cont else p)
        except Exception as exc:
            print(f"  outer contour candidate skipped: {exc}")
    return _fallback()

def _clip_poly_halfspace_2d(poly, n2, d):
    """Clip a 2D polygon to the half-space n2 . x <= d."""
    if len(poly) < 3:
        return np.empty((0, 2))
    out = []
    prev = poly[-1]
    pin = float(np.dot(prev, n2)) <= d + 1e-9
    for cur in poly:
        cin = float(np.dot(cur, n2)) <= d + 1e-9
        if cin != pin:
            dp = float(np.dot(prev, n2)) - d
            dc = float(np.dot(cur, n2)) - d
            denom = dp - dc
            if abs(denom) > 1e-12:
                t = dp / denom
                out.append(prev + t * (cur - prev))
        if cin:
            out.append(cur)
        prev, pin = cur, cin
    dedup = []
    for pt in out:
        if not dedup or float(np.linalg.norm(pt - dedup[-1])) > 1e-6:
            dedup.append(pt)
    if len(dedup) >= 2 and float(np.linalg.norm(dedup[0] - dedup[-1])) <= 1e-6:
        dedup.pop()
    return np.asarray(dedup, float) if len(dedup) >= 3 else np.empty((0, 2))


def _convex_hull_2d(pts):
    """Monotone-chain 2D convex hull."""
    pts = np.unique(np.round(pts, 6), axis=0)
    if len(pts) < 3:
        return pts
    pts = pts[np.lexsort((pts[:, 1], pts[:, 0]))]

    def _cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lower = []
    for p in pts:
        while len(lower) >= 2 and _cross(lower[-2], lower[-1], p) <= 1e-9:
            lower.pop()
        lower.append(p)
    upper = []
    for p in reversed(pts):
        while len(upper) >= 2 and _cross(upper[-2], upper[-1], p) <= 1e-9:
            upper.pop()
        upper.append(p)
    return np.asarray(lower[:-1] + upper[:-1], float)


def _face_normal_at_edge_param(face, edge, u):
    """Outward unit normal of an OCCT face evaluated at parameter u on edge."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepAdaptor import BRepAdaptor_Curve2d
    from OCP.GeomLProp import GeomLProp_SLProps
    from OCP.TopAbs import TopAbs_REVERSED

    c2d = BRepAdaptor_Curve2d(edge, face)
    uv = c2d.Value(u)
    surf = BRep_Tool.Surface_s(face)
    props = GeomLProp_SLProps(surf, uv.X(), uv.Y(), 1, 1e-7)
    if not props.IsNormalDefined():
        return None
    n = props.Normal()
    v = np.array([n.X(), n.Y(), n.Z()], float)
    if face.Orientation() == TopAbs_REVERSED:
        v = -v
    nv = float(np.linalg.norm(v))
    return v / nv if nv > 1e-12 else None


def _ray_mesh_hit(origin, direction, T, N):
    """Bidirectional Moller-Trumbore ray-triangle hit returning (signed_s, idx)
    with smallest |s| whose triangle normal faces the ray (|n . d| > 0.3)."""
    v0 = T[:, 0]
    e1 = T[:, 1] - v0
    e2 = T[:, 2] - v0
    d = direction
    h = np.cross(d, e2)
    a = np.einsum("ij,ij->i", e1, h)
    valid = np.abs(a) > 1e-9
    if not np.any(valid):
        return None, None
    idx = np.flatnonzero(valid)
    f = 1.0 / a[idx]
    s = origin - v0[idx]
    u = f * np.einsum("ij,ij->i", s, h[idx])
    m = (u >= -1e-4) & (u <= 1.0 + 1e-4)
    if not np.any(m):
        return None, None
    idx, f, s, u = idx[m], f[m], s[m], u[m]
    q = np.cross(s, e1[idx])
    v = f * np.einsum("ij,j->i", q, d)
    m2 = (v >= -1e-4) & (u + v <= 1.0 + 1e-4)
    if not np.any(m2):
        return None, None
    idx, f, q = idx[m2], f[m2], q[m2]
    t = f * np.einsum("ij,ij->i", e2[idx], q)
    nd = np.abs(N[idx] @ d)
    m3 = nd > 0.3
    if not np.any(m3):
        return None, None
    idx, t = idx[m3], t[m3]
    best = int(np.argmin(np.abs(t)))
    return float(t[best]), int(idx[best])


def _classify_rib_edge(edge, f1, f2, Tc, Nc):
    """Classify a sharp rib edge against local rib mesh triangles.

    Returns (kind, size) where kind is None (sharp), 'chamfer' (equal distance
    d), or 'fillet' (radius R).
    """
    import math
    from OCP.BRepAdaptor import BRepAdaptor_Curve

    c = BRepAdaptor_Curve(edge)
    u0, u1 = c.FirstParameter(), c.LastParameter()
    cents = Tc.mean(axis=1)
    samples = []
    for frac in (0.35, 0.5, 0.65):
        u = u0 + frac * (u1 - u0)
        p = c.Value(u)
        pm = np.array([p.X(), p.Y(), p.Z()], float)
        n1 = _face_normal_at_edge_param(f1, edge, u)
        n2 = _face_normal_at_edge_param(f2, edge, u)
        if n1 is None or n2 is None:
            continue
        dot = float(np.clip(np.dot(n1, n2), -1.0, 1.0))
        if abs(dot) > 0.999:
            continue
        b = n1 + n2
        bn = float(np.linalg.norm(b))
        if bn < 1e-6:
            continue
        b = b / bn
        phi = math.acos(dot)
        s, tid = _ray_mesh_hit(pm, b, Tc, Nc)
        if s is None or abs(s) < 0.08:
            samples.append((None, 0.0))
            continue
        delta = abs(s)
        hit_pt = pm + s * b
        d2 = np.linalg.norm(cents - hit_pt, axis=1)
        not_f1 = (Nc @ n1) < 0.995
        not_f2 = (Nc @ n2) < 0.995
        between = (Nc @ b) > max(0.5, math.cos(phi / 2.0) - 0.05)
        local = (d2 < max(1.8 * delta, 1.0)) & not_f1 & not_f2 & between
        if np.any(local):
            ln = Nc[local]
        else:
            near = (d2 < max(2.5 * delta, 1.5)) & not_f1 & not_f2 & between
            ln = Nc[near] if np.any(near) else Nc[[tid]]
        u_perp = n1 - n2
        un = float(np.linalg.norm(u_perp))
        if un < 1e-9:
            continue
        u_perp = u_perp / un
        # Measure normal variation in the cross-section plane (b, u_perp):
        # flat or conical chamfers have constant n . u_perp (~0), while
        # cylindrical/toroidal fillets sweep from -sin(phi/2) to +sin(phi/2).
        perp_spread = float(np.ptp(ln @ u_perp)) if len(ln) > 1 else 0.0
        if perp_spread > 0.15:
            denom = (1.0 / math.cos(phi / 2.0)) - 1.0
            if denom > 1e-4:
                samples.append(("fillet", delta / denom))
        else:
            denom = math.sin(phi / 2.0)
            if denom > 1e-4:
                samples.append(("chamfer", delta / denom))
    if not samples:
        return None, 0.0
    kinds = [x[0] for x in samples if x[0] is not None]
    if len(kinds) < 2:
        return None, 0.0
    kind = max(set(kinds), key=kinds.count)
    vals = [x[1] for x in samples if x[0] == kind]
    return kind, float(np.median(vals))


def _equalize_blend_sizes(items, rel_tol=0.03, abs_tol=0.05):
    """Equalize nearly-identical chamfer/fillet sizes so C1-tangent edges
    receive exact matching parameters despite STL chordal sag."""
    if len(items) <= 1:
        return items
    vals = [x[0] for x in items]
    order = np.argsort(vals)
    clusters = []
    for idx in order:
        v = vals[idx]
        placed = False
        for cl in clusters:
            ref = cl[0][0]
            if abs(v - ref) <= max(abs_tol, rel_tol * ref):
                cl.append((v, idx))
                placed = True
                break
        if not placed:
            clusters.append([(v, idx)])
    new_vals = list(vals)
    for cl in clusters:
        med = float(np.median([x[0] for x in cl]))
        for _, idx in cl:
            new_vals[idx] = med
    return [(new_vals[i],) + items[i][1:] for i in range(len(items))]


def _cluster_vertical_planes(Tc, Nc, Ac, axis, axes):
    """Cluster triangles with normals nearly perpendicular to `axis` into
    planar groups sorted by descending area."""
    vm = np.abs(Nc[:, axis]) < 0.05
    if not np.any(vm):
        return vm, []
    v_ids = np.flatnonzero(vm)
    v_clusters = []
    for idx in v_ids:
        n2 = Nc[idx, axes]
        nn = float(np.linalg.norm(n2))
        if nn < 0.9:
            continue
        n2 = n2 / nn
        d = float(np.dot(Tc[idx][:, axes].mean(axis=0), n2))
        placed = False
        for cl in v_clusters:
            if float(np.dot(cl["n"], n2)) > 0.999 and abs(cl["d"] - d) <= 0.05:
                cl["area"] += float(Ac[idx])
                cl["ids"].append(idx)
                placed = True
                break
        if not placed:
            v_clusters.append({"n": n2, "d": d, "area": float(Ac[idx]), "ids": [idx]})
    v_clusters.sort(key=lambda cl: -cl["area"])
    return vm, v_clusters


def _build_rib_prism_poly(Tc, axes, cap_poly, tol_2d, front_planes):
    """Build a 2D convex polygon for a protruding rib/boss extending into
    `cap_poly` and clipped by `front_planes`."""
    Vc_2d = np.unique(np.round(Tc.reshape(-1, 3)[:, axes], 5), axis=0)
    n_avg = np.sum([fp[0] for fp in front_planes], axis=0)
    if float(np.linalg.norm(n_avg)) < 1e-6:
        # Opposite parallel planes cancel; fall back to centroid -> cap_poly direction
        n_avg = np.array([-front_planes[0][0][1], front_planes[0][0][0]])
    n_avg = n_avg / max(float(np.linalg.norm(n_avg)), 1e-9)
    t_avg = np.array([-n_avg[1], n_avg[0]])
    extra = []
    for step in (2.0, 1.0, 0.5):
        for dv in (-step * n_avg, step * n_avg, step * t_avg, -step * t_avg,
                   -step * n_avg + step * t_avg, -step * n_avg - step * t_avg):
            cand_pts = Vc_2d + dv
            c_in, c_bd = _polygon_relation_2d(cand_pts, cap_poly, tol_2d)
            ok_pts = cand_pts[c_in & (~c_bd)]
            if len(ok_pts):
                extra.append(ok_pts)
    all_pts = np.vstack([Vc_2d] + extra) if extra else Vc_2d
    poly = _convex_hull_2d(all_pts)
    for n2, d in front_planes:
        poly = _clip_poly_halfspace_2d(poly, n2, d)
    return poly


def _build_full_round_rib_solid(Tc, Nc, Ac, axis, axes, cap_poly, tol_2d,
                                z_flat, flat_is_bottom, v_clusters):
    """Build an analytic solid for a rib with one flat axial face and a
    180-deg semicircular cylindrical top (or bottom) cap."""
    import cadquery as cq

    if len(v_clusters) < 2:
        return None
    # Find dominant pair of opposite parallel vertical side planes
    side_pair = None
    for i in range(len(v_clusters)):
        for j in range(i + 1, len(v_clusters)):
            if float(np.dot(v_clusters[i]["n"], v_clusters[j]["n"])) < -0.995:
                side_pair = (v_clusters[i], v_clusters[j])
                break
        if side_pair is not None:
            break
    if side_pair is None:
        return None

    c1, c2 = side_pair
    n_side = np.average(Nc[c1["ids"]][:, axes], axis=0, weights=Ac[c1["ids"]])
    n_side = n_side / np.linalg.norm(n_side)
    d1 = float(np.average(
        np.einsum("ijk,k->ij", Tc[c1["ids"]][:, :, axes], n_side).mean(axis=1),
        weights=Ac[c1["ids"]]))
    d2 = float(np.average(
        np.einsum("ijk,k->ij", Tc[c2["ids"]][:, :, axes], -n_side).mean(axis=1),
        weights=Ac[c2["ids"]]))
    thickness = d1 + d2
    if thickness < 0.2:
        return None
    R = 0.5 * thickness
    d_mid = 0.5 * (d1 - d2)

    zs_all = Tc[:, :, axis]
    if flat_is_bottom:
        z_ext = float(zs_all.max())
        z_c = z_ext - R
        if z_c <= z_flat + 0.05:
            return None
        cap_mask = (Nc[:, axis] > 0.1) & (zs_all.mean(axis=1) >= z_c - 0.1)
        z_lo, z_hi = z_flat, z_ext
        prism_lo, prism_hi = z_flat, z_c
    else:
        z_ext = float(zs_all.min())
        z_c = z_ext + R
        if z_c >= z_flat - 0.05:
            return None
        cap_mask = (Nc[:, axis] < -0.1) & (zs_all.mean(axis=1) <= z_c + 0.1)
        z_lo, z_hi = z_ext, z_flat
        prism_lo, prism_hi = z_c, z_flat

    if np.count_nonzero(cap_mask) < 4:
        return None
    cap_pts = Tc[cap_mask].reshape(-1, 3)
    du = cap_pts[:, axes] @ n_side - d_mid
    dz = cap_pts[:, axis] - z_c
    rad_err = np.sqrt(np.mean((np.hypot(du, dz) - R) ** 2))
    if rad_err > max(0.05, 0.02 * R):
        return None

    # Collect clipping planes: both side planes + any orthogonal front plane(s)
    clip_planes = [(n_side, d1), (-n_side, d2)]
    max_va = v_clusters[0]["area"]
    for cl in v_clusters:
        if cl is c1 or cl is c2:
            continue
        if cl["area"] < 0.08 * max_va:
            continue
        if abs(float(np.dot(cl["n"], n_side))) < 0.3:
            cn = np.average(Nc[cl["ids"]][:, axes], axis=0, weights=Ac[cl["ids"]])
            cn = cn / np.linalg.norm(cn)
            cd = float(np.average(
                np.einsum("ijk,k->ij", Tc[cl["ids"]][:, :, axes], cn).mean(axis=1),
                weights=Ac[cl["ids"]]))
            clip_planes.append((cn, cd))

    poly = _build_rib_prism_poly(Tc, axes, cap_poly, tol_2d, clip_planes)
    if len(poly) < 3:
        return None

    dir_2d = np.array([-n_side[1], n_side[0]], float)
    s_vals = poly @ dir_2d
    s_min, s_max = float(s_vals.min()), float(s_vals.max())
    if s_max - s_min < 0.1:
        return None

    prism_tool = build_planar_hole_tool(axis, prism_lo, prism_hi, poly, eps=0.0)
    prism_solids = prism_tool.Solids()
    if len(prism_solids) != 1:
        return None

    p0 = np.zeros(3, float)
    p0[axes[0]] = d_mid * n_side[0] + s_min * dir_2d[0]
    p0[axes[1]] = d_mid * n_side[1] + s_min * dir_2d[1]
    p0[axis] = z_c
    d3 = np.zeros(3, float)
    d3[axes[0]] = dir_2d[0]
    d3[axes[1]] = dir_2d[1]
    cyl = cq.Solid.makeCylinder(
        float(R), float(s_max - s_min),
        cq.Vector(float(p0[0]), float(p0[1]), float(p0[2])),
        cq.Vector(float(d3[0]), float(d3[1]), float(d3[2])),
    )
    rib_sol = _clean_fillet_cut_result(prism_solids[0].fuse(cyl, tol=FUZZ_TOL))
    sols = rib_sol.Solids()
    if len(sols) != 1:
        return None
    return sols[0], z_lo, z_hi


def _build_vertical_cyl_boss_solid(Tc, Nc, Ac, axis, axes, z_bot, z_top, vm,
                                   v_clusters):
    """Build an analytic vertical cylindrical boss when vertical faces fit a
    2D circle rather than planar front walls."""
    import cadquery as cq
    from hinge import angular_extent, circle_fit

    if not np.any(vm):
        return None
    total_va = float(Ac[vm].sum())
    if v_clusters and v_clusters[0]["area"] > 0.35 * total_va:
        # Dominant flat vertical wall -> planar rib/boss, not a circular boss
        return None
    pts_2d = np.unique(np.round(Tc[vm].reshape(-1, 3)[:, axes], 5), axis=0)
    if len(pts_2d) < 8:
        return None
    cu, cv, R, res = circle_fit(pts_2d)
    if not np.isfinite(R) or R < 0.2 or res / R > 2e-3:
        return None
    _, span_deg, _ = angular_extent(
        np.arctan2(pts_2d[:, 1] - cv, pts_2d[:, 0] - cu))
    if span_deg < 90.0:
        return None
    p0 = np.zeros(3, float)
    p0[axes[0]] = cu
    p0[axes[1]] = cv
    p0[axis] = z_bot
    d3 = np.zeros(3, float)
    d3[axis] = 1.0
    return cq.Solid.makeCylinder(
        float(R), float(z_top - z_bot),
        cq.Vector(float(p0[0]), float(p0[1]), float(p0[2])),
        cq.Vector(float(d3[0]), float(d3[1]), float(d3[2])),
    )


def _build_horizontal_cyl_boss_solid(Tc, Nc, Ac, axis, axes, cap_poly, tol_2d,
                                     v_clusters):
    """Build an analytic horizontal cylindrical boss (axis perpendicular to
    `axis`) protruding from a wall with a flat end-cap face."""
    import cadquery as cq
    from hinge import angular_extent, circle_fit, perp_basis

    if not v_clusters:
        return None
    cap_cl = v_clusters[0]
    n_cap_2d = np.average(Nc[cap_cl["ids"]][:, axes], axis=0,
                          weights=Ac[cap_cl["ids"]])
    n_cap_2d = n_cap_2d / np.linalg.norm(n_cap_2d)
    n_cap = np.zeros(3, float)
    n_cap[axes[0]] = n_cap_2d[0]
    n_cap[axes[1]] = n_cap_2d[1]

    cap_mask = np.zeros(len(Tc), dtype=bool)
    cap_mask[cap_cl["ids"]] = True
    side_mask = (~cap_mask) & (np.abs(Nc @ n_cap) < 0.05)
    if np.count_nonzero(side_mask) < 8:
        return None
    side_pts = np.unique(np.round(Tc[side_mask].reshape(-1, 3), 5), axis=0)
    if len(side_pts) < 8:
        return None
    e1, e2 = perp_basis(n_cap)
    mu = side_pts.mean(axis=0)
    u = (side_pts - mu) @ e1
    v = (side_pts - mu) @ e2
    cu, cv, R, res = circle_fit(np.column_stack([u, v]))
    if not np.isfinite(R) or R < 0.2 or res / R > 2e-3:
        return None
    _, span_deg, _ = angular_extent(np.arctan2(v - cv, u - cu))
    if span_deg < 180.0:
        return None

    center = mu + cu * e1 + cv * e2
    d_cap = float(np.average(
        (Tc[cap_cl["ids"]] @ n_cap).mean(axis=1), weights=Ac[cap_cl["ids"]]))
    t_vals = side_pts @ n_cap
    t_min = float(t_vals.min())
    if d_cap <= t_min + 0.1:
        return None
    # Extend cylinder start into cap_poly so the boolean fuse is clean
    c_2d = center[axes]
    c_t = float(center @ n_cap)
    t_start = t_min
    for step in (2.0, 1.0, 0.5):
        cand_2d = c_2d + (t_min - step - c_t) * n_cap_2d
        c_in, c_bd = _polygon_relation_2d(cand_2d.reshape(1, 2), cap_poly, tol_2d)
        if bool(c_in[0]) and not bool(c_bd[0]):
            t_start = t_min - step
            break
    p0 = center + (t_start - c_t) * n_cap
    length = d_cap - t_start
    if length < 0.1:
        return None
    cyl = cq.Solid.makeCylinder(
        float(R), float(length),
        cq.Vector(float(p0[0]), float(p0[1]), float(p0[2])),
        cq.Vector(float(n_cap[0]), float(n_cap[1]), float(n_cap[2])),
    )
    z_lo = float(Tc[:, :, axis].min())
    z_hi = float(Tc[:, :, axis].max())
    return cyl, z_lo, z_hi


def _fuse_interior_ribs(base, faces, comp_fids, bbox, axis, cap_poly):
    """Reconstruct additive interior stiffening ribs protruding from an
    extruded contour base, including analytic chamfers and concave/convex
    fillets on each fused rib's edges."""
    import cadquery as cq
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.BRepFilletAPI import BRepFilletAPI_MakeChamfer, BRepFilletAPI_MakeFillet
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
    from OCP.TopExp import TopExp
    from OCP.TopoDS import TopoDS
    from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape
    from reconstruct import check_manifold

    data = _component_triangles(faces, comp_fids)
    if data is None:
        return base, 0
    T, N = data
    e1 = T[:, 1] - T[:, 0]
    e2 = T[:, 2] - T[:, 0]
    areas = 0.5 * np.linalg.norm(np.cross(e1, e2), axis=1)
    lo = np.asarray(bbox[:3], float)
    hi = np.asarray(bbox[3:], float)
    axes = [j for j in range(3) if j != axis]
    tol = max(1e-3, 2e-5 * float((hi - lo).max()))
    tol_2d = max(tol, 0.01)

    # Identify interior triangles protruding outside cap_poly (vertex or centroid)
    V_flat = T.reshape(-1, 3)
    cont_v, _ = _polygon_relation_2d(V_flat[:, axes], cap_poly, tol_2d)
    tri_v_out = ~np.all(cont_v.reshape(-1, 3), axis=1)
    cents = T.mean(axis=1)
    cont_c, bdry_c = _polygon_relation_2d(cents[:, axes], cap_poly, tol_2d)
    tri_c_out = (~cont_c) & (~bdry_c)
    in_interior = (cents[:, axis] > lo[axis] + tol) & (cents[:, axis] < hi[axis] - tol)
    out_ids = np.flatnonzero((tri_v_out | tri_c_out) & in_interior)
    if len(out_ids) < 4:
        return base, 0

    # Connected components by shared vertices
    flat = T[out_ids].reshape(-1, 3)
    _, inv = np.unique(np.round(flat, 4), axis=0, return_inverse=True)
    tri = np.asarray(inv).reshape(-1, 3)
    vmap = {}
    rows, cols = [], []
    for i, (a, b, c) in enumerate(tri.tolist()):
        for u in (a, b, c):
            if u in vmap:
                rows.append(i)
                cols.append(vmap[u])
            else:
                vmap[u] = i
    graph = coo_matrix((np.ones(len(rows)), (rows, cols)),
                       shape=(len(out_ids), len(out_ids)))
    n_comp, labels = connected_components(graph, directed=False)

    source_vol = abs(float(np.einsum(
        "ij,ij->i", T[:, 0] - lo,
        np.cross(T[:, 1] - lo, T[:, 2] - lo)).sum()) / 6.0)
    cur_solid = base
    n_ribs = 0

    for c_idx in range(n_comp):
        cids = out_ids[labels == c_idx]
        if len(cids) < 4:
            continue
        Tc, Nc, Ac = T[cids], N[cids], areas[cids]

        def _dom_axial(sign):
            m = (Nc[:, axis] * sign) > 0.99
            if not np.any(m):
                return None
            zs = Tc[m][:, :, axis].mean(axis=1)
            as_ = Ac[m]
            order = np.argsort(zs)
            best_z, best_a = None, 0.0
            i0 = 0
            while i0 < len(order):
                i1 = i0 + 1
                while i1 < len(order) and zs[order[i1]] - zs[order[i0]] <= 0.05:
                    i1 += 1
                grp = order[i0:i1]
                ga = float(as_[grp].sum())
                if ga > best_a:
                    best_a = ga
                    best_z = float(np.average(zs[grp], weights=as_[grp]))
                i0 = i1
            if best_a < 0.04 * float(Ac.sum()):
                return None
            return best_z

        z_bot = _dom_axial(-1.0)
        z_top = _dom_axial(+1.0)
        vm, v_clusters = _cluster_vertical_planes(Tc, Nc, Ac, axis, axes)

        rib_solid = None
        # Check for a horizontal cylindrical boss first when the top/bottom
        # axial face area is tiny (cylinder poles can have a narrow strip
        # with |N[axis]| > 0.99).
        top_a = float(Ac[Nc[:, axis] > 0.99].sum())
        bot_a = float(Ac[Nc[:, axis] < -0.99].sum())
        tot_a = max(float(Ac.sum()), 1e-9)
        if max(top_a, bot_a) < 0.10 * tot_a and v_clusters:
            try:
                hb = _build_horizontal_cyl_boss_solid(
                    Tc, Nc, Ac, axis, axes, cap_poly, tol_2d, v_clusters)
                if hb is not None:
                    rib_solid, z_bot, z_top = hb
            except Exception:
                rib_solid = None

        if rib_solid is not None:
            pass
        elif z_bot is not None and z_top is not None and z_top > z_bot + 0.1:
            # 1) Partial-height vertical cylindrical boss (curved wall, flat caps)
            cyl_boss = _build_vertical_cyl_boss_solid(
                Tc, Nc, Ac, axis, axes, z_bot, z_top, vm, v_clusters)
            if cyl_boss is not None:
                rib_solid = cyl_boss
            elif v_clusters:
                # 2) Standard planar rib or prismatic boss
                max_va = v_clusters[0]["area"]
                n_dom = v_clusters[0]["n"]
                front_planes = []
                for cl in v_clusters:
                    is_orth = abs(float(np.dot(cl["n"], n_dom))) < 0.3
                    min_frac = 0.08 if is_orth else 0.25
                    if cl["area"] < min_frac * max_va:
                        continue
                    c_n = np.average(Nc[cl["ids"]][:, axes], axis=0,
                                     weights=Ac[cl["ids"]])
                    c_n = c_n / np.linalg.norm(c_n)
                    c_d = float(np.average(
                        np.einsum("ijk,k->ij", Tc[cl["ids"]][:, :, axes],
                                  c_n).mean(axis=1),
                        weights=Ac[cl["ids"]]))
                    front_planes.append((c_n, c_d))
                if front_planes:
                    poly = _build_rib_prism_poly(
                        Tc, axes, cap_poly, tol_2d, front_planes)
                    if len(poly) >= 3:
                        try:
                            rib_tool = build_planar_hole_tool(
                                axis, z_bot, z_top, poly, eps=0.0)
                            rib_solids = rib_tool.Solids()
                            if len(rib_solids) == 1:
                                rib_solid = rib_solids[0]
                        except Exception:
                            rib_solid = None
        elif (z_bot is not None) != (z_top is not None):
            # 3) Full-round-top (or full-round-bottom) rib
            flat_is_bottom = z_bot is not None
            z_flat = z_bot if flat_is_bottom else z_top
            try:
                fr = _build_full_round_rib_solid(
                    Tc, Nc, Ac, axis, axes, cap_poly, tol_2d,
                    z_flat, flat_is_bottom, v_clusters)
                if fr is not None:
                    rib_solid, z_bot, z_top = fr
            except Exception:
                rib_solid = None
        else:
            # 4) Horizontal cylindrical boss protruding from a wall
            try:
                hb = _build_horizontal_cyl_boss_solid(
                    Tc, Nc, Ac, axis, axes, cap_poly, tol_2d, v_clusters)
                if hb is not None:
                    rib_solid, z_bot, z_top = hb
            except Exception:
                rib_solid = None

        if rib_solid is None or z_bot is None or z_top is None or z_top <= z_bot + 0.1:
            continue

        try:
            fused = _clean_fillet_cut_result(cur_solid.fuse(rib_solid, tol=FUZZ_TOL))
            if (len(fused.Solids()) != 1 or not fused.isValid()
                    or check_manifold(fused) != 0):
                continue
        except Exception:
            continue

        # Classify rib-band edges of fused for chamfers and fillets
        shape = fused.wrapped
        ef_map = TopTools_IndexedDataMapOfShapeListOfShape()
        TopExp.MapShapesAndAncestors_s(shape, TopAbs_EDGE, TopAbs_FACE, ef_map)
        chamfer_edges = []
        fillet_edges = []
        for i in range(1, ef_map.Extent() + 1):
            edge = TopoDS.Edge_s(ef_map.FindKey(i))
            c = BRepAdaptor_Curve(edge)
            p0 = c.Value(c.FirstParameter())
            p1 = c.Value(c.LastParameter())
            z0_e = (p0.X(), p0.Y(), p0.Z())[axis]
            z1_e = (p1.X(), p1.Y(), p1.Z())[axis]
            if min(z0_e, z1_e) < z_bot - 0.15 or max(z0_e, z1_e) > z_top + 0.15:
                continue
            flist = ef_map.FindFromIndex(i)
            if flist.Extent() != 2:
                continue
            f1 = TopoDS.Face_s(flist.First())
            f2 = TopoDS.Face_s(flist.Last())
            kind, val = _classify_rib_edge(edge, f1, f2, Tc, Nc)
            if kind is None:
                continue
            pm = c.Value(0.5 * (c.FirstParameter() + c.LastParameter()))
            pm_arr = np.array([pm.X(), pm.Y(), pm.Z()], float)
            is_axial = abs(z1_e - z0_e) > 0.5 * (z_top - z_bot)
            if kind == "chamfer":
                chamfer_edges.append((val, is_axial, pm_arr))
            elif kind == "fillet":
                fillet_edges.append((val, is_axial, pm_arr))

        chamfer_edges = _equalize_blend_sizes(chamfer_edges)
        fillet_edges = _equalize_blend_sizes(fillet_edges)

        def _apply_by_midpoints(sol, op_cls, items, match_2d=False):
            if not items:
                return sol
            sh = sol.wrapped
            emap = TopTools_IndexedDataMapOfShapeListOfShape()
            TopExp.MapShapesAndAncestors_s(sh, TopAbs_EDGE, TopAbs_FACE, emap)
            op = op_cls(sh)
            matched = 0
            for val, target_mid in items:
                best_e, best_d = None, 0.5
                for j in range(1, emap.Extent() + 1):
                    ej = TopoDS.Edge_s(emap.FindKey(j))
                    cj = BRepAdaptor_Curve(ej)
                    p0j = cj.Value(cj.FirstParameter())
                    p1j = cj.Value(cj.LastParameter())
                    pj = cj.Value(0.5 * (cj.FirstParameter() + cj.LastParameter()))
                    pa = np.array([pj.X(), pj.Y(), pj.Z()], float)
                    if match_2d:
                        z0j = (p0j.X(), p0j.Y(), p0j.Z())[axis]
                        z1j = (p1j.X(), p1j.Y(), p1j.Z())[axis]
                        if abs(z1j - z0j) < 0.3 * (z_top - z_bot):
                            continue
                        if max(z0j, z1j) < z_bot - 0.5 or min(z0j, z1j) > z_top + 0.5:
                            continue
                        if abs(z1j - z0j) > 1.5 * (z_top - z_bot):
                            continue
                        dj = float(np.linalg.norm(pa[axes] - target_mid[axes]))
                    else:
                        dj = float(np.linalg.norm(pa - target_mid))
                    if dj < best_d:
                        best_d = dj
                        best_e = ej
                if best_e is not None:
                    op.Add(float(val), best_e)
                    matched += 1
            if matched == 0:
                return sol
            try:
                op.Build()
                if not op.IsDone():
                    return None
                out_s = cq.Shape(op.Shape()).Solids()
                if len(out_s) != 1:
                    return None
                out_s = _clean_fillet_cut_result(out_s[0])
                if out_s.isValid() and check_manifold(out_s) == 0:
                    return out_s
            except Exception:
                return None
            return None

        res_sol = fused
        if chamfer_edges:
            hz = [(v, m) for v, ax, m in chamfer_edges if not ax]
            ax = [(v, m) for v, ax, m in chamfer_edges if ax]
            if hz:
                cand = _apply_by_midpoints(res_sol, BRepFilletAPI_MakeChamfer, hz)
                if cand is not None:
                    res_sol = cand
            if ax:
                cand = _apply_by_midpoints(res_sol, BRepFilletAPI_MakeChamfer, ax,
                                           match_2d=True)
                if cand is not None:
                    res_sol = cand
        if fillet_edges:
            all_f = [(v, m) for v, _, m in fillet_edges]
            cand = _apply_by_midpoints(res_sol, BRepFilletAPI_MakeFillet, all_f)
            if cand is None:
                hz_f = [(v, m) for v, ax, m in fillet_edges if not ax]
                ax_f = [(v, m) for v, ax, m in fillet_edges if ax]
                tmp = res_sol
                if hz_f:
                    c1 = _apply_by_midpoints(tmp, BRepFilletAPI_MakeFillet, hz_f)
                    if c1 is not None:
                        tmp = c1
                if ax_f:
                    c2 = _apply_by_midpoints(tmp, BRepFilletAPI_MakeFillet, ax_f,
                                             match_2d=True)
                    if c2 is not None:
                        tmp = c2
                cand = tmp
            if cand is not None:
                res_sol = cand

        if (res_sol.isValid() and check_manifold(res_sol) == 0
                and abs(res_sol.Volume() - source_vol) < abs(cur_solid.Volume() - source_vol)):
            cur_solid = res_sol
            n_ribs += 1

    return cur_solid, n_ribs



def _intermediate_planar_regions(T, N, axis, lo, hi, tol):
    """Connected planar mesh regions normal to axis between the bbox caps."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components

    regions = []
    centers = T[:, :, axis].mean(axis=1)
    for sign in (-1.0, 1.0):
        ids = np.flatnonzero(
            (N[:, axis] * sign > 0.999)
            & (centers > lo[axis] + tol) & (centers < hi[axis] - tol)
            & (np.ptp(T[:, :, axis], axis=1) <= tol))
        if len(ids) == 0:
            continue
        order = ids[np.argsort(centers[ids])]
        groups = []
        start = 0
        for j in range(1, len(order) + 1):
            if j == len(order) or centers[order[j]] - centers[order[j - 1]] > tol:
                groups.append(order[start:j])
                start = j
        for g in groups:
            flat = T[g].reshape(-1, 3)
            _, inv = np.unique(np.round(flat, 4), axis=0, return_inverse=True)
            tri = np.asarray(inv).reshape(-1, 3)
            edges = {}
            rows, cols = [], []
            for i, (p, q, r) in enumerate(tri.tolist()):
                for u, v in ((p, q), (q, r), (r, p)):
                    key = (u, v) if u < v else (v, u)
                    if key in edges:
                        rows.append(i)
                        cols.append(edges[key])
                    else:
                        edges[key] = i
            graph = coo_matrix((np.ones(len(rows)), (rows, cols)),
                               shape=(len(g), len(g)))
            count, labels = connected_components(graph, directed=False)
            for c in range(count):
                members = g[labels == c]
                regions.append((float(np.median(centers[members])), sign, members))
    return regions


def _clip_triangle_slab(tri, axis, low, high):
    """Clip a triangle to low <= coordinate[axis] <= high."""
    poly = [np.asarray(p, float) for p in tri]
    for bound, keep_greater in ((low, True), (high, False)):
        if not poly:
            break
        out = []
        prev = poly[-1]
        pin = prev[axis] >= bound if keep_greater else prev[axis] <= bound
        for cur in poly:
            cin = cur[axis] >= bound if keep_greater else cur[axis] <= bound
            if cin != pin:
                t = (bound - prev[axis]) / (cur[axis] - prev[axis])
                out.append(prev + t * (cur - prev))
            if cin:
                out.append(cur)
            prev, pin = cur, cin
        poly = out
    return np.asarray(poly, float).reshape(-1, 3)


def _column_contains_source(T, axis, poly, low, high, tol):
    """Whether source surface enters the open prism above/below a floor."""
    axes = [j for j in range(3) if j != axis]
    poly = np.asarray(poly, float)
    pmin, pmax = poly.min(axis=0), poly.max(axis=0)
    low2, high2 = low + tol, high - tol
    if high2 <= low2:
        return False
    mask = ((T[:, :, axis].max(axis=1) > low2)
            & (T[:, :, axis].min(axis=1) < high2))
    for j, ax in enumerate(axes):
        mask &= ((T[:, :, ax].max(axis=1) > pmin[j] + tol)
                 & (T[:, :, ax].min(axis=1) < pmax[j] - tol))
    ids = np.flatnonzero(mask)
    if len(ids) == 0:
        return False

    A = poly
    B = np.roll(poly, -1, axis=0)

    def cross(u, v):
        return u[..., 0] * v[..., 1] - u[..., 1] * v[..., 0]

    for i in ids:
        clipped = _clip_triangle_slab(T[i], axis, low2, high2)
        if len(clipped) == 0:
            continue
        q = clipped[:, axes]
        samples = np.vstack([q, q.mean(axis=0)])
        inside, boundary = _polygon_relation_2d(samples, poly, tol)
        if np.any(inside & ~boundary):
            return True
        if len(q) < 2:
            continue
        C = q
        D = np.roll(q, -1, axis=0)
        # Floor vertices strictly inside the projected clipped triangle.
        if len(q) >= 3 and _poly_area_2d(q) > tol * tol:
            ins, bnd = _polygon_relation_2d(poly, q, tol)
            if np.any(ins & ~bnd):
                return True
        R = D - C
        S = B - A
        den = cross(R[:, None, :], S[None, :, :])
        W = A[None, :, :] - C[:, None, :]
        ok = np.abs(den) > 1e-12
        safe = np.where(ok, den, 1.0)
        t = cross(W, S[None, :, :]) / safe
        u = cross(W, R[:, None, :]) / safe
        hit = ok & (t > 1e-7) & (t < 1 - 1e-7) & (u > 1e-7) & (u < 1 - 1e-7)
        if np.any(hit):
            # Ignore crossings that only run along the floor boundary.
            pts = C[:, None, :] + t[:, :, None] * R[:, None, :]
            for ci, pi in zip(*np.nonzero(hit)):
                direction = R[ci]
                length = float(np.linalg.norm(direction))
                if length <= 1e-12:
                    continue
                for delta in (-2.0 * tol, 2.0 * tol):
                    probe = pts[ci, pi] + delta * direction / length
                    ins, bnd = _polygon_relation_2d([probe], poly, tol)
                    if ins[0] and not bnd[0]:
                        # The probe must also lie on this clipped segment.
                        along = float(np.dot(probe - C[ci], direction)) / length
                        if -tol <= along <= length + tol:
                            return True
    return False


@dedupe_rejection_logs
def _cut_partial_edge_steps(base, faces, comp_fids, bbox):
    """Subtract partial-depth steps and notches that open onto an outer edge.

    Enclosed blind pockets are left to the pocket pass. Each cut is accepted
    only if the source has no surface in the removed column and the resulting
    solid remains valid.
    """
    import cadquery as cq
    from reconstruct import check_manifold

    data = _component_triangles(faces, comp_fids)
    if data is None:
        return base, 0
    T, N = data
    lo = np.asarray(bbox[:3], float)
    hi = np.asarray(bbox[3:], float)
    dims = hi - lo
    if np.any(dims <= 1e-6):
        return base, 0
    tol = max(1e-3, 2e-5 * float(dims.max()))
    source_vol = abs(float(np.einsum(
        "ij,ij->i", T[:, 0] - lo,
        np.cross(T[:, 1] - lo, T[:, 2] - lo)).sum()) / 6.0)
    count = 0
    for axis in range(3):
        axes = [j for j in range(3) if j != axis]
        regions = _intermediate_planar_regions(T, N, axis, lo, hi, tol)
        for level, sign, members in regions:
            try:
                floor = T[members]
                loops = _corner_cap_loops(floor[:, :, axes])
                if not loops:
                    continue
                poly = _simplify_collinear_2d(loops[0], tol=min(tol, 1e-3))
                if len(poly) < 3 or _poly_area_2d(poly) <= tol * tol:
                    continue
                orient = 1.0 if _signed_poly_area_2d(poly) > 0 else -1.0

                # Require a substantial boundary segment opening to the
                # exterior of the current base. Enclosed loops are pockets.
                opens = False
                offset = max(0.02, 5.0 * tol)
                for j in range(len(poly)):
                    a, b = poly[j], poly[(j + 1) % len(poly)]
                    d = b - a
                    length = float(np.linalg.norm(d))
                    if length <= offset:
                        continue
                    outward = orient * np.array([d[1], -d[0]]) / length
                    mid = 0.5 * (a + b) + offset * outward
                    p = np.zeros(3)
                    p[axes] = mid
                    p[axis] = level - sign * min(offset, 0.25 * dims[axis])
                    if not base.isInside(cq.Vector(*[float(x) for x in p]), 1e-6):
                        opens = True
                        break
                if not opens:
                    continue

                if sign > 0:
                    low, high = level, float(hi[axis])
                else:
                    low, high = float(lo[axis]), level
                if _column_contains_source(T, axis, poly, low, high, tol):
                    continue

                # The floor's internal edges must rise through vertical walls.
                # Identify source triangles adjacent to floor vertices and
                # extending into the removed column.
                floor_vertices = {
                    tuple(v) for v in np.round(floor.reshape(-1, 3), 4).tolist()
                }
                vertical = True
                near = ((T[:, :, axis].min(axis=1) <= level + tol)
                        & (T[:, :, axis].max(axis=1) >= level - tol))
                if sign > 0:
                    near &= T[:, :, axis].max(axis=1) > level + tol
                else:
                    near &= T[:, :, axis].min(axis=1) < level - tol
                for i in np.flatnonzero(near):
                    if abs(float(N[i, axis])) <= 1e-3:
                        continue
                    if any(tuple(v) in floor_vertices
                           for v in np.round(T[i], 4).tolist()):
                        vertical = False
                        break
                if not vertical:
                    continue

                poly = clean_loop(poly)
                if sign > 0:
                    tool = _one_sided_prism(axis, level, high, poly, 1.0)
                else:
                    tool = _one_sided_prism(axis, low, level, poly, -1.0)
                cand = base.cut(tool, tol=FUZZ_TOL)
                solids = cand.Solids()
                if len(solids) != 1:
                    if len(solids) > 1:
                        log_rejected_cut(axis=axis, level=level, poly=poly,
                                         base=base, cand=cand, solids=len(solids))
                    continue
                cand = solids[0]
                before, after = float(base.Volume()), float(cand.Volume())
                if (before - after <= max(1e-6, 1e-7 * before)
                        or after < source_vol - max(0.01, 0.002 * source_vol)
                        or not cand.isValid() or check_manifold(cand) != 0):
                    continue
                base = cand
                count += 1
            except Exception as exc:
                print(f"  partial edge step skipped: {exc}")
    return base, count


def _one_sided_prism(axis, low, high, poly, opening_sign):
    """Extrude a polygon, extending only through the opening side."""
    import cadquery as cq
    axes = [j for j in range(3) if j != axis]
    start = float(low) - (PRIM_EPS if opening_sign < 0 else 0.0)
    end = float(high) + (PRIM_EPS if opening_sign > 0 else 0.0)
    vecs = []
    for u, v in poly:
        p = [0.0, 0.0, 0.0]
        p[axis] = start
        p[axes[0]] = float(u)
        p[axes[1]] = float(v)
        vecs.append(cq.Vector(*p))
    wire = cq.Wire.makePolygon(vecs, close=True)
    face = cq.Face.makeFromWires(wire)
    ext = [0.0, 0.0, 0.0]
    ext[axis] = end - start
    return cq.Solid.extrudeLinear(face, cq.Vector(*ext))

def _inner_loops_match(lp0, lp1):
    """Whether two projected inner loops describe the same opening."""
    bb0, bb1 = lp0["bbox"], lp1["bbox"]
    dim0 = max(bb0[2] - bb0[0], bb0[3] - bb0[1], 1e-6)
    pos_tol = max(0.05, 0.02 * dim0)
    if max(abs(bb0[k] - bb1[k]) for k in range(4)) > pos_tol:
        return False
    if abs(lp0["area"] - lp1["area"]) > max(
            1e-2, 0.05 * max(lp0["area"], lp1["area"])):
        return False
    return np.hypot(lp0["centroid"][0] - lp1["centroid"][0],
                    lp0["centroid"][1] - lp1["centroid"][1]) <= pos_tol


def _loop_matches_cone(lp, axis, level, cones):
    """True if a cap loop is the opening of an already-detected concave cone."""
    pts = np.asarray(lp["pts"], float)
    axes = [j for j in range(3) if j != axis]
    for rec in cones or []:
        a = unit(rec["axis"])
        p0 = np.asarray(rec["point"], float)
        if abs(float(a[axis])) < 0.99:
            continue
        t = (float(level) - float(p0[axis])) / float(a[axis])
        c = (p0 + t * a)[axes]
        radii = np.linalg.norm(pts - c, axis=1)
        r0 = float(rec["radius_start"])
        r1 = float(rec["radius_end"])
        R = float(np.median(radii))
        rmax = max(r0, r1)
        tol = max(0.1, 0.05 * rmax)
        if float(np.max(np.abs(radii - R))) > tol:
            continue
        if min(r0, r1) - tol <= R <= rmax + tol:
            return True
    return False


def _planar_blind_pocket_loops(faces, comp_fids, bbox, cyl_holes,
                               cones=None, data=None):
    """Find one-sided cap loops closed by a flat floor inside the component.

    Returns (axis, opening_sign, floor_level, simplified_pts_2d) tuples.
    """
    if bbox is None or comp_fids is None or len(comp_fids) == 0:
        return []
    if data is None:
        data = _component_triangles(faces, comp_fids)
    if data is None:
        return []
    T, N = data
    lo = np.asarray(bbox[:3], float)
    hi = np.asarray(bbox[3:], float)
    dims = hi - lo
    if np.any(dims <= 1e-6):
        return []
    tol = max(1e-3, 2e-5 * float(dims.max()))
    found = []
    for axis in range(3):
        axes = [j for j in range(3) if j != axis]
        centers = T[:, :, axis].mean(axis=1)
        intermediate = ((np.abs(N[:, axis]) > 0.999)
                        & (centers > lo[axis] + tol)
                        & (centers < hi[axis] - tol)
                        & (np.ptp(T[:, :, axis], axis=1) <= tol))
        if not np.any(intermediate):
            continue
        tol_plane = max(1e-2, 1e-4 * float(dims[axis]))
        caps = []
        for side in (0, 1):
            val = float(lo[axis] if side == 0 else hi[axis])
            sign = -1.0 if side == 0 else 1.0
            mask = ((N[:, axis] * sign > 0.999)
                    & np.all(np.abs(T[:, :, axis] - val) <= tol_plane, axis=1))
            caps.append(_extract_planar_inner_loops(T[mask][:, :, axes]))

        for side in (0, 1):
            val = float(lo[axis] if side == 0 else hi[axis])
            sign = -1.0 if side == 0 else 1.0
            for lp in caps[side]:
                if any(_inner_loops_match(lp, other) for other in caps[1 - side]):
                    continue
                if _loop_matches_cyl_hole(lp, axis, cyl_holes):
                    continue
                if _loop_matches_cone(lp, axis, val, cones):
                    continue
                poly = _simplify_collinear_2d(lp["pts"])
                if len(poly) < 3 or _poly_area_2d(poly) <= tol * tol:
                    continue
                pmin, pmax = poly.min(axis=0), poly.max(axis=0)
                mask = intermediate & (N[:, axis] * sign > 0.999)
                for j, ax in enumerate(axes):
                    mask &= ((T[:, :, ax].min(axis=1) >= pmin[j] - tol)
                             & (T[:, :, ax].max(axis=1) <= pmax[j] + tol))
                ids = np.flatnonzero(mask)
                if len(ids) == 0:
                    continue
                verts, inv = np.unique(T[ids][:, :, axes].reshape(-1, 2),
                                       axis=0, return_inverse=True)
                inside, _ = _polygon_relation_2d(verts, poly, tol)
                tri_inside = np.all(
                    inside[np.asarray(inv).reshape(-1, 3)], axis=1)
                ids = ids[tri_inside]
                if len(ids) == 0:
                    continue
                # Concave openings: a triangle's vertices can all be inside
                # while its centroid lies outside the polygon.
                cent_in, _ = _polygon_relation_2d(
                    T[ids].mean(axis=1)[:, axes], poly, tol)
                ids = ids[cent_in]
                if len(ids) == 0:
                    continue
                areas = 0.5 * np.linalg.norm(np.cross(
                    T[ids, 1] - T[ids, 0], T[ids, 2] - T[ids, 0]), axis=1)
                order = np.argsort(centers[ids])
                groups = []
                start = 0
                for j in range(1, len(order) + 1):
                    if (j == len(order) or
                            centers[ids[order[j]]] - centers[ids[order[j - 1]]] > tol):
                        groups.append(order[start:j])
                        start = j
                best = max(groups, key=lambda g: float(areas[g].sum()))
                floor_area = float(areas[best].sum())
                area = _poly_area_2d(poly)
                level = float(np.average(centers[ids[best]], weights=areas[best]))
                if not (lo[axis] + tol < level < hi[axis] - tol):
                    continue
                low, high = ((float(lo[axis]), level) if side == 0
                             else (level, float(hi[axis])))
                # Fast exact sharp-wall path
                if (floor_area > 0
                        and abs(floor_area - area) <= max(0.01, 0.01 * area)
                        and not _column_contains_source(
                            T, axis, poly, low, high, tol)):
                    found.append((axis, sign, level, poly))
                    continue
                # Filleted-wall fallback: top/bottom rim fillets or floor drain
                # holes shrink the flat floor area and protrude inside the cap
                # opening. Recover the true vertical pocket wall from two
                # agreeing interior mesh sections.
                if floor_area >= 0.35 * area and (high - low) > 4.0 * tol:
                    mid_poly = _filleted_pocket_mid_contour(
                        T, axis, low, high, poly, area, floor_area, tol)
                    if mid_poly is not None:
                        found.append((axis, sign, level, mid_poly))
    return found


def _section_loops_2d(T, axis, level, tol):
    """Extract ordered closed 2D loops where triangles T cross axis == level."""
    axes = [j for j in range(3) if j != axis]
    zvals = T[:, :, axis]
    cross = np.any(zvals > level, axis=1) & np.any(zvals < level, axis=1)
    if not np.any(cross):
        return []
    dec = max(3, min(6, int(round(-np.log10(max(tol, 1e-6)))) + 1))
    adj = {}
    for tri in T[cross]:
        pts2 = []
        for a_i, b_i in ((0, 1), (1, 2), (2, 0)):
            za, zb = float(tri[a_i, axis]), float(tri[b_i, axis])
            if (za - level) * (zb - level) < 0.0:
                u = (level - za) / (zb - za)
                pts2.append(tri[a_i, axes] + u * (tri[b_i, axes] - tri[a_i, axes]))
        if len(pts2) == 2:
            p0, p1 = pts2[0], pts2[1]
            if float(np.hypot(p1[0] - p0[0], p1[1] - p0[1])) > 1e-7:
                k0 = (round(float(p0[0]), dec), round(float(p0[1]), dec))
                k1 = (round(float(p1[0]), dec), round(float(p1[1]), dec))
                if k0 != k1:
                    adj.setdefault(k0, []).append(k1)
                    adj.setdefault(k1, []).append(k0)
    vis = set()
    loops = []
    for start in adj:
        if start in vis:
            continue
        cur, prev, ring = start, None, []
        closed = False
        while True:
            vis.add(cur)
            ring.append(cur)
            nxts = [v for v in adj[cur] if v != prev]
            if not nxts:
                break
            nxt = nxts[0]
            if nxt == start and len(ring) >= 3:
                closed = True
                break
            if nxt in vis:
                break
            prev, cur = cur, nxt
        if closed and len(ring) >= 3:
            arr = np.asarray(ring, float)
            area = _poly_area_2d(arr)
            if area > tol * tol:
                loops.append((area, arr))
    loops.sort(key=lambda item: -item[0])
    return loops


def _filleted_pocket_mid_contour(T, axis, low, high, cap_poly, cap_area,
                                 floor_area, tol):
    """Recover a prismatic pocket's mid-height wall contour when rim/floor
    fillets widen the cap opening and shrink the flat floor."""
    axes = [j for j in range(3) if j != axis]
    pmin, pmax = cap_poly.min(axis=0), cap_poly.max(axis=0)
    dim = float(max(pmax[0] - pmin[0], pmax[1] - pmin[1], 1e-6))
    agree_tol = max(0.08, 0.005 * dim)
    depth = high - low

    def _pick_loop(h):
        loops = _section_loops_2d(T, axis, h, tol)
        if len(loops) < 2:
            return None
        outer_area = loops[0][0]
        best_p = None
        best_a = 0.0
        for l_area, arr in loops[1:]:
            if l_area >= 0.95 * outer_area:
                continue
            if not (0.40 * cap_area <= l_area <= 1.05 * cap_area):
                continue
            cent = arr.mean(axis=0)
            inside, _ = _polygon_relation_2d(cent[None, :], cap_poly, tol)
            if not bool(inside[0]):
                continue
            if l_area > best_a:
                best_a = l_area
                best_p = arr
        return best_p

    for f1, f2 in ((0.30, 0.67), (0.37, 0.63)):
        p1 = _pick_loop(low + f1 * depth)
        p2 = _pick_loop(low + f2 * depth)
        if p1 is None or p2 is None:
            continue
        if (min(_contour_agreement(p1, p2, agree_tol),
                _contour_agreement(p2, p1, agree_tol)) < 0.95):
            continue
        mid_area = _poly_area_2d(p1)
        if floor_area < 0.35 * mid_area:
            continue
        # Verify the interior column away from the top/bottom fillet zones is empty.
        margin = min(0.20 * depth, max(2.5, 0.10 * depth))
        lo_i, hi_i = low + margin, high - margin
        if hi_i > lo_i + tol:
            tc = T[:, :, axis].mean(axis=1)
            band = (tc > lo_i) & (tc < hi_i)
            if np.any(band):
                cents = T[band].mean(axis=1)[:, axes]
                in_tol = max(0.05, 0.002 * dim)
                ins, on = _polygon_relation_2d(cents, p1, in_tol)
                if np.any(ins & ~on):
                    continue
        return p1
    return None


@dedupe_rejection_logs
def _cut_planar_blind_pockets(base, faces, comp_fids, bbox, cyl_holes,
                              cones=None, concave_fillets=None):
    """Cut validated flat-bottomed pockets opening on one outer cap."""
    from reconstruct import check_manifold

    if bbox is None or comp_fids is None or len(comp_fids) == 0:
        return base, 0
    data = _component_triangles(faces, comp_fids)
    if data is None:
        return base, 0
    concave = []
    for rec in cones or []:
        try:
            if classify_cone(rec, faces) == "concave":
                concave.append(rec)
        except Exception:
            continue
    pockets = _planar_blind_pocket_loops(
        faces, comp_fids, bbox, cyl_holes, cones=concave, data=data)
    if not pockets:
        return base, 0
    T, _ = data
    lo = np.asarray(bbox[:3], float)
    hi = np.asarray(bbox[3:], float)
    tol = max(1e-3, 2e-5 * float((hi - lo).max()))
    source_vol = abs(float(np.einsum(
        "ij,ij->i", T[:, 0] - lo,
        np.cross(T[:, 1] - lo, T[:, 2] - lo)).sum()) / 6.0)
    count = 0
    for axis, sign, level, poly in pockets:
        try:
            low, high = ((level, float(hi[axis])) if sign > 0
                         else (float(lo[axis]), level))
            poly = clean_loop(poly)
            tool = None
            if concave_fillets:
                t_lo = low - PRIM_EPS if sign < 0 else low
                t_hi = high + PRIM_EPS if sign > 0 else high
                tool, _baked = _extrude_contour_with_arcs(
                    axis, t_lo, t_hi, poly, concave_fillets, tol)
            if tool is None:
                tool = _one_sided_prism(axis, low, high, poly, sign)
            cand = base.cut(tool, tol=FUZZ_TOL)
            solids = cand.Solids()
            if len(solids) != 1:
                if len(solids) > 1:
                    log_rejected_cut(axis=axis, level=level, poly=poly,
                                     base=base, cand=cand, solids=len(solids))
                continue
            cand = solids[0]
            before, after = float(base.Volume()), float(cand.Volume())
            if (before - after <= max(1e-6, 1e-7 * before)
                    or abs(after - source_vol) >= abs(before - source_vol)
                    or after < source_vol - max(0.01, 0.002 * source_vol)
                    or not cand.isValid() or check_manifold(cand) != 0):
                continue
            base = cand
            count += 1
        except Exception as exc:
            print(f"  blind pocket skipped: {exc}")
    return base, count


def _build_perimeter_fillets(base, faces, comp_fids, bbox, classes):
    """Fillet a complete plate perimeter in one operation.

    Vertical corner rounds stop where they meet the top or bottom blend.
    Extending those rounds through the plate and filleting the resulting
    closed cap boundary creates continuous analytic cylinder/torus blends.
    Return None unless the result matches the source mesh.
    """
    import fidelity
    from reconstruct import check_manifold

    fillets = classes.get("fillet", [])
    if (bbox is None or comp_fids is None or len(comp_fids) == 0
            or classes.get("boss") or len(fillets) < 5):
        return None
    families = []
    for pt in fillets:
        a = unit(pt["axis"])
        j = int(np.argmax(np.abs(a)))
        if abs(float(a[j])) < 0.999999:
            return None
        if abs(float(pt.get("angle_span_deg", 0.0)) - 90.0) > 0.5:
            return None
        families.append(j)
    if len(set(families)) != 3:
        return None
    # Preserve the existing construction for boxes whose three-way fillet
    # junctions are already represented by spherical corner triples.
    if find_corner_triples(fillets):
        return None

    lo = np.asarray(bbox[:3], float)
    hi = np.asarray(bbox[3:], float)
    dims = hi - lo
    if np.any(dims <= 1e-6):
        return None
    tol = max(1e-3, 1e-5 * float(dims.max()))
    mesh = _component_triangles(faces, comp_fids)
    if mesh is None:
        return None
    T, _ = mesh

    def outward(pt):
        fids = np.asarray(pt.get("face_ids", []), dtype=np.int64)
        if not len(fids):
            return None
        if isinstance(faces, stl_io.BinaryMesh):
            normals = np.asarray(faces.N[fids], float)
        else:
            normals = np.asarray([stl_io._face_normal_xyz(faces[int(i)])
                                  for i in fids], float)
        return normals.mean(axis=0)

    directions = [outward(pt) for pt in fillets]
    if any(d is None for d in directions):
        return None

    for k in range(3):
        u, v = [j for j in range(3) if j != k]
        vertical = [i for i, j in enumerate(families) if j == k]
        horizontal = [i for i, j in enumerate(families) if j != k]
        if not vertical or len(horizontal) not in (4, 8):
            continue

        corners = {}
        valid = True
        for i in vertical:
            pt = fillets[i]
            c = np.asarray(pt["point"], float)
            r = float(pt["radius"])
            mt = max(0.01, 1e-3 * r, tol)
            key = []
            for ax in (u, v):
                d = float(directions[i][ax])
                if abs(d) < 1e-6:
                    valid = False
                    break
                side = 0 if d < 0 else 1
                expected = lo[ax] + r if side == 0 else hi[ax] - r
                if abs(float(c[ax]) - expected) > mt:
                    valid = False
                    break
                key.append(side)
            if not valid or tuple(key) in corners:
                valid = False
                break
            corners[tuple(key)] = i
        if not valid:
            continue

        ends = defaultdict(dict)
        for i in horizontal:
            pt = fillets[i]
            j = families[i]
            side_ax = v if j == u else u
            c = np.asarray(pt["point"], float)
            r = float(pt["radius"])
            mt = max(0.01, 1e-3 * r, tol)
            ds = float(directions[i][side_ax])
            de = float(directions[i][k])
            if abs(ds) < 1e-6 or abs(de) < 1e-6:
                valid = False
                break
            side = 0 if ds < 0 else 1
            end = 0 if de < 0 else 1
            expected_side = lo[side_ax] + r if side == 0 else hi[side_ax] - r
            expected_end = lo[k] + r if end == 0 else hi[k] - r
            if (abs(float(c[side_ax]) - expected_side) > mt
                    or abs(float(c[k]) - expected_end) > mt
                    or (side_ax, side) in ends[end]):
                valid = False
                break
            ends[end][(side_ax, side)] = i
        if not valid:
            continue

        radii = {}
        for end, group in ends.items():
            if len(group) != 4:
                valid = False
                break
            rs = [float(fillets[i]["radius"]) for i in group.values()]
            r = float(np.mean(rs))
            if max(rs) - min(rs) > max(tol, 1e-3 * r):
                valid = False
                break
            if any(float(fillets[i]["radius"]) < r - tol for i in vertical):
                valid = False
                break
            radii[end] = r
        if not valid or sum(radii.values()) > float(dims[k]) + tol:
            continue

        # Every vertical round must reach the ends of the plate or the
        # beginning of the corresponding perimeter blend.
        for i in vertical:
            pt = fillets[i]
            a = unit(pt["axis"])
            span = [float(pt["point"][k] + a[k] * t) for t in pt["axial_span"]]
            z0, z1 = min(span), max(span)
            if (z0 > lo[k] + radii.get(0, 0.0) + max(0.05, tol)
                    or z1 < hi[k] - radii.get(1, 0.0) - max(0.05, tol)):
                valid = False
                break
        if not valid:
            continue

        try:
            cand = base.copy()
            margin = max(1.0, 0.01 * float(dims.max()))
            for i in vertical:
                pt = dict(fillets[i])
                a = unit(pt["axis"])
                p = np.asarray(pt["point"], float)
                pts = [float((level - p[k]) / a[k])
                       for level in (lo[k] - margin, hi[k] + margin)]
                pt["axial_span"] = [min(pts), max(pts)]
                cand = cand.cut(build_fillet_tool(pt), tol=FUZZ_TOL)
                cand = _clean_fillet_cut_result(cand)
            cand = cand.clean()

            for end in sorted(radii):
                level = lo[k] if end == 0 else hi[k]
                caps = []
                for face in cand.Faces():
                    if face.geomType() != "PLANE":
                        continue
                    verts = face.Vertices()
                    if verts and all(abs(float(vx.toTuple()[k]) - level) <= tol
                                     for vx in verts):
                        caps.append(face)
                if len(caps) != 1:
                    raise ValueError("perimeter cap is not a single planar face")
                edges = caps[0].outerWire().Edges()
                curved = [e for e in edges if e.geomType() == "CIRCLE"]
                if (len(edges) != 4 + len(vertical)
                        or len(curved) != len(vertical)
                        or any(e.geomType() not in ("LINE", "CIRCLE") for e in edges)):
                    raise ValueError("cap boundary does not match perimeter fillets")
                cand = cand.fillet(radii[end], edges).clean()

            if len(cand.Solids()) != 1 or not cand.isValid():
                continue
            cand = cand.Solids()[0]
            diag = float(np.linalg.norm(dims))
            err = _corner_replacement_error(cand, check_manifold, diag)
            if err:
                continue

            sv, sf = fidelity._mesh(T)
            source = fidelity._body(sv, sf)
            result = fidelity._solid_body(cand.copy())
            source_vol = float(source["volume"])
            volume = float(cand.Volume())
            if (source_vol <= 0
                    or abs(volume - source_vol) > max(1e-3, 0.002 * source_vol)
                    or source["euler"] != result["euler"]):
                continue
            d1 = fidelity._distances(fidelity._sample(source), result)
            d2 = fidelity._distances(fidelity._sample(result), source)
            deviation = float(max(np.max(d1), np.max(d2)))
            limit = max(fidelity.MIN_DEVIATION_ABS,
                        fidelity.MAX_DEVIATION_REL * diag)
            if not np.isfinite(deviation) or deviation > limit:
                continue
            err = _corner_replacement_error(cand, check_manifold, diag, step=True)
            if err:
                continue
            print(f"  perimeter fillets recovered (axis {k}): "
                  f"{len(vertical)} rounded corners, {len(horizontal)} edge fillets")
            return cand, len(vertical)
        except Exception as exc:
            print(f"  perimeter fillet construction skipped (axis {k}): {exc}")
    return None


def _recover_rotated_revolved(pt_list, faces, bbox, base, comp_fids,
                              spheres=None, tori=None, cones=None):
    """Last-resort revolved recovery using axes fitted directly to the mesh."""
    import revolved
    import revolved_axes
    from reconstruct import check_manifold

    component = _component_triangles(faces, comp_fids)
    if component is None:
        return None
    T, N = component
    try:
        before = revolved.compare(T, base)
    except ValueError:
        before = None
    if before is not None and before["passed"]:
        return None

    for tiers, patches in revolved_axes.recover_rotated_patches(
            pt_list, T, N, comp_fids, tori=tori):
        largest = max(tiers, key=lambda t: float(t["radius"]))
        axis = revolved._unit(largest["axis"])
        origin = np.asarray(largest["point"], float)
        holes = [p for p in patches if classify_patch(p, faces) == "hole"]
        profile_base = revolved.build_revolved_base(
            tiers, holes, T, comp_fids, preserve_caps=True)
        if profile_base is None:
            continue

        def accepted(shape):
            if shape is None:
                return False
            try:
                after = revolved.compare(T, shape)
            except ValueError:
                return False
            return bool(after is not None and after["passed"]
                        and shape.isValid() and check_manifold(shape) == 0)

        # A fully axisymmetric profile already contains its central bore.
        if accepted(profile_base):
            report = {
                "base": "revolved profile (%d coaxial tiers)" % len(tiers),
                "boss": len(tiers),
                "cuts": 0,
                "corner_triples": 0,
                "volume": profile_base.Volume(),
                "manifold_bad_edges": 0,
            }
            if holes:
                report["hole"] = len(holes)
            info = getattr(profile_base, "_profile_info", None)
            if info is not None:
                report["_profile_info"] = info
            return profile_base, report

        try:
            candidate, report = assemble_component(
                patches, faces, bbox, spheres=spheres, tori=tori,
                comp_fids=comp_fids, cones=cones,
                _revolved_base=profile_base, _revolved_axis=(axis, origin))
        except Exception as exc:
            print(f"  rotated revolved cuts skipped: {exc}")
            continue
        if accepted(candidate):
            info = getattr(profile_base, "_profile_info", None)
            if info is not None and "_profile_info" not in report:
                report["_profile_info"] = info
                report["_revolved_axis_used"] = (axis, origin)
                report["_revolved_patches"] = patches
            return candidate, report
    return None



def _med_rejection_reason(faithful, candidate):
    """None when a Med component result is acceptable, else why not."""
    from reconstruct import check_manifold

    try:
        if (candidate is None or not candidate.isValid()
                or check_manifold(candidate) != 0
                or len(candidate.Solids()) != 1):
            return "invalid or non-manifold"
        import fidelity
        a = fidelity._solid_body(faithful.copy())
        b = fidelity._solid_body(candidate.copy())
        if a["euler"] != b["euler"] or a["closed"] != b["closed"]:
            return "topology differs"
    except Exception as exc:
        return f"comparison failed: {exc}"
    return None


def _simplify_assembled_component(solid, report, pt_list, faces, bbox, spheres,
                                 tori, comp_fids, cones, raw_triangles):
    """Rebuild an already accepted component without simple edge fillets.

    Acceptance stays based on the faithful solid passed in.  The sharpened
    rebuild is used only when it is a valid manifold solid.
    """
    from reconstruct import check_manifold

    skipped = 0
    notes = []
    revolved_base = None
    revolved_axis = None
    patches = pt_list
    info = report.get("_profile_info")
    base_name = str(report.get("base", ""))
    high_mode = _high_level(_skip_fillets_level.get())
    if info is not None and base_name.startswith("revolved profile"):
        import revolved
        sharp, n_arcs = revolved.sharpen_revolved_solid_from_info(
            info, aggressive=high_mode)
        if n_arcs:
            revolved_base = sharp
            revolved_axis = report.get("_revolved_axis_used")
            skipped += n_arcs
            notes.append(f"{n_arcs} revolved profile fillet arc(s)")
            if report.get("_revolved_patches") is not None:
                patches = report["_revolved_patches"]
        else:
            return solid, report

    # A directly returned revolved profile has no later feature cuts.
    if (revolved_base is not None and report.get("cuts", 0) == 0
            and "_revolved_axis_used" not in report
            and report.get("_revolved_patches") is None):
        if revolved_base.isValid() and check_manifold(revolved_base) == 0:
            out = dict(report)
            out["volume"] = revolved_base.Volume()
            out["skip_fillets_applied"] = skipped
            out["skip_fillets_note"] = ", ".join(notes)
            applied = _skip_fillets_applied.get()
            if applied is not None:
                applied.append(skipped)
            print("  skip-fillets: omitted " + ", ".join(notes))
            return revolved_base, out

    # Med/High: revolved profiles recovered on the mesh axis (e.g. cone/torus
    # combinations) are not touched by Low.  Sharpen their recorded profile
    # fillet arcs with the same sharpener used for other revolved profiles.
    if (base_name.startswith("revolved profile (mesh axis)")
            and _med_level(_skip_fillets_level.get())):
        mesh_info = report.get("_mesh_axis_profile_info")
        if mesh_info is not None and report.get("cuts", 0) == 0:
            import revolved
            sharp, n_arcs = revolved.sharpen_revolved_solid_from_info(
                mesh_info, aggressive=high_mode)
            if (n_arcs and sharp is not None and sharp.isValid()
                    and check_manifold(sharp) == 0 and len(sharp.Solids()) == 1):
                out = dict(report)
                out["volume"] = sharp.Volume()
                out["skip_fillets_applied"] = n_arcs
                out["skip_fillets_note"] = (
                    f"{n_arcs} mesh-axis revolved profile fillet arc(s)")
                out["skip_fillets_med_extra"] = n_arcs
                applied = _skip_fillets_applied.get()
                if applied is not None:
                    applied.append(n_arcs)
                print("  skip-fillets: omitted " + out["skip_fillets_note"]
                      + (" (high)" if high_mode else " (med)"))
                return sharp, out
        return solid, report

    # High: tubular joints with integrated gusset-to-tube fillets, washouts,
    # and full-round gusset edge blends (e.g. Tent Frame).  Low/Med keep them.
    if base_name.startswith("tubular joint"):
        if not high_mode:
            return solid, report
        try:
            import tubular_joint
            if raw_triangles is not None and len(raw_triangles) >= 12:
                T_tj = raw_triangles
            else:
                comp_t = _component_triangles(faces, comp_fids)
                T_tj = comp_t[0] if comp_t is not None else None
            if T_tj is not None:
                tj_solid, tj_info = tubular_joint.recover_component(
                    T_tj, cyls=pt_list, spheres=spheres, tori=tori,
                    skip_fillets=True)
                if (tj_solid is not None and tj_info is not None
                        and tj_solid.isValid()
                        and check_manifold(tj_solid) == 0
                        and len(tj_solid.Solids()) == 1):
                    n_tube = int(tj_info.get("skipped_gusset_tube_fillets", 0) or 0)
                    n_edge = int(tj_info.get("skipped_gusset_edge_rounds", 0) or 0)
                    n_tj = n_tube + n_edge
                    if n_tj > 0:
                        tj_notes = []
                        if n_tube:
                            tj_notes.append(
                                f"{n_tube} gusset-to-tube fillet/washout group(s)")
                        if n_edge:
                            tj_notes.append(
                                f"{n_edge} gusset full-round edge blend(s)")
                        out = dict(report)
                        out["volume"] = tj_solid.Volume()
                        out["skip_fillets_applied"] = n_tj
                        out["skip_fillets_high_extra"] = n_tj
                        out["skip_fillets_note"] = ", ".join(tj_notes)
                        applied = _skip_fillets_applied.get()
                        if applied is not None:
                            applied.append(n_tj)
                        print("  skip-fillets: omitted "
                              + out["skip_fillets_note"] + " (high)")
                        return tj_solid, out
        except Exception as exc:
            print(f"  skip-fillets high: tubular-joint rebuild skipped: {exc}")
        return solid, report

    # Specialized recovery paths are outside this low-aggression prototype.
    if base_name.startswith(("section slabs", "revolved profile (mesh axis)")):
        return solid, report
    if base_name.startswith("revolved profile") and revolved_base is None:
        return solid, report

    contour_rounds = []
    tok_counter = _med_contour_rounds.set(contour_rounds)
    tok_contour = _med_contour_rebuild.set(
        _med_level(_skip_fillets_level.get())
        and base_name.startswith("outer contour"))
    try:
        rebuilt, rebuilt_report = assemble_component(
            patches, faces, bbox, spheres=spheres, tori=tori,
            comp_fids=comp_fids, cones=cones,
            _revolved_base=revolved_base,
            _revolved_axis=revolved_axis,
            _raw_triangles=raw_triangles,
            skip_fillets=True, _simplify_rebuild=True)
    except Exception as exc:
        print(f"  skip-fillets rebuild skipped: {exc}")
        return solid, report
    finally:
        _med_contour_rounds.reset(tok_counter)
        _med_contour_rebuild.reset(tok_contour)

    if (rebuilt is None or not rebuilt.isValid()
            or check_manifold(rebuilt) != 0 or len(rebuilt.Solids()) != 1):
        return solid, report

    for key, label in (
        ("skipped_edge_fillets", "edge fillet(s)"),
        ("skipped_corner_triples", "corner blend(s)"),
        ("skipped_torus_rims", "torus rim fillet(s)"),
        ("skipped_sphere_corners", "spherical corner blend(s)"),
    ):
        n = int(rebuilt_report.get(key, 0) or 0)
        if n:
            skipped += n
            notes.append(f"{n} {label}")

    n_contour = sum(contour_rounds) if _med_level(_skip_fillets_level.get()) else 0
    if n_contour:
        skipped += n_contour
        notes.append(f"{n_contour} contour corner round(s) (med)")

    # If the faithful solid used a revolved base but no arc was sharpened,
    # the rebuild above started from the tier stack and may differ.  Keep
    # the faithful solid unless something was actually omitted.
    if skipped <= 0:
        return solid, report
    if base_name.startswith("revolved profile") and revolved_base is None:
        # Rebuilt without the accepted revolved profile: do not replace it.
        return solid, report

    rebuilt_report["skip_fillets_applied"] = skipped
    rebuilt_report["skip_fillets_note"] = ", ".join(notes)
    applied = _skip_fillets_applied.get()
    if applied is not None:
        applied.append(skipped)
    print("  skip-fillets: omitted " + ", ".join(notes))
    return rebuilt, rebuilt_report


class _TorusCapFallback(Exception):
    """The restricted cap-fillet path failed; rerun the original assembly."""


_torus_cap_attempt = ContextVar("torus_cap_attempt", default=None)
_torus_caps_disabled = ContextVar("torus_caps_disabled", default=False)


def _with_torus_cap_fallback(fn):
    import functools

    @functools.wraps(fn)
    def wrapped(*args, **kwargs):
        if _torus_caps_disabled.get():
            return fn(*args, **kwargs)
        state = {"started": False, "retry": False}
        token = _torus_cap_attempt.set(state)
        try:
            try:
                result = fn(*args, **kwargs)
            except Exception as exc:
                if not state["started"]:
                    raise
                print(f"  torus cap fillet path failed: {exc}")
                state["retry"] = True
        finally:
            _torus_cap_attempt.reset(token)
        if not state["retry"]:
            return result
        print("  torus cap fillets: restoring original assembly")
        token = _torus_caps_disabled.set(True)
        try:
            return fn(*args, **kwargs)
        finally:
            _torus_caps_disabled.reset(token)
    return wrapped


def _torus_cap_exported_metrics(T, shape, input_path):
    """Measure the STEP representation with the final fidelity checker."""
    import io
    import os as _os
    from contextlib import redirect_stdout
    import cadquery as cq
    import fidelity

    path = _os.path.join(_os.path.dirname(input_path), "candidate.step")
    cq.exporters.export(shape.copy(), path)
    solids = cq.importers.importStep(path).solids().vals()
    if len(solids) != 1:
        raise ValueError("expected one exported solid")
    metrics = []
    with redirect_stdout(io.StringIO()):
        passed = fidelity.check(input_path, solids, metrics=metrics)
    if len(metrics) != 1:
        raise ValueError("expected one fidelity comparison")
    result = dict(metrics[0])
    result["passed"] = bool(passed)
    if not np.isfinite(result["deviation"]):
        raise ValueError("non-finite fidelity deviation")
    return result


@dedupe_rejection_logs
@_with_torus_cap_fallback
def assemble_component(pt_list, faces, bbox, spheres=None, tori=None, comp_fids=None, cones=None,
                      _revolved_base=None, _revolved_axis=None, _raw_triangles=None,
                      skip_fillets=False, _simplify_rebuild=False):
    """One connected component -> (cq.Solid, report dict) or (None, report).

    pt_list: cylinder patches whose face_ids fall in this component.
    bbox: (xmin,ymin,zmin,xmax,ymax,zmax) of the component's source faces.
    spheres, tori: optional primitives.py records of this component.  When
    both are empty/None the behaviour is exactly the hinge-only path.
    """
    if isinstance(skip_fillets, str) and not _simplify_rebuild:
        lvl = normalize_skip_fillets(skip_fillets)
        if lvl == "off":
            skip_fillets = False
        else:
            tok = _skip_fillets_level.set(lvl)
            try:
                return assemble_component(
                    pt_list, faces, bbox, spheres=spheres, tori=tori,
                    comp_fids=comp_fids, cones=cones,
                    _revolved_base=_revolved_base, _revolved_axis=_revolved_axis,
                    _raw_triangles=_raw_triangles, skip_fillets=True)
            finally:
                _skip_fillets_level.reset(tok)
    if skip_fillets and not _simplify_rebuild:
        import revolved
        token = revolved._record_profile.set(True)
        try:
            solid, report = assemble_component(
                pt_list, faces, bbox, spheres=spheres, tori=tori,
                comp_fids=comp_fids, cones=cones,
                _revolved_base=_revolved_base, _revolved_axis=_revolved_axis,
                _raw_triangles=_raw_triangles, skip_fillets=False)
        finally:
            revolved._record_profile.reset(token)
        if solid is None:
            return solid, report
        cur_level = _skip_fillets_level.get()
        if _high_level(cur_level):
            high_solid, high_report = _simplify_assembled_component(
                solid, report, pt_list, faces, bbox, spheres, tori,
                comp_fids, cones, _raw_triangles)
            # High includes every Med and Low omission, so when High changed
            # nothing Med/Low would omit nothing either.
            if not high_report.get("skip_fillets_applied"):
                return high_solid, high_report
            reason = _med_rejection_reason(solid, high_solid)
            if reason is None:
                return high_solid, high_report
            print(f"  skip-fillets high: result rejected ({reason}); "
                  "falling back to med for this component")
            tok_m = _skip_fillets_level.set("med")
            try:
                med_solid, med_report = _simplify_assembled_component(
                    solid, report, pt_list, faces, bbox, spheres, tori,
                    comp_fids, cones, _raw_triangles)
                if not med_report.get("skip_fillets_applied"):
                    return med_solid, med_report
                reason_m = _med_rejection_reason(solid, med_solid)
                if reason_m is None:
                    return med_solid, med_report
                print(f"  skip-fillets med: result rejected ({reason_m}); "
                      "falling back to low for this component")
                tok_l = _skip_fillets_level.set("low")
                try:
                    return _simplify_assembled_component(
                        solid, report, pt_list, faces, bbox, spheres, tori,
                        comp_fids, cones, _raw_triangles)
                finally:
                    _skip_fillets_level.reset(tok_l)
            finally:
                _skip_fillets_level.reset(tok_m)
        if _med_level(cur_level):
            med_solid, med_report = _simplify_assembled_component(
                solid, report, pt_list, faces, bbox, spheres, tori,
                comp_fids, cones, _raw_triangles)
            # The Med rebuild already includes every Low omission, so when
            # Med changed nothing the Low result is the faithful solid too.
            if not med_report.get("skip_fillets_applied"):
                return med_solid, med_report
            reason = _med_rejection_reason(solid, med_solid)
            if reason is None:
                return med_solid, med_report
            print(f"  skip-fillets med: result rejected ({reason}); "
                  "falling back to low for this component")
            tok = _skip_fillets_level.set("low")
            try:
                return _simplify_assembled_component(
                    solid, report, pt_list, faces, bbox, spheres, tori,
                    comp_fids, cones, _raw_triangles)
            finally:
                _skip_fillets_level.reset(tok)
        return _simplify_assembled_component(
            solid, report, pt_list, faces, bbox, spheres, tori,
            comp_fids, cones, _raw_triangles)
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
    contour_baked_fillets = set()
    contour_axis = None
    contour_cap_poly = None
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
        if _revolved_base is not None:
            base = _revolved_base
            report["base"] = "revolved profile (%d coaxial tiers)" % len(fams[0])
            info = getattr(_revolved_base, "_profile_info", None)
            if info is not None:
                report["_profile_info"] = info
                report["_revolved_axis_used"] = _revolved_axis
        elif (len(bosses) == 1 and bbox is not None
              and comp_fids is not None and len(comp_fids)):
            # A small cylindrical boss protruding from an extruded contour
            # (e.g. a side pin on a bracket) should not hijack the base body.
            try:
                _comp_data = _component_triangles(faces, comp_fids)
                if _comp_data is not None:
                    _Tc = _comp_data[0]
                    _lo = np.asarray(bbox[:3], float)
                    _cvol = abs(float(np.einsum(
                        "ij,ij->i", _Tc[:, 0] - _lo,
                        np.cross(_Tc[:, 1] - _lo, _Tc[:, 2] - _lo)).sum()) / 6.0)
                    if _cvol > 0 and base.Volume() < 0.5 * _cvol:
                        x0, y0, z0, x1, y1, z1 = bbox
                        _box = cq.Solid.makeBox(
                            x1 - x0, y1 - y0, z1 - z0, cq.Vector(x0, y0, z0))
                        _cb, _ca, _cbf, _ccp = _outer_contour_base(
                            _box, faces, comp_fids, bbox,
                            classes.get("fillet", []),
                            classes.get("concave_fillet", []),
                            return_cap=True, mid_section_fallback=False)
                        if (_ca is not None and _ccp is not None
                                and abs(_cb.Volume() - _cvol) < abs(base.Volume() - _cvol)):
                            base = _cb
                            contour_axis = _ca
                            contour_baked_fillets = _cbf
                            contour_cap_poly = _ccp
                            bosses = []
                            report["base"] = "outer contour"
                            report["outer_contour_axis"] = contour_axis
                            if contour_baked_fillets:
                                report["contour_baked_fillets"] = len(contour_baked_fillets)
            except Exception as exc:
                print(f"  outer contour boss-override skipped: {exc}")
    elif bbox is not None:
        x0, y0, z0, x1, y1, z1 = bbox
        base = cq.Solid.makeBox(x1 - x0, y1 - y0, z1 - z0, cq.Vector(x0, y0, z0))
        report["base"] = "bbox box"
        contour_baked_fillets = set()
        contour_axis = None
        contour_cap_poly = None
        if comp_fids is not None and len(comp_fids):
            try:
                base, contour_axis, contour_baked_fillets, contour_cap_poly = _outer_contour_base(
                    base, faces, comp_fids, bbox, classes.get("fillet", []),
                    classes.get("concave_fillet", []), return_cap=True)
                if contour_axis is not None:
                    report["base"] = "outer contour"
                    report["outer_contour_axis"] = contour_axis
                    if contour_baked_fillets:
                        report["contour_baked_fillets"] = len(contour_baked_fillets)
            except Exception as exc:
                print(f"  outer contour skipped: {exc}")
            n_bays = 0
            if contour_axis is not None and contour_cap_poly is None:
                try:
                    base, n_bays, _bay_outer_area, _bay_wall_levels = _cut_transverse_bays(
                        base, faces, comp_fids, bbox, contour_axis)
                    if n_bays:
                        report["transverse_bays"] = n_bays
                except Exception as exc:
                    print(f"  transverse bays skipped: {exc}")
                if n_bays:
                    try:
                        base, n_ibp = _cut_interior_blind_pockets(
                            base, faces, comp_fids, bbox, contour_axis,
                            _bay_outer_area, _bay_wall_levels)
                        if n_ibp:
                            report["interior_blind_pockets"] = n_ibp
                    except Exception as exc:
                        print(f"  interior blind pockets skipped: {exc}")
            if not n_bays:
                try:
                    base, n_steps = _cut_partial_edge_steps(
                        base, faces, comp_fids, bbox)
                    if n_steps:
                        report["edge_steps"] = n_steps
                except Exception as exc:
                    print(f"  partial edge steps skipped: {exc}")
    else:
        report["base"] = "none"
        return None, report

    def included_in_profile(feature):
        if _revolved_axis is None:
            return False
        import revolved
        return revolved.is_coaxial(feature, *_revolved_axis)

    n_cut = 0
    _hole_comp = _component_triangles(faces, comp_fids) if comp_fids is not None else None
    for pt in _dedup_hole_patches(classes.get("hole", [])):
        if included_in_profile(pt):
            continue
        cut_done = False
        if _hole_comp is not None:
            _T_h, _N_h = _hole_comp
            try:
                ext_tools = _build_open_hole_tool(
                    pt, base, _T_h, _N_h, comp_fids, bbox,
                    cones=cones, faces=faces)
            except Exception as exc:
                print(f"  open hole tool skipped: {exc}")
                ext_tools = None
            if ext_tools is not None:
                for cand_tool in ext_tools:
                    try:
                        cand = _clean_fillet_cut_result(
                            base.copy().cut(cand_tool, tol=FUZZ_TOL))
                        if len(cand.Solids()) > 1:
                            _tool_bbox = cand_tool.BoundingBox()
                            log_rejected_cut(
                                poly=np.array([[_tool_bbox.xmin, _tool_bbox.ymin, _tool_bbox.zmin],
                                               [_tool_bbox.xmax, _tool_bbox.ymax, _tool_bbox.zmax]]),
                                base=base, cand=cand, solids=len(cand.Solids()))
                        if (len(cand.Solids()) == 1 and cand.isValid()
                                and check_manifold(cand) == 0
                                and cand.Volume() < base.Volume()):
                            base = cand
                            cut_done = True
                            break
                    except Exception:
                        continue
        if not cut_done:
            base = base.cut(build_hole_tool(pt), tol=FUZZ_TOL)
        n_cut += 1
    n_planar_holes = 0
    for axis, lo_val, hi_val, pts_2d in _planar_through_hole_loops(
            faces, comp_fids, bbox, classes.get("hole", [])):
        try:
            pts_2d = clean_loop(pts_2d)
            tool = _arc_contour_solid(
                axis, lo_val - PRIM_EPS, hi_val + PRIM_EPS, pts_2d)
            cut = None
            if tool is not None:
                try:
                    candidate = _clean_fillet_cut_result(
                        base.copy().cut(tool, tol=FUZZ_TOL))
                    if len(candidate.Solids()) > 1:
                        log_rejected_cut(axis=axis, span=(lo_val, hi_val), poly=pts_2d,
                                         base=base, cand=candidate,
                                         solids=len(candidate.Solids()))
                    if (len(candidate.Solids()) == 1 and candidate.isValid()
                            and check_manifold(candidate) == 0
                            and candidate.Volume() < base.Volume()):
                        cut = candidate
                except Exception:
                    cut = None
            if cut is None:
                tool = build_planar_hole_tool(axis, lo_val, hi_val, pts_2d)
                cut = _clean_fillet_cut_result(base.cut(tool, tol=FUZZ_TOL))
            base = cut
            n_cut += 1
            n_planar_holes += 1
        except Exception as exc:
            print(f"  planar hole tool skipped: {exc}")
    report["planar_holes"] = n_planar_holes
    n_cone_cuts = 0
    for rec in (cones or []):
        if classify_cone(rec, faces) != "concave":
            continue
        # build_cone_cut_tool builds a full 360-deg cone solid; skip partial-arc
        # conical chamfers (e.g. 135-deg rib underside chamfers) so they don't
        # gouge the opposite side of the solid.
        span_deg = rec.get("angle_span_deg")
        if span_deg is not None and float(span_deg) < 300.0:
            continue
        if included_in_profile(rec):
            continue
        try:
            _T_c, _N_c = _hole_comp if _hole_comp is not None else (None, None)
            tool = build_cone_cut_tool(rec, bbox, T=_T_c, N=_N_c)
            base = base.cut(tool, tol=FUZZ_TOL)
            base = _clean_fillet_cut_result(base)
            n_cut += 1
            n_cone_cuts += 1
        except Exception as exc:
            print(f"  cone cut tool skipped: {exc}")
    report["cone_cuts"] = n_cone_cuts
    if bbox is not None and comp_fids is not None and len(comp_fids):
        try:
            base, n_pockets = _cut_planar_blind_pockets(
                base, faces, comp_fids, bbox, classes.get("hole", []),
                cones=cones, concave_fillets=classes.get("concave_fillet", []))
            if n_pockets:
                report["blind_pockets"] = n_pockets
                n_cut += n_pockets
        except Exception as exc:
            print(f"  blind pockets skipped: {exc}")
    if not bosses and bbox is not None and comp_fids is not None:
        perimeter = None
        if not _simplify_rebuild:
            try:
                perimeter = _build_perimeter_fillets(
                    base, faces, comp_fids, bbox, classes)
            except Exception as exc:
                print(f"  perimeter fillet construction skipped: {exc}")
                perimeter = None
        if perimeter is not None:
            base, n_rounded = perimeter
            report["rounded_corners"] = n_rounded
            report["cuts"] = n_cut + len(classes.get("fillet", [])) + n_rounded
            report["corner_triples"] = 0
            report["volume"] = base.Volume()
            report["manifold_bad_edges"] = check_manifold(base)
            return base, report
    def _is_protruding_rib_patch(pt):
        if contour_axis is None or contour_cap_poly is None:
            return False
        fids = pt.get("face_ids") or []
        if not fids:
            return False
        _axes = [j for j in range(3) if j != contour_axis]
        _pdata = _component_triangles(faces, fids)
        if _pdata is None:
            return False
        _cents = _pdata[0].mean(axis=1)
        if len(_cents) == 0:
            return False
        _in, _bd = _polygon_relation_2d(_cents[:, _axes], contour_cap_poly, 0.02)
        return float(np.mean((~_in) & (~_bd))) > 0.5

    remaining_fillets = [
        pt for pt in classes.get("fillet", [])
        if id(pt) not in contour_baked_fillets
        and not _is_protruding_rib_patch(pt)
        and not included_in_profile(pt)
    ]
    # Wide cylindrical arcs belong to the outer profile, not to edge-fillet
    # spandrels (whose tangent lines become parallel at 180 degrees). Keep
    # them in classes["fillet"] so contour construction can still bake them.
    profile_arcs = []
    edge_fillets = []
    for pt in remaining_fillets:
        span = float(pt["angle_span_deg"])
        if 1.0 < span < 175.0:
            edge_fillets.append(pt)
        else:
            profile_arcs.append(pt)
            print(f"  fillet cut skipped: span {span:.4f} deg outside (1, 175); "
                  "retained only as a profile arc")
    remaining_fillets = edge_fillets
    if profile_arcs:
        report["skipped_profile_arcs"] = len(profile_arcs)
    torus_cap_specs = []
    cap_original_fillets = remaining_fillets
    if (not bosses and not _simplify_rebuild and bbox is not None
            and _revolved_base is None and _revolved_axis is None
            and not report.get("transverse_bays")
            and not _torus_caps_disabled.get()
            and remaining_fillets and tori):
        try:
            remaining_fillets, torus_cap_specs = _prepare_torus_cap_fillets(
                remaining_fillets, tori, bbox)
        except Exception as exc:
            print(f"  torus cap fillet detection skipped: {exc}")
            remaining_fillets, torus_cap_specs = cap_original_fillets, []
    if torus_cap_specs:
        _torus_cap_attempt.get()["started"] = True
    if _simplify_rebuild and remaining_fillets:
        report["skipped_edge_fillets"] = len(remaining_fillets)
        remaining_fillets = []
    for pt in remaining_fillets:
        span = float(pt["angle_span_deg"])
        if not (1.0 < span < 175.0):
            print(f"  fillet cut skipped: unsupported span {span:.4f} deg")
            continue
        if report.get("transverse_bays"):
            try:
                cand = _clean_fillet_cut_result(
                    base.copy().cut(build_fillet_tool(pt), tol=FUZZ_TOL))
                if len(cand.Solids()) > 1:
                    log_rejected_cut(base=base, cand=cand, solids=len(cand.Solids()),
                                     poly=np.asarray([pt["point"]], dtype=float))
                if (len(cand.Solids()) == 1 and cand.isValid()
                        and check_manifold(cand) == 0
                        and _solid_tessellates(cand)):
                    base = cand
                    n_cut += 1
            except Exception:
                continue
        else:
            base = base.cut(build_fillet_tool(pt), tol=FUZZ_TOL)
            base = _clean_fillet_cut_result(base)
            n_cut += 1
    if torus_cap_specs:
        try:
            base, n_tcap = _apply_torus_cap_fillets(base, bbox, torus_cap_specs)
        except Exception as exc:
            raise _TorusCapFallback(str(exc)) from exc
        if n_tcap != len(torus_cap_specs):
            raise _TorusCapFallback("native cap fillet could not be applied")
        report["torus_cap_fillets"] = n_tcap
        n_cut += n_tcap
    triples = find_corner_triples(remaining_fillets)
    if _simplify_rebuild and triples:
        report["skipped_corner_triples"] = len(triples)
        triples = []
    for Q, trio in triples:
        R = max(float(t["radius"]) for t in trio)
        base = base.cut(build_corner_tool(Q, octant_signs(trio), R), tol=FUZZ_TOL)
        n_cut += 1
    spheres = list(spheres or [])
    tori = list(tori or [])
    if _revolved_axis is not None:
        # The revolved profile already contains coaxial rim fillets and caps.
        # Reapplying them can create invalid faces or refill a central bore.
        tori = [t for t in tori if not (
            _torus_is_rim(t) and included_in_profile(
                {"axis": t["axis"], "point": t["center"]}))]
        spheres = [sp for sp in spheres if not (
            len(bosses) == 1 and match_cap_sphere(sp, bosses[0]) is not None)]
    if spheres or tori:
        base, n_prim = _apply_primitives(base, bosses, bbox, triples,
                                         spheres, tori, report,
                                         skip_fillets=_simplify_rebuild)
        n_cut += n_prim
    if (not bosses and bbox is not None and comp_fids is not None
            and not _simplify_rebuild):
        try:
            base, n_rounded = _apply_rounded_outer_corners(
                base, faces, comp_fids, bbox, classes, triples, spheres,
                cones=cones)
        except Exception as exc:
            print(f"  rounded outer corners skipped: {exc}")
            n_rounded = 0
        if n_rounded:
            report["rounded_corners"] = n_rounded
            n_cut += n_rounded
    if (contour_axis is not None and contour_cap_poly is not None
            and bbox is not None and comp_fids is not None and len(comp_fids)):
        try:
            base, n_ribs = _fuse_interior_ribs(
                base, faces, comp_fids, bbox, contour_axis, contour_cap_poly)
            if n_ribs:
                report["interior_ribs"] = n_ribs
        except Exception as exc:
            print(f"  interior ribs skipped: {exc}")
    if (contour_axis is not None and bbox is not None
            and comp_fids is not None and len(comp_fids)):
        try:
            import tilted_features
            base, tf_stats = tilted_features.recover_tilted_and_floor_features(
                base, faces, comp_fids, bbox, contour_axis,
                _component_triangles, check_manifold, _solid_tessellates)
            if tf_stats:
                report.update(tf_stats)
                n_cut += sum(tf_stats.values())
        except Exception as exc:
            print(f"  tilted/floor features skipped: {exc}")
    report["cuts"] = n_cut
    report["corner_triples"] = len(triples)
    report["volume"] = base.Volume()
    report["manifold_bad_edges"] = check_manifold(base)
    if _simplify_rebuild:
        return base, report
    # Tier stacks approximate transitions with straight cones. Only retry
    # a single coaxial family when the completed assembly fails fidelity.
    single_hollow = False
    if _revolved_base is None and len(bosses) == 1 and classes.get("hole"):
        import revolved
        boss = bosses[0]
        single_hollow = any(
            revolved.is_coaxial(h, boss["axis"], boss["point"])
            for h in classes["hole"])
    if (_revolved_base is None and (len(bosses) >= 2 or single_hollow)
            and comp_fids is not None and len(comp_fids)):
        fams = coaxial_families(bosses)
        if len(fams) == 1:
            try:
                import revolved
                component = _component_triangles(faces, comp_fids)
                if component is not None:
                    T = component[0]
                    try:
                        before = revolved.compare(T, base)
                    except ValueError:
                        # An initial assembly that cannot be tessellated is
                        # still eligible for the revolved fallback.
                        before = None
                    if before is None or not before["passed"]:
                        extra_excl = (
                            list(cones or [])
                            + list(classes.get("concave_fillet", []))
                        )
                        profile_base = revolved.build_revolved_base(
                            fams[0], classes.get("hole", []), T, comp_fids,
                            extra_excluded=extra_excl)
                        if profile_base is not None:
                            largest = max(fams[0], key=lambda t: float(t["radius"]))
                            axis_info = (revolved._unit(largest["axis"]),
                                         np.asarray(largest["point"], float))
                            has_bore = (
                                any(revolved.is_coaxial(h, *axis_info)
                                    for h in classes.get("hole", []))
                                or any(revolved.is_coaxial(c, *axis_info)
                                       and classify_cone(c, faces) == "concave"
                                       for c in (cones or []))
                            )
                            candidate, candidate_report = assemble_component(
                                pt_list, faces, bbox, spheres=spheres, tori=tori,
                                comp_fids=comp_fids, cones=cones,
                                _revolved_base=profile_base,
                                _revolved_axis=axis_info if has_bore else None)
                            if candidate is not None:
                                after = revolved.compare(T, candidate)
                                strictly_better = (
                                    after is not None
                                    and (before is None
                                         or (after["deviation"] < before["deviation"]
                                             and after["volume_error"] < before["volume_error"]))
                                )
                                if (after is not None
                                        and (after["passed"] or strictly_better)
                                        and candidate.isValid()
                                        and check_manifold(candidate) == 0):
                                    info = getattr(profile_base, "_profile_info", None)
                                    if info is not None:
                                        candidate_report["_profile_info"] = info
                                        candidate_report["_revolved_axis_used"] = (
                                            axis_info if has_bore else None)
                                    return candidate, candidate_report
            except Exception as exc:
                print(f"  revolved profile skipped: {exc}")
    if _revolved_base is None and comp_fids is not None and len(comp_fids):
        import revolved_axes
        axes = [p["axis"] for p in pt_list
                if "axis" in p and p.get("type") != "plane"]
        axes += [t["axis"] for t in (tori or []) if "axis" in t]
        if any(not revolved_axes.is_axis_aligned(a) for a in axes):
            try:
                recovered = _recover_rotated_revolved(
                    pt_list, faces, bbox, base, comp_fids,
                    spheres=spheres, tori=tori, cones=cones)
                if recovered is not None:
                    return recovered
            except Exception as exc:
                print(f"  rotated revolved profile skipped: {exc}")
        # Profiles without an outer cylinder (cones, spheres, cone/torus
        # combinations) need an axis independent of cylindrical patches.
        # A conical inner wall can be misclassified as a cylindrical hole.
        # The recovered profile is accepted only if it matches the whole mesh.
        if (len(comp_fids) >= 12
                and (not bosses or spheres or tori or cones)):
            try:
                import revolved
                import revolved_loops

                component = _component_triangles(faces, comp_fids)
                if component is not None:
                    T = component[0]
                    try:
                        before = revolved.compare(T, base)
                    except ValueError:
                        before = None
                    if before is None or not before["passed"]:
                        recovered, axis_info = revolved_loops.recover_revolved(T)
                        if recovered is not None:
                            report = {
                                "base": "revolved profile (mesh axis)",
                                "boss": len(bosses),
                                "cuts": 0,
                                "corner_triples": 0,
                                "volume": recovered.Volume(),
                                "manifold_bad_edges": 0,
                            }
                            if _med_level(_skip_fillets_level.get()):
                                info = getattr(recovered, "_profile_info", None)
                                if info is not None:
                                    report["_mesh_axis_profile_info"] = info
                            return recovered, report
            except Exception as exc:
                print(f"  cylinder-free revolved profile skipped: {exc}")
        if len(comp_fids) >= 12:
            try:
                import revolved
                import section_slabs

                if _raw_triangles is not None and len(_raw_triangles) >= 12:
                    T = _raw_triangles
                else:
                    component = _component_triangles(faces, comp_fids)
                    T = component[0] if component is not None else None
                if T is not None:
                    try:
                        before = revolved.compare(T, base)
                    except ValueError:
                        before = None
                    need_slab = False
                    if before is None:
                        need_slab = True
                    elif not before["passed"]:
                        cbody = section_slabs._mesh_from_triangles(T)
                        climit = max(0.02, 0.005 * cbody["diag"])
                        euler_mismatch = section_slabs._solid_euler(base) != cbody["euler"]
                        if (before["volume_error"] > 0.05
                                or euler_mismatch
                                or before["deviation"] > 4.0 * climit):
                            need_slab = True
                    if need_slab:
                        try:
                            import tubular_joint
                            tj_solid, tj_info = tubular_joint.recover_component(
                                T, cyls=pt_list, spheres=spheres, tori=tori)
                        except Exception as exc:
                            print(f"  tubular-joint recovery skipped: {exc}")
                            tj_solid, tj_info = None, None
                        if tj_solid is not None:
                            tj_after = tj_info["compare"]
                            tj_better = (
                                tj_after["passed"]
                                or before is None
                                or (tj_after["volume_error"] < before["volume_error"]
                                    and tj_after["deviation"] < before["deviation"])
                            )
                            if (tj_better and tj_solid.isValid()
                                    and check_manifold(tj_solid) == 0):
                                report = {
                                    "base": (
                                        f"tubular joint (arms={tj_info['n_arms']}, "
                                        f"gussets={tj_info['n_gussets']})"
                                    ),
                                    "boss": len(bosses),
                                    "cuts": tj_info["n_diag_holes"],
                                    "corner_triples": 0,
                                    "volume": tj_solid.Volume(),
                                    "manifold_bad_edges": 0,
                                }
                                return tj_solid, report
                        recovered, info = section_slabs.recover_component(
                            T, cones=cones)
                        if recovered is not None:
                            after = info["compare"]
                            keep_cap = False
                            if (not after["passed"] and before is not None
                                    and report.get("torus_cap_fillets")):
                                try:
                                    import tempfile
                                    with tempfile.TemporaryDirectory(
                                            prefix="cadrev_cap_compare_") as td:
                                        input_path = os.path.join(td, "input.stl")
                                        tris = np.asarray(T, dtype=float).reshape(-1, 3, 3)
                                        vertices = tris.reshape(-1, 3)
                                        stl_io.write_binary_stl(
                                            input_path, vertices,
                                            np.arange(len(vertices)).reshape(-1, 3))
                                        cap_metrics = _torus_cap_exported_metrics(
                                            T, base, input_path)
                                        slab_metrics = _torus_cap_exported_metrics(
                                            T, recovered, input_path)
                                    if (not base.isValid() or check_manifold(base) != 0
                                            or not cap_metrics["topology"]):
                                        raise ValueError("invalid cap-fillet solid or topology")
                                    keep_cap = (
                                        cap_metrics["passed"]
                                        or (not slab_metrics["passed"]
                                            and cap_metrics["deviation"]
                                            < slab_metrics["deviation"]))
                                    print(
                                        "  torus cap fillet comparison: "
                                        f"analytic deviation={cap_metrics['deviation']:.4f} mm, "
                                        f"section slabs deviation={slab_metrics['deviation']:.4f} mm; "
                                        + ("keeping analytic solid" if keep_cap
                                           else "using previous selection"))
                                except Exception as exc:
                                    _torus_cap_attempt.get()["retry"] = True
                                    raise _TorusCapFallback(str(exc)) from exc
                            better = (
                                after["passed"]
                                or before is None
                                or (after["volume_error"] < before["volume_error"]
                                    and after["deviation"] < before["deviation"])
                                or (after["volume_error"] < 0.5 * before["volume_error"]
                                    and after["deviation"] <= 1.05 * before["deviation"])
                            )
                            if (better and not keep_cap and recovered.isValid()
                                    and check_manifold(recovered) == 0):
                                report = {
                                    "base": (
                                        f"section slabs (axis={info['axis']}, "
                                        f"slabs={info['n_slabs']})"
                                    ),
                                    "boss": len(bosses),
                                    "cuts": 0,
                                    "corner_triples": 0,
                                    "volume": recovered.Volume(),
                                    "manifold_bad_edges": 0,
                                }
                                return recovered, report
            except Exception as exc:
                print(f"  section-slab recovery skipped: {exc}")
    return base, report


def component_bboxes(faces, lab, n_comp):
    """-> {comp_id: (xmin,ymin,zmin,xmax,ymax,zmax)} of face groups."""
    if isinstance(faces, stl_io.BinaryMesh):
        P = faces.face_vertices()
        labels = np.asarray(lab, dtype=np.int64)
        if len(P) == 0:
            return {}
        _, first, inv = np.unique(labels, return_index=True, return_inverse=True)
        inv = inv.reshape(-1)
        lo = np.full((len(first), 3), np.inf)
        hi = np.full((len(first), 3), -np.inf)
        np.minimum.at(lo, inv, P.min(axis=1))
        np.maximum.at(hi, inv, P.max(axis=1))
        out = {}
        for j in np.argsort(first):
            c = int(labels[first[j]])
            out[c] = tuple(lo[j]) + tuple(hi[j])
        return out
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


def assemble_main(json_paths, out_path="assembled.step", verbose=True,
                  skip_fillets=False):
    level = normalize_skip_fillets(skip_fillets)
    token = _skip_fillets_level.set(level if level != "off" else "low")
    try:
        return _assemble_main_impl(json_paths, out_path=out_path, verbose=verbose,
                                   skip_fillets=level != "off")
    finally:
        _skip_fillets_level.reset(token)


def _assemble_main_impl(json_paths, out_path="assembled.step", verbose=True,
                       skip_fillets=False):
    """Load hinge patch JSONs, assemble one solid per patch-bearing mesh
    component, export a compound. -> (n_solids, ok)."""
    import cadquery as cq

    patches = []
    prims = defaultdict(lambda: {"spheres": [], "tori": [], "cones": []})
    for p in json_paths:
        with open(p) as fh:
            doc = json.load(fh)
        if doc.get("schema") != 1:
            raise ValueError(f"unexpected schema in {p}: {doc.get('schema')}")
        # cone_fit.py documents carry "cones", not hinge "patches".
        # Assembly does not build cones; ignore those files so a mixed
        # input list does not crash. Hinge/planes docs still require patches.
        # primitives.py documents carry optional "spheres"/"tori"; they are
        # collected per source and applied only to components that hinge
        # patches already gave a base solid.
        if "patches" not in doc:
            if "cones" in doc or "spheres" in doc or "tori" in doc:
                if "source" in doc:
                    key = os.path.abspath(str(doc["source"]))
                    prims[key]["spheres"].extend(doc.get("spheres") or [])
                    prims[key]["tori"].extend(doc.get("tori") or [])
                    prims[key]["cones"].extend(doc.get("cones") or [])
                continue
            raise KeyError(f"{p}: missing 'patches'")
        for pt in doc["patches"]:
            pt["_source"] = doc["source"]
            patches.append(pt)
    by_source = defaultdict(list)
    for pt in patches:
        by_source[pt["_source"]].append(pt)

    # A full sphere or a cone may be represented only by primitive records.
    # Include such sources only for the verified revolved fallback.
    primitive_only = set()
    for src, records in prims.items():
        if src not in by_source and any(records.values()) and stl_io.is_stl(src):
            by_source[src] = []
            primitive_only.add(src)

    if not patches and not primitive_only:
        print("SUMMARY: 0 patches -- NOTHING TO ASSEMBLE, no output written")
        return 0, True

    solids = []
    for src in sorted(by_source, key=str):
        faces = stl_io.try_load_binary_mesh(src)
        if faces is None:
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
        src_prims = prims.get(os.path.abspath(str(src)),
                              {"spheres": [], "tori": [], "cones": []})
        sph_groups = defaultdict(list)
        tor_groups = defaultdict(list)
        cone_groups = defaultdict(list)
        for rec in src_prims["spheres"]:
            sph_groups[_prim_component(rec, lab)].append(rec)
        for rec in src_prims["tori"]:
            tor_groups[_prim_component(rec, lab)].append(rec)
        for rec in src_prims["cones"]:
            cone_groups[_prim_component(rec, lab)].append(rec)
        cavity_components = set()
        if stl_io.is_stl(src) and len(lab):
            try:
                import revolved_loops

                component_ids = [int(c) for c in np.unique(lab)]
                if len(component_ids) > 1:
                    all_triangles = _component_triangles(faces, np.arange(len(faces)))
                    if all_triangles is not None:
                        all_T = all_triangles[0]
                        lab_array = np.asarray(lab)
                        shell_tris = [all_T[lab_array == c] for c in component_ids]
                        volumes = [revolved_loops.signed_volume(t) for t in shell_tris]
                        if any(v < 0 for v in volumes) and any(v > 0 for v in volumes):
                            for group in revolved_loops.cavity_groups(shell_tris):
                                if len(group) < 2:
                                    continue
                                combined = np.concatenate([shell_tris[i] for i in group])
                                recovered = revolved_loops.build_multi_loop(combined)
                                if recovered is None:
                                    continue
                                members = [component_ids[i] for i in group]
                                cavity_components.update(members)
                                solids.append(recovered)
                                if verbose:
                                    print(f"  component {members[0]}: "
                                          f"base=revolved profile with {len(group) - 1} "
                                          f"internal cavity(s) -> vol={recovered.Volume():.4f} "
                                          "manifold=YES")
            except Exception as exc:
                print(f"  revolved cavity skipped: {exc}")

        # Primitive-only components are eligible only when the mesh itself
        # yields a verified solid of revolution.
        primitive_components = set(sph_groups) | set(tor_groups) | set(cone_groups)
        for c in sorted(primitive_components):
            if c < 0 or c in groups or c in cavity_components:
                continue
            try:
                import revolved_loops

                c_fids = np.flatnonzero(lab == c)
                component = _component_triangles(faces, c_fids)
                if component is None:
                    continue
                recovered, _ = revolved_loops.recover_revolved(component[0])
                if recovered is not None:
                    solids.append(recovered)
                    if verbose:
                        print(f"  component {c}: base=revolved profile (mesh axis) "
                              f"-> vol={recovered.Volume():.4f} manifold=YES")
            except Exception as exc:
                print(f"  primitive revolved profile skipped: {exc}")

        raw_by_comp = {}
        if stl_io.is_stl(src):
            try:
                import fidelity as _fid
                raw_bodies = _fid._load_input(src)
                for c, bb in bboxes.items():
                    bb_lo = np.asarray(bb[:3], dtype=float)
                    bb_hi = np.asarray(bb[3:], dtype=float)
                    best_rb = None
                    best_err = 0.25
                    for rb in raw_bodies:
                        err = float(max(
                            np.max(np.abs(rb["lo"] - bb_lo)),
                            np.max(np.abs(rb["hi"] - bb_hi)),
                        ))
                        if err < best_err:
                            best_err = err
                            best_rb = rb
                    if best_rb is not None:
                        raw_by_comp[c] = best_rb["v"][best_rb["f"]]
            except Exception:
                raw_by_comp = {}

        for c in sorted(groups):
            if c in cavity_components:
                continue
            c_fids = np.flatnonzero(lab == c)
            if sph_groups.get(c) or tor_groups.get(c) or cone_groups.get(c):
                try:
                    sol, rep = assemble_component(
                        groups[c], faces, bboxes.get(c),
                        spheres=sph_groups.get(c), tori=tor_groups.get(c),
                        comp_fids=c_fids, cones=cone_groups.get(c),
                        _raw_triangles=raw_by_comp.get(c),
                        skip_fillets=skip_fillets)
                except Exception:
                    if not sph_groups.get(c):
                        raise
                    # An initial tier stack can fail before reaching the
                    # revolved fallback. Recover the complete spherical
                    # profile directly, accepting only a verified solid.
                    try:
                        import revolved_loops

                        component = _component_triangles(faces, c_fids)
                        recovered = (revolved_loops.recover_revolved(component[0])[0]
                                     if component is not None else None)
                    except Exception:
                        recovered = None
                    if (recovered is None or not any(
                            f.geomType() == "SPHERE" for f in recovered.Faces())):
                        raise
                    solids.append(recovered)
                    if verbose:
                        print(f"  component {c}: base=revolved profile (mesh axis) "
                              f"-> vol={recovered.Volume():.4f} manifold=YES")
                    continue
            else:
                sol, rep = assemble_component(
                    groups[c], faces, bboxes.get(c), comp_fids=c_fids,
                    _raw_triangles=raw_by_comp.get(c),
                    skip_fillets=skip_fillets)
            if sol is None:
                print(f"  component {c}: NO BASE ({rep}) -- skipped")
                continue
            solids.append(sol)
            if verbose:
                ph = rep.get("planar_holes", 0)
                cc = rep.get("cone_cuts", 0)
                ph_str = f" planar_holes={ph}" if ph else ""
                cc_str = f" cone_cuts={cc}" if cc else ""
                rc = rep.get("rounded_corners", 0)
                if rc:
                    cc_str += f" rounded_corners={rc}"
                if rep.get("edge_steps"):
                    cc_str += f" edge_steps={rep['edge_steps']}"
                if rep.get("blind_pockets"):
                    cc_str += f" blind_pockets={rep['blind_pockets']}"
                print(f"  component {c}: base={rep['base']} "
                      f"holes={rep.get('hole', 0)}{ph_str}{cc_str} fillets={rep.get('fillet', 0)} "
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

