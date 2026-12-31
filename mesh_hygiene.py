"""mesh_hygiene.py -- conservative removal of stray artifact components.

Scanned or exported meshes sometimes carry tiny disconnected shells that can
never be reconstructed as solids: inverted (negative-volume) closed shells,
open flaps, zero-thickness slivers.  They poison every downstream stage:

  * step_export's closed-manifold gate refuses multi-shell / open inputs,
  * template reconstruction segments around phantom faces,
  * the fidelity gate becomes unsatisfiable -- no valid solid can match an
    inverted or open component.  Spring Winder Top is the canonical case: a
    10-face, -0.005 mm^3 inverted shell touching the body along one 4-face
    edge made the input euler (-65) unmatchable by any reconstruction
    (work/SPRING_WINDER_ROOT_CAUSE_20261231.md).

strip_stray_components(verts, faces) removes a face-connected component only
when ALL of the following hold (conservative by design):

  * it is disconnected from the largest component.  Connectivity uses edges
    shared by exactly two faces (trimesh.graph.face_adjacency semantics): a
    component that merely TOUCHES the body along a non-manifold edge still
    counts as separate -- that is precisely the artifact case,
  * its face count is below STRAY_FACE_FRACTION of the whole mesh (a large
    component may be real geometry with a winding problem, not a stray),
  * and it is degenerate: signed volume < 0 (inverted -- topologically
    impossible for an outward-oriented solid), or not watertight (an open
    shell cannot be a solid), or |volume| below STRAY_ZERO_VOL_FRACTION of
    the primary component's volume (a numerically zero-thickness sliver).

Components that are watertight with meaningful positive volume are kept: a
genuinely separate small body is real geometry, not an artifact.  The single
largest component is never removed.

Face indices in `faces` reference rows of `verts`; duplicate vertices are
merged for analysis only (exact coordinate match, -0.0 normalized to 0.0 --
the same semantics fidelity uses), and the returned faces keep indexing the
CALLER's original vertex array (possibly leaving orphan vertices behind,
which are harmless: every consumer re-derives topology from faces).

Pure numpy + trimesh; no OCP import.
"""
from __future__ import annotations

import numpy as np
import trimesh

STRAY_FACE_FRACTION = 0.01      # a stray must be < 1% of all faces
STRAY_ZERO_VOL_FRACTION = 1e-9  # |vol| below this fraction of primary = zero


def load_stl(path):
    """(verts, faces) of an STL exactly as stored: vertices unmerged,
    matching what trimesh/fidelity see with process=False."""
    mesh = trimesh.load(path, file_type="stl", process=False)
    return (np.asarray(mesh.vertices, dtype=np.float64),
            np.asarray(mesh.faces, dtype=np.int64).reshape(-1, 3))


def merge_vertices(verts, faces):
    """Exact-coordinate vertex merge (fidelity._mesh semantics).

    Returns (merged_verts, merged_faces); merged_faces carry merged
    vertex indices, so the pair is a valid indexed mesh.
    """
    pts = np.array(verts, dtype=np.float64, copy=True)
    faces = np.asarray(faces, dtype=np.int64).reshape(-1, 3)
    if not len(pts):
        return pts, faces
    pts[pts == 0] = 0.0
    keys = np.ascontiguousarray(pts).view(
        np.dtype((np.void, pts.itemsize * 3))).ravel()
    _, first, inv = np.unique(keys, return_index=True, return_inverse=True)
    # `inv` maps original vertex indices -> merged vertex indices; faces
    # already index `verts`, so remap them through inv (NOT reshape: the
    # input faces are an explicit index array, not a triangle soup).
    return pts[first], inv[faces].astype(np.int64, copy=False)


