"""On-screen smoke test for decimate_gui (planar-decimation batch harness).

Builds the real window on DISPLAY=:0 and exercises, without ever running
the real pipeline:

  * the control surface (command template, working dir, destination,
    planar-tolerance field, Strict checkbox, collision policy, extra
    args, queue buttons, results table columns, Options/Help menubar),
  * the HELP_TEXT quick reference (exit codes + Dustin's 2026-12-30
    decimation decisions),
  * _build_command flag-append guards (--planar-tol only when it differs
    from the CLI default, --strict only when checked),
  * queue intake (_enqueue_paths / _remove_selected / _clear_files),
  * the invalid-tolerance gate in _start_batch (no worker thread),
  * the REAL _run_worker driven by fake Popen classes: OK / DECLINED /
    FIDELITY / USAGE / ERROR statuses + note composition + the csv-only
    decimate_report with decimate_summary/decimate_lines columns,
  * collision policies (Auto-increment / Skip) and the Options report
    toggle,
  * folder memory + settings persistence (own decimate_gui_settings.json)
    and restore-on-init, including corrupt-value fallbacks.

Then destroys without saving settings and asserts Dustin's real
decimate_gui_settings.json (once it exists) is untouched.  Exit 0 = all
checks pass, 1 = any failure.
"""
import csv
import json
import os
import shutil
import sys
import tempfile
import tkinter as tk
from pathlib import Path

REPO = Path("/home/dustin/cadrev-planar-decimation")
sys.path.insert(0, str(REPO))

os.environ.setdefault("DISPLAY", ":0")

from tkinter import ttk  # noqa: E402
import decimate_gui as gui  # noqa: E402

failures = []

# Dustin's real settings file must never be touched by this script
# (it destroys without saving; persistence checks use a patched
# SETTINGS_PATH).  Snapshot for a final no-write assertion.
REAL_SETTINGS_BYTES = (gui.SETTINGS_PATH.read_bytes()
                       if gui.SETTINGS_PATH.exists() else None)


def check(name, cond, detail=""):
    status = "PASS" if cond else "FAIL"
    print(f"[{status}] {name}" + (f"  ({detail})" if detail and not cond else ""))
    if not cond:
        failures.append(name)


# Format-faithful decimate.py stdout ladders (the exact shapes the real
# CLI prints -- cross-checked against live run_cli output by
# tests/test_decimate_gui.py; the smoke drives fake Popen, so these are
# synthetic stand-ins in the same format).
OK_LADDER = (
    "loaded {w}/fake_part.stl: V=48 F=48\n"
    "decimated: F 48 -> 12 (merged 6/6 patches, collapsed 36 slivers, "
    "6 patches kept)\n"
    "  watertight in/out: True/True  volume in/out: 3000 / 3000  "
    "rel_volume_delta: 0.000e+00\n"
    "STEP exported: faces=6 (patch=6 tri=0) solids=1 volume=3000\n"
    "verified: valid=True solids=1 rel_volume_delta=0.000e+00\n"
    "RESULT: OK exit=0 in={w}/fake_part.stl out={w}/dest/fake_part.step "
    "tris_in=48 tris_out=12 faces=6 volume=3000\n"
)
DECLINED_STDERR = (
    "DECLINED: decimation invariant violated: watertight lost after "
    "sliver collapse\n"
)
FIDELITY_STDERR = (
    "FIDELITY_FAILED: STEP round-trip verification failed: volume "
    "mismatch 3000 vs 2999.5\n"
)

work_dir = Path(tempfile.mkdtemp(prefix="decimate_gui_smoke_"))

