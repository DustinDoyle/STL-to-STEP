# PLAN: useful exit-code-4 feedback in the GUI

**STATUS (2026-12-29): Layers 1+2 IMPLEMENTED** — GUI-only, verified
(`work/gui_smoke.py` 109/109; `test_units.py` + `test_planar_polyhedra.py`
33 passed). `fidelity_summary()` / `fidelity_lines()` / `_clip_middle()`
live in `stl_to_step_gui.py`; the exit-4 Note leads with the parsed
digest. Deviations from the draft below: **(a)** batch reports
consolidated to **csv-only** per Dustin ("having only a .csv created
would be cleaner"; grep-verified nothing in the repo reads them) — the
.json/.md writers are gone and the csv gains `fidelity_summary` +
`fidelity_lines` columns; **(b)** the skip-context marker is
"deviation at omitted … is intentional" (main.py:477, 605), NOT the
"keeps exit 0" line — that one only prints on exit-0 runs
(main.py:483-491) and so can never accompany FIDELITY_FAILED;
**(c)** numeric regex fields are `\S+` + inf/nan-tolerant parsing.
**Layer 3 NOT implemented** — pending Dustin's sign-off (touches
main.py/fidelity.py + run_local_tests.py RESULT_RE + skip tests).

_Drafted 2026-12-29 at Dustin's request: "make exit code 4 in the gui more
useful to the end user — what info is reasonably available (volume
discrepancies, max deviations, other)? Is this already in the output docs?
Could a short version be in the output line?"_

## 1. What exit 4 is, and what data already exists

`main.py` exit codes: 0=OK, 1=ERROR, 2=DECLINED, 3=USAGE, **4=FIDELITY**
(`EXIT_FIDELITY`, main.py:73). Exit 4 = the reconstructed STEP did not match
the input within the fidelity tolerance (volume ≤2%, deviation, topology).

**The numbers Dustin wants already exist — they are printed to stdout by
`fidelity.check()` (fidelity.py:295-379) and then thrown away.** Per body:

```
fidelity: body 0 -> solid 0: FAIL volume=763200.0000 -> 751234.5000 mm3
  (error 1.566%) Euler=-2 -> 0 genus=1 -> 0 topology=MISMATCH
  deviation max=3.4210 mm (in->out 3.4100, out->in 3.4210, limit 0.2500)
WARNING: fidelity body 0: volume error 1.566% > 2.000%
WARNING: fidelity body 0: surface deviation 3.4210 mm > 0.2500 mm
fidelity: FAIL (1.234 s)
```

