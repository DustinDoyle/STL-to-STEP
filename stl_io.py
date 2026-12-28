#!/usr/bin/env python3
"""stl_io.py -- STL mesh reading + diagnostics for the mesh->parametric path.

STL files are unitless triangle soups (we assume mm, matching the STEP path).
Reading goes through OCP's StlAPI_Reader, which converts each triangle into a
planar BRep face -- the same face objects the STEP path produces -- so
hinge.py / planes.py / reconstruct.py consume meshes without further changes.

Orientation contract (important):
  Real-world STLs frequently carry mixed triangle winding (some facets wound
  inward).  We do NOT trust the file's winding or its stored normals: we
  normalise orientation topologically (orient_faces: BFS over welded-edge
  adjacency so shared edges are traversed oppositely, then flip each connected
  component to positive volume).  Downstream code therefore always sees a
  consistently-outward mesh.

  cq's Face.Vertices() returns vertices in TopExp order, NOT wire-traversal
  order, so signed-volume-from-vertex-order is meaningless.  mesh_volume uses
  the orientation-aware formula instead:  V = (1/3) * sum (centroid.n)*Area,
  which is independent of vertex ordering.

Contracts:
  * face order is deterministic per file (+ OCP version), same guarantee the
    STEP path gives for face_ids in the patch JSONs;
  * STL has no solids: plane patches derived from an STL all carry solid=-1,
    and reconstruct.py guards boxes with the mesh volume (divergence theorem)
    in place of per-solid B-Rep volumes.

3MF support: is_3mf()/is_mesh() identify mesh formats; .3mf inputs are
conditioned by convert_3mf.load_3mf_meshes (unit scale, plate transforms,
mirrored-winding repair) and rounded to float32 precision so the downstream
noise floor matches binary STL exactly.  Pipeline call sites that branch on
is_stl() still send .3mf to their non-STL branch -- use is_mesh() there.

Usage: python stl_io.py file.stl [dec]
"""
import os
import struct
import sys
from collections import Counter, deque

import numpy as np


def is_stl(path):
    return os.path.splitext(str(path))[1].lower() == ".stl"


def is_3mf(path):
    return os.path.splitext(str(path))[1].lower() == ".3mf"


def is_mesh(path):
    """True for triangle-mesh formats (.stl, .3mf) as opposed to B-Rep STEP."""
    return os.path.splitext(str(path))[1].lower() in {".stl", ".3mf"}


def read_faces(path):
    """STL -> list of cq.Face (one per triangle, in file order, unoriented)."""
    import cadquery as cq
    from OCP.StlAPI import StlAPI_Reader
    from OCP.TopoDS import TopoDS_Shape
    shp = TopoDS_Shape()
    if not StlAPI_Reader().Read(shp, str(path)):
        raise RuntimeError(f"StlAPI_Reader failed on {path}")
    return cq.Shape.cast(shp).Faces()


def _tris_from_3mf(path, *, local_coords=False, apply_negatives=False,
                   plate=None, merge_bodies=True):
    """Conditioned millimetre triangle soup (N, 3, 3) float64 from a .3mf.

    Delegates to convert_3mf.load_3mf_meshes: unit scaling, build-plate
    transforms, mirrored-winding repair, degenerate/duplicate cleanup.
    Vertices are rounded to float32 precision so the noise floor matches
    binary STL exactly -- hinge.py's circle gates are calibrated for the
    float32 STL noise floor (~1e-8..1e-7 rel) and reject fits that are
    *too* exact (CLUSTER_RESID_FLOOR); see
    work/STL_IO_3MF_INTEGRATION_PROPOSAL.md section 3.2.  Multiple
    printable bodies are merged (with a warning): downstream treats a mesh
    input as one part.  Returns None when no printable solid is present.
    """
    from convert_3mf import load_3mf_meshes

    parts = load_3mf_meshes(
        path,
        split_bodies=True,
        local_coords=local_coords,
        apply_negatives=apply_negatives,
        include_modifiers=False,
        plate=plate,
    )
    if not parts:
        return None

    seen_warnings: set[str] = set()
    for p in parts:
        for w in p["warnings"]:
            if w not in seen_warnings:
                print(f"[3MF WARN] {w}", file=sys.stderr)
                seen_warnings.add(w)

    if len(parts) > 1 and merge_bodies:
        names = ", ".join(f"[{i}] {p['name']}" for i, p in enumerate(parts))
        print(f"[3MF WARN] Archive contains {len(parts)} printable bodies "
              f"({names}); merging all printable bodies for pipeline "
              "ingestion. Use convert_3mf.py to split them into separate "
              ".stl files.", file=sys.stderr)
        import trimesh
        tris = np.asarray(
            trimesh.util.concatenate([p["mesh"] for p in parts]).triangles,
            dtype=np.float64)
    else:
        tris = np.asarray(parts[0]["mesh"].triangles, dtype=np.float64)

    if len(tris) == 0:
        return None
    return tris.astype(np.float32).astype(np.float64)


