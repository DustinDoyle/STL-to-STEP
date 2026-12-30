"""Unit handling contract (Dustin, 2026-12-28).

STL is unitless by specification, so the unit must be declared:
main.py --units interprets STL coordinates (cm -> mm, inch -> mm, ...)
and --out-units expresses the output STEP geometry in the requested
unit (mm -> cm / inch "vice versa").  3MF/STEP carry their own units
and ignore --units (note printed).

Exit-code contract stays: 0=OK, 1=ERROR, 2=DECLINED, 3=USAGE, 4=FIDELITY.
"""

import os
import re
import subprocess
import sys

import pytest
import trimesh

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable
MAIN = os.path.join(ROOT, "main.py")

VOL_RE = re.compile(r"volume=([0-9.eE+-]+)")
CUBE_EDGE = 10.0          # mm
CUBE_MM3 = CUBE_EDGE ** 3  # 1000 mm^3


@pytest.fixture(scope="module")
def cube(tmp_path_factory):
    d = tmp_path_factory.mktemp("units")
    path = str(d / "cube_10mm.stl")
    trimesh.creation.box(extents=(CUBE_EDGE,) * 3).export(path)
    return path


def run_main(cube, out, *extra):
    return subprocess.run([PY, MAIN, *extra, cube, out],
                          capture_output=True, text=True, timeout=300)


def result_vol(proc):
    # Last "volume=" occurrence is the RESULT line (the fidelity body
    # line reports the PRE-scale mm volume; --out-units scaling happens
    # after the gate).
    ms = VOL_RE.findall(proc.stdout)
    assert ms, proc.stdout[-400:]
    return float(ms[-1])


# ---------------------------------------------------------------- pure tests

def test_unit_table_matches_convert_3mf():
    """units.UNIT_TO_MM must stay byte-identical to convert_3mf's table
    (the 3MF path is the authority; STL must not drift from it)."""
    import units
    import convert_3mf
    assert units.UNIT_TO_MM == convert_3mf.UNIT_TO_MM


@pytest.mark.parametrize("name,factor", [
    ("mm", 1.0), ("millimeter", 1.0), ("millimetres", None),
    ("cm", 10.0), ("centimeter", 10.0),
    ("in", 25.4), ("inch", 25.4),
    ("ft", 304.8), ("foot", 304.8),
    ("m", 1000.0), ("meter", 1000.0),
    ("micron", 0.001), ("um", 0.001),
])
def test_to_mm_factor(name, factor):
    import units
    if factor is None:  # deliberately wrong spelling -> clean ValueError
        with pytest.raises(ValueError):
            units.to_mm_factor(name)
        return
    assert units.to_mm_factor(name) == factor


def test_case_insensitive_and_unknown():
    import units
    assert units.to_mm_factor("CM") == units.to_mm_factor("cm")
    with pytest.raises(ValueError):
        units.to_mm_factor("furlong")
    with pytest.raises(ValueError):
        units.to_mm_factor("")


def test_from_mm_factor_roundtrip():
    import units
    for u in ("cm", "inch", "ft", "m"):
        assert units.from_mm_factor(u) == 1.0 / units.to_mm_factor(u)


def test_gui_unit_choices_cover_known_units():
    import ast
    import units
    # Read the literal GUI choices without requiring Tkinter in headless runs.
    with open(os.path.join(ROOT, "stl_to_step_gui.py"), encoding="utf-8") as fh:
        tree = ast.parse(fh.read())
    choices = None
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
                isinstance(target, ast.Name) and target.id == "UNIT_CHOICES"
                for target in node.targets):
            choices = ast.literal_eval(node.value)
    assert choices is not None, "UNIT_CHOICES not found in stl_to_step_gui.py"
    # every canonical display unit must be selectable in the GUI
    for u in units.KNOWN_UNITS:
        assert u in choices


def test_gui_batch_report_path_modes():
    # Log-behavior shapes for the batch csv report (Options menu):
    # per-run / daily / append, with an unknown mode falling back to
    # the per-run shape.
    import ast
    from pathlib import Path
    with open(os.path.join(ROOT, "stl_to_step_gui.py"), encoding="utf-8") as fh:
        tree = ast.parse(fh.read())
    func = None
    modes = None
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == "batch_report_path":
            func = node
        elif isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "LOG_MODES"
                for t in node.targets):
            modes = ast.literal_eval(node.value)
    assert func is not None, "batch_report_path not found in stl_to_step_gui.py"
    assert modes == ("per-run", "daily", "append")
    namespace = {"Path": Path}
    exec(compile(ast.Module(body=[func], type_ignores=[]),
                 "stl_to_step_gui.py", "exec"), namespace)
    batch_report_path = namespace["batch_report_path"]
    dest = Path("/tmp/out")
    stamp = "20261230_101112"
    assert batch_report_path(dest, stamp, "per-run") == \
        dest / "conversion_report_20261230_101112.csv"
    assert batch_report_path(dest, stamp, "daily") == \
        dest / "conversion_report_20261230.csv"
    assert batch_report_path(dest, stamp, "append") == \
        dest / "conversion_report.csv"
    assert batch_report_path(dest, stamp, "bogus") == \
        dest / f"conversion_report_{stamp}.csv"


# ---------------------------------------------------------------- CLI E2E

