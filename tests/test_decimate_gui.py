"""Tests for decimate_gui.py's pure logic -- NO Tk required.

Following the repo's GUI-test convention (see
tests/test_planar_polyhedra.py::test_gui_declined_message_distinguishes_empty_3mf),
the module-level constants/parsers are AST-extracted from decimate_gui.py
and executed in a bare namespace, so these tests never import tkinter and
never need a display.

Covered:

  * command-template construction: placeholder substitution plus the
    conditional flag-append guards (--planar-tol omitted when equal to the
    CLI default, --strict only when checked),
  * the planar-tolerance validator (mirrors decimate.run_cli's usage
    checks),
  * the decimate stdout-ladder parsers (RESULT / stats / summary / raw
    lines) and their best-effort drift contract (None / "" on drift),
  * the plain-English exit-code help table, including the DECLINED (2)
    refinement (invariant violation vs STEP-export failure),
  * report-path / collision / pasted-path helpers,
  * HELP_TEXT quick-reference content (exit codes + Dustin's 2026-12-30
    decimation decisions),
  * an end-to-end cross-check: REAL decimate.run_cli stdout/stderr fed
    through the parsers (happy box, USAGE, DECLINED).
"""
import ast
import os
import re
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import decimate as D

trimesh = pytest.importorskip("trimesh")


# --------------------------------------------------------------------------
# AST extraction (no tkinter import; only the names the called functions
# need at def/call time are seeded into the namespace)
# --------------------------------------------------------------------------
def _load_gui_namespace():
    """Execute decimate_gui.py's module-level functions/constants without
    importing tkinter.  Class bodies (which reference tk/ttk in method
    bodies and annotations) are skipped; the pure-function surface is
    module-level.  Seed names: Path/os/re cover every annotation and body
    reference of the functions under test."""
    tree = ast.parse((ROOT / "decimate_gui.py").read_text(encoding="utf-8"))
    nodes = [n for n in tree.body
             if isinstance(n, (ast.FunctionDef, ast.Assign))]
    # __file__ covers the SETTINGS_PATH assignment; Path/os/re cover every
    # annotation and body reference of the functions under test.
    ns = {"Path": Path, "os": os, "re": re,
          "__file__": str(ROOT / "decimate_gui.py")}
    exec(compile(ast.Module(body=nodes, type_ignores=[]),
                 "decimate_gui.py", "exec"), ns)
    return ns


@pytest.fixture(scope="module")
def gui():
    return _load_gui_namespace()


# --------------------------------------------------------------------------
# synthetic mesh helpers (mirror tests/test_decimate_cli.py)
# --------------------------------------------------------------------------
def write_box_stl(path, extents=(20.0, 15.0, 10.0), subdiv=1):
    box = trimesh.creation.box(extents=extents)
    for _ in range(subdiv):
        box = box.subdivide()
    import stl_io
    stl_io.write_binary_stl(
        str(path),
        np.asarray(box.vertices, dtype=np.float64),
        np.asarray(box.faces, dtype=np.int64))
    return str(path)


def write_open_box_stl(path):
    """Box with its top face removed: decimates fine but cannot be sewn
    into a closed solid (the STEP-export DECLINED path)."""
    box = trimesh.creation.box(extents=(20.0, 15.0, 10.0))
    cz = box.triangles_center[:, 2]
    keep = np.nonzero(cz < cz.max() - 1e-9)[0]
    open_m = box.submesh([keep], append=True)
    import stl_io
    stl_io.write_binary_stl(
        str(path),
        np.asarray(open_m.vertices, dtype=np.float64),
        np.asarray(open_m.faces, dtype=np.int64))
    return str(path)