def read_3mf_faces(path):
    """3MF -> list of cq.Face (one per triangle, in conditioned order).

    The triangles come from _tris_from_3mf (convert_3mf.load_3mf_meshes);
    they are serialised to a temporary binary STL and read back through
    StlAPI_Reader, so the BRep faces are produced by exactly the same OCCT
    code path read_faces uses for .stl files.
    """
    import tempfile
    tris = _tris_from_3mf(path)
    if tris is None or len(tris) == 0:
        raise RuntimeError(f"No printable mesh geometry found in {path}")
    fd, tmp = tempfile.mkstemp(suffix=".stl", prefix="stl_io_3mf_")
    os.close(fd)
    try:
        write_binary_stl(tmp, tris.reshape(-1, 3),
                         np.arange(len(tris) * 3, dtype=np.int64).reshape(-1, 3))
        return read_faces(tmp)
    finally:
        os.unlink(tmp)


def load_faces(path):
    """Deterministic face list for a source file (STEP, STL, or 3MF).

    STL/3MF faces come back orientation-normalised (see module docstring);
    STEP faces come back in importStep order.
    """
    import cadquery as cq
    if is_3mf(path):
        return orient_faces(read_3mf_faces(path))[0]
    if is_stl(path):
        return orient_faces(read_faces(path))[0]
    return cq.importers.importStep(path).faces().vals()


_OCP = None


def _ocp():
    """Lazily import OCP symbols once to avoid per-face import overhead."""
    global _OCP
    if _OCP is None:
        from OCP.TopExp import TopExp
        from OCP.TopAbs import TopAbs_VERTEX
        from OCP.TopoDS import TopoDS
        from OCP.BRep import BRep_Tool
        from OCP.TopTools import TopTools_IndexedMapOfShape
        from OCP.BRepGProp import BRepGProp, BRepGProp_Face
        from OCP.BRepTools import BRepTools
        from OCP.GProp import GProp_GProps
        from OCP.gp import gp_Pnt, gp_Vec
        _OCP = (TopExp, TopAbs_VERTEX, TopoDS, BRep_Tool,
                TopTools_IndexedMapOfShape, BRepGProp, BRepGProp_Face,
                BRepTools, GProp_GProps, gp_Pnt, gp_Vec)
    return _OCP


def _face_verts(f):
    """Vertex centres of a face as (x, y, z) tuples (any order).

    Same TopExp indexed-map order and BRep_Tool.Pnt coordinates as
    cq Face.Vertices() / Vertex.Center(), without the CadQuery wrappers.
    """
    TopExp, TopAbs_VERTEX, TopoDS, BRep_Tool, IndexedMap = _ocp()[:5]
    m = IndexedMap()
    TopExp.MapShapes_s(f.wrapped, TopAbs_VERTEX, m)
    pts = []
    for k in range(1, m.Extent() + 1):
        p = BRep_Tool.Pnt_s(TopoDS.Vertex_s(m.FindKey(k)))
        pts.append((p.X(), p.Y(), p.Z()))
    return pts


def _face_normal_xyz(f):
    """Face normal at the UV centre, identical to cq Face.normalAt()."""
    BRepGProp_Face, BRepTools, _GProps, gp_Pnt, gp_Vec = _ocp()[6:]
    w = f.wrapped
    umin, umax, vmin, vmax = BRepTools.UVBounds_s(w)
    p = gp_Pnt()
    vn = gp_Vec()
    BRepGProp_Face(w).Normal(0.5 * (umin + umax), 0.5 * (vmin + vmax), p, vn)
    nn = vn.Normalized()
    return nn.X(), nn.Y(), nn.Z()


