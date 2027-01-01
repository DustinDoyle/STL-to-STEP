"""GUI conversion-mode tests (feature/gui-3mf-to-stl).

Covers the Tk-free pieces of stl_to_step_gui.py that the new conversion-mode
radio drives:

1. CONVERSION_MODES / DEFAULT_CMD_TEMPLATE_3MF constants.
2. build_command("step") -- the main.py harness emission (regression
   against the pre-refactor _build_command behaviour: extra args first,
   then --units/--out-units/--skip-fillets/--skip-chamfers/--recovery,
   each skipped when the template already carries it or has a
   placeholder for it).
3. build_command("3mf") -- convert_3mf.py emission; the main.py-only
   flags are never appended (convert_3mf has no such options and its
   argparse would exit 2 on them).
4. collect_converted_outputs -- the stem glob + mtime window the 3mf
   worker uses to pick up the files convert_3mf.py wrote (glob.escape,
   stale-output exclusion, missing-directory tolerance).
5. HELP_TEXT documents the conversion modes.
6. Wiring: the mode radio handler exists, _save_settings persists
   "mode", _build_command delegates to the pure module-level
   build_command, and _run_worker branches on the mode.

Like tests/test_planar_polyhedra.py's GUI checks, stl_to_step_gui.py is
never imported (its top level needs Tk); the functions/constants are
extracted with ast and exec'd into a namespace.
"""
import ast
import glob
import os
import sys
import time
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

GUI_SOURCE_PATH = os.path.join(ROOT, "stl_to_step_gui.py")

# Module-level names the tests extract (functions + constants).
_WANTED_NAMES = (
    "DEFAULT_CMD_TEMPLATE",
    "DEFAULT_CMD_TEMPLATE_3MF",
    "CONVERSION_MODES",
    "FILLET_LEVEL_FLAGS",
    "CHAMFER_LEVEL_FLAGS",
    "HELP_TEXT",
    "build_command",
    "collect_converted_outputs",
)


def _gui_namespace():
    """Extract the Tk-free pieces of stl_to_step_gui.py (same pattern as
    tests/test_planar_polyhedra.py::test_gui_declined_message_distinguishes_empty_3mf)."""
    with open(GUI_SOURCE_PATH, encoding="utf-8") as fh:
        source = fh.read()
    tree = ast.parse(source)
    nodes = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in _WANTED_NAMES:
            nodes.append(node)
        elif isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id in _WANTED_NAMES
                for t in node.targets):
            nodes.append(node)
    namespace = {"glob": glob, "Path": Path}
    exec(compile(ast.Module(body=nodes, type_ignores=[]),
                 GUI_SOURCE_PATH, "exec"), namespace)
    missing = [n for n in _WANTED_NAMES if n not in namespace]
    assert not missing, f"missing from stl_to_step_gui.py: {missing}"
    return namespace


def _gui_class_methods():
    """The STLToSTEPGui method map plus the module source, for the
    source-level wiring checks (ast.get_source_segment)."""
    with open(GUI_SOURCE_PATH, encoding="utf-8") as fh:
        source = fh.read()
    tree = ast.parse(source)
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == "STLToSTEPGui":
            methods = {n.name: n for n in node.body
                       if isinstance(n, ast.FunctionDef)}
            return methods, source
    raise AssertionError("class STLToSTEPGui not found in stl_to_step_gui.py")


# --------------------------------------------------------------------------
# 1. constants
# --------------------------------------------------------------------------
def test_conversion_mode_constants():
    ns = _gui_namespace()
    assert ns["CONVERSION_MODES"] == ("step", "3mf")
    tmpl = ns["DEFAULT_CMD_TEMPLATE_3MF"]
    # matches convert_3mf.py's CLI: positional input, -o output directory
    assert "convert_3mf.py" in tmpl
    assert "{input}" in tmpl and "{output}" in tmpl
    assert "-o" in tmpl
    # the step-mode default is untouched by the feature branch
    assert ns["DEFAULT_CMD_TEMPLATE"] == 'python main.py "{input}" "{output}"'


# --------------------------------------------------------------------------
# 2. build_command -- step mode (main.py harness)
# --------------------------------------------------------------------------
def test_build_command_step_default_is_clean():
    ns = _gui_namespace()
    cmd = ns["build_command"]("", "/repo/cube.stl", "/out/cube.step")
    assert cmd == 'python main.py "/repo/cube.stl" "/out/cube.step"'


