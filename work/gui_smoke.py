"""On-screen smoke test for stl_to_step_gui (Dustin 2026-12-28 directive:
GUI help/Options menu + unit-of-measure handling; Dustin 2026-12-29:
folder memory + exit-4 fidelity diagnostics + --recovery policy flag,
Dustin's 4e52ca6, then exit-5 APPROXIMATED status/note, Dustin's
aa88284; 2026-12-31: conversion-mode radio, feature/gui-3mf-to-stl).
Builds the real window on
DISPLAY=:0, asserts the new controls exist, exercises _build_command
flag-append logic, folder memory (dialogs reopen in the last folder;
working dir + destination folder persist), the exit-4 fidelity parser /
note / csv-only report + Layer-3 reason=-token parsing
(work/PLAN_exit4_useful.md Layers 1-3) + the exit-5 APPROXIMATED row /
note (incl. the gate-verdict suffix) / csv capture + the conversion-mode
radio (template swap, control greying/restore, mode persistence via a
patched SETTINGS_PATH, and the 3mf _run_worker output collection), then
destroys without saving settings."""
import csv
import json
import os
import shutil
import sys
import tempfile
import time
import tkinter as tk
from pathlib import Path

# Resolve the repo root from this script's own location so the smoke
# always tests the tree it lives in (works from any worktree) — the
# previous hardcoded /home/dustin/cadrev made branch worktrees test the
# main checkout's module instead of their own.
REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

os.environ.setdefault("DISPLAY", ":0")

from tkinter import ttk  # noqa: E402
import stl_to_step_gui as gui  # noqa: E402

failures = []

# Dustin's real settings file must never be touched by this script
# (it destroys without saving; folder-memory checks use a patched
# SETTINGS_PATH).  Snapshot for a final no-write assertion.
REAL_SETTINGS_BYTES = (gui.SETTINGS_PATH.read_bytes()
                       if gui.SETTINGS_PATH.exists() else None)


def check(name, cond, detail=""):
    status = "PASS" if cond else "FAIL"
    print(f"[{status}] {name}" + (f"  ({detail})" if detail and not cond else ""))
    if not cond:
        failures.append(name)


