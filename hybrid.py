#!/usr/bin/env python3
"""hybrid.py -- optional hybrid residual-mesh path.

Not called by reconstruct.main or the reconstruct CLI.  The default
reconstruction path stays additive and unchanged.

Hybrid result
-------------
  * parametric solid(s) for the recovered features
      - classified fillets on a recovered axis-aligned box:
        FeatureTree(base box) with the step-3 fillet tools
        (convex -> cut, concave -> fuse)
      - otherwise: the primitives the existing builders already make
        (build_cylinder for cylinder patches, build_boxes for boxes)
  * residual mesh islands for the source faces the parametric solid
    does not represent, each simplified toward a target fraction of
    its triangle count (default 0.3, i.e. keep about 30%)

Covered vs residual
-------------------
A source triangle is covered when all three of its vertices lie on the
boundary of the parametric solid (distance to the solid's shells below
a small tolerance).  The centroid is not used: a flat triangle on a
curved surface has its centroid off that surface by the chord height.
Everything else is residual.  Residual triangles are split into islands
by shared edges.  An island is reported as closed only when every one
of its edges is shared by two of its own triangles; open islands stay
open surface patches and are not capped into solids.

Simplification
--------------
trimesh quadric decimation goes through fast_simplification, which is
called directly so the open boundary of an island can be preserved
(preserve_border=True).  When fast_simplification is not installed, or
its call fails or does not reduce the island, a pure-numpy vertex-
clustering fallback (grid clustering, open-boundary vertices pinned)
is tried instead.  Each island report records the backend that produced
its triangulation: "fast_simplification", "numpy_fallback", or "kept".
Tiny islands, and islands that neither backend reduces acceptably, are
kept at their original triangulation and the report says so.

Usage:
  python hybrid.py source.stl [-o out_dir] [--ratio 0.3] [--min-fam 20]
"""
import argparse
import contextlib
import io
import json
import os
import tempfile
from collections import defaultdict

import numpy as np

DEC = 6
DEFAULT_RATIO = 0.3
COVER_TOL = 1e-3
# Islands with this many triangles or fewer are kept as-is.
MIN_SIMPLIFY_FACES = 8


def _vkey(p):
    return (round(float(p[0]), DEC), round(float(p[1]), DEC), round(float(p[2]), DEC))


def source_triangles(source):
    """Triangles of the source in stl_io.load_faces order (patch face_ids).

    STL faces are triangles.  A non-triangular STEP face is fan-triangulated
    and every triangle keeps that face's index.
    """
    import stl_io
    faces = stl_io.load_faces(source)
    tris = []
    ids = []
    for i, f in enumerate(faces):
        vs = [(v.Center().x, v.Center().y, v.Center().z) for v in f.Vertices()]
        if len(vs) < 3:
            continue
        for k in range(1, len(vs) - 1):
            tris.append([vs[0], vs[k], vs[k + 1]])
            ids.append(i)
    return np.asarray(tris, float).reshape(-1, 3, 3), np.asarray(ids, int), len(faces)


def segment(source, min_fam=50):
    """Cylinder patches (hinge.py) and plane patches (planes.py), tagged."""
    import hinge
    from planes import plane_patches

    fd, jp = tempfile.mkstemp(suffix=".json", prefix="hybrid_")
    os.close(fd)
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            hinge.main(source, json_out=jp, min_fam=min_fam)
        with open(jp) as fh:
            cyls = json.load(fh)["patches"]
    finally:
        os.remove(jp)
    planes, _ = plane_patches(source)
    src = os.path.abspath(source)
    for p in cyls:
        p["_source"] = src
        p.setdefault("type", "cylinder")
    for p in planes:
        p["_source"] = src
        p.setdefault("type", "plane")
    return cyls, planes


def _source_volume(source):
    import stl_io
    if stl_io.is_stl(source):
        return stl_io.mesh_stats(stl_io.read_faces(source))["volume"]
    return None


