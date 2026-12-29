# CURRENT_HANDOFF — 2026-12-28 night → next agent (same lineage, possibly quantized)

> **This is the canonical, always-current handoff.** `AGENTS.md` points
> here, so every new agent is auto-directed to it. **Update this file
> in place each session** (it is the live doc). The dated
> `work/HANDOFF_*.md` files are historical point-in-time snapshots —
> do not try to keep them in sync; they are archives.

_You are my successor. This file is the entry point: read §0–§2 once, in
order, then work from the live ledgers it points at (§7). If you are a
quantized variant (e.g. UD-Q3_K_XL mixed-precision), assume long-range
recall is your weak point: §0 is your ritual, §1 is non-negotiable, and
§2's numbers are HYPOTHESES until you re-run them yourself._

## 0. Session-start ritual (do this before anything else)

```bash
cd /home/dustin/cadrev
git fetch origin && git log --oneline origin/main -5   # any new Dustin pushes?
git status --porcelain                                  # his unstaged changes = HIS, never touch
.venv/bin/python -m pytest tests/test_units.py -q        # fast sanity: units pins still green
head -40 work/STATE.md                                   # tonight's ledger: top dated entry, items (1)..(n)
```

If origin moved: that's a new Dustin push — follow §5.1 (the nightly loop).

> **Reboot context (this handoff was prepared 2026-12-28 before a server
> reboot):** the worktree was clean and local == origin == `038319c`, no
> test/tier processes were running, and everything was committed + pushed.
> `/tmp/opencode` is EPHEMERAL and may be cleared on reboot — but the two
> reusable dev tools that lived there are now safely committed in `work/`
> (`work/gui_smoke.py`, `work/compare_step_values.py`). `fresh_clone/`
> (115 MB) is intentionally NOT kept — it is a derived clone, recreated on
> demand per G7. `DISPLAY=:0` requires the X server to be back up before
> any GUI on-screen smoke test (G6). The venv (`.venv/`) and the repo
> itself persist on disk. Re-run the §0 ritual to confirm.

## 1. Hard rules (invariants — do not reinterpret, do not optimize around)

1. **Never edit:** `hinge.py`, `cone_fit.py`, `primitives.py`,
   `assemble.py`, `tests/test_segmentation_cleanup.py`,
   `tests/test_chair_tray_fixes.py` (Grok Bot's). Also leave `main.py`,
   `section_slabs.py`, `spheroid.py`, `tubular_joint.py` alone unless
   Dustin explicitly asks — he commits to them nightly and may be
   mid-thought. His pattern: one small dedicated fallback module per
   geometry family, wired into main.py's chain.
2. **Chair_Tray E2E failures: record-only.** Grok owns it. Log volumes /
   deviations in runs.csv + STATE; do not analyze, do not "fix."
3. **`fixtures/3mf/tetris_T__fine.3mf` is deleted on purpose.** Never
   re-add it to any test plan.
4. **Dustin's unstaged worktree changes are his.** Never commit or
   revert. Before EVERY push: `git fetch origin`; if origin moved,
   rebase, re-run affected tests, then push.
5. **Routing:** STL → `fixtures/stl/`, STEP → `fixtures/` top level.
   `inbox/` files are IGNORED until Dustin rules. Never `git add` inbox.
6. **Exit-code contract (HARD):** 0=OK, 1=ERROR, 2=DECLINED,
   3=USAGE, 4=FIDELITY. Never change.
7. **Venv only** (`.venv/bin/python`, repo root). **Never read raw
   `.stl/.obj/.ply/.step/.brep`** — inspect via trimesh/open3d scripts
   (AGENTS.md).
8. **`work/track_runs.py` runs in the FOREGROUND**, never backgrounded.
   After a run: verify `dups == 0` before committing.
9. `out/` logs + JSON artifacts are unverified until JSON-parsed
   (no truncation, expected keys, non-zero counts).
10. Session end: update `work/STATE.md` (new top dated entry), update
    this handoff if state moved, commit + push (fetch first).

## 2. Verified state at handoff (repo `06e910f` — re-verify, don't trust)

> Successor session (2026-12-29, cont.): Shoulder_Pad GT **skipped**
> per Dustin (no original STEP exists) — manifest `volume_dustin: null`,
> harness skips the volume check on null GT, tracker/tier-runner already
> None-safe (`06e910f`). Dustin's **`f282cbd`** (`--skip-fillets`
> aggression levels off|low|med|high, default off; med adds contour
> corner rounds + mesh-axis revolved-profile arc removal; high = stub→med)
> VERIFIED **output-neutral**: `tests/test_skip_fillets.py` 19/19 (the
> file existed at `fe831e8` with 6 tests; f282cbd appended 13 more);
> golden pin **2/2** — all 63 fixtures match on exit + geometry hash
> (flag defaults off → ledger at `a4627c9` stays valid, no regen);
> full pytest **240 passed / 2 skipped / 0 failed** (= 227@fe831e8 +
> 13 new tests; see G2 for the +4 collection quirk); harness = exactly
> the known 4 user-GT FAILs with Shoulder_Pad OK "(no GT (mesh vol
> only))". Tracker run skipped by design (pin proves neutrality).
>
> Successor session (2026-12-28, post-reboot): §0 ritual clean;
> **full overnight tier at `920b9f1` matched the `94b57f2` baseline
> exactly** (305 PASS / 4 FAIL / 6 XFAIL / 2 XPASS, zero regressions).
> Then Dustin's **`232f9b4`** (Part_Holder per-wall contours + front-lip
> V-notches + refined back-wall slots, `assemble.py` +576) landed and
> was verified green: targeted 5/5, full pytest **217 passed / 0
> failed**, harness = exactly the known 4 user-GT FAILs, tracker run
> `20261228@232f9b4` diff = **Part_Holder ONLY** (exit 4→0, out
> 295,491.5275 mm³, −0.2392% vs GT). **Golden ledger regenerated at
> `232f9b4`**: only the Part_Holder entry moved intentionally;
> `Angle_Bracket_Fillet_Medium` raw sha256 differs but its geometry
> fingerprint is identical (G8 noise, re-verified live).
>
> Dustin's **`fe831e8`** (shared contour cleanup — new
> `contour_cleanup.py` `clean_loop()`/`strip_needles()` wired into
> cutting profiles in `assemble.py`/`tilted_features.py`/`tubular_joint.py`
> + inner section holes in `section_slabs.py`; `CADREV_CONTOUR_CLEANUP_TOL`
> default 0.25 mm, 0 disables) VERIFIED **output-neutral**: targeted
> contour tests 10/10; golden pin **2/2** — all 62 tracked fixtures match
> the `232f9b4` ledger on BOTH exit code AND geometry hash → ledger stays
> valid, no regen; harness = exactly the known 4 user-GT FAILs; full
> pytest **227 passed / 0 failed** (217 + 10 new contour tests). Tracker
> run skipped by design (golden pin proves exit+geometry neutrality; a
> run would add 62 dup rows).