Also available on the failure paths:
- body-count mismatch (`fidelity: input bodies=N output solids=M` + WARNING)
- unmatched input bodies / extra output solids (with their volumes, Euler)
- output not closed/manifold
- `fidelity.final_unfilled_volume_message()` — net volume-deficit diagnostic
  (already wired into main.py's gap-diagnostics path, main.py:1005-1015)
- `fidelity.check(..., metrics=[...])` can collect structured per-body dicts
  `{"deviation", "volume_error", "topology"}` (added `94bbf22`; today only the
  golden/tier tooling uses it)
- main.py's `RESULT: FIDELITY_FAILED exit=4 ... solids=N volume=V` line has the
  OUTPUT volume + solid count, but no input volume, no deviation, no reason.

## 2. Where it shows up today (and where it doesn't)

| Surface | Exit-4 content today |
| --- | --- |
| main.py stdout | Full per-body fidelity diagnostics (the rich block above) — transient |
| GUI note column | Generic one-liner only: "Exit 4: fidelity gate failure — the reconstructed STEP did not match the input within tolerance (volume/topology/deviation)". `explain_exit_code()` receives `stdout_text` but only mines it for exit-2 DECLINED details; exit-4 stdout is captured (stl_to_step_gui.py:1201) and **discarded** |
| GUI batch table | Columns File/Status/Time/OutKB/Exit/Note — same generic note |
| Batch reports csv/json/md | Only `stderr_snippet` (240 chars). **stdout is never saved** → exit-4 rows carry no numbers anywhere |
| Golden ledger / tier CSVs | `work/golden_outputs.json`, `run_local_tests.py` CSV (rel_err_pct, max_dev_mm) — verification artifacts, not user-facing run outputs |

**Answer to "is this already in the output docs?": no.** The numbers exist only
in stdout, which nobody persists. The tier runner (`run_local_tests.py:37-44,
624-635`) already proves stdout parsing is reliable: `RESULT_RE` +
`deviation max=` regex → `max_dev_mm`/`rel_err_pct` CSV columns. The fidelity
f-strings are deterministic, so the same patterns can be reused verbatim in
the GUI.

Single-file and batch runs share one worker (`_run_worker`, stl_to_step_gui.py:
1073→1133), so one fix covers both.

## 3. Proposed design

### Layer 1 — one-line summary in the note column (the "output line"), GUI-only

New pure helper in `stl_to_step_gui.py`:

```python
_FIDELITY_BODY_RE = re.compile(
    r"fidelity: body (\d+) -> solid (\d+): (FAIL|PASS) "
    r"volume=([\d.]+) -> ([\d.]+) mm3 \(error ([\d.]+)%\) "
    r"Euler=(-?\d+) -> (-?\d+) genus=(\S+) -> (\S+) "
    r"topology=(\S+) deviation max=([\d.]+) mm .*limit ([\d.]+)\)")

def fidelity_summary(stdout_text: str) -> str | None:
    """One-line human summary of fidelity failures parsed from main.py
    stdout; None when nothing parseable is present."""
```

- Parse the last FAIL body line(s) + `WARNING: fidelity` lines + body-count
  mismatch + unmatched/extra-solid warnings.
- Compose ONE line, e.g.:
  `volume 1.57% (763,200.00 → 751,234.50 mm³), deviation 3.42 mm > 0.25 mm limit, topology mismatch (Euler −2 → 0)`
- Multi-body: `2/3 bodies failed; worst: volume −1.57% (…), deviation 3.42 mm`.
- Unfilled-volume WARNING → `net volume deficit 12,345.67 mm³ (1.62%)` token.
- `--skip-fillets/--skip-chamfers` context: if stdout carries the
  "main: --skip-X keeps exit 0 …" marker while the final RESULT is
  FIDELITY_FAILED, prefix `intentional simplification deviation:`.
- Exit-4 note becomes: `Exit 4: fidelity gate failure — <summary>`.
  Keep ≤ ~140 chars (truncate mid with "…"); the note column already handles
  long exit-2 notes.
- **Robustness:** whole parser wrapped in try/except; on any parse failure or
  missing lines → return None → current generic message unchanged. The GUI can
  never crash on pipeline output-format drift.

### Layer 2 — batch reports keep the numbers (csv/json/md)

- Worker adds to each result record:
  - `fidelity_summary`: the Layer-1 one-liner (exit 4 only; None otherwise)
  - `fidelity_lines`: stdout lines starting with `fidelity:` / `WARNING:
    fidelity` / `RESULT:`, joined, capped ~2000 chars (full context for later)
- csv gains a `fidelity_summary` column; json payload gains both fields; md
  Note column already renders the summary via the note text.
- Optional (cheap, same parse): record the summary for exit-0 runs too (fidelity
  PASS numbers are useful QA data) but only DISPLAY it for failures.
- Reports remain opt-in (`write_reports` setting) — unchanged behavior.

### Layer 3 (OPTIONAL — needs Dustin's sign-off: main.py/fidelity.py are his)

Pipeline-side machine-readable summary so the GUI (and CLI users) don't parse
prose:
- `main.run` passes `metrics=[]` to the main-path `fidelity.check` and appends
  `reason=volume,topology,deviation` tokens (or one `CADREV_FIDELITY: {json}`
  line) to the `RESULT: FIDELITY_FAILED` line.
- Pros: robust, benefits CLI too, future-proofs format changes.
- Cons: touches his files; anything asserting on RESULT-line format must be
  updated (`run_local_tests.py RESULT_RE`, skip-fillets/chamfers tests). Zero
  geometry risk (stdout-only) but golden/tier test churn.
- **Recommendation: skip for now.** Layers 1+2 deliver ~90% of the value with
  zero pipeline risk. Revisit if Dustin wants CLI parity or the stdout format
  becomes unstable.

## 4. Edge cases

- Exit 4 with no fidelity lines (exception inside the gate, `--no-fidelity-
  check` oddities) → generic message (parser returns None).
- Output retained for inspection (main.py:1016-1018 already says so) → note
  can add `output retained for inspection` (it's in the RESULT line text).
- `convert_3mf.py` template: exit 2 has its own meaning; no change (the
  fidelity parser only fires for main.py-template runs that printed fidelity
  lines — the summary is keyed on stdout content, not the template).
- Cancelled runs: unchanged (no exit code).

## 5. Tests (when implemented)

- `work/gui_smoke.py`: parser unit checks with synthetic stdout blocks —
  single FAIL body, multi-body worst-of, body-count mismatch, unmatched
  solids, unfilled-volume warning, skip-fillets context marker, garbage input
  (→ None), empty stdout (→ None); exit-4 note composition; report fields
  (`fidelity_summary` in csv/json/md); real-stdout regression sample captured
  from an actual golden/tier run.
- `py_compile` + smoke + `tests/test_units.py` / `test_planar_polyhedra.py`
  (GUI-source-reading tests; run after edits settle, not mid-pytest).
- No pipeline changes → no golden-pin/tier re-verification needed.

## 6. Out of scope / not doing

- No new dialog window for the full log (possible later extension: the captured
  stdout is already in memory; a "show details" popup with the raw fidelity
  block is a small add-on if Dustin wants it after seeing Layer 1).
- No changes to main.py, fidelity.py, run_local_tests.py, or the golden
  ledger in Layers 1+2.
- Exit codes 1/2/3 notes stay as they are (2 already has stdout mining).

## 7. Size estimate

- Layer 1: ~60-70 lines in `stl_to_step_gui.py` (helper + note wiring) + ~35
  smoke checks.
- Layer 2: ~30 lines (worker record + report fields) + ~15 smoke checks.
- Total: one session, GUI-only, no pipeline verification burden.