def recover_parametric(source, cyls, planes, full_span=350.0):
    """Parametric solid(s) for the recovered features.

    Returns (solids, info).  info['mode'] is 'feature_tree_fillets' or
    'additive_primitives'.
    """
    import cadquery as cq
    import reconstruct
    from feature_classify import classify_cylinder_patches
    from feature_tree import FeatureTree, add_fillet_tools

    labeled, feats = classify_cylinder_patches(source, cyls, planes)
    src = os.path.abspath(source)
    vol = _source_volume(source)
    volumes = {(src, -1): vol} if vol else None
    boxes, _ = reconstruct.build_boxes(planes, solid_volumes=volumes)
    box_rule = "build_boxes"
    if not boxes and feats:
        # Fillets remove material, so the enclosing box is legitimately
        # larger than the source volume and the 1% volume guard can reject
        # it (filleted_box_all: box/source = 1.055).  The level rule alone
        # still requires exactly two axis-aligned levels on each axis.
        boxes, _ = reconstruct.build_boxes(planes)
        box_rule = "build_boxes_levels_only"

    info = {
        "fillet_features": len(feats),
        "cylinder_classes": [p.get("feature_class") for p in labeled],
        "box_rule": None,
    }

    if feats and boxes:
        _, x0, x1, y0, y1, z0, z1 = boxes[0]
        base = cq.Solid.makeBox(x1 - x0, y1 - y0, z1 - z0, cq.Vector(x0, y0, z0))
        tree = FeatureTree(base)
        skipped = add_fillet_tools(tree, feats, labeled)
        solid = tree.apply()
        info.update({
            "mode": "feature_tree_fillets",
            "box_rule": box_rule,
            "box": [x0, x1, y0, y1, z0, z1],
            "base_volume": base.Volume(),
            "operations": [(op.op, op.name) for op in tree.operations],
            "skipped_fillets": len(skipped),
        })
        return [solid], info

    solids = []
    kinds = []
    for pt in cyls:
        sol, kind = reconstruct.build_cylinder(pt, full_span)
        solids.append(sol)
        kinds.append(kind)
    n_boxes = 0
    for (_, x0, x1, y0, y1, z0, z1) in boxes:
        solids.append(cq.Solid.makeBox(x1 - x0, y1 - y0, z1 - z0,
                                       cq.Vector(x0, y0, z0)))
        n_boxes += 1
    if boxes:
        info["box_rule"] = box_rule
    info.update({
        "mode": "additive_primitives",
        "cylinder_solids": kinds,
        "box_solids": n_boxes,
    })
    return solids, info


def _boundary_shape(solids):
    import cadquery as cq
    shells = []
    for s in solids:
        shells.extend(s.Shells())
    if not shells:
        return None
    if len(shells) == 1:
        return shells[0]
    return cq.Compound.makeCompound(shells)


def _dist_to_boundary(boundary, p):
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    from OCP.gp import gp_Pnt
    v = BRepBuilderAPI_MakeVertex(gp_Pnt(float(p[0]), float(p[1]), float(p[2]))).Vertex()
    return BRepExtrema_DistShapeShape(v, boundary.wrapped).Value()


def covered_mask(tris, solids, tol=COVER_TOL):
    """True for triangles whose three vertices lie on the parametric boundary."""
    if not solids:
        return np.zeros(len(tris), dtype=bool)
    boundary = _boundary_shape(solids)
    cache = {}
    mask = np.zeros(len(tris), dtype=bool)
    for i, tri in enumerate(tris):
        ok = True
        for p in tri:
            k = _vkey(p)
            if k not in cache:
                cache[k] = _dist_to_boundary(boundary, p)
            if cache[k] > tol:
                ok = False
                break
        mask[i] = ok
    return mask


def split_islands(tris, indices):
    """Connected components of the selected triangles, joined by shared edges."""
    edge_faces = defaultdict(list)
    for i in indices:
        ks = [_vkey(p) for p in tris[i]]
        for a, b in ((0, 1), (1, 2), (2, 0)):
            edge_faces[tuple(sorted((ks[a], ks[b])))].append(int(i))
    parent = {int(i): int(i) for i in indices}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for fs in edge_faces.values():
        for j in fs[1:]:
            ra, rb = find(fs[0]), find(j)
            if ra != rb:
                parent[rb] = ra
    groups = defaultdict(list)
    for i in indices:
        groups[find(int(i))].append(int(i))
    return sorted(groups.values(), key=lambda g: (-len(g), min(g)))


def _island_mesh(tris, ids):
    """Weld an island's triangles into (points, faces)."""
    index = {}
    points = []
    faces = []
    for i in ids:
        face = []
        for p in tris[i]:
            k = _vkey(p)
            if k not in index:
                index[k] = len(points)
                points.append([float(p[0]), float(p[1]), float(p[2])])
            face.append(index[k])
        faces.append(face)
    return np.asarray(points, float), np.asarray(faces, np.int64)


def boundary_edge_count(faces):
    """Edges used by exactly one triangle (open boundary)."""
    counts = defaultdict(int)
    for f in faces:
        for a, b in ((0, 1), (1, 2), (2, 0)):
            counts[tuple(sorted((int(f[a]), int(f[b]))))] += 1
    return sum(1 for c in counts.values() if c == 1)


