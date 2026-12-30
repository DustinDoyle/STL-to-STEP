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
**Layer 3 status (2026-12-29, later):** pipeline side IMPLEMENTED by
Dustin/Grok in `ae40eb2` (`fidelity.check(..., collector=None)` +
trailing `reason=...` on the main-path RESULT line, main.py:1037-1039;
`tests/test_fidelity_reasons.py` 8/8). **GUI side IMPLEMENTED same day**
(Change 3 below, as approved by Dustin): `fidelity_summary()` prefers the
`reason=` token (`[deviation,volume] ...` prefix + prose detail), prose
parse kept as fallback for the token-less Phase-2 paths (main.py:740
spheroid-declined emitter; collector-less --skip-fillets/--skip-chamfers
checks :479/:616). Verified: GUI smoke all pass (+5 Layer-3 checks),
real exit-4 stdout end-to-end. Phase 2 (token coverage of the remaining
emitters) still deferred.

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

### Layer 3 — machine-readable exit-4 reasons (PRECISE PLAN, awaiting Dustin's sign-off)

Touches `fidelity.py` + `main.py` (Dustin's files) → plan-first, not
implemented. Goal: the GUI (and CLI users) get exit-4 *reasons* from a
stable machine-readable token instead of parsing prose.

#### Design history (why a `metrics` param existed and vanished)

`94bbf22` added `fidelity.check(input_path, solids, metrics=None)` (per-body
dicts: deviation / volume_error / topology) so its assemble path could
**prefer a smooth solid with worse volume error**. Dustin's revert `2e19aef`
removed that param as part of unwinding 94bbf22's *candidate-preference*
behavior (the Shoulder_Pad fix moved to `sculpted_plate.py`). The proposal
below is orthogonal: **report-only, no candidate logic, no behavior change**.

#### Token set (derived from the same conditions that build `issues`)

`fidelity.check` builds `issues` from exactly four per-body conditions plus
two early exits — each maps 1:1 to a token:

| condition (fidelity.py, check())            | token      |
|---------------------------------------------|------------|
| volume error > MAX_VOLUME_ERROR (2%)        | `volume`   |
| Euler/closed-flag mismatch                  | `topology` |
| output surface not closed/manifold          | `manifold` |
| surface deviation > limit                   | `deviation`|
| body-count mismatch (early)                 | `count`    |
| no bodies to compare (early)                | `empty`    |

#### Change 1 — `fidelity.py` (~12 lines, additive)

```python
def check(input_path, solids, collector=None):
```
- `collector` is a **dict the caller owns**; each `check()` call **replaces**
  its contents (never appends), so a caller can pass the same dict through a
  sequence of candidate checks and read the verdict of the *last* check:
  - `collector["reasons"]`: sorted list of tokens (empty list = PASS).
  - `collector["worst"]`: dict of the worst failing body's numbers
    (`volume_error`, `deviation`, `limit`, `euler_in`, `euler_out`) — powers
    richer notes later; unused in Phase 1.
- Default `None` → **zero behavior change**; all 10 existing call sites
  (main.py ×8, cavities.py ×2, planar_polyhedra.py, sculpted_plate.py,
  spheroid.py) keep working untouched.
- Stdout is **byte-identical** (body lines, WARNINGs, PASS/FAIL all
  unchanged). Reasons are collected in-memory only, from the same boolean
  conditions that append to `issues` — never parsed from strings.

#### Change 2 — `main.py` main path (~8 lines, Phase 1 = main path only)

- Before the fidelity block (~:862): `metrics = {}`; pass it to the main
  `fidelity.check(work, solids)` and to the candidate checks at :880/:917/
  :962/:988 (same dict — last check wins, matching the final `solids` the
  RESULT line reports, including the retained-superior-fallback case).
- At the main-path `RESULT: FIDELITY_FAILED` (~:1028), append:
  ` reason=` + `,`.join(metrics["reasons"]) → e.g.
  `RESULT: FIDELITY_FAILED exit=4 in=... out=... solids=1 volume=... (output retained for inspection) reason=volume,deviation`
- Token goes at **end of line**, after the existing parenthetical.
- **Deferred (Phase 2, optional):** the other three FIDELITY_FAILED emitters
  — :492 (`--skip-fillets`), :630 (`--skip-chamfers`), :740 (spheroid; the
  check lives inside `spheroid.recover`, so it needs a spheroid.py change
  too). They keep the prose today; the GUI fallback below covers them.

#### Change 3 — `stl_to_step_gui.py` (~20 lines)

- New `_FIDELITY_REASON_RE = re.compile(r"RESULT: FIDELITY_FAILED .*? reason=([a-z,]+)")`.
- `fidelity_summary()`: if the token is present, the note's reason list
  comes from it (`volume, deviation`); otherwise the current prose parse
  (unchanged fallback → skip-fillets/chamfers/spheroid exits and any future
  format drift still render).

#### Compatibility audit (verified 2026-12-29)

- `run_local_tests.py` `RESULT_RE` = `^RESULT: (?:OK|FIDELITY_FAILED) exit=(\d+) .*?solids=(\d+) volume=(NUM)` —
  **no end anchor** → appending `reason=...` is safe; CSV schema unchanged
  (Phase 2 option: a `reason` column = schema change, deferred).
- `work/gen_golden.py` keys on returncode + geometry hashes, never parses
  RESULT lines → **no golden-ledger churn**.
- Only stdout-format assertion in tests: `tests/test_cavities.py:82`
  (`deviation max=` from the fidelity *body* line) → body lines unchanged.
- `tests/test_skip_fillets.py` / `test_units.py` use substring/`volume=`
  regexes → unaffected.
- `fidelity.check` return type unchanged (bool).

#### Tests + verification loop (when implemented)

1. New unit tests: synthetic solids → `collector["reasons"]` matches the
   failing conditions (volume/deviation/topology/count cases);
   `collector=None` behavior unchanged; last-check-wins across sequential
   calls.
2. GUI parser checks in `work/gui_smoke.py`: token preferred, prose
   fallback, garbage → None (extend the existing 109-check suite).
3. Integration: run `main.py` on a fast known exit-4 input
   (`fixtures/synthetic_revolved/torus_fillet_spherical_dome_rotated.step`,
   3.8 s) → assert the RESULT line carries `reason=`.
4. Regression: `py_compile` on the three files; `tests/test_cavities.py`,
   `test_units.py`, `test_skip_fillets.py`; full pytest once; golden-pin
   2/2 (proves no ledger impact); one targeted tier run (CSV unchanged).

#### Risks

- **Low.** Stdout body lines untouched; only one line grows a trailing
  token. Worst case (a missed parser) degrades to the existing prose
  fallback, never to a wrong verdict. Geometry untouched → no fidelity/
  golden/tier behavior change. The only "churn" is the RESULT-line format
  itself, which every consumer has been audited above.

#### Effort

~40 lines of product code (fidelity ~12, main ~8, GUI ~20) + ~80 lines of
tests. One short session including the full verification loop.

**Recommendation:** worth doing now that Layers 1+2 are in and stable — it
retires prose parsing as the *primary* path while keeping it as fallback.
Phase 1 (main path) is the high-value 80%; Phase 2 only if CLI parity for
skip-fillets/chamfers/spheroid exits is wanted. **Awaiting Dustin's go.**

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

## 8. Design note: exit code for the recovery paths (Dustin's question, 2026-12-29)

**RESOLVED (2026-12-29):** Dustin implemented option B as `aa88284`
(exit 5 = APPROXIMATED, keyed on the outcome; `RESULT: APPROXIMATED
exit=5 ... recovery=simple kind=localized|prism` + one-shot NOTE;
`--skip-fillets/--skip-chamfers` preserve exit 5). The GUI side landed
the same day (status/note/CSV/help entries, smoke 147/147), and
`run_local_tests.py` + `work/track_runs.py` learned the new RESULT
line. This section remains the design record.

_Asked after `4e52ca6` landed: "should we, or should not we, have more exit
codes for when the simple or mix or best paths are picked in the recovery
logic. For example, should they be exit code 5? Also what should the output
say to help the user understand what happened, similar situation to now with
exit code 4."_

### The problem with the status quo

`4e52ca6`'s simple policy turns exit 4 (retained output) and exit 2 (decline,
no output) into **exit 0** when an approximation applies — and Dustin's own
STATE entry flags the catch: "exit 0 means an approximation was applied, not
that fidelity passed."  But exit 0 currently carries a stronger invariant
everywhere else in the repo: **"the output passed the fidelity gate."**  The
GUI batch table shows it as OK, the summary line counts it in `OK: N`, and
`if rc == 0` consumers accept it as a good part.  An approximation is by
construction NOT expected to pass the gate (recovery.py prints exactly that:
"an approximation is not expected to pass"), so recovery's exit 0 silently
breaks the one invariant the gate exists to protect.

