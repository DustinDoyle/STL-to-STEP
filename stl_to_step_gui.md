# stl_to_step_gui.py — batch GUI for the cadrev pipeline

Tkinter batch front-end for `main.py` (mesh/STEP → reconstructed STEP).
Target platform Windows 11; runs anywhere Python + Tk run.

## Running

Activate the venv, then from the repo root:

```
python stl_to_step_gui.py
```

Drag-and-drop was removed on 2026-12-27 (Dustin, "for now"): the GUI no
longer imports `tkinterdnd2` and has no drop zone. File intake is via
**Add Files…** (standard parented file dialog), **Paste Paths…**, or
**Ctrl+V** anywhere outside a text field (see the WSL2 note below).

**WSL2 caveat:** under WSLg, dragging files from Windows Explorer into
the GUI shows Explorer's red "no entry" circle — WSLg does not bridge
OLE file drops (`CF_HDROP`) across the RDP boundary, so no drop target
ever exists on the Linux side. This is a WSLg limitation, not a GUI bug.
The text clipboard *is* bridged, so on WSL use **Paste Paths…** (or
**Ctrl+V** anywhere outside a text field): copy paths in Explorer
(Shift+right-click → *Copy as path*, or copy the address bar), paste
into the box, and `C:\…` paths are translated to `/mnt/c/…`
automatically. A pasted folder queues the `.stl`/`.step`/`.stp`/`.3mf`
files it contains. Under WSL the drop-zone text says as much.

## UI areas

| Area | What it does |
| :--- | :--- |
| **Command template** | Command run once per queued file, from the Working dir. Placeholders: `{input}` `{output}` `{units}` `{tolerance}` `{schema}` `{extra}`. `{units}`/`{tolerance}`/`{schema}` are reserved — `main.py` accepts and ignores them for now. |
| **Working dir (main.py folder)** | The folder the command runs in. Point it at the cadrev repo folder — the one containing `main.py`. Defaults to *this script's own folder*, so launching from anywhere works. |
| **Units / Tolerance / STEP Schema** | Feed the reserved placeholders above; currently no-ops. |
| **Extra args** | Free text appended to every command (or substituted for `{extra}` when the template uses it). E.g. `--min-fam 20`. |
| **Destination folder** | Where converted `.step` files and the batch reports are written. Defaults to `<repo>/output_step`. |
| **If file exists** | Collision policy: Ask (prompt per file — Overwrite / Change Name / Skip buttons) / Auto-increment (`name_001.step`, …) / Overwrite / Skip. The Ask prompt and the Batch Complete summary are custom dialogs (a native messagebox can't relabel buttons or widen); messages render unwrapped so every line fits on one row. |
| **Queue table** | One row per queued file: Input File, Status, Time (s), In (KB), Out (KB), Exit, Output/Error Snippet. Status/time/in/out/exit are deliberately narrow so the snippet column starts wide; only the snippet column stretches when the window is resized. |
| **Paste Paths…** (button / Ctrl+V) | WSL2-friendly intake: paste paths copied from Windows Explorer (one per line or `;`-separated, quotes optional); Windows drive paths become `/mnt/<drive>/…`. Missing entries are counted in the status line, never silently dropped. |
| **Hover tooltips** | Every config field has one (tkinter has no native tooltip; a small hover helper lives in this file). |

Every config field also shows a hover tooltip explaining what it does.

## Settings persistence

Batch-table column widths and main-window position/size are saved to
`gui_settings.json` next to this script when the window closes normally,
and reloaded on the next open (stdlib `json`, no extra dependencies; the
file is git-ignored). A missing or corrupt file simply falls back to the
built-in defaults; saved window geometry is validated against the
currently detected monitors before being restored.

## Status column ↔ exit codes

`main.py` exit codes (defined at the top of `main.py`, one place to
change): **0** OK · **1** ERROR (crash/unreadable) · **2** DECLINED
(pipeline ran, 0 reconstructable solids) · **3** USAGE (bad args/
extension) · **4** FIDELITY_FAILED (output didn't meet the per-body
fidelity gate; `--no-fidelity-check` disables it). The GUI maps exit 0
→ `OK`, any nonzero → `ERROR`; a DECLINED (2) therefore shows as ERROR
with the pipeline's own `DECLINED: …` line in the snippet column.

## Reports

Each batch writes one CSV file to the destination folder, stamped
`conversion_report_<YYYYmmdd_HHMMSS>.csv`: one row per input file with
the full stderr snippet, plus two fidelity columns —
`fidelity_summary` (one-line digest of a fidelity-gate failure: worst
body's volume error, deviation vs. limit, topology mismatch, body-count
mismatch, net volume deficit) and `fidelity_lines` (the raw fidelity /
RESULT stdout lines, joined with " | ", capped ~2000 chars). The
on-screen note is clipped mid-string to ~140 chars; the CSV keeps the
full text. (Earlier versions also wrote a redundant `.md` table and a
`.json` copy; both were dropped 2026-12-29 — nothing consumed them.)

## 3MF / STEP inputs

The file picker accepts `.stl` `.step` `.stp` `.3mf`. `.3mf` is read by
`io3mf.py` (stdlib reader: units scaled to mm, item transforms applied,
winding kept outward) and fed through the same mesh pipeline; STEP goes
through the B-Rep face path. Honest DECLINED (exit 2) on inputs with no
reconstructable features is expected pipeline behavior, not a crash.

**`.3mf` → `.stl` conversion (no GUI mode yet):** the standalone CLI
`convert_3mf.py` at the repo root converts a `.3mf` plate to conditioned
binary `.stl` meshes (one per body by default, or `--merge-plate` for a
single soup; `--inspect` for metadata, `--batch DIR` for a whole folder,
`--emit-manifest` for a JSON part report). The GUI's own conversion mode
remains a future feature (STATE 7 #16); until then use the CLI or the
GUI's **Extra args** field with a custom command template.

## Future (Dustin, 2026-12-27 — not started)

- **Options window** (more options to be added later)
- **Dark mode**
- `.3mf` → `.stl` conversion *mode* in the GUI (STATE 7 #16; the CLI
  `convert_3mf.py` covers the conversion since 2026-12-27 night — GUI
  mode still not started)
- Possibly: distinct Status for DECLINED (exit 2) vs ERROR

## Troubleshooting

- `python: can't open file '...main.py'` → Working dir doesn't point at
  the repo root (the folder containing `main.py`).
- Red "no entry" circle when dragging from Windows Explorer (WSL2) →
  WSLg doesn't bridge file drops; use **Paste Paths…** / Ctrl+V or
  **Add Files…** instead (see the WSL2 caveat above). Drag-and-drop was
  removed from the GUI entirely on 2026-12-27 for this reason.
- Rows stuck at `Queued` → a batch is already running (Run button is
  disabled until it finishes or is cancelled).