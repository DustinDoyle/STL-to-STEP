#!/usr/bin/env python3
"""feature_classify.py -- dihedral measurement and cylinder feature labels.

Report-only helpers (FILLETS.md option A).  Nothing here is called by
planes.py, hinge.py or reconstruct.py, so emitted solids and the patch
JSON written by those tools are unchanged unless a caller asks for
classification.

Dihedral
--------
planes.py stores a canonical normal whose dominant component is positive,
so the stored sign is not a consistent outward orientation.  For two
plane patches that share a mesh edge, the shared-edge vertices fix the
join.  Each stored normal is reoriented to the outward normal of that
patch's source faces (STL faces are orientation-normalised by stl_io;
STEP faces keep the B-Rep orientation).  The off-edge vertices of the
other patch then say which side of the first plane that patch occupies:

  * other patch lies behind the outward normal  -> convex edge
  * other patch lies in front of the outward normal -> concave edge

The reported dihedral is the angle between those outward normals
(0..180 deg).  A cube edge measures 90 deg and is convex.  The interior
angle is 180 - normal_angle on a convex edge and 180 + normal_angle on a
concave edge.

Cylinder labels
---------------
  * hole   -- full or near-full cylinder, concave (outward normals point
              toward the axis)
  * boss   -- full or near-full cylinder, convex (outward normals point
              away from the axis)
  * fillet -- angular span about 70..110 deg, edge-adjacent to two
              supporting plane patches whose outward-normal angle and
              convex/concave sense agree with the cylinder
  * unknown -- otherwise

Supporting planes are plane patches that share a mesh edge with the
cylinder and do not reuse the cylinder's own faces.  planes.py groups
every face, including tessellated cylinder facets, so those facet
"planes" overlap the cylinder face_ids and are ignored.  Flank planes
are the supporting planes whose normal is perpendicular to the cylinder
axis (end caps are parallel to the axis).

The cylinder patches classified here are the ones hinge.py already
accepted, including the cluster residual gates and the face-band support
check.  This module does not refit or loosen those gates.

Optional key written only by classify_cylinder_patches:
  feature_class: "fillet" | "hole" | "boss" | "unknown"
"""
from dataclasses import dataclass, field

import numpy as np

DEC = 6
FILLET_SPAN = (70.0, 110.0)
NEAR_FULL_SPAN = 330.0  # coarse full cylinders report ~346 deg
# flank plane normal is perpendicular to the cylinder axis
FLANK_AXIS_DOT = 0.25
# supporting plane is tangent to the cylinder: axis-to-plane distance ~ R
TANGENT_REL = 0.08
TANGENT_ABS = 0.25
# outward-normal angle between the two flanks vs the cylinder span
DIHEDRAL_SPAN_TOL = 20.0


def _key(p):
    return (round(float(p[0]), DEC), round(float(p[1]), DEC), round(float(p[2]), DEC))


@dataclass
class MeshModel:
    """Source faces indexed in the same order as patch face_ids."""
    path: str
    normals: list          # outward unit normal per face
    verts: list            # vertex keys per face
    edges: list            # list of (key, key) edges per face
    centers: list
    areas: list


def load_mesh(path, dec=DEC):
    """Load STEP or STL faces.  STL orientation is normalised outward."""
    import stl_io
    faces = stl_io.load_faces(path)
    normals, verts, edges, centers, areas = [], [], [], [], []
    for f in faces:
        try:
            n = f.normalAt()
            nt = np.array([n.x, n.y, n.z], float)
            ln = np.linalg.norm(nt)
            nt = nt / ln if ln else nt
        except Exception:
            nt = np.zeros(3)
        normals.append(nt)
        vk = []
        for v in f.Vertices():
            c = v.Center()
            vk.append((round(c.x, dec), round(c.y, dec), round(c.z, dec)))
        verts.append(vk)
        ek = []
        try:
            for e in f.Edges():
                ev = []
                for v in e.Vertices():
                    c = v.Center()
                    ev.append((round(c.x, dec), round(c.y, dec), round(c.z, dec)))
                if len(ev) >= 2 and ev[0] != ev[-1]:
                    a, b = ev[0], ev[-1]
                    ek.append((a, b) if a <= b else (b, a))
                elif len(ev) == 2 and ev[0] != ev[1]:
                    a, b = ev
                    ek.append((a, b) if a <= b else (b, a))
        except Exception:
            ek = []
        if not ek and len(vk) == 3:
            for i in range(3):
                a, b = vk[i], vk[(i + 1) % 3]
                if a != b:
                    ek.append((a, b) if a <= b else (b, a))
        edges.append(ek)
        c = f.Center()
        centers.append(np.array([c.x, c.y, c.z], float))
        try:
            ar = f.Area() if callable(f.Area) else f.Area
        except Exception:
            ar = 0.0
        areas.append(float(ar))
    return MeshModel(path, normals, verts, edges, centers, areas)