### Options considered

**A. Status quo (exit 0, annotate the output only).**  No API change; only
stdout/log readers can tell an approximation from a faithful pass.  Weakest —
the conflation is exactly what the exit-code system exists to prevent.

**B. ONE new code — `5 = APPROXIMATED` (recommended).**  "An approximation
was applied and the fidelity gate did NOT pass on the final output."  The
taxonomy becomes a clean 4-state description of the FINAL OUTPUT (not of the
path taken):

| code | meaning | user action |
|------|---------|-------------|
| 0 | OK — faithful, passed the gate | use it |
| 2 | DECLINED — no output | fix the input / different tool |
| 4 | FIDELITY_FAILED — best-effort analytic output, gate failed, no approximation | inspect; may be usable |
| 5 | APPROXIMATED — approximation applied (recovery mode), gate not passed | REVIEW before use |

Both simple paths (localized region edit, whole-body prism) map to 5: one
code = one user action (review).  5 is free (main.py constants stop at 4;
convert_3mf uses 1-2).  Stable as mix/best land: any mode that applies an
approximation and doesn't pass the gate -> 5; a future mode that somehow
passes the gate -> 0; can't approximate -> keeps 2/4 (no relabeling, same
principle recovery.py already follows).

**C. Per-mode / per-path codes (5=localized, 6=prism, 7+=...).**  Not
recommended: codes should be actionable categories, not a log.  The kind
(localized vs prism) never changes the user's action — it belongs on the
RESULT line, where it already is (`--recovery=simple localized
approximation`).  Every extra code is another table entry and another
adoption burden.

