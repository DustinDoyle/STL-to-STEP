"""Report-only fidelity reason collection and exit-4 RESULT tokens."""
import os
import re
import subprocess
import sys

import cadquery as cq
import pytest
import trimesh

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import assemble
import cone_fit
import fidelity
import main
import primitives
import reconstruct
import sculpted_plate

CUBE = os.path.join(ROOT, "fixtures", "stl", "cube_20__medium.stl")


def box(x=20, y=20, z=20, origin=(0, 0, 0)):
    return cq.Solid.makeBox(x, y, z, cq.Vector(*origin))


def test_collector_reasons(tmp_path, monkeypatch):
    plate = trimesh.creation.box(extents=(100, 100, 2))
    plate.apply_translation((50, 50, 1))
    plate_path = str(tmp_path / "plate.stl")
    plate.export(plate_path)
    collector = {}
    cases = [
        (CUBE, [box(origin=(0, 0, 1))], ["deviation"]),
        (plate_path, [box(100, 100, 1.9)], ["volume"]),
        (CUBE, [box(), box(2, 2, 2, (30, 0, 0))], ["count"]),
        (CUBE, [], ["count", "empty"]),
        (CUBE, [box()], []),
    ]
    for source, solids, expected in cases:
        collector["stale"] = True
        assert fidelity.check(source, solids, collector=collector) is (not expected)
        assert collector["reasons"] == expected and "stale" not in collector
        if expected in (["deviation"], ["volume"]):
            assert set(collector["worst"]) == {
                "volume_error", "deviation", "limit", "euler_in", "euler_out"}
        else:
            assert collector["worst"] is None

    original = fidelity._solid_body
    for change, expected in [
        ({"euler": 0}, ["topology"]),
        ({"closed": False}, ["manifold", "topology"]),
    ]:
        monkeypatch.setattr(fidelity, "_solid_body",
                            lambda s, change=change: dict(original(s), **change))
        assert not fidelity.check(CUBE, [box()], collector=collector)
        assert collector["reasons"] == expected

    monkeypatch.setattr(fidelity, "_load_input", lambda path: [])
    assert not fidelity.check(CUBE, [], collector=collector)
    assert collector == {"reasons": ["empty"], "worst": None}


@pytest.mark.parametrize("solids", [[box()], [box(20, 20, 15)], []])
def test_collector_does_not_change_result_or_stdout(solids, capsys):
    logs, results = [], []
    for kwargs in ({}, {"collector": None}, {"collector": {}}):
        results.append(fidelity.check(CUBE, solids, **kwargs))
        logs.append(re.sub(r"\(\d+\.\d+ s\)", "(time)", capsys.readouterr().out))
    assert results == [results[0]] * 3
    assert logs == [logs[0]] * 3 and "fidelity: " in logs[0]
    assert results[0] is (len(solids) == 1 and solids[0].Volume() == pytest.approx(8000))


@pytest.mark.parametrize("case, expected", [
    ("discarded", "deviation,volume"),
    ("retained", "deviation"),
    ("sculpted", "deviation"),
])
def test_main_reports_retained_output(case, expected, tmp_path, monkeypatch, capsys):
    initial = box(20, 20, 15)
    if case == "retained":
        initial = cq.Compound.makeCompound([box(2, 2, 2), box(2, 2, 2, (10, 0, 0))])

    def route(paths, out_path=None, **kwargs):
        cq.exporters.export(initial, out_path)
        return {"route": "reconstruct"}

    def fallback(paths, out_path=None, **kwargs):
        cq.exporters.export(box(origin=(0, 0, 0.5)), out_path)

    def sculpt(work, out_path, hinge_json, tors, existing_solids=None, td=None,
               collector=None):
        if case != "sculpted":
            return None, False
        alt = [box(origin=(0, 0, 1))]
        cq.exporters.export(alt[0], out_path)
        return alt, fidelity.check(work, alt, collector=collector)

    monkeypatch.setattr(reconstruct, "route_main", route)
    monkeypatch.setattr(assemble, "assemble_main", fallback)
    monkeypatch.setattr(cone_fit, "detect_cones", lambda *a, **k: [{}])
    monkeypatch.setattr(primitives, "detect_primitives", lambda *a, **k: ([], [{}]))
    monkeypatch.setattr(sculpted_plate, "recover", sculpt)
    assert main._run(CUBE, str(tmp_path / "out.step")) == main.EXIT_FIDELITY
    log = capsys.readouterr().out
    assert "trying subtractive assembly" in log
    if case == "retained":
        assert "retained superior subtractive fallback" in log
    result = [line for line in log.splitlines() if line.startswith("RESULT:")][-1]
    assert result.endswith("(output retained for inspection) reason=" + expected), log


def test_cli_fidelity_failure_includes_reason(tmp_path):
    source = os.path.join(ROOT, "fixtures", "synthetic_revolved",
                          "torus_fillet_spherical_dome_rotated.step")
    env = dict(os.environ, OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1",
               MKL_NUM_THREADS="1", PYTHONPATH=ROOT)
    proc = subprocess.run(
        [sys.executable, os.path.join(ROOT, "main.py"), source,
         str(tmp_path / "out.step")],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)
    assert proc.returncode == main.EXIT_FIDELITY, proc.stdout + proc.stderr
    results = [line for line in proc.stdout.splitlines() if line.startswith("RESULT:")]
    assert results and re.search(
        r"\(output retained for inspection\) reason=[a-z]+(,[a-z]+)*$", results[-1])