def _patch_face_ids(patch):
    return [int(i) for i in patch.get("face_ids", [])]


def patch_outward_normal(patch, mesh):
    """Area-weighted outward normal of the patch's source faces.

    Falls back to the stored plane normal when the faces are missing.
    """
    acc = np.zeros(3)
    for i in _patch_face_ids(patch):
        if 0 <= i < len(mesh.normals):
            acc += mesh.normals[i] * max(mesh.areas[i], 0.0)
    ln = np.linalg.norm(acc)
    if ln > 1e-12:
        return acc / ln
    n = np.asarray(patch.get("normal", (0.0, 0.0, 0.0)), float)
    ln = np.linalg.norm(n)
    return n / ln if ln else n


def orient_normal_consistently(stored, outward):
    """Flip a canonical stored normal so it agrees with the outward normal."""
    s = np.asarray(stored, float)
    ln = np.linalg.norm(s)
    if ln == 0:
        return np.asarray(outward, float)
    s = s / ln
    o = np.asarray(outward, float)
    if np.dot(s, o) < 0:
        s = -s
    return s


def _patch_edges(patch, mesh):
    out = set()
    for i in _patch_face_ids(patch):
        if 0 <= i < len(mesh.edges):
            out.update(mesh.edges[i])
    return out


def _patch_vertices(patch, mesh):
    out = set()
    for i in _patch_face_ids(patch):
        if 0 <= i < len(mesh.verts):
            out.update(mesh.verts[i])
    return out


def shared_edge_vertices(patch_a, patch_b, mesh):
    """Vertices of mesh edges shared by the two patches."""
    shared = _patch_edges(patch_a, mesh) & _patch_edges(patch_b, mesh)
    verts = set()
    for a, b in shared:
        verts.add(a)
        verts.add(b)
    return verts, shared


def patches_share_edge(patch_a, patch_b, mesh):
    _, shared = shared_edge_vertices(patch_a, patch_b, mesh)
    return len(shared) > 0


def _off_edge_points(patch, mesh, edge_verts):
    """Patch vertices that are not on the shared edge."""
    pts = []
    for k in _patch_vertices(patch, mesh):
        if k not in edge_verts:
            pts.append(np.array(k, float))
    return pts


def measure_dihedral(plane_a, plane_b, mesh):
    """Dihedral between two plane patches that share a mesh edge.

    Shared edge vertices locate the join and the vertices of each patch
    that lie off that edge.  Stored canonical normals are reoriented to
    the outward face normals, so the sign no longer depends on planes.py's
    dominant-component convention.

    Returns a dict:
      adjacent: bool
      dihedral_deg: angle between outward normals, degrees, or None
      interior_angle_deg: interior dihedral, or None
      convex: True / False / None
      normal_a, normal_b: outward-oriented unit normals
    """
    edge_verts, shared = shared_edge_vertices(plane_a, plane_b, mesh)
    out_a = patch_outward_normal(plane_a, mesh)
    out_b = patch_outward_normal(plane_b, mesh)
    na = orient_normal_consistently(plane_a.get("normal", out_a), out_a)
    nb = orient_normal_consistently(plane_b.get("normal", out_b), out_b)
    # Prefer the mesh outward direction when the stored normal is usable;
    # the oriented stored normal matches it, and the mesh normal is the
    # one known to point out of the material.
    if np.linalg.norm(out_a) > 0.5:
        na = out_a
    if np.linalg.norm(out_b) > 0.5:
        nb = out_b

    result = {
        "adjacent": len(shared) > 0,
        "dihedral_deg": None,
        "interior_angle_deg": None,
        "convex": None,
        "normal_a": [float(x) for x in na],
        "normal_b": [float(x) for x in nb],
        "n_shared_edges": len(shared),
    }
    if not shared:
        return result

    dot = float(np.clip(np.dot(na, nb), -1.0, 1.0))
    normal_angle = float(np.degrees(np.arccos(dot)))
    result["dihedral_deg"] = normal_angle

    edge_pt = np.mean([np.array(k, float) for k in edge_verts], axis=0)
    pts_b = _off_edge_points(plane_b, mesh, edge_verts)
    pts_a = _off_edge_points(plane_a, mesh, edge_verts)
    sides = []
    if pts_b:
        pb = np.mean(pts_b, axis=0)
        sides.append(float(np.dot(pb - edge_pt, na)))
    if pts_a:
        pa = np.mean(pts_a, axis=0)
        sides.append(float(np.dot(pa - edge_pt, nb)))
    convex = None
    if sides:
        # both sides should agree; use the mean signed side
        side = float(np.mean(sides))
        if side < -1e-7:
            convex = True
        elif side > 1e-7:
            convex = False
    result["convex"] = convex
    if convex is True:
        result["interior_angle_deg"] = 180.0 - normal_angle
    elif convex is False:
        result["interior_angle_deg"] = 180.0 + normal_angle
    else:
        result["interior_angle_deg"] = 180.0 - normal_angle
    return result


