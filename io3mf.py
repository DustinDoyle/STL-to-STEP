"""3MF (3D Manufacturing Format) mesh reader -- stdlib only.

A 3MF file is an OPC zip package; the triangle soup lives in the part whose
content type is application/vnd.ms-model3dmanufacturing-core-3mf (conventionally
3D/3dmodel.model).  trimesh's own 3MF loader needs the optional `networkx`
dependency, which this venv does not carry, so the zip+XML is read directly
with zipfile + xml.etree -- no new dependencies.

Conventions (3MF Core Specification 3.3 "3D Matrices", cross-checked against
trimesh.exchange.threemf._attrib_to_transform):
- <item transform="..."> carries 12 decimals = the row-major rows 0..3 x
  columns 0..2 of the 4x4 affine matrix, last column fixed (0,0,0,1).  The
  matrix acts row-vector style (p' = p M): translation is the 10th-12th
  value and the linear part is the transpose of the 3x3 block.
- <model unit="..."> scales vertices to millimetres (the pipeline's STEP
  unit): millimeter (default) / micron / inch / centimeter / nanometer.
- <triangle v1 v2 v3> is CCW-outward per spec; a transform with negative
  determinant flips handedness, so the winding is reversed after transform
  to keep the signed volume positive (spec 3.3 requirement).
- <object type="component"> instances are expanded recursively (they are
  placed copies of other objects); <object type="model"> carries the
  <mesh>.  Items referencing absent objects, or non-mesh objects, are
  warned about and skipped.

This is the reader half of the future .3mf -> .stl conversion option
(STATE.md 7 #16); main.py uses it to feed .3mf inputs through the mesh
pipeline unchanged.
"""

import warnings
import zipfile
import xml.etree.ElementTree as ET

import numpy as np

NS = "{http://schemas.microsoft.com/3dmanufacturing/core/2015/02}"
CORE_CT = "application/vnd.ms-model3dmanufacturing-core-3mf"

# <model unit=...> value -> millimetre scale factor
UNIT_TO_MM = {
    "millimeter": 1.0,
    "millimetre": 1.0,
    "mm": 1.0,
    "micron": 1e-3,
    "micrometer": 1e-3,
    "inch": 25.4,
    "centimeter": 10.0,
    "centimetre": 10.0,
    "nanometer": 1e-6,
    "nanometre": 1e-6,
}


def _model_part_names(zf):
    """Zip entry names holding the 3MF model XML (content type, then fallback)."""
    names = []
    try:
        ct = ET.fromstring(zf.read("[Content_Types].xml"))
    except (KeyError, ET.ParseError):
        ct = None
    if ct is not None:
        ns = "{http://schemas.openxmlformats.org/package/2006/content-types}"
        for el in ct:
            if el.tag == ns + "Default" and el.get("ContentType") == CORE_CT:
                ext = (el.get("Extension") or "").lower()
                names += [n for n in zf.namelist()
                         if n.lower().endswith("." + ext)]
    if not names:  # fall back to the conventional part name
        names = [n for n in zf.namelist() if n.endswith("3dmodel.model")]
    return names


def _attrib_to_matrix(attrib):
    """12-decimal row-major transform attribute -> (4,4) float64.

    Mirrors trimesh: values reshape((4, 3)).T placed in rows 0..2 of an
    identity 4x4 (translation = values[9:12], linear part = values.T).
    """
    m = np.eye(4)
    raw = (attrib or "").split()
    if not raw:
        return m
    if len(raw) != 12:
        warnings.warn(f"3MF transform has {len(raw)} values (spec: 12); "
                      "ignoring it")
        return m
    m[:3, :4] = np.array([float(t) for t in raw],
                          dtype=np.float64).reshape((4, 3)).T
    return m