def _face_area_center(f):
    """(area, centroid xyz) identical to cq Face.Area() and Face.Center()."""
    BRepGProp, _Face, _BRepTools, GProp_GProps = _ocp()[5:9]
    props = GProp_GProps()
    BRepGProp.SurfaceProperties_s(f.wrapped, props)
    c = props.CentreOfMass()
    return props.Mass(), (c.X(), c.Y(), c.Z())


def _weld(faces, dec):
    """-> (vertex coord array, per-face index lists). Coordinates rounded to
    `dec` decimals weld the duplicated vertices STL stores per triangle.
    Degenerate faces (repeated vertices / zero area) keep their index lists
    but are skipped by topology consumers."""
    seen, vlist = {}, []
    fidx = []
    for f in faces:
        ids = []
        for p in _face_verts(f):
            k = (round(p[0], dec), round(p[1], dec), round(p[2], dec))
            j = seen.get(k)
            if j is None:
                j = len(vlist); seen[k] = j; vlist.append(p)
            ids.append(j)
        fidx.append(ids)
    return np.asarray(vlist, float).reshape(-1, 3), fidx


def mesh_volume(faces):
    """Signed volume of an oriented triangle mesh, independent of vertex
    ordering: V = (1/3) * sum_f (centroid_f . normal_f) * area_f.

    Requires consistently-oriented faces (use orient_faces / load_faces).
    For open/scanned meshes this is only a diagnostic."""
    tot = 0.0
    for f in faces:
        try:
            a, cxyz = _face_area_center(f)
        except Exception:
            continue
        if a <= 0.0:
            continue
        nx, ny, nz = _face_normal_xyz(f)
        tot += (cxyz[0] * nx + cxyz[1] * ny + cxyz[2] * nz) * float(a)
    return tot / 3.0


def orient_faces(faces, dec=6):
    """Normalise triangle orientation topologically.

    Vertex ordering is NOT the winding: cq returns Face.Vertices() in TopExp
    order, so directed edges derived from it are meaningless.  The reliable
    orientation signal is normalAt(): for a face with normal n, the boundary
    direction it induces on edge {P,Q} (opposite vertex W) follows the right-
    hand rule, i.e. its sign is that of the triple product (Q-P)x(W-P).n.
    Two faces sharing an edge are consistently wound iff their induced
    directions on that edge are opposite.

    BFS over face adjacency propagates relative flip states:
        flip[j] = flip[i] XOR (s_i*s_j > 0)
    (flip j exactly when the two windings disagree on the shared edge), then
    each connected component is flipped to positive signed volume.  Degenerate
    (zero-area) faces carry no orientation information and are dropped.

    -> (oriented_faces, n_flipped).  Face order of the kept faces is
    preserved (so face_ids indexing stays consistent).
    """
    vxyz, fidx = _weld(faces, dec)
    n_f = len(faces)
    normals = []
    for f in faces:
        try:
            normals.append(np.array(_face_normal_xyz(f)))
        except Exception:
            normals.append(None)
    # per-face signed triple product per undirected edge: s_of[i][(u,v)]
    s_of = [None] * n_f
    # undirected edge -> incident (non-degenerate) face ids
    edge_faces = {}
    for i, ids in enumerate(fidx):
        if len(ids) != 3 or len(set(ids)) != 3 or normals[i] is None:
            continue  # degenerate / unnormalable: drop from topology
        a, b, c = ids
        nrm = normals[i]
        nx, ny, nz = float(nrm[0]), float(nrm[1]), float(nrm[2])
        si = {}
        for u, v, w in ((a, b, c), (b, c, a), (c, a, b)):
            if u == v:
                continue
            e = (min(u, v), max(u, v))
            # canonical edge direction: sorted vertex ids.  Using the TopExp
            # cyclic order instead would give each face an arbitrary edge
            # direction and corrupt the s_i*s_j sign comparison.
            p0 = vxyz[e[0]]; p1 = vxyz[e[1]]; pw = vxyz[w]
            ex = float(p1[0] - p0[0]); ey = float(p1[1] - p0[1]); ez = float(p1[2] - p0[2])
            dx = float(pw[0] - p0[0]); dy = float(pw[1] - p0[1]); dz = float(pw[2] - p0[2])
            si[e] = ((ey * dz - ez * dy) * nx
                     + (ez * dx - ex * dz) * ny
                     + (ex * dy - ey * dx) * nz)
        s_of[i] = si
        for e in si:
            edge_faces.setdefault(e, []).append(i)
    flip = [False] * n_f
    keep = [True] * n_f
    seen = [False] * n_f
    comps = []
    for start in range(n_f):
        if not keep[start] or seen[start]:
            continue
        q = deque([start])
        seen[start] = True
        comp = []
        while q:
            i = q.popleft()
            if not keep[i] or s_of[i] is None:
                keep[i] = False
                continue
            comp.append(i)
            si = s_of[i]
            for e in si:
                for j in edge_faces.get(e, ()):
                    if j == i or seen[j] or not keep[j] or s_of[j] is None:
                        continue
                    # flip j iff the two windings agree on this shared edge
                    flip[j] = flip[i] ^ (1 if si[e] * s_of[j][e] > 0 else 0)
                    seen[j] = True
                    q.append(j)
        comps.append(comp)
    out = [None] * n_f
    n_flipped = 0
    for i, f in enumerate(faces):
        if not keep[i]:
            continue
        if flip[i]:
            out[i] = cq_face_reversed(f)
            n_flipped += 1
        else:
            out[i] = f
    # BFS gave consistent *relative* orientation; the absolute sign is
    # arbitrary -- flip each component whose signed volume is negative.
    for comp in comps:
        if mesh_volume([out[i] for i in comp]) < 0.0:
            for i in comp:
                out[i] = cq_face_reversed(out[i])
                n_flipped += 1
    return [f for f in out if f is not None], n_flipped


