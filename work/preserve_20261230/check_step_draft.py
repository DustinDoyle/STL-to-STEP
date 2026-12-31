#!/usr/bin/env python3
"""Smoke-check the phase-2 step_export draft against the real decimate engine.

Runs the full pipeline on synthetic closed meshes (subdivided box, L-prism,
holed prism) plus the rejection paths (open mesh, degenerate triangle, bad
extension) and the per-triangle fallback branch. No fixture files touched.
"""
import os
import sys

for _v in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_v, "1")

WORKTREE = "/home/dustin/cadrev-planar-decimation"
sys.path.insert(0, WORKTREE)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import numpy as np
import trimesh

import decimate as D
import step_export_draft as S

OUT = "/tmp/opencode"
PASS = []


def ok(name, cond, detail=""):
    PASS.append((name, bool(cond)))
    print(f"{'PASS' if cond else 'FAIL'}  {name}  {detail}")


# ----------------------------------------------------------------- meshes
def subdivided_box(subdiv=1, extents=(20.0, 15.0, 10.0)):
    box = trimesh.creation.box(extents=extents)
    for _ in range(subdiv):
        box = box.subdivide()
    return (np.asarray(box.vertices, dtype=np.float64),
            np.asarray(box.faces, dtype=np.int64))


def extrude_plate(verts2d, tris, h):
    """Close a CCW-triangulated 2D plate (z=0) into a prism of height h.
    Walls follow the directed boundary edges (outer + hole loops)."""
    n = len(verts2d)
    x, y = verts2d[:, 0], verts2d[:, 1]
    verts = np.vstack([np.column_stack([x, y, np.zeros(n)]),
                       np.column_stack([x, y, np.full(n, float(h))])])
    tris = np.asarray(tris, dtype=np.int64)
    bottom = tris[:, ::-1]                      # flip -> outward -z
    top = tris + n                              # keep CCW -> outward +z
    walls = []
    cnt = {}
    for f in tris:
        for a, b in ((f[0], f[1]), (f[1], f[2]), (f[2], f[0])):
            k = (int(a), int(b)) if a < b else (int(b), int(a))
            cnt[k] = cnt.get(k, 0) + 1
    for f in tris:
        for a, b in ((f[0], f[1]), (f[1], f[2]), (f[2], f[0])):
            k = (int(a), int(b)) if a < b else (int(b), int(a))
            if cnt[k] != 1:
                continue
            walls.append((a, b, b + n))
            walls.append((a, b + n, a + n))
    all_tris = np.vstack([bottom, top, np.array(walls, dtype=np.int64)])
    return verts, all_tris


def l_prism(h=1.0):
    """L-prism: [0,4]^2 minus [2,4]x[0,2], extruded. Closed, CCW-outward."""
    poly = [(0.0, 0.0), (4.0, 0.0), (4.0, 2.0), (2.0, 2.0), (2.0, 4.0), (0.0, 4.0)]
    ears = D.ear_clip(poly)
    assert ears is not None and len(ears) == 4
    tris = np.array([[a, b, c] for a, b, c in ears], dtype=np.int64)
    return extrude_plate(np.array(poly), tris, h)


def holed_prism(h=1.0):
    """[0,4]^2 plate with [1,3]^2 hole, extruded (annulus_mesh topology)."""
    V = np.array([
        (0, 0, 0), (4, 0, 0), (4, 4, 0), (0, 4, 0),
        (1, 1, 0), (3, 1, 0), (3, 3, 0), (1, 3, 0),
    ], dtype=np.float64)
    T = np.array([
        [0, 1, 5], [0, 5, 4], [1, 2, 6], [1, 6, 5],
        [2, 3, 7], [2, 7, 6], [3, 0, 4], [3, 4, 7],
    ], dtype=np.int64)
    return extrude_plate(V[:, :2], T, h)


