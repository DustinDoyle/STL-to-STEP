"""On-screen smoke test for stl_to_step_gui (Dustin 2026-12-28 directive:
GUI help/Options menu + unit-of-measure handling). Builds the real window
on DISPLAY=:0, asserts the new controls exist, exercises _build_command
flag-append logic, then destroys without saving settings."""
import os
import sys
import tkinter as tk
from pathlib import Path

REPO = Path("/home/dustin/cadrev")
sys.path.insert(0, str(REPO))

os.environ.setdefault("DISPLAY", ":0")

from tkinter import ttk  # noqa: E402
import stl_to_step_gui as gui  # noqa: E402

failures = []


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
    # High->high), absent for Off; chamfer is RESERVED -> never a flag
    app.cmd_var.set("python main.py {input} {output}")
    app.units_var.set("")
    app.out_units_var.set("")
    for level, word in (("Low", "low"), ("Medium", "med"), ("High", "high")):
        app.fillet_simplify_var.set(True)
        app.fillet_level_var.set(level)
        cmd = app._build_command(dummy_in, dummy_out)
        check(f"fillet {level} appends --skip-fillets {word}",
              f"--skip-fillets {word}" in cmd, cmd)
        check(f"fillet {level} emits no chamfer flag", "chamfer" not in cmd.lower(), cmd)
    # the level word must be one main.py's --skip-fillets accepts
    from main import _SKIP_FILLET_WORDS  # noqa: E402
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
    check("chamfer enabled (reserved) still emits no flag",
          "chamfer" not in cmd.lower(), cmd)
    # no double-append when the template already carries the flag
    app.cmd_var.set("python main.py --skip-fillets {input} {output}")
    cmd = app._build_command(dummy_in, dummy_out)
    check("no double --skip-fillets when template has it",
          cmd.count("--skip-fillets") == 1, cmd)
    # reset to inert state before destroy (settings are not saved on direct
    # destroy, but keep widget state clean for the next run)
    app.fillet_simplify_var.set(False)
    app.fillet_level_var.set("Off")
    app.chamfer_simplify_var.set(False)
    app.chamfer_level_var.set("Off")

    # settings persistence keys are read at init (in_units/out_units validated)
    check("settings path is repo-local", gui.SETTINGS_PATH == REPO / "gui_settings.json")

    root.update()
finally:
    root.destroy()  # direct destroy: no WM close handler, settings untouched

print()
if failures:
    print(f"GUI SMOKE: {len(failures)} FAILURE(S): {failures}")
    sys.exit(1)
print("GUI SMOKE: ALL CHECKS PASSED")