def _mesh_of(obj_el):
    """(verts (n,3), faces (m,3) int) from one <object type=model>, or None."""
    mesh = obj_el.find(NS + "mesh")
    if mesh is None:
        return None
    vels = mesh.find(NS + "vertices")
    tels = mesh.find(NS + "triangles")
    if vels is None or tels is None:
        return None
    verts = np.array([[float(v.get("x")), float(v.get("y")),
                       float(v.get("z"))] for v in vels], dtype=np.float64)
    faces = np.array([[int(t.get("v1")), int(t.get("v2")), int(t.get("v3"))]
                      for t in tels], dtype=np.int64)
    return verts, faces


def _object_soup(oid, by_id, depth):
    """Expand object resource oid to one (verts, faces) soup.

    type=model objects contribute their <mesh>; type=component objects are
    expanded recursively through their <components> placements.
    """
    if depth > 16:
        raise RuntimeError(f"3MF component recursion too deep (object {oid})")
    obj = by_id.get(oid)
    if obj is None:
        warnings.warn(f"3MF references missing object {oid!r}; skipped")
        return None, None
    comps = obj.find(NS + "components")
    if comps is None:
        mf = _mesh_of(obj)
        if mf is None:
            warnings.warn(f"3MF object {oid} has no <mesh>; skipped")
        return mf if mf else (None, None)
    vs, fs = [], []
    for comp in comps.findall(NS + "component"):
        m = _attrib_to_matrix(comp.get("transform"))
        sv, sf = _object_soup(comp.get("objectid"), by_id, depth + 1)
        if sv is None or len(sf) == 0:
            continue
        off = sum(v.shape[0] for v in vs)
        vs.append(_xform(sv, m))
        fs.append(sf + off)
    if not vs:
        return None, None
    return np.concatenate(vs), np.concatenate(fs)


def _xform(verts, m):
    """Row-vector transform p' = p M (translation = M's last row)."""
    h = np.hstack([np.asarray(verts, np.float64),
                   np.ones((len(verts), 1))])
    return (h @ m.T)[:, :3]


def load(path):
    """-> (verts (N,3) float64 mm, faces (M,3) int64): every <build> item
    concatenated, units scaled to mm, item transforms applied, winding
    reversed where a transform has negative determinant."""
    with zipfile.ZipFile(path) as zf:
        names = _model_part_names(zf)
        if not names:
            raise RuntimeError(f"no 3MF model part in {path}")
        root = ET.fromstring(zf.read(names[0]))

    unit = (root.get("unit") or "millimeter").strip().lower()
    scale = UNIT_TO_MM.get(unit)
    if scale is None:
        warnings.warn(f"unknown 3MF unit '{unit}'; assuming millimeter")
        scale = 1.0

    resources = root.find(NS + "resources")
    by_id = {}
    if resources is not None:
        for obj in resources.findall(NS + "object"):
            by_id[obj.get("id")] = obj

    build = root.find(NS + "build")
    pairs = [(it.get("objectid"), _attrib_to_matrix(it.get("transform")))
             for it in (build.findall(NS + "item") if build is not None else [])]
    if not pairs:
        pairs = [(oid, np.eye(4)) for oid in by_id]
    if not pairs:
        warnings.warn(f"3MF {path} has no <build> items; nothing to load")
        return np.zeros((0, 3)), np.zeros((0, 3), dtype=np.int64)

    vs, fs = [], []
    for oid, item_m in pairs:
        sv, sf = _object_soup(oid, by_id, 0)
        if sv is None or len(sf) == 0:
            continue
        det = np.linalg.det(item_m[:3, :3])
        off = sum(v.shape[0] for v in vs)
        vs.append(_xform(sv, item_m) * scale)
        faces = sf + off
        if det < 0:  # spec 3.3: keep the signed volume positive
            faces = faces[:, [1, 0, 2]]
        fs.append(faces)
    if not vs:
        return np.zeros((0, 3)), np.zeros((0, 3), dtype=np.int64)
    return np.concatenate(vs), np.concatenate(fs)