# ----------------------------------------------------------------- tests
def main():
    # 1. subdivided box, patches merged -> 6 faces, exact volume
    v, t = subdivided_box(subdiv=1)
    ok("box mesh", len(v) == 26 and len(t) == 48, f"{len(v)}v/{len(t)}t")
    faces, st = S.build_faces(v, t)
    ok("box: 6 patch faces", st["n_patch_faces"] == 6 and st["n_tri_faces"] == 0,
       str(st))
    solid = S.build_solid(faces)
    vol = S.validate_solid(solid)
    ok("box: solid valid, vol exact", abs(vol - 3000.0) < 1e-9, f"vol={vol!r}")
    p = os.path.join(OUT, "draft_box.step")
    res = S.mesh_to_step(v, t, p)
    ok("box: export file", os.path.getsize(p) > 0, f"{os.path.getsize(p)}B")
    rep = S.verify_step(p, solid=res.solid)
    ok("box: round-trip", rep["n_faces"] == 6 and rep["valid"]
       and rep["rel_volume_delta"] < 1e-9, str(rep))

    # 2. no-merge mode -> per-triangle faces, same solid
    faces2, st2 = S.build_faces(v, t, merge_patches=False)
    solid2 = S.build_solid(faces2)
    vol2 = S.validate_solid(solid2)
    ok("box: no-merge 48 tri faces", st2["n_patch_faces"] == 0
       and st2["n_tri_faces"] == 48 and abs(vol2 - vol) < 1e-9, str(st2))

    # 3. L-prism: concave outer loops -> 8 patch faces (2 L + 6 rects)
    lv, lt = l_prism()
    lfaces, lst = S.build_faces(lv, lt)
    lsolid = S.build_solid(lfaces)
    lvol = S.validate_solid(lsolid)
    ok("L-prism: 8 faces, vol exact", lst["n_patch_faces"] == 8
       and lst["n_tri_faces"] == 0 and abs(lvol - 12.0) < 1e-9, str(lst))
    lp = os.path.join(OUT, "draft_l.step")
    S.mesh_to_step(lv, lt, lp)
    lrep = S.verify_step(lp)
    ok("L-prism: round-trip", lrep["valid"] and lrep["n_faces"] == 8, str(lrep))

    # 4. holed prism: hole wires in MakeFace -> top+bottom holed faces + walls
    hv, ht = holed_prism()
    hfaces, hst = S.build_faces(hv, ht)
    hsolid = S.build_solid(hfaces)
    hvol = S.validate_solid(hsolid)
    ok("holed prism: valid, vol exact", hst["n_patch_fallback"] == 0
       and abs(hvol - 12.0) < 1e-9, str(hst))
    hp = os.path.join(OUT, "draft_holed.step")
    S.mesh_to_step(hv, ht, hp)
    hrep = S.verify_step(hp, solid=hsolid)
    ok("holed prism: round-trip", hrep["valid"]
       and hrep["rel_volume_delta"] < 1e-9, str(hrep))

    # 5. open mesh refused (flat annulus plate: has free edges)
    V = np.array([
        (0, 0, 0), (4, 0, 0), (4, 4, 0), (0, 4, 0),
        (1, 1, 0), (3, 1, 0), (3, 3, 0), (1, 3, 0),
    ], dtype=np.float64)
    T = np.array([
        [0, 1, 5], [0, 5, 4], [1, 2, 6], [1, 6, 5],
        [2, 3, 7], [2, 7, 6], [3, 0, 4], [3, 4, 7],
    ], dtype=np.int64)
    ofaces, _ = S.build_faces(V, T)
    try:
        S.build_solid(ofaces)
        ok("open mesh refused", False, "no error raised")
    except S.StepExportError as e:
        ok("open mesh refused", True, str(e)[:80])

    # 6. degenerate triangle refused
    dv = np.array([[0.0, 0, 0], [1.0, 0, 0], [0.0, 0, 0], [0.0, 1, 0]],
                  dtype=np.float64)
    dt = np.array([[0, 1, 2]], dtype=np.int64)  # verts 0 and 2 coincide
    try:
        S.build_faces(dv, dt)
        ok("degenerate refused", False, "no error raised")
    except S.StepExportError as e:
        ok("degenerate refused", True, str(e)[:80])

    # 7. bad extension refused
    try:
        S.mesh_to_step(v, t, os.path.join(OUT, "draft_box.stl"))
        ok("bad extension refused", False, "no error raised")
    except S.StepExportError as e:
        ok("bad extension refused", True, str(e)[:80])

    # 8. fallback branch: _patch_face -> None gives per-tri faces, valid solid
    orig = S._patch_face
    try:
        S._patch_face = lambda verts, patch: None
        ff, fst = S.build_faces(v, t)
        ok("fallback branch", fst["n_patch_fallback"] == 6
           and fst["n_faces"] == 48 and fst["n_tri_faces"] == 48, str(fst))
        fsolid = S.build_solid(ff)
        fvol = S.validate_solid(fsolid)
        ok("fallback solid valid", abs(fvol - 3000.0) < 1e-9, f"vol={fvol!r}")
    finally:
        S._patch_face = orig

    n_fail = sum(1 for _, c in PASS if not c)
    print(f"\n{len(PASS) - n_fail}/{len(PASS)} passed")
    return 1 if n_fail else 0


if __name__ == "__main__":
    sys.exit(main())