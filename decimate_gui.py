import csv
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
# DEFAULT CLI CONFIGURATION (Dustin 2026-12-31: GUI for the planar
# decimation pipeline, mirroring stl_to_step_gui.py's design decisions)
# Placeholders available: {input}, {output}, {planar_tol}, {strict}, {extra}
# -----------------------------------------------------------------------------
DEFAULT_CMD_TEMPLATE = 'python decimate.py "{input}" "{output}"'

# Planar tolerance the GUI mirrors (mm).  Must match decimate.DEFAULT_TOL
# (Dustin's decision 2026-12-30: default planar tol 1e-6 mm + --strict
# exact-coplanarity flag).  The field stays empty by default so the
# standard command line carries no redundant --planar-tol.
DEFAULT_PLANAR_TOL = 1e-6

# UI preferences (batch-table column widths, folder memory) persisted
# here between runs, next to this script.  Git-ignored (see .gitignore).
# A SEPARATE file from the STL-to-STEP harness's gui_settings.json: once
# this branch merges, both scripts live in the same repo folder, and the
# harness's keys (cwd/dest/last_folder/col_widths/window_geometry) would
# otherwise fight with this GUI's over the same names.  Same conventions
# as the harness (folder memory, column widths, window geometry, log
# behavior), own file.  Folder memory keys "cwd" (working dir), "dest"
# (destination folder) and "last_folder" (where the file/folder dialogs
# were last pointed; the dialogs reopen there next session).
SETTINGS_PATH = Path(__file__).resolve().parent / "decimate_gui_settings.json"
# "If file exists" collision policies (same set as the STL-to-STEP
# harness, Dustin 2026-12-28: remembered between sessions via
# decimate_gui_settings.json key "collision_policy").
COLLISION_POLICIES = ("Ask", "Auto-increment", "Overwrite", "Skip")

# Batch log behavior (Options menu): the shape of the decimation csv
# report written to the destination folder when "Write batch log
# files" is on (same three modes as the STL-to-STEP harness).
#   "per-run"  one decimate_report_<YYYYMMDD_HHMMSS>.csv per batch
#              (the default; the historical behavior).
#   "daily"    append to decimate_report_<YYYYMMDD>.csv -- one
#              file per calendar day.
#   "append"   one continuous decimate_report.csv that grows
#              forever; once it reaches LOG_MAX_BYTES it rolls aside
#              to decimate_report.1.csv (replacing the previous
#              roll) and a fresh capped log starts.
# Persisted via decimate_gui_settings.json key "log_mode".
LOG_MODES = ("per-run", "daily", "append")
LOG_MAX_BYTES = 5 * 1024 * 1024

# Help dialog content (same convention as the STL-to-STEP harness,
# Dustin 2026-12-28: "useful info, or even placeholders for future
# info").  Keep sections short; the dialog is read-only + scrollable.
# Future-info sections are marked explicitly.  Dustin's 2026-12-30
# decimation decisions are pinned here: STEP/STP output, 1e-6 mm
# default planar tolerance, --strict exact-coplanarity flag, tol-only
# patches stay faceted, deviation always reported.
HELP_TEXT = """\
CADREV PLANAR DECIMATION BATCH HARNESS — QUICK REFERENCE

WHAT THIS DOES
  Each queued file is decimated by running decimate.py (Command template
  above) once, from the Working dir:
      faceted mesh (stl/3mf) or triangulated STEP (step/stp)
      -> planar decimation (collinear-sliver collapse + coplanar patch
         retessellation)
      -> STEP solid export (sew -> solid -> validate -> write)
      -> round-trip verification gate (re-import, solid count, volume).
  Decimation is shape-preserving: the triangle count drops, the solid's
  volume and topology do not change.

EXIT CODES (per file, column "exit")
  0  OK         decimated, exported and round-trip verified
  1  ERROR      pipeline exception (see note column / stderr snippet)
  2  DECLINED   the mesh cannot become a STEP solid: a decimation
                invariant was violated, or the mesh cannot be sewn into
                a closed solid (open / non-manifold input); no output
                was written
  3  USAGE      bad arguments (missing input, output extension other
                than .step/.stp, negative tolerance, unsupported input
                extension)
  4  FIDELITY   the exported STEP failed round-trip verification; the
                file was written but must not be trusted

PLANAR TOLERANCE & STRICT MODE
  --planar-tol (decimate.py default 1e-6 mm) is the planarity distance
  used to group triangles into planar patches before retessellation;
  it controls merge aggressiveness, never the shape itself.  0 = merge
  only exactly-coplanar patches.  "Strict" (checkbox) sets --strict,
  which forces tol -> 0 regardless of the field.  Patches that are not
  planar enough to merge stay faceted (triangulated STEP faces), and
  the volume deviation is always reported (batch report).  Dustin's
  decisions (2026-12-30): STEP/STP output; 1e-6 mm default tolerance;
  --strict exact-coplanarity flag; tol-only patches stay faceted.

FILE NAMES & PATHS
  Names with spaces, unicode, shell metacharacters, apostrophes or
  case-variant extensions are handled: the pipeline never spawns a
  shell (list-args + os.path only).  Output files must end in
  .step/.stp (decimate.py's own USAGE check enforces this).  Add Files
  / Browse dialogs reopen in the folder they were last pointed at, and
  the Working dir + Destination folder entries are restored on next
  start (decimate_gui_settings.json).

BATCH REPORTS & COLLISION POLICY
  "If file exists" picks the collision policy (Ask / Auto-increment /
  Overwrite / Skip); it is remembered between sessions
  (decimate_gui_settings.json).  Options menu: "Write batch log files"
  toggles the csv report in the destination folder (the on-screen table
  is unaffected).  "Log behavior" picks the report's shape: Per run
  (one timestamped decimate_report file per batch, the default), Per
  day (append to decimate_report_YYYYMMDD.csv) or Continuous (one
  decimate_report.csv that appends forever, rolling to
  decimate_report.1.csv once it reaches 5 MB).  The csv keeps the
  decimation stats (tris_in/tris_out/faces/solids/volume_mm3/
  rel_volume_delta) and a one-line summary per file.

--- FUTURE / PLACEHOLDER SECTIONS (not implemented yet) ---
  * Batch profiles (save/load named argument sets) — placeholder.
  * Parallel workers — placeholder.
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
    the batch timestamp YYYYMMDD_HHMMSS.  Same shape as the STL-to-STEP
    harness's batch_report_path, decimate_report base name."""
    if mode == "daily":
        base = dest_dir / f"decimate_report_{stamp[:8]}"
    elif mode == "append":
        base = dest_dir / "decimate_report"
    else:
        base = dest_dir / f"decimate_report_{stamp}"
    return base.with_suffix(".csv")


