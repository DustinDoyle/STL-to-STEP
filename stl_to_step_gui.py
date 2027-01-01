import csv
import glob
import json
import os
import re
import shlex
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

# -----------------------------------------------------------------------------
# DEFAULT CLI CONFIGURATION (Update to match your repo's exact entry point)
# Placeholders available: {input}, {output}, {units}, {tolerance}, {schema}, {extra}
# -----------------------------------------------------------------------------
DEFAULT_CMD_TEMPLATE = 'python main.py "{input}" "{output}"'

# Conversion mode radio (feature/gui-3mf-to-stl): "step" runs the main.py
# STL/STEP -> STEP reconstruction harness; "3mf" runs convert_3mf.py, which
# exports slicer .3mf projects as watertight .stl part files.  In 3mf mode
# {output} is the destination DIRECTORY -- convert_3mf names its outputs
# itself (<stem>.stl / <stem>__<name>.stl / <stem>__partNN_<name>.stl) --
# and the main.py-only controls (units, tolerance, schema, recovery,
# fillet/chamfer simplification, collision policy) are greyed out.
# Persisted via gui_settings.json key "mode".
CONVERSION_MODES = ("step", "3mf")
DEFAULT_CMD_TEMPLATE_3MF = 'python convert_3mf.py "{input}" -o "{output}"'

# UI preferences (batch-table column widths, folder memory) persisted
# here between runs, next to this script.  Git-ignored (see .gitignore).
# Folder memory (Dustin 2026-12-29): keys "cwd" (working dir), "dest"
# (destination folder) and "last_folder" (where the file/folder
# dialogs were last pointed; the dialogs reopen there next session).
SETTINGS_PATH = Path(__file__).resolve().parent / "gui_settings.json"
# "If file exists" collision policies (Dustin 2026-12-28: remembered
# between sessions via gui_settings.json key "collision_policy").
COLLISION_POLICIES = ("Ask", "Auto-increment", "Overwrite", "Skip")
# STL unit choices (Dustin 2026-12-28: STL is unitless by spec, so the
# unit must be declared; "" = pipeline default mm).  Persisted between
# sessions via gui_settings.json keys "in_units" / "out_units".
UNIT_CHOICES = ("", "mm", "cm", "inch", "ft", "m", "micron")
# Fillet/chamfer simplification aggressiveness (Dustin 2026-12-28:
# checkbox + Off/Low/Medium/High drop-down per feature, kept in sync).
# Fine-grained emission (Dustin 2026-12-29): the level maps to an
# explicit main.py --skip-fillets word (Low->low, Medium->med,
# High->high; the CLI accepts off|low|med|high and bare flag = low).
# High suppresses deeply integrated blends on top of med (Dustin's
# c49801c) and falls back to med if invalid or topology-changing.
# Chamfer simplification (Dustin's 6e56659 --skip-chamfers, 2026-12-29):
# same Off/Low/Medium/High control and level words (off|low|med|high,
# bare = low; the pipeline's med/high currently run as low until
# implemented).  Persisted via gui_settings.json keys
# "fillet_simplify"/"fillet_level"
# and "chamfer_simplify"/"chamfer_level".
SIMPLIFY_LEVELS = ("Off", "Low", "Medium", "High")
# GUI drop-down label -> main.py --skip-fillets LEVEL word.
FILLET_LEVEL_FLAGS = {"Low": "low", "Medium": "med", "High": "high"}
# GUI drop-down label -> main.py --skip-chamfers LEVEL word (Dustin's
# 6e56659; same word set as --skip-fillets, validated by
# main.extract_skip_chamfers against _SKIP_FILLET_WORDS).
CHAMFER_LEVEL_FLAGS = {"Low": "low", "Medium": "med", "High": "high"}

# Help dialog content (Dustin 2026-12-28: "useful info, or even
# placeholders for future info").  Keep sections short; the dialog is
# read-only + scrollable.  Future-info sections are marked explicitly.
# Recovery policy (Dustin's 4e52ca6 --recovery + aa88284 exit 5,
# 2026-12-29): what the pipeline does when the parametric
# reconstruction fails the gate.
# "parametric" (default) is the standard behavior: retain the
# best-effort output and exit 4.  "simple" applies analytic fallbacks
# (localized per-region edit on exit 4; whole-body section prisms on an
# exit-2 decline); an applied approximation exits 5 (APPROXIMATED) --
# inspect before use (the RESULT line names the kind; the fidelity
# check of the approximation itself may still pass).  If the
# parametric run succeeds, every mode still exits 0.
# "mix"/"best" are stubs: they log and fall back to parametric.
# Persisted via gui_settings.json key "recovery_mode".
RECOVERY_MODES = ("parametric", "simple", "mix", "best")

# Batch log behavior (Options menu): the shape of the conversion csv
# report written to the destination folder when "Write batch log
# files" is on.
#   "per-run"  one conversion_report_<YYYYMMDD_HHMMSS>.csv per batch
#              (the default; the historical behavior).
#   "daily"    append to conversion_report_<YYYYMMDD>.csv -- one
#              file per calendar day.
#   "append"   one continuous conversion_report.csv that grows
#              forever; once it reaches LOG_MAX_BYTES it rolls aside
#              to conversion_report.1.csv (replacing the previous
#              roll) and a fresh capped log starts.
# Persisted via gui_settings.json key "log_mode".
LOG_MODES = ("per-run", "daily", "append")
LOG_MAX_BYTES = 5 * 1024 * 1024

HELP_TEXT = """\
CADREV STL-to-STEP BATCH HARNESS — QUICK REFERENCE

WHAT THIS DOES
  Each queued file is converted by running main.py (Command template
  above) once, from the Working dir:
      input mesh/STEP -> segmentation (hinge/planes/primitives)
      -> parametric B-Rep reconstruction -> STEP export
      -> per-body fidelity gate (volume, topology, deviation).
  The fidelity gate compares the OUTPUT solids against the INPUT body
  and decides OK vs FIDELITY-rejected; the gate is honest, not tuned
  to pass.

CONVERSION MODES (mode radio)
  "STEP reconstruction (main.py)" is the standard harness above:
  every queued .stl/.step file runs main.py once and writes a .step.
  "3MF -> STL export (convert_3mf.py)" runs convert_3mf.py instead:
  each queued .3mf is exported as watertight .stl part files named
  <stem>.stl / <stem>__partNN_<name>.stl inside the Destination
  folder (the {output} placeholder is the destination directory).
  The 3MF carries its own unit, so the unit/recovery/fillet/chamfer
  drop-downs and the "If file exists" policy do not apply in this
  mode and are greyed out; Extra args still works (--merge-plate,
  --plate N, --center, --emit-manifest, --strict-watertight).
  Exit codes follow the converter's table: 0 = OK, 1 = error,
  2 = strict-watertight rejection or bad arguments.  The mode is
  remembered between sessions (gui_settings.json).

EXIT CODES (per file, column "exit")
  0  OK              converted and passed the fidelity gate
  1  ERROR            pipeline exception (see note column / traceback)
  2  DECLINED         shape declined (no reconstructable primitives)
  3  USAGE            bad arguments (missing input/dir, unknown unit,
                      empty or unsupported extension)
  4  FIDELITY_FAILED  output produced but failed the fidelity gate;
                      retained for inspection in the destination folder
                      (with --recovery=simple a failed/declined run may
                      instead exit 5 with an approximation -- see
                      RECOVERY POLICY below)
  5  APPROXIMATED     --recovery applied a non-parametric approximation
                      (region fill / pocket cut / whole-body prism);
                      the output STEP was written but is not a fidelity
                      pass -- inspect it before use (aa88284)

UNITS (Input units / Output units drop-downs)
  STL files carry NO unit metadata — the format is unitless by
  specification.  Declare the unit with the "Input units" drop-down (->
  main.py --units); default is mm, the slicer convention.  Accepted:
  mm, cm, inch, ft, m, micron (aliases: um, in).  .3mf files declare
  their own unit in the archive and .step files in the schema — those
  ignore the input drop-down (a note is printed).  "Output units"
  (-> --out-units) scales the reconstructed solid AFTER the fidelity
  gate, so verdicts stay mm-based and the written file's numbers are
  expressed in the chosen unit.

FILLET / CHAMFER SIMPLIFICATION
  "Ignore fillets" (checkbox + Off/Low/Medium/High) rebuilds the
  accepted reconstruction without simple fillets (main.py
  --skip-fillets <level>); holes, pockets, steps and chamfers are
  always kept, and a faithful pass keeps exit 0 because
  the extra deviation is intentional.  Low omits simple
  constant-radius edge fillets on prismatic and revolved parts.
  Medium additionally sharpens contour-baked outer corner rounds and
  mesh-axis revolved profile fillet arcs.  High additionally
  suppresses deeply integrated blends (tubular-joint gusset
  fillets/washouts and gusset edge rounds, parallel-edge 90 deg
  shoulder rounds, line-to-arc revolved fillet blends), falling back
  to Medium if invalid or topology-changing.  "Ignore chamfers"
  (main.py --skip-chamfers <level>; Dustin's 6e56659) removes simple
  convex edge chamfer strips and conical rim chamfers -- its
  Medium/High currently run as Low until implemented.  Countersinks,
  concave chamfers, cones, tapers, wedges and fillets are kept by
  both.  All choices are remembered between sessions
  (gui_settings.json).

RECOVERY POLICY
  The "Recovery policy" drop-down sets main.py --recovery
  (Dustin's 4e52ca6): what the pipeline does when the parametric
  reconstruction fails.  parametric (default) is the standard run --
  a fidelity-gate failure retains the best-effort output and exits 4.
  simple adds analytic fallbacks: on exit 4 the disagreeing fidelity
  samples are localized to one region and edited analytically (region
  fill / pocket cut), and on an exit-2 decline a closed STL/3MF body
  is approximated with whole-body section prisms.  When one of those
  applies, the run exits 5 (APPROXIMATED): the approximation is what
  was written, NOT a fidelity pass -- the RESULT line names the kind,
  the before/after metrics are logged, and the fidelity check of the
  approximation itself may still pass, so inspect the STEP before use.
  If the parametric run succeeds, every mode still exits 0.
  mix/best are stubs: they log and run parametric.  The choice is
  remembered between sessions (gui_settings.json).

FILE NAMES & PATHS
  Names with spaces, unicode, shell metacharacters, apostrophes or
  case-variant extensions are handled: the pipeline never spawns a
  shell (list-args + os.path only).  A file whose name starts with a
  dash needs the POSIX "--" separator on the command line; the GUI's
  queue never produces that case.  The output directory must exist
  (a missing one is a clean USAGE error, not a silent decline).
  Add Files / Browse dialogs reopen in the folder they were last
  pointed at, and the Working dir + Destination folder entries are
  restored on next start (gui_settings.json).

BATCH REPORTS & COLLISION POLICY
  "If file exists" picks the collision policy (Ask / Auto-increment /
  Overwrite / Skip); both it and the unit choices are remembered
  between sessions (gui_settings.json).  Options menu: "Write batch
  log files" toggles the csv report in the destination folder (the
  on-screen table is unaffected).  "Log behavior" picks the report's
  shape: Per run (one timestamped conversion_report file per batch,
  the default), Per day (append to conversion_report_YYYYMMDD.csv) or
  Continuous (one conversion_report.csv that appends forever, rolling
  to conversion_report.1.csv once it reaches 5 MB).  For a
  fidelity-gate failure (exit 4) the csv's fidelity_summary column
  carries a one-line digest (volume error, deviation vs. limit,
  topology, body-count mismatch, volume deficit) and fidelity_lines
  keeps the raw fidelity stdout lines.

--- FUTURE / PLACEHOLDER SECTIONS (not implemented yet) ---
  * Unit auto-detection heuristics (bbox plausibility vs. typical
    part sizes) — placeholder; explicit declaration is the honest
    default for now.
  * Batch profiles (save/load named argument sets) — placeholder.
  * Parallel conversion workers — placeholder.
"""


def unique_output_path(dest_dir: Path, stem: str, suffix: str = ".step") -> Path:
    candidate = dest_dir / f"{stem}{suffix}"
    counter = 1
    while candidate.exists():
        candidate = dest_dir / f"{stem}_{counter:03d}{suffix}"
        counter += 1
    return candidate