def _cross3(a, b):
    out = np.empty_like(a, dtype=np.float64)
    out[..., 0] = a[..., 1] * b[..., 2] - a[..., 2] * b[..., 1]
    out[..., 1] = a[..., 2] * b[..., 0] - a[..., 0] * b[..., 2]
    out[..., 2] = a[..., 0] * b[..., 1] - a[..., 1] * b[..., 0]
    return out


def _unique_first(keys):
    """Unique rows in first-seen order, and the index of each input row."""
    keys = np.array(keys, copy=True, order="C")
    keys[keys == 0] = 0.0  # +0 and -0 are the same Python dictionary key
    packed = keys.view(np.dtype((np.void, keys.dtype.itemsize * keys.shape[1]))).ravel()
    _, first, inv = np.unique(packed, return_index=True, return_inverse=True)
    order = np.argsort(first, kind="stable")
    rank = np.empty(len(order), dtype=np.int64)
    rank[order] = np.arange(len(order), dtype=np.int64)
    return first[order], rank[inv.reshape(-1)]


def _weld_arrays(tris, dec):
    """Vectorised _weld, using Python's round() for identical welding keys."""
    pts = tris.reshape(-1, 3)
    first, inv = _unique_first(pts.astype("<f4"))
    unique = pts[first]
    flat = unique.ravel().tolist()
    rounded = np.fromiter((round(x, dec) for x in flat),
                          dtype=np.float64, count=len(flat)).reshape(-1, 3)
    keep, welded = _unique_first(rounded)
    return unique[keep].copy(), welded[inv].reshape(-1, 3).astype(np.int64, copy=False)


def write_binary_stl(path, verts, faces):
    """Binary STL writer: verts (N,3) float + faces (M,3) int index soup.

    Per-triangle normals are unit cross products of the CCW winding (zero
    for degenerate triangles); the record layout matches the dtype
    try_load_binary_stl_arrays reads back.  The 80-byte header carries a
    high byte so both readers classify the file as binary (OCCT's
    RWStl_Reader::IsAscii treats a first-134-byte run of <=126 bytes as
    ASCII).
    """
    v = np.asarray(verts, np.float64)
    f = np.asarray(faces, np.int64)
    tris = v[f] if len(f) else np.zeros((0, 3, 3))
    n = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
    ln = np.linalg.norm(n, axis=1, keepdims=True)
    n = np.divide(n, ln, out=np.zeros_like(n), where=ln > 0)
    rec = np.zeros(len(f), dtype=[("normal", "<f4", (3,)),
                                   ("vertices", "<f4", (3, 3)),
                                   ("attr", "<u2")])
    rec["normal"] = n
    rec["vertices"] = tris
    with open(path, "wb") as fh:
        fh.write(b"cadrev io3mf".ljust(76, b" ") + b"\xff\xff\xff\xff")
        fh.write(struct.pack("<I", len(f)))
        rec.tofile(fh)