def _mesh_area(points, faces):
    if len(faces) == 0:
        return 0.0
    a = points[faces[:, 0]]
    b = points[faces[:, 1]]
    c = points[faces[:, 2]]
    return float(0.5 * np.linalg.norm(np.cross(b - a, c - a), axis=1).sum())


def _boundary_vertices(faces):
    """Vertex indices that lie on an open boundary edge."""
    counts = defaultdict(int)
    for f in np.asarray(faces, np.int64).reshape(-1, 3):
        a, b, c = int(f[0]), int(f[1]), int(f[2])
        for u, v in ((a, b), (b, c), (c, a)):
            counts[(u, v) if u < v else (v, u)] += 1
    out = set()
    for (u, v), k in counts.items():
        if k == 1:
            out.add(u)
            out.add(v)
    return out


def _cluster_vertices(points, faces, cell, pinned):
    """One grid vertex-clustering pass.

    Interior vertices that fall in the same cubic cell of side cell
    are replaced by their average.  Vertices in pinned (open-boundary
    vertices) are never merged, so boundary edges keep their endpoints.
    Degenerate and duplicate triangles are dropped, and unused vertices
    are removed.  Triangle winding follows the input.
    """
    pts = np.asarray(points, float)
    origin = pts.min(axis=0)
    keys = np.floor((pts - origin) / cell + 1e-9).astype(np.int64)
    clusters = {}
    members = []
    remap = np.empty(len(pts), dtype=np.int64)
    for i in range(len(pts)):
        if i in pinned:
            remap[i] = len(members)
            members.append([i])
            continue
        k = (int(keys[i, 0]), int(keys[i, 1]), int(keys[i, 2]))
        idx = clusters.get(k)
        if idx is None:
            idx = len(members)
            clusters[k] = idx
            members.append([])
        members[idx].append(i)
        remap[i] = idx
    new_pts = np.asarray([pts[m].mean(axis=0) for m in members], float).reshape(-1, 3)

    out_faces = []
    seen = set()
    for f in np.asarray(faces, np.int64).reshape(-1, 3):
        a, b, c = int(remap[int(f[0])]), int(remap[int(f[1])]), int(remap[int(f[2])])
        if a == b or b == c or c == a:
            continue
        key = tuple(sorted((a, b, c)))
        if key in seen:
            continue
        seen.add(key)
        out_faces.append((a, b, c))
    if not out_faces:
        return new_pts[:0], np.zeros((0, 3), dtype=np.int64)
    sf = np.asarray(out_faces, dtype=np.int64)
    used = np.unique(sf)
    if len(used) != len(new_pts):
        inv = np.full(len(new_pts), -1, dtype=np.int64)
        inv[used] = np.arange(len(used))
        new_pts = new_pts[used]
        sf = inv[sf]
    return new_pts, sf


def numpy_fallback_decimate(points, faces, target):
    """Pure-numpy decimator used when fast_simplification is unavailable
    or fails.

    Grid vertex clustering over a range of cell sizes.  Open-boundary
    vertices are pinned first; if that cannot reduce the triangle count
    (an island that is almost all boundary), clustering is retried with
    no pins.  Among passes that strictly reduce the count, stay non-empty
    and keep at least half the original area, the pass whose triangle
    count is closest to target is returned as (points, faces).
    Returns None when no pass qualifies.
    """
    pts = np.asarray(points, float)
    fcs = np.asarray(faces, np.int64).reshape(-1, 3)
    n = int(len(fcs))
    if n == 0 or len(pts) == 0:
        return None
    diag = float(np.linalg.norm(pts.max(axis=0) - pts.min(axis=0)))
    if not np.isfinite(diag) or diag <= 0:
        return None
    area0 = _mesh_area(pts, fcs)
    pinned = _boundary_vertices(fcs)

    def search(pin):
        best = None
        best_score = None
        for frac in np.geomspace(1e-3, 0.75, 32):
            sp, sf = _cluster_vertices(pts, fcs, diag * float(frac), pin)
            m = int(len(sf))
            if m == 0 or m >= n:
                continue
            area1 = _mesh_area(sp, sf)
            if area0 > 0 and area1 < 0.5 * area0:
                continue
            score = abs(m - int(target))
            if best is None or score < best_score:
                best = (sp, sf)
                best_score = score
        return best

    best = search(pinned)
    if best is None and pinned:
        best = search(set())
    return best


def _acceptable(points, faces, sp, sf):
    area0 = _mesh_area(points, faces)
    area1 = _mesh_area(sp, sf)
    ok = not (len(sf) == 0 or len(sf) >= len(faces) or (area0 > 0 and area1 < 0.5 * area0))
    return ok, area0, area1