- Full pytest at `06e910f`: **240 passed / 2 skipped / 0 failed**
  (~21 min; 227 at `fe831e8` + 13 new `test_skip_fillets` tests; skips
  = golden-pin-without-env + environment-dependent). Collection-count
  quirk explained: 229 collected at `fe831e8` (225 clean-tree + 4 G2
  inbox-stock params) → 242 at HEAD.
  Harness `test_fixtures.py`: exit 1 with **exactly 4 known user-GT
  FAILs** (Chair_Tray rel 5.8e-3, Filament_Feeder not-watertight,
  Part_Holder not-watertight/euler −23, Tent_Frame input rel 1.4e-3),
  rest OK. That 4-FAIL state IS green; the FAILs are input-mesh
  properties. **GT ruling (Dustin):** the original .step volumes are GT
  (Chair_Tray GT = 763,200 mm³; the .stl inputs are approximations —
  Chair_Tray .stl is 10× scale).
- **Full overnight tier** (`run_local_tests.py --tier full`, 8 workers):
  last full run was at `920b9f1`: **305 PASS / 4 FAIL / 6 XFAIL /
  2 XPASS / 2 SKIP** (exit 1) — exact match with the `94b57f2`
  baseline, zero regressions. At `232f9b4` Part_Holder exits 0, so its
  XFAIL becomes a PASS: the next full tier should read **306 PASS /
  4 FAIL / 5 XFAIL / 2 XPASS** (remaining XFAIL: Filament_Feeder,
  Stock ×4). 2 XPASS = `Tent_Frame` + `Chair Tray` (stabilizing;
  promotion deferred by Dustin). Promotion of Part_Holder
  stabilizing→passing in `local_test_tiers.json` is Dustin's call.
- **`94b57f2` output-value diff (verified):** ZERO changes — `--skip-fillets`
  defaults off; all 62 STEP outputs identical, zero exit-code changes.
- runs.csv: 946 rows, 0 dups (latest run `20261229@a4627c9`, 63 rows
  incl. Shoulder_Pad exit 4 +3.04%; GT/rel columns empty for it —
  `volume_dustin: null`). Tracker semantics: max_dev =
  max over ALL fidelity blocks (≠ Dustin's harness, which is
  final-block only — G1).