def batch_report_path(dest_dir: Path, stamp: str, mode: str) -> Path:
    """Destination csv path for the batch report under log-behavior `mode`
    (one of LOG_MODES; unknown modes fall back to "per-run").  `stamp` is
    the batch timestamp YYYYMMDD_HHMMSS."""
    if mode == "daily":
        base = dest_dir / f"conversion_report_{stamp[:8]}"
    elif mode == "append":
        base = dest_dir / "conversion_report"
    else:
        base = dest_dir / f"conversion_report_{stamp}"
    return base.with_suffix(".csv")


def build_command(template, in_path, out_path, *, mode="step", units="",
                  out_units="", tolerance="", schema="", recovery="",
                  extra="", fillet_simplify=False, fillet_level="Off",
                  chamfer_simplify=False, chamfer_level="Off"):
    """Expand the command template and append the CLI flags the GUI
    controls when the template does not already carry them.  Pure +
    module-level so tests can exercise it without Tk (same design as
    decimate_gui.build_command).

    mode="step" (main.py harness): --units/--out-units/--skip-fillets/
    --skip-chamfers/--recovery are appended from the GUI controls when
    the template has no placeholder for them; {tolerance}/{schema} are
    placeholder-only (main.py accepts but ignores them).
    mode="3mf" (convert_3mf.py): the main.py-only flags are never
    appended -- convert_3mf has no --units/--out-units/--skip-fillets/
    --skip-chamfers/--recovery options (it normalizes units from the
    3MF archive itself).  Extra args stays available in both modes
    (--merge-plate, --plate N, --center, --emit-manifest,
    --strict-watertight).  In 3mf mode out_path is the destination
    DIRECTORY the converter writes its <stem>*.stl outputs into.
    """
    tmpl = (template or "").strip() or (
        DEFAULT_CMD_TEMPLATE_3MF if mode == "3mf" else DEFAULT_CMD_TEMPLATE)
    cmd = tmpl.format(
        input=str(in_path),
        output=str(out_path),
        units=(units or "").strip(),
        tolerance=(tolerance or "").strip(),
        schema=(schema or "").strip(),
        out_units=(out_units or "").strip(),
        recovery=(recovery or "").strip(),
        extra=(extra or "").strip(),
    )
    # If placeholders weren't used in the template, append extra args cleanly
    extra = (extra or "").strip()
    if extra and "{extra}" not in tmpl:
        cmd = f"{cmd} {extra}"
    if mode == "3mf":
        # convert_3mf.py implements none of the main.py-only flags below;
        # emitting them would make the converter exit 2 (argparse).
        return cmd
    # Units: the drop-downs are the primary control (Dustin 2026-12-28);
    # append the flags when the template has no placeholder for them.
    units = (units or "").strip()
    if units and "{units}" not in tmpl:
        cmd = f"{cmd} --units {units}"
    out_units = (out_units or "").strip()
    if out_units and "{out_units}" not in tmpl:
        cmd = f"{cmd} --out-units {out_units}"
    # Fillet/chamfer simplification (Dustin 2026-12-28; fine-grained
    # level emission 2026-12-29).  The drop-down level maps to an
    # explicit main.py word (Low->low, Medium->med, High->high; High
    # suppresses deeply integrated blends on top of med with med
    # fallback, c49801c).  The flags are skipped when the template
    # already carries them.  Chamfer emission uses Dustin's 6e56659
    # --skip-chamfers (same word set; its med/high currently run as
    # low until implemented).
    if fillet_simplify and (fillet_level or "Off") != "Off":
        if "--skip-fillets" not in cmd:
            level = FILLET_LEVEL_FLAGS.get(fillet_level, "low")
            cmd = f"{cmd} --skip-fillets {level}"
    if chamfer_simplify and (chamfer_level or "Off") != "Off":
        if "--skip-chamfers" not in cmd:
            level = CHAMFER_LEVEL_FLAGS.get(chamfer_level, "low")
            cmd = f"{cmd} --skip-chamfers {level}"
    # Recovery policy (Dustin's 4e52ca6 --recovery, 2026-12-29):
    # appended only when the mode differs from the pipeline default
    # ("parametric" is main.py's default, so the standard command
    # line stays clean); skipped when the template already carries
    # the flag (same guard as --skip-fillets/--skip-chamfers).
    recovery = (recovery or "").strip()
    if recovery and recovery != "parametric" and "{recovery}" not in tmpl:
        if "--recovery" not in cmd:
            cmd = f"{cmd} --recovery {recovery}"
    return cmd


def collect_converted_outputs(dest_dir, stem, since_wall):
    """The STL files convert_3mf.py wrote for input `stem` into
    `dest_dir` since unix timestamp `since_wall` (the per-file batch
    start).  The converter names its outputs <stem>.stl,
    <stem>__<name>.stl or <stem>__partNN_<name>.stl, so a stem glob
    plus an mtime window picks out just this conversion's outputs
    (stale outputs from an earlier run of the same stem are older).
    glob.escape keeps pathological stems (e.g. "we[ird]") from being
    read as glob character classes.  A 1-second slack covers coarse
    filesystem timestamp granularity.  Returns a sorted list of Paths
    (empty when nothing was written)."""
    pattern = str(Path(dest_dir) / (glob.escape(str(stem)) + "*.stl"))
    slack = 1.0
    found = []
    for candidate in glob.glob(pattern):
        try:
            p = Path(candidate)
            if p.is_file() and p.stat().st_mtime >= since_wall - slack:
                found.append(p)
        except OSError:
            continue
    return sorted(found)


# Plain-English explanations of the conversion tools' exit codes, shown in
# the batch table's "Output / Error Snippet" column (Dustin 2026-12-28:
# the column itself should explain the error type — no tooltip needed).
# Exit-code semantics are tool-specific, so the command template picks the
# table: main.py uses 1=error, 2=declined, 3=usage, 4=fidelity-gate,
# 5=approximated;
# convert_3mf.py uses 1=error, 2=strict-watertight failure (argparse also
# exits 2 on bad flags).
_MAIN_PY_EXIT_HELP = {
    1: "conversion failed (generic error)",
    2: ("input DECLINED — the pipeline could not reconstruct a solid "
        "from this input; no output was written"),
    3: "usage error — bad arguments (input path/extension or command template)",
    4: ("fidelity gate failure — the reconstructed STEP did not match the "
        "input within tolerance (volume/topology/deviation)"),
    5: ("approximation applied — the output STEP was written but is not a "
        "fidelity pass; inspect it before use"),
}
_CONVERT_3MF_EXIT_HELP = {
    1: "conversion failed (generic error)",
    2: ("rejected — strict watertight check failed (a part is not "
        "watertight), or bad CLI arguments (argparse also uses exit 2)"),
}


def explain_exit_code(code, template, stdout=None):
    """Plain-English explanation of a non-zero exit code, or None when the
    code is 0/None (nothing to explain).  `template` is the GUI's command
    template string; it selects the tool-specific code table."""
    if not code:
        return None
    if "convert_3mf" in (template or "").lower():
        table = _CONVERT_3MF_EXIT_HELP
    else:
        table = _MAIN_PY_EXIT_HELP
    expl = table.get(code)
    if code == 2 and table is _MAIN_PY_EXIT_HELP and stdout:
        declined = [line.strip() for line in stdout.splitlines()
                    if line.strip().startswith("DECLINED:")]
        if any(line.endswith("3MF carries no triangles") for line in declined):
            expl = ("input DECLINED — the 3MF carries no triangles "
                    "(nothing to convert); no output was written")
        elif any("no cylindrical or plane patches" in line for line in declined):
            expl = ("input DECLINED — no cylindrical or plane patches were "
                    "detected, so no solid could be reconstructed; "
                    "no output was written")
    if expl is None:
        if code < 0:
            return ("the conversion command could not be started, "
                    "or was terminated (exception/signal)")
        expl = f"conversion command failed (exit code {code})"
    return f"Exit {code}: {expl}"


# -----------------------------------------------------------------------------
# Exit-4 (fidelity gate) diagnostics
#
# fidelity.check() prints rich per-body numbers to main.py's stdout (volume
# in->out + error %, Euler/genus/topology, deviation max vs limit, body-count
# mismatch, unmatched/extra solids, unfilled-volume deficit) and main.py's
# RESULT line.  The GUI captures that stdout but used to discard it, so an
# exit 4 only showed a generic message.  fidelity_summary() turns the block
# into a one-line human summary for the batch Note column and the CSV report
# (Dustin 2026-12-29; work/PLAN_exit4_useful.md Layers 1-2).  Parsing is
# best-effort: format drift makes it return None and the caller falls back to
# its generic exit-code message, so the GUI can never crash on pipeline
# output.  Patterns mirror run_local_tests.py's RESULT_RE / "deviation max=".
# Numeric fields use \S+ rather than [\d.]+ so pathological "inf"/"nan"
# renderings (fidelity.py formats volumes/deviations with :.4f, but verr can
# be inf for zero-volume inputs) still parse; _fidelity_fnum sorts those last.
_FIDELITY_BODY_RE = re.compile(
    r"fidelity: body (\d+) -> solid (\d+): (FAIL|PASS) "
    r"volume=(\S+) -> (\S+) mm3 \(error ([^%)]+)%\) "
    r"Euler=(-?\d+) -> (-?\d+) genus=(\S+) -> (\S+) "
    r"topology=(\w+) deviation max=(\S+) mm "
    r"\(in->out \S+, out->in \S+, limit (\S+)\)")
_FIDELITY_HEADER_RE = re.compile(r"fidelity: input bodies=(\d+) output solids=(\d+)")
_FIDELITY_UNMATCHED_RE = re.compile(r"fidelity body \d+: no matching output solid")
_FIDELITY_EXTRA_RE = re.compile(r"fidelity solid \d+: extra output solid")
_FIDELITY_UNFILLED_RE = re.compile(
    r"WARNING: unfilled volume \([^)]*\): ([\d.]+) mm3 \(([\d.]+)% of input\)")
# Layer 3 (work/PLAN_exit4_useful.md): machine-readable exit-4 reasons.
# Implemented pipeline-side in ae40eb2: fidelity.check(..., collector=None)
# records reason tokens and the main-path RESULT line (Dustin's ae40eb2
# emitter — main.py's final RESULT block) ends with
# " reason=token[,token...]" (e.g. reason=volume,deviation;
# token set: count/deviation/empty/manifold/topology/volume, see
# tests/test_fidelity_reasons.py).  The GUI prefers this token for the
# Note/CSV summary and keeps the prose parse as fallback for the Phase-2
# paths that carry no token yet (the spheroid-declined emitter and the
# collector-less --skip-fillets/--skip-chamfers checks) and for format
# drift.  Anchored to the RESULT line so a stray
# "reason=" elsewhere can't leak in.
_FIDELITY_REASON_RE = re.compile(
    r"RESULT: FIDELITY_FAILED\b.*\breason=([a-z0-9_]+(?:,[a-z0-9_]+)*)")


def _fidelity_fnum(text):
    """float for a fidelity number field; 'inf'/'nan'/garbage -> +inf (sorts
    last in worst-of comparisons instead of corrupting them)."""
    try:
        v = float(text)
    except ValueError:
        return float("inf")
    if v != v or v == float("inf") or v == float("-inf"):
        return float("inf")
    return v


