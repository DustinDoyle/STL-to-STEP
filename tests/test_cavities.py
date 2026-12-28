import os
import re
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
import revolved_loops
from reconstruct import check_manifold


@pytest.mark.parametrize("kind,expected", [
    ("cylinder", {"PLANE": 8, "CYLINDER": 1}),
    ("oblique_cylinder", {"PLANE": 8, "CYLINDER": 1}),
    ("sphere", {"PLANE": 7, "SPHERE": 1}),
    ("cone", {"PLANE": 7, "CONE": 1}),
    ("frustum", {"PLANE": 8, "CONE": 1}),
    ("box", {"PLANE": 12}),
    ("through_hole", {"PLANE": 7, "CYLINDER": 1, "SPHERE": 1}),
    ("multiple", {"PLANE": 9, "CYLINDER": 1, "SPHERE": 1}),
])
def test_nonrevolved_closed_cavities(kind, expected, tmp_path):
    outer = cq.Solid.makeBox(60, 40, 30, cq.Vector(-30, -20, -15))
    sphere = cq.Solid.makeSphere(5)
    if kind == "cylinder":
        cuts = [cq.Solid.makeCylinder(5, 12, cq.Vector(0, 0, -6))]
    elif kind == "oblique_cylinder":
        cuts = [cq.Solid.makeCylinder(5, 12, cq.Vector(3, 2, -6)).rotate(
            cq.Vector(3, 2, 0), cq.Vector(4, 4, 3), 37)]
    elif kind == "sphere":
        cuts = [sphere]
    elif kind == "cone":
        cuts = [cq.Solid.makeCone(6, 0, 12, cq.Vector(0, 0, -6))]
    elif kind == "frustum":
        cuts = [cq.Solid.makeCone(6, 3, 12, cq.Vector(0, 0, -6))]
    elif kind == "box":
        cuts = [cq.Solid.makeBox(12, 10, 8, cq.Vector(-6, -5, -4))]
    elif kind == "through_hole":
        outer = outer.cut(cq.Solid.makeCylinder(3, 40, cq.Vector(-18, 0, -20)))
        cuts = [cq.Solid.makeSphere(5, cq.Vector(12, 0, 0))]
    else:
        cuts = [cq.Solid.makeSphere(5, cq.Vector(-12, 0, 0)),
                cq.Solid.makeCylinder(4, 10, cq.Vector(12, 0, -5))]
    shape = outer
    for cut in cuts:
        shape = shape.cut(cut)
    assert shape.isValid()

    source = tmp_path / f"{kind}.stl"
    output = tmp_path / f"{kind}.step"
    cq.exporters.export(shape, str(source), tolerance=0.03, angularTolerance=0.15)
    mesh = trimesh.load(str(source), force="mesh")
    shells = revolved_loops.split_shells(np.asarray(mesh.triangles))
    assert sorted(revolved_loops.signed_volume(s) < 0 for s in shells) == (
        [False] + [True] * len(cuts))

    env = dict(os.environ, OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1",
               MKL_NUM_THREADS="1")
    proc = subprocess.run(
        [sys.executable, os.path.join(ROOT, "main.py"), str(source), str(output)],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)
    log = proc.stdout + proc.stderr
    assert proc.returncode == 0, log
    solids = cq.importers.importStep(str(output)).solids().vals()
    assert len(solids) == 1
    solid = solids[0]
    assert solid.isValid()
    assert check_manifold(solid) == 0
    assert len(solid.Shells()) == 1 + len(cuts)
    assert solid.Volume() == pytest.approx(shape.Volume(), rel=1e-4)
    assert Counter(f.geomType() for f in solid.Faces()) == Counter(expected)
    final = log.rsplit("fidelity: input bodies=", 1)[-1]
    deviations = [float(x) for x in re.findall(r"deviation max=([0-9.]+)", final)]
    assert deviations and max(deviations) < 0.1, log
    assert fidelity.check(str(source), solids)
