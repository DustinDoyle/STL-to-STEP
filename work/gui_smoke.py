"""On-screen smoke test for stl_to_step_gui (Dustin 2026-12-28 directive:
GUI help/Options menu + unit-of-measure handling; Dustin 2026-12-29:
folder memory). Builds the real window on DISPLAY=:0, asserts the new
controls exist, exercises _build_command flag-append logic, folder
memory (dialogs reopen in the last folder; working dir + destination
folder persist), then destroys without saving settings."""
import json
import os
import shutil
import sys
import tempfile
import tkinter as tk
from pathlib import Path

REPO = Path("/home/dustin/cadrev")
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
    # reset to inert state before destroy (settings are not saved on direct
    # destroy, but keep widget state clean for the next run)
    app.fillet_simplify_var.set(False)
    app.fillet_level_var.set("Off")
    app.chamfer_simplify_var.set(False)
    app.chamfer_level_var.set("Off")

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
        app._save_settings()
        saved = json.loads(gui.SETTINGS_PATH.read_text(encoding="utf-8"))
        check("_save_settings writes cwd", saved.get("cwd") == str(fake_dir),
              repr(saved.get("cwd")))
        check("_save_settings writes dest", saved.get("dest") == str(tmp_root),
              repr(saved.get("dest")))
        check("_save_settings writes last_folder", saved.get("last_folder") == str(REPO),
              repr(saved.get("last_folder")))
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
            {"cwd": str(dir_a), "dest": str(dir_b), "last_folder": str(dir_c)}),
            encoding="utf-8")
        app2 = gui.STLToSTEPGui(root2)
        root2.update_idletasks()
        check("restored cwd from settings", app2.cwd_var.get() == str(dir_a),
              app2.cwd_var.get())
        check("restored dest from settings", app2.dest_var.get() == str(dir_b),
              app2.dest_var.get())
        check("restored last_folder from settings", app2._last_dialog_dir == str(dir_c),
              repr(app2._last_dialog_dir))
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
    finally:
        root2.destroy()
finally:
    gui.SETTINGS_PATH = orig_settings_path
    shutil.rmtree(tmp_root, ignore_errors=True)

check("real gui_settings.json untouched by smoke",
      (gui.SETTINGS_PATH.read_bytes() if gui.SETTINGS_PATH.exists() else None)
      == REAL_SETTINGS_BYTES)

print()
if failures:
    print(f"GUI SMOKE: {len(failures)} FAILURE(S): {failures}")
    sys.exit(1)
print("GUI SMOKE: ALL CHECKS PASSED")