def cylinder_orientation(cyl, mesh):
    """'convex', 'concave', or None from outward face normals vs the axis.

    Convex: outward normals point away from the axis (boss, external fillet).
    Concave: outward normals point toward the axis (hole, internal fillet).
    """
    axis = np.asarray(cyl["axis"], float)
    ln = np.linalg.norm(axis)
    if ln == 0:
        return None, 0.0
    axis = axis / ln
    point = np.asarray(cyl["point"], float)
    score = 0.0
    weight = 0.0
    for i in _patch_face_ids(cyl):
        if not (0 <= i < len(mesh.normals)):
            continue
        radial = mesh.centers[i] - point
        radial = radial - axis * np.dot(radial, axis)
        rn = np.linalg.norm(radial)
        if rn < 1e-12:
            continue
        radial = radial / rn
        w = max(mesh.areas[i], 1e-12)
        score += w * float(np.dot(mesh.normals[i], radial))
        weight += w
    if weight == 0:
        return None, 0.0
    mean = score / weight
    if mean > 0.15:
        return "convex", mean
    if mean < -0.15:
        return "concave", mean
    return None, mean


def _is_near_full(cyl):
    if cyl.get("full_circle"):
        return True
    return float(cyl.get("angle_span_deg", 0.0)) >= NEAR_FULL_SPAN


def _plane_point(patch, mesh):
    ids = _patch_face_ids(patch)
    pts = [mesh.centers[i] for i in ids if 0 <= i < len(mesh.centers)]
    if pts:
        return np.mean(pts, axis=0)
    # offset is n_canon . x
    n = np.asarray(patch["normal"], float)
    ln = np.linalg.norm(n)
    if ln == 0:
        return np.zeros(3)
    return n / ln * float(patch.get("offset", 0.0))


def _axis_plane_signed_distance(cyl, plane, mesh):
    """Signed distance from the cylinder axis point to the plane.

    Positive means the axis lies on the outward side of the plane.
    """
    n = patch_outward_normal(plane, mesh)
    p = _plane_point(plane, mesh)
    axis_pt = np.asarray(cyl["point"], float)
    return float(np.dot(n, axis_pt - p)), n


@dataclass
class FilletFeature:
    """One cylindrical patch classified as a fillet candidate."""
    radius: float
    axis: list
    point: list
    angle_span_deg: float
    convex: bool
    adjacent_planes: list = field(default_factory=list)
    dihedral_deg: float = None
    orientation: str = None


def _flank_planes(cyl, planes, mesh):
    """Adjacent supporting planes whose normals are perpendicular to the axis."""
    cyl_faces = set(_patch_face_ids(cyl))
    axis = np.asarray(cyl["axis"], float)
    ln = np.linalg.norm(axis)
    axis = axis / ln if ln else axis
    radius = float(cyl["radius"])
    flanks = []
    for idx, pl in enumerate(planes):
        if pl.get("type") != "plane":
            continue
        if cyl_faces.intersection(_patch_face_ids(pl)):
            continue
        if not patches_share_edge(cyl, pl, mesh):
            continue
        signed, n = _axis_plane_signed_distance(cyl, pl, mesh)
        if abs(float(np.dot(n, axis))) > FLANK_AXIS_DOT:
            continue
        dist = abs(signed)
        tol = max(TANGENT_ABS, TANGENT_REL * radius)
        if abs(dist - radius) > tol:
            continue
        flanks.append((idx, pl, n, signed))
    return flanks