root = tk.Tk()
try:
    app = gui.DecimateGui(root)
    root.update_idletasks()
    root.update()

    # --- window & control surface ---
    check("window title", root.title() ==
          "Planar-Decimation Batch Harness (decimate.py)", root.title())
    for attr in ("cmd_entry", "cwd_entry", "dest_entry", "planar_tol_entry",
                 "strict_check", "collision_box", "extra_entry",
                 "run_btn", "cancel_btn", "tree", "progress"):
        check(f"control exists: {attr}", hasattr(app, attr)
              and getattr(app, attr).winfo_exists())
    check("command template default",
          app.cmd_var.get() == gui.DEFAULT_CMD_TEMPLATE, app.cmd_var.get())
    check("planar-tol field empty by default (clean standard line)",
          app.planar_tol_var.get() == "")
    check("strict unchecked by default", app.strict_var.get() is False)
    check("collision choices match COLLISION_POLICIES",
          tuple(app.collision_box.cget("values"))
          == tuple(gui.COLLISION_POLICIES))
    check("table columns",
          tuple(app.tree["columns"]) ==
          ("file", "status", "time_s", "in_kb", "out_kb", "exit", "note"))

    # --- menubar: Options cascade + Help entry (harness layout) ---
    menubar_name = root.cget("menu")
    check("menubar exists", bool(menubar_name) and menubar_name != "''")
    if menubar_name:
        n_entries = int(root.tk.call(menubar_name, "index", "end")) + 1
        labels = []
        for i in range(n_entries):
            try:
                labels.append(root.tk.call(menubar_name, "entrycget",
                                           str(i), "-label"))
            except tk.TclError:
                pass  # tearoff entry has no -label
        check("menubar order is [Options, Help]", labels == ["Options", "Help"],
              f"labels={labels}")
        opt_menu = root.tk.call(menubar_name, "entrycget", "1", "-menu")
        opt_labels = []
        try:
            k = int(root.tk.call(opt_menu, "index", "end")) + 1
        except (tk.TclError, ValueError):
            k = 0
        for i in range(k):
            try:
                opt_labels.append(root.tk.call(opt_menu, "entrycget",
                                               str(i), "-label"))
            except tk.TclError:
                pass
        check("Options has the log-files toggle",
              any("log files" in lab for lab in opt_labels),
              f"opt_labels={opt_labels}")
        check("Options has the three log behaviors",
              sum(1 for lab in opt_labels if lab.startswith(("Per ", "Continuous"))) == 3,
              f"opt_labels={opt_labels}")

    # --- HELP_TEXT quick reference ---
    for token in ("0  OK", "1  ERROR", "2  DECLINED", "3  USAGE",
                  "4  FIDELITY", "1e-6", "--strict", ".step", ".stp",
                  "decimate_report", "decimate_gui_settings.json"):
        check(f"HELP_TEXT mentions {token!r}", token in gui.HELP_TEXT)

    # --- _build_command flag-append guards (instance path) ---
    dummy_in, dummy_out = Path("/tmp/opencode/in.stl"), Path("/tmp/opencode/out.step")
    app.cmd_var.set(gui.DEFAULT_CMD_TEMPLATE)
    app.planar_tol_var.set("")
    app.strict_var.set(False)
    app.extra_var.set("")
    cmd = app._build_command(dummy_in, dummy_out)
    check("clean standard command carries no decimate flags",
          cmd == 'python decimate.py "/tmp/opencode/in.stl" '
                 '"/tmp/opencode/out.step"', cmd)

    app.planar_tol_var.set("1e-6")  # == CLI default -> not appended
    check("default-equal tolerance not appended",
          "--planar-tol" not in app._build_command(dummy_in, dummy_out))
    app.planar_tol_var.set("1e-5")
    check("non-default tolerance appended",
          app._build_command(dummy_in, dummy_out).endswith("--planar-tol 1e-5"))
    app.planar_tol_var.set("")
    app.strict_var.set(True)
    check("strict appended when checked",
          app._build_command(dummy_in, dummy_out).endswith("--strict"))
    app.strict_var.set(False)
    app.cmd_var.set("python decimate.py {input} {output} "
                    "--planar-tol {planar_tol} {strict} {extra}")
    app.planar_tol_var.set("1e-5")
    app.strict_var.set(True)
    cmd = app._build_command(dummy_in, dummy_out)
    check("placeholder template does not double-append",
          cmd.count("--planar-tol") == 1 and cmd.count("--strict") == 1, cmd)
    app.cmd_var.set(gui.DEFAULT_CMD_TEMPLATE)
    app.planar_tol_var.set("")
    app.strict_var.set(False)

    # --- queue intake ---
    fake_stl = work_dir / "fake_part.stl"
    fake_stl.write_bytes(b"solid smoke\nendsolid smoke\n")
    added = app._enqueue_paths([str(fake_stl)])
    check("enqueue adds one row", added == 1 and len(app.files) == 1)
    check("enqueue ignores duplicates",
          app._enqueue_paths([str(fake_stl)]) == 0 and len(app.files) == 1)
    app._remove_selected()  # single-item convenience removal
    check("remove selected (single-item convenience)",
          len(app.files) == 0 and not app.tree.get_children())
    app._enqueue_paths([str(fake_stl)])

    # --- invalid planar tolerance blocks the batch before any thread ---
    dest_dir = work_dir / "dest"
    dest_dir.mkdir()
    app.dest_var.set(str(dest_dir))
    app.planar_tol_var.set("abc")
    warnings = []
    orig_showwarning = gui.messagebox.showwarning
    try:
        gui.messagebox.showwarning = lambda title, msg, **kw: warnings.append(msg)
        app._start_batch()
        check("invalid tolerance warns and starts no worker",
              bool(warnings) and app.worker_thread is None,
              f"warnings={warnings} thread={app.worker_thread}")
    finally:
        gui.messagebox.showwarning = orig_showwarning
    app.planar_tol_var.set("")

    # --- REAL _run_worker via fake Popen (no pipeline, no display modal:
    # finish() is deferred via root.after(0, ...) and never pumped) ---
    notes = []
    saved_files = app.files
    saved_cmd, saved_tol, saved_strict, saved_extra = (
        app.cmd_var.get(), app.planar_tol_var.get(),
        app.strict_var.get(), app.extra_var.get())
    saved_collision, saved_wr, saved_log = (
        app.collision_var.get(), app.write_reports_var.get(),
        app.log_mode_var.get())
    orig_update_row = app._update_row
    orig_popen = gui.subprocess.Popen
    app._update_row = lambda iid, status, t, ok, ex, note: notes.append(
        (iid, status, ex, note))
    app.write_reports_var.set(True)

    def _ladder(w):
        return OK_LADDER.format(w=w)

    class _FakePopenOK:
        returncode = 0

        def __init__(self, args, **kwargs):
            pass

        def communicate(self):
            return _ladder(work_dir), ""

    class _FakePopenDeclined:
        returncode = 2

        def __init__(self, args, **kwargs):
            pass

        def communicate(self):
            return "loaded {w}/fake_part.stl: V=8 F=12\n".format(w=work_dir), \
                DECLINED_STDERR

    class _FakePopenFidelity:
        returncode = 4

        def __init__(self, args, **kwargs):
            pass

        def communicate(self):
            return _ladder(work_dir).replace(
                "RESULT: OK exit=0", "RESULT: FIDELITY exit=4"), ""

    class _FakePopenUsage:
        returncode = 3

        def __init__(self, args, **kwargs):
            pass

        def communicate(self):
            return "", "usage error: output must end in one of " \
                       "('.step', '.stp'), got: 'x.obj'\n"

    class _FakePopenError:
        returncode = 1

        def __init__(self, args, **kwargs):
            pass

        def communicate(self):
            return "", "ERROR: decimation failed: boom\n"

    class _FakePopenGarbage:
        returncode = 4

        def __init__(self, args, **kwargs):
            pass

        def communicate(self):
            return "total garbage\n", ""

    try:
        # OK row: status, note = QA digest, csv with decimate columns
        gui.subprocess.Popen = _FakePopenOK
        app._run_worker(dest_dir)
        check("worker: OK status + exit 0",
            bool(notes) and notes[-1][1] == "OK" and notes[-1][2] == "0",
            repr(notes[-1][:3]) if notes else "no rows")
        check("worker: OK note is the QA digest (tris/faces/solid)",
            bool(notes) and notes[-1][3].startswith("tris 48 -> 12")
            and "6 faces" in notes[-1][3] and "1 solid" in notes[-1][3],
            repr(notes[-1][3]) if notes else "-")
        csvs = sorted(dest_dir.glob("decimate_report_*.csv"))
        check("report: exactly one decimate_report csv", len(csvs) == 1,
              str([c.name for c in csvs]))
        if csvs:
            with csvs[0].open(newline="", encoding="utf-8") as f:
                rows = list(csv.DictReader(f))
            check("report: decimate columns present",
                  bool(rows) and "decimate_summary" in rows[0]
                  and "decimate_lines" in rows[0],
                  str(list(rows[0].keys())) if rows else "no rows")
            check("report: raw ladder lines captured in csv",
                  bool(rows) and "RESULT: OK exit=0" in rows[0]["decimate_lines"],
                  repr(rows[0]["decimate_lines"][:60]) if rows else "-")
            check("report: full (unclipped) summary kept in csv",
                  bool(rows) and rows[0]["decimate_summary"].startswith("tris 48 -> 12"))

        # DECLINED (exit 2): invariant refinement in the note
        notes.clear()
        dest2 = work_dir / "dest2"
        dest2.mkdir()
        gui.subprocess.Popen = _FakePopenDeclined
        app._run_worker(dest2)
        check("worker: DECLINED status + exit 2",
            bool(notes) and notes[-1][1] == "DECLINED" and notes[-1][2] == "2",
            repr(notes[-1][:3]) if notes else "-")
        check("worker: DECLINED note refined to invariant wording",
            bool(notes) and "invariant" in notes[-1][3],
            repr(notes[-1][3]) if notes else "-")
        check("worker: DECLINED note clipped to <=140 chars",
            bool(notes) and len(notes[-1][3]) <= 140,
            str(len(notes[-1][3])) if notes else "-")

        # FIDELITY (exit 4): round-trip wording
        notes.clear()
        dest4 = work_dir / "dest4"
        dest4.mkdir()
        gui.subprocess.Popen = _FakePopenFidelity
        app._run_worker(dest4)
        check("worker: FIDELITY status + exit 4",
            bool(notes) and notes[-1][1] == "FIDELITY" and notes[-1][2] == "4",
            repr(notes[-1][:3]) if notes else "-")
        check("worker: FIDELITY note mentions round-trip",
            bool(notes) and "round-trip" in notes[-1][3],
            repr(notes[-1][3]) if notes else "-")

        # USAGE (exit 3) + ERROR (exit 1)
        notes.clear()
        dest3 = work_dir / "dest3"
        dest3.mkdir()
        gui.subprocess.Popen = _FakePopenUsage
        app._run_worker(dest3)
        check("worker: USAGE status + exit 3",
            bool(notes) and notes[-1][1] == "USAGE" and notes[-1][2] == "3",
            repr(notes[-1][:3]) if notes else "-")
        notes.clear()
        dest5 = work_dir / "dest5"
        dest5.mkdir()
        gui.subprocess.Popen = _FakePopenError
        app._run_worker(dest5)
        check("worker: ERROR status + exit 1",
            bool(notes) and notes[-1][1] == "ERROR" and notes[-1][2] == "1",
            repr(notes[-1][:3]) if notes else "-")

        # unparseable exit 4 -> generic help-table note, empty csv cells
        notes.clear()
        dest6 = work_dir / "dest6"
        dest6.mkdir()
        gui.subprocess.Popen = _FakePopenGarbage
        app._run_worker(dest6)
        check("worker: unparseable exit 4 falls back to help-table note",
            bool(notes) and notes[-1][3].startswith(
                "Exit 4: round-trip verification failed"),
            repr(notes[-1][3]) if notes else "-")
        csvs6 = sorted(dest6.glob("decimate_report_*.csv"))
        if csvs6:
            with csvs6[0].open(newline="", encoding="utf-8") as f:
                rows6 = list(csv.DictReader(f))
            check("report: empty summary/lines cells when nothing parses",
                  bool(rows6) and rows6[0]["decimate_summary"] == ""
                  and rows6[0]["decimate_lines"] == "")

        # collision policies: Auto-increment + Skip
        notes.clear()
        dest7 = work_dir / "dest7"
        dest7.mkdir()
        (dest7 / "fake_part.step").write_bytes(b"existing\n")
        app.collision_var.set("Auto-increment")
        gui.subprocess.Popen = _FakePopenOK
        app._run_worker(dest7)
        csvs7 = sorted(dest7.glob("decimate_report_*.csv"))
        check("collision: Auto-increment renames the output",
              bool(csvs7) and csvs7[0].name.startswith("decimate_report_"),
              str([c.name for c in csvs7]))
        if csvs7:
            with csvs7[0].open(newline="", encoding="utf-8") as f:
                rows7 = list(csv.DictReader(f))
            check("collision: csv output_file is fake_part_001.step",
                  bool(rows7) and rows7[0]["output_file"].endswith(
                      "fake_part_001.step"),
                  rows7[0]["output_file"] if rows7 else "-")
            check("collision: existing file untouched",
                  (dest7 / "fake_part.step").read_text() == "existing\n")

        notes.clear()
        app.collision_var.set("Skip")
        dest8 = work_dir / "dest8"
        dest8.mkdir()
        (dest8 / "fake_part.step").write_bytes(b"existing\n")
        called = []

        class _FakePopenNever:
            returncode = 0

            def __init__(self, args, **kwargs):
                called.append(args)

            def communicate(self):
                return "", ""

        gui.subprocess.Popen = _FakePopenNever
        app._run_worker(dest8)
        check("collision: Skip does not spawn the pipeline",
              not called and bool(notes) and notes[-1][1] == "Skipped",
              f"called={len(called)} status={notes[-1][1] if notes else '-'}")

        # Options toggle off -> no report files
        app.write_reports_var.set(False)
        dest9 = work_dir / "dest9"
        dest9.mkdir()
        check("report: Options toggle off -> no files",
              app._write_reports(dest9, "20261231_000000", []) == [])
        app.write_reports_var.set(True)

        # _write_reports: unknown record keys cannot crash completion
        dest10 = work_dir / "dest10"
        dest10.mkdir()
        paths = app._write_reports(dest10, "20261231_010101", [{
            "input_file": "/a/b.stl", "output_file": "/a/b.step",
            "status": "SKIPPED", "duration_s": 0.0, "input_bytes": 10,
            "output_bytes": 0, "exit_code": None,
            "stderr_snippet": "Skipped due to existing file",
            "decimate_summary": None, "decimate_lines": "",
            "surprise_key": "must be ignored",
        }])
        check("report: unknown key ignored, None summary -> empty cell",
              len(paths) == 1
              and paths[0].name == "decimate_report_20261231_010101.csv",
              str(paths))
        if paths:
            with paths[0].open(newline="", encoding="utf-8") as f:
                rows10 = list(csv.DictReader(f))
            check("report: None summary -> empty cell, row intact",
                  bool(rows10) and rows10[0]["decimate_summary"] == ""
                  and rows10[0]["status"] == "SKIPPED")
    finally:
        app._update_row = orig_update_row
        gui.subprocess.Popen = orig_popen
        app.files = saved_files
        app.cmd_var.set(saved_cmd)
        app.planar_tol_var.set(saved_tol)
        app.strict_var.set(saved_strict)
        app.extra_var.set(saved_extra)
        app.collision_var.set(saved_collision)
        app.write_reports_var.set(saved_wr)
        app.log_mode_var.set(saved_log)
        app._clear_files()

    # --- folder memory + settings persistence (own settings file) ---
    check("settings path is repo-local",
          gui.SETTINGS_PATH == REPO / "decimate_gui_settings.json",
          str(gui.SETTINGS_PATH))

    orig_settings_path = gui.SETTINGS_PATH
    orig_cwd, orig_dest = app.cwd_var.get(), app.dest_var.get()
    orig_last = app._last_dialog_dir
    tmp_root = Path(tempfile.mkdtemp(dir="/tmp/opencode",
                                     prefix="decimate_gui_smoke_foldermem_"))
    other_dir = tmp_root / "other"
    other_dir.mkdir()
    try:
        # _saved_dir: saved value wins; blank/missing/non-string -> default
        gui.SETTINGS_PATH = tmp_root / "s1.json"
        gui.SETTINGS_PATH.write_text(json.dumps(
            {"cwd": str(tmp_root), "dest": "   ", "num": 123}),
            encoding="utf-8")
        check("_saved_dir returns saved folder",
              app._saved_dir("cwd", "fallback") == str(tmp_root))
        check("_saved_dir blank -> default",
              app._saved_dir("dest", "fallback") == "fallback")
        check("_saved_dir missing key -> default",
              app._saved_dir("nope", "fallback") == "fallback")
        check("_saved_dir non-string -> default",
              app._saved_dir("num", "fallback") == "fallback")

        # _dialog_initialdir precedence: last_folder -> dest -> cwd -> None
        app._last_dialog_dir = str(tmp_root / "gone")   # invalid: skipped
        app.dest_var.set(str(tmp_root))
        app.cwd_var.set(str(REPO))
        check("_dialog_initialdir skips invalid last folder -> dest",
              app._dialog_initialdir() == str(tmp_root),
              str(app._dialog_initialdir()))
        app._last_dialog_dir = str(other_dir)
        check("_dialog_initialdir prefers last folder",
              app._dialog_initialdir() == str(other_dir))
        app._last_dialog_dir = ""
        check("_dialog_initialdir falls back to dest",
              app._dialog_initialdir() == str(tmp_root))
        app.dest_var.set("")
        check("_dialog_initialdir falls back to cwd",
              app._dialog_initialdir() == str(REPO))
        app.cwd_var.set("")
        check("_dialog_initialdir None when nothing valid",
              app._dialog_initialdir() is None)

        # _save_settings persists the decimate keys
        gui.SETTINGS_PATH = tmp_root / "s2.json"
        app.cwd_var.set(str(other_dir))
        app.dest_var.set(str(tmp_root))
        app._last_dialog_dir = str(REPO)
        app.planar_tol_var.set("1e-5")
        app.strict_var.set(True)
        app.collision_var.set("Overwrite")
        app.log_mode_var.set("daily")
        app.write_reports_var.set(False)
        app._save_settings()
        saved = json.loads(gui.SETTINGS_PATH.read_text(encoding="utf-8"))
        for key, want in (("cwd", str(other_dir)), ("dest", str(tmp_root)),
                          ("last_folder", str(REPO)), ("planar_tol", "1e-5"),
                          ("strict", True), ("collision_policy", "Overwrite"),
                          ("log_mode", "daily"), ("write_reports", False)):
            check(f"_save_settings writes {key}", saved.get(key) == want,
                  repr(saved.get(key)))

        # restore-on-init: a fresh window picks the saved values up
        gui.SETTINGS_PATH = tmp_root / "restore.json"
        gui.SETTINGS_PATH.write_text(json.dumps({
            "cwd": str(tmp_root), "dest": str(other_dir),
            "last_folder": str(REPO), "planar_tol": "1e-5", "strict": True,
            "collision_policy": "Overwrite", "log_mode": "daily",
            "write_reports": False,
        }), encoding="utf-8")
        root2 = tk.Tk()
        try:
            app2 = gui.DecimateGui(root2)
            root2.update_idletasks()
            check("restore: cwd restored", app2.cwd_var.get() == str(tmp_root))
            check("restore: dest restored",
                  app2.dest_var.get() == str(other_dir))
            check("restore: last_folder restored",
                  app2._last_dialog_dir == str(REPO))
            check("restore: planar_tol restored",
                  app2.planar_tol_var.get() == "1e-5")
            check("restore: strict restored", app2.strict_var.get() is True)
            check("restore: collision policy restored",
                  app2.collision_var.get() == "Overwrite")
            check("restore: log mode restored",
                  app2.log_mode_var.get() == "daily")
            check("restore: write_reports restored",
                  app2.write_reports_var.get() is False)
        finally:
            root2.destroy()

        # corrupt values fall back to safe defaults
        gui.SETTINGS_PATH = tmp_root / "bogus.json"
        gui.SETTINGS_PATH.write_text(json.dumps(
            {"collision_policy": "bogus", "log_mode": "bogus",
             "planar_tol": 5, "strict": None}), encoding="utf-8")
        root3 = tk.Tk()
        try:
            app3 = gui.DecimateGui(root3)
            root3.update_idletasks()
            check("fallback: bogus collision policy -> Ask",
                  app3.collision_var.get() == "Ask")
            check("fallback: bogus log mode -> per-run",
                  app3.log_mode_var.get() == "per-run")
            check("fallback: non-string planar_tol -> empty",
                  app3.planar_tol_var.get() == "")
            check("fallback: falsy strict -> unchecked",
                  app3.strict_var.get() is False)
        finally:
            root3.destroy()
    finally:
        gui.SETTINGS_PATH = orig_settings_path
        app.cwd_var.set(orig_cwd)
        app.dest_var.set(orig_dest)
        app._last_dialog_dir = orig_last
        shutil.rmtree(tmp_root, ignore_errors=True)

    # --- pure helpers (spot checks; full coverage in the pytest suite) ---
    check("clip: short text unchanged", gui._clip_middle("abc") == "abc")
    _clipped = gui._clip_middle("A" * 60 + "MID" + "B" * 137)
    check("clip: limit chars with mid ellipsis",
          len(_clipped) == 140 and "…" in _clipped, str(len(_clipped)))
    check("fmt: 65.234 -> 1:05.23", gui._fmt_min_sec(65.234) == "1:05.23")
    check("fmt: 59.999 rolls over", gui._fmt_min_sec(59.999) == "1:00.00")
    check("win path translated",
          gui.win_to_posix_path(r"C:\dir\f.stl") == "/mnt/c/dir/f.stl")
    check("report paths per mode",
          gui.batch_report_path(work_dir, "20261231_120000", "daily").name
          == "decimate_report_20261231.csv"
          and gui.batch_report_path(work_dir, "20261231_120000",
                                    "append").name == "decimate_report.csv")

    # update_idletasks only: root.update() would pump the after(0) queue
    # and fire the deferred finish() modal (grab_set + wait_window), which
    # blocks forever with nobody to click OK -- same hazard gui_smoke.py
    # documents ("the event loop is never pumped, so no modal fires").
    root.update_idletasks()
finally:
    root.destroy()  # direct destroy: no WM close handler, settings untouched

shutil.rmtree(work_dir, ignore_errors=True)

# settings file git-ignored?
_ignored = os.system(
    f"git -C {REPO} check-ignore -q decimate_gui_settings.json") == 0
check("decimate_gui_settings.json is git-ignored", _ignored)

check("real decimate_gui_settings.json untouched by smoke",
      (gui.SETTINGS_PATH.read_bytes()
       if gui.SETTINGS_PATH.exists() else None) == REAL_SETTINGS_BYTES)

print()
if failures:
    print(f"DECIMATE GUI SMOKE: {len(failures)} FAILURE(S): {failures}")
    sys.exit(1)
print("DECIMATE GUI SMOKE: ALL CHECKS PASSED")