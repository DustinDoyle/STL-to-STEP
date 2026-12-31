# decimate_gui.py — batch GUI for the planar-decimation pipeline

Tkinter batch front-end for `decimate.py` (faceted mesh / triangulated
STEP → planar decimation → STEP solid → round-trip verification).
Target platform Windows 11; runs anywhere Python + Tk run. Mirrors
`stl_to_step_gui.py`'s design decisions (command template, queue table,
settings persistence, collision policies, WSL2 path pasting, plain-English
exit-code notes), with its own settings file and decimate-specific
diagnostics.

## Running

Activate the venv, then from the repo root (the folder containing
`decimate.py`):

```
python decimate_gui.py
```

File intake is via **Add Files…** (standard parented file dialog),
**Paste Paths…**, or **Ctrl+V** anywhere outside a text field.

**WSL2 caveat (same as the STL-to-STEP harness):** WSLg does not bridge
OLE file drops from Windows Explorer, so drag-and-drop never works; the
text clipboard *is* bridged. On WSL use **Paste Paths…**: copy paths in
Explorer (Shift+right-click → *Copy as path*, or copy the address bar),
paste into the box, and `C:\…` paths are translated to `/mnt/c/…`
automatically. A pasted folder queues the `.stl`/`.3mf`/`.step`/`.stp`
files it contains.

## UI areas

| Area | What it does |
| :--- | :--- |
| **Command template** | Command run once per queued file, from the Working dir. Placeholders: `{input}` `{output}` `{planar_tol}` `{strict}` `{extra}`. Default: `python decimate.py "{input}" "{output}"`. |
| **Working dir (decimate.py folder)** | The folder the command runs in. Defaults to *this script's own folder*, so launching from anywhere works. |
| **Planar tolerance (mm)** | `--planar-tol`: the planarity distance (mm) used to group triangles into planar patches before retessellation (decimate.py default `1e-6`). It controls merge aggressiveness, never the shape — patches not planar enough stay faceted. Empty field = CLI default (nothing appended); the flag is appended only when the value differs from `1e-6`. |
| **Strict checkbox** | `--strict`: merge only exactly-coplanar patches (tolerance → 0) regardless of the field above. Dustin's decision (2026-12-30). |
| **Extra args** | Free text appended to every command (or substituted for `{extra}`). |
| **Destination folder** | Where decimated `.step` files and the batch report are written. Defaults to `<repo>/output_step`. |
| **If file exists** | Collision policy: Ask (prompt per file — Overwrite / Change Name / Skip buttons, with an "apply to all remaining conflicts" checkbox) / Auto-increment (`name_001.step`, …) / Overwrite / Skip. |
| **Queue table** | One row per queued file: Input File, Status, Time, In (KB), Out (KB), Exit, Output/Error Snippet. Only the snippet column stretches on resize. |
| **Options menu** | "Write batch log files" toggles the csv report; "Log behavior" picks its shape (per-run / per-day / continuous size-capped). |
| **Help menu** | Quick-reference dialog: what the pipeline does, the exit-code table, the tolerance/strict semantics, file-name/path handling, reports & collision policy. |

Every config field has a hover tooltip (tkinter has no native tooltip).

## Settings persistence

User preferences are saved to `decimate_gui_settings.json` next to this
script when the window closes normally (stdlib `json`, git-ignored) and
reloaded on the next open: column widths, window geometry (validated
against the currently detected monitors before restore), working dir,
destination folder, last dialog folder, planar tolerance, strict mode,
collision policy, log behavior and the report toggle. A missing or corrupt
file falls back to the built-in defaults.

This is a SEPARATE file from the STL-to-STEP harness's
`gui_settings.json`: once this branch merges, both scripts live in the
same repo folder and must not fight over shared keys.

## Status column ↔ exit codes

`decimate.py` exit codes (repo contract): **0** OK · **1** ERROR ·
**2** DECLINED · **3** USAGE · **4** FIDELITY. Unlike the STL-to-STEP
harness (which maps every nonzero exit to ERROR), the GUI gives each
decimate exit its own status: `OK`, `ERROR`, `DECLINED`, `USAGE`,
`FIDELITY`, plus `SKIPPED` / `CANCELLED`.

Decimate-specific semantics worth knowing (the Help dialog says this too):

- **2 DECLINED** covers two cases, refined in the note column from the
  `DECLINED:` line: a decimation-invariant violation, or the mesh cannot
  be sewn into a closed STEP solid (open / non-manifold input — e.g. the
  Spring Winder Top fixture declines on this input defect). No output is
  written either way.
- **4 FIDELITY** comes only from the round-trip verification gate
  (`verify_step`: re-import, solid count, volume agreement). The STEP
  *was* written but must not be trusted.
- **3 USAGE** is decimate.py's own argument check (missing input, output
  extension other than `.step`/`.stp`, negative tolerance, unsupported
  input extension). The GUI pre-validates the tolerance field so a bad
  value warns before any process spawns.

## Reports

Each batch writes one CSV to the destination folder (csv-only, same
decision as the harness): `decimate_report_<YYYYmmdd_HHMMSS>.csv`
(per-run, default), `decimate_report_<YYYYmmdd>.csv` (per day, appended)
or `decimate_report.csv` (continuous, appended, rolls aside to
`decimate_report.1.csv` at 5 MB). One row per input file with the
stderr snippet (capped at 240 chars) plus two decimation columns — `decimate_summary` (one-line
digest: triangle reduction %, faces, solids, volume on success; the
DECLINED/FIDELITY reason on failure) and `decimate_lines` (the raw
progress ladder + diagnostic lines joined with " | ", capped ~2000
chars). The on-screen note is clipped mid-string to ~140 chars; the CSV
keeps the full text.

## Inputs & outputs

Accepted inputs: `.stl` `.3mf` (trimesh) and `.step` `.stp` (triangulated
via cadquery). Output must end in `.step`/`.stp` (Dustin's decision,
2026-12-30: the pipeline stays in the STEP family). Outputs are always
`<input stem>.step` in the destination folder unless a collision policy
renames them.

## Troubleshooting

- `python: can't open file '...decimate.py'` → Working dir doesn't point
  at the repo root (the folder containing `decimate.py`).
- Every row `USAGE` with a tolerance error → the Planar tolerance field
  holds a non-numeric/negative value; the GUI now warns before spawning,
  so check for a custom command template overriding it.
- Rows stuck at `Queued` → a batch is already running (Run button is
  disabled until it finishes or is cancelled).
- `DECLINED` on a known-good fixture → check the snippet column: an
  open/non-manifold input declines at the STEP-sewing stage (input
  defect), not at decimation.