root = tk.Tk()
try:
    app = gui.STLToSTEPGui(root)
    root.update_idletasks()
    root.update()

    # --- new controls exist and are wired ---
    check("units combobox exists", hasattr(app, "units_box") and app.units_box.winfo_exists())
    check("out-units combobox exists", hasattr(app, "out_units_box") and app.out_units_box.winfo_exists())
    check("units choices match UNIT_CHOICES",
          tuple(app.units_box.cget("values")) == tuple(gui.UNIT_CHOICES))
    # persisted value from Dustin's gui_settings.json must be a valid choice
    check("persisted units value is valid", app.units_var.get() in gui.UNIT_CHOICES,
          repr(app.units_var.get()))
    # Recovery policy drop-down (Dustin's 4e52ca6 --recovery)
    check("recovery combobox exists",
          hasattr(app, "recovery_box") and app.recovery_box.winfo_exists())
    check("recovery choices match RECOVERY_MODES",
          tuple(app.recovery_box.cget("values")) == tuple(gui.RECOVERY_MODES))
    check("persisted recovery value is valid",
          app.recovery_var.get() in gui.RECOVERY_MODES,
          repr(app.recovery_var.get()))
    # Tooltip text is pinned: it drifted once (the pre-aa88284 "exit 0
    # then means an approximation" claim) -- keep the hover text honest
    # about exit 5 (aa88284; Dustin 2026-12-29).
    _rtip = getattr(app, "recovery_tip", None)
    check("recovery tooltip documents exit 5 (aa88284)",
          _rtip is not None and "5 (APPROXIMATED)" in _rtip.text
          and "then means an approximation" not in _rtip.text,
          repr(_rtip.text[-64:]) if _rtip else "no recovery_tip ref")

    # Help button near the top (row 0 of the config area per layout)
    help_btns = [w for w in root.winfo_children()]
    # walk the whole widget tree for a button labelled Help
    def find_labelled(widget, text):
        found = []
        for child in widget.winfo_children():
            try:
                if isinstance(child, (tk.Button, ttk.Button)) or "Button" in child.winfo_class():
                    if child.cget("text") == text:
                        found.append(child)
            except tk.TclError:
                pass
            found.extend(find_labelled(child, text))
        return found

    # Dustin 2026-12-28 (later): remove the Help BUTTON from the button bar
    # (next to Add Files); Help stays accessible via the menubar entry only.
    check("Help button removed from button bar", len(find_labelled(root, "Help")) == 0)

    # Menubar: "Options" cascade then "Help" command entry, right of it
    # (Dustin 2026-12-28 layout request).  Out-of-range indices clamp to
    # the last entry on this Tk build, so iterate exactly index(end)+1.
    menubar_name = root.cget("menu")  # str name, e.g. ".!menu"
    check("menubar exists", bool(menubar_name) and menubar_name != "''")
    if menubar_name:
        n_entries = int(root.tk.call(menubar_name, "index", "end")) + 1
        labels = []
        for i in range(n_entries):
            try:
                labels.append(root.tk.call(menubar_name, "entrycget", str(i), "-label"))
            except tk.TclError:
                pass  # tearoff entry has no -label
        check("menubar order is [Options, Help]", labels == ["Options", "Help"],
              f"labels={labels}")
        # Options dropdown must no longer contain Help…
        opt_menu = root.tk.call(menubar_name, "entrycget", "1", "-menu")
        opt_labels = []
        try:
            k = int(root.tk.call(opt_menu, "index", "end")) + 1
        except (tk.TclError, ValueError):
            k = 0
        for i in range(k):
            try:
                opt_labels.append(root.tk.call(opt_menu, "entrycget", str(i), "-label"))
            except tk.TclError:
                pass
        check("Options dropdown has no Help entry",
              not any("Help" in lab for lab in opt_labels), f"opt_labels={opt_labels}")
        check("Options dropdown keeps log-files toggle",
              any("log files" in lab for lab in opt_labels), f"opt_labels={opt_labels}")

    # Label rename: "Input units:" present, bare "Units:" gone
    def collect_texts(widget):
        texts = []
        for child in widget.winfo_children():
            try:
                cls = child.winfo_class()
                if "Label" in cls:
                    texts.append(child.cget("text"))
            except tk.TclError:
                pass
            texts.extend(collect_texts(child))
        return texts

    texts = collect_texts(root)
    check("Input units label present", "Input units:" in texts, f"texts={texts}")
    check("bare Units label gone", "Units:" not in texts)

    # --- _build_command flag-append logic ---
    dummy_in, dummy_out = Path("/tmp/opencode/in.stl"), Path("/tmp/opencode/out.step")

    # 1) template without unit placeholders -> flags appended
    app.cmd_var.set("python main.py {input} {output}")
    app.units_var.set("cm")
    app.out_units_var.set("inch")
    cmd = app._build_command(dummy_in, dummy_out)
    check("no-placeholder template appends both flags",
          "--units cm" in cmd and "--out-units inch" in cmd, cmd)

    # 2) template WITH placeholders -> placeholders win, no double-append
    app.cmd_var.set("python main.py --units {units} --out-units {out_units} {input} {output}")
    cmd = app._build_command(dummy_in, dummy_out)
    check("placeholder template does not double-append",
          cmd.count("--units") == 1 and cmd.count("--out-units") == 1, cmd)

    # 3) empty drop-downs + placeholder-free template -> no flags at all
    app.cmd_var.set("python main.py {input} {output}")
    app.units_var.set("")
    app.out_units_var.set("")
    cmd = app._build_command(dummy_in, dummy_out)
    check("empty units produce clean command",
          "--units" not in cmd and "--out-units" not in cmd, cmd)

    # 4) case-insensitive units still pass through as typed (validation is
    #    main.py's job; GUI just forwards the canonical list value)
    app.units_var.set("inch")
    cmd = app._build_command(dummy_in, dummy_out)
    check("inch flag forwarded", "--units inch" in cmd, cmd)

    # --- fillet/chamfer simplification controls (Dustin 2026-12-28) ---
    for attr in ("fillet_simplify_var", "fillet_level_var", "fillet_level_box",
                 "chamfer_simplify_var", "chamfer_level_var", "chamfer_level_box"):
        check(f"{attr} exists", hasattr(app, attr))
    check("fillet level choices match SIMPLIFY_LEVELS",
          tuple(app.fillet_level_box.cget("values")) == tuple(gui.SIMPLIFY_LEVELS))
    check("chamfer level choices match SIMPLIFY_LEVELS",
          tuple(app.chamfer_level_box.cget("values")) == tuple(gui.SIMPLIFY_LEVELS))

    # checkbox <-> drop-down sync (call callbacks directly; .set() does not
    # fire user commands)
    app.fillet_simplify_var.set(False)
    app.fillet_level_var.set("Off")
    app.fillet_simplify_var.set(True)           # simulate the click (tk sets
    app._on_fillet_check()                      # the var, then runs command)
    check("checking fillet from Off snaps level to Low",
          app.fillet_simplify_var.get() and app.fillet_level_var.get() == "Low",
          f"checked={app.fillet_simplify_var.get()} level={app.fillet_level_var.get()}")
    app.fillet_simplify_var.set(False)          # simulate uncheck click
    app._on_fillet_check()                      # -> Off
    check("unchecking fillet snaps level to Off",
          not app.fillet_simplify_var.get() and app.fillet_level_var.get() == "Off")
    app.fillet_level_var.set("High")            # drop-down drives checkbox
    app._on_fillet_level()
    check("choosing High ticks the checkbox", app.fillet_simplify_var.get())
    app.fillet_level_var.set("Off")
    app._on_fillet_level()
    check("choosing Off unticks the checkbox", not app.fillet_simplify_var.get())

    app.chamfer_simplify_var.set(False)
    app.chamfer_level_var.set("Off")
    app.chamfer_simplify_var.set(True)          # simulate the click
    app._on_chamfer_check()
    check("checking chamfer from Off snaps level to Low",
          app.chamfer_simplify_var.get() and app.chamfer_level_var.get() == "Low")
    app.chamfer_simplify_var.set(False)         # simulate uncheck click
    app._on_chamfer_check()
    check("unchecking chamfer snaps level to Off",
          not app.chamfer_simplify_var.get() and app.chamfer_level_var.get() == "Off")

    # _build_command: fillet flag emitted with the explicit level word
    # (Dustin 2026-12-29 fine-grained emission: Low->low, Medium->med,
    # High->high), absent for Off; with the chamfer checkbox OFF no
    # --skip-chamfers flag is emitted either (6e56659 made it live)
    app.cmd_var.set("python main.py {input} {output}")
    app.units_var.set("")
    app.out_units_var.set("")
    app.chamfer_simplify_var.set(False)
    app.chamfer_level_var.set("Off")
    for level, word in (("Low", "low"), ("Medium", "med"), ("High", "high")):
        app.fillet_simplify_var.set(True)
        app.fillet_level_var.set(level)
        cmd = app._build_command(dummy_in, dummy_out)
        check(f"fillet {level} appends --skip-fillets {word}",
              f"--skip-fillets {word}" in cmd, cmd)
        check(f"fillet {level} emits no chamfer flag (checkbox off)",
              "--skip-chamfers" not in cmd, cmd)
    # the level word must be one main.py's --skip-fillets accepts
    from main import _SKIP_FILLET_WORDS, extract_skip_chamfers  # noqa: E402
    for level in ("Low", "Medium", "High"):
        app.fillet_simplify_var.set(True)
        app.fillet_level_var.set(level)
        cmd = app._build_command(dummy_in, dummy_out)
        emitted = cmd.split("--skip-fillets ", 1)[1].split()[0] if "--skip-fillets " in cmd else ""
        check(f"fillet {level} word accepted by main.py",
              emitted in _SKIP_FILLET_WORDS, f"emitted={emitted!r}")
    app.fillet_simplify_var.set(False)
    app.fillet_level_var.set("Off")
    cmd = app._build_command(dummy_in, dummy_out)
    check("fillet Off emits no flag", "--skip-fillets" not in cmd, cmd)
    app.fillet_simplify_var.set(True)
    app.fillet_level_var.set("Low")
    app.chamfer_simplify_var.set(True)
    app.chamfer_level_var.set("Medium")
    cmd = app._build_command(dummy_in, dummy_out)
    # Dustin's 6e56659 --skip-chamfers: the control is live now (was
    # RESERVED) -- emits its own flag alongside the fillet one
    check("chamfer Medium emits --skip-chamfers med (6e56659)",
          "--skip-chamfers med" in cmd and "--skip-fillets low" in cmd, cmd)
    # every chamfer level word round-trips through main.extract_skip_chamfers
    for level, word in (("Low", "low"), ("Medium", "med"), ("High", "high")):
        app.chamfer_level_var.set(level)
        cmd = app._build_command(dummy_in, dummy_out)
        emitted = cmd.split("--skip-chamfers ", 1)[1].split()[0] if "--skip-chamfers " in cmd else ""
        check(f"chamfer {level} appends --skip-chamfers {word}",
              emitted == word, cmd)
        check(f"chamfer {level} word accepted by extract_skip_chamfers",
              extract_skip_chamfers(["--skip-chamfers", emitted])[1] == word,
              f"emitted={emitted!r}")
    app.chamfer_simplify_var.set(False)
    app.chamfer_level_var.set("Off")
    cmd = app._build_command(dummy_in, dummy_out)
    check("chamfer Off emits no flag", "--skip-chamfers" not in cmd, cmd)
    # no double-append when the template already carries the flags
    app.cmd_var.set("python main.py --skip-fillets {input} {output}")
    cmd = app._build_command(dummy_in, dummy_out)
    check("no double --skip-fillets when template has it",
          cmd.count("--skip-fillets") == 1, cmd)
    app.chamfer_simplify_var.set(True)
    app.chamfer_level_var.set("Low")
    app.cmd_var.set("python main.py --skip-chamfers low {input} {output}")
    cmd = app._build_command(dummy_in, dummy_out)
    check("no double --skip-chamfers when template has it",
          cmd.count("--skip-chamfers") == 1, cmd)

    # --- Recovery policy flag (Dustin's 4e52ca6 --recovery) ---
    # default parametric -> no flag (pipeline default; command stays clean)
    from main import extract_recovery  # noqa: E402
    app.cmd_var.set("python main.py {input} {output}")
    app.recovery_var.set("parametric")
    cmd = app._build_command(dummy_in, dummy_out)
    check("recovery parametric emits no flag", "--recovery" not in cmd, cmd)
    # non-default modes append --recovery <mode>, and the word round-trips
    # through main.extract_recovery (the CLI's own validator)
    for mode in ("simple", "mix", "best"):
        app.recovery_var.set(mode)
        cmd = app._build_command(dummy_in, dummy_out)
        check(f"recovery {mode} appends --recovery {mode}",
              f"--recovery {mode}" in cmd, cmd)
        check(f"recovery {mode} word accepted by main.extract_recovery",
              extract_recovery(["--recovery", mode])[1] == mode)
    # placeholder template: {recovery} fills, no double-append
    app.cmd_var.set("python main.py --recovery {recovery} {input} {output}")
    app.recovery_var.set("simple")
    cmd = app._build_command(dummy_in, dummy_out)
    check("recovery placeholder does not double-append",
          cmd.count("--recovery") == 1 and "--recovery simple" in cmd, cmd)
    # template already carrying the flag -> no append even for non-default
    app.cmd_var.set("python main.py --recovery mix {input} {output}")
    cmd = app._build_command(dummy_in, dummy_out)
    check("no double --recovery when template has it",
          cmd.count("--recovery") == 1 and "mix" in cmd, cmd)
    # reset to inert state before destroy (settings are not saved on direct
    # destroy, but keep widget state clean for the next run)
    app.fillet_simplify_var.set(False)
    app.fillet_level_var.set("Off")
    app.chamfer_simplify_var.set(False)
    app.chamfer_level_var.set("Off")
    app.recovery_var.set("parametric")

    # --- Conversion-mode radio (feature/gui-3mf-to-stl) ---
    check("mode: CONVERSION_MODES is (step, 3mf)",
          gui.CONVERSION_MODES == ("step", "3mf"))
    check("mode: 3mf default template targets convert_3mf.py -o {output}",
          "convert_3mf.py" in gui.DEFAULT_CMD_TEMPLATE_3MF
          and "{input}" in gui.DEFAULT_CMD_TEMPLATE_3MF
          and "{output}" in gui.DEFAULT_CMD_TEMPLATE_3MF
          and "-o" in gui.DEFAULT_CMD_TEMPLATE_3MF)
    check("mode: persisted mode is a valid choice",
          app.mode_var.get() in gui.CONVERSION_MODES,
          repr(app.mode_var.get()))
    # ttk.Radiobutton's winfo_class is "TRadiobutton" (not a Button), so
    # match the class directly; the labels are the radio's texts.
    def find_class(widget, cls):
        found = []
        for child in widget.winfo_children():
            try:
                if isinstance(child, cls):
                    found.append(child)
            except tk.TclError:
                pass
            found.extend(find_class(child, cls))
        return found

    _all_radios = find_class(root, ttk.Radiobutton)
    _step_radios = [w for w in _all_radios
                    if w.cget("text") == "STEP reconstruction (main.py)"]
    _tmf_radios = [w for w in _all_radios
                   if w.cget("text") == "3MF -> STL export (convert_3mf.py)"]
    check("mode: both radio buttons exist",
          len(_step_radios) == 1 and len(_tmf_radios) == 1,
          f"step={len(_step_radios)} 3mf={len(_tmf_radios)} of {len(_all_radios)}")

    # Toggle behaviour.  The persistence check needs a scratch
    # SETTINGS_PATH so Dustin's real gui_settings.json stays untouched
    # (the final no-write assertion below would catch a leak).
    _orig_mode = app.mode_var.get()
    _orig_cmd = app.cmd_var.get()
    # the preceding _build_command checks left a custom template in
    # cmd_var; the swap below only fires for the DEFAULT templates (a
    # custom template is user property), so start from the default
    app.cmd_var.set(gui.DEFAULT_CMD_TEMPLATE)
    _mode_tmp = Path(tempfile.mkdtemp(dir="/tmp/opencode",
                                      prefix="gui_smoke_mode_"))
    _orig_settings_path = gui.SETTINGS_PATH
    try:
        gui.SETTINGS_PATH = _mode_tmp / "settings.json"
        app.mode_var.set("3mf")
        app._apply_mode_ui()
        root.update_idletasks()
        check("mode 3mf: template swapped to the converter default",
              app.cmd_var.get() == gui.DEFAULT_CMD_TEMPLATE_3MF,
              app.cmd_var.get())
        _greyed = ("units_box", "tol_entry", "schema_box", "out_units_box",
                   "recovery_box", "collision_box", "fillet_check",
                   "fillet_level_box", "chamfer_check", "chamfer_level_box")
        _bad_state = [(n, str(getattr(app, n).cget("state")))
                      for n in _greyed
                      if str(getattr(app, n).cget("state")) != "disabled"]
        check("mode 3mf: main.py-only controls greyed out",
              not _bad_state, str(_bad_state))
        check("mode 3mf: click persists the mode",
              json.loads(gui.SETTINGS_PATH.read_text(encoding="utf-8"))
              .get("mode") == "3mf")
        # units_var still carries "cm"/"inch" from the flag-append
        # checks above: 3mf mode must ignore them entirely
        _cmd3 = app._build_command(dummy_in, _mode_tmp)
        check("mode 3mf: no main.py-only flags emitted",
              "convert_3mf.py" in _cmd3
              and not any(_f in _cmd3 for _f in ("--units", "--out-units",
                                                 "--skip-fillets",
                                                 "--skip-chamfers",
                                                 "--recovery")), _cmd3)
        app.mode_var.set("step")
        app._apply_mode_ui()
        root.update_idletasks()
        check("mode step: template swapped back",
              app.cmd_var.get() == gui.DEFAULT_CMD_TEMPLATE,
              app.cmd_var.get())
        check("mode step: readonly drop-downs restored (not editable)",
              str(app.units_box.cget("state")) == "readonly"
              and str(app.recovery_box.cget("state")) == "readonly"
              and str(app.collision_box.cget("state")) == "readonly"
              and str(app.fillet_level_box.cget("state")) == "readonly"
              and str(app.chamfer_level_box.cget("state")) == "readonly"
              and str(app.tol_entry.cget("state")) == "normal"
              and str(app.fillet_check.cget("state")) == "normal")
        # a custom template survives the swap untouched
        app.cmd_var.set("mytool {input} {output}")
        app.mode_var.set("3mf")
        app._apply_mode_ui()
        check("mode swap leaves a custom template alone",
              app.cmd_var.get() == "mytool {input} {output}",
              app.cmd_var.get())
    finally:
        gui.SETTINGS_PATH = _orig_settings_path
        app.mode_var.set(_orig_mode)
        app._apply_mode_ui(persist=False)
        app.cmd_var.set(_orig_cmd)
        shutil.rmtree(_mode_tmp, ignore_errors=True)

    # settings persistence keys are read at init (in_units/out_units validated)
    check("settings path is repo-local", gui.SETTINGS_PATH == REPO / "gui_settings.json")

    # --- folder memory (Dustin 2026-12-29: 'Add Files' defaults to the
    # folder it was pointing at at close; working dir + destination
    # folder persist between sessions) ---
    orig_settings_path = gui.SETTINGS_PATH
    orig_cwd, orig_dest = app.cwd_var.get(), app.dest_var.get()
    orig_last = app._last_dialog_dir
    tmp_root = Path(tempfile.mkdtemp(dir="/tmp/opencode", prefix="gui_smoke_foldermem_"))
    other_dir = tmp_root / "other"
    other_dir.mkdir()
    try:
        # _saved_dir: saved value wins; blank/missing/non-string -> default
        gui.SETTINGS_PATH = tmp_root / "s1.json"
        gui.SETTINGS_PATH.write_text(json.dumps(
            {"cwd": str(tmp_root), "dest": "   ", "num": 123}), encoding="utf-8")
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
              app._dialog_initialdir() == str(tmp_root), str(app._dialog_initialdir()))
        app._last_dialog_dir = str(other_dir)
        check("_dialog_initialdir prefers last folder",
              app._dialog_initialdir() == str(other_dir), str(app._dialog_initialdir()))
        app._last_dialog_dir = ""
        check("_dialog_initialdir falls back to dest",
              app._dialog_initialdir() == str(tmp_root))
        app.dest_var.set("")
        check("_dialog_initialdir falls back to cwd",
              app._dialog_initialdir() == str(REPO))
        app.cwd_var.set("")
        check("_dialog_initialdir None when nothing valid",
              app._dialog_initialdir() is None)

        # _add_files: passes initialdir, remembers the chosen folder,
        # enqueues; cancel changes nothing
        fake_dir = tmp_root / "picked"
        fake_dir.mkdir()
        fake_stl = fake_dir / "part_001.stl"
        fake_stl.write_bytes(b"solid smoke\nendsolid smoke\n")
        calls, enqueued = [], []

        def fake_open(**kwargs):
            calls.append(kwargs)
            return (str(fake_stl),)

        def fake_open_cancel(**kwargs):
            calls.append(kwargs)
            return ()

        def fake_enqueue(paths):
            enqueued.append(list(paths))
            return len(paths)

        orig_open, orig_enqueue = gui.filedialog.askopenfilenames, app._enqueue_paths
        try:
            gui.filedialog.askopenfilenames = fake_open
            app._enqueue_paths = fake_enqueue
            app._last_dialog_dir = str(tmp_root)
            app._add_files()
            check("_add_files passes initialdir",
                  calls and calls[0].get("initialdir") == str(tmp_root), str(calls))
            check("_add_files enqueues selection",
                  enqueued == [[str(fake_stl)]], str(enqueued))
            check("_add_files remembers chosen folder",
                  app._last_dialog_dir == str(fake_dir), app._last_dialog_dir)

            calls.clear()
            enqueued.clear()
            gui.filedialog.askopenfilenames = fake_open_cancel
            app._last_dialog_dir = str(fake_dir)
            app._add_files()
            check("_add_files cancel changes nothing",
                  bool(calls) and not enqueued and app._last_dialog_dir == str(fake_dir),
                  f"calls={len(calls)} enqueued={enqueued} last={app._last_dialog_dir}")
        finally:
            gui.filedialog.askopenfilenames = orig_open
            app._enqueue_paths = orig_enqueue

        # _browse_cwd/_browse_dest: initialdir + set var + remember; cancel inert
        browse_calls = []
        orig_dir = gui.filedialog.askdirectory

        def fake_browse(**kwargs):
            browse_calls.append(kwargs)
            return str(fake_dir)

        try:
            gui.filedialog.askdirectory = fake_browse
            app._last_dialog_dir = str(tmp_root)
            app.cwd_var.set("")
            app._browse_cwd()
            check("_browse_cwd sets var and remembers folder",
                  app.cwd_var.get() == str(fake_dir) and app._last_dialog_dir == str(fake_dir),
                  f"cwd={app.cwd_var.get()} last={app._last_dialog_dir}")
            app.dest_var.set("")
            app._browse_dest()
            check("_browse_dest sets var and remembers folder",
                  app.dest_var.get() == str(fake_dir) and app._last_dialog_dir == str(fake_dir),
                  f"dest={app.dest_var.get()} last={app._last_dialog_dir}")
            check("browse dialogs pass initialdir",
                  len(browse_calls) == 2 and all(c.get("initialdir") for c in browse_calls),
                  str(browse_calls))

            browse_calls.clear()
            before_cwd, before_dest = app.cwd_var.get(), app.dest_var.get()
            before_last = app._last_dialog_dir
            gui.filedialog.askdirectory = lambda **kw: ""
            app._browse_cwd()
            app._browse_dest()
            check("browse cancel changes nothing",
                  app.cwd_var.get() == before_cwd and app.dest_var.get() == before_dest
                  and app._last_dialog_dir == before_last and not browse_calls)
        finally:
            gui.filedialog.askdirectory = orig_dir

        # _save_settings persists cwd/dest/last_folder
        gui.SETTINGS_PATH = tmp_root / "s2.json"
        app.cwd_var.set(str(fake_dir))
        app.dest_var.set(str(tmp_root))
        app._last_dialog_dir = str(REPO)
        app.recovery_var.set("simple")  # recovery policy (4e52ca6)
        app._save_settings()
        saved = json.loads(gui.SETTINGS_PATH.read_text(encoding="utf-8"))
        check("_save_settings writes cwd", saved.get("cwd") == str(fake_dir),
              repr(saved.get("cwd")))
        check("_save_settings writes dest", saved.get("dest") == str(tmp_root),
              repr(saved.get("dest")))
        check("_save_settings writes last_folder", saved.get("last_folder") == str(REPO),
              repr(saved.get("last_folder")))
        check("_save_settings writes recovery_mode",
              saved.get("recovery_mode") == "simple", repr(saved.get("recovery_mode")))
    finally:
        gui.SETTINGS_PATH = orig_settings_path
        app.cwd_var.set(orig_cwd)
        app.dest_var.set(orig_dest)
        app._last_dialog_dir = orig_last
        shutil.rmtree(tmp_root, ignore_errors=True)

    root.update()
