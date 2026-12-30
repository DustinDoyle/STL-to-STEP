# v4 addendum — after = Dustin's `6729f61` (toroidal fillet detector)

Dustin pushed `6729f61` ("Add general toroidal fillet detector and drafted
lengthwise runouts (Shoulder_Pad PASS)") while the original capture was
running. The committed snapshot (`per_part_comparison.csv/.md`) records
the requested window (before `011ed61` vs after `2d7dd49`); this addendum
extends the **after** side to `6729f61` with the same method: live runs
in an isolated worktree (`/tmp/opencode/cadrev_after_v4`, same 63
fixtures via `gen_golden.py --only`, same tooling, inbox/ copied in,
isolated TMP), then full pytest -v + junit and full tier.

## Per-part: before (`011ed61`) vs v4 (`6729f61`)

* **62/63 parts byte-identical** (same exit + geometry hash) — unchanged
  from the original comparison (the other 62 were already identical
  between `011ed61` and `2d7dd49`).
* **Only `inbox/Shoulder_Pad.stl` changed**:
  * exit **4 → 0 (PASS)**
  * volume 28,737.263087 → **27,347.860614** mm³ (GT +0.479%)
  * area 6,984.135067 → 7,112.774093 mm²
  * faces 30 → **68** (CYLINDER:14,PLANE:8,TORUS:8 →
    CYLINDER:35,PLANE:25,TORUS:8 — pure analytic, 0 BSPLINE)
  * manifold True → True; hash `eb85b79e933d` → `85e6c78ccd8d`
  * tier max deviation 1.6720 → 0.5324 (`2d7dd49`) → **0.3880 mm**
    (vs 0.4456 limit) — tier verdict XFAIL → **XPASS** ("now passes;
    consider promoting to passing" — registry promotion is Dustin's
    call; Shoulder_Pad GT is currently marked permanently-failing).
* **Ledger cross-check:** the live v4 capture matches Dustin's committed
  `6729f61` ledger exactly — 63/63, 0 mismatches (his regen reproduces).

## All-input coverage — every on-disk part, both sides (Dustin's follow-up)

Question: *"How many stl/3mf/step input files had different outputs after
the torus fillet code was added? Did you test every last part in fixtures
(and subfolders)?"*

**Answer: exactly 2 of 155 inputs changed — both are the same
byte-identical Shoulder_Pad mesh (`fixtures/stl/Shoulder_Pad.stl` +
`inbox/Shoulder_Pad.stl`, 437,084 bytes, same sha256), exit 4 → 0.
The other 153 are identical** (same exit code + geometry hash).

Method (beyond the 63-fixture ledger): `run_full_inputs.py` hashed the
**92 non-ledger on-disk inputs** (fixtures/** + inbox/**, minus the 63
ledger fixtures) in both isolated worktrees — `2d7dd49` (= `6729f61^`)
vs `6729f61` — using the exact `gen_golden.py` method (subprocess
`main.py` run, timestamp-normalised SHA256 of the output STEP,
fingerprint → geometry hash). 8 workers/side, isolated TMP,
single-threaded env. Results: `logs_v4/full_inputs_{before,after}.json`
(92 entries each; exit census after: 44 × exit 0, 16 × exit 2 declined,
32 × exit 4 fidelity-rejected-with-output; 76 real geometry hashes).

* **91/92 identical**; the only change is `fixtures/stl/Shoulder_Pad.stl`
  (exit 4 → 0; after hash `85e6c78ccd8d…`, fingerprint 68 faces
  CYLINDER:35/PLANE:25/TORUS:8, vol 27,347.860614 mm³ — matches the
  ledger's `inbox/Shoulder_Pad.stl` numbers exactly).
* Together with the ledger comparison (62/63 identical, `inbox/
  Shoulder_Pad.stl` 4 → 0): **153/155 identical, 2 changed (Shoulder_Pad
  ×2 copies)**. No other input — STL, 3MF or STEP — changed exit code,
  volume, area, face counts, or geometry.
* **Harness bug found + fixed mid-run (no conclusion affected):** the
  first pass named outputs `out_<input>` keeping the *input* extension;
  `cq.exporters.export()` picks the format from the **output** extension,
  so `.stl`/`.3mf` inputs got STL/3MF bytes written where main.py
  re-imports STEP → 38 spurious exit-1 "STEP File could not be loaded"
  (identical both sides, so the first-pass diff was still apples-to-apples,
  but those files had no real geometry hash). Fixed: outputs are always
  `out_<input>.step` (input extension stripped). The golden-ledger
  comparison never had this bug (`gen_golden.py` always writes `.step`).
  Both sides were re-run clean after the fix; the numbers above are from
  the clean runs.

> **Postscript (same day):** Dustin pushed `bc66785` (Shoulder_Pad v5 —
> analytic groove edge fillets) after this comparison window;
> Shoulder_Pad's output changed again (regenerated ledger: 80 faces,
> 27,231.418 mm³ = +0.052% vs mesh, dev 0.3172 mm — still exit 0,
> re-verified live at `bc66785`). The all-input answer above applies to
> the requested window (`2d7dd49` → `6729f61`); `bc66785` changes are
> confined to the sculpted-plate fallback path (gated: watertight
> single-body 4-corner-torus plate + fidelity failure), so the other
> 153 inputs are unaffected by construction (not re-run).

## Per-test-package

* **pytest** (`logs_v4/pytest_v4.log` + `.xml`): **276 passed / 3
  skipped** (279 cases; worktree shows 3 skips vs the main tree's 2 —
  empty `out/`). vs the `2d7dd49` tree (277 cases): **+2 new tests, both
  PASS** (`test_toroidal_fillet_top_face_full_ring`,
  `test_toroidal_fillet_side_face_and_3d_rotated`), 0 removed,
  **0 result flips** (8 pipeline stock-file IDs are path-renamed pairs).
  Main tree at the pushed HEAD (`607acd6`): **277 passed / 2 skipped /
  0 failed** (21:10).
* **full tier** (`logs_v4/tier_v4.log` + `tier_v4_out/`): **369 PASS /
  4 FAIL / 5 XFAIL / 1 XPASS / 3 SKIP** (382 entries) vs 367/4/6/0/3 at
  `2d7dd49`. Deltas: pytest stage +2 PASS (the new toroidal tests),
  Shoulder_Pad XFAIL → XPASS (PASS-equivalent, counted separately);
  the 4 FAILs are the same known user-GT harness failures
  (Chair_Tray, Filament_Feeder_Meshbody, Part_Holder, Tent_Frame);
  all other 103 non-pytest entries unchanged.
* `logs_v4/golden_v4.log`: 63-fixture capture (61 with output;
  Shoulder_Pad exit 0, 27.5 s).
* `logs_v4/tier_v4_runs.csv`: the 54 e2e rows (GT volumes + deviations).
* `v4_live_ledger.json`: the fresh 63-fixture v4 ledger.

## Main-tree verification at the pushed HEAD (`607acd6`)

* golden pin `CADREV_GOLDEN=1`: **2/2 passed** (436 s)
* full pytest: **277 passed / 2 skipped / 0 failed** (1270 s)
* `work/gui_smoke.py`: **109/109**; units+planar+analytic_relief+
  shoulder_pad: **41 passed**