- **Golden default-output pin (Dustin request 2026-12-28):**
  `work/golden_outputs.json` (**regenerated at `a4627c9`** — 63
  fixtures; Shoulder_Pad addition is the only set change since the
  `232f9b4` regen, all other geometry hashes unchanged;
  **re-verified green at `06e910f`**: 63/63 fixtures match on exit +
  geometry hash, so Dustin's `f282cbd` `--skip-fillets` levels commit
  is output-neutral at default flags and the ledger stays valid) +
  `work/gen_golden.py`
  (regenerate) + `tests/test_golden_outputs.py`
  (opt-in verify: `CADREV_GOLDEN=1 pytest tests/test_golden_outputs.py`,
  ~5 min). Pins that main.py flag-OFF output is unchanged vs the older
  versions, so the default path can't silently diverge. **Pass criterion
  = geometry fingerprint hash** (volume/area/faces/types/solids/
  manifold), NOT raw STEP bytes — see gotcha G8 (OCCT serialisation
  noise). Default pytest suite is untouched (test skips without the env
  var). No cad-logic files modified.
- Fresh-clone self-containment verified at `675edf6`: 193 passed /
  8 skipped (skips = inbox-dependent tests, by design).
- GUI on-screen smoke 39/39 (`DISPLAY=:0`; script is now the committed
  `work/gui_smoke.py` — rerun if the GUI changes; it was formerly
  `/tmp` scratch). Also committed: `work/compare_step_values.py`
  (run-over-run STEP output diff; run from repo root).
  Help lives ONLY in the menubar (`a5e0fb4`). NEW (`53a47cb`, Dustin
  request): "Fillet / Chamfer Simplification" frame — Ignore fillets
  checkbox + Off/Low/Med/High (Low = `--skip-fillets`, Med/High stubs)
  and a parallel RESERVED chamfer control (no flag yet); both persisted
  in gui_settings.json.
- Tonight's Dustin pipeline fixes, ALL verified by me: `edbe17c`
  Part_Holder → `8a2fb30` multi-tier harness → `b044f5f`
  Filament_Feeder (section_slabs.py; −96.5%→+0.056%) → `85065c4`
  spheroids (spheroid.py; football fine/medium exit 2→0) → `8cd52f7`
  Tent_Frame (tubular_joint.py; exit 4→0) → `dc797c5` Tent_Frame fillet
  refinement (dev 2.8890→1.7654) → `60c682f` Chair_Tray (tilted_features.py;
  **exit 4→0**, dev 10.99→1.2338, −88.8%) → `f159575` Tent_Frame rolling-ball
  tube-exit washout (out 1,874,841.85→1,872,596.90 mm³) → `29dfb1c` Tent_Frame
  symmetric C1 wrap-around (out **1,871,137.42 mm³**; faces 354→234; only
  fixture whose STEP output changed in each round; dev 1.7654 unchanged) →
  `94b57f2` `--skip-fillets` prototype (default off; **zero output change**) →
  `232f9b4` Part_Holder per-wall contours + front-lip V-notches
  (**exit 4→0**, out 295,491.5275 mm³ = −0.2392% vs GT, dev
  2.48→0.50/0.96 mm, faces 1,443→1,836, 0 BSplines; tracker diff =
  Part_Holder only, 61 fixtures unchanged) → `fe831e8` shared contour
  cleanup (`contour_cleanup.py`; **output-neutral**: golden pin 62/62
  exit+geometry match vs the `232f9b4` ledger).
  Plus my `cf532d9` GUI night-feedback + `a5e0fb4` Help-button removal.

## 3. Open items awaiting Dustin (do NOT act unilaterally)

- Shoulder_Pad (new fixture 2026-12-29, `bdb0836`/`a4627c9`): **GT
  skipped** per Dustin 2026-12-29 (no original STEP) — `volume_dustin:
  null`; harness `user_stl_section` patched to skip the volume check on
  null GT (tracker + tier-runner were already None-safe); mesh vol kept
  as `volume_mesh`. First E2E exit 4 FIDELITY_FAILED (+3.043% volume vs
  input mesh, dev 2.4464 mm, topology matches) — untuned new part, fix
  ownership TBD.
- Part_Holder promotion stabilizing→passing in `local_test_tiers.json`
  (it exits 0 at `232f9b4`; registry = his harness, his call).
- 4 user-GT FAILs above — his ruling on whether input-mesh properties
  count as pipeline defects.
- Fillet policy Q2/Q3/Q5 — `work/FILLETS.md` §4 (box-rule vol_tol,
  torus on curved edges, sphere-corner tessellation leak).
- Flat-block concave-fill option (c) — STATE §7 #7. Option (a)
  report-only is live.
- Analytic STEP path — STATE §7 #8 (cheap: tessellate STEP→mesh path;
  proper: direct surface reader). Undecided.
- football/revolution-only policy for FUTURE families — his call.
- GUI future (.3mf→.stl mode, dark mode, DECLINED-vs-ERROR status) —
  `stl_to_step_gui.md` §Future.
- LFS threshold policy (introduce when .git > 200 MB) — STATE §7 #5.
- Promised shape batch: cylinders, cubes, cones, tetris blocks, pill,
  football with real dimensions — Dustin supplies files.