def fidelity_summary(stdout_text):
    """One-line summary of a fidelity gate failure parsed from main.py stdout,
    or None when there is nothing notable / nothing parseable.

    Priority:
      0. Layer-3 "reason=" token on the RESULT line (machine-readable, e.g.
         reason=volume,deviation — pipeline-side in ae40eb2, the main-path
         RESULT emitter) — when present it is prefixed to the summary as
         "[volume,deviation] ..." so the Note/CSV leads with the pipeline's
         own diagnosis.  Prose facts below are still parsed and kept as
         detail (and remain the sole source on Phase-2 paths whose emitter
         carries no token yet: the spheroid-declined emitter and the
         collector-less skip-checks).
      1. exit-4 marker line (main.py: "RESULT: FIDELITY_FAILED ...
         volume=...") + the per-body fidelity lines above it — this is the
         failure Dustin wants explained in the batch Note / CSV.
      2. fidelity PASS/FAIL block (fidelity.py lines) even on success —
         the CSV keeps the actual deviation/volume numbers for QA.
    Returns None for clean passes and unparseable output; the caller then
    keeps its generic exit-code message (Note) or an empty CSV cell.
    """
    if not stdout_text:
        return None
    # "FIDELITY_FAILED" also counts as fidelity-shaped: a RESULT-only line
    # (no fidelity block) still carries a Layer-3 reason= token worth
    # reporting instead of dropping to the generic message.
    if "fidelity" not in stdout_text and "FIDELITY_FAILED" not in stdout_text:
        return None
    try:
        bodies, header = [], None
        unmatched = extra = 0
        unfilled, skip_ctx, reason = None, False, None
        for line in stdout_text.splitlines():
            m = _FIDELITY_BODY_RE.search(line)
            if m:
                bodies.append({
                    "idx": int(m.group(1)), "status": m.group(3),
                    "vol_in": float(m.group(4)), "vol_out": float(m.group(5)),
                    "vol_err": m.group(6),
                    "euler_in": int(m.group(7)), "euler_out": int(m.group(8)),
                    "topo": m.group(11), "dev": m.group(12),
                    "dev_limit": m.group(13),
                })
                continue
            hm = _FIDELITY_HEADER_RE.search(line)
            if hm:
                header = (int(hm.group(1)), int(hm.group(2)))
                continue
            if _FIDELITY_UNMATCHED_RE.search(line):
                unmatched += 1
                continue
            if _FIDELITY_EXTRA_RE.search(line):
                extra += 1
                continue
            um = _FIDELITY_UNFILLED_RE.search(line)
            if um:
                unfilled = (float(um.group(1)), float(um.group(2)))
                continue
            # --skip-fillets/--skip-chamfers context: main.py prints
            # "...deviation at omitted fillets/chamfers is intentional"
            # (main.py's _apply_skip_fillets/_apply_skip_chamfers) whenever
            # the fidelity check runs on a
            # skipped-simplification build — the marker for "this deviation
            # is intentional", on both exit-0 and exit-4 runs.
            if "deviation at omitted" in line:
                skip_ctx = True
            # Layer-3 machine-readable reason token (trailing " reason=..."
            # on the RESULT line); prose facts above remain the detail.
            rm = _FIDELITY_REASON_RE.search(line)
            if rm:
                reason = rm.group(1)
        if not bodies and header is None and unfilled is None \
                and not unmatched and not extra and not reason:
            return None
        parts = []
        if header and header[0] != header[1]:
            parts.append(f"body count mismatch (input {header[0]} -> "
                         f"output {header[1]})")
        failed = [b for b in bodies if b["status"] == "FAIL"]
        if failed:
            if len(failed) > 1:
                worst = max(failed, key=lambda b: (_fidelity_fnum(b["dev"]),
                                                   _fidelity_fnum(b["vol_err"])))
                head = (f"{len(failed)}/{len(bodies)} bodies failed; worst "
                        f"(body {worst['idx']}): ")
            else:
                worst, head = failed[0], ""
            seg = [f"volume {worst['vol_err']}% "
                   f"({worst['vol_in']:,.2f} -> {worst['vol_out']:,.2f} mm3)"]
            if _fidelity_fnum(worst["dev"]) > _fidelity_fnum(worst["dev_limit"]):
                seg.append(f"deviation {worst['dev']} mm > "
                           f"{worst['dev_limit']} mm limit")
            if worst["topo"] != "match":
                seg.append(f"topology mismatch (Euler {worst['euler_in']} -> "
                           f"{worst['euler_out']})")
            parts.append(head + ", ".join(seg))
        if unmatched:
            parts.append(f"{unmatched} input bod"
                         f"{'y' if unmatched == 1 else 'ies'} without a "
                         f"matching solid")
        if extra:
            parts.append(f"{extra} extra output solid"
                         f"{'s' if extra != 1 else ''}")
        if unfilled:
            parts.append(f"net volume deficit {unfilled[0]:,.2f} mm3 "
                         f"({unfilled[1]:.2f}% of input)")
        if not parts:
            # every parsed body passed -> clean run, nothing notable; a
            # Layer-3 token with no prose facts still gets reported
            return f"[{reason}]" if reason else None
        summary = "; ".join(parts)
        if skip_ctx and failed:
            summary = "intentional simplification deviation: " + summary
        if reason:
            summary = f"[{reason}] " + summary
        return summary
    except Exception:
        return None


# Fidelity-related stdout lines kept verbatim in the batch report CSV
# (per-body numbers, warnings, the RESULT line, and --skip context lines).
_FIDELITY_LINE_PREFIXES = ("fidelity:", "WARNING: fidelity", "RESULT:",
                           "main: --skip", "main: NOTE:")


def fidelity_lines(stdout_text, cap=2000):
    """Join fidelity-related stdout lines with " | " (one flat, greppable
    line for the CSV cell), capped at ~cap chars; "" when there are none.

    Raw context complementing fidelity_summary(): per-body PASS lines on
    clean runs (useful QA volume data), WARNING lines, main.py's RESULT
    line, --skip-fillets/--skip-chamfers context lines, and the exit-5
    NOTE line (aa88284: "main: NOTE: exit 5 — ..." with the gate verdict
    on the applied approximation).
    """
    if not stdout_text:
        return ""
    picked = [ln.strip() for ln in stdout_text.splitlines()
              if ln.strip().startswith(_FIDELITY_LINE_PREFIXES)]
    if not picked:
        return ""
    return " | ".join(picked)[:cap]


_APPROX_RESULT_RE = re.compile(r"^RESULT: APPROXIMATED exit=5\b(.*)$", re.M)


def approx_summary(stdout_text):
    """Machine-readable fields of the last RESULT: APPROXIMATED line
    (Dustin's aa88284, --recovery exit 5), e.g. "recovery=simple,
    kind=localized" / "... kind=prism"; "" when the line is absent or
    carries no fields (the --skip-fillets/--skip-chamfers emitters omit
    recovery=/kind=), so the caller falls back to the exit-help table.
    The CSV's fidelity_lines keeps the full raw line either way.
    """
    if not stdout_text:
        return ""
    last = None
    for m in _APPROX_RESULT_RE.finditer(stdout_text):
        last = m
    if not last:
        return ""
    parts = []
    for key in ("recovery", "kind"):
        m = re.search(rf"\b{key}=(\S+)", last.group(1))
        if m:
            parts.append(f"{key}={m.group(1)}")
    return ", ".join(parts)


# Dustin's aa88284 NOTE line (recovery.py _report_approximation) states the
# verdict of the approximation's own fidelity check in prose; these three
# phrases are its complete, mutually exclusive set.
_APPROX_GATE_PHRASES = (
    ("the fidelity check of the approximation passed", "passed"),
    ("the fidelity gate was NOT passed", "failed"),
    ("the fidelity gate result is unavailable", "unavailable"),
)


def gate_verdict(stdout_text):
    """Verdict of the approximation's own fidelity check, parsed from the
    one-shot "main: NOTE: exit 5 — ..." line Dustin's aa88284 emits.
    Returns "passed" / "failed" / "unavailable" (check disabled or raised),
    or "" when no NOTE line is present (truncated stdout, non-recovery
    run).  The full per-body numbers live in fidelity_lines (CSV); this
    feeds the Note column's exit-5 suffix (Dustin 2026-12-29)."""
    if not stdout_text:
        return ""
    for phrase, verdict in _APPROX_GATE_PHRASES:
        if phrase in stdout_text:
            return verdict
    return ""


def _clip_middle(text, limit=140):
    """Truncate text mid-string with "…" so both the head (worst body's
    numbers) and the tail (context) stay visible; unchanged if it fits.
    Used for the batch-table Note column; the CSV report keeps full text."""
    if len(text) <= limit:
        return text
    keep = limit - 1  # room for the ellipsis itself
    head = keep // 2
    return text[:head] + "…" + text[-(keep - head):]


def _fmt_min_sec(seconds):
    """Duration as m:ss.00 for the batch-table Time column (Dustin
    2026-12-30): minutes unpadded, seconds zero-padded to two digits with
    hundredths — 65.23 -> '1:05.23', 5.2 -> '0:05.20', 3661.5 -> '61:01.50'.
    Rounds to hundredths FIRST so 59.999 rolls over to '1:00.00', not '0:60.00'."""
    total_cs = int(round(max(0.0, float(seconds)) * 100))  # hundredths of a second
    minutes, rest = divmod(total_cs, 6000)
    return f"{minutes}:{rest // 100:02d}.{rest % 100:02d}"


# -----------------------------------------------------------------------------
# WSL / pasted-path intake helpers
#
# Under WSL2/WSLg, the text clipboard is bridged between Windows and Linux,
# so paths copied in Explorer can be pasted here.
# -----------------------------------------------------------------------------
MESH_SUFFIXES = {".stl", ".step", ".stp", ".3mf"}
_WIN_DRIVE_RE = re.compile(r"^([A-Za-z]):[\\/](.*)$", re.DOTALL)


def win_to_posix_path(win_path: str) -> str:
    """Translate a Windows path (C:\\dir\\file.stl or C:/dir/file.stl) to its
    WSL mount (/mnt/c/dir/file.stl).  Anything else passes through unchanged
    (POSIX paths, UNC \\\\server\\share — the latter only resolves if mounted).
    """
    m = _WIN_DRIVE_RE.match(win_path.strip())
    if not m:
        return win_path
    drive, rest = m.group(1).lower(), m.group(2)
    return f"/mnt/{drive}/{rest.replace(chr(92), '/')}"


def parse_pasted_paths(text: str) -> list[Path]:
    """Parse pasted text into filesystem paths.

    Accepts the shapes Windows produces: Explorer "Copy as path" (one
    quoted path per line), address-bar copies (semicolon-separated), and
    plain POSIX paths.  Duplicate and empty entries are ignored; existence
    checking is left to the caller (the queue insert does that).
    """
    if not text:
        return []
    out: list[Path] = []
    seen: set[str] = set()
    for chunk in re.split(r"[\r\n;]+", text):
        chunk = chunk.strip()
        # strip one layer of matching quotes ("Copy as path" quotes each path)
        if len(chunk) >= 2 and chunk[0] == chunk[-1] and chunk[0] in "\"'":
            chunk = chunk[1:-1].strip()
        if not chunk:
            continue
        p = Path(os.path.expanduser(win_to_posix_path(chunk)))
        if str(p) not in seen:
            seen.add(str(p))
            out.append(p)
    return out


class ToolTip:
    """Hover tooltip (tkinter has no native one).

    Shows `text` below the widget after `delay` ms; hides on mouse-leave
    or click.  Bindings use add="+" so existing widget bindings survive.
    """

    def __init__(self, widget, text, delay=550):
        self.widget = widget
        self.text = text
        self.delay = delay
        self._after_id = None
        self._tip = None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")

    def _schedule(self, _event=None):
        self._cancel()
        self._after_id = self.widget.after(self.delay, self._show)

    def _cancel(self):
        if self._after_id is not None:
            self.widget.after_cancel(self._after_id)
            self._after_id = None

    def _show(self):
        self._after_id = None
        if self._tip is not None:
            return
        x = self.widget.winfo_rootx() + 10
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 6
        tip = tk.Toplevel(self.widget)
        tip.wm_overrideredirect(True)
        try:
            tip.wm_attributes("-topmost", True)
        except tk.TclError:
            pass
        tip.wm_geometry(f"+{x}+{y}")
        ttk.Label(tip, text=self.text, relief="solid", borderwidth=1,
                  padding=(6, 3), justify="left", wraplength=420).pack()
        self._tip = tip

    def _hide(self, _event=None):
        self._cancel()
        if self._tip is not None:
            self._tip.destroy()
            self._tip = None


