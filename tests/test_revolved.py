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


def _full_sphere(radius, center=(0, 0, 0)):
    return cq.Solid.makeSphere(radius, cq.Vector(*center),
                               angleDegrees1=-90, angleDegrees2=90)


def _export_shape(shape, tmp_path, name):
    path = tmp_path / f"{name}.stl"
    cq.exporters.export(shape, str(path), tolerance=0.03, angularTolerance=0.15)
    mesh = trimesh.load(str(path), force="mesh")
    return path, np.asarray(mesh.triangles, float)


def _run_cli(shape, tmp_path, name):
    import main

    path, T = _export_shape(shape, tmp_path, name)
    output = tmp_path / f"{name}.step"
    with contextlib.redirect_stdout(io.StringIO()):
        code = main.run(str(path), str(output))
    assert code == main.EXIT_OK
    solids = cq.importers.importStep(str(output)).solids().vals()
    for solid in solids:
        assert solid.isValid()
        assert check_manifold(solid) == 0
    assert sum(s.Volume() for s in solids) == pytest.approx(shape.Volume(), rel=1e-4)
    return solids, T


def test_axis_aligned_solid_cli(tmp_path):
    shape = _revolved(_PROFILES["solid"])
    solids, T = _run_cli(shape, tmp_path, "axis_solid")
    assert len(solids) == 1
    assert _assert_valid(solids[0], T) == Counter(
        {"PLANE": 2, "CYLINDER": 2, "TORUS": 1, "CONE": 1})


def _cone_torus():
    return _revolved([
        (0, 0), (10, 0), (18, 10),
        ("arc", (18, 16), (12, 20)),
        (5, 28), (0, 28),
    ])


@pytest.mark.parametrize("kind,expected", [
    ("cone_torus", {"PLANE": 2, "CONE": 2, "TORUS": 1}),
    ("hemisphere", {"PLANE": 1, "SPHERE": 1}),
    ("full_sphere", {"SPHERE": 1}),
])
def test_cylinder_free_revolved_profiles(kind, expected, tmp_path):
    import revolved_loops

    if kind == "cone_torus":
        shape = _cone_torus()
    elif kind == "hemisphere":
        shape = cq.Solid.makeSphere(12)
    else:
        shape = _full_sphere(12)
    if kind == "hemisphere":
        # The hemisphere must also survive STEP export and reloading.
        solids, T = _run_cli(shape, tmp_path, kind)
        assert len(solids) == 1
        solid = solids[0]
    else:
        _, T = _export_shape(shape, tmp_path, kind)
        solid, _ = revolved_loops.recover_revolved(T)
    assert solid is not None
    assert _assert_valid(solid, T) == Counter(expected)
    assert solid.Volume() == pytest.approx(shape.Volume(), rel=1e-4)


@pytest.mark.parametrize("kind", ["hollow_sphere", "cylindrical", "spherical"])
def test_closed_internal_cavities(kind, tmp_path):
    import fidelity
    import revolved_loops

    if kind == "hollow_sphere":
        shape = _full_sphere(12).cut(_full_sphere(7))
    elif kind == "cylindrical":
        shape = cq.Solid.makeCylinder(15, 30).cut(
            cq.Solid.makeCylinder(5, 14, cq.Vector(0, 0, 8)))
    else:
        outer = _revolved([(0, 0), (15, 0), (15, 12), (10, 20), (10, 30), (0, 30)])
        shape = outer.cut(_full_sphere(4, (0, 0, 10)))
    if kind == "hollow_sphere":
        solids, T = _run_cli(shape, tmp_path, kind)
        assert len(solids) == 1
        solid = solids[0]
    else:
        path, T = _export_shape(shape, tmp_path, kind)
        solid = revolved_loops.build_multi_loop(T)
        assert solid is not None
        with contextlib.redirect_stdout(io.StringIO()):
            assert fidelity.check(str(path), [solid])
    _assert_valid(solid, T)
    assert len(solid.Shells()) == 2
    assert solid.Volume() == pytest.approx(shape.Volume(), rel=1e-4)


def test_coaxial_nested_loops(tmp_path):
    import revolved_loops

    inner = _cone_torus()
    outer = _revolved([(24, 0), (28, 0), (34, 10), (28, 28), (24, 28)])
    shape = cq.Compound.makeCompound([inner, outer])
    _, T = _export_shape(shape, tmp_path, "nested")
    shells = revolved_loops.split_shells(T)
    assert len(revolved_loops.cavity_groups(shells)) == 2
    result = revolved_loops.build_multi_loop(T)
    assert result is not None
    solids = result.Solids()
    assert len(solids) == 2
    assert all(s.isValid() and check_manifold(s) == 0 for s in solids)
    assert sum(s.Volume() for s in solids) == pytest.approx(
        inner.Volume() + outer.Volume(), rel=1e-4)


def _sphere_point(degrees, radius=12.0, z=20.0):
    angle = np.radians(degrees)
    return (float(radius * np.cos(angle)), float(z + radius * np.sin(angle)))