def count_triangles(path):
    """Triangle count of an .stl without loading the mesh.

    Binary: the header count at offset 80, accepted only when the file
    size matches exactly (84 + 50*n -- the same consistency rule
    try_load_binary_stl_arrays uses).  ASCII: stream-count 'facet'
    lines.  Raises OSError when unreadable.
    """
    size = os.path.getsize(path)
    if size >= 84:
        with open(path, "rb") as fh:
            head = fh.read(84)
        (n,) = struct.unpack_from("<I", head, 80)
        if 84 + 50 * n == size:
            return n
    n = 0
    with open(path, "rb") as fh:
        for line in fh:
            if line.strip()[:5] == b"facet":
                n += 1
    return n


def scale_stl(in_path, out_path, factor):
    """Write an STL copy with every vertex scaled by ``factor``.

    Unit conversion for unitless STL input (units.py / main.py
    --units): the file's numbers are interpreted in the declared unit
    and rescaled to millimetres before the pipeline sees them.  Binary
    STL takes the fast numpy path; ASCII STL falls back to a vectorised
    vertex-line parse.  Winding/normals are recomputed by the writer,
    and the float32 quantisation matches the binary reader's noise
    floor, so downstream circle gates behave exactly as for the raw file.
    """
    factor = float(factor)
    if not np.isfinite(factor) or factor <= 0.0:
        raise ValueError(f"scale factor must be finite and > 0: {factor!r}")
    mesh = try_load_binary_mesh(in_path)
    if mesh is not None and mesh.triangles is not None:
        tris = np.asarray(mesh.triangles, np.float64) * factor
        verts = tris.reshape(-1, 3)
        faces = np.arange(len(tris) * 3, dtype=np.int64).reshape(-1, 3)
        write_binary_stl(out_path, verts, faces)
        return
    # ASCII fallback: pull every "vertex x y z" triple, in file order.
    import re
    with open(in_path, "r", encoding="utf-8", errors="replace") as fh:
        text = fh.read()
    triples = re.findall(
        r"vertex\s+([-+0-9.eE]+)\s+([-+0-9.eE]+)\s+([-+0-9.eE]+)", text)
    if not triples:
        raise ValueError(f"no 'vertex' lines found in ASCII STL: {in_path}")
    arr = np.array(triples, dtype=np.float64) * factor
    write_binary_stl(out_path, arr.reshape(-1, 3),
                     np.arange(len(arr), dtype=np.int64).reshape(-1, 3))


def try_load_binary_stl_arrays(path, dec=6, return_stats=False):
    """Read a binary STL (or .3mf) directly into (N, C, vids, vxyz).

    .3mf inputs are conditioned by convert_3mf.load_3mf_meshes (unit scale,
    plate transforms, mirrored-winding repair, float32 rounding so the noise
    floor matches binary STL exactly) and then share this array pipeline.

    Returns None when the existing OCCT reader should handle the input
    (STEP, ASCII STL, malformed or numerically delicate input).
    With return_stats=True, append a dict containing the original triangle
    vertices, areas and diagnostics of the unoriented input mesh.
    """
    if is_3mf(path):
        tris = _tris_from_3mf(path)
        if tris is None:
            return None
        return _arrays_from_triangles(tris, dec, return_stats)
    if not is_stl(path):
        return None
    try:
        with open(path, "rb") as fh:
            buf = fh.read()
    except OSError:
        return None
    if len(buf) < 84:
        return None
    n_tri = struct.unpack_from("<I", buf, 80)[0]
    if n_tri == 0 or 84 + 50 * n_tri != len(buf):
        return None
    # Match RWStl_Reader::IsAscii: OCCT reads files whose first 134 bytes
    # contain no byte above '~' as ASCII. A binary header may itself start
    # with "solid", so the header text alone does not decide the format.
    if not any(b > 126 for b in buf[:134]):
        return None

    dtype = np.dtype([("normal", "<f4", (3,)), ("vertices", "<f4", (3, 3)),
                      ("attr", "<u2")])
    records = np.frombuffer(buf, dtype=dtype, count=n_tri, offset=84)
    tris = records["vertices"].astype(np.float64)
    if not np.isfinite(tris).all():
        return None
    return _arrays_from_triangles(tris, dec, return_stats)