**D. Keep exit 0, make the RESULT line machine-distinguishable** (e.g.
`RESULT: APPROXIMATED exit=0 ... recovery=simple`).  The minimal-change
middle ground if the `rc == 0` API must stay stable: GUI and log parsers can
distinguish, but rc-only consumers still conflate.  If Dustin wants to avoid
touching recovery's exit contract at all, this is the fallback — but it only
half-solves the problem.

### What the output should say (the exit-4 parallel)

Exit 4's lesson (Layers 1-3 above): the code alone is not enough — the
output must carry the numbers and a plain-English line.  Same for 5:

1. **RESULT line** (recovery.py's two `RESULT: OK` emitters -> `APPROXIMATED`;
   minimal diff keeps Dustin's suffix style, plus Layer-3-style machine
   fields at end of line):
   `RESULT: APPROXIMATED exit=5 in=... out=... solids=12 volume=11239.1832 recovery=simple kind=localized`
   (or prose-suffix variant: `(--recovery=simple localized approximation;
   fidelity gate NOT passed — review before use)`).
2. **Console note** (printed once, parallel to the exit-4 messaging):
   `main: NOTE: exit 5 — an approximation was applied (--recovery=simple,
   localized region edit); the fidelity gate was NOT passed.  The output may
   contain filled pockets or prismatic stand-ins; compare the logged
   before/after metrics and inspect the STEP before use.`
3. **Retention paths unchanged**: approximation declined/not-improving keeps
   exit 4/2 exactly as now.

GUI side (small, mine — only once the code lands): `_MAIN_PY_EXIT_HELP[5]`
entry ("APPROXIMATED — ... inspect before use"), note column
`Exit 5: approximation applied — <kind>`, status column "Approximated"
(distinct from OK/Error), CSV keeps the full RESULT line, summary line gains
`Approximated: K`.  Until then an unknown 5 degrades safely to the generic
"conversion command failed (exit code 5)" (explain_exit_code fallback).

### Adoption checklist + risk (Dustin's call — his code)

- main.py: `EXIT_APPROXIMATED = 5`; recovery.py returns it on the two success
  paths instead of `EXIT_OK`; two RESULT emitters updated.
- tests/test_recovery.py: the 23 exit-0 assertions need updating (~54 s run).
- GUI: help-table + note + status + summary (~30 lines + smoke checks).
- README exit-code section (Dustin's 4e52ca6 added --recovery there).
- **Risk:** any downstream `if rc == 0` that (implicitly) accepts
  approximations will now reject them.  That is arguably the point — but it
  is a behavior change to code Dustin just landed and deliberately chose
  exit 0 for, so: recommendation is B, fallback is D, and the decision is
  his.  Do NOT add per-mode codes (C) either way.