def simplify_island(points, faces, ratio=DEFAULT_RATIO):
    """Simplify one island toward ratio * face count, keeping its boundary.

    Returns (points, faces, info).  Uses fast_simplification when it is
    importable and reduces the island; otherwise falls back to
    numpy_fallback_decimate.  Falls back to the original island when the
    island is tiny or neither backend reduces it acceptably.
    info["backend"] is "fast_simplification", "numpy_fallback", or "kept".
    """
    n = int(len(faces))
    info = {
        "faces_before": n,
        "target_faces": int(max(1, round(ratio * n))),
        "simplified": False,
        "kept_original_reason": None,
        "method": None,
        "backend": "kept",
    }
    if n <= MIN_SIMPLIFY_FACES:
        info["kept_original_reason"] = f"tiny island ({n} triangles)"
        info["faces_after"] = n
        info["achieved_ratio"] = 1.0
        return points, faces, info

    target = info["target_faces"]
    if target >= n:
        info["kept_original_reason"] = "target is not below the original count"
        info["faces_after"] = n
        info["achieved_ratio"] = 1.0
        return points, faces, info

    reasons = []
    sp = sf = None
    backend = None
    try:
        from fast_simplification import simplify
        cand_p, cand_f = simplify(
            np.asarray(points, float),
            np.asarray(faces, np.int32),
            target_count=target,
            preserve_border=True,
        )
        cand_p = np.asarray(cand_p, float)
        cand_f = np.asarray(cand_f, np.int64).reshape(-1, 3)
        ok, _, _ = _acceptable(points, faces, cand_p, cand_f)
        if ok:
            sp, sf = cand_p, cand_f
            backend = "fast_simplification"
        else:
            reasons.append(
                f"fast_simplification collapsed or did not reduce the island "
                f"({n} -> {len(cand_f)} triangles)")
    except Exception as exc:  # missing dependency or decimator failure
        reasons.append(f"fast_simplification failed: {type(exc).__name__}: {exc}")

    if backend is None:
        try:
            fb = numpy_fallback_decimate(points, faces, target)
        except Exception as exc:
            fb = None
            reasons.append(f"numpy_fallback failed: {type(exc).__name__}: {exc}")
        if fb is not None:
            cand_p, cand_f = fb
            ok, _, _ = _acceptable(points, faces, cand_p, cand_f)
            if ok:
                sp, sf = cand_p, cand_f
                backend = "numpy_fallback"
            else:
                reasons.append(
                    f"numpy_fallback collapsed or did not reduce the island "
                    f"({n} -> {len(cand_f)} triangles)")
        elif not any(r.startswith("numpy_fallback failed") for r in reasons):
            reasons.append("numpy_fallback did not reduce the island")

    if backend is None:
        info["kept_original_reason"] = "; ".join(reasons) or "simplification failed"
        info["faces_after"] = n
        info["achieved_ratio"] = 1.0
        return points, faces, info

    area0 = _mesh_area(points, faces)
    area1 = _mesh_area(sp, sf)
    info["simplified"] = True
    info["backend"] = backend
    info["method"] = (
        "fast_simplification quadric (preserve_border)"
        if backend == "fast_simplification"
        else "numpy_fallback vertex clustering"
    )
    if reasons:
        info["fallback_reason"] = "; ".join(reasons)
    info["faces_after"] = int(len(sf))
    info["achieved_ratio"] = float(len(sf) / n)
    info["area_before"] = area0
    info["area_after"] = area1
    return sp, sf, info


def _write_stl(path, points, faces):
    import trimesh
    mesh = trimesh.Trimesh(vertices=points, faces=faces, process=False)
    mesh.export(path)