finally:
    root.destroy()  # direct destroy: no WM close handler, settings untouched

# --- Phase B: settings-restore path (fresh app instance, patched
# SETTINGS_PATH -> init must restore cwd/dest/last_folder, or fall back
# to the documented defaults when absent) ---
orig_settings_path = gui.SETTINGS_PATH
tmp_root = Path(tempfile.mkdtemp(dir="/tmp/opencode", prefix="gui_smoke_foldermem2_"))
dir_a, dir_b, dir_c = (tmp_root / n for n in ("cwd", "dest", "last"))
for d in (dir_a, dir_b, dir_c):
    d.mkdir()
root2 = tk.Tk()
try:
    try:
        gui.SETTINGS_PATH = tmp_root / "restore.json"
        gui.SETTINGS_PATH.write_text(json.dumps(
            {"cwd": str(dir_a), "dest": str(dir_b), "last_folder": str(dir_c),
             "recovery_mode": "simple"}),
            encoding="utf-8")
        app2 = gui.STLToSTEPGui(root2)
        root2.update_idletasks()
        check("restored cwd from settings", app2.cwd_var.get() == str(dir_a),
              app2.cwd_var.get())
        check("restored dest from settings", app2.dest_var.get() == str(dir_b),
              app2.dest_var.get())
        check("restored last_folder from settings", app2._last_dialog_dir == str(dir_c),
              repr(app2._last_dialog_dir))
        check("restored recovery_mode from settings",
              app2.recovery_var.get() == "simple", app2.recovery_var.get())
    finally:
        root2.destroy()

    root2 = tk.Tk()
    try:
        gui.SETTINGS_PATH = tmp_root / "empty.json"
        gui.SETTINGS_PATH.write_text("{}", encoding="utf-8")
        app3 = gui.STLToSTEPGui(root2)
        root2.update_idletasks()
        check("default cwd without settings",
              app3.cwd_var.get() == str(REPO), app3.cwd_var.get())
        check("default dest without settings",
              app3.dest_var.get() == str(REPO / "output_step"), app3.dest_var.get())
        check("default last_folder without settings", app3._last_dialog_dir == "",
              repr(app3._last_dialog_dir))
        check("default recovery without settings",
              app3.recovery_var.get() == "parametric", app3.recovery_var.get())
    finally:
        root2.destroy()

    root2 = tk.Tk()
    try:
        # invalid persisted recovery mode falls back to the default
        # (same validation pattern as the unit drop-downs)
        gui.SETTINGS_PATH = tmp_root / "bogus_recovery.json"
        gui.SETTINGS_PATH.write_text(json.dumps({"recovery_mode": "bogus"}),
                                     encoding="utf-8")
        app4 = gui.STLToSTEPGui(root2)
        root2.update_idletasks()
        check("invalid recovery_mode falls back to parametric",
              app4.recovery_var.get() == "parametric", app4.recovery_var.get())
    finally:
        root2.destroy()