# --------------------------------------------------------------------------
# constants & HELP_TEXT
# --------------------------------------------------------------------------
def test_gui_defaults_match_cli(gui):
    # The template must invoke decimate.py with quoted input/output.
    assert gui["DEFAULT_CMD_TEMPLATE"] == \
        'python decimate.py "{input}" "{output}"'
    # The GUI's mirrored planar-tolerance default must track the CLI.
    assert gui["DEFAULT_PLANAR_TOL"] == D.DEFAULT_TOL == 1e-6
    assert gui["COLLISION_POLICIES"] == ("Ask", "Auto-increment",
                                         "Overwrite", "Skip")
    assert gui["LOG_MODES"] == ("per-run", "daily", "append")
    assert gui["LOG_MAX_BYTES"] == 5 * 1024 * 1024
    # Settings file is GUI-local and git-ignored (distinct from the
    # STL-to-STEP harness's gui_settings.json).
    assert gui["SETTINGS_PATH"].name == "decimate_gui_settings.json"
    assert gui["SETTINGS_PATH"].parent == ROOT


def test_gui_help_text_content(gui):
    help_text = gui["HELP_TEXT"]
    # every exit code is explained in plain English
    for token in ("0  OK", "1  ERROR", "2  DECLINED", "3  USAGE",
                  "4  FIDELITY"):
        assert token in help_text
    # Dustin's 2026-12-30 decisions are pinned in the quick reference
    assert "1e-6" in help_text and "--strict" in help_text
    assert ".step" in help_text and ".stp" in help_text


# --------------------------------------------------------------------------
# build_command
# --------------------------------------------------------------------------
def test_build_command_default_is_clean(gui):
    cmd = gui["build_command"](gui["DEFAULT_CMD_TEMPLATE"],
                               Path("a.stl"), Path("a.step"))
    assert cmd == 'python decimate.py "a.stl" "a.step"'
    # no redundant flags on the standard command line
    assert "--planar-tol" not in cmd and "--strict" not in cmd


def test_build_command_planar_tol_guard(gui):
    tmpl = gui["DEFAULT_CMD_TEMPLATE"]
    # equal to the CLI default -> not appended (clean standard line)
    assert "--planar-tol" not in gui["build_command"](
        tmpl, "a.stl", "a.step", planar_tol="1e-6")
    # differing value -> appended
    assert gui["build_command"](tmpl, "a.stl", "a.step",
                                planar_tol="1e-5").endswith("--planar-tol 1e-5")
    # empty field -> nothing appended
    assert "--planar-tol" not in gui["build_command"](
        tmpl, "a.stl", "a.step", planar_tol="")
    # unparseable value passes through (the CLI reports USAGE)
    assert gui["build_command"](tmpl, "a.stl", "a.step",
                                planar_tol="abc").endswith("--planar-tol abc")


def test_build_command_strict_guard(gui):
    tmpl = gui["DEFAULT_CMD_TEMPLATE"]
    assert not gui["build_command"](tmpl, "a.stl", "a.step").endswith("--strict")
    assert gui["build_command"](tmpl, "a.stl", "a.step",
                                strict=True).endswith("--strict")


def test_build_command_placeholders_and_extra(gui):
    # a template that already spells out the flags: values fill the
    # placeholders, the append guards must not duplicate them
    tmpl = ('python decimate.py {input} {output} '
            '--planar-tol {planar_tol} {strict} {extra}')
    cmd = gui["build_command"](tmpl, "a.stl", "a.step", "1e-5", True, "--x")
    assert cmd.count("--planar-tol") == 1
    assert cmd.count("--strict") == 1
    assert cmd.endswith("--x")
    # extra appended when the template has no {extra}
    cmd = gui["build_command"](gui["DEFAULT_CMD_TEMPLATE"], "a.stl", "a.step",
                               extra="--strict")
    assert cmd.endswith(" --strict")
    # empty/blank template falls back to the default
    assert gui["build_command"]("", "a.stl", "a.step") == \
        gui["build_command"](gui["DEFAULT_CMD_TEMPLATE"], "a.stl", "a.step")


