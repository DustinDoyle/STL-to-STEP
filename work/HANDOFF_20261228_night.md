# HANDOFF — 2026-12-28 night session → new agent

_This file is the entry point. Read it fully before touching anything.
Then read `work/STATE.md` top entries (tonight's ledger items (1)–(13))
and `work/TODO_ANALYSIS_20261228.md` (todo-item solution ideas)._

## 1. What the project is

`main.py` converts STL / 3MF / STEP files into reconstructed parametric
STEP B-Rep solids (planes, cylinders, cones, spheres, tori, revolved
surfaces) and gates the result on a fidelity check (volume error, Euler
match, max surface deviation). Exit-code contract (HARD, never change):
**0=OK, 1=ERROR, 2=DECLINED, 3=USAGE, 4=FIDELITY_REJECT.**

## 2. Verified baseline (2026-12-28 night, tree `816e888`)

- Full pytest: **208 passed** (run from repo root with `.venv/bin/python
  -m pytest tests/ -q`; ~13 min).
- Harness `test_fixtures.py` (repo root): exit 1 with **exactly the 4
  known user-GT FAILs** (Chair_Tray, Filament_Feeder, Part_Holder,
  Tent_Frame — all input-mesh-vs-GT checks awaiting Dustin's ruling) and
  56 OK. This is the expected green state; do not try to "fix" those 4.
- `work/runs.csv`: 510 rows, 0 duplicates. Tracker semantics: max_dev_mm
  = max over ALL fidelity blocks in a run (see gotcha G4).
- Fresh-clone self-containment verified at `675edf6` (193 passed / 8
  skipped; the 8 skips are inbox-dependent tests skipping by design).
- GUI: on-screen smoke 16/16 (`DISPLAY=:0` script at
  `/tmp/opencode/gui_smoke.py`, ephemeral). Tonight's GUI commit
  `cf532d9`: "Input units:" label, Help as own top-level menubar entry.
- Dustin pushed 5 pipeline fixes tonight, ALL verified by me:
  `edbe17c` Part_Holder → `8a2fb30` multi-tier harness →
  `b044f5f` Filament_Feeder (section_slabs.py) → `85065c4` spheroids
  (spheroid.py) → `8cd52f7` Tent_Frame (tubular_joint.py).

## 3. Ground rules (HARD — a smaller model must follow these literally)

1. **NEVER edit:** `hinge.py`, `cone_fit.py`, `primitives.py`,
   `assemble.py`, `tests/test_segmentation_cleanup.py`,
   `tests/test_chair_tray_fixes.py` (Grok Bot's files). Also do not edit
   `main.py`, `section_slabs.py`, `spheroid.py`, `tubular_joint.py`
   unless Dustin explicitly asks — he has been committing to them all
   night and may be mid-thought.
2. **Chair Tray E2E failures: do NOT analyze.** Grok is on it. Record
   data points only (volumes/deviations in `work/runs.csv` + STATE).
3. **`fixtures/3mf/tetris_T__fine.3mf` was deleted on purpose.** Never
   re-add it to any test plan or fixture set.
4. **Dustin's unstaged worktree changes are HIS.** Never commit or
   revert them. Before every push: `git fetch origin`; if origin moved,
   `git rebase origin/main`, re-run the affected tests, then push.
5. **Routing:** STL inputs → `fixtures/stl/`, STEP inputs → `fixtures/`
   top level. New `inbox/` files are IGNORED until Dustin rules on them.
   Never `git add` anything from `inbox/` (18 MB STEP files; Dustin's call).
6. **Run everything with the venv:** `.venv/bin/python ...` from the
   repo root. Never read raw `.stl/.obj/.ply/.step/.brep` files directly —
   inspect via short trimesh/open3d scripts (AGENTS.md).
7. **`work/track_runs.py`: run in the FOREGROUND, never backgrounded.**
   Append-only; after a run verify `dups == 0`.
8. **Out/ and JSON artifacts are unverified** until JSON-parsed
   (completeness check: no truncation, expected keys, non-zero counts).
9. Keep scripts modular (mesh loading/segmentation separate from B-Rep
   reconstruction); keep files small.
10. Update `work/STATE.md` (top-of-file dated entry) + this handoff
    pattern at session end; commit + push.

## 4. Current status of the todo list (details in TODO_ANALYSIS doc)

**Resolved tonight (by Dustin):** Tent_Frame E2E (`8cd52f7`), spheroid/
football gap STATE §7 #14 (`85065c4`), Filament_Feeder E2E −96.5% →
+0.056% (`b044f5f`), GUI night feedback (units label / Help menubar).

**Awaiting Dustin's ruling (do not act unilaterally):**
- 4 user-GT FAILs: Chair_Tray (−0.37% vol), Filament_Feeder (input not
  watertight), Part_Holder (input not watertight, euler −23 vs −22),
  Tent_Frame (input vol rel 1.4e-3). These are INPUT-mesh properties.
- Fillet policy Q2 (box-rule vol_tol), Q3 (torus on curved edges), Q5
  (sphere-corner tessellation leak) — `work/FILLETS.md` §4.
- Flat-block / concave-fill option (c) (boolean-union sector prisms) —
  STATE §7 #7; option (a) report-only is live.
- Analytic STEP path (STATE §7 #8): cheap unblock = tessellate STEP →
  mesh path; proper fix = direct surface reader. Undecided.
- football/revolution-only policy for FUTURE families (Dustin's pattern:
  one small dedicated fallback module per family in main.py's chain).
- GUI future: .3mf→.stl conversion mode, dark mode, distinct DECLINED
  vs ERROR status (`stl_to_step_gui.md` §Future).
- LFS threshold policy (STATE §7 #5): introduce when .git > 200 MB.
- Promised shape batch: cylinders, cubes, cones, tetris blocks, pill,
  football with real dimensions.

**Dustin's new multi-tier harness (`8a2fb30`, VERIFIED working):**
```
.venv/bin/python run_local_tests.py --tier smoke    # ~2 min
.venv/bin/python run_local_tests.py --tier medium   # ~5-15 min
.venv/bin/python run_local_tests.py --tier full     # overnight
.venv/bin/python run_local_tests.py --list
```
Real parts live in `local_test_tiers.json` (`passing` must pass;
`stabilizing` may XFAIL at exit 2/4 unless `--strict`). Promote/demote
per the procedure in STATE's `8a2fb30` entry.

## 5. Gotchas (hard-won tonight)

- **G1. Two deviation scales exist — NOT drift.** `work/runs.csv`
  max_dev_mm = max over ALL fidelity blocks (worst observed);
  `run_local_tests.py` = max within the FINAL block only (last judgment).
  E.g. Filament_Feeder: 165.42 vs 19.00; Part_Holder: 107.41 vs 2.48.
  Chair_Tray/Tent_Frame agree. Don't chase the difference.
- **G2. `test_pipeline.py` collection delta.** Local collects 4 more
  tests than a fresh clone: they parameterize on gitignored `inbox/`
  files. Expected; not a defect.
- **G3. Tk menubar probing:** out-of-range indices clamp to the last
  entry; entry 0 is a tearoff without `-label` — enumerate exactly
  `index("end")+1` entries.
- **G4. OCCT `write.stepunit` unsupported** in this build → `--out-units`
  scales geometry AFTER the fidelity gate. 3MF/STEP in-file units win over
  `--units` (note printed; pinned by tests).
- **G5. Blender/OCCT loading can drop sliver triangles** — Dustin's
  `b044f5f` passes raw STL triangles through for exact volume; expect
  input-vs-OCCT volume diffs of ~1e-4 rel as normal.
- **G6. `DISPLAY=:0` is available** for real GUI testing; no xvfb.
- **G7. Fresh clone for self-containment checks:** `/tmp/opencode/fresh_clone`
  (git clone of origin/main; run pytest there, not in the working tree).

## 6. How to verify a Dustin push (the nightly loop)

1. `git fetch origin`; if origin moved: `git rebase origin/main` (his
   commits rarely conflict with doc-only changes).
2. Targeted: `.venv/bin/python -m pytest tests/test_<new>_fixes.py -q`.
3. Full: `.venv/bin/python -m pytest tests/ -q` (~13 min) — expect
   208 passed at baseline `816e888`; any new Dustin tests add to that.
4. Harness: `.venv/bin/python test_fixtures.py` — expect exit 1 with
   EXACTLY the 4 known user-GT FAILs; anything else is new signal.
5. Tracker (foreground): `.venv/bin/python work/track_runs.py --set all`
   — then verify `dups == 0` and record exit-code changes in STATE.
6. STATE top entry + commit + push (fetch first).

## 7. Tonight's commit chain (oldest→newest of note)

`69c1cb4`/`2524e6a`/`6d693da` units (day) → `edbe17c` Part_Holder
(Dustin) → `cf532d9` GUI night feedback → `8a2fb30` multi-tier harness
(Dustin) → `b044f5f` Filament_Feeder (Dustin) → `85065c4` spheroids
(Dustin) → `8cd52f7` Tent_Frame (Dustin) → `4b4c998`/`675edf6`/`fbaf730`
STATE/runs/TODO → `816e888` (current HEAD = origin/main).

Good luck. When in doubt: fetch, verify, record, push — and ask Dustin
before touching any HARD-rule file.