class STLToSTEPGui:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("STL-to-STEP Batch Test Harness (Windows 11)")
        self.root.geometry("1080x700")
        self.root.minsize(820, 580)

        self.files: list[Path] = []
        self.stop_event = threading.Event()
        self.active_proc: subprocess.Popen | None = None
        self.worker_thread: threading.Thread | None = None

        # Folder memory (Dustin 2026-12-29): the folder the file/folder
        # dialogs pointed at when the app was closed; restored here,
        # updated by _add_files/_browse_* and persisted on close.
        last_folder = self._load_settings().get("last_folder", "")
        self._last_dialog_dir = last_folder if isinstance(last_folder, str) else ""

        self._build_ui()

    def _build_ui(self):
        pad = {"padx": 8, "pady": 4}

        # --- Conversion Mode (feature/gui-3mf-to-stl) ---
        # "step" = the main.py STL/STEP -> STEP reconstruction harness;
        # "3mf" = convert_3mf.py slicer-project -> watertight .stl part
        # export.  Switching modes swaps the command template (when it
        # still carries the other mode's default) and greys out the
        # main.py-only controls; the mode persists via the "mode" key of
        # gui_settings.json.
        mode_frame = ttk.LabelFrame(self.root, text="Conversion Mode")
        mode_frame.pack(fill="x", **pad)
        saved_mode = self._load_settings().get("mode", "step")
        if saved_mode not in CONVERSION_MODES:
            saved_mode = "step"
        self.mode_var = tk.StringVar(value=saved_mode)
        for col, (mode_val, mode_label) in enumerate((
                ("step", "STEP reconstruction (main.py)"),
                ("3mf", "3MF -> STL export (convert_3mf.py)"))):
            ttk.Radiobutton(mode_frame, text=mode_label, value=mode_val,
                            variable=self.mode_var,
                            command=self._apply_mode_ui).grid(
                row=0, column=col, sticky="w", padx=6, pady=4)
        ToolTip(mode_frame,
                "Which converter \"Run Batch\" drives, one file per run.\n"
                "STEP reconstruction queues .stl/.step through main.py\n"
                "(parametric B-Rep + fidelity gate, one .step per file).\n"
                "3MF export queues .3mf slicer projects through\n"
                "convert_3mf.py (watertight .stl part files written into\n"
                "the Destination folder; the units/recovery/fillet/"
                "chamfer controls\nand the file-exists policy are\n"
                "main.py-only and grey out in this mode).  Extra args\n"
                "still work in both modes (--merge-plate, --plate N,\n"
                "--center, --emit-manifest, --strict-watertight for 3mf).")

        # --- CLI Configuration ---
        cfg_frame = ttk.LabelFrame(self.root, text="CLI Command Configuration")
        cfg_frame.pack(fill="x", **pad)

        ttk.Label(cfg_frame, text="Command template:").grid(row=0, column=0, sticky="w", padx=6, pady=4)
        self.cmd_var = tk.StringVar(value=DEFAULT_CMD_TEMPLATE)
        self.cmd_entry = ttk.Entry(cfg_frame, textvariable=self.cmd_var)
        self.cmd_entry.grid(row=0, column=1, columnspan=5, sticky="ew", padx=6, pady=4)
        ToolTip(self.cmd_entry,
                "Command run once per queued file, from the Working dir.\n"
                "Placeholders: {input} {output} {units} {tolerance} "
                "{schema} {extra} {out_units} {recovery}\n"
                "{units} fills main.py --units; the Input units / Output units\n"
                "drop-downs also append --units/--out-units automatically\n"
                "when the template has no such placeholder.  The Recovery\n"
                "policy drop-down likewise appends --recovery when the mode is\n"
                "not the pipeline default (parametric).  {tolerance}/{schema}\n"
                "are still reserved (main.py accepts, ignores).\n"
                "In 3mf mode the template is convert_3mf.py's and {output}\n"
                "is the Destination folder (the converter names its .stl\n"
                "outputs itself); the main.py-only flags are never appended.")

        ttk.Label(cfg_frame, text="Working dir (main.py folder):").grid(row=1, column=0, sticky="w", padx=6, pady=4)
        # Default to the folder this script lives in (= repo root, where
        # main.py is), not wherever python happened to be launched from;
        # remembered between sessions via gui_settings.json key "cwd"
        # (Dustin 2026-12-29).
        self.cwd_var = tk.StringVar(value=self._saved_dir(
            "cwd", str(Path(__file__).resolve().parent)))
        self.cwd_entry = ttk.Entry(cfg_frame, textvariable=self.cwd_var)
        self.cwd_entry.grid(row=1, column=1, columnspan=4, sticky="ew", padx=6, pady=4)
        ttk.Button(cfg_frame, text="Browse…", command=self._browse_cwd).grid(row=1, column=5, padx=6, pady=4)
        ToolTip(self.cwd_entry,
                "The folder the batch command runs in.\n"
                "Point this at the cadrev repo folder — the one containing\n"
                "main.py.  Defaults to this script's own folder.")

        # Optional flags
        ttk.Label(cfg_frame, text="Input units:").grid(row=2, column=0, sticky="w", padx=6, pady=4)
        # Remembered between sessions via gui_settings.json (Dustin
        # 2026-12-28); "" = pipeline default (mm).
        saved_in_units = self._load_settings().get("in_units", "")
        if saved_in_units not in UNIT_CHOICES:
            saved_in_units = ""
        self.units_var = tk.StringVar(value=saved_in_units)
        self.units_box = ttk.Combobox(cfg_frame, textvariable=self.units_var,
                                      values=list(UNIT_CHOICES),
                                      state="readonly", width=10)
        self.units_box.grid(row=2, column=1, sticky="w", padx=6, pady=4)
        ToolTip(self.units_box, "STL is unitless by specification -- declare\n"
                "what the numbers mean: --units (default mm).\n"
                "3MF files carry their own unit; STEP files declare one\n"
                "in the schema (those ignore this choice).")

        ttk.Label(cfg_frame, text="Tolerance:").grid(row=2, column=2, sticky="e", padx=6, pady=4)
        self.tol_var = tk.StringVar(value="")
        self.tol_entry = ttk.Entry(cfg_frame, textvariable=self.tol_var, width=10)
        self.tol_entry.grid(row=2, column=3, sticky="w", padx=6, pady=4)
        ToolTip(self.tol_entry, "Reserved: main.py accepts --tolerance but ignores it for now.")

        ttk.Label(cfg_frame, text="STEP Schema:").grid(row=2, column=4, sticky="e", padx=6, pady=4)
        self.schema_var = tk.StringVar(value="")
        self.schema_box = ttk.Combobox(cfg_frame, textvariable=self.schema_var,
                                       values=["", "AP203", "AP214", "AP242"], width=10)
        self.schema_box.grid(row=2, column=5, sticky="w", padx=6, pady=4)
        ToolTip(self.schema_box, "Reserved: main.py accepts --schema but ignores it for now.")

        ttk.Label(cfg_frame, text="Extra args:").grid(row=3, column=0, sticky="w", padx=6, pady=4)
        self.extra_var = tk.StringVar(value="")
        self.extra_entry = ttk.Entry(cfg_frame, textvariable=self.extra_var)
        self.extra_entry.grid(row=3, column=1, columnspan=5, sticky="ew", padx=6, pady=4)
        ToolTip(self.extra_entry,
                "Free text appended to every command (or substituted for\n"
                "{extra} when the template uses it).  e.g. --min-fam 20")

        # Output units (Dustin 2026-12-28: "vice versa" direction --
        # mm -> cm / inch).  main.py --out-units scales the reconstructed
        # solid AFTER the fidelity gate, so verdicts stay mm-based.
        ttk.Label(cfg_frame, text="Output units:").grid(row=4, column=0, sticky="w", padx=6, pady=4)
        saved_out_units = self._load_settings().get("out_units", "")
        if saved_out_units not in UNIT_CHOICES:
            saved_out_units = ""
        self.out_units_var = tk.StringVar(value=saved_out_units)
        self.out_units_box = ttk.Combobox(cfg_frame, textvariable=self.out_units_var,
                                          values=list(UNIT_CHOICES),
                                          state="readonly", width=10)
        self.out_units_box.grid(row=4, column=1, sticky="w", padx=6, pady=4)
        ToolTip(self.out_units_box,
                "--out-units: unit the output STEP geometry is written in\n"
                "(default mm = file numbers unchanged).  The solid is scaled\n"
                "after the fidelity gate, so pass/fail verdicts are unaffected;\n"
                "the file's numbers are simply expressed in the chosen unit.")

        # Recovery policy (Dustin's 4e52ca6 --recovery, 2026-12-29):
        # what the pipeline does when the parametric reconstruction
        # fails.  Only appended to the command when the mode differs
        # from the pipeline default ("parametric"); remembered between
        # sessions via gui_settings.json key "recovery_mode".
        ttk.Label(cfg_frame, text="Recovery policy:").grid(row=5, column=0, sticky="w", padx=6, pady=4)
        saved_recovery = self._load_settings().get("recovery_mode", "parametric")
        if saved_recovery not in RECOVERY_MODES:
            saved_recovery = "parametric"
        self.recovery_var = tk.StringVar(value=saved_recovery)
        self.recovery_box = ttk.Combobox(cfg_frame, textvariable=self.recovery_var,
                                         values=list(RECOVERY_MODES),
                                         state="readonly", width=10)
        self.recovery_box.grid(row=5, column=1, sticky="w", padx=6, pady=4)
        # Tooltip text pinned by work/gui_smoke.py: it drifted once
        # already (the pre-aa88284 "exit 0 means approximation" claim),
        # so keep the reference for the regression check.
        self.recovery_tip = ToolTip(self.recovery_box,
                "--recovery: what to do when the parametric run fails\n"
                "(default parametric = standard behavior, exit 4 on\n"
                "fidelity failure).\n"
                "simple: analytic fallback -- localized region edit on\n"
                "fidelity failure, whole-body prism on decline.  An\n"
                "applied approximation exits 5 (APPROXIMATED) -- not a\n"
                "fidelity pass; inspect the STEP before use.  Exit 0\n"
                "always means a faithful parametric reconstruction.\n"
                "mix/best: stubs -- log and run parametric.")

        cfg_frame.columnconfigure(1, weight=1)
        cfg_frame.columnconfigure(3, weight=1)

        # --- Output & Collision Options ---
        out_frame = ttk.LabelFrame(self.root, text="Output & Collision Handling")
        out_frame.pack(fill="x", **pad)

        ttk.Label(out_frame, text="Destination folder:").grid(row=0, column=0, sticky="w", padx=6, pady=4)
        # Defaults next to the script (deterministic), like Working dir;
        # remembered between sessions via gui_settings.json key "dest"
        # (Dustin 2026-12-29).
        self.dest_var = tk.StringVar(value=self._saved_dir(
            "dest", str(Path(__file__).resolve().parent / "output_step")))
        self.dest_entry = ttk.Entry(out_frame, textvariable=self.dest_var)
        self.dest_entry.grid(row=0, column=1, sticky="ew", padx=6, pady=4)
        ttk.Button(out_frame, text="Browse…", command=self._browse_dest).grid(row=0, column=2, padx=6, pady=4)
        ToolTip(self.dest_entry,
                "Folder the converted .step files and the batch report\n"
                "(csv) are written to.  Defaults to <repo>/output_step;\n"
                "remembered between sessions (gui_settings.json).")

        ttk.Label(out_frame, text="If file exists:").grid(row=0, column=3, sticky="e", padx=6, pady=4)
        # Remembered between sessions via gui_settings.json (Dustin
        # 2026-12-28); falls back to "Ask" when absent or corrupt.
        saved_policy = self._load_settings().get("collision_policy")
        if saved_policy not in COLLISION_POLICIES:
            saved_policy = "Ask"
        self.collision_var = tk.StringVar(value=saved_policy)
        self.collision_box = ttk.Combobox(
            out_frame,
            textvariable=self.collision_var,
            values=list(COLLISION_POLICIES),
            state="readonly",
            width=15,
        )
        self.collision_box.grid(row=0, column=4, padx=6, pady=4)
        ToolTip(self.collision_box,
                "What to do when the output .step already exists:\n"
                "Ask = prompt per file (rename field + 'apply to all\n"
                "remaining conflicts' checkbox)\n"
                "Auto-increment = name_001.step, name_002.step, …\n"
                "Overwrite = replace existing\n"
                "Skip = leave that file unprocessed")

        out_frame.columnconfigure(1, weight=1)

        # --- Fillet / Chamfer Simplification (Dustin 2026-12-28) ---
        # Checkbox + Off/Low/Medium/High aggressiveness drop-down per
        # feature, kept in sync (checked <=> level != "Off").  The fillet
        # level maps to an explicit main.py --skip-fillets word (Dustin
        # 2026-12-29 fine-grained emission): Low->low, Medium->med,
        # High->high (High suppresses deeply integrated blends on top of
        # med, c49801c, with med fallback).
        # Chamfer control: same level words as fillets; Dustin's
        # 6e56659 --skip-chamfers (post-process chamfer removal).  Its
        # med/high currently run as low until implemented.
        simp_frame = ttk.LabelFrame(self.root, text="Fillet / Chamfer Simplification")
        simp_frame.pack(fill="x", **pad)
        self._syncing_simplify = False

        saved = self._load_settings()
        self.fillet_simplify_var = tk.BooleanVar(value=bool(saved.get("fillet_simplify", False)))
        saved_fillet_level = saved.get("fillet_level", "Off")
        if saved_fillet_level not in SIMPLIFY_LEVELS:
            saved_fillet_level = "Off"
        self.fillet_level_var = tk.StringVar(value=saved_fillet_level)
        if self.fillet_simplify_var.get() and self.fillet_level_var.get() == "Off":
            self.fillet_level_var.set("Low")  # checked implies an active level

        self.fillet_check = ttk.Checkbutton(simp_frame, text="Ignore fillets",
                                            variable=self.fillet_simplify_var,
                                            command=self._on_fillet_check)
        self.fillet_check.grid(row=0, column=0, sticky="w", padx=6, pady=4)
        ttk.Label(simp_frame, text="Aggressiveness:").grid(
            row=0, column=1, sticky="e", padx=(12, 0))
        self.fillet_level_box = ttk.Combobox(simp_frame, textvariable=self.fillet_level_var,
                                             values=list(SIMPLIFY_LEVELS),
                                             state="readonly", width=10)
        self.fillet_level_box.grid(row=0, column=2, sticky="w", padx=6, pady=4)
        self.fillet_level_box.bind("<<ComboboxSelected>>", self._on_fillet_level)
        ToolTip(self.fillet_level_box,
                "How aggressively simple fillets are removed from the\n"
                "reconstruction (main.py --skip-fillets <level>).\n"
                "Low = simple constant-radius edge fillets on prismatic\n"
                "and revolved parts.\n"
                "Medium = Low plus contour-baked outer corner rounds and\n"
                "mesh-axis revolved profile fillet arcs.\n"
                "High = Medium plus deeply integrated blends suppressed\n"
                "(tubular-joint gusset fillets/washouts and edge rounds,\n"
                "parallel-edge 90 deg shoulder rounds, line-to-arc revolved\n"
                "fillet blends); falls back to Medium if invalid or\n"
                "topology-changing.\n"
                "Holes, pockets, steps and chamfers are kept;\n"
                "a faithful pass keeps exit 0 (deviation intentional).")

        self.chamfer_simplify_var = tk.BooleanVar(value=bool(saved.get("chamfer_simplify", False)))
        saved_chamfer_level = saved.get("chamfer_level", "Off")
        if saved_chamfer_level not in SIMPLIFY_LEVELS:
            saved_chamfer_level = "Off"
        self.chamfer_level_var = tk.StringVar(value=saved_chamfer_level)
        if self.chamfer_simplify_var.get() and self.chamfer_level_var.get() == "Off":
            self.chamfer_level_var.set("Low")

        self.chamfer_check = ttk.Checkbutton(simp_frame, text="Ignore chamfers",
                                             variable=self.chamfer_simplify_var,
                                             command=self._on_chamfer_check)
        self.chamfer_check.grid(row=1, column=0, sticky="w", padx=6, pady=4)
        ttk.Label(simp_frame, text="Aggressiveness:").grid(
            row=1, column=1, sticky="e", padx=(12, 0))
        self.chamfer_level_box = ttk.Combobox(simp_frame, textvariable=self.chamfer_level_var,
                                              values=list(SIMPLIFY_LEVELS),
                                              state="readonly", width=10)
        self.chamfer_level_box.grid(row=1, column=2, sticky="w", padx=6, pady=4)
        self.chamfer_level_box.bind("<<ComboboxSelected>>", self._on_chamfer_level)
        ToolTip(self.chamfer_level_box,
                "How aggressively simple chamfers are removed from the\n"
                "reconstruction (main.py --skip-chamfers <level>).\n"
                "Low = convex planar edge chamfer strips + conical rim\n"
                "chamfers.  Medium/High currently run as Low until\n"
                "implemented.  Countersinks, concave chamfers, cones,\n"
                "tapers, wedges and fillets are kept; an invalid\n"
                "simplification falls back to the faithful result.")

        simp_frame.columnconfigure(3, weight=1)

        # --- Queue Controls ---
        btn_bar = ttk.Frame(self.root)
        btn_bar.pack(fill="x", padx=8, pady=2)
        add_btn = ttk.Button(btn_bar, text="Add Files…", command=self._add_files)
        add_btn.pack(side="left", padx=(0, 6))
        ToolTip(add_btn,
                "Multi-select input files (stl/step/stp/3mf).\n"
                "Opens in the folder it was last pointed at and\n"
                "remembers it between sessions.")
        ttk.Button(btn_bar, text="Paste Paths…", command=self._paste_paths_dialog).pack(side="left", padx=(0, 6))
        ttk.Button(btn_bar, text="Remove Selected", command=self._remove_selected).pack(side="left", padx=(0, 6))
        ttk.Button(btn_bar, text="Clear All", command=self._clear_files).pack(side="left")

        self.cancel_btn = ttk.Button(btn_bar, text="Cancel", command=self._cancel_batch, state="disabled")
        self.cancel_btn.pack(side="right", padx=(6, 0))
        self.run_btn = ttk.Button(btn_bar, text="Run Batch & Generate Reports", command=self._start_batch)
        self.run_btn.pack(side="right")

        # --- Options menu (Dustin 2026-12-28: "add an options drop-down
        # field, we can add things to it later") ---
        settings = self._load_settings()
        self.write_reports_var = tk.BooleanVar(
            value=bool(settings.get("write_reports", True)))
        # Log behavior: the shape of the batch csv report (see LOG_MODES).
        saved_log_mode = settings.get("log_mode", "per-run")
        if saved_log_mode not in LOG_MODES:
            saved_log_mode = "per-run"
        self.log_mode_var = tk.StringVar(value=saved_log_mode)
        menubar = tk.Menu(self.root)
        options_menu = tk.Menu(menubar, tearoff=0)
        options_menu.add_checkbutton(
            label="Write batch log files",
            variable=self.write_reports_var)
        options_menu.add_separator()
        options_menu.add_command(label="Log behavior (when enabled):",
                                 state="disabled")
        for mode, label in (("per-run", "Per run (new file each batch)"),
                            ("daily", "Per day (append)"),
                            ("append", "Continuous (append, size-capped)")):
            options_menu.add_radiobutton(
                label=label, value=mode, variable=self.log_mode_var)
        menubar.add_cascade(label="Options", menu=options_menu)
        # Help as its own top-level menubar entry, right of Options
        # (Dustin 2026-12-28: "move help out of the options dropdown and
        # place it next to options to the right as its own button").
        menubar.add_command(label="Help", command=self._show_help)
        self.root.config(menu=menubar)

        # --- Progress Bar ---
        self.progress_var = tk.DoubleVar(value=0.0)
        self.progress = ttk.Progressbar(self.root, variable=self.progress_var, maximum=100)
        self.progress.pack(fill="x", padx=8, pady=4)

        self.status_var = tk.StringVar(value="Ready.")
        ttk.Label(self.root, textvariable=self.status_var).pack(anchor="w", padx=10)

        # --- Queue / Results Table ---
        table_frame = ttk.Frame(self.root)
        table_frame.pack(fill="both", expand=True, **pad)

        cols = ("file", "status", "time_s", "in_kb", "out_kb", "exit", "note")
        self.tree = ttk.Treeview(table_frame, columns=cols, show="headings", selectmode="extended")
        headings = {
            "file": ("Input File", 230),
            # status/time/in/out/exit are deliberately narrow so the
            # error-snippet column starts wide enough to read at the
            # default window width (Dustin 2026-12-27); only "note"
            # stretches when the window is resized.
            "status": ("Status", 85),
            "time_s": ("Time", 65),
            "in_kb": ("In (KB)", 65),
            "out_kb": ("Out (KB)", 65),
            "exit": ("Exit", 40),
            "note": ("Output / Error Snippet", 400),
        }
        saved = self._load_settings().get("col_widths", {})
        if not isinstance(saved, dict):
            saved = {}
        for col, (label, width) in headings.items():
            self.tree.heading(col, text=label)
            try:
                candidate = int(saved.get(col, width))
                if 0 < candidate <= 10000:
                    width = candidate
            except (TypeError, ValueError, OverflowError):
                pass
            self.tree.column(col, width=width,
                             anchor="w" if col in ("file", "note") else "center",
                             stretch=(col == "note"))

        y_scroll = ttk.Scrollbar(table_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=y_scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        y_scroll.pack(side="right", fill="y")

        # Ctrl+V anywhere outside a text field opens the paste-paths box,
        # prefilled with the (WSLg-bridged) clipboard — on WSL this is the
        # file intake that actually works (see parse_pasted_paths).
        self.root.bind("<Control-v>", self._on_ctrl_v)

        # Apply the persisted conversion mode (template swap + control
        # greying) now that every widget it touches exists; persist=False
        # keeps startup from rewriting gui_settings.json (work/gui_smoke.py
        # pins that invariant).
        self._apply_mode_ui(persist=False)

    # -------------------------------------------------------------------------
    # UI Handlers
    # -------------------------------------------------------------------------
    def _apply_mode_ui(self, persist=True):
        """React to the conversion-mode radio: swap the command template
        when it still carries the other mode's default (a custom template
        is always left alone) and enable/disable the main.py-only
        controls.  Called on every radio click (persist=True saves the
        mode at once) and once at the end of _build_ui with
        persist=False so startup never rewrites gui_settings.json."""
        is_3mf = self.mode_var.get() == "3mf"
        current = self.cmd_var.get().strip()
        if is_3mf and current == DEFAULT_CMD_TEMPLATE:
            self.cmd_var.set(DEFAULT_CMD_TEMPLATE_3MF)
        elif not is_3mf and current == DEFAULT_CMD_TEMPLATE_3MF:
            self.cmd_var.set(DEFAULT_CMD_TEMPLATE)
        # Widgets that grey out in 3mf mode, each with the state it takes
        # when re-enabled: the read-only drop-downs must come back as
        # "readonly" (not "normal", which would make them editable).
        for widget, enabled_state in (
                (self.units_box, "readonly"),
                (self.tol_entry, "normal"),
                (self.schema_box, "readonly"),
                (self.out_units_box, "readonly"),
                (self.recovery_box, "readonly"),
                (self.collision_box, "readonly"),
                (self.fillet_check, "normal"),
                (self.fillet_level_box, "readonly"),
                (self.chamfer_check, "normal"),
                (self.chamfer_level_box, "readonly")):
            widget.config(state="disabled" if is_3mf else enabled_state)
        if persist:
            self._save_settings()

    def _load_settings(self) -> dict:
        """User preferences (e.g. column widths); empty dict if absent/corrupt."""
        try:
            settings = json.loads(SETTINGS_PATH.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return {}
        return settings if isinstance(settings, dict) else {}

    def _saved_dir(self, key: str, default: str) -> str:
        """Remembered folder for `key` (gui_settings.json) between
        sessions (Dustin 2026-12-29); the default when absent, blank or
        not a string.  Existence is NOT checked here: the fields stay
        visible and editable, and the dialogs validate via
        _dialog_initialdir."""
        saved = self._load_settings().get(key)
        if isinstance(saved, str) and saved.strip():
            return saved.strip()
        return default

    def _dialog_initialdir(self) -> str | None:
        """Folder the file/folder dialogs should open in (Dustin
        2026-12-29): the folder they were last pointed at (persisted as
        "last_folder"), else the destination folder, else the working
        dir; None when none of those is an existing directory."""
        for candidate in (self._last_dialog_dir, self.dest_var.get(), self.cwd_var.get()):
            candidate = str(candidate or "").strip()
            if not candidate:
                continue
            try:
                path = Path(candidate).expanduser()
                if path.is_dir():
                    return str(path)
            except (OSError, ValueError):
                continue
        return None

    def _remember_dialog_dir(self, folder) -> None:
        """Track the folder the file/folder dialogs should reopen in
        (persisted on close as gui_settings.json "last_folder")."""
        folder = str(folder or "").strip()
        if not folder:
            return
        try:
            if Path(folder).is_dir():
                self._last_dialog_dir = folder
        except (OSError, ValueError):
            pass

    def _save_settings(self):
        try:
            settings = self._load_settings()
            settings["col_widths"] = {
                c: int(self.tree.column(c, "width")) for c in self.tree["columns"]
            }
            settings["collision_policy"] = self.collision_var.get()
            # Conversion mode radio (feature/gui-3mf-to-stl): "step" or
            # "3mf"; applied at startup by _apply_mode_ui.
            settings["mode"] = self.mode_var.get()
            settings["in_units"] = self.units_var.get()
            settings["out_units"] = self.out_units_var.get()
            settings["write_reports"] = bool(self.write_reports_var.get())
            settings["log_mode"] = self.log_mode_var.get()
            # Fillet/chamfer simplification (Dustin 2026-12-28).
            settings["fillet_simplify"] = bool(self.fillet_simplify_var.get())
            settings["fillet_level"] = self.fillet_level_var.get()
            settings["chamfer_simplify"] = bool(self.chamfer_simplify_var.get())
            settings["chamfer_level"] = self.chamfer_level_var.get()
            # Recovery policy (Dustin's 4e52ca6 --recovery).
            settings["recovery_mode"] = self.recovery_var.get()
            # Folder memory (Dustin 2026-12-29): working dir,
            # destination folder and the folder the file/folder dialogs
            # were last pointed at (dialogs reopen there next session).
            settings["cwd"] = self.cwd_var.get().strip()
            settings["dest"] = self.dest_var.get().strip()
            settings["last_folder"] = self._last_dialog_dir
            if self.root.state() == "normal":
                geometry = _read_window_geometry(self.root)
                if geometry is not None:
                    x, y, width, height = geometry
                    settings["window_geometry"] = {
                        "width": width, "height": height, "x": x, "y": y,
                    }
            SETTINGS_PATH.write_text(json.dumps(settings, indent=2), encoding="utf-8")
        except (OSError, ValueError, tk.TclError) as exc:
            self.status_var.set(f"Could not save window settings: {exc}")

    # --- Fillet/chamfer checkbox <-> drop-down sync (Dustin 2026-12-28) ---
    # The checkbox is the quick on/off; the drop-down picks the level.
    # Invariant: checked <=> level != "Off".  Checking with level "Off"
    # snaps to "Low" (the current --skip-fillets behavior); unchecking
    # snaps the level back to "Off".  _syncing_simplify guards against
    # re-entrant callbacks.

    def _on_fillet_check(self):
        if self._syncing_simplify:
            return
        self._syncing_simplify = True
        try:
            if self.fillet_simplify_var.get():
                if self.fillet_level_var.get() == "Off":
                    self.fillet_level_var.set("Low")
            else:
                self.fillet_level_var.set("Off")
        finally:
            self._syncing_simplify = False

    def _on_fillet_level(self, _event=None):
        if self._syncing_simplify:
            return
        self._syncing_simplify = True
        try:
            self.fillet_simplify_var.set(self.fillet_level_var.get() != "Off")
        finally:
            self._syncing_simplify = False

    def _on_chamfer_check(self):
        if self._syncing_simplify:
            return
        self._syncing_simplify = True
        try:
            if self.chamfer_simplify_var.get():
                if self.chamfer_level_var.get() == "Off":
                    self.chamfer_level_var.set("Low")
            else:
                self.chamfer_level_var.set("Off")
        finally:
            self._syncing_simplify = False

    def _on_chamfer_level(self, _event=None):
        if self._syncing_simplify:
            return
        self._syncing_simplify = True
        try:
            self.chamfer_simplify_var.set(self.chamfer_level_var.get() != "Off")
        finally:
            self._syncing_simplify = False

    def _browse_cwd(self):
        d = filedialog.askdirectory(
            title="Select the folder containing main.py (repo root)",
            initialdir=self._dialog_initialdir())
        if d:
            self.cwd_var.set(d)
            self._remember_dialog_dir(d)

    def _browse_dest(self):
        d = filedialog.askdirectory(
            title="Select output folder for .step files and reports",
            initialdir=self._dialog_initialdir())
        if d:
            self.dest_var.set(d)
            self._remember_dialog_dir(d)

    def _add_files(self):
        paths = filedialog.askopenfilenames(
            parent=self.root,
            title="Select Input File(s)",
            initialdir=self._dialog_initialdir(),
            filetypes=[("Mesh/CAD inputs", "*.stl *.step *.stp *.3mf"),
                       ("STL files", "*.stl"),
                       ("STEP files", "*.step *.stp"),
                       ("3MF files", "*.3mf"),
                       ("All files", "*.*")],
        )
        if not paths:
            return
        if isinstance(paths, str):
            # Older Tk versions may return a single path or a Tcl list.
            if Path(paths).is_file():
                paths = (paths,)
            else:
                try:
                    paths = self.root.tk.splitlist(paths)
                except tk.TclError:
                    paths = (paths,)
        selected = [str(p) for p in paths if p]
        if selected:
            # Folder memory (Dustin 2026-12-29): the next dialog opens
            # where the user was just looking.
            self._remember_dialog_dir(Path(selected[0]).parent)
            self._enqueue_paths(selected)

    def _on_ctrl_v(self, _event=None):
        """Ctrl+V outside a text field opens the paste-paths box, prefilled
        from the clipboard (WSLg bridges the Windows text clipboard)."""
        focus = self.root.focus_get()
        if isinstance(focus, (tk.Entry, tk.Text)):
            return  # the focused field's native paste already handled it
        self._paste_paths_dialog(prefill=True)

    def _paste_paths_dialog(self, prefill: bool = False):
        """Modal text box for paths copied from Windows (Explorer
        'Copy as path', address bar).  Windows drive paths are translated
        to /mnt/<drive>/... and queued; a pasted folder queues the mesh
        files it contains."""
        dlg = tk.Toplevel(self.root)
        dlg.title("Paste Paths")
        dlg.transient(self.root)

        body = ttk.Frame(dlg, padding=(12, 10))
        body.pack(fill="both", expand=True)
        ttk.Label(body, justify="left", text=(
            "Paste file paths — one per line, or semicolon-separated.\n"
            "Windows paths (C:\\…) become /mnt/c/… automatically;\n"
            "a pasted folder queues the .stl/.step/.stp/.3mf files inside."
        )).pack(anchor="w", pady=(0, 6))
        mid = ttk.Frame(body)
        mid.pack(fill="both", expand=True)
        txt = tk.Text(mid, width=72, height=10, undo=True)
        y_scroll = ttk.Scrollbar(mid, orient="vertical", command=txt.yview)
        txt.configure(yscrollcommand=y_scroll.set)

        def _paste_clipboard(_event=None):
            # X11 Tk does not guarantee a native Ctrl+V binding inside Text;
            # do it explicitly so the WSLg-bridged Windows clipboard always
            # lands here.
            try:
                txt.delete("sel.first", "sel.last")
            except tk.TclError:
                pass
            try:
                txt.insert("insert", self.root.clipboard_get())
            except tk.TclError:
                pass
            return "break"

        txt.bind("<Control-v>", _paste_clipboard)
        txt.pack(side="left", fill="both", expand=True)
        y_scroll.pack(side="left", fill="y")

        row = ttk.Frame(body)
        row.pack(pady=(8, 0), anchor="e")

        def add():
            text = txt.get("1.0", "end-1c")
            dlg.destroy()
            self._queue_pasted(text)

        def cancel():
            dlg.destroy()

        ttk.Button(row, text="Add", command=add).pack(side="left", padx=(0, 6))
        ttk.Button(row, text="Cancel", command=cancel).pack(side="left")
        dlg.bind("<Control-Return>", lambda e: add())
        dlg.bind("<Escape>", lambda e: cancel())
        dlg.protocol("WM_DELETE_WINDOW", cancel)

        if prefill:
            try:
                txt.insert("1.0", self.root.clipboard_get())
            except tk.TclError:
                pass  # empty/invalid clipboard — leave the box empty
        txt.focus_set()
        dlg.grab_set()
        dlg.wait_window()

    def _queue_pasted(self, text: str):
        parsed = parse_pasted_paths(text)
        expanded: list[Path] = []
        for p in parsed:
            if p.is_dir():
                expanded.extend(q for q in sorted(p.iterdir())
                               if q.is_file() and q.suffix.lower() in MESH_SUFFIXES)
            else:
                expanded.append(p)
        missing = sum(1 for p in expanded if not p.is_file())
        self._enqueue_paths([str(p) for p in expanded])
        if expanded and missing:
            self.status_var.set(self.status_var.get()
                                + f"  ({missing} pasted path(s) not found as files)")

    def _enqueue_paths(self, raw_paths: list[str]) -> int:
        existing = {p.resolve() for p in self.files}
        added = 0
        for rp in raw_paths:
            p = Path(rp)
            if p.is_file() and p.resolve() not in existing:
                self.files.append(p)
                existing.add(p.resolve())
                size_kb = round(p.stat().st_size / 1024, 1)
                self.tree.insert("", "end", iid=str(p.resolve()), values=(p.name, "Queued", "-", size_kb, "-", "-", ""))
                added += 1
        self.status_var.set(f"Queued {len(self.files)} file(s) ({added} added).")
        return added

    def _remove_selected(self):
        selected = set(self.tree.selection())
        if not selected:
            # Convenience: a single-item queue has nothing else to target, so
            # clicking "Remove Selected" removes that one file even if its row
            # was never explicitly selected (Dustin 2026-12-30).
            if len(self.files) == 1:
                selected = {str(self.files[0].resolve())}
            else:
                return
        self.files = [p for p in self.files if str(p.resolve()) not in selected]
        for iid in selected:
            if self.tree.exists(iid):
                self.tree.delete(iid)
        self.status_var.set(f"Queued {len(self.files)} file(s).")

    def _clear_files(self):
        self.files.clear()
        for item in self.tree.get_children():
            self.tree.delete(item)
        self.progress_var.set(0.0)
        self.status_var.set("Queue cleared.")

    # -------------------------------------------------------------------------
    # Dialog helpers
    # -------------------------------------------------------------------------
    def _modal_prompt(self, title: str, message: str, button_labels, default_label=None,
                      checkbox_label=None, entry_default=None):
        """Modal dialog with custom button labels (a native messagebox cannot
        relabel Yes/No/Cancel or widen).  The message is rendered without
        wrapping, so the dialog auto-sizes so every line fits on one row.
        Returns (label, checked, entry_text): the pressed button's label, the
        state of the optional checkbox (False when none was shown) and the
        optional entry's text ("" when no field was shown; the value is
        captured before the dialog tears down).  X / Escape press the last
        button (the old Cancel slot)."""
        result = {"label": None, "entry": ""}
        dlg = tk.Toplevel(self.root)
        dlg.title(title)
        dlg.resizable(False, False)
        dlg.transient(self.root)

        body = ttk.Frame(dlg, padding=(16, 14))
        body.pack()
        ttk.Label(body, text=message, justify="left").pack(anchor="w", pady=(0, 12))

        entry_widget = None
        if entry_default is not None:
            erow = ttk.Frame(body)
            erow.pack(anchor="w", pady=(0, 12))
            ttk.Label(erow, text="New name:").pack(side="left")
            entry_widget = ttk.Entry(erow, width=40)
            entry_widget.insert(0, entry_default)
            entry_widget.pack(side="left", padx=(6, 0))
            entry_widget.bind("<Return>",
                             lambda e: pick(default_label or button_labels[-1]))
            entry_widget.bind("<FocusIn>",
                             lambda e: entry_widget.select_range(0, "end"))

        check_var = tk.BooleanVar(value=False)
        if checkbox_label:
            ttk.Checkbutton(body, text=checkbox_label, variable=check_var).pack(
                anchor="w", pady=(0, 12))
        row = ttk.Frame(body)
        row.pack()

        def pick(label):
            if result["label"] is None:
                try:
                    result["entry"] = (entry_widget.get()
                                       if entry_widget is not None else "")
                except tk.TclError:
                    result["entry"] = ""
                result["label"] = label
            dlg.destroy()

        for label in button_labels:
            b = ttk.Button(row, text=label, command=lambda l=label: pick(l))
            b.pack(side="left", padx=5)
            if label == default_label:
                dlg.after_idle(b.focus_set)

        dlg.bind("<Return>", lambda e: pick(default_label or button_labels[-1]))
        dlg.bind("<Escape>", lambda e: pick(button_labels[-1]))
        dlg.protocol("WM_DELETE_WINDOW", lambda: pick(button_labels[-1]))

        dlg.update_idletasks()
        w, h = dlg.winfo_reqwidth(), dlg.winfo_reqheight()
        x = self.root.winfo_rootx() + max(0, (self.root.winfo_width() - w) // 2)
        y = self.root.winfo_rooty() + max(0, (self.root.winfo_height() - h) // 2)
        dlg.geometry(f"+{x}+{y}")
        dlg.grab_set()
        dlg.wait_window()
        return result["label"], bool(check_var.get()), result["entry"]

    def _show_help(self):
        """Help / quick-reference dialog (Dustin 2026-12-28: 'a help
        button towards the top of the gui with useful info, or even
        placeholders for future info').  Modal, read-only, scrollable."""
        top = tk.Toplevel(self.root)
        top.title("Help — STL-to-STEP batch harness")
        top.geometry("720x560")
        top.transient(self.root)
        top.grab_set()
        frm = ttk.Frame(top, padding=8)
        frm.pack(fill="both", expand=True)
        txt = tk.Text(frm, wrap="word", height=30, width=90,
                      state="disabled", background=self.root.cget("background"))
        yscroll = ttk.Scrollbar(frm, orient="vertical", command=txt.yview)
        txt.configure(yscrollcommand=yscroll.set)
        txt.pack(side="left", fill="both", expand=True)
        yscroll.pack(side="right", fill="y")
        ttk.Button(frm, text="Close", command=top.destroy).pack(side="bottom", pady=(8, 0))
        txt.configure(state="normal")
        txt.delete("1.0", "end")
        txt.insert("end", HELP_TEXT)
        txt.configure(state="disabled")

    def _ask_collision(self, target: Path):
        """Thread-safe prompt for overwrite / manual rename / skip.

        Returns (action, apply_to_all, manual_stem).  action is "overwrite",
        "increment" or "skip"; apply_to_all is True when the user ticked the
        "apply to all remaining conflicts" checkbox, in which case the batch
        runner reuses that action for the rest of the batch without prompting
        again; manual_stem is the user-typed replacement stem (extension-less)
        when they edited the "New name" field for an increment, else None."""
        result = {"action": "increment", "apply_all": False, "stem": None}
        evt = threading.Event()

        def prompt():
            label, apply_all, entry_text = self._modal_prompt(
                "Output File Exists",
                f"'{target.name}' already exists.\n\n"
                "Rename the output in the field below (the .step extension is\n"
                "added automatically), or leave it untouched to auto-increment\n"
                "the name (name_001.step, name_002.step, …).",
                ["Overwrite", "Change Name", "Skip"],
                default_label="Change Name",
                checkbox_label="Apply this action to all remaining conflicts in this batch",
                entry_default=target.stem,
            )
            action = {"Overwrite": "overwrite",
                      "Change Name": "increment",
                      "Skip": "skip"}.get(label, "increment")
            result["action"] = action
            result["apply_all"] = bool(apply_all)
            stem = entry_text.strip()
            manual = None
            if action == "increment" and stem and stem != target.stem:
                stem = Path(stem).name  # a pasted path degrades to its basename
                if stem.lower().endswith(".step"):
                    stem = stem[:-len(".step")]
                stem = stem.strip()
                manual = stem or None
            result["stem"] = manual
            evt.set()

        self.root.after(0, prompt)
        evt.wait()
        return result["action"], result["apply_all"], result["stem"]

    # -------------------------------------------------------------------------
    # Batch Runner
    # -------------------------------------------------------------------------
    def _start_batch(self):
        if not self.files:
            messagebox.showinfo("No Files", "Add at least one file first.")
            return
        dest = Path(self.dest_var.get().strip())
        if not dest:
            messagebox.showwarning("Missing Destination", "Please select a destination folder.")
            return
        dest.mkdir(parents=True, exist_ok=True)

        self.stop_event.clear()
        self.run_btn.config(state="disabled")
        self.cancel_btn.config(state="normal")
        self.progress_var.set(0.0)

        self.worker_thread = threading.Thread(target=self._run_worker, args=(dest,), daemon=True)
        self.worker_thread.start()

    def _cancel_batch(self):
        self.stop_event.set()
        if self.active_proc and self.active_proc.poll() is None:
            try:
                self.active_proc.terminate()
            except OSError:
                pass
        self.status_var.set("Cancelling...")

    def _build_command(self, in_path: Path, out_path: Path) -> str:
        """Instance wrapper around the pure module-level build_command():
        reads the GUI controls and forwards them (same pattern as
        decimate_gui._build_command).  out_path is the destination
        DIRECTORY in 3mf mode -- convert_3mf.py names its .stl outputs
        itself -- and a .step file path in step mode."""
        return build_command(
            self.cmd_var.get(),
            in_path,
            out_path,
            mode=self.mode_var.get(),
            units=self.units_var.get(),
            out_units=self.out_units_var.get(),
            tolerance=self.tol_var.get(),
            schema=self.schema_var.get(),
            recovery=self.recovery_var.get(),
            extra=self.extra_var.get(),
            fillet_simplify=bool(self.fillet_simplify_var.get()),
            fillet_level=self.fillet_level_var.get(),
            chamfer_simplify=bool(self.chamfer_simplify_var.get()),
            chamfer_level=self.chamfer_level_var.get(),
        )

    def _run_worker(self, dest: Path):
        results = []
        cwd = self.cwd_var.get().strip() or None
        collision_mode = self.collision_var.get()
        is_3mf = self.mode_var.get() == "3mf"
        sticky_action = None  # set once the user opts into "apply to all"
        manual_stem = None    # user-typed rename for the CURRENT file only
        batch_start = time.perf_counter()
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")

        # Live-queue contract (Dustin 2027-01-01): re-read self.files on
        # every pass instead of iterating a start-of-batch snapshot, so a
        # file ADDED mid-batch is picked up in queue order and a file
        # REMOVED before its turn is skipped without stopping the batch
        # early.  _enqueue_paths() appends to the list and
        # _remove_selected() rebinds it from the Tk thread, so the list
        # object is never held across passes.  Each queued file is
        # converted at most once per batch (tracked by resolved path).
        processed: set[str] = set()
        while True:
            if self.stop_event.is_set():
                break
            files = list(self.files)
            pending = [p for p in files if str(p.resolve()) not in processed]
            if not pending:
                break
            in_path = pending[0]
            total = len(files)

            iid = str(in_path.resolve())
            processed.add(iid)

            if not in_path.exists():
                # Removed from disk before its turn (Dustin 2027-01-01):
                # record the skip and continue -- the batch never stops
                # early over a vanished input.
                results.append({
                    "input_file": str(in_path),
                    "output_file": str(dest / f"{in_path.stem}.step"),
                    "status": "SKIPPED",
                    "duration_s": 0.0,
                    "input_bytes": 0,
                    "output_bytes": 0,
                    "exit_code": None,
                    "stderr_snippet": "Skipped: input file no longer exists",
                    "fidelity_summary": None,
                    "fidelity_lines": "",
                })
                self._update_row(iid, "Skipped", "-", "-", "-", "Input file removed")
                self._update_progress(len(processed), total)
                continue

            if is_3mf:
                # convert_3mf.py names its outputs itself
                # (<stem>.stl / <stem>__<name>.stl /
                # <stem>__partNN_<name>.stl): the destination
                # directory IS the output, the "if file exists"
                # policy does not apply, and the files this run
                # writes are collected by stem glob + mtime window
                # after the command finishes.
                out_path = dest
            else:
                out_path = dest / f"{in_path.stem}.step"

            if not is_3mf and out_path.exists():
                action = collision_mode.lower()
                if action == "ask":
                    if sticky_action is not None:
                        action = sticky_action
                        manual_stem = None  # a typed name applies to one file only
                    else:
                        action, apply_to_all, new_stem = self._ask_collision(out_path)
                        manual_stem = new_stem
                        if apply_to_all:
                            sticky_action = action
                            self.root.after(0, lambda a=action: self.status_var.set(
                                f"Conflict action '{a}' now applies to all remaining "
                                "conflicts in this batch."))
                if action == "skip":
                    rec = {
                        "input_file": str(in_path),
                        "output_file": str(out_path),
                        "status": "SKIPPED",
                        "duration_s": 0.0,
                        "input_bytes": in_path.stat().st_size,
                        "output_bytes": 0,
                        "exit_code": None,
                        "stderr_snippet": "Skipped due to existing file",
                        "fidelity_summary": None,
                        "fidelity_lines": "",
                    }
                    results.append(rec)
                    self._update_row(iid, "Skipped", _fmt_min_sec(0.0), "-", "-", "File exists")
                    self._update_progress(len(processed), total)
                    continue
                elif action in ("auto-increment", "increment"):
                    if manual_stem:
                        candidate = dest / f"{manual_stem}.step"
                        out_path = (candidate if not candidate.exists()
                                    else unique_output_path(dest, manual_stem, ".step"))
                    else:
                        out_path = unique_output_path(dest, in_path.stem, ".step")

            self._update_row(iid, "Running…", "-", "-", "-", "")
            cmd_str = self._build_command(in_path, out_path)
            t0 = time.perf_counter()
            # Wall-clock start for the 3mf-mode output window
            # (collect_converted_outputs compares file mtimes;
            # time.perf_counter() is monotonic and cannot).
            since_wall = time.time()
            exit_code = None
            stderr_text = ""
            stdout_text = ""

            try:
                # posix=True on every platform: the command template quotes
                # the paths, and posix-mode shlex strips those quotes (Windows
                # backslash paths survive inside double quotes).  posix=False
                # would keep the quote characters in argv, which Windows'
                # subprocess list2cmdline then double-escapes.
                args = shlex.split(cmd_str, posix=True)
                self.active_proc = subprocess.Popen(
                    args,
                    cwd=cwd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                stdout_text, stderr_text = self.active_proc.communicate()
                exit_code = self.active_proc.returncode
            except Exception as exc:
                stderr_text = str(exc)
                exit_code = -1
            finally:
                self.active_proc = None

            elapsed = round(time.perf_counter() - t0, 3)
            in_bytes = in_path.stat().st_size if in_path.exists() else 0
            if is_3mf:
                # The converter's outputs for this file: everything
                # matching <stem>*.stl in the destination written since
                # this run started (stale outputs from an earlier run of
                # the same stem are older and stay out).
                outputs = collect_converted_outputs(
                    dest, in_path.stem, since_wall)
                out_bytes = sum(p.stat().st_size for p in outputs)
                output_field = (", ".join(str(p) for p in outputs)
                                or str(dest))
            else:
                outputs = []
                out_bytes = out_path.stat().st_size if out_path.exists() else 0
                output_field = str(out_path)
            stderr_snippet = " ".join(stderr_text.strip().split())[:240]

            # Fidelity diagnostics (work/PLAN_exit4_useful.md Layer 2):
            # parsed one-liner + raw stdout lines, recorded for every run
            # (PASS numbers are QA data; mostly empty) but only surfaced in
            # the Note column for the fidelity-gate failure (exit 4) and
            # the approximation fields (exit 5, aa88284).
            fsum = fidelity_summary(stdout_text)
            fid_lines = fidelity_lines(stdout_text)
            afields = approx_summary(stdout_text)

            if self.stop_event.is_set():
                status = "CANCELLED"
            elif exit_code == 0:
                status = "OK"
            elif exit_code == 5:
                # aa88284: --recovery applied a non-parametric
                # approximation -- distinct from OK (fidelity pass) and
                # ERROR (nothing usable): a STEP was written, but it is
                # an approximation that must be inspected before use.
                status = "APPROXIMATED"
            else:
                status = "ERROR"

            results.append({
                "input_file": str(in_path),
                "output_file": output_field,
                "status": status,
                "duration_s": elapsed,
                "input_bytes": in_bytes,
                "output_bytes": out_bytes,
                "exit_code": exit_code,
                "stderr_snippet": stderr_snippet,
                "fidelity_summary": fsum,
                "fidelity_lines": fid_lines,
            })

            if status == "OK":
                if is_3mf:
                    # Name the .stl files the converter wrote (the
                    # destination directory alone says nothing).
                    note = (_clip_middle(", ".join(p.name for p in outputs), 200)
                            if outputs else
                            "exit 0 — no .stl files found in destination")
                else:
                    note = out_path.name
            else:
                # Plain-English explanation of the exit code in the note
                # column itself (Dustin 2026-12-28), followed by the raw
                # stderr snippet when there is one.  For the fidelity-gate
                # failure (exit 4) the captured stdout's per-body numbers
                # lead the note when they parse (Dustin 2026-12-29); for
                # the applied approximation (exit 5, aa88284) the RESULT
                # line's recovery=/kind= fields do, followed by the
                # approximation's own gate verdict parsed from Dustin's
                # NOTE line (Dustin 2026-12-29); the note stays ~140 chars
                # (mid-clipped), the CSV keeps the full summary + raw lines.
                if exit_code == 4 and fsum:
                    expl = _clip_middle(f"Exit 4: fidelity gate failed — {fsum}")
                elif exit_code == 5 and afields:
                    gate = gate_verdict(stdout_text)
                    note5 = f"Exit 5: approximation applied — {afields}"
                    if gate == "unavailable":
                        note5 += "; gate verdict unavailable"
                    elif gate:
                        note5 += f"; approximation gate {gate}"
                    expl = _clip_middle(note5)
                else:
                    expl = explain_exit_code(exit_code, self.cmd_var.get(),
                                             stdout_text)
                    if expl is None:  # e.g. exit 0 but the batch was cancelled
                        expl = f"conversion command ended (exit code {exit_code})"
                note = (expl if not stderr_snippet
                        else f"{expl}  |  stderr: {stderr_snippet}")
            self._update_row(
                iid,
                status,
                _fmt_min_sec(elapsed),
                f"{round(out_bytes / 1024, 1)}" if out_bytes else "-",
                str(exit_code),
                note,
            )
            self._update_progress(len(processed), total)

        total_elapsed = round(time.perf_counter() - batch_start, 3)
        report_paths = self._write_reports(dest, stamp, results)

        def finish():
            self.run_btn.config(state="normal")
            self.cancel_btn.config(state="disabled")
            ok_count = sum(1 for r in results if r["status"] == "OK")
            err_count = sum(1 for r in results if r["status"] == "ERROR")
            approx_count = sum(1 for r in results if r["status"] == "APPROXIMATED")
            reports_note = (f"Reports saved to {dest}" if report_paths
                            else "batch log files disabled (Options menu)")
            counts = f"OK: {ok_count}, Error: {err_count}"
            if approx_count:
                counts += f", Approximated: {approx_count}"
            self.status_var.set(
                f"Done in {total_elapsed:.2f}s — {counts}. {reports_note}"
            )
            saved_lines = ("\n".join(str(p.name) for p in report_paths)
                           or "(disabled via Options > Write batch log files)")
            self._modal_prompt(
                "Batch Complete",
                f"Processed {len(results)} file(s) in {total_elapsed:.2f}s.\n\n"
                f"Reports saved:\n" + saved_lines,
                ["OK"],
                default_label="OK",
            )

        self.root.after(0, finish)

    def _update_row(self, iid: str, status: str, time_s: str, out_kb: str, exit_code: str, note: str):
        def _do():
            if self.tree.exists(iid):
                vals = list(self.tree.item(iid, "values"))
                vals[1] = status
                vals[2] = time_s
                vals[4] = out_kb
                vals[5] = exit_code
                vals[6] = note
                self.tree.item(iid, values=vals)
        self.root.after(0, _do)

    def _update_progress(self, done: int, total: int):
        pct = (done / total) * 100 if total else 0
        self.root.after(0, lambda: self.progress_var.set(pct))

    def _write_reports(self, dest: Path, stamp: str, results: list[dict]) -> list[Path]:
        if not self.write_reports_var.get():
            return []  # Options > Write batch log files is off
        mode = self.log_mode_var.get()
        if mode not in LOG_MODES:
            mode = "per-run"
        csv_path = batch_report_path(dest, stamp, mode)

        # Append semantics per log behavior: "per-run" names carry the
        # batch timestamp, so an existing file is always replaced with a
        # fresh header; "daily"/"append" reuse the day's / the single
        # continuous file (header only when the file is created).  The
        # continuous log is size-capped: at LOG_MAX_BYTES it rolls aside
        # to conversion_report.1.csv (replacing the previous roll) and a
        # fresh capped log starts; if the roll fails, the log keeps
        # appending (completeness beats the cap).
        append = False
        if csv_path.exists() and mode in ("daily", "append"):
            if (mode == "append"
                    and csv_path.stat().st_size >= LOG_MAX_BYTES):
                roll = csv_path.with_name(csv_path.stem + ".1.csv")
                try:
                    os.replace(csv_path, roll)
                except OSError:
                    append = True
            else:
                append = True

        # Single CSV report per batch (Dustin 2026-12-29: csv-only — nothing
        # in the repo reads these files, so the .md table (redundant with the
        # CSV) and the .json (batch metadata only) were dropped).  The new
        # fidelity_summary/fidelity_lines columns keep the exit-4 diagnostics
        # (work/PLAN_exit4_useful.md Layer 2).  extrasaction="ignore" so an
        # unexpected record key can never crash batch completion.
        fields = [
            "input_file", "output_file", "status", "duration_s",
            "input_bytes", "output_bytes", "exit_code", "stderr_snippet",
            "fidelity_summary", "fidelity_lines",
        ]
        with csv_path.open("a" if append else "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=fields,
                                    extrasaction="ignore")
            if not append:
                writer.writeheader()
            writer.writerows(results)

        return [csv_path]


def _is_wsl() -> bool:
    if not sys.platform.startswith("linux"):
        return False
    if os.environ.get("WSL_DISTRO_NAME") or os.environ.get("WSL_INTEROP"):
        return True
    try:
        return "microsoft" in Path("/proc/version").read_text(
            encoding="utf-8", errors="replace").lower()
    except OSError:
        return False


def _parse_xrandr_monitors(output: str, listmonitors: bool = False) -> list[tuple]:
    """Parse active monitors as (x, y, width, height, is_primary)."""
    monitors = []
    for line in output.splitlines():
        if listmonitors:
            m = re.match(
                r"\s*\d+:\s+(\S+)\s+(\d+)(?:/\d+)?x(\d+)(?:/\d+)?"
                r"([+-]\d+)([+-]\d+)(?:\s|$)", line)
            if not m:
                continue
            flags = re.match(r"[+*]*", m.group(1)).group(0)
            primary = "*" in flags
            w, h, x, y = map(int, m.group(2, 3, 4, 5))
        else:
            m = re.match(r"^\S+\s+connected\s+(?:(primary)\s+)?"
                         r"(\d+)x(\d+)([+-]\d+)([+-]\d+)(?:\s|$)", line)
            if not m:
                continue
            primary = bool(m.group(1))
            w, h, x, y = map(int, m.group(2, 3, 4, 5))
        if w > 0 and h > 0:
            monitors.append((x, y, w, h, primary))
    return monitors


def _detect_monitors(root) -> tuple[str, list[tuple]]:
    """Return the detection source and monitor rectangles."""
    if sys.platform.startswith("linux"):
        for option in ("--query", "--listmonitors"):
            try:
                proc = subprocess.run(
                    ["xrandr", option], capture_output=True, text=True, timeout=1.0)
                if proc.returncode == 0:
                    monitors = _parse_xrandr_monitors(
                        proc.stdout, listmonitors=(option == "--listmonitors"))
                    if monitors:
                        return "xrandr", monitors
            except FileNotFoundError:
                break
            except Exception:
                continue
    elif sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes
            rect = wintypes.RECT()
            user32 = ctypes.windll.user32
            # SPI_GETWORKAREA returns the primary monitor's area without the taskbar.
            if user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0):
                w, h = rect.right - rect.left, rect.bottom - rect.top
                if w > 0 and h > 0:
                    return "win32", [(rect.left, rect.top, w, h, True)]
        except Exception:
            pass

    try:
        w = int(root.winfo_screenwidth())
        h = int(root.winfo_screenheight())
    except Exception:
        w, h = 1024, 768
    if w < 400 or h < 300:
        w, h = 1024, 768
    return "tk", [(0, 0, w, h, True)]


def _is_combined_desktop(monitor: tuple) -> bool:
    """Heuristic for WSLg reporting several monitors as one wide output."""
    _, _, w, h, _ = monitor
    return w > 2560 and h > 0 and w / h >= 2.5


def _startup_geometry(monitors: list[tuple]) -> tuple:
    """Choose the primary monitor and return (x, y, width, height)."""
    monitor = next((m for m in monitors if m[4]), monitors[0])
    mx, my, mw, mh, _ = monitor
    if _is_combined_desktop(monitor):
        # The combined output does not reveal individual monitor boundaries.
        mw, mh = min(mw, 1920), min(mh, 1080)
    # Default window width grew 980 -> 1080 (Dustin 2026-12-30). The
    # mw - 80 margin keeps the window inside the monitor, so the extra
    # 100 px only applies on screens wide enough to fit it.
    width = min(1080, max(1, mw - 80))
    height = min(700, max(1, mh - 120))

    def offset(available, size):
        low = min(40, max(0, available - size))
        high = max(low, available - size - 40)
        return max(low, min(100, high))

    return mx + offset(mw, width), my + offset(mh, height), width, height


def _read_window_geometry(root):
    """Read the current window rectangle as (x, y, width, height)."""
    match = re.fullmatch(r"(\d+)x(\d+)([+-]-?\d+)([+-]-?\d+)", root.geometry())
    if match:
        width, height = int(match.group(1)), int(match.group(2))

        def coordinate(value, fallback):
            # Tk's +-N is an absolute negative coordinate. A single leading
            # minus denotes an offset from the opposite edge of the screen.
            if value.startswith("+-"):
                return -int(value[2:])
            if value.startswith("+"):
                return int(value[1:])
            return int(fallback())

        x = coordinate(match.group(3), root.winfo_x)
        y = coordinate(match.group(4), root.winfo_y)
    else:
        x, y = int(root.winfo_x()), int(root.winfo_y())
        width, height = int(root.winfo_width()), int(root.winfo_height())
    if width <= 0 or height <= 0 or x <= -32000 or y <= -32000:
        return None
    return x, y, width, height


def _restored_geometry(saved, monitors: list[tuple]):
    """Validate saved geometry against the currently detected monitors."""
    if not isinstance(saved, dict):
        return None
    values = [saved.get(k) for k in ("x", "y", "width", "height")]
    if not all(type(v) is int for v in values):
        return None
    x, y, width, height = values
    if width <= 0 or height <= 0 or x <= -32000 or y <= -32000:
        return None

    for mx, my, mw, mh, _ in monitors:
        if mx <= x < mx + mw and my <= y < my + mh:
            width = min(mw, max(820, width))
            height = min(mh, max(580, height))
            return x, y, width, height
    return None


def _point_on_monitor(x: int, y: int, monitors: list[tuple]) -> bool:
    return any(mx <= x < mx + mw and my <= y < my + mh
               for mx, my, mw, mh, _ in monitors)


def main():
    root = tk.Tk()
    try:
        app = STLToSTEPGui(root)
    except Exception as exc:
        import traceback
        traceback.print_exc()
        try:
            messagebox.showerror(
                "STL-to-STEP startup failed",
                f"The interface could not be built:\n\n{type(exc).__name__}: {exc}",
                parent=root,
            )
        except tk.TclError:
            pass
        try:
            root.destroy()
        except tk.TclError:
            pass
        raise

    # Persist column widths and window geometry on the normal close path.
    root.protocol("WM_DELETE_WINDOW", lambda: (app._save_settings(), root.destroy()))

    # Place the window inside one detected monitor rather than centering it
    # across a virtual desktop that may span several monitors.
    monitor_source, monitors = _detect_monitors(root)
    restored = _restored_geometry(app._load_settings().get("window_geometry"), monitors)
    x, y, width, height = restored if restored is not None else _startup_geometry(monitors)
    # Tk uses +-N for an absolute negative coordinate; -N would mean an
    # offset from the right or bottom edge of the screen.
    geometry = f"{width}x{height}+{x}+{y}"
    chosen = next((m for m in monitors if m[4]), monitors[0])
    monitor_summary = (
        f"source={monitor_source}, monitors={monitors}, selected={chosen}, "
        f"combined={_is_combined_desktop(chosen)}"
    )

    def diagnostic(message):
        try:
            details = (
                f"state={root.state()}, mapped={root.winfo_ismapped()}, "
                f"viewable={root.winfo_viewable()}, geometry={root.geometry()}"
            )
        except tk.TclError as exc:
            details = f"window unavailable: {exc}"
        print(f"STL-to-STEP: {message}; platform={sys.platform}, "
              f"WSL={_is_wsl()}, {details}; {monitor_summary}", file=sys.stderr)

    def show_window():
        root.update_idletasks()
        root.geometry(geometry)
        root.state("normal")
        root.deiconify()
        root.lift()
        root.update_idletasks()

    try:
        root.minsize(min(820, width), min(580, height))
        show_window()
    except tk.TclError as exc:
        diagnostic(f"initial window display failed ({exc})")

    def check_window(final=False):
        try:
            if not root.winfo_exists():
                return
            wx, wy = root.winfo_x(), root.winfo_y()
            offscreen = not _point_on_monitor(wx, wy, monitors)
            if (root.state() in ("iconic", "withdrawn")
                    or not root.winfo_ismapped() or offscreen):
                diagnostic("restoring hidden or off-screen main window")
                show_window()
            else:
                root.update_idletasks()
            if final:
                diagnostic("startup window check")
        except tk.TclError as exc:
            diagnostic(f"window display check failed ({exc})")
        if not final:
            try:
                if root.winfo_exists():
                    root.after(750, lambda: check_window(final=True))
            except tk.TclError as exc:
                diagnostic(f"could not schedule final window check ({exc})")

    root.after(250, check_window)
    root.mainloop()


if __name__ == "__main__":
    main()
