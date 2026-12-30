# Before/after comparison of Dustin's latest commits (one-off)

Dustin's request (2026-12-29): *"Before pulling any new commits make sure
that we have logs for all test packages that we can compare the new changes
to. I want a comparison of every part in every test before and after the
latest change. This comment doesn't modify any rules going forward, just
making sure for this latest commit."*

This directory is a **one-off snapshot** for Dustin's commits `2e19aef` +
`2d7dd49` (analytic relief + Shoulder_Pad rework + regenerated golden
ledger). It is not a standing rule; future comparisons can be built the
same way but are not required per-commit.

> **Update (same day):** Dustin subsequently pushed `6729f61` (toroidal
> fillet detector + drafted runouts) which flips Shoulder_Pad to
> **PASS (exit 0)** and regenerates the ledger. This snapshot records
> the requested window (up to `2d7dd49`); the extended after-side
> capture at `6729f61` (same method, `logs_v4/`) is **complete — see
> `per_part_comparison_v4.md`** (62/63 identical; Shoulder_Pad exit
> 4→0, dev 0.3880 mm, tier XPASS; +2 toroidal tests, 0 flips; live
> capture matches his committed ledger 63/63). Commit hashes in this
> directory (`e1d2411`, `1a14210`) are the pre-rebase originals; after
> rebasing onto `6729f61` they are `9919a6b` + `da41d69` (pipeline
> content unchanged — GUI/docs only).
>
> **Follow-up (all-input coverage):** every on-disk pipeline input was
> then compared both sides — the 63 ledger fixtures (above) **plus the
> 92 non-ledger inputs** (`run_full_inputs.py`, same hash method;
> `logs_v4/full_inputs_{before,after}.json`). Result: **2 of 155
> changed — both copies of the byte-identical Shoulder_Pad mesh**
> (`fixtures/stl/` + `inbox/`, exit 4 → 0); 153/155 identical. Details +
> a fixed output-extension harness bug (no conclusion affected):
> `per_part_comparison_v4.md` § "All-input coverage".

## What was compared

| side | tree | commit | pipeline state |
|---|---|---|---|
| before | `/tmp/opencode/cadrev_before` (detached worktree) | `011ed61` | identical to verified-green `6e56659` (011ed61 is docs-only) |
| after | `/tmp/opencode/cadrev_after` (detached worktree) | `e1d2411` | == Dustin's `2d7dd49` (+ GUI Layers 1+2 rebase, GUI-only, no pipeline change) |

Isolation: untracked `inbox/` copied into both trees (identical inputs);
`gen_golden.py` TMP patched per tree (`/tmp/opencode/golden_{before,after}`);
main tree's `work/golden_outputs.json` and `work/runs.csv` never touched.

## What ran on each side (same commands, same order)

1. **Live golden capture** — `work/gen_golden.py --workers 8 --only <all 63
   ledger fixtures>` → fresh per-fixture fingerprints + geometry hashes.
2. **Full pytest** — `pytest tests/ -v --junitxml=…` (all 22 test modules).
3. **Full tier** — `run_local_tests.py --tier full --workers 6` (all
   synthetic coarse/medium/fine + revolved + real parts, GT from the
   tracked `fixtures/manifest.json`).

## Headline results

### Per-part (the request's core)

* **62/63 parts byte-identical** (same exit code + geometry hash) before vs
  after. See `per_part_comparison.csv` (63 rows: exit/volume/area/faces/
  types/manifold/hash/secs before vs after + identical flags) and
  `per_part_comparison.md`.
* **Only changed part: `inbox/Shoulder_Pad.stl`** — exit 4 → 4, volume
  28,737.263087 → 27,352.461372 mm³, area 6,984.135067 → 7,111.438332 mm²,
  faces 30 → 68 (CYLINDER:14,PLANE:8,TORUS:8 → CYLINDER:35,PLANE:25,TORUS:8),
  manifold True → True, hash `eb85b79e933d9e5e` → `d4541f7f3cacb742`.
* Tier end-to-end for Shoulder_Pad: **max deviation 1.6720 → 0.5324 mm**
  (3.1× better), still XFAIL (above the 0.4456 mm GT tolerance). Tier
  verdict tallies identical both sides: 48 OK / 4 FIDELITY-REJECT /
  2 DECLINED across the 54 e2e rows.
* **No input drift**: live "before" reproduces the `011ed61` committed
  ledger exactly (0/63 mismatches); live "after" reproduces Dustin's
  regenerated HEAD ledger exactly (0/63 mismatches).

### Per-test-package logs

* `logs/pytest_before.log` / `.xml`, `logs/pytest_after.log` / `.xml`:
  before **272 passed / 3 skipped** (275 tests), after **274 passed /
  3 skipped** (277 tests), **0 result flips**. Test-level diff:
  +4 new `test_analytic_relief` tests (all PASS); `test_shoulder_pad`
  restructured 4 → 2 tests (net −2); 8 `test_pipeline` stock-file IDs are
  the *same* tests renamed only by worktree absolute path. Net +2 tests.
  (The worktree runs show 3 skips vs the main tree's 2: the third is
  `test_exported_steps_in_out_are_valid_brep`, which needs a non-empty
  `out/` — worktrees start with none. Main tree at this HEAD: **275
  passed / 2 skipped / 0 failed**, golden pin **2/2**.)
* `logs/tier_before.log`, `logs/tier_after.log`: full tier before
  **365 PASS / 4 FAIL / 6 XFAIL / 3 SKIP**, after **367 PASS / 4 FAIL /
  6 XFAIL / 3 SKIP**. The +2 is entirely the tier's pytest stage (272→274
  PASS); all 103 non-pytest entries have identical statuses. The 4 FAILs
  are the same known user-GT harness failures on both sides (Chair_Tray,
  Filament_Feeder_Meshbody, Part_Holder, Tent_Frame_2-375_Cuts).
* `logs/tier_{before,after}_out/<run>/logs/`: 77 per-test logs (one per
  pytest module + one per synthetic/real part) — the raw per-part logs.
  `…/<run>/pytest/`: 22 per-module junit XMLs. `…/<run>/summary.json`:
  machine-readable stage counts.
* `logs/golden_before.log`, `logs/golden_after.log`: capture stdout (63
  fixtures each).
* `before_live_ledger.json`, `after_live_ledger.json`: the fresh 63-fixture
  ledgers each tree produced.

### Not included

`logs/tier_{before,after}_out/<run>/steps/` (4 generated `.step` files per
side, ~4 MB) are **excluded**: they are reproducible pipeline outputs whose
geometry is already pinned by the ledger hashes. Say the word if you want
them committed too.

## Reproduce

```sh
git worktree add --detach /tmp/opencode/cadrev_before 011ed61
git worktree add --detach /tmp/opencode/cadrev_after  e1d2411   # or any HEAD
cp -r inbox /tmp/opencode/cadrev_before/ && cp -r inbox /tmp/opencode/cadrev_after/
# patch TMP in each worktree's work/gen_golden.py, then per tree:
.venv/bin/python work/gen_golden.py --workers 8 --only $(fixtures...)
.venv/bin/python -m pytest tests/ -v --junitxml=...
.venv/bin/python run_local_tests.py --tier full --workers 6 --output-dir ...
.venv/bin/python build_comparison.py   # rebuilds csv + md from the three ledgers
```