finally:
    gui.SETTINGS_PATH = orig_settings_path
    shutil.rmtree(tmp_root, ignore_errors=True)

# --- exit-4 fidelity diagnostics (work/PLAN_exit4_useful.md Layers 1-2) ---
# Synthetic stdout blocks match fidelity.py/main.py's exact line formats
# (verified 2026-12-29 against fidelity.py:295-379 and main.py:476-494,
# 604-632, 686-687, 1016-1018).

ONE_BODY_FAIL = (
    "fidelity: input bodies=1 output solids=1\n"
    "fidelity: body 0 -> solid 0: FAIL volume=763200.0000 -> 751234.5000 mm3 "
    "(error 1.566%) Euler=-2 -> 0 genus=1 -> 0 topology=MISMATCH "
    "deviation max=3.4210 mm (in->out 3.4100, out->in 3.4210, limit 0.2500)\n"
    "WARNING: fidelity body 0: surface deviation 3.4210 mm > 0.2500 mm\n"
    "fidelity: FAIL (1.234 s)\n"
    "RESULT: FIDELITY_FAILED exit=4 in=/x/in.stl out=/x/out.step solids=1 "
    "volume=751234.5000 (output retained for inspection)\n"
)
EXPECTED_ONE = ("volume 1.566% (763,200.00 -> 751,234.50 mm3), "
                "deviation 3.4210 mm > 0.2500 mm limit, "
                "topology mismatch (Euler -2 -> 0)")