# --------------------------------------------------------------------------
# validate_planar_tol (mirrors decimate.run_cli's usage checks)
# --------------------------------------------------------------------------
def test_validate_planar_tol(gui):
    assert gui["validate_planar_tol"]("") == (True, None)
    assert gui["validate_planar_tol"]("  ") == (True, None)
    assert gui["validate_planar_tol"]("1e-6") == (True, 1e-6)
    assert gui["validate_planar_tol"]("0") == (True, 0.0)
    ok, msg = gui["validate_planar_tol"]("abc")
    assert not ok and "number" in msg
    ok, msg = gui["validate_planar_tol"]("-1")
    assert not ok and ">= 0" in msg
    ok, msg = gui["validate_planar_tol"]("nan")
    assert not ok and "finite" in msg
    ok, msg = gui["validate_planar_tol"]("inf")
    assert not ok and "finite" in msg


# --------------------------------------------------------------------------
# stdout-ladder parsers (best-effort: drift -> None / "")
# --------------------------------------------------------------------------
SAMPLE_OUT = (
    "loaded /x/a.stl: V=120 F=200\n"
    "decimated: F 200 -> 84 (merged 6/12 patches, collapsed 110 slivers, "
    "6 patches kept)\n"
    "  watertight in/out: True/True  volume in/out: 1234.5 / 1234.4999  "
    "rel_volume_delta: 1.0e-08\n"
    "STEP exported: faces=14 (patch=8 tri=6) solids=1 volume=1234.5\n"
    "verified: valid=True solids=1 rel_volume_delta=1.0e-08\n"
    "RESULT: OK exit=0 in=/x/a.stl out=/x/a.step tris_in=200 tris_out=84 "
    "faces=14 volume=1234.5\n"
)


def test_parse_result_line(gui):
    r = gui["parse_result_line"](SAMPLE_OUT)
    assert r["input"] == "/x/a.stl" and r["output"] == "/x/a.step"
    assert r["tris_in"] == 200 and r["tris_out"] == 84
    assert r["faces"] == 14 and r["volume"] == "1234.5"
    assert gui["parse_result_line"]("") is None
    assert gui["parse_result_line"](None) is None
    assert gui["parse_result_line"]("garbage, not a RESULT line") is None


def test_decimate_stats_full_ladder(gui):
    st = gui["decimate_stats"](SAMPLE_OUT)
    assert st["verts_in"] == 120 and st["mesh_faces_in"] == 200
    assert st["tris_in"] == 200 and st["tris_out"] == 84
    assert st["patches_merged"] == 6 and st["patches_mergeable"] == 12
    assert st["slivers_collapsed"] == 110 and st["patches_kept"] == 6
    assert st["watertight_in"] is True and st["watertight_out"] is True
    assert st["volume_in"] == 1234.5 and st["volume_out"] == 1234.4999
    assert st["rel_volume_delta"] == pytest.approx(1e-8)
    assert st["faces"] == 14 and st["patch_faces"] == 8 and st["tri_faces"] == 6
    assert st["solids"] == 1 and st["step_volume"] == 1234.5
    assert st["verified"] is True and st["verified_solids"] == 1
    # RESULT is authoritative for tris/faces
    assert st["result"]["tris_out"] == 84


def test_decimate_stats_partial_and_drift(gui):
    # partial ladder: only the loaded line
    st = gui["decimate_stats"]("loaded /x/a.stl: V=8 F=12\n")
    assert st["verts_in"] == 8 and st["mesh_faces_in"] == 12
    assert "tris_out" not in st
    # nothing parseable
    assert gui["decimate_stats"]("") is None
    assert gui["decimate_stats"](None) is None
    assert gui["decimate_stats"]("totally different format") is None


def test_decimate_summary_ok(gui):
    s = gui["decimate_summary"](SAMPLE_OUT)
    assert "tris 200 -> 84" in s
    assert "(58.0% fewer)" in s
    assert "14 faces" in s
    assert "1 solid" in s
    assert "volume 1234.5 mm3" in s
    assert gui["decimate_summary"]("") is None
    assert gui["decimate_summary"](None, "") is None


def test_decimate_summary_failures(gui):
    s = gui["decimate_summary"]("partial ladder",
                                "FIDELITY_FAILED: STEP round-trip "
                                "verification failed: volume mismatch")
    assert s and s.startswith("round-trip verification failed")
    s = gui["decimate_summary"]("",
                                "DECLINED: decimation invariant violated: "
                                "open mesh")
    assert s and s.startswith("declined —")
    assert "open mesh" in s
    # unparseable -> None (caller keeps its generic exit-code message)
    assert gui["decimate_summary"]("some error happened") is None