def _arrays_from_triangles(tris, dec=6, return_stats=False, check_delicate=True):
    """Array fast-path processing for a float64 triangle soup (N, 3, 3).

    Shared by the binary-STL file reader and the .3mf reader: validity
    filtering, welding, canonical orientation, per-component volume sign,
    and diagnostics.  Returns the same tuples as
    try_load_binary_stl_arrays -- (N, C, vids, vxyz), plus the extra dict
    when return_stats=True -- or None when the input should be left to
    the OCCT reader path.
    """
    v0, v1, v2 = tris[:, 0], tris[:, 1], tris[:, 2]
    e1, e2, e3 = v1 - v0, v2 - v0, v2 - v1
    cross = _cross3(e1, e2)
    norms = np.linalg.norm(cross, axis=1)
    repeated = (np.all(v0 == v1, axis=1) | np.all(v1 == v2, axis=1)
                | np.all(v2 == v0, axis=1))
    valid = ~repeated & (norms > 0.0)

    # OCCT can raise on very short edges or nearly collinear triangles.
    # Leave those rare inputs to the original reader.
    l1 = np.einsum("ij,ij->i", e1, e1)
    l2 = np.einsum("ij,ij->i", e2, e2)
    l3 = np.einsum("ij,ij->i", e3, e3)
    delicate = valid & ((np.minimum(np.minimum(l1, l2), l3) <= 1.21e-14)
                        | (norms * norms <= 1.21e-14 * l1 * l2))
    if check_delicate and np.any(delicate):
        return None

    tris = tris[valid]
    cross = cross[valid]
    norms = norms[valid]
    if len(tris) == 0:
        return None

    N = cross / norms[:, None]
    C = (tris[:, 0] + tris[:, 1] + tris[:, 2]) / 3.0
    areas = 0.5 * norms

    # stl_io.load_faces always orients STL topology at six decimals; the
    # caller's dec only controls the vertices returned by hinge.load_faces.
    topo_xyz, ids = _weld_arrays(tris, 6)
    raw_complete = True
    distinct = ((ids[:, 0] != ids[:, 1]) & (ids[:, 1] != ids[:, 2])
                & (ids[:, 2] != ids[:, 0]) & (areas > 0.0))
    if not np.all(distinct):
        raw_complete = False
        tris, N, C, areas = tris[distinct], N[distinct], C[distinct], areas[distinct]
        if len(tris) == 0:
            return None
        topo_xyz, ids = _weld_arrays(tris, 6)

    n_f = len(tris)
    if len(topo_xyz) >= 2 ** 32:
        return None

    # Same canonical edge directions and triple products as orient_faces.
    u = ids[:, [0, 1, 2]]
    v = ids[:, [1, 2, 0]]
    w = ids[:, [2, 0, 1]]
    lo, hi = np.minimum(u, v), np.maximum(u, v)
    p0 = topo_xyz[lo]
    e = topo_xyz[hi] - p0
    d = topo_xyz[w] - p0
    cr = _cross3(e, d)
    nn = N[:, None, :]
    signs = (cr[..., 0] * nn[..., 0] + cr[..., 1] * nn[..., 1]
             + cr[..., 2] * nn[..., 2])

    keys = ((lo.astype(np.uint64) << np.uint64(32)) | hi.astype(np.uint64)).ravel()
    # Group half-edges by undirected edge, preserving ascending face order.
    order = np.argsort(keys, kind="stable")
    sorted_keys = keys[order]
    starts = np.concatenate(([0], np.flatnonzero(sorted_keys[1:] != sorted_keys[:-1]) + 1))
    ends = np.concatenate((starts[1:], [len(order)]))
    group_of_sorted = np.zeros(len(order), dtype=np.int64)
    group_of_sorted[starts[1:]] = 1
    np.cumsum(group_of_sorted, out=group_of_sorted)
    half_group = np.empty(len(order), dtype=np.int64)
    half_group[order] = group_of_sorted

    grouped = order.tolist()
    start_l = starts.tolist()
    end_l = ends.tolist()
    hg = half_group.tolist()
    sg = signs.ravel().tolist()

    flip = [False] * n_f
    seen = bytearray(n_f)
    comps = []
    for start in range(n_f):
        if seen[start]:
            continue
        q = deque([start])
        seen[start] = 1
        comp = []
        while q:
            i = q.popleft()
            comp.append(i)
            fi = flip[i]
            base = 3 * i
            for h in range(base, base + 3):
                g = hg[h]
                s = start_l[g]
                end = end_l[g]
                if end - s == 1:
                    continue
                si = sg[h]
                for k in range(s, end):
                    hj = grouped[k]
                    j = hj // 3
                    if seen[j]:
                        continue
                    flip[j] = fi ^ (si * sg[hj] > 0)
                    seen[j] = 1
                    q.append(j)
        comps.append(comp)

    raw_volume = None
    if return_stats and raw_complete:
        raw_contrib = (C[:, 0] * N[:, 0] + C[:, 1] * N[:, 1] + C[:, 2] * N[:, 2]) * areas
        raw_volume = float(np.cumsum(raw_contrib)[-1]) / 3.0

    flipped = np.asarray(flip, dtype=bool)
    N[flipped] *= -1.0
    contrib = (C[:, 0] * N[:, 0] + C[:, 1] * N[:, 1] + C[:, 2] * N[:, 2]) * areas

    if len(comps) == 1:
        # Sequential accumulation matches mesh_volume.
        volume = float(np.cumsum(contrib)[-1]) / 3.0
        if volume < 0.0:
            N *= -1.0
    else:
        values = contrib.tolist()
        for comp in comps:
            tot = 0.0
            for i in comp:
                tot += values[i]
            if tot / 3.0 < 0.0:
                N[comp] *= -1.0

    if dec == 6:
        vxyz, out_ids = topo_xyz, ids
    else:
        vxyz, out_ids = _weld_arrays(tris, dec)
    sorted_ids = np.sort(out_ids, axis=1)
    if dec == 6:
        vids = [row.copy() for row in sorted_ids]
    else:
        vids = [np.array(sorted(set(row)), dtype=np.int64) for row in out_ids.tolist()]
    N /= np.linalg.norm(N, axis=1, keepdims=True)
    if return_stats:
        stats = None
        # read_faces() retains triangles that only become degenerate after
        # welding. Let the original reader diagnose those uncommon inputs.
        if raw_complete:
            counts = ends - starts
            if dec != 6:
                counts = _edge_counts(out_ids)
            stats = _array_stats(vxyz, len(tris), counts, raw_volume)
        extra = {"triangles": tris, "areas": areas, "stats": stats}
        return N, C, vids, vxyz, extra
    return N, C, vids, vxyz