# Plain-English explanations of decimate.py's exit codes, shown in the
# batch table's "Output / Error Snippet" column (same convention as
# stl_to_step_gui.py, Dustin 2026-12-28: the column itself should
# explain the error type — no tooltip needed).  decimate.py uses the
# repo contract 1=error, 2=declined, 3=usage, 4=fidelity (round-trip
# verification); 0=ok needs no explanation.
_DECIMATE_EXIT_HELP = {
    1: "conversion failed (generic error)",
    2: ("input DECLINED — the mesh cannot become a STEP solid: a decimation "
        "invariant was violated, or the mesh cannot be sewn into a closed "
        "solid (open / non-manifold input); no output was written"),
    3: ("usage error — bad arguments (missing input, output extension other "
        "than .step/.stp, negative tolerance, unsupported input extension)"),
    4: ("round-trip verification failed — the exported STEP did not survive "
        "re-import / solid-count / volume agreement; the output was written "
        "but must not be trusted"),
}


def explain_exit_code(code, stdout=None, stderr=None):
    """Plain-English explanation of a non-zero decimate.py exit code, or
    None when the code is 0/None (nothing to explain).  The DECLINED (2)
    table entry is refined from the DECLINED: line (decimate.py prints it
    on stderr) when it parses: decimation-invariant violation vs STEP-export
    failure (the open / non-manifold mesh case, e.g. the Spring Winder Top
    fixture)."""
    if not code:
        return None
    expl = _DECIMATE_EXIT_HELP.get(code)
    if code == 2:
        text = f"{stdout or ''}\n{stderr or ''}"
        if "decimation invariant violated" in text:
            expl = ("input DECLINED — a decimation invariant was violated "
                    "(the result would no longer be a valid watertight "
                    "solid); no output was written")
        elif "STEP export failed" in text:
            expl = ("input DECLINED — the mesh cannot be sewn into a closed "
                    "STEP solid (open / non-manifold input); no output was "
                    "written")
    if expl is None:
        if code < 0:
            return ("the conversion command could not be started, "
                    "or was terminated (exception/signal)")
        expl = f"conversion command failed (exit code {code})"
    return f"Exit {code}: {expl}"


# -----------------------------------------------------------------------------
# Decimation diagnostics
#
# decimate.py prints a fixed progress ladder on stdout (loaded /
# decimated / watertight / STEP exported / verified / RESULT) and its
# DECLINED:/FIDELITY_FAILED:/ERROR:/usage error: diagnostics on stderr.
# The parsers below are best-effort: format drift makes them return None
# (or an empty dict) and the caller falls back to its generic
# exit-code message, so the GUI can never crash on pipeline output --
# same contract as stl_to_step_gui.py's fidelity parsers.
# -----------------------------------------------------------------------------
_RESULT_RE = re.compile(
    r"RESULT: OK exit=0 in=(\S+) out=(\S+) tris_in=(\d+) tris_out=(\d+) "
    r"faces=(\d+) volume=(\S+)")