def test_build_command_step_appends_gui_controls():
    ns = _gui_namespace()
    cmd = ns["build_command"](
        "", "/repo/cube.stl", "/out/cube.step",
        units="cm", out_units="inch", tolerance="0.05", schema="AP214",
        recovery="simple", extra="--min-fam 20",
        fillet_simplify=True, fillet_level="Medium",
        chamfer_simplify=True, chamfer_level="High")
    assert cmd.startswith('python main.py "/repo/cube.stl" "/out/cube.step"')
    # emission order regression (pre-refactor _build_command order):
    # extra, --units, --out-units, --skip-fillets, --skip-chamfers,
    # --recovery -- level words map via FILLET/CHAMFER_LEVEL_FLAGS.
    assert cmd.endswith(
        "--min-fam 20 --units cm --out-units inch "
        "--skip-fillets med --skip-chamfers high --recovery simple")
    # tolerance/schema are placeholder-only controls: never flags
    assert "--tolerance" not in cmd and "--schema" not in cmd


def test_build_command_step_skips_flags_already_carried():
    ns = _gui_namespace()
    tmpl = ('python main.py "{input}" "{output}" --units {units} '
            "--skip-fillets low --recovery simple {extra}")
    cmd = ns["build_command"](tmpl, "/a.stl", "/a.step", units="cm",
                              recovery="simple", extra="--min-fam 5",
                              fillet_simplify=True, fillet_level="Low")
    # {units} placeholder filled once, no extra --units appended
    assert "--units cm" in cmd and cmd.count("--units") == 1
    # literal --skip-fillets low kept; the Medium-level emission skipped
    assert cmd.count("--skip-fillets") == 1
    # recovery already carried: not appended again
    assert cmd.count("--recovery") == 1
    # {extra} placeholder filled once, not re-appended
    assert "--min-fam 5" in cmd and cmd.count("--min-fam") == 1


def test_build_command_step_recovery_parametric_not_appended():
    ns = _gui_namespace()
    # "parametric" is main.py's default -> the standard command line
    # stays clean (same rule as the pre-refactor instance method).
    cmd = ns["build_command"]("", "/a.stl", "/a.step", recovery="parametric")
    assert "--recovery" not in cmd


# --------------------------------------------------------------------------
# 3. build_command -- 3mf mode (convert_3mf.py)
# --------------------------------------------------------------------------
def test_build_command_3mf_never_emits_main_py_flags():
    ns = _gui_namespace()
    cmd = ns["build_command"](
        "", "/repo/plate.3mf", "/repo/output_step", mode="3mf",
        units="cm", out_units="inch", tolerance="0.05", schema="AP214",
        recovery="simple", extra="--emit-manifest --plate 2",
        fillet_simplify=True, fillet_level="High",
        chamfer_simplify=True, chamfer_level="Medium")
    # exactly the default template + extra args; {output} is the
    # destination DIRECTORY (convert_3mf names its .stl files itself)
    assert cmd == ('python convert_3mf.py "/repo/plate.3mf" -o '
                   '"/repo/output_step" --emit-manifest --plate 2')
    # convert_3mf.py implements none of these; emitting one would make
    # the converter exit 2 (argparse)
    for flag in ("--units", "--out-units", "--skip-fillets",
                 "--skip-chamfers", "--recovery", "--tolerance", "--schema"):
        assert flag not in cmd


def test_build_command_3mf_custom_template_and_extra():
    ns = _gui_namespace()
    tmpl = 'python convert_3mf.py "{input}" -o "{output}" --merge-plate'
    cmd = ns["build_command"](tmpl, "/a.3mf", "/out", mode="3mf",
                              extra="--center")
    assert cmd == ('python convert_3mf.py "/a.3mf" -o "/out" '
                   "--merge-plate --center")


def test_build_command_custom_template_used_verbatim_in_step_mode():
    ns = _gui_namespace()
    cmd = ns["build_command"]("mytool --in {input} --out {output}",
                              "/a.stl", "/b.step")
    assert cmd == "mytool --in /a.stl --out /b.step"


def test_build_command_empty_template_uses_mode_default():
    ns = _gui_namespace()
    assert "main.py" in ns["build_command"]("", "/a.stl", "/b.step")
    assert "convert_3mf.py" in ns["build_command"]("", "/a.3mf", "/out",
                                                   mode="3mf")