def _edge_counts(ids):
    ids = np.asarray(ids, dtype=np.int64).reshape(-1, 3)
    u = ids[:, [0, 1, 2]]
    v = ids[:, [1, 2, 0]]
    edges = np.stack([np.minimum(u, v), np.maximum(u, v)], axis=2).reshape(-1, 2)
    if len(edges) == 0:
        return np.zeros(0, dtype=np.int64)
    _, counts = np.unique(edges, axis=0, return_counts=True)
    return counts


def _array_stats(vxyz, n_faces, counts, volume):
    vals, nums = np.unique(counts, return_counts=True)
    hist = {int(k): int(c) for k, c in zip(vals, nums)}
    V, E, F = len(vxyz), len(counts), n_faces
    bb = None
    if V:
        lo, hi = vxyz.min(axis=0), vxyz.max(axis=0)
        bb = [float(x) for x in lo] + [float(x) for x in hi]
    return {"triangles": F, "degenerate": 0,
            "vertices": V, "edges": E,
            "volume": volume, "watertight": all(k == 2 for k in hist),
            "edge_incidence_hist": hist,
            "non_manifold_edges": sum(k * c for k, c in hist.items() if k != 2),
            "euler": V - E + F, "bbox": bb}


class BinaryMesh:
    """Array-backed source mesh shared by assembly and reconstruction."""
    def __init__(self, N, C, vids, vxyz, extra=None, dec=6):
        self.N, self.C, self.vids, self.vxyz = N, C, vids, vxyz
        self.dec = dec
        self.triangles = None if extra is None else extra["triangles"]
        self.areas = None if extra is None else extra["areas"]
        self.stats = None if extra is None else extra["stats"]
        self._ids = None

    def __len__(self):
        return len(self.N)

    def index_array(self):
        if self._ids is None:
            self._ids = np.asarray(self.vids, dtype=np.int64)
        return self._ids

    def face_vertices(self, fids=None):
        """Original per-face vertex coordinates, including shared vertices."""
        if self.triangles is not None:
            return self.triangles if fids is None else self.triangles[fids]
        ids = self.index_array()
        return self.vxyz[ids if fids is None else ids[fids]]


def try_load_binary_mesh(path, dec=6):
    fast = try_load_binary_stl_arrays(path, dec, return_stats=True)
    if fast is None:
        return None
    return BinaryMesh(*fast, dec=dec)