_LOADED_RE = re.compile(r"loaded .+: V=(\d+) F=(\d+)")
_DECIMATED_RE = re.compile(
    r"decimated: F (\d+) -> (\d+) \(merged (\d+)/(\d+) patches, "
    r"collapsed (\d+) slivers, (\d+) patches kept\)")
_WATERTIGHT_RE = re.compile(
    r"watertight in/out: (\S+)/(\S+)\s+volume in/out: (\S+) / (\S+)\s+"
    r"rel_volume_delta: (\S+)")
_EXPORTED_RE = re.compile(
    r"STEP exported: faces=(\d+) \(patch=(\d+) tri=(\d+)\) "
    r"solids=(\d+) volume=(\S+)")
_VERIFIED_RE = re.compile(
    r"verified: valid=(\S+) solids=(\d+) rel_volume_delta=(\S+)")
_DECLINED_RE = re.compile(r"DECLINED:\s*(.+)")
_FIDELITY_LINE_RE = re.compile(r"FIDELITY_FAILED:\s*(.+)")


def _to_float(text):
    """float for a parsed numeric field; anything unparseable -> None."""
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def _one_line(text):
    """Collapse all whitespace runs into single spaces (note/CSV cells)."""
    return " ".join((text or "").split())


def parse_result_line(stdout):
    """Parse decimate.py's RESULT line into a dict, or None when there is
    no RESULT line / the format drifted (best-effort: the GUI never
    crashes on pipeline output)."""
    if not stdout:
        return None
    for line in stdout.splitlines():
        m = _RESULT_RE.search(line)
        if m:
            return {
                "input": m.group(1), "output": m.group(2),
                "tris_in": int(m.group(3)), "tris_out": int(m.group(4)),
                "faces": int(m.group(5)), "volume": m.group(6),
            }
    return None


def decimate_stats(stdout_text):
    """Parse decimate.py's progress lines into one stats dict, or None
    when nothing parseable is present (format drift).  Best-effort: every
    field is optional -- missing pieces simply stay absent.  Fields mirror
    decimate.run_cli's stdout ladder (loaded / decimated / watertight /
    STEP exported / verified / RESULT); the RESULT tris/faces are
    authoritative when present (they override the decimated line, which
    carries the same numbers plus the patch/sliv/kept breakdown).
    """
    if not stdout_text:
        return None
    st = {}
    try:
        for line in stdout_text.splitlines():
            m = _LOADED_RE.search(line)
            if m:
                st["verts_in"] = int(m.group(1))
                st["mesh_faces_in"] = int(m.group(2))
                continue
            m = _DECIMATED_RE.search(line)
            if m:
                st["tris_in"] = int(m.group(1))
                st["tris_out"] = int(m.group(2))
                st["patches_merged"] = int(m.group(3))
                st["patches_mergeable"] = int(m.group(4))
                st["slivers_collapsed"] = int(m.group(5))
                st["patches_kept"] = int(m.group(6))
                continue
            m = _WATERTIGHT_RE.search(line)
            if m:
                st["watertight_in"] = m.group(1) == "True"
                st["watertight_out"] = m.group(2) == "True"
                st["volume_in"] = _to_float(m.group(3))
                st["volume_out"] = _to_float(m.group(4))
                st["rel_volume_delta"] = _to_float(m.group(5))
                continue
            m = _EXPORTED_RE.search(line)
            if m:
                st["faces"] = int(m.group(1))
                st["patch_faces"] = int(m.group(2))
                st["tri_faces"] = int(m.group(3))
                st["solids"] = int(m.group(4))
                st["step_volume"] = _to_float(m.group(5))
                continue
            m = _VERIFIED_RE.search(line)
            if m:
                st["verified"] = m.group(1) == "True"
                st["verified_solids"] = int(m.group(2))
                st["verified_rel_volume_delta"] = _to_float(m.group(3))
                continue
        result = parse_result_line(stdout_text)
        if result:
            st["result"] = result
            st["tris_in"] = result["tris_in"]
            st["tris_out"] = result["tris_out"]
            st["faces"] = result["faces"]
    except Exception:
        return st or None
    return st or None