@pytest.mark.parametrize("kind,expected", [
    ("dome", {"PLANE": 1, "CYLINDER": 1, "SPHERE": 1}),
    ("zone", {"PLANE": 2, "CYLINDER": 2, "SPHERE": 1}),
    ("cone_cap", {"PLANE": 1, "CONE": 1, "SPHERE": 1}),
    ("rotated_cap", {"PLANE": 1, "CONE": 1, "SPHERE": 1}),
    ("through", {"PLANE": 1, "CYLINDER": 2, "SPHERE": 1}),
    ("torus_and_sphere", {"PLANE": 2, "CYLINDER": 3, "TORUS": 1, "SPHERE": 1}),
])
def test_multifeature_spherical_segments(kind, expected, tmp_path):
    import revolved_loops

    p = _sphere_point
    lower, upper = p(-40), p(40)
    profiles = {
        "dome": [(0, 0), (12, 0), (12, 20),
                 ("arc", p(45), (0, 32))],
        "zone": [(0, 0), (lower[0], 0), lower,
                 ("arc", p(0), upper), (upper[0], 36), (0, 36)],
        "cone_cap": [(0, 0), (16, 0), p(30),
                     ("arc", p(60), (0, 32))],
        "through": [(3, 0), (12, 0), (12, 20),
                    ("arc", p(60), (3, 20 + np.sqrt(144 - 9)))],
    }
    # A lower toroidal fillet joins a wider cylinder to the spherical dome.
    profiles["torus_and_sphere"] = [
        (0, 0), (12, 0), (12, 3),
        ("arc", (14 - np.sqrt(2), 3 + np.sqrt(2)), (14, 5)),
        (14, 18), (12, 18), (12, 20),
        ("arc", p(45), (0, 32)),
    ]
    profiles["rotated_cap"] = profiles["cone_cap"]
    shape = _revolved(profiles[kind])
    assert shape.isValid()
    if kind in ("zone", "rotated_cap", "through"):
        import main

        path, T = _export_shape(shape, tmp_path, kind)
        if kind == "rotated_cap":
            mesh = _rotate(trimesh.load(str(path), force="mesh"))
            mesh.export(str(path))
            T = np.asarray(trimesh.load(str(path), force="mesh").triangles, float)
        output = tmp_path / f"{kind}.step"
        with contextlib.redirect_stdout(io.StringIO()):
            code = main.run(str(path), str(output))
        assert code == main.EXIT_OK
        solids = cq.importers.importStep(str(output)).solids().vals()
        assert len(solids) == 1
        solid = solids[0]
    else:
        _, T = _export_shape(shape, tmp_path, kind)
        solid = revolved.build_revolved_base(
            [], [], T, np.arange(len(T)), preserve_caps=True,
            axis=(np.array([0.0, 0.0, 1.0]), np.zeros(3)))
        if solid is None:
            solid, _ = revolved_loops.recover_revolved(T)
    assert solid is not None
    surfaces = _assert_valid(solid, T)
    assert surfaces == Counter(expected)
    assert surfaces["REVOLUTION"] == 0
    assert solid.Volume() == pytest.approx(shape.Volume(), rel=1e-4)
    for face in solid.Faces():
        if face.geomType() == "SPHERE":
            from OCP.BRepAdaptor import BRepAdaptor_Surface

            sphere = BRepAdaptor_Surface(face.wrapped).Sphere()
            assert sphere.Radius() == pytest.approx(12.0, abs=1e-3)


@pytest.mark.parametrize("kind,angle,axis", [
    ("dome", 47, [1, 2, 3]),
    ("capsule", 79, [0.3, -1, 2]),
])
def test_rotated_tangent_hemispheres_cli(kind, angle, axis, tmp_path):
    import fidelity
    import main

    d = 12.0 / np.sqrt(2.0)
    if kind == "dome":
        profile = [(0, 0), (12, 0), (12, 20),
                   ("arc", (d, 20 + d), (0, 32))]
        expected = {"PLANE": 1, "CYLINDER": 1, "SPHERE": 1}
    else:
        profile = [(0, -12), ("arc", (d, -d), (12, 0)), (12, 20),
                   ("arc", (d, 20 + d), (0, 32))]
        expected = {"CYLINDER": 1, "SPHERE": 2}
    shape = _revolved(profile)
    assert shape.isValid()
    path, _ = _export_shape(shape, tmp_path, kind)
    mesh = trimesh.load(str(path), force="mesh")
    matrix = trimesh.transformations.rotation_matrix(np.radians(angle), axis)
    matrix[:3, 3] = [13, -7, 21]
    mesh.apply_transform(matrix)
    mesh.export(str(path))
    T = np.asarray(trimesh.load(str(path), force="mesh").triangles, float)

    output = tmp_path / f"{kind}_rotated.step"
    with contextlib.redirect_stdout(io.StringIO()):
        code = main.run(str(path), str(output))
    assert code == main.EXIT_OK
    solids = cq.importers.importStep(str(output)).solids().vals()
    assert len(solids) == 1
    solid = solids[0]
    surfaces = _assert_valid(solid, T)
    assert surfaces == Counter(expected)
    assert surfaces["REVOLUTION"] == 0
    assert solid.Volume() == pytest.approx(shape.Volume(), rel=1e-4)
    fidelity._solid_body(solid.copy())
    with contextlib.redirect_stdout(io.StringIO()):
        assert fidelity.check(str(path), solids)