def cq_face_reversed(f):
    import cadquery as cq
    return cq.Shape.cast(f.wrapped.Reversed())


def mesh_stats(faces, dec=6):
    """Diagnostics dict for a triangle list: triangles, welded vertices,
    signed volume, watertight (all edges have exactly 2 faces),
    non-manifold edge count, Euler characteristic, bbox, degenerate count.
    Degenerate (zero-area) faces are excluded from topology counts."""
    if isinstance(faces, (str, os.PathLike)):
        mesh = try_load_binary_mesh(faces, dec)
        if mesh is not None and mesh.stats is not None:
            return dict(mesh.stats, edge_incidence_hist=dict(mesh.stats["edge_incidence_hist"]),
                        bbox=None if mesh.stats["bbox"] is None else list(mesh.stats["bbox"]))
        faces = read_faces(faces) if is_stl(faces) else load_faces(faces)
    if isinstance(faces, BinaryMesh):
        if dec == faces.dec and faces.stats is not None:
            st = dict(faces.stats)
            st["edge_incidence_hist"] = dict(faces.stats["edge_incidence_hist"])
            st["bbox"] = None if faces.stats["bbox"] is None else list(faces.stats["bbox"])
            return st
        if faces.stats is not None and faces.triangles is not None:
            vxyz, ids = _weld_arrays(faces.triangles, dec)
            # Different welding tolerances can collapse additional triangles.
            if np.all((ids[:, 0] != ids[:, 1]) & (ids[:, 1] != ids[:, 2])
                      & (ids[:, 2] != ids[:, 0])):
                return _array_stats(vxyz, len(ids), _edge_counts(ids), faces.stats["volume"])
        raise ValueError("binary mesh diagnostics require the original OCCT faces")
    vxyz, fidx = _weld(faces, dec)
    edge_cnt = Counter()
    n_degen = 0
    for ids in fidx:
        if len(ids) != 3 or len(set(ids)) != 3:
            n_degen += 1
            continue
        a, b, c = ids
        for u, v in ((a, b), (b, c), (c, a)):
            if u != v:
                edge_cnt[(min(u, v), max(u, v))] += 1
    inc = Counter(edge_cnt.values())
    watertight = all(k == 2 for k in edge_cnt.values())
    non_manifold = sum(c for c in edge_cnt.values() if c != 2)
    V, E, F = len(vxyz), len(edge_cnt), len(faces) - n_degen
    bb = None
    if V:
        lo, hi = vxyz.min(axis=0), vxyz.max(axis=0)
        bb = [float(x) for x in lo] + [float(x) for x in hi]
    return {"triangles": len(faces), "degenerate": n_degen,
            "vertices": V, "edges": E,
            "volume": mesh_volume(faces), "watertight": watertight,
            "edge_incidence_hist": dict(sorted(inc.items())),
            "non_manifold_edges": non_manifold,
            "euler": V - E + F, "bbox": bb}


def main(path, dec=6):
    stl = is_stl(path)
    mesh = stl or is_3mf(path)
    faces = read_faces(path) if stl else load_faces(path)
    st = mesh_stats(faces, dec)
    kind = "STL" if stl else ("3MF" if is_3mf(path) else "STEP")
    print(f"{kind}: {path}")
    print(f"  triangles={st['triangles']} (degenerate={st['degenerate']})  "
          f"vertices={st['vertices']}  edges={st['edges']}  "
          f"euler=V-E+F={st['euler']}")
    print(f"  signed volume={st['volume']:.6f}  watertight={st['watertight']}  "
          f"non-manifold edges={st['non_manifold_edges']}  "
          f"edge-incidence hist={st['edge_incidence_hist']}")
    if mesh:
        oriented, n_flipped = orient_faces(faces, dec)
        ost = mesh_stats(oriented, dec)
        print(f"  oriented: flipped={n_flipped} dropped_degenerate={st['degenerate']} "
              f"volume={ost['volume']:.6f} watertight={ost['watertight']}")
    if st["bbox"]:
        bb = st["bbox"]
        print(f"  bbox: [{bb[0]:.3f},{bb[1]:.3f},{bb[2]:.3f}] -> "
              f"[{bb[3]:.3f},{bb[4]:.3f},{bb[5]:.3f}]  "
              f"size=({bb[3]-bb[0]:.3f},{bb[4]-bb[1]:.3f},{bb[5]-bb[2]:.3f})")


if __name__ == "__main__":
    main(sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 6)