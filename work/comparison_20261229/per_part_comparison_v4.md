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