# --------------------------------------------------------------------------
# 4. collect_converted_outputs
# --------------------------------------------------------------------------
def test_collect_converted_outputs_picks_fresh_stem_matches(tmp_path):
    ns = _gui_namespace()
    collect = ns["collect_converted_outputs"]
    stem = "4_Squares_Medium_Difficulty"
    (tmp_path / f"{stem}.stl").write_bytes(b"solid x")
    (tmp_path / f"{stem}__part01_Body.stl").write_bytes(b"solid y")
    (tmp_path / f"{stem}__part02_Plate.stl").write_bytes(b"solid z")
    # unrelated, non-stl and manifest files in the same folder stay out
    (tmp_path / "Other.stl").write_bytes(b"no")
    (tmp_path / f"{stem}.txt").write_bytes(b"no")
    (tmp_path / f"{stem}.manifest.json").write_text("{}")
    got = collect(tmp_path, stem, time.time() - 5)
    assert [p.name for p in got] == [
        f"{stem}.stl",
        f"{stem}__part01_Body.stl",
        f"{stem}__part02_Plate.stl",
    ]


def test_collect_converted_outputs_mtime_window_excludes_stale(tmp_path):
    ns = _gui_namespace()
    collect = ns["collect_converted_outputs"]
    # an earlier run of the same stem left outputs behind: same glob,
    # older mtimes -> outside this run's window
    stale = tmp_path / "old__part1.stl"
    stale.write_bytes(b"x")
    old = time.time() - 7200
    os.utime(stale, (old, old))
    fresh = tmp_path / "old.stl"
    fresh.write_bytes(b"x")
    got = collect(tmp_path, "old", time.time() - 1)
    assert [p.name for p in got] == ["old.stl"]


def test_collect_converted_outputs_glob_is_escaped(tmp_path):
    ns = _gui_namespace()
    collect = ns["collect_converted_outputs"]
    # "[ird]" must be treated literally, not as a character class
    (tmp_path / "we[ird].stl").write_bytes(b"x")
    (tmp_path / "weirdX.stl").write_bytes(b"x")
    got = collect(tmp_path, "we[ird]", time.time() - 5)
    assert [p.name for p in got] == ["we[ird].stl"]


def test_collect_converted_outputs_missing_dir_is_empty(tmp_path):
    ns = _gui_namespace()
    collect = ns["collect_converted_outputs"]
    assert collect(tmp_path / "nope", "x", time.time()) == []


# --------------------------------------------------------------------------
# 5. HELP_TEXT
# --------------------------------------------------------------------------
def test_help_text_documents_conversion_modes():
    ns = _gui_namespace()
    help_text = ns["HELP_TEXT"]
    assert "CONVERSION MODES" in help_text
    assert "convert_3mf.py" in help_text
    assert "gui_settings.json" in help_text


# --------------------------------------------------------------------------
# 6. wiring (source-level; the widgets themselves need a display)
# --------------------------------------------------------------------------
def test_mode_radio_handler_and_persistence():
    methods, source = _gui_class_methods()
    # the radio's command handler exists and is referenced
    assert "_apply_mode_ui" in methods
    assert "command=self._apply_mode_ui" in source
    # the mode is read at startup and persisted between sessions
    build_ui_src = ast.get_source_segment(source, methods["_build_ui"])
    assert 'self._load_settings().get("mode", "step")' in build_ui_src
    # startup applies the mode WITHOUT persisting (gui_smoke pins the
    # "real gui_settings.json untouched" invariant)
    assert "self._apply_mode_ui(persist=False)" in build_ui_src
    save_src = ast.get_source_segment(source, methods["_save_settings"])
    assert 'settings["mode"] = self.mode_var.get()' in save_src
    # the radio click persists: _apply_mode_ui defaults to persist=True
    apply_src = ast.get_source_segment(source, methods["_apply_mode_ui"])
    assert "def _apply_mode_ui(self, persist=True)" in apply_src
    assert "if persist:" in apply_src


def test_build_command_delegates_to_pure_function():
    methods, source = _gui_class_methods()
    build_src = ast.get_source_segment(source, methods["_build_command"])
    # the instance method is now a thin wrapper (decimate_gui pattern):
    # no main.py-only flag emission left in the class body
    assert "build_command(" in build_src
    assert "--skip-fillets" not in build_src
    assert "--recovery" not in build_src


def test_run_worker_branches_on_mode():
    methods, source = _gui_class_methods()
    worker_src = ast.get_source_segment(source, methods["_run_worker"])
    assert 'self.mode_var.get() == "3mf"' in worker_src
    # 3mf outputs are collected by stem glob + mtime window
    assert "collect_converted_outputs(" in worker_src
    # the "if file exists" collision policy is step-mode only
    assert "if not is_3mf and out_path.exists():" in worker_src