_s = gui.fidelity_summary(ONE_BODY_FAIL)
check("summary: single FAIL body -> full one-liner", _s == EXPECTED_ONE, repr(_s))

MULTI = (
    "fidelity: input bodies=3 output solids=3\n"
    "fidelity: body 0 -> solid 0: PASS volume=100.0000 -> 100.0010 mm3 "
    "(error 0.001%) Euler=2 -> 2 genus=0 -> 0 topology=match "
    "deviation max=0.0010 mm (in->out 0.0010, out->in 0.0010, limit 0.2500)\n"
    "fidelity: body 1 -> solid 1: FAIL volume=500.0000 -> 490.0000 mm3 "
    "(error 2.000%) Euler=0 -> 0 genus=1 -> 1 topology=match "
    "deviation max=1.1000 mm (in->out 1.0000, out->in 1.1000, limit 0.2500)\n"
    "fidelity: body 2 -> solid 2: FAIL volume=900.0000 -> 850.0000 mm3 "
    "(error 5.556%) Euler=0 -> 2 genus=1 -> 0 topology=MISMATCH "
    "deviation max=0.3000 mm (in->out 0.2000, out->in 0.3000, limit 0.2500)\n"
    "fidelity: FAIL (2.000 s)\n"
)
_s = gui.fidelity_summary(MULTI)
check("summary: multi-body -> N/M failed header",
      _s is not None and _s.startswith("2/3 bodies failed; worst (body 1):"),
      repr(_s))
check("summary: worst body = max deviation (not max volume error)",
      _s is not None and "deviation 1.1000 mm" in _s, repr(_s))

MISMATCH = (
    "fidelity: input bodies=3 output solids=2\n"
    "WARNING: fidelity body-count mismatch: input=3 output=2\n"
    "fidelity: body 0 -> solid 0: PASS volume=10.0000 -> 10.0000 mm3 "
    "(error 0.000%) Euler=2 -> 2 genus=0 -> 0 topology=match "
    "deviation max=0.0000 mm (in->out 0.0000, out->in 0.0000, limit 0.2500)\n"
    "fidelity: body 1 -> solid 1: PASS volume=20.0000 -> 20.0000 mm3 "
    "(error 0.000%) Euler=2 -> 2 genus=0 -> 0 topology=match "
    "deviation max=0.0000 mm (in->out 0.0000, out->in 0.0000, limit 0.2500)\n"
    "WARNING: fidelity body 2: no matching output solid "
    "(input volume=30.0000 mm3, Euler=2)\n"
    "fidelity: FAIL (1.000 s)\n"
)
_s = gui.fidelity_summary(MISMATCH)
check("summary: body-count mismatch + unmatched body",
      _s == ("body count mismatch (input 3 -> output 2); "
             "1 input body without a matching solid"), repr(_s))

EXTRA = (
    "fidelity: input bodies=1 output solids=2\n"
    "fidelity: body 0 -> solid 0: PASS volume=10.0000 -> 10.0000 mm3 "
    "(error 0.000%) Euler=2 -> 2 genus=0 -> 0 topology=match "
    "deviation max=0.0000 mm (in->out 0.0000, out->in 0.0000, limit 0.2500)\n"
    "WARNING: fidelity solid 1: extra output solid "
    "(output volume=5.0000 mm3, Euler=2)\n"
    "fidelity: FAIL (1.000 s)\n"
)
_s = gui.fidelity_summary(EXTRA)
check("summary: extra output solid (+ inherent count mismatch)",
      _s == "body count mismatch (input 1 -> output 2); 1 extra output solid",
      repr(_s))

UNFILLED = (
    "fidelity: input bodies=1 output solids=1\n"
    "fidelity: body 0 -> solid 0: FAIL volume=76250.0000 -> 75015.4322 mm3 "
    "(error 1.619%) Euler=2 -> 2 genus=0 -> 0 topology=match "
    "deviation max=0.3000 mm (in->out 0.2000, out->in 0.3000, limit 0.2500)\n"
    "WARNING: unfilled volume (final output): 1234.5678 mm3 "
    "(1.619% of input); input=76250.0000 mm3 output=75015.4322 mm3; "
    "output contains less material than the input. No additional fill applied.\n"
    "RESULT: FIDELITY_FAILED exit=4 in=/x/in.stl out=/x/out.step solids=1 "
    "volume=75015.4322 (output retained for inspection)\n"
)
_s = gui.fidelity_summary(UNFILLED)
check("summary: unfilled-volume deficit token",
      _s is not None
      and "net volume deficit 1,234.57 mm3 (1.62% of input)" in _s, repr(_s))

SKIP_CTX = (
    "main: --skip-fillets applied; sharp edges replace simple "
    "constant-radius fillets\n"
    "main: --skip-fillets fidelity below is measured against the filleted "
    "input; deviation at omitted fillets is intentional\n"
    + ONE_BODY_FAIL
)
_s = gui.fidelity_summary(SKIP_CTX)
check("summary: --skip-fillets context -> intentional-deviation prefix",
      _s is not None and _s.startswith("intentional simplification deviation: "),
      repr(_s))

