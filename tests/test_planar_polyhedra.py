import os
import subprocess
import sys
from collections import Counter

import cadquery as cq
import numpy as np
import pytest
import trimesh

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import fidelity
import planar_polyhedra
import stl_io
from reconstruct import check_manifold


def convert(source, output):
    env = dict(os.environ, OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1",
               MKL_NUM_THREADS="1")
    return subprocess.run(
        [sys.executable, os.path.join(ROOT, "main.py"), str(source), str(output)],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)


@pytest.mark.parametrize("name,triangles,volume,planes", [
    ("tetris_L", 20, 24000.0, 8),
    ("tetris_T", 28, 32000.0, 10),
])
def test_tetris_stl_converts_to_planar_solid(name, triangles, volume, planes, tmp_path):
    source = os.path.join(ROOT, "fixtures", "stl", name + "__medium.stl")
    assert stl_io.count_triangles(source) == triangles
    assert len(stl_io.try_load_binary_stl_arrays(source)[0]) == triangles
    output = tmp_path / (name + ".step")
    proc = convert(source, output)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    solids = cq.importers.importStep(str(output)).solids().vals()
    assert len(solids) == 1
    solid = solids[0]
    assert solid.isValid() and check_manifold(solid) == 0
    assert solid.Volume() == pytest.approx(volume)
    assert Counter(f.geomType() for f in solid.Faces()) == {"PLANE": planes}
    assert fidelity.check(source, solids)


def test_rotated_tetris_with_mixed_winding(tmp_path):
    source = os.path.join(ROOT, "fixtures", "stl", "tetris_L__medium.stl")
    mesh = trimesh.load(source, force="mesh")
    mesh.apply_transform(trimesh.transformations.euler_matrix(0.3, 0.5, 0.7))
    mesh.apply_translation([12.0, -7.0, 4.0])
    faces = np.asarray(mesh.faces).copy()
    faces[::3] = faces[::3, ::-1]
    path = tmp_path / "rotated.stl"
    stl_io.write_binary_stl(str(path), mesh.vertices, faces)
    output = tmp_path / "rotated.step"
    solids = planar_polyhedra.recover(str(path), str(output))
    assert solids and len(solids) == 1
    assert solids[0].isValid() and check_manifold(solids[0]) == 0
    assert solids[0].Volume() == pytest.approx(24000.0, rel=1e-5)
    assert Counter(f.geomType() for f in solids[0].Faces()) == {"PLANE": 8}


def test_planar_fallback_rejects_open_and_curved_meshes(tmp_path):
    source = os.path.join(ROOT, "fixtures", "stl", "tetris_T__medium.stl")
    mesh = trimesh.load(source, force="mesh")
    opened = tmp_path / "open.stl"
    stl_io.write_binary_stl(str(opened), mesh.vertices, mesh.faces[:-1])
    output = tmp_path / "out.step"
    assert planar_polyhedra.recover(str(opened), str(output)) is None
    cylinder = tmp_path / "cylinder.stl"
    trimesh.creation.cylinder(radius=5, height=10, sections=32).export(str(cylinder))
    assert planar_polyhedra.recover(str(cylinder), str(output)) is None
    assert not output.exists()


def test_gui_declined_message_distinguishes_empty_3mf():
    # Load only the message helper so this test does not require Tk.
    import ast
    tree = ast.parse(open(os.path.join(ROOT, "stl_to_step_gui.py"),
                          encoding="utf-8").read())
    nodes = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == "explain_exit_code":
            nodes.append(node)
        elif isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id in
                ("_MAIN_PY_EXIT_HELP", "_CONVERT_3MF_EXIT_HELP")
                for t in node.targets):
            nodes.append(node)
    namespace = {}
    exec(compile(ast.Module(body=nodes, type_ignores=[]),
                 "stl_to_step_gui.py", "exec"), namespace)
    explain_exit_code = namespace["explain_exit_code"]

    template = "python main.py {input} {output}"
    declined = "DECLINED: pipeline wrote no /tmp/tetris_L.step\n"
    for stdout in (None, declined):
        message = explain_exit_code(2, template, stdout)
        assert "could not reconstruct a solid" in message
        assert "no triangles" not in message
    empty = explain_exit_code(
        2, template, "DECLINED: /tmp/empty.3mf: 3MF carries no triangles\n")
    assert "3MF carries no triangles" in empty
    assert "strict watertight" in explain_exit_code(2, "python convert_3mf.py")
    assert explain_exit_code(0, template) is None