def test_decimate_lines(gui):
    text = gui["decimate_lines"](SAMPLE_OUT,
                                 "DECLINED: something\nusage error: bad")
    assert text.startswith("loaded /x/a.stl")
    assert "RESULT: OK" in text
    assert "DECLINED: something" in text and "usage error: bad" in text
    assert " | " in text
    # cap honoured
    capped = gui["decimate_lines"](SAMPLE_OUT, cap=50)
    assert len(capped) <= 50
    # nothing matching -> ""
    assert gui["decimate_lines"]("unrelated output") == ""
    assert gui["decimate_lines"]("", "") == ""


# --------------------------------------------------------------------------
# exit-code help (decimate-specific semantics)
# --------------------------------------------------------------------------
def test_explain_exit_code(gui):
    assert gui["explain_exit_code"](0) is None
    assert gui["explain_exit_code"](None) is None
    assert "generic error" in gui["explain_exit_code"](1)
    assert "usage" in gui["explain_exit_code"](3).lower()
    assert "round-trip" in gui["explain_exit_code"](4)
    assert "not be trusted" in gui["explain_exit_code"](4)
    # unparseable/unknown positive code -> generic with the number
    msg = gui["explain_exit_code"](7)
    assert "7" in msg
    # negative code (spawn failure / signal)
    assert "could not be started" in gui["explain_exit_code"](-1)


def test_explain_exit_code_declined_refinement(gui):
    base = gui["explain_exit_code"](2)
    assert "DECLINED" in base
    inv = gui["explain_exit_code"](
        2, stderr="DECLINED: decimation invariant violated: watertight lost")
    assert "invariant" in inv
    sew = gui["explain_exit_code"](
        2, stderr="DECLINED: STEP export failed: could not sew")
    assert "sewn" in sew or "sew" in sew
    # generic DECLINED still explains the solid-sewing case
    assert "closed" in gui["explain_exit_code"](2, stderr="DECLINED: ???")


# --------------------------------------------------------------------------
# misc helpers
# --------------------------------------------------------------------------
def test_clip_middle(gui):
    assert gui["_clip_middle"]("short") == "short"
    clipped = gui["_clip_middle"]("x" * 300, limit=140)
    assert len(clipped) == 140
    assert clipped.startswith("x") and clipped.endswith("x")
    assert "…" in clipped


def test_fmt_min_sec(gui):
    f = gui["_fmt_min_sec"]
    assert f(65.234) == "1:05.23"
    assert f(5.2) == "0:05.20"
    assert f(0.0) == "0:00.00"
    assert f(3661.5) == "61:01.50"
    # rounds to hundredths FIRST: 59.999 rolls over, never 0:60.00
    assert f(59.999) == "1:00.00"
    # negative durations clamp to zero
    assert f(-3.0) == "0:00.00"


def test_win_to_posix_path(gui):
    w = gui["win_to_posix_path"]
    assert w(r"C:\dir\file.stl") == "/mnt/c/dir/file.stl"
    assert w("C:/dir/file.stl") == "/mnt/c/dir/file.stl"
    assert w("D:\\x\\y.3mf") == "/mnt/d/x/y.3mf"
    # POSIX and UNC pass through unchanged
    assert w("/home/x.stl") == "/home/x.stl"
    assert w(r"\\server\share\x.stl") == r"\\server\share\x.stl"


def test_parse_pasted_paths(gui):
    p = gui["parse_pasted_paths"]
    assert p("") == []
    assert p(None) == []
    # Explorer "Copy as path" (quoted), address-bar (semicolon), plain
    paths = p('"C:\\Users\\d\\a.stl"\n/tmp/b.step; C:\\c\\d.STEP\n')
    names = [q.name for q in paths]
    assert names == ["a.stl", "b.step", "d.STEP"]
    # windows path translated
    assert paths[0] == Path("/mnt/c/Users/d/a.stl")
    # duplicates dropped
    assert len(p("/tmp/b.step\n/tmp/b.step\n")) == 1