- Solution ideas per todo: `work/TODO_ANALYSIS_20261228.md` (kept live).

## 4. Dustin's multi-tier harness (his `8a2fb30`; verified working)

```bash
.venv/bin/python run_local_tests.py --tier smoke    # ~2 min
.venv/bin/python run_local_tests.py --tier medium   # ~5-15 min
.venv/bin/python run_local_tests.py --tier full     # overnight
.venv/bin/python run_local_tests.py --list
```
`local_test_tiers.json`: real_parts `passing` must pass; `stabilizing`
may XFAIL at exit 2/4 unless `--strict`. Promote/demote per STATE's
`8a2fb30` entry.

## 5. Operational loops

**5.1 New Dustin push arrives:** fetch → read `git show --stat` + his
STATE entry → targeted new test file → full pytest (expect baseline +
his additions) → harness (expect the known 4 FAILs, nothing new) →
tracker foreground → verify dups=0 → STATE top entry → commit + push.
Record-only for anything Chair_Tray/Tent_Frame.

**5.2 New fixture/inbox file appears:** ignore inbox until Dustin
rules; route per §1.5; register GT in `fixtures/manifest.json` only
when Dustin supplies the ruling.

**5.3 Session end:** STATE top entry separating VERIFIED handoff outputs
from partial/diagnostic runs; update this file if state moved; fetch,
commit, push.

## 6. Gotchas (hard-won tonight — trust these over your own inference)

- **G1. Two deviation scales, NOT drift.** runs.csv max_dev = max over
  ALL fidelity blocks; `run_local_tests.py` = final block only. E.g.
  Filament_Feeder 165.42 vs 19.00. Don't chase.
- **G2. test_pipeline.py collects 4 more tests locally** than fresh
  clone (parameterizes on gitignored inbox/). Expected. Quantified
  2026-12-29: `test_cli_scripts_run_cleanly_on_stock_files` yields
  4×`[script-NOTSET]` on a clean tree (git worktree) vs 8 IDs when
  `inbox/Stock_with_A3{,_v2}.step` exist on disk. This is why test
  counts differ between the main checkout and clean worktrees
  (229 vs 225 collected at `fe831e8`).
- **G3. Tk menubar probing:** out-of-range indices clamp to last entry;
  entry 0 is tearoff without `-label` — enumerate exactly
  `index("end")+1` entries.
- **G4. OCCT `write.stepunit` unsupported** here → `--out-units`
  scales geometry AFTER the fidelity gate. 3MF/STEP in-file units win
  over `--units` (pinned by tests).
- **G5. OCCT loading drops sliver triangles** → input-vs-OCCT volume
  diffs ~1e-4 rel are normal (Dustin's b044f5f passes raw STL
  triangles through for exact volume).
- **G6. `DISPLAY=:0` available** for real GUI testing; no xvfb.
- **G7. Fresh clone for self-containment checks:**
  `/tmp/opencode/fresh_clone` (clone origin/main; run pytest there).
- **G8. STEP bytes are NOT a reliable pin — geometry is.** OCCT STEP
  serialisation emits epsilon-level noise (e.g. `CARTESIAN_POINT`
  `-1.23e-16` vs `0.`) that varies run-to-run AND under parallel load
  even when the solid is identical (verified 2026-12-28 on
  `Angle_Bracket_Fillet_Medium/Hard`: 5 sequential runs = 5 hashes;
  geometry fingerprint identical across all). So the golden pin
  (`work/golden_outputs.json`, `tests/test_golden_outputs.py`, opt-in
  `CADREV_GOLDEN=1`) compares the **geometry fingerprint hash**
  (volume/area/faces/types/solids/manifold), NOT raw bytes. Raw-byte
  sha256 is recorded for forensics only. Never "fix" a golden mismatch
  by re-pinning bytes — check the geometry hash first.

## 7. Pointer map (source of truth)

| Question | Look at |
|---|---|
| Current status, tonight's decisions | `work/STATE.md` (top dated entry) |
| Todo-item solution ideas | `work/TODO_ANALYSIS_20261228.md` |
| Fillet policy questions | `work/FILLETS.md` §4 |
| GUI future plans | `stl_to_step_gui.md` §Future |
| Run history / exit-code trends | `work/runs.csv` (+ `work/track_runs.py`) |
| GT registry | `fixtures/manifest.json` |
| Tonight's commit chain | `git log --oneline` (Dustin = DustinDoyle) |
| Pipeline behavior | `main.py` (read, don't edit) |

**Meta-rule for working with Dustin:** he pushes mid-session and expects
the fetch/rebase/verify loop without being asked; record-only where
ownership is his or Grok's; when in doubt, ask before touching a
hard-rule file. Good luck — tonight 5 of his fixes landed green and the
blocked list went 6 → 4.