def test_default_is_mm(cube, tmp_path):
    p = run_main(cube, str(tmp_path / "o.step"))
    assert p.returncode == 0, p.stderr[-400:]
    assert abs(result_vol(p) - CUBE_MM3) < 1e-6


def test_empty_units_arg_means_default(cube, tmp_path):
    # GUI passes --units "" when the drop-down is blank: must not error
    p = run_main(cube, str(tmp_path / "o.step"), "--units", "")
    assert p.returncode == 0, p.stderr[-400:]
    assert abs(result_vol(p) - CUBE_MM3) < 1e-6


def test_units_cm_scales_input_x10(cube, tmp_path):
    p = run_main(cube, str(tmp_path / "o.step"), "--units", "cm")
    assert p.returncode == 0, p.stderr[-400:]
    # 10 "cm" cube -> 100 mm cube -> 1e6 mm^3
    assert abs(result_vol(p) - CUBE_MM3 * 1000.0) < 1e-3


def test_units_inch_scales_input_x25p4(cube, tmp_path):
    p = run_main(cube, str(tmp_path / "o.step"), "--units", "inch")
    assert p.returncode == 0, p.stderr[-400:]
    want = CUBE_MM3 * 25.4 ** 3
    assert abs(result_vol(p) - want) / want < 1e-6


def test_unknown_unit_is_usage(cube, tmp_path):
    p = run_main(cube, str(tmp_path / "o.step"), "--units", "furlong")
    assert p.returncode == 3
    assert "usage error" in p.stderr and "Traceback" not in p.stderr


def test_out_units_cm_writes_cm_numbers(cube, tmp_path):
    import cadquery as cq
    out = str(tmp_path / "o_cm.step")
    p = run_main(cube, out, "--out-units", "cm")
    assert p.returncode == 0, p.stderr[-400:]
    # verdict unaffected (fidelity gate runs on mm before the scale)
    solids = cq.importers.importStep(out).solids().vals()
    assert len(solids) == 1
    assert abs(solids[0].Volume() - 1.0) < 1e-6  # 1 cm cube = 1 cm^3
    bb = solids[0].BoundingBox()
    assert abs(bb.xlen - 1.0) < 1e-6  # file numbers are in cm


def test_out_units_inch_writes_inch_numbers(cube, tmp_path):
    import cadquery as cq
    out = str(tmp_path / "o_in.step")
    p = run_main(cube, out, "--out-units", "inch")
    assert p.returncode == 0, p.stderr[-400:]
    solids = cq.importers.importStep(out).solids().vals()
    want_edge = CUBE_EDGE / 25.4  # 10 mm = 0.3937 in
    assert abs(solids[0].Volume() - want_edge ** 3) / want_edge ** 3 < 1e-6


def test_out_units_unknown_is_usage(cube, tmp_path):
    p = run_main(cube, str(tmp_path / "o.step"), "--out-units", "furlong")
    assert p.returncode == 3
    assert "usage error" in p.stderr and "Traceback" not in p.stderr


@pytest.fixture(scope="module")
def squares_3mf():
    path = os.path.join(ROOT, "fixtures", "3mf",
                        "4_Squares_Medium_Difficulty.3mf")
    if not os.path.exists(path):
        pytest.skip("3MF fixture not present")
    return path


def test_units_flag_ignored_for_3mf(squares_3mf, tmp_path):
    """3MF carries its own declared unit: --units must NOT rescale it.
    Volumes identical with and without the flag; note printed (Dustin
    2026-12-28 unit-handling semantics)."""
    out_a = str(tmp_path / "a.step")
    out_b = str(tmp_path / "b.step")
    p_a = run_main(squares_3mf, out_a)
    p_b = run_main(squares_3mf, out_b, "--units", "cm")
    assert p_a.returncode == 0, p_a.stderr[-400:]
    assert p_b.returncode == 0, p_b.stderr[-400:]
    assert abs(result_vol(p_a) - result_vol(p_b)) < 1e-6
    assert "--units ignored for 3MF" in p_b.stdout
    assert "--units ignored" not in p_a.stdout


def test_units_flag_ignored_for_step(tmp_path):
    """STEP declares its length unit in the schema: --units noted, not
    applied (the run's verdict is whatever the shape merits)."""
    step = os.path.join(ROOT, "fixtures", "football_b10_a30.step")
    if not os.path.exists(step):
        pytest.skip("STEP fixture not present")
    p = run_main(step, str(tmp_path / "o.step"), "--units", "inch")
    assert "--units ignored for STEP" in p.stdout
    # legitimate pipeline verdict (0/2/4), never USAGE/traceback
    assert p.returncode in (0, 2, 4)


def test_units_roundtrip_cm_in_cancel(cube, tmp_path):
    """--units cm (input x10) + --out-units mm (x1) leaves mm geometry;
    --units cm + --out-units cm cancels: file numbers identical to the
    default run."""
    import cadquery as cq
    out = str(tmp_path / "o_cancel.step")
    p = run_main(cube, out, "--units", "cm", "--out-units", "cm")
    assert p.returncode == 0, p.stderr[-400:]
    assert abs(result_vol(p) - CUBE_MM3) < 1e-3
    solids = cq.importers.importStep(out).solids().vals()
    assert abs(solids[0].Volume() - CUBE_MM3) < 1e-3