def classify_cylinder(cyl, planes, mesh):
    """Classify one cylinder patch.

    Returns (label, info) where label is fillet, hole, boss or unknown.
    """
    orient, score = cylinder_orientation(cyl, mesh)
    span = float(cyl.get("angle_span_deg", 0.0))
    info = {
        "orientation": orient,
        "orientation_score": float(score),
        "angle_span_deg": span,
        "adjacent_planes": [],
        "dihedral_deg": None,
        "edge_convex": None,
    }
    if _is_near_full(cyl):
        if orient == "concave":
            return "hole", info
        if orient == "convex":
            return "boss", info
        return "unknown", info

    lo, hi = FILLET_SPAN
    if not (lo <= span <= hi):
        return "unknown", info

    flanks = _flank_planes(cyl, planes, mesh)
    info["adjacent_planes"] = [idx for idx, _, _, _ in flanks]
    if len(flanks) < 2:
        return "unknown", info

    # If more than two flank planes, take the pair whose outward-normal
    # angle is closest to the cylinder span.
    best = None
    for i in range(len(flanks)):
        for j in range(i + 1, len(flanks)):
            ni, nj = flanks[i][2], flanks[j][2]
            ang = float(np.degrees(np.arccos(np.clip(np.dot(ni, nj), -1.0, 1.0))))
            err = abs(ang - span)
            if best is None or err < best[0]:
                best = (err, ang, flanks[i], flanks[j])
    err, ang, fa, fb = best
    info["dihedral_deg"] = ang
    info["adjacent_planes"] = [fa[0], fb[0]]
    if err > DIHEDRAL_SPAN_TOL:
        return "unknown", info

    # Axis side relative to each flank's outward normal.
    # signed < 0: axis is behind the outward normal (inside) -> convex edge
    # signed > 0: axis is in front of the outward normal (outside) -> concave edge
    sa, sb = fa[3], fb[3]
    if sa < -1e-7 and sb < -1e-7:
        edge_convex = True
    elif sa > 1e-7 and sb > 1e-7:
        edge_convex = False
    else:
        edge_convex = None
    info["edge_convex"] = edge_convex

    if orient == "convex" and edge_convex is True:
        return "fillet", info
    if orient == "concave" and edge_convex is False:
        return "fillet", info
    return "unknown", info


def classify_cylinder_patches(path, cylinder_patches, plane_patches, mesh=None):
    """Return copies of cylinder patches with additive feature_class.

    Input patches are not modified.  Existing keys are preserved.
    """
    if mesh is None:
        mesh = load_mesh(path)
    out = []
    features = []
    for cyl in cylinder_patches:
        label, info = classify_cylinder(cyl, plane_patches, mesh)
        cp = dict(cyl)
        cp["feature_class"] = label
        out.append(cp)
        if label == "fillet":
            features.append(FilletFeature(
                radius=float(cyl["radius"]),
                axis=[float(x) for x in cyl["axis"]],
                point=[float(x) for x in cyl["point"]],
                angle_span_deg=float(cyl["angle_span_deg"]),
                convex=(info["orientation"] == "convex"),
                adjacent_planes=list(info["adjacent_planes"]),
                dihedral_deg=info["dihedral_deg"],
                orientation=info["orientation"],
            ))
    return out, features


def main(argv=None):
    import argparse
    import contextlib
    import io
    import json
    import hinge
    from planes import plane_patches as extract_planes

    ap = argparse.ArgumentParser(description="Classify cylinder patches (report only).")
    ap.add_argument("source")
    ap.add_argument("--min-fam", type=int, default=50)
    ap.add_argument("--json-out", default=None)
    args = ap.parse_args(argv)

    import os
    import tempfile
    fd, jp = tempfile.mkstemp(suffix=".json", prefix="feat_")
    os.close(fd)
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            hinge.main(args.source, json_out=jp, min_fam=args.min_fam)
        with open(jp) as fh:
            cyls = json.load(fh)["patches"]
    finally:
        os.remove(jp)
    planes, _ = extract_planes(args.source)
    labeled, feats = classify_cylinder_patches(args.source, cyls, planes)
    for i, p in enumerate(labeled):
        print(f"{i}: {p['feature_class']:8s}  R={p['radius']:.4f}  "
              f"span={p['angle_span_deg']:.2f}  full={p['full_circle']}")
    print(f"fillet features: {len(feats)}")
    if args.json_out:
        with open(args.json_out, "w") as fh:
            json.dump({"patches": labeled}, fh, indent=1)


if __name__ == "__main__":
    import sys
    main(sys.argv[1:])