def test_unique_output_path(gui, tmp_path):
    u = gui["unique_output_path"]
    assert u(tmp_path, "x").name == "x.step"
    (tmp_path / "x.step").write_text("")
    assert u(tmp_path, "x").name == "x_001.step"
    (tmp_path / "x_001.step").write_text("")
    assert u(tmp_path, "x").name == "x_002.step"
    assert u(tmp_path, "y", ".stp").name == "y.stp"


def test_batch_report_path(gui, tmp_path):
    b = gui["batch_report_path"]
    stamp = "20261231_120000"
    assert b(tmp_path, stamp, "per-run").name == \
        f"decimate_report_{stamp}.csv"
    assert b(tmp_path, stamp, "daily").name == "decimate_report_20261231.csv"
    assert b(tmp_path, stamp, "append").name == "decimate_report.csv"
    # unknown mode falls back to per-run
    assert b(tmp_path, stamp, "weird").name == \
        f"decimate_report_{stamp}.csv"


# --------------------------------------------------------------------------
# end-to-end cross-check: REAL decimate CLI output through the parsers
# (the format the GUI must never drift from)
# --------------------------------------------------------------------------
def test_parsers_match_real_cli_output(tmp_path, capsys):
    stl = write_box_stl(tmp_path / "box.stl")
    out = tmp_path / "box.step"
    rc = D.run_cli([stl, str(out)])
    captured = capsys.readouterr()
    assert rc == D.EXIT_OK
    assert out.exists()

    g = _load_gui_namespace()
    st = g["decimate_stats"](captured.out)
    assert st is not None
    # RESULT line parsed and authoritative
    r = st["result"]
    assert r["tris_in"] == st["tris_in"] and r["tris_out"] == st["tris_out"]
    assert r["faces"] == st["faces"]
    # the box actually decimated and exported as one solid
    assert st["tris_out"] < st["tris_in"]
    assert st["solids"] == 1 and st["verified"] is True
    assert st["watertight_out"] is True
    assert st["step_volume"] == pytest.approx(3000.0, rel=1e-9)
    # summary + raw lines
    s = g["decimate_summary"](captured.out)
    assert "tris" in s and "faces" in s
    lines = g["decimate_lines"](captured.out)
    assert "RESULT: OK exit=0" in lines


def test_parsers_match_real_cli_usage_error(tmp_path, capsys):
    stl = write_box_stl(tmp_path / "box.stl")
    rc = D.run_cli([stl, str(tmp_path / "box.obj")])  # bad output ext
    captured = capsys.readouterr()
    assert rc == D.EXIT_USAGE == 3
    g = _load_gui_namespace()
    lines = g["decimate_lines"](captured.out, captured.err)
    assert "usage error:" in lines
    assert "output must end in" in lines
    # the note column explains it
    msg = g["explain_exit_code"](3, stdout=captured.out,
                                 stderr=captured.err)
    assert "Exit 3" in msg and ".step" in msg


def test_parsers_match_real_cli_declined(tmp_path, capsys):
    stl = write_open_box_stl(tmp_path / "open.stl")
    rc = D.run_cli([stl, str(tmp_path / "open.step")])
    captured = capsys.readouterr()
    assert rc == D.EXIT_DECLINED == 2
    assert not (tmp_path / "open.step").exists()
    g = _load_gui_namespace()
    # the stderr diagnostic is kept in the raw-lines cell ...
    lines = g["decimate_lines"](captured.out, captured.err)
    assert "DECLINED:" in lines
    # ... refined into the STEP-export (open / non-manifold) wording
    msg = g["explain_exit_code"](2, stdout=captured.out,
                                 stderr=captured.err)
    assert "sewn" in msg or "closed" in msg
    # and the summary carries the declined reason
    s = g["decimate_summary"](captured.out, captured.err)
    assert s and s.startswith("declined —")