def reconstruct_hybrid(source, out_dir=None, ratio=DEFAULT_RATIO, min_fam=50,
                       full_span=350.0, cover_tol=COVER_TOL,
                       cylinder_patches=None, plane_patches=None):
    """Build the optional hybrid result for one source mesh.

    Writes, when out_dir is given:
      hybrid_parametric.step   parametric solid(s), if any were recovered
      hybrid_island_XX.stl     one simplified (or kept) residual island
      hybrid_report.json       counts, ratios, validity
    """
    import cadquery as cq
    import reconstruct

    source = os.path.abspath(source)
    if cylinder_patches is None or plane_patches is None:
        cyls, planes = segment(source, min_fam=min_fam)
    else:
        cyls, planes = list(cylinder_patches), list(plane_patches)
        for p in cyls + planes:
            p.setdefault("_source", source)

    solids, pinfo = recover_parametric(source, cyls, planes, full_span)
    tris, tri_face_ids, n_faces = source_triangles(source)
    covered = covered_mask(tris, solids, cover_tol)
    residual_idx = [int(i) for i in np.flatnonzero(~covered)]
    islands = split_islands(tris, residual_idx)

    if out_dir:
        os.makedirs(out_dir, exist_ok=True)

    parametric = []
    for s in solids:
        parametric.append({
            "valid": bool(s.isValid()),
            "volume": float(s.Volume()),
            "solids": len(s.Solids()) if hasattr(s, "Solids") else 1,
            "manifold_bad_edges": int(reconstruct.check_manifold(s)),
        })
    step_path = None
    if solids and out_dir:
        step_path = os.path.join(out_dir, "hybrid_parametric.step")
        shape = solids[0] if len(solids) == 1 else cq.Compound.makeCompound(solids)
        cq.exporters.export(shape, step_path)

    island_reports = []
    for k, ids in enumerate(islands):
        pts, fcs = _island_mesh(tris, ids)
        b_before = boundary_edge_count(fcs)
        sp, sf, sinfo = simplify_island(pts, fcs, ratio)
        b_after = boundary_edge_count(sf)
        stl_path = None
        if out_dir:
            stl_path = os.path.join(out_dir, f"hybrid_island_{k:02d}.stl")
            _write_stl(stl_path, sp, sf)
        island_reports.append({
            "island": k,
            "source_triangles": len(ids),
            "closed": b_before == 0,
            "boundary_edges_before": int(b_before),
            "boundary_edges_after": int(b_after),
            "stl": stl_path,
            **sinfo,
        })

    before = int(sum(r["faces_before"] for r in island_reports))
    after = int(sum(r["faces_after"] for r in island_reports))
    report = {
        "source": source,
        "source_faces": int(n_faces),
        "source_triangles": int(len(tris)),
        "parametric": pinfo,
        "parametric_solids": parametric,
        "parametric_step": step_path,
        "covered_triangles": int(covered.sum()),
        "residual_triangles": len(residual_idx),
        "islands": len(island_reports),
        "open_islands": sum(1 for r in island_reports if not r["closed"]),
        "closed_islands": sum(1 for r in island_reports if r["closed"]),
        "target_ratio": ratio,
        "residual_faces_before": before,
        "residual_faces_after": after,
        "achieved_ratio": (after / before) if before else None,
        "island_reports": island_reports,
    }
    if out_dir:
        with open(os.path.join(out_dir, "hybrid_report.json"), "w") as fh:
            json.dump(report, fh, indent=1)
    return report


def main(argv=None):
    ap = argparse.ArgumentParser(description="Optional hybrid residual-mesh reconstruction.")
    ap.add_argument("source")
    ap.add_argument("-o", "--out-dir", default=None)
    ap.add_argument("--ratio", type=float, default=DEFAULT_RATIO,
                    help="target fraction of residual triangles to keep")
    ap.add_argument("--min-fam", type=int, default=50)
    args = ap.parse_args(argv)
    rep = reconstruct_hybrid(args.source, args.out_dir, args.ratio, args.min_fam)
    p = rep["parametric"]
    print(f"hybrid {os.path.basename(rep['source'])}: mode={p['mode']} "
          f"parametric_solids={len(rep['parametric_solids'])}")
    for s in rep["parametric_solids"]:
        print(f"  parametric valid={s['valid']} volume={s['volume']:.4f} "
              f"manifold_bad_edges={s['manifold_bad_edges']}")
    print(f"  covered triangles={rep['covered_triangles']} "
          f"residual triangles={rep['residual_triangles']} "
          f"islands={rep['islands']} (open={rep['open_islands']}, "
          f"closed={rep['closed_islands']})")
    print(f"  residual faces {rep['residual_faces_before']} -> "
          f"{rep['residual_faces_after']}  achieved_ratio="
          f"{rep['achieved_ratio'] if rep['achieved_ratio'] is not None else 'n/a'} "
          f"target={rep['target_ratio']}")
    for r in rep["island_reports"]:
        note = r["kept_original_reason"] or r["method"]
        print(f"    island {r['island']}: {r['faces_before']} -> {r['faces_after']} "
              f"ratio={r['achieved_ratio']:.3f} "
              f"{'closed' if r['closed'] else 'open'} "
              f"boundary_edges {r['boundary_edges_before']}->{r['boundary_edges_after']} "
              f"({note})")
    return rep


if __name__ == "__main__":
    main()
