import contextlib
import io
import json
import os
import sys
from collections import Counter

for _v in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_v, "1")

import cadquery as cq
import numpy as np
import pytest
import trimesh

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import assemble
import hinge
import primitives
import revolved
import stl_io
from reconstruct import check_manifold


def _revolved(points):
    """Revolve an (r, z) profile; ("arc", mid, end) denotes a circular arc."""
    def vec(p):
        return cq.Vector(float(p[0]), 0.0, float(p[1]))

    edges = []
    cur = points[0]
    for item in points[1:]:
        if item[0] == "arc":
            edges.append(cq.Edge.makeThreePointArc(vec(cur), vec(item[1]), vec(item[2])))
            cur = item[2]
        else:
            edges.append(cq.Edge.makeLine(vec(cur), vec(item)))
            cur = item
    if np.linalg.norm(np.asarray(cur, float) - np.asarray(points[0], float)) > 1e-9:
        edges.append(cq.Edge.makeLine(vec(cur), vec(points[0])))
    return cq.Solid.revolve(cq.Wire.assembleEdges(edges), [], 360.0,
                            cq.Vector(0, 0, 0), cq.Vector(0, 0, 1))


_D = 5.0 / np.sqrt(2.0)
_OUTER = [
    (20, 0), (20, 12),
    ("arc", (15 + _D, 12 + _D), (15, 17)),
    (15, 30), (12, 33),
]
_PROFILES = {
    "solid": [(0, 0)] + _OUTER + [(0, 33)],
    "through": [(5, 0)] + _OUTER + [(5, 33)],
    "blind": [(0, 0)] + _OUTER + [(5, 33), (5, 10), (0, 10)],
    "stepped": [(4, 0)] + _OUTER + [(8, 33), (8, 25), (4, 25)],
    "single_through": [
        (5, 0), (20, 0), (20, 20),
        ("arc", (15 + _D, 20 + _D), (15, 25)),
        (5, 25),
    ],
}


def _mesh(kind, tmp_path, rotated=False):
    shape = _revolved(_PROFILES[kind])
    path = tmp_path / f"{kind}.stl"
    cq.exporters.export(shape, str(path), tolerance=0.03, angularTolerance=0.15)
    mesh = trimesh.load(str(path), force="mesh")
    if rotated:
        mesh = _rotate(mesh)
        mesh.export(str(path))
    return path, shape


def _rotate(mesh):
    mesh = mesh.copy()
    matrix = trimesh.transformations.rotation_matrix(np.radians(47), [1, 2, 3])
    matrix[:3, 3] = [13, -7, 21]
    mesh.apply_transform(matrix)
    return mesh


def _assemble(path):
    patch_path = str(path) + ".json"
    with contextlib.redirect_stdout(io.StringIO()):
        hinge.main(str(path), json_out=patch_path, min_fam=20)
        spheres, tori = primitives.detect_primitives(str(path))
    with open(patch_path) as fh:
        patches = json.load(fh)["patches"]
    faces = stl_io.try_load_binary_mesh(str(path))
    if faces is None:
        faces = stl_io.load_faces(str(path))
    ids = np.arange(len(faces))
    T, _ = assemble._component_triangles(faces, ids)
    pts = T.reshape(-1, 3)
    bbox = tuple(pts.min(axis=0)) + tuple(pts.max(axis=0))
    with contextlib.redirect_stdout(io.StringIO()):
        solid, report = assemble.assemble_component(
            patches, faces, bbox, spheres=spheres, tori=tori, comp_fids=ids)
    assert solid is not None
    return solid, report, T


def _assert_valid(solid, T):
    assert solid.isValid()
    assert len(solid.Solids()) == 1
    assert check_manifold(solid) == 0
    result = revolved.compare(T, solid)
    assert result is not None and result["passed"], result
    assert result["deviation"] < 0.1, result
    return Counter(f.geomType() for f in solid.Faces())


@pytest.mark.parametrize("kind,expected", [
    ("through", {"PLANE": 2, "CYLINDER": 3, "TORUS": 1, "CONE": 1}),
    ("blind", {"PLANE": 3, "CYLINDER": 3, "TORUS": 1, "CONE": 1}),
    ("stepped", {"PLANE": 3, "CYLINDER": 4, "TORUS": 1, "CONE": 1}),
    ("single_through", {"PLANE": 2, "CYLINDER": 2, "TORUS": 1}),
])
def test_coaxial_bores(kind, expected, tmp_path):
    path, shape = _mesh(kind, tmp_path)
    solid, report, T = _assemble(path)
    assert report["base"].startswith("revolved profile"), report
    assert _assert_valid(solid, T) == Counter(expected)
    assert solid.Volume() == pytest.approx(shape.Volume(), rel=1e-4)


@pytest.mark.parametrize("kind,expected", [
    ("solid", {"PLANE": 2, "CYLINDER": 2, "TORUS": 1, "CONE": 1}),
    ("through", {"PLANE": 2, "CYLINDER": 3, "TORUS": 1, "CONE": 1}),
])
def test_rotated_revolved_solids(kind, expected, tmp_path):
    path, shape = _mesh(kind, tmp_path, rotated=True)
    solid, report, T = _assemble(path)
    assert report["base"].startswith("revolved profile"), report
    assert _assert_valid(solid, T) == Counter(expected)
    assert solid.Volume() == pytest.approx(shape.Volume(), rel=1e-4)


def test_rotated_funnel_cli(tmp_path):
    import main

    source = os.path.join(ROOT, "fixtures", "stl", "Funnel_Cake_Medium_Difficulty.stl")
    mesh = _rotate(trimesh.load(source, force="mesh"))
    path = tmp_path / "rotated_funnel.stl"
    mesh.export(str(path))
    output = tmp_path / "rotated_funnel.step"
    with contextlib.redirect_stdout(io.StringIO()):
        code = main.run(str(path), str(output))
    assert code == main.EXIT_OK
    solid = cq.importers.importStep(str(output)).val()
    loaded = trimesh.load(str(path), force="mesh")
    surfaces = _assert_valid(solid, np.asarray(loaded.triangles, float))
    assert surfaces == Counter({"PLANE": 5, "CYLINDER": 13, "CONE": 2, "TORUS": 2})
    assert solid.Volume() == pytest.approx(364405.312, rel=1e-4)