def _face_groups(faces):
    """Face-index groups connected through edges used by exactly two faces.

    Non-manifold edges (shared by 1 or more than 2 faces) do NOT connect
    components -- the same rule trimesh.graph.face_adjacency applies
    (group_rows with require_count=2), which is why a stray shell touching
    the body along a 4-face edge still splits off cleanly.
    """
    n = len(faces)
    if n == 0:
        return []
    e = np.concatenate([faces[:, [0, 1]], faces[:, [1, 2]],
                        faces[:, [2, 0]]])
    e = np.sort(e, axis=1)
    ek = np.ascontiguousarray(e).view(
        np.dtype((np.void, e.itemsize * 2))).ravel()
    _, inv, counts = np.unique(ek, return_inverse=True, return_counts=True)
    # Pair up the two face slots of every exactly-2 edge: after a stable
    # sort by edge id, each such edge occupies two adjacent slots.
    order = np.argsort(inv, kind="stable")
    inv_s = inv[order]
    face_s = np.tile(np.arange(n, dtype=np.int64), 3)[order]
    cnt_s = counts[inv_s]
    pairable = (inv_s[:-1] == inv_s[1:]) & (cnt_s[:-1] == 2)
    fa = face_s[:-1][pairable]
    fb = face_s[1:][pairable]
    parent = list(range(n))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for a, b in zip(fa.tolist(), fb.tolist()):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb
    groups = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(i)
    return list(groups.values())


def _signed_volume(verts, faces_idx):
    """Sum of signed tetrahedra volumes (positive for outward winding)."""
    f = faces_idx
    a = verts[f[:, 0]]
    b = verts[f[:, 1]]
    c = verts[f[:, 2]]
    return float(np.einsum("ij,ij->i", a, np.cross(b, c)).sum() / 6.0)


def _group_info(verts, faces, idx):
    tm = trimesh.Trimesh(vertices=verts, faces=faces[idx],
                         process=False, validate=False)
    lo, hi = tm.bounds
    return {
        "n_faces": len(idx),
        "volume": _signed_volume(verts, faces[idx]),
        "watertight": bool(tm.is_watertight),
        "euler": int(tm.euler_number),
        "bounds": (np.asarray(lo, dtype=np.float64),
                   np.asarray(hi, dtype=np.float64)),
    }


def strip_stray_components(verts, faces):
    """Remove stray artifact components (module docstring lists the rules).

    Returns (verts, faces, report): `verts` is returned unchanged; `faces`
    keeps indexing it (orphan vertices may remain -- consumers re-derive
    topology from faces); `report` is a list of dicts with keys n_faces /
    volume / watertight / euler / bounds / reason, one per removed
    component, and is empty when nothing is removed.
    """
    verts = np.asarray(verts, dtype=np.float64)
    faces = np.asarray(faces, dtype=np.int64).reshape(-1, 3)
    if len(faces) == 0:
        return verts, faces, []
    v, f = merge_vertices(verts, faces)
    groups = _face_groups(f)
    if len(groups) <= 1:
        return verts, faces, []
    infos = [_group_info(v, f, g) for g in groups]
    # Primary component: most faces; tie-break larger |volume|.
    primary_i = max(range(len(groups)),
                    key=lambda i: (infos[i]["n_faces"],
                                   abs(infos[i]["volume"])))
    primary_vol = abs(infos[primary_i]["volume"])
    removed_faces = set()
    report = []
    for i, g in enumerate(groups):
        if i == primary_i:
            continue
        info = infos[i]
        if info["volume"] < 0:
            reason = "inverted (negative) volume"
        elif not info["watertight"]:
            reason = "open (non-watertight) shell"
        elif (abs(info["volume"])
              < STRAY_ZERO_VOL_FRACTION * max(primary_vol, 1e-12)):
            reason = "numerically zero volume"
        else:
            continue  # watertight positive-volume body: real geometry
        if info["n_faces"] >= STRAY_FACE_FRACTION * len(faces):
            continue  # too large to be a stray artifact -- keep
        removed_faces.update(g)
        report.append(dict(info, reason=reason))
    if not report:
        return verts, faces, []
    keep = np.array([i for i in range(len(faces)) if i not in removed_faces],
                    dtype=np.int64)
    return verts, faces[keep], report