def decimate_summary(stdout_text, stderr_text=""):
    """One-line digest of a decimate.py run for the Note column / CSV
    report, or None when there is nothing notable / nothing parseable.

    Exit 0: the RESULT/stats numbers (triangle reduction, faces, solids,
    volume -- QA data Dustin wants kept).  Exit 2: the DECLINED: reason
    (invariant violation vs STEP-export failure).  Exit 4: the
    FIDELITY_FAILED: round-trip reason.  Returns None for unparseable
    output; the caller keeps its generic exit-code message (same
    best-effort contract as stl_to_step_gui.fidelity_summary).
    """
    if not (stdout_text or stderr_text):
        return None
    try:
        st = decimate_stats(stdout_text)
        result = st.get("result") if st else None
        if result:
            a, b = result["tris_in"], result["tris_out"]
            parts = [f"tris {a} -> {b}"
                     + (f" ({(1 - b / a) * 100:.1f}% fewer)" if a else "")]
            if st.get("faces") is not None:
                parts.append(f"{st['faces']} faces")
            if st.get("solids") is not None:
                parts.append(f"{st['solids']} solid"
                             + ("" if st["solids"] == 1 else "s"))
            if st.get("step_volume") is not None:
                parts.append(f"volume {st['step_volume']:.6g} mm3")
            return ", ".join(parts)
        text = f"{stderr_text or ''}\n{stdout_text or ''}"
        m = _FIDELITY_LINE_RE.search(text)
        if m:
            return f"round-trip verification failed — {_one_line(m.group(1))}"
        m = _DECLINED_RE.search(text)
        if m:
            return f"declined — {_one_line(m.group(1))}"
        return None
    except Exception:
        return None


# decimate.py progress/result/diagnostic lines kept verbatim in the batch
# report CSV (one flat, greppable cell complementing decimate_summary()).
# DECLINED:/FIDELITY_FAILED:/ERROR:/usage error: lines come from stderr.
_DECIMATE_LINE_PREFIXES = ("loaded ", "decimated:", "watertight in/out:",
                           "STEP exported:", "verified:", "RESULT:",
                           "DECLINED:", "FIDELITY_FAILED:", "ERROR:",
                           "usage error:")


def decimate_lines(stdout_text, stderr_text="", cap=2000):
    """Join decimate.py's progress/result/diagnostic lines with " | "
    (one flat, greppable line for the CSV cell), capped at ~cap chars;
    "" when there are none.  Raw context complementing decimate_summary()
    (same role as stl_to_step_gui.fidelity_lines).
    """
    if not (stdout_text or stderr_text):
        return ""
    picked = []
    for text in (stdout_text, stderr_text):
        for ln in (text or "").splitlines():
            ln = ln.strip()
            if ln.startswith(_DECIMATE_LINE_PREFIXES):
                picked.append(ln)
    if not picked:
        return ""
    return " | ".join(picked)[:cap]


def validate_planar_tol(text):
    """(ok, value) for the planar-tolerance field.  ok=True -> value is
    the float (empty field = decimate.py default 1e-6, value None);
    ok=False -> value is the reason string.  Mirrors decimate.run_cli's
    own usage checks so the GUI can warn before spawning a batch that
    would fail on every file (a bad --planar-tol is a USAGE exit 3).
    """
    text = (text or "").strip()
    if not text:
        return True, None
    try:
        v = float(text)
    except ValueError:
        return False, f"--planar-tol must be a number, got {text!r}"
    if v != v or v in (float("inf"), float("-inf")):
        return False, f"--planar-tol must be finite, got {text!r}"
    if v < 0:
        return False, f"--planar-tol must be >= 0, got {text!r}"
    return True, v


def build_command(template, in_path, out_path, planar_tol="", strict=False,
                  extra=""):
    """Expand the command template and append the decimate flags the GUI
    controls when the template does not already carry them (same
    placeholder-then-append design as stl_to_step_gui._build_command).
    Pure + module-level so tests can exercise it without Tk.

    --planar-tol is appended only when the field is non-empty AND differs
    numerically from the CLI default (1e-6 mm) -- decimate.py already
    defaults to it, so the standard command line stays clean (same rule
    as the harness's --recovery emission).  --strict is appended only
    when checked.  Mirrors decimate.run_cli: --strict forces tol -> 0,
    so passing both is safe.
    """
    tmpl = (template or "").strip() or DEFAULT_CMD_TEMPLATE
    cmd = tmpl.format(
        input=str(in_path),
        output=str(out_path),
        planar_tol=(planar_tol or "").strip(),
        strict="--strict" if strict else "",
        extra=(extra or "").strip(),
    )
    extra = (extra or "").strip()
    if extra and "{extra}" not in tmpl:
        cmd = f"{cmd} {extra}"
    tol = (planar_tol or "").strip()
    if tol and "{planar_tol}" not in tmpl and "--planar-tol" not in cmd:
        try:
            differs = float(tol) != DEFAULT_PLANAR_TOL
        except ValueError:
            differs = True  # unparseable: pass through so the CLI reports USAGE
        if differs:
            cmd = f"{cmd} --planar-tol {tol}"
    if strict and "{strict}" not in tmpl and "--strict" not in cmd:
        cmd = f"{cmd} --strict"
    return cmd


def _clip_middle(text, limit=140):
    """Truncate text mid-string with "…" so both the head (worst body's
    numbers) and the tail (context) stay visible; unchanged if it fits.
    Used for the batch-table Note column; the CSV report keeps full text
    (same helper shape as stl_to_step_gui._clip_middle)."""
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
# so paths copied in Explorer can be pasted here (same as the
# STL-to-STEP harness).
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