check("summary: empty stdout -> None", gui.fidelity_summary("") is None)
check("summary: None stdout -> None", gui.fidelity_summary(None) is None)
check("summary: garbage stdout -> None", gui.fidelity_summary("hello world\n") is None)
check("summary: all-PASS bodies -> None (clean run)",
      gui.fidelity_summary(MULTI.replace("FAIL", "PASS")
                           .replace("MISMATCH", "match")) is None)
check("summary: inf/nan numeric fields parse (no crash)",
      gui.fidelity_summary(
          "fidelity: body 0 -> solid 0: FAIL volume=0.0000 -> 5.0000 mm3 "
          "(error inf%) Euler=2 -> 2 genus=0 -> 0 topology=match "
          "deviation max=inf mm (in->out inf, out->in inf, limit 0.2500)")
      is not None)

# --- Layer 3: machine-readable reason= tokens (PLAN_exit4_useful.md) ---
# Token-preferred parsing: "[tokens] " prefix on the RESULT line, prose
# facts kept as detail; prose remains the sole source when no token exists
# (Phase-2 paths: the spheroid-declined emitter, and the collector-less
# --skip-fillets/--skip-chamfers checks).
# Pipeline-side format: ae40eb2 (fidelity.check collector + main.py's
# main-path RESULT emitter; tests/test_fidelity_reasons.py).
TOKEN_FAIL = ONE_BODY_FAIL.replace(
    "RESULT: FIDELITY_FAILED exit=4",
    "RESULT: FIDELITY_FAILED reason=volume,deviation exit=4")
_s = gui.fidelity_summary(TOKEN_FAIL)
check("summary: reason= token prefixed, prose kept as detail",
      _s == f"[volume,deviation] {EXPECTED_ONE}", (_s or "")[:100])
_s = gui.fidelity_summary(ONE_BODY_FAIL)
check("summary: no token -> prose unchanged (fallback intact)",
      _s == EXPECTED_ONE and not _s.startswith("["), (_s or "")[:80])
_s = gui.fidelity_summary("RESULT: FIDELITY_FAILED reason=manifold exit=4\n")
check("summary: token-only RESULT line (no fidelity block) -> [token]",
      _s == "[manifold]", str(_s))
_s = gui.fidelity_summary(
    "fidelity: input bodies=1 output solids=1\n"
    "fidelity: body 0 -> solid 0: PASS volume=100.0000 -> 100.0000 mm3 "
    "(error 0.000%) Euler=2 -> 2 genus=0 -> 0 topology=match "
    "deviation max=0.0100 mm (in->out 0.0100, out->in 0.0100, limit 0.2500)\n"
    "fidelity: PASS (0.500 s)\n"
    "RESULT: OK exit=0 in=/x/in.stl out=/x/out.step\n")
check("summary: clean pass with fidelity block -> None", _s is None, str(_s))
_s = gui.fidelity_summary(ONE_BODY_FAIL.replace(
    "RESULT: FIDELITY_FAILED", "RESULT: OK"))
check("summary: reason= regex anchored to the FIDELITY_FAILED RESULT line",
      _s == EXPECTED_ONE, (_s or "")[:80])

# --- Exit 5 (Dustin's aa88284): APPROXIMATED status + note ---
# recovery.py's _report_approximation emits the NOTE + RESULT lines below;
# approx_summary() feeds the Note column's field prefix, gate_verdict()
# parses the NOTE line's gate verdict (Dustin 2026-12-29: appended to the
# note when the RESULT line carries fields), the exit-help table is the
# fallback (fieldless --skip-fillets/--skip-chamfers emitters -> Dustin's
# plain wording), and fidelity_lines captures both lines for the CSV.
APPROX_NOTE = (
    "main: NOTE: exit 5 — an approximation was applied (--recovery=simple, "
    "localized region edit); the fidelity check of the approximation passed. "
    "The output may contain filled pockets or prismatic stand-ins; compare "
    "the logged metrics and inspect the STEP before use.\n"
)
APPROX_RESULT = (
    "RESULT: APPROXIMATED exit=5 in=/x/fake_part.stl out=/x/fake_part.step "
    "solids=1 volume=1234.5678 recovery=simple kind=localized\n"
)
APPROX_STDOUT = APPROX_NOTE + APPROX_RESULT
check("approx: localized fields parsed",
      gui.approx_summary(APPROX_STDOUT) == "recovery=simple, kind=localized",
      repr(gui.approx_summary(APPROX_STDOUT)))
check("approx: prism kind parsed",
      gui.approx_summary(APPROX_STDOUT.replace("kind=localized",
                                               "kind=prism"))
      == "recovery=simple, kind=prism")
check("approx: last RESULT line wins",
      gui.approx_summary(APPROX_RESULT.replace("kind=localized",
                                               "kind=prism") + APPROX_RESULT)
      == "recovery=simple, kind=localized")
check("approx: fieldless emitters (--skip-fillets) -> ''",
      gui.approx_summary("RESULT: APPROXIMATED exit=5 in=/x in=/x/out.step "
                         "solids=1 volume=1.0000 (--skip-fillets)\n") == "")
check("approx: OK / FIDELITY_FAILED RESULT lines ignored",
      gui.approx_summary("RESULT: OK exit=0 solids=1 volume=1.0\n"
                         "RESULT: FIDELITY_FAILED exit=4 volume=1.0\n") == "")
check("approx: empty/None stdout -> ''",
      gui.approx_summary("") == "" and gui.approx_summary(None) == "")
# gate_verdict() (Dustin 2026-12-29): the verdict of the approximation's
# own fidelity check, parsed from Dustin's aa88284 NOTE line.
check("gate: NOTE 'passed' variant",
      gui.gate_verdict(APPROX_STDOUT) == "passed",
      repr(gui.gate_verdict(APPROX_STDOUT)))
check("gate: NOTE 'NOT passed' variant",
      gui.gate_verdict(APPROX_NOTE.replace(
          "the fidelity check of the approximation passed.",
          "the fidelity gate was NOT passed.")) == "failed")
check("gate: NOTE 'unavailable' variant",
      gui.gate_verdict(APPROX_NOTE.replace(
          "the fidelity check of the approximation passed.",
          "the fidelity gate result is unavailable (check disabled or "
          "skipped).")) == "unavailable")
check("gate: no NOTE line / empty stdout -> ''",
      gui.gate_verdict(APPROX_RESULT) == "" and gui.gate_verdict("") == ""
      and gui.gate_verdict(None) == "")
_ex = gui.explain_exit_code(5, "python main.py {input} {output}")
check("exit-5 help: main.py table entry (Dustin 2026-12-29 wording)",
      _ex == ("Exit 5: approximation applied — the output STEP was written "
              "but is not a fidelity pass; inspect it before use"),
      repr(_ex))
check("exit-5 help: convert_3mf table lacks 5 -> generic fallback",
      gui.explain_exit_code(5, "python convert_3mf.py {input} {output}")
      == "Exit 5: conversion command failed (exit code 5)")
_fl = gui.fidelity_lines(APPROX_STDOUT)
check("lines: exit-5 NOTE + RESULT lines captured for the csv",
      "main: NOTE: exit 5" in _fl and "RESULT: APPROXIMATED" in _fl, _fl[:80])
check("help: EXIT CODES table has the exit-5 row",
      "5  APPROXIMATED" in gui.HELP_TEXT)
check("help: RECOVERY POLICY section documents exit 5",
      "exits 5 (APPROXIMATED)" in gui.HELP_TEXT)

_fl = gui.fidelity_lines(ONE_BODY_FAIL)
check("lines: fidelity + RESULT lines kept, ' | '-joined",
      _fl.startswith("fidelity: input bodies=1")
      and "RESULT: FIDELITY_FAILED" in _fl and " | " in _fl, _fl[:80])
check("lines: non-fidelity stdout excluded",
      "processing" not in gui.fidelity_lines("processing...\n" + ONE_BODY_FAIL))
check("lines: capped at 2000 chars",
      len(gui.fidelity_lines(ONE_BODY_FAIL * 60)) <= 2000)
check("lines: empty/None stdout -> ''",
      gui.fidelity_lines("") == "" and gui.fidelity_lines(None) == "")

check("clip: short text unchanged", gui._clip_middle("abc") == "abc")
_clipped = gui._clip_middle("A" * 60 + "MID" + "B" * 137)
check("clip: limit chars with mid ellipsis",
      len(_clipped) == 140 and "…" in _clipped, str(len(_clipped)))
check("clip: head and tail preserved",
      _clipped.startswith("A" * 60) and _clipped.endswith("B" * 70))