class DecimateGui:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("Planar-Decimation Batch Harness (decimate.py)")
        self.root.geometry("1080x700")
        self.root.minsize(820, 580)

        self.files: list[Path] = []
        self.stop_event = threading.Event()
        self.active_proc: subprocess.Popen | None = None
        self.worker_thread: threading.Thread | None = None

        # Folder memory: the folder the file/folder dialogs pointed at when
        # the app was closed; restored here, updated by _add_files/_browse_*
        # and persisted on close (same convention as the STL-to-STEP harness).
        last_folder = self._load_settings().get("last_folder", "")
        self._last_dialog_dir = last_folder if isinstance(last_folder, str) else ""

        self._build_ui()

    def _build_ui(self):
        pad = {"padx": 8, "pady": 4}

        # --- CLI Configuration ---
        cfg_frame = ttk.LabelFrame(self.root, text="CLI Command Configuration")
        cfg_frame.pack(fill="x", **pad)

        ttk.Label(cfg_frame, text="Command template:").grid(row=0, column=0, sticky="w", padx=6, pady=4)
        self.cmd_var = tk.StringVar(value=DEFAULT_CMD_TEMPLATE)
        self.cmd_entry = ttk.Entry(cfg_frame, textvariable=self.cmd_var)
        self.cmd_entry.grid(row=0, column=1, columnspan=5, sticky="ew", padx=6, pady=4)
        ToolTip(self.cmd_entry,
                "Command run once per queued file, from the Working dir.\n"
                "Placeholders: {input} {output} {planar_tol} {strict} {extra}\n"
                "{planar_tol} fills --planar-tol; the Planar tolerance field\n"
                "also appends it automatically when the template has no such\n"
                "placeholder and the value differs from the CLI default\n"
                "(1e-6 mm).  {strict} fills --strict; the Strict checkbox\n"
                "likewise appends it when checked.  {extra} is free text\n"
                "appended to every command.")

        ttk.Label(cfg_frame, text="Working dir (decimate.py folder):").grid(row=1, column=0, sticky="w", padx=6, pady=4)
        # Default to the folder this script lives in (= repo root, where
        # decimate.py is), not wherever python happened to be launched from;
        # remembered between sessions via decimate_gui_settings.json key
        # "cwd" (same convention as the STL-to-STEP harness).
        self.cwd_var = tk.StringVar(value=self._saved_dir(
            "cwd", str(Path(__file__).resolve().parent)))
        self.cwd_entry = ttk.Entry(cfg_frame, textvariable=self.cwd_var)
        self.cwd_entry.grid(row=1, column=1, columnspan=4, sticky="ew", padx=6, pady=4)
        ttk.Button(cfg_frame, text="Browse…", command=self._browse_cwd).grid(row=1, column=5, padx=6, pady=4)
        ToolTip(self.cwd_entry,
                "The folder the batch command runs in.\n"
                "Point this at the cadrev folder — the one containing\n"
                "decimate.py.  Defaults to this script's own folder.")

        # Planar tolerance + strict mode (Dustin's decisions 2026-12-30:
        # default planar tol 1e-6 mm + --strict exact-coplanarity flag;
        # tol-only patches stay faceted; deviation always reported).
        # The field stays empty by default so the standard command line
        # carries no redundant --planar-tol; remembered between sessions
        # via decimate_gui_settings.json keys "planar_tol" / "strict".
        ttk.Label(cfg_frame, text="Planar tolerance (mm):").grid(row=2, column=0, sticky="w", padx=6, pady=4)
        saved_tol = self._load_settings().get("planar_tol", "")
        if not isinstance(saved_tol, str):
            saved_tol = ""
        self.planar_tol_var = tk.StringVar(value=saved_tol.strip())
        self.planar_tol_entry = ttk.Entry(cfg_frame, textvariable=self.planar_tol_var, width=12)
        self.planar_tol_entry.grid(row=2, column=1, sticky="w", padx=6, pady=4)
        ToolTip(self.planar_tol_entry,
                "--planar-tol: planarity distance (mm) used to group mesh\n"
                "triangles into planar patches (decimate.py default\n"
                "1e-6).  It controls merge aggressiveness, never the shape;\n"
                "patches not planar enough stay faceted (triangulated STEP\n"
                "faces).  0 = merge only exactly-coplanar patches.\n"
                "Empty field = CLI default (nothing appended).")

        saved_strict = self._load_settings().get("strict", False)
        self.strict_var = tk.BooleanVar(value=bool(saved_strict))
        self.strict_check = ttk.Checkbutton(
            cfg_frame, text="Strict (exact-coplanar only)",
            variable=self.strict_var)
        self.strict_check.grid(row=2, column=2, columnspan=2, sticky="w", padx=6, pady=4)
        ToolTip(self.strict_check,
                "--strict: merge only exactly-coplanar patches\n"
                "(tolerance -> 0), regardless of the Planar tolerance\n"
                "field (Dustin's decision 2026-12-30).")

        ttk.Label(cfg_frame, text="Extra args:").grid(row=3, column=0, sticky="w", padx=6, pady=4)
        self.extra_var = tk.StringVar(value="")
        self.extra_entry = ttk.Entry(cfg_frame, textvariable=self.extra_var)
        self.extra_entry.grid(row=3, column=1, columnspan=5, sticky="ew", padx=6, pady=4)
        ToolTip(self.extra_entry,
                "Free text appended to every command (or substituted for\n"
                "{extra} when the template uses it).  e.g. --strict")

        cfg_frame.columnconfigure(1, weight=1)

        # --- Output & Collision Options ---
        out_frame = ttk.LabelFrame(self.root, text="Output & Collision Handling")
        out_frame.pack(fill="x", **pad)

        ttk.Label(out_frame, text="Destination folder:").grid(row=0, column=0, sticky="w", padx=6, pady=4)
        # Defaults next to the script (deterministic), like Working dir;
        # remembered between sessions via decimate_gui_settings.json key
        # "dest" (same convention as the STL-to-STEP harness).
        self.dest_var = tk.StringVar(value=self._saved_dir(
            "dest", str(Path(__file__).resolve().parent / "output_step")))
        self.dest_entry = ttk.Entry(out_frame, textvariable=self.dest_var)
        self.dest_entry.grid(row=0, column=1, sticky="ew", padx=6, pady=4)
        ttk.Button(out_frame, text="Browse…", command=self._browse_dest).grid(row=0, column=2, padx=6, pady=4)
        ToolTip(self.dest_entry,
                "Folder the decimated .step files and the batch report\n"
                "(csv) are written to.  Defaults to <repo>/output_step;\n"
                "remembered between sessions (decimate_gui_settings.json).")

        ttk.Label(out_frame, text="If file exists:").grid(row=0, column=3, sticky="e", padx=6, pady=4)
        # Remembered between sessions via decimate_gui_settings.json
        # (same policy set as the STL-to-STEP harness); falls back to
        # "Ask" when absent or corrupt.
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

        # --- Queue Controls ---
        btn_bar = ttk.Frame(self.root)
        btn_bar.pack(fill="x", padx=8, pady=2)
        add_btn = ttk.Button(btn_bar, text="Add Files…", command=self._add_files)
        add_btn.pack(side="left", padx=(0, 6))
        ToolTip(add_btn,
                "Multi-select input files (stl/3mf/step/stp).\n"
                "Opens in the folder it was last pointed at and\n"
                "remembers it between sessions.")
        ttk.Button(btn_bar, text="Paste Paths…", command=self._paste_paths_dialog).pack(side="left", padx=(0, 6))
        ttk.Button(btn_bar, text="Remove Selected", command=self._remove_selected).pack(side="left", padx=(0, 6))
        ttk.Button(btn_bar, text="Clear All", command=self._clear_files).pack(side="left")

        self.cancel_btn = ttk.Button(btn_bar, text="Cancel", command=self._cancel_batch, state="disabled")
        self.cancel_btn.pack(side="right", padx=(6, 0))
        self.run_btn = ttk.Button(btn_bar, text="Run Batch & Generate Reports", command=self._start_batch)
        self.run_btn.pack(side="right")

        # --- Options menu (same shape as the STL-to-STEP harness:
        # "add an options drop-down field, we can add things to it
        # later", Dustin 2026-12-28) ---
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
        # (same as the STL-to-STEP harness).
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
            # default window width (same as the STL-to-STEP harness,
            # Dustin 2026-12-27); only "note" stretches when the window
            # is resized.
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

    # -------------------------------------------------------------------------
    # UI Handlers
    # -------------------------------------------------------------------------
    def _load_settings(self) -> dict:
        """User preferences (e.g. column widths); empty dict if absent/corrupt."""
        try:
            settings = json.loads(SETTINGS_PATH.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return {}
        return settings if isinstance(settings, dict) else {}

    def _saved_dir(self, key: str, default: str) -> str:
        """Remembered folder for `key` (decimate_gui_settings.json) between
        sessions; the default when absent, blank or not a string.  Existence
        is NOT checked here: the fields stay visible and editable, and the
        dialogs validate via _dialog_initialdir."""
        saved = self._load_settings().get(key)
        if isinstance(saved, str) and saved.strip():
            return saved.strip()
        return default

    def _dialog_initialdir(self) -> str | None:
        """Folder the file/folder dialogs should open in: the folder they
        were last pointed at (persisted as "last_folder"), else the
        destination folder, else the working dir; None when none of those
        is an existing directory."""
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
        (persisted on close as decimate_gui_settings.json "last_folder")."""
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
            settings["write_reports"] = bool(self.write_reports_var.get())
            settings["log_mode"] = self.log_mode_var.get()
            # Planar decimation options (Dustin's decisions 2026-12-30:
            # default planar tol 1e-6 mm + --strict exact-coplanarity).
            settings["planar_tol"] = self.planar_tol_var.get().strip()
            settings["strict"] = bool(self.strict_var.get())
            # Folder memory: working dir, destination folder and the folder
            # the file/folder dialogs were last pointed at (dialogs reopen
            # there next session).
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

    def _browse_cwd(self):
        d = filedialog.askdirectory(
            title="Select the folder containing decimate.py (repo root)",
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
            filetypes=[("Mesh/CAD inputs", "*.stl *.3mf *.step *.stp"),
                       ("STL files", "*.stl"),
                       ("3MF files", "*.3mf"),
                       ("STEP files", "*.step *.stp"),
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
            # Folder memory: the next dialog opens where the user was
            # just looking.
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
            "a pasted folder queues the .stl/.3mf/.step/.stp files inside."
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
            # was never explicitly selected (same as the STL-to-STEP harness,
            # Dustin 2026-12-30).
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
    # Modal dialogs (same thread-safe pattern as the STL-to-STEP harness)
    # -------------------------------------------------------------------------
    def _modal_prompt(self, title: str, message: str, button_labels,
                      default_label=None, checkbox_label=None,
                      entry_default=None):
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
        top.title("Help — planar-decimation batch harness")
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
            messagebox.showwarning("Missing Destination",
                                   "Please select a destination folder.")
            return
        # Fail fast on a bad planar tolerance (decimate.py's own USAGE
        # check would otherwise reject every file in the batch).
        ok, value = validate_planar_tol(self.planar_tol_var.get())
        if not ok:
            messagebox.showwarning("Invalid Planar Tolerance", str(value))
            return
        try:
            dest.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            messagebox.showerror("Destination Problem",
                                 f"Cannot create the destination folder:\n{exc}")
            return

        self.stop_event.clear()
        self.run_btn.config(state="disabled")
        self.cancel_btn.config(state="normal")
        self.progress_var.set(0.0)

        self.worker_thread = threading.Thread(target=self._run_worker,
                                              args=(dest,), daemon=True)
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
        the current widget values fill the template, and the decimate flags
        the GUI controls (--planar-tol when non-default, --strict when
        checked) are appended unless the template already carries them."""
        return build_command(
            self.cmd_var.get(), in_path, out_path,
            planar_tol=self.planar_tol_var.get(),
            strict=bool(self.strict_var.get()),
            extra=self.extra_var.get(),
        )

    def _run_worker(self, dest: Path):
        results = []
        total = len(self.files)
        cwd = self.cwd_var.get().strip() or None
        collision_mode = self.collision_var.get()
        sticky_action = None  # set once the user opts into "apply to all"
        manual_stem = None    # user-typed rename for the CURRENT file only
        batch_start = time.perf_counter()
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")

        for idx, in_path in enumerate(list(self.files), start=1):
            if self.stop_event.is_set():
                break

            iid = str(in_path.resolve())
            out_path = dest / f"{in_path.stem}.step"

            if out_path.exists():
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
                        "decimate_summary": None,
                        "decimate_lines": "",
                    }
                    results.append(rec)
                    self._update_row(iid, "Skipped", _fmt_min_sec(0.0),
                                     "-", "-", "File exists")
                    self._update_progress(idx, total)
                    continue
                elif action in ("auto-increment", "increment"):
                    if manual_stem:
                        candidate = dest / f"{manual_stem}.step"
                        out_path = (candidate if not candidate.exists()
                                    else unique_output_path(dest, manual_stem, ".step"))
                    else:
                        out_path = unique_output_path(dest, in_path.stem, ".step")
                # "overwrite" keeps out_path as-is

            self._update_row(iid, "Running…", "-", "-", "-", "")
            cmd_str = self._build_command(in_path, out_path)
            t0 = time.perf_counter()
            exit_code = None
            stderr_text = ""
            stdout_text = ""

            try:
                # posix=True on every platform: the command template quotes
                # the paths, and posix-mode shlex strips those quotes
                # (Windows backslash paths survive inside double quotes).
                # posix=False would keep the quote characters in argv,
                # which Windows' subprocess list2cmdline then double-escapes.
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
            out_bytes = out_path.stat().st_size if out_path.exists() else 0
            stderr_snippet = " ".join(stderr_text.strip().split())[:240]

            # Decimation diagnostics (same best-effort contract as the
            # harness's fidelity parsers): one-line digest + raw progress
            # lines, recorded for every run (the PASS numbers are QA data
            # Dustin wants kept) and surfaced in the Note column.
            dsum = decimate_summary(stdout_text, stderr_text)
            dlines = decimate_lines(stdout_text, stderr_text)

            if self.stop_event.is_set():
                status = "CANCELLED"
            elif exit_code == 0:
                status = "OK"
            elif exit_code == 2:
                # DECLINED: decimation invariant violated, or the mesh
                # cannot be sewn into a closed solid (open / non-manifold
                # input); no output written.
                status = "DECLINED"
            elif exit_code == 3:
                status = "USAGE"
            elif exit_code == 4:
                # FIDELITY: the STEP was written but failed round-trip
                # verification -- must not be trusted.
                status = "FIDELITY"
            else:
                status = "ERROR"

            results.append({
                "input_file": str(in_path),
                "output_file": str(out_path),
                "status": status,
                "duration_s": elapsed,
                "input_bytes": in_bytes,
                "output_bytes": out_bytes,
                "exit_code": exit_code,
                "stderr_snippet": stderr_snippet,
                "decimate_summary": dsum,
                "decimate_lines": dlines,
            })

            if status == "OK":
                # QA data first (triangle reduction / faces / solids /
                # volume), file name as fallback when nothing parsed.
                note = dsum or out_path.name
            else:
                # Plain-English explanation of the exit code in the note
                # column itself (Dustin 2026-12-28), followed by the parsed
                # diagnostic (DECLINED:/FIDELITY_FAILED: reason) and the
                # raw stderr snippet when there is one.  The note stays
                # ~140 chars (mid-clipped); the CSV keeps the full digest
                # + raw lines.
                expl = explain_exit_code(exit_code, stdout_text, stderr_text)
                if expl is None:  # e.g. exit 0 but the batch was cancelled
                    expl = f"conversion command ended (exit code {exit_code})"
                if dsum and status != "OK":
                    expl = f"{expl}  |  {dsum}"
                note = (expl if not stderr_snippet
                        else f"{expl}  |  stderr: {stderr_snippet}")
                note = _clip_middle(note)
            self._update_row(
                iid,
                status,
                _fmt_min_sec(elapsed),
                f"{round(out_bytes / 1024, 1)}" if out_bytes else "-",
                str(exit_code),
                note,
            )
            self._update_progress(idx, total)

        total_elapsed = round(time.perf_counter() - batch_start, 3)
        report_paths = self._write_reports(dest, stamp, results)

        def finish():
            self.run_btn.config(state="normal")
            self.cancel_btn.config(state="disabled")
            counts = ", ".join(
                f"{name}: {sum(1 for r in results if r['status'] == name)}"
                for name in ("OK", "DECLINED", "FIDELITY", "ERROR", "USAGE",
                             "SKIPPED", "CANCELLED")
                if any(r["status"] == name for r in results)
            )
            reports_note = (f"Reports saved to {dest}" if report_paths
                            else "batch log files disabled (Options menu)")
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

    def _update_row(self, iid: str, status: str, time_s: str, out_kb: str,
                    exit_code: str, note: str):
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

    def _write_reports(self, dest: Path, stamp: str,
                       results: list[dict]) -> list[Path]:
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
        # to decimate_report.1.csv (replacing the previous roll) and a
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

        # Single CSV report per batch (csv-only, same decision as the
        # STL-to-STEP harness, Dustin 2026-12-29).  The decimate_summary/
        # decimate_lines columns keep the decimation diagnostics (QA data:
        # triangle reduction, patch/sliv/kept breakdown, faces, solids,
        # volume, round-trip verdict).  extrasaction="ignore" so an
        # unexpected record key can never crash batch completion.
        fields = [
            "input_file", "output_file", "status", "duration_s",
            "input_bytes", "output_bytes", "exit_code", "stderr_snippet",
            "decimate_summary", "decimate_lines",
        ]
        with csv_path.open("a" if append else "w", newline="",
                           encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=fields,
                                    extrasaction="ignore")
            if not append:
                writer.writeheader()
            writer.writerows(results)

        return [csv_path]


# -----------------------------------------------------------------------------
# WSL / multi-monitor window placement (same module-level helpers as the
# STL-to-STEP harness: keep the window inside one detected monitor instead
# of centering it across a virtual desktop).
# -----------------------------------------------------------------------------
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
                    ["xrandr", option], capture_output=True, text=True,
                    timeout=1.0)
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
            # SPI_GETWORKAREA returns the primary monitor's area without
            # the taskbar.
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
        app = DecimateGui(root)
    except Exception as exc:
        import traceback
        traceback.print_exc()
        try:
            messagebox.showerror(
                "Planar-Decimation startup failed",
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
    root.protocol("WM_DELETE_WINDOW",
                  lambda: (app._save_settings(), root.destroy()))

    # Place the window inside one detected monitor rather than centering it
    # across a virtual desktop that may span several monitors.
    monitor_source, monitors = _detect_monitors(root)
    restored = _restored_geometry(app._load_settings().get("window_geometry"),
                                  monitors)
    x, y, width, height = (restored if restored is not None
                           else _startup_geometry(monitors))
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
        print(f"decimate-gui: {message}; platform={sys.platform}, "
              f"WSL={_is_wsl()}, {details}; {monitor_summary}",
              file=sys.stderr)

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