# End-to-end: a fake Popen + recorded _update_row drive the REAL
# _run_worker, so note composition and csv writing run for real without a
# pipeline.  finish() is deferred via root.after(0, ...) and the event loop
# is never pumped, so no modal fires.
work_dir = Path(tempfile.mkdtemp(prefix="gui_smoke_exit4_"))
try:
    in_file = work_dir / "fake_part.stl"
    in_file.write_bytes(b"solid smoke\nendsolid smoke\n")
    dest_dir = work_dir / "dest"
    dest_dir.mkdir()

    saved_files = app.files
    saved_cmd = app.cmd_var.get()
    saved_wr = app.write_reports_var.get()
    notes = []
    orig_update_row = app._update_row
    orig_popen = gui.subprocess.Popen

    class _FakePopenFail:
        returncode = 4

        def __init__(self, args, **kwargs):
            pass

        def communicate(self):
            return ONE_BODY_FAIL, ""

    class _FakePopenGarbage:
        returncode = 4

        def __init__(self, args, **kwargs):
            pass

        def communicate(self):
            return "total garbage\n", ""

    class _FakePopenApprox:
        # Dustin's aa88284: --recovery=simple applied a localized
        # approximation -> exit 5 with the NOTE + RESULT lines
        returncode = 5

        def __init__(self, args, **kwargs):
            pass

        def communicate(self):
            return APPROX_STDOUT, ""

    class _FakePopenApproxSkip:
        # exit 5 via the fieldless --skip-fillets/--skip-chamfers emitters
        # (main.py:545/683 omit recovery=/kind=) -> help-table fallback
        returncode = 5

        def __init__(self, args, **kwargs):
            pass

        def communicate(self):
            return APPROX_NOTE + (
                "RESULT: APPROXIMATED exit=5 in=/x/fake_part.stl "
                "out=/x/fake_part.step solids=1 volume=1234.5678 "
                "(--skip-fillets)\n"), ""

    try:
        app.files = [in_file]
        app.cmd_var.set("fakecmd")
        app.write_reports_var.set(True)
        app._update_row = lambda iid, status, t, ok, ex, note: notes.append(
            (iid, status, ex, note))

        gui.subprocess.Popen = _FakePopenFail
        app._run_worker(dest_dir)
        check("worker: exit-4 note leads with parsed fidelity numbers",
              bool(notes) and notes[-1][3].startswith(
                  "Exit 4: fidelity gate failed — volume 1.566%"),
              repr(notes[-1][3]) if notes else "no rows")
        check("worker: note clipped to <=140 chars",
              bool(notes) and len(notes[-1][3]) <= 140,
              str(len(notes[-1][3])) if notes else "-")
        check("worker: row records ERROR + exit 4",
              bool(notes) and notes[-1][1] == "ERROR" and notes[-1][2] == "4")

        csvs = sorted(dest_dir.glob("conversion_report_*.csv"))
        check("report: exactly one csv written", len(csvs) == 1, str(len(csvs)))
        check("report: no json/md sidecars (csv-only consolidation)",
              not list(dest_dir.glob("conversion_report_*.json"))
              and not list(dest_dir.glob("conversion_report_*.md")))
        if csvs:
            with csvs[0].open(newline="", encoding="utf-8") as f:
                rows = list(csv.DictReader(f))
            check("report: fidelity columns present",
                  bool(rows) and "fidelity_summary" in rows[0]
                  and "fidelity_lines" in rows[0],
                  str(list(rows[0].keys())) if rows else "no rows")
            check("report: csv keeps the FULL (unclipped) summary",
                  bool(rows) and rows[0]["fidelity_summary"] == EXPECTED_ONE,
                  repr(rows[0]["fidelity_summary"]) if rows else "-")
            check("report: raw fidelity lines captured in csv",
                  bool(rows) and "RESULT: FIDELITY_FAILED"
                  in rows[0]["fidelity_lines"])

        # exit 4 with unparseable stdout -> generic note + empty cells
        notes2 = []
        dest2 = work_dir / "dest2"
        dest2.mkdir()
        app._update_row = lambda iid, status, t, ok, ex, note: notes2.append(
            (iid, status, ex, note))
        gui.subprocess.Popen = _FakePopenGarbage
        app._run_worker(dest2)
        check("worker: unparseable exit-4 falls back to generic note",
              bool(notes2) and notes2[-1][3].startswith(
                  "Exit 4: fidelity gate failure —"),
              repr(notes2[-1][3]) if notes2 else "no rows")
        csvs2 = sorted(dest2.glob("conversion_report_*.csv"))
        if csvs2:
            with csvs2[0].open(newline="", encoding="utf-8") as f:
                rows2 = list(csv.DictReader(f))
            check("report: empty fidelity cells when nothing parses",
                  bool(rows2) and rows2[0]["fidelity_summary"] == ""
                  and rows2[0]["fidelity_lines"] == "")

        # exit 5 (aa88284): APPROXIMATED status + field-prefixed note;
        # the CSV keeps Dustin's exact NOTE + RESULT lines
        notes3 = []
        dest4 = work_dir / "dest4"
        dest4.mkdir()
        app._update_row = lambda iid, status, t, ok, ex, note: notes3.append(
            (iid, status, ex, note))
        gui.subprocess.Popen = _FakePopenApprox
        app._run_worker(dest4)
        check("worker: exit-5 note = fields + gate verdict",
              bool(notes3) and notes3[-1][3] == (
                  "Exit 5: approximation applied — recovery=simple, "
                  "kind=localized; approximation gate passed"),
              repr(notes3[-1][3]) if notes3 else "no rows")
        check("worker: row records APPROXIMATED + exit 5",
              bool(notes3) and notes3[-1][1] == "APPROXIMATED"
              and notes3[-1][2] == "5",
              repr(notes3[-1][:3]) if notes3 else "no rows")
        csvs4 = sorted(dest4.glob("conversion_report_*.csv"))
        check("report: exit-5 exactly one csv written",
              len(csvs4) == 1, str(len(csvs4)))
        if csvs4:
            with csvs4[0].open(newline="", encoding="utf-8") as f:
                rows4 = list(csv.DictReader(f))
            check("report: exit-5 NOTE + RESULT lines captured in csv",
                  bool(rows4) and "main: NOTE: exit 5"
                  in rows4[0]["fidelity_lines"]
                  and "RESULT: APPROXIMATED" in rows4[0]["fidelity_lines"])
            check("report: exit-5 status + exit code recorded in csv",
                  bool(rows4) and rows4[0]["status"] == "APPROXIMATED"
                  and rows4[0]["exit_code"] == "5")

        # exit 5 where the approximation's own fidelity check FAILED
        # (Dustin 2026-12-29: the note carries the verdict)
        notes3b = []
        dest6 = work_dir / "dest6"
        dest6.mkdir()
        app._update_row = lambda iid, status, t, ok, ex, note: notes3b.append(
            (iid, status, ex, note))

        class _FakePopenApproxFailGate:
            returncode = 5

            def __init__(self, args, **kwargs):
                pass

            def communicate(self):
                return (APPROX_NOTE.replace(
                            "the fidelity check of the approximation passed.",
                            "the fidelity gate was NOT passed.")
                        + APPROX_RESULT), ""

        gui.subprocess.Popen = _FakePopenApproxFailGate
        app._run_worker(dest6)
        check("worker: exit-5 note carries the FAILED gate verdict",
              bool(notes3b) and notes3b[-1][3] == (
                  "Exit 5: approximation applied — recovery=simple, "
                  "kind=localized; approximation gate failed"),
              repr(notes3b[-1][3]) if notes3b else "no rows")

        # fieldless exit-5 (the --skip-fillets/--skip-chamfers emitters)
        # -> note falls back to the exit-help table entry
        notes4 = []
        dest5 = work_dir / "dest5"
        dest5.mkdir()
        app._update_row = lambda iid, status, t, ok, ex, note: notes4.append(
            (iid, status, ex, note))
        gui.subprocess.Popen = _FakePopenApproxSkip
        app._run_worker(dest5)
        check("worker: fieldless exit-5 falls back to the help-table note",
              bool(notes4) and notes4[-1][3] == (
                  "Exit 5: approximation applied — the output STEP was "
                  "written but is not a fidelity pass; inspect it before "
                  "use"),
              repr(notes4[-1][3]) if notes4 else "no rows")

        # 3mf mode (feature/gui-3mf-to-stl): the worker hands the
        # destination DIRECTORY to convert_3mf.py and collects the
        # <stem>*.stl files it wrote (stem glob + mtime window); the
        # "If file exists" policy does not apply and stale outputs from
        # an earlier run of the same stem stay out.
        notes5 = []
        dest7 = work_dir / "dest7"
        dest7.mkdir()
        in_3mf = work_dir / "plate.3mf"
        in_3mf.write_bytes(b"PK\x03\x04 fake 3mf")
        # stale output from an "earlier run" of the same stem
        _stale = dest7 / "plate__stale_run.stl"
        _stale.write_bytes(b"stale")
        _old_ts = time.time() - 7200
        os.utime(_stale, (_old_ts, _old_ts))

        class _FakePopen3mf:
            returncode = 0

            def __init__(self, args, **kwargs):
                # the real converter writes its outputs during the run
                (dest7 / "plate.stl").write_bytes(b"solid a\nendsolid a\n")
                (dest7 / "plate__part01_Body.stl").write_bytes(
                    b"solid b\nendsolid b\n")

            def communicate(self):
                return "convert_3mf: wrote 2 part files\n", ""

        app._update_row = lambda iid, status, t, ok, ex, note: notes5.append(
            (iid, status, ex, note))
        _saved_mode_worker = app.mode_var.get()
        _saved_files_worker = app.files
        try:
            app.files = [in_3mf]
            app.mode_var.set("3mf")
            app.cmd_var.set(gui.DEFAULT_CMD_TEMPLATE_3MF)
            gui.subprocess.Popen = _FakePopen3mf
            app._run_worker(dest7)
            check("worker 3mf: OK row lists the converter's outputs",
                  bool(notes5) and notes5[-1][1] == "OK"
                  and notes5[-1][3] == "plate.stl, plate__part01_Body.stl",
                  repr(notes5[-1][:3]) if notes5 else "no rows")
            csvs7 = sorted(dest7.glob("conversion_report_*.csv"))
            check("worker 3mf: exactly one csv written",
                  len(csvs7) == 1, str(len(csvs7)))
            if csvs7:
                with csvs7[0].open(newline="", encoding="utf-8") as f:
                    rows7 = list(csv.DictReader(f))
                check("worker 3mf: csv output_file lists both parts",
                      bool(rows7)
                      and rows7[0]["output_file"] == (
                          str(dest7 / "plate.stl") + ", "
                          + str(dest7 / "plate__part01_Body.stl")),
                      repr(rows7[0]["output_file"]) if rows7 else "-")
                check("worker 3mf: csv output_bytes = sum of both parts",
                      bool(rows7)
                      and int(rows7[0]["output_bytes"]) == (
                          (dest7 / "plate.stl").stat().st_size
                          + (dest7 / "plate__part01_Body.stl").stat().st_size),
                      rows7[0]["output_bytes"] if rows7 else "-")
        finally:
            app.mode_var.set(_saved_mode_worker)
            app.files = _saved_files_worker

        # _write_reports direct: schema uniformity + unknown-key robustness
        dest3 = work_dir / "dest3"
        dest3.mkdir()
        fake_results = [{
            "input_file": "/a/b.stl", "output_file": "/a/b.step",
            "status": "SKIPPED", "duration_s": 0.0, "input_bytes": 10,
            "output_bytes": 0, "exit_code": None,
            "stderr_snippet": "Skipped due to existing file",
            "fidelity_summary": None, "fidelity_lines": "",
            "surprise_key": "must be ignored",
        }]
        paths = app._write_reports(dest3, "20261229_000000", fake_results)
        check("report: skipped-style record -> one csv, unknown key ignored",
              len(paths) == 1
              and paths[0].name == "conversion_report_20261229_000000.csv",
              str(paths))
        if paths:
            with paths[0].open(newline="", encoding="utf-8") as f:
                rows3 = list(csv.DictReader(f))
            check("report: None summary -> empty cell, row intact",
                  bool(rows3) and rows3[0]["fidelity_summary"] == ""
                  and rows3[0]["fidelity_lines"] == ""
                  and rows3[0]["status"] == "SKIPPED")
        app.write_reports_var.set(False)
        check("report: Options toggle off -> no files",
              app._write_reports(dest3, "20261229_999999", fake_results) == [])
    finally:
        app._update_row = orig_update_row
        gui.subprocess.Popen = orig_popen
        app.files = saved_files
        app.cmd_var.set(saved_cmd)
        app.write_reports_var.set(saved_wr)
finally:
    shutil.rmtree(work_dir, ignore_errors=True)

check("real gui_settings.json untouched by smoke",
      (gui.SETTINGS_PATH.read_bytes() if gui.SETTINGS_PATH.exists() else None)
      == REAL_SETTINGS_BYTES)

print()
if failures:
    print(f"GUI SMOKE: {len(failures)} FAILURE(S): {failures}")
    sys.exit(1)
print("GUI SMOKE: ALL CHECKS PASSED")
