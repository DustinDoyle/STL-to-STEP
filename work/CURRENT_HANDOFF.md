# CURRENT_HANDOFF — 2027-01-01 → next agent (**ACTIVE MISSION: angle_tests fillet mission — READ §8 FIRST next session.** Dustin's directive: fix the filleted edges at the top/bottom corners of `Ez-Up Canopy Leg Support.stl` + `Canopy Awning Overhang.stl` to produce CORRECT output (not just exit 0), then the other angle_tests fixtures, then `inbox/`; every fix generalized + parametric-only; document every failure + solution idea. DOCS NOW LIVE ON `main` — Dustin's ruling 2027-01-01: main is the single source for all non-dev-specific documentation; commit docs directly to main, the `diagnose/spring-winder-quality` branch is retired (merged into main @ `6634a62`). NO `.py` file on main without Dustin's prior approval (local agents only — Grok / Grok Bots are exempt and keep their previous rule). All dev branches PUSHED — `feature/3mf-painted-supports` `edfa333`, `feature/gui-3mf-to-stl` `79ce593` (live-queue port + 3mf mode; suite 367/10/0), `test/spring-winder-e2e-pins` `9fbbc06` (deviation pins — **dev pins now
STALE vs `07a48e4`: re-pin before merge**), **`angle_tests` `480dca5`
(shallow-ridge planar fallback fix + fixtures + tests + root-cause doc,
re-baselined onto `main@07a48e4` = Grok Stage F + fidelity-concave UV
fix; suite 359/10/0; MISSION base branch)** — dev-branch → main merges
still gated on Dustin's non-.md review. Local `main` = origin/main =
`ac2a7c6` (docs+tests over `07a48e4`: gui_smoke `log_mode` fix —
`work/gui_smoke.py` is now exception-owned; NEW
`tests/test_spring_winder_top_text_carveout.py`; ledger updates — no
production code touched; suite 364/2/0 at `07a48e4`, twin test added
since) — STANDING RULE: `/home/dustin/cadrev` is ALWAYS on `main` —
development branches use sibling worktrees only**)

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

> **Reboot context (2026-12-31, pre-reboot rescue — Dustin: "move anything
> of value out of /tmp... update any handoff documents"):** `/tmp/opencode`
> was rescued and is now EMPTY: (1) the `fix/spring-winder-exit0` worktree
> moved via `git worktree move` to
> `/home/dustin/cadrev-fix-spring-winder-exit0` (`3a7e9bb`, pushed; includes
> its `out/` + `output_step/` tier outputs); (2) ~1.5 GB of probe scripts /
> logs / STEP outputs → `/home/dustin/cadrev-artifacts/tmp-rescue-20261231/`
> (README inside maps the cited evidence: `diag_face5.py`,
> `sw_top/bottom.log`, `fullsuite_final.log`, `top_cleaned.stl`, exit-0
> `e2e_*.step`); (3) four regeneratable scratch worktrees (`probe-rim` —
> its uncommitted edits are byte-identical to the committed
> `work/regression_bf4f4da_20261230/probe_edits.patch`; `tri-pre/mid/
> b0d116e` — clean, commits on origin/main) and the derived `fresh_clone/`
> were REMOVED after verification (recreation commands: rescue README +
> dossier lines 455-456). **NEW STANDING CONVENTION (AGENTS.md):**
> `/tmp/opencode` = ephemeral session temp ONLY; permanent scratch pad =
> `/home/dustin/cadrev-scratch/`; preserved evidence =
> `/home/dustin/cadrev-artifacts/`; worktrees =
> `/home/dustin/cadrev-<branch>` siblings; committed docs/tools = `work/`.
> Post-reboot: re-run the §0 ritual; the three worktrees are
> `/home/dustin/cadrev` (diagnose), `/home/dustin/cadrev-planar-decimation`,
> and `/home/dustin/cadrev-fix-spring-winder-exit0` (fix branch).

> **STANDING WORKSPACE RULE (Dustin, 2027-01-01 — SUPERSEDES the layout
> above):** **`/home/dustin/cadrev` is ALWAYS checked out on `main`.**
> Development branches must NEVER be checked out in the main repo dir —
> they live in sibling `/home/dustin/cadrev-<branch>` worktrees only.
> As of this handoff the main repo is on `main` @ `6634a62` (docs merge
> of the retired `diagnose/spring-winder-quality` branch — main is now
> the single source for all non-dev-specific documentation per Dustin's
> 2027-01-01 ruling; commit docs directly to main). If you ever find
> `/home/dustin/cadrev` on a non-`main` branch, that is a bug: `git
> checkout main` it (after confirming the tree is clean). Rationale: a
> prior session left the main repo on `diagnose`, which made freshly
> merged `main` files look "missing" to Dustin.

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
11. **Docs live on `main`** (Dustin, 2027-01-01): main is the single
    source for all non-dev-specific documentation — commit `work/*.md`
    updates directly to main. **NO `.py` file on main without Dustin's
    prior approval** (dev branches are the place for code changes;
    dev-branch → main merges need his non-.md review).
    **SCOPE (Dustin 2027-01-01): this no-`.py`-on-main rule applies to
    the local agents only. It does NOT apply to Grok or Grok Bots**, which
    follow their previous rule: commit and push clean, verified,
    regression-free improvements (including `.py` changes) to main, with
    STATE.md updated.
    **EXCEPTION (permanent, Dustin 2027-01-01; extended same day at
    Dustin's ask): the GUI files are LOCAL-AGENT-OWNED** —
    `stl_to_step_gui.py`, `work/gui_smoke.py`, and any other
    `stl_to_step_gui.py` tests (`tests/test_gui_conversion_modes.py`; on
    main, the GUI AST-extraction sections inside `tests/test_units.py` and
    `tests/test_planar_polyhedra.py`) belong to the local agents and may
    be edited when appropriate WITHOUT prior permission (they are exempt
    from the no-`.py`-on-main rule and from the never-edit list in rule 1).
    Keep edits focused, run `work/gui_smoke.py` + the GUI test file after
    any change, and keep the AST-extraction test convention (never import
    the tkinter GUI module directly in tests).

## 2. Verified state at handoff (origin/main `ac2a7c6` = docs+tests over `07a48e4` (Grok fidelity-concave UV fix; suite 364/2/0 there) — gui_smoke `log_mode` fix + Spring Winder text-carveout twin test + ledgers, no production code touched; **ACTIVE MISSION = §8 angle_tests fillet mission** (branch triage of all 8 parts verified 2027-01-01); dev branches PUSHED to origin: `feature/3mf-painted-supports` @ `edfa333`, `feature/gui-3mf-to-stl` @ `79ce593`, `test/spring-winder-e2e-pins` @ `9fbbc06` (dev pins STALE — re-pin first), `angle_tests` @ `480dca5` (re-baselined onto `07a48e4`; suite 359/10/0) — re-verify, don't trust)

> **Latest (2027-01-01 day 2, second pass — angle_tests fillet MISSION
> commissioned; branch triage done; Zone.Identifier cleanup):** Dustin's
> new mission (§8, read it first next session): fix the filleted
> top/bottom corner edges of `Ez-Up Canopy Leg Support.stl` + `Canopy
> Awning Overhang.stl` to produce CORRECT output ("not just exit 0, but
> correct"), then the other angle_tests fixtures, then `inbox/`; every
> fix generalized + parametric-only; document every failure + solution
> idea. **Branch triage of all 8 mission parts on `angle_tests` @
> `480dca5` is DONE (§8.2 table): 7/8 rc=4; the one rc=0 (Ez-Up) is the
> mission's exact trap** — the fillet fallback rescues the gate at dev
> 0.7732 < 1.3224 while flattening BOTH corner fillet loops ("round
> coverage 0.0% < 90%"). Also: all 16 stray `*:Zone.Identifier`
> sidecars deleted (8 `inbox/` + 8 worktree; none tracked; gitignore
> already covers them). Docs + triage only this pass; no code touched.
> Mission evidence promoted to
> `cadrev-scratch/mission_probe_angle_tests_20270101/` (logs + rc +
> input characterization JSON).

> **Latest (2027-01-01 day 2 — GUI exception extended; gui_smoke
> `log_mode` fix; Spring Winder Top text-carveout twin test):**
> Dustin's ask — extend the local-agent exception to `work/gui_smoke.py`
> + other `stl_to_step_gui.py` tests, and add a twin fidelity test for
> Top with an engraved-text carve-out if clean and doable — is DONE.
> (1) **Exception extended** (§1 rule 11): `stl_to_step_gui.py`,
> `work/gui_smoke.py`, and any other `stl_to_step_gui.py` tests are
> local-agent-owned. (2) **gui_smoke one-line fix applied**: the
> report-name check pins `log_mode_var` to `per-run` (saved/restored), so
> it no longer depends on ambient settings — **ALL CHECKS PASS (0
> failures)** under Dustin's real `daily` settings; AST GUI tests 34
> passed. (3) **Twin test added**: NEW
> `tests/test_spring_winder_top_text_carveout.py` (test-side only;
> production gate UNCHANGED per the 2026-12-31 ruling). Feasibility
> probed first: the twin mirrors main.py's input prep + fidelity's own
> primitives and its unmasked re-measurement reproduces the pipeline's
> own gate numbers EXACTLY (dev 1.5670 / limit 0.7497). **Key finding:
> carving out the text does NOT restore the gate** — the documented box
> captures the text at ~1.0001 mm (✓) but BOTH headline hotspots are
> OUTSIDE it (underside-to-back-wall transition; flange region; ~2.1% of
> in→out samples > limit). So the test is an honest REGRESSION PIN
> isolating the text's contribution (rc=4 unchanged; unmasked dev
> reproduces gate; in-box text max ≈1.00 mm; masked dev pinned 1.5670 AND
> still > limit) — not a demonstration that the rest passes. **Test
> PASSED on first run (2:21); `test_spring_winder_fixes.py` regression
> green after.** Placement: committed to main under Dustin's explicit
> request (= prior approval, §1 rule 11); flag if he meant branch-first.
> Details: STATE.md day-2 entry + test docstring.

> **Latest (2027-01-01 day — Grok fidelity-concave pulled to main;
> ST60 retraction; pins-branch staleness; angle_tests re-baseline):**
> Dustin's ask — pull/merge Grok's update to local main, test it fully,
> explain the two pending items, document new findings, re-baseline the
> angle_tests analysis on Grok's new code — is DONE.
> **Inbox re-run on `07a48e4`: 8 rc=0 / 4 rc=2 / 34 rc=4; 45/46 rc
> identical vs `beb19e1` baseline (single change: ST60 Cover No Opening
> rc=4 → rc=0, the retraction); 46/46 vs fixed `0addf51`; all other 45
> output volumes byte-identical → fidelity fix is measurement-only.**
> **Merged `07a48e4`** (Grok's general fidelity fix: phantom
> concave-bridge triangles dropped via UV face classification;
> measurement-only). **Full suite on `07a48e4`: 364 passed / 2 skipped /
> 0 failed.** ⚠ **ST60 regression signal RETRACTED — resolved by
> `07a48e4`:** the rc=0→rc=4 "Stage F regression" was a fidelity
> MEASUREMENT artifact; the cavity-rescue solid now measures dev
> **0.8114 mm** < 0.8420 limit → rc=0 restored (margin still ~0.03 mm —
> knife-edge pass). **Spring Winder Top verified 2× deterministic:**
> rc=4 reason=deviation, headline **1.5670 mm** (limit 0.7497), retained
> vol 84,044.0680 mm³ (0.025% below the test's nominal pin — inside the
> 0.5% rel tolerance). **⚠ NEW: `test/spring-winder-e2e-pins` dev pins
> are STALE** — Bottom 0.0221→now 0.0201 (−9.5%), Top 1.6770→now 1.5670
> (−6.6%); both exceed the branch's rel-5% pin tolerance → re-pin before
> any merge. **angle_tests re-baselined:** merged `07a48e4` (→ `bf0e74f`,
> clean), 9 fixtures re-run **unchanged (8/9 rc=0 @ 0.0000 mm; Level 3
> rc=4 routing case, vol err 99.372%)** — the fidelity fix moves no
> angle outcome; suite on branch **359/10/0**; doc re-baseline section
> pushed (`angle_tests` @ `480dca5`). Pending-items explanations
> delivered to Dustin (gui_smoke `log_mode`: environment-dependent smoke
> check, one-line fix awaiting OK; Top engraved-text gate: DECIDED
> 2026-12-31 — stays exit 4 until text modeled).

> **Latest (2027-01-01 night — angle_tests root cause + parametric fix;
> Dustin asleep, autonomous; details: `work/STATE.md` top entry +
> `work/ANGLE_TESTS_ROOT_CAUSE_20270101.md` on branch `angle_tests`):**
> Dustin's overnight ask — "investigate/fix why most parts in
> `fixtures/stl/angle_tests` fail reconstruction — parametrically, not via
> triangle meshes" — is DONE for 8 of 9 parts. **Root cause:**
> `planar_polyhedra._build` declined ANY input whose planar regions met at
> a <30° hinge (guard against facet-soup exports of tessellated curves),
> but Dustin's pyramids/trapezoids join exact planes at ~17.5° ridges →
> 4/7 parts rc=2. **Fix (branch `angle_tests` @ `b59230e`, pushed):**
> band-size rule — union-find over shallow-hinge-connected regions,
> decline only when the largest band > `MAX_SHALLOW_COMPONENT = 8`
> (genuine parts ≤3; 20/32-seg cylinders ≥20; 12-seg cylinder at exactly
> 30° unaffected). **8/9 fixtures rc=0 @ 0.0000 mm dev / 0.000% vol err —
> pure B-Rep.** Level 3 Fillets Chamfers stays rc=4 = separate upstream
> routing issue (mis-fit cylinder patch + 203 non-axis-aligned planes →
> "boxes in 0 solid(s)"); documented + open, NOT the gate. Added 2
> synthetic fixtures (old code verified to reject them) + 3 regression
> tests. **Full suite on branch: 357 passed / 10 skipped / 0 failed.**
> Branch merged with Grok Stage F (`beb19e1`) — clean. **Grok Stage F
> verified on main:** 15/15 (`test_spring_winder_fixes` +
> `test_mesh_hygiene`); Top pin 84,065.0362 (doc's 84,044.07 was an
> intermediate figure). Local main = origin/main = `beb19e1`.
> **GUI live-queue port finished** on `feature/gui-3mf-to-stl` @ `79ce593`
> (pushed): suite **367 passed / 10 skipped / 0 failed**; gui_smoke REPO
> resolved from script location. **Full suite on `beb19e1`: 362 passed /
> 2 skipped / 0 failed** (log `cadrev-scratch/pytest_logs/
> main_beb19e1_full.log`). **Inbox triage (46 parts, fixed vs unfixed
> baseline): 8 rc=0 / 4 rc=2 / 34 rc=4, 45/46 rc identical.** All 4 rc=2
> share ONE open routing class — "boxes in 0 solid(s)": non-axis-aligned
> plane patches the box template cannot prismatize (same gap as Level 3;
> fix direction = oblique planar-patch reconstruction):
> `5-10_arc_with_flats_extruded.step`, `Stock_A3_Very_Simple.step`,
> `Stock_Extremely_Simple.stl`, `Vacuum Port Nut.stl`.
> ⚠ **ST60 Dustin Cover No Opening = Stage F regression signal
> (rc=0 → rc=4, NOT the planar fix) — RESOLVED 2027-01-01 by Grok's
> fidelity-concave fix (`main@07a48e4`):** on `07a48e4` the same cavity
> rescue measures dev **0.8114 mm** < 0.8420 limit (vol err 0.026%) →
> **rc=0 restored.** The old 4.8086 mm was phantom out-of-face
> triangles — exactly what `fidelity._tessellate`'s new UV face
> classification removes — not a geometry change. Margin vs limit stays
> ~0.03 mm (knife-edge pass). Full retraction detail: STATE.md ST60
> bullet. Original analysis kept for the record:
> pre-Stage-F, `cavities.recover`
> rescued ST60 at dev 0.8118 mm < 0.8420 limit (0.03 mm margin);
> `beb19e1` measured that rescue at dev 4.8086 mm / vol err 6.179%.
> Only production delta `901e9b9→beb19e1` is `section_slabs.py` (Grok
> Stage F); ST60 never reaches the planar fallback (main.py:773 gates on
> DECLINED; `_run` returns FIDELITY). Suite-invisible (inbox out of
> suite). Evidence: STATE.md + baseline log.
> **Open for Dustin:** non-.md review list for merges now ALSO includes
> the angle_tests set (`planar_polyhedra.py`,
> `tests/test_planar_polyhedra.py`, 9 fixtures, root-cause doc).

> **Latest (2027-01-01, late — GUI-file exception + live-queue
> batch):** Dustin granted a **permanent exception**:
> `stl_to_step_gui.py` is local-agent-owned and may be edited without
> prior permission (recorded in §1 rule 11, `5cc16df`). Acting on it,
> **main @ `aa33533` makes the batch queue LIVE**: `_run_worker`
> re-reads `self.files` every pass instead of iterating a start-of-batch
> snapshot, so files added mid-run are picked up in queue order, files
> removed before their turn are skipped, and inputs that vanish from
> disk are recorded SKIPPED — the batch never stops early. Verified
> headless with the real worker + a fake subprocess mutating the queue
> mid-run (`cadrev-scratch/probe_scripts/test_queue_live.py`).
> `gui_smoke.py` 167/168 — the one failure is pre-existing +
> environment-dependent (report-name check assumes per-run naming;
> Dustin's real settings use `log_mode: "daily"`; stash-verified on
> unmodified code). A one-line smoke fix awaits Dustin's OK
> (`work/gui_smoke.py` is not exempt). **RESOLVED 2027-01-01 day 2:
> Dustin extended the exception to `work/gui_smoke.py` + other
> `stl_to_step_gui.py` tests and asked for the fix — applied
> (`log_mode_var` pinned to `per-run` around the check, saved/
> restored); ALL CHECKS PASS (0 failures) under `daily` settings.**
> **Merge note:** main vs
> `feature/gui-3mf-to-stl` now conflict in `_run_worker` (3mf body vs
> live-queue loop) — small/mechanical at merge time.

> **2027-01-01 — fetch + deviation pins + dev-branch pushes +
> main-checkout rule:** `git fetch` found **no upstream movement**
> (all origins unchanged: main/grok `569613f`, diagnose `6c77f25`→now
> pushed further, planar-decimation `2423e35`). **Spring Winder Top/Bottom
> now pinned through the deviation gate:** new branch
> `test/spring-winder-e2e-pins` @ `9fbbc06` (off `569613f`) extends
> `tests/test_spring_winder_fixes.py::test_spring_winder_pipeline_fidelity_pinned`
> with a `pinned_dev` column (Bottom 0.0221 mm / Top 1.6770 mm, rel 5%),
> parsed from the pipeline's OWN fidelity-gate stdout — a test-side
> reconstruction via fidelity internals measured 1.8336 mm on Top vs the
> gate's 1.6770 mm, so the gate output is the source of truth. 3/3 tests
> pass (88 s). **Pushes (Dustin lifted the no-push rule for dev
> branches):** `feature/3mf-painted-supports`, `feature/gui-3mf-to-stl`,
> `diagnose/spring-winder-quality` (FF `6c77f25 → f2740f5`),
> `test/spring-winder-e2e-pins` — all on origin now; **nothing merged to
> main.** Non-.md files wanted on main were enumerated for Dustin's
> review (painted: `convert_3mf.py` + `tests/test_3mf.py`; GUI:
> `stl_to_step_gui.py` + `tests/test_gui_conversion_modes.py` +
> `work/gui_smoke.py`; pins: `tests/test_spring_winder_fixes.py`).
> **Local `main` synced `bdeba26 → 569613f`** (clean FF, zero local
> commits) and — per Dustin's new standing rule — **`/home/dustin/cadrev`
> is now checked out on `main`** (it had been left on `diagnose`, which
> is why freshly merged main files looked missing); diagnose docs moved
> to their own worktree `/home/dustin/cadrev-diagnose-spring-winder-quality`.
> Suite sanity: main checkout collects 362 tests (the +4 over the grok
> worktree's 358 = `test_cli_scripts_run_cleanly_on_stock_files`
> parametrizing over local `inbox/Stock_with_A3*.step` files — expected,
> not a regression).
>

> **Latest (2026-12-31 evening — GitHub-update verification +
> painted-supports fix + GUI .3mf→.stl mode; NO-PUSH RULE: Dustin back
> before any push):** `origin/main` moved `bdeba26 → 569613f` —
> `grok/spring-winder-parametric` fully merged plus a Stage D follow-on
> (`b799426`, section_slabs 2D convex-hull prism oblique-cut bounding).
> **Grok branch verified** at `047961b` with the real suite (NO `-k`
> exclusion): **347 passed / 10 skipped / 0 failed, exit=0** (29:36; his
> doc's "346 + 1 deselected" was the excluded view). **New-main E2E
> re-verified independently, both exact:** Top exit 4 `reason=deviation`
> max dev **1.6770 mm** / vol 84,108.9976 mm³ / Euler −66→−66; Bottom
> exit 0 max dev **0.0221 mm** / vol 64,112.5528 mm³; both watertight
> (logs in `/home/dustin/cadrev-scratch/pytest_logs/`). New-main full
> suite: **348 passed / 10 skipped / 0 failed** (29:22; 358 = grok-tip
> 357 + Stage D's 1 new test; upstream's "347 + 1 deselected" is the same
> run minus the excluded GUI test). **Painted-supports fix
> `edfa333`** (`feature/3mf-painted-supports`, local): meshless group
> roots with mixed part subtypes no longer export 0 parts ("last part
> wins" role fixed; exclusion gate now geometry-bearing-only;
> `PAINTED_SUPPORT_ROLES` warning); suite 339/10/0, fixture pin 708,317.6127
> mm³ holds; per-triangle painted encoding still unverifiable without a
> real file. **GUI .3mf→.stl mode `f69d159`** (`feature/gui-3mf-to-stl`,
> local; Dustin-authorized branch): conversion-mode radio, pure
> `build_command`/`collect_converted_outputs`, startup applies the mode
> without persisting (gui_smoke invariant), 17/17 new tests + 168/168
> smoke + live converter E2E (4 watertight STLs, ledger pin exact) +
> suite 354/10/0. **All three feature branches merge CLEANLY into
> `569613f`** (merge-tree); conflicts only docs-vs-docs and the
> superseded `fix/spring-winder-exit0`.
>
> **Latest (2026-12-31 — planar-decimation BATCH GUI built on
> `feature/planar-decimation`, committed `2423e35` + pushed):**
> `decimate_gui.py` (1769 lines) — Tkinter batch front-end for
> `decimate.py`, mirroring `stl_to_step_gui.py`'s design decisions
> (command template + placeholders, queue table, dedicated git-ignored
> `decimate_gui_settings.json` so the two GUIs never fight over shared
> keys once the branch merges, collision policies, WSL2 path pasting,
> monitor-aware `main()`). Decimate-specific exit-code mapping (the
> STL-to-STEP harness maps every nonzero exit to ERROR): 0 OK / 1 ERROR
> / 2 DECLINED / 3 USAGE / 4 FIDELITY, each its own row status +
> plain-English note; the DECLINED note refines into the two real cases
> (invariant violation vs STEP sew failure on open/non-manifold input);
> FIDELITY = STEP written but round-trip unverified. Planar-tolerance
> field pre-validated before any spawn (empty = CLI default 1e-6; flag
> appended only when it differs); `--strict` checkbox. CSV report gains
> `decimate_summary` + `decimate_lines` columns (best-effort parsers,
> cross-checked against live `run_cli` output). Verified: 24 headless
> AST-extraction tests (`tests/test_decimate_gui.py`), 101 on-screen
> smoke checks (`work/decimate_gui_smoke.py`, DISPLAY=:0), full
> worktree pytest **404 passed / 10 skipped** (baseline 380/10 at
> `42e2ed7`; 21-min serial run — the 900 s cap is too short for this
> suite). Docs: `decimate_gui.md`. Branch tip now `2423e35` (pushed,
> origin verified unmoved pre-push); merge into main still pending
> (Grok/Dustin; additive footprint unchanged — no main.py/README edits).
>
> **Latest (2026-12-31 night — Spring Winder Top/Bottom quality session:
> root cause diagnosed + general-purpose tessellation fix implemented and
> verified LOCALLY on branch `diagnose/spring-winder-quality`; PUSHED
> 2026-12-31 per Dustin's go-ahead; main stays at `bdeba26`):** Dustin
> asked for diagnosis + fix of the two Spring Winder fixtures' poor STEP
> outputs (both rc=4; Top's output was a 373%-error bbox box). Ground rules:
> general-purpose fixes only, no Spring-Winder-specific hacks, `assemble.py`
> / `tilted_features.py` never touched, no push until Dustin's go-ahead.
> **Root cause (committed: `work/SPRING_WINDER_ROOT_CAUSE_20261231.md`,
> `611a117`):** **Top** — a valid 0.35%-error axis-1 section-slab solid was
> SILENTLY DISCARDED because OCCT refused to tessellate two of its faces at
> the base deflection (~0.03 mm) and `section_slabs.recover_component`'s
> bare `except Exception: continue` swallowed the `ValueError` → pipeline
> fell back to the bbox box (95.5% fill of a 417,966 mm³ box, part fills
> 20.2%). **Bottom** — input mesh is perfectly clean; the failure is
> structural: 71.8% of its surface is truly curved while line+arc slabs fit
> 0 BSplines by design; the assemble adoption gate accepted the
> `passed=False` + euler-mismatched candidate anyway because it beat the
> bbox base. Bottom is UNCHANGED by this session's fix.
> **Fix implemented (local, uncommitted→committed at session end; NOT
> pushed):** (1) `fidelity._tessellate` — per-face refinement-ladder retry
> (`_retessellate_face`: Clean + `BRepMesh_IncrementalMesh` at base/10, /100,
> /1000, /10000, floor 1e-7 mm; raises the original `ValueError` only when
> the ladder is exhausted). Empirical design input: **whole-solid re-mesh at
> finer deflection does NOT work** (2 faces still missing at /100); per-face
> isolation DOES (Top's faces recover at /100 and /10). Retry fires only on
> failure → well-behaved solids unaffected. Side effect (intended): every
> candidate gate wrapping `fidelity._tessellate` (incl.
> `assemble._solid_tessellates`, used throughout `tilted_features.py`) now
> evaluates mesher-refused candidates on actual geometry. (2)
> `section_slabs.py` — the bare `continue` now logs
> `section-slab candidate axis=... discarded: <Exc>: <msg>` (⚠ `section_slabs.py`
> is on Dustin's leave-alone-unless-asked list — 4-line diagnostic change,
> flagged for his review/revert). (3) `tests/test_spring_winder_fixes.py` —
> deliberate pin update (the docstring allows it with new evidence): Top
> output 399,113.9465/euler −54 → **83,986.4507/euler −68**; Bottom pin
> unchanged.
> **Measured (deterministic, full `main.py` runs):** Top base bbox →
> **section slabs (axis=1, 7 slabs)**; volume error 373.5% → **0.354%**;
> deviation 38.77 → **6.91 mm**; euler −54 → −68; still rc=4 (reason
> deviation,topology — the input's stray 10-face negative-volume sliver
> makes euler −65 unmatchable, and 6.91 mm > 0.75 mm limit; faithful
> EXIT_OK needs the decimation route on `feature/planar-decimation` or
> input hygiene). Notably the final fidelity gate on Top's STEP output ALSO
> heals two faces — without fix (1) the gate itself would crash with
> `ValueError` on this output. Bottom byte-identical (64,460.0368 / −8 /
> rc=4). **Verified:** `revolved.compare` no longer raises on the slab
> solid; `tests/test_spring_winder_fixes.py` 2 passed;
> `test_fidelity_reasons.py` + `test_chair_tray_fixes.py` +
> `test_cap_rim_fillets.py` 37 passed (the `_solid_tessellates` consumers);
> full suite run at session end (baseline 349 passed / 2 skipped).
> **Open:** Bottom needs decimation route or adoption-gate change (root-cause
> doc directions 2–3 — `assemble.py` is never-edit); Top's input sliver is a
> fixture defect worth reporting upstream (direction 4); push of the branch
> awaits Dustin's go-ahead. Details: root-cause doc's "Fix status" section.

> **Latest (2026-12-31 — Dustin's three tolerance-quirk files reviewed;
> pcurve-heal proposal DEFERRED by Dustin's `d5190e1`; main kept GREEN):**
> Pulled `9ce4744..d5190e1`. Dustin added `work/OCCT_TOLERANCE_QUIRK.md`
> (in-memory vs STEP-reload tolerance observation),
> `work/OCCT_TOLERANCE_FIX_HANDOFF.md` (drop-in in-memory heal for Grok),
> and `work/test_pcurve_heal.py` (its test), + a docstring pointer in
> `tilted_features.py`; then `d5190e1` recorded his face-diff findings +
> a Gemini pcurve-heal evaluation. **Main was RED at `44b4314`** (no
> pytest config → bare `pytest` collects the work/ test; it failed).
> Quality findings + actions: (1) **two OCP API bugs fixed** —
> `BRep_Tool.Curve_s` (needs output args) → `BRepAdaptor_Curve`, and
> `TopTools_ListOfShape.cbegin()` (absent in this OCP build) → plain
> iteration — in the test + the handoff doc (matches Dustin's own
> Findings); the test now runs cleanly and fails only at its tolerance
> assertion. (2) The documented heal is **circular** (`FixAddCurve3d`
> rebuilds from the pcurves just removed) and **cannot lower tolerance in
> place** (`BRep_Builder.UpdateEdge(E,Tol)` only raises) — probed. (3)
> **Dustin's `d5190e1` defers the proposal**: on the real Chair Tray solid
> all 20 loose CIRCLE edges (on CYLINDER faces, where pcurve
> re-projection is a no-op) stay loose and the 3 mm cut still fails; the
> synthetic fixture does not reproduce that defect. **I reverted my own
> candidate rewrite** (a synthetic-only pass must not resurrect a deferred
> spec) and instead recorded a **CANDIDATE** sequence — strip →
> `BuildPCurveForEdgeOnPlane` → `ShapeFix_Shape` →
> `ShapeFix_ShapeTolerance.SetTolerance` → safety gate (passes all 7
> synthetic assertions, max_tol 0.21→1e-4) — in
> **`work/pcurve_heal_candidate_20261231.md`**, clearly marked
> synthetic-verified ONLY / NOT real-solid-verified / in-place-mutation
> caveat / required verification spelled out. NOT wired into production.
> (4) **Main kept green (Dustin's call, "Option 2"): renamed out of
> default collection** — `work/test_pcurve_heal.py` →
> `work/pcurve_heal_proposal.py` (git mv, history kept) + docstring
> banner explaining the deferral; the dormant xfail marker stays inside
> (fires honestly if ever renamed back). It was the only `test_*.py`
> under `work/`, so the "bare pytest collects work/" hazard is closed.
> Path pointers updated across the QUIRK doc, FIX_HANDOFF banner, and
> candidate doc. **Full pytest at `d5190e1` + this docs commit: 349
> passed / 2 skipped (351 collected), exit 0 — main GREEN**, matching the
> `9362f5c` baseline once the 2 proposal tests leave collection.
> **Mid-suite updates from Dustin (merged ff `d5190e1..17eba02`,
> docs-only; the green result above stands — no Python changed):**
> `ee266ed` appends Gemini follow-up ideas to the FIX_HANDOFF doc —
> including a second **untested** prototype `heal_solid_in_memory_v2`
> (deep copy first, `ConvertToRevolution_s`, targeted `ShapeFix_Wire`,
> `LimitTolerance`, strict gates) and an `inspect_solid_quirk`
> diagnostic. `17eba02` adds `work/OCCT_TOLERANCE_TRACE_20261231.md`:
> an instrumented end-to-end run localizes the **first** loose-tolerance
> source to `recover_pocket_floor_fillets()` fillet build #3 (floor
> index 2: max tol 5.1e-6 → 0.1615 mm, 18 loose edges; cap-rim later
> reaches 0.20841 mm), recommends keeping the STEP fallback, and
> prescribes capturing a BREP pair at that fillet + topology/geometry
> diffs + ablations before any repair. Both align with the deferral;
> neither is verified repair behavior.
> **Next:** Dustin/Grok may evaluate the candidate (or Dustin's v2) on
> the captured pre-cut Chair Tray solid (candidate doc §Required
> verification; trace doc §Recommended next investigation) before any
> adoption; the trace suggests floor fillet #3 is the better diagnostic
> focus (source, not symptom). The heal still lives only in the proposal
> file + doc (move to a production module if adopted).
> `_roundtrip_step_solid` stays the production mitigation regardless.
>
> **Latest (2026-12-31 — bf4f4da regression FIXED by Grok (`9362f5c`,
> cut-and-verify per dossier §9); planar-decimation feature COMPLETE,
> pushed as `42e2ed7`; main green):** Grok's fix landed on origin/main
> (`9362f5c` "Verify fillet cuts directly instead of relying on
> intersection volumes"): the deferred cap-fillet cuts and all four
> per-loop rim cuts now cut-and-verify (remove > 25% of tool volume,
> stay one valid manifold solid that tessellates) instead of
> intersect-and-skip, plus a scoped STEP round-trip retry when a
> solid's max edge tolerance exceeds 0.05 mm. Sentinel
> `test_units_flag_ignored_for_3mf` GREEN — 4_Squares exit 4→0 (vol
> 708446.71; body-2 vol error 2.056%→0.033%, max dev 4.004→0.0217 mm);
> Chair Tray's 3 mm rim step is now a 1 mm cylinder (all four top
> loops 2128.21/2128.21 mm, 100%; faces 168→172; +0.040% vol);
> Part_Holder unchanged. Grok's suite: 336 passed / 10 skipped / 1
> deselected. The dossier→Grok→fix loop is CLOSED (details: STATE.md
> top entries + `work/regression_bf4f4da_20261230/`).
> **Planar-decimation feature branch complete — `42e2ed7` pushed**
> (explicitly: `git push -u origin feature/planar-decimation`; on top
> of `6fdfcb4`). Adds to phases 1–2 (`15ed0ab` engine, `d334062` STEP
> export, `57e1e1c` CLI): (1) **multi-solid export** — `build_solids`
> returns one solid per closed shell (a BRepCheck-invalid sewn solid
> is offered to `ShapeFix_Solid`, accepted ONLY if repaired-valid AND
> volume unchanged within 1e-6 relative; `build_solid` keeps the
> single-shell contract), `mesh_to_step` exports a compound when N>1,
> `verify_step(expected_solids=...)` re-imports and sums; (2)
> **phase-3 exact-coplanarity merge gate** — a patch merges into ONE
> face only if every triangle deviates ≤ 1e-12 (`EXACT_COPLANAR_TOL`)
> from the patch reference plane; tol-only patches stay faceted (per
> `FINDINGS_coplanarity_20261230.md`); per-face BRepCheck fallback
> counts `n_patch_invalid`; (3) **closed-2-manifold input gate** —
> every undirected edge must be shared by exactly two triangles, so
> Spring Winder Top (non-manifold edge count=4 where its stray
> negative-volume sliver touches the body) DECLINES again
> (`test_top_step_export_declines` green) while Filament_Feeder
> exports as a 6-solid compound (a per-component volume check does NOT
> separate the stray — union-find merges it through that edge). Full
> worktree pytest **380 passed / 10 skipped** = commit gate. Corpus
> e2e: Feeder exit 0, 6 solids (1 repaired), 20811 faces, rel-Δ
> 5.2e-11; Chair Tray exit 0, 20497 faces (805 patch), rel-Δ 8.0e-12;
> Part_Holder exit 0, 46498 faces, rel-Δ 2.9e-14. Evidence committed
> under `work/preserve_20261230/` (40 files: scripts + FINDINGS/DESIGN
> docs; regeneratable STEP outputs/logs gitignored —
> comparison_20261229/steps/ policy). **Next:** Grok/Dustin merges
> `feature/planar-decimation` into main (additive footprint: no
> main.py/README edits, conflict-free); `main.py` integration stays a
> separate tiny change on main.
>
> **RESOLVED 2026-12-31 (fixed by Grok's `9362f5c` — see Latest above;
> original entry kept as the historical record):** Dustin's cap-rim
> merge broke `4_Squares_Medium_Difficulty.3mf`; root cause isolated AND
> fix validated; main push was HELD. `bf4f4da` (cap-fillet deferral
> triage) breaks `tests/test_units.py::test_units_flag_ignored_for_3mf`
> (exit 4, body 2). Probe-confirmed mechanism: the deferred re-application
> guard (assemble.py ~7510) skips a legitimate fillet cut when OCC
> `Common` returns an empty intersect on a near-tangent tool/base pair —
> even though the tool-bbox region is 100% solid material (material-
> fraction probe) and `base.cut(tool)` removes the full spandrel
> (force-cut probe E0d → rc=0, geometry identical to pre-regression, vol
> 708446.71). The rim path (`recover_cap_rim_fillets`/`_bridge_cap_rim_gaps`)
> is a NO-OP here and fully exonerated. **The fix is Grok's** (`assemble.py`
> is on the never-edit list); validated fix direction = cut-and-verify
> instead of intersect-and-skip — dossier §9. Everything is committed in
> `work/regression_bf4f4da_20261230/` (dossier + all logs + probe patch +
> `run_probe.sh`). Test evidence on red main: pytest 1/339/2 (sole failure
> = sentinel); goldens 2-pass-on-red (don't cover squares — gap); tier
> full 432/6/10/2 (6 = sentinel + squares gate + 4 KNOWN user-GT FAILs).
> **Push state:** UPDATED 2026-12-30 — Dustin directed a push; merged
> origin/main (`fc90614` concave-torus clip + `d73a69c` per-loop fillet
> pass; both touch only `tilted_features.py`, sentinel STILL red at
> vol 711735.1798 `reason=deviation,volume`; their 49 tests pass) as
> `087d228` and pushed `d73a69c..087d228`. Local == origin/main, red;
> dossier is now on origin for Grok to pull. Green-suite gate waived by
> Dustin's explicit push directive.
> **Next:** Dustin → Grok with the dossier; resume planar-decimation
> feature work (multi-solid export + phase-3 merge gate) meanwhile.

> **Latest (2026-12-30, late-night session II — planar-decimation PHASE 2
> COMPLETE as `d334062`; ONE DECISION NEEDED on degenerate tris):**
> `step_export.py` (323 lines) + `tests/test_step_export.py` (10 tests)
> committed as `d334062` on `feature/planar-decimation` (on top of phase
> 1 `15ed0ab`) and pushed. Pipeline: engine's real loop-walking → one
> planar face per patch >= MIN_PATCH_FACES (outer-CCW/hole-CW wires) +
> per-tri faces otherwise → sew → single-SHELL + `NbFreeEdges == 0` +
> `BRepCheck_Analyzer` + positive-volume gates → STEP export →
> `verify_step()` re-import hard gate (1 solid + rel vol <= 1e-6);
> per-patch face failure falls back to per-tri (counted in stats). Full
> worktree pytest **345 passed / 10 skipped, exit 0** (23:59) = the
> commit gate. Real fixtures: Chair Tray → valid solid (round-trip Δ
> 1.4e-13, 0 fallbacks, 19 s), Part_Holder → valid solid (Δ 4.3e-15, 0
> fallbacks, 46 s) — **tol-only/drift patches absorbed gracefully**
> (probe: 29 Part_Holder patches > 1×tol, max 1.999e-6 mm, bounded by
> the engine's 2×tol global gate; OCCT tolerates it, no sewing cracks →
> phase-3 exact-coplanarity filter is policy, not correctness).
> **⚠ DECISION NEEDED — degenerate-tri pipeline gap:** Filament_Feeder
> CANNOT be exported end-to-end: its 83 zero-area collinear slivers are
> (a) load-bearing (dropping opens 133 boundary edges → not watertight)
> and (b) impossible as faces; the engine PRESERVES them verbatim
> (phase-1 "user's data" stance; verified in=83 out=83) while
> step_export REFUSES them. Options: **(A)** collapse in engine
> preprocessing (reverses phase-1 stance), **(B)** collapse in
> step_export preprocessing, **(C)** accept + document. Full analysis +
> probes: `work/preserve_20261230/FINDINGS_degenerate_20261230.md` +
> `FINDINGS_coplanarity_20261230.md` (feature worktree, uncommitted).
> **Do not fix unilaterally.** Next: Dustin's A/B/C call → phase 3
> single-face merge → phase 4 CLI + `DECIMATE.md`.
>
> **Latest (2026-12-30, late-night session — planar-decimation PHASE 1
> COMPLETE):** `decimate.py` (640-line mesh engine) +
> `tests/test_decimate.py` (19 tests) committed as `15ed0ab` on
> `feature/planar-decimation` (rebased on `f015b0b`, on top of spike
> `79d72a0`) and pushed with `git push -u origin
> feature/planar-decimation --force-with-lease` (remote had diverged
> at old-base `a6a7045`). Full worktree pytest **335 passed / 10
> skipped, exit 0** (25:29) — that was the commit gate. Engine design:
> planar-patch grouping (tol 1e-6 mm, `--strict` exact) → per-patch
> boundary-preserving retessellation (in-module ear-clipping, zero new
> deps; hole bridging = zero-width slit splice) behind three gates:
> per-patch **boundary-edge-set** gate (fail → keep original tris),
> **degenerate** gate (refuses only NEW degeneracies), **volume**
> invariant for watertight inputs (`DEFAULT_VOL_TOL = 1e-4`, loose
> gross-error backstop — volume is a reported soft metric; the 4
> Filament_Feeder drifting patches were proven legitimate sliver
> cleanup). Verified on all 3 reducible fixtures: Chair_Tray
> 29332→29124 (−208 = potential exactly), Filament_Feeder
> 25836→25724 (−112 exactly), Part_Holder 62758→62610 (−148);
> watertight before/after; corpus audit unchanged (3/66 reducible →
> positive tests are synthetic: subdivided box 48→36 + exact volume,
> grid plate, L-shape, multi-hole plate, annulus; pinch-point patches
> correctly refused). **GUI log-behavior option landed on main** as
> `2b87cd0` (pushed): per-run (default) / daily / append (5 MB cap +
> roll) batch logs, persisted as `log_mode`; path logic in module-level
> `batch_report_path()` (AST-extraction test, no Tk import); headless
> `_write_reports` smoke ALL PASSED; `test_units` +
> `test_planar_polyhedra` 34 passed. Full pytest at `da8da1d`: **328
> passed / 2 skipped** (Grok's recovery pull green suite-wide).
> **Phase 2 (STEP export) drafted + sandbox-validated** (not yet
> integrated): `step_export.py` reusing the engine's real
> loop-walking; sew → `NbFreeEdges == 0` → `BRepCheck_Analyzer` →
> positive-volume → STEP export → `verify_step()` round-trip gate;
> 15/15 smoke + 10/10 pytest in `/tmp/opencode/phase2_check` (box → 6
> faces/vol exact, L-prism → 8 concave faces, holed prism → 10 faces,
> refusal paths + fallback branch green); drafts in
> `work/preserve_20261230/` (feature branch). **Next:** integrate +
> gate phase 2 → phase 3 single-face merge → phase 4 CLI +
> `DECIMATE.md`.
>
> **Latest (2026-12-29, GUI agent):** Layer 3 **GUI side implemented** —
> `fidelity_summary()` in `stl_to_step_gui.py` now prefers the machine-
> readable `reason=` token from `ae40eb2`'s RESULT line (prefixed
> `[deviation,topology,volume] ...`, prose facts kept as detail); the prose
> parse remains the fallback for the token-less Phase-2 paths
> (main.py:740 spheroid-declined emitter; collector-less --skip-fillets/
> --skip-chamfers checks :479/:616). Verified at `ae40eb2`: GUI smoke all
> checks pass (+5 new Layer-3 checks), `tests/test_fidelity_reasons.py`
> 8/8 (the timeout noted in its STATE entry did not reproduce here),
> end-to-end: real `main.py` exit-4 stdout (plate_blind_cone.step) feeds
> through to a token-prefixed summary, and **full pytest 288 passed**
> (20:40; golden-pin re-run at this HEAD: 2/2, 5:10 — closes the pin gap
> noted in the pipeline-side entry). Rebased onto Dustin's `4e52ca6`
> (--recovery flag; default path unchanged) before pushing: targeted
> re-verification at 4e52ca6 + GUI diff = 72 passed + smoke 114/114. **Item-2 note**: Dustin's
> `ae40eb2` does NOT address the stale face/volume numbers in his
> `bc66785` STATE entry (102 faces / 27,301.52 mm³ vs ledger 80 /
> 27,231.418 — golden pin proves the ledger correct); his entry left
> untouched, awaiting his call. Details: STATE.md top entry.
>
> **Follow-up (same session):** GUI side of `4e52ca6`'s `--recovery`
> flag implemented — "Recovery policy" drop-down (parametric/simple/
> mix/best) in the CLI config frame, persisted (`recovery_mode`,
> invalid → parametric), `{recovery}` placeholder, appended as
> `--recovery <mode>` ONLY when non-default and the template lacks it;
> HELP_TEXT gained a RECOVERY POLICY section. Smoke **130/130**
> (+16 checks); `test_units` + `test_planar_polyhedra` **33 passed**.
> Stale main.py line numbers in GUI/smoke comments switched to commit
> references (`4e52ca6` shifted them). Dustin's exit-code question for
> the recovery paths answered in `work/PLAN_exit4_useful.md` §8:
> recommends ONE new outcome-based code **`5 = APPROXIMATED`** (not
> per-mode) + `RESULT: APPROXIMATED exit=5 ... recovery=simple
> kind=localized` + console NOTE + GUI table/note entries once it
> lands; fallback if exit 0 must stay: distinguishable RESULT line
> only. **Dustin's call — not implemented** (pipeline side is his/
> Grok's territory).
>
> **Resolution (same day):** Dustin implemented option B as
> `aa88284` ("Exit 5 when --recovery applies a non-parametric
> approximation"): `EXIT_APPROXIMATED = 5`, recovery.py's
> `_report_approximation` emits `RESULT: APPROXIMATED exit=5 ...
> recovery=simple kind=localized|prism` + a one-shot `main: NOTE:`
> line, `--skip-fillets/--skip-chamfers` preserve exit 5, tests
> updated. **GUI side implemented too** (rebased onto `aa88284`):
> exit 5 → row status "APPROXIMATED" (distinct from OK/ERROR), note
> `Exit 5: approximation applied — recovery=..., kind=...` (new
> `approx_summary()` parser; fieldless --skip-fillets emitters fall
> back to the `_MAIN_PY_EXIT_HELP[5]` table entry), batch summary
> gains `Approximated: K`, CSV `fidelity_lines` now also captures the
> `main: NOTE:` line. Smoke **147/147** (+17); `test_recovery` +
> `test_fidelity_reasons` **32 passed** (Dustin's updated tests);
> `test_units` + `test_planar_polyhedra` **33 passed**. Per Dustin's
> ask, `run_local_tests.py` + `work/track_runs.py` also learned the
> new RESULT line (regex alternation + verdict-map `5:` entries —
> zero behavior change today; neither passes --recovery yet). §8
> remains the design record.
>
> **Same-day follow-up:** Dustin decided exit 5 counts as XFAIL for
> stabilizing-tier jobs — implemented in `run_local_tests.py`
> (`rc in (2, 4, 5)`) + `local_test_tiers.json` description updated.
> Also answered his fit-check question: the exit-5 path runs the same
> `fidelity.check()` as the main gate, so stdout carries the full
> per-body volume/deviation block + Dustin's verdict NOTE; the GUI
> CSV captures it all (Note column shows mode/kind only — verdict
> extension offered, not done).
>
> **Same-day follow-up 2:** Dustin approved the verdict extension
> (with his wording for the fieldless case). Implemented in
> `stl_to_step_gui.py`: new `gate_verdict()` parses the three
> aa88284 NOTE phrases (passed / failed / unavailable); field-carrying
> exit-5 notes append `; approximation gate failed|passed` (or
> `; gate verdict unavailable`); fieldless `--skip-fillets`/
> `--skip-chamfers` notes become Dustin's plain text "Exit 5:
> approximation applied — the output STEP was written but is not a
> fidelity pass; inspect it before use" (the `_MAIN_PY_EXIT_HELP[5]`
> entry dropped its `(--recovery fallback: …)` parenthetical to match;
> `explain_exit_code` has a single call site, so nothing else moved).
> Smoke **152/152** (+5: 4 `gate_verdict` unit checks + a failed-gate
> e2e worker run); `test_units` + `test_planar_polyhedra` **33
> passed** (the AST-extracted `explain_exit_code` is unaffected by the
> wording change — it pins exit 2 / convert_3mf / code 0 only).
>
> **Same-day follow-up 3 (Dustin: "pull and fully test", then the
> tooltip fix):** Pulled `176ba03` (option-c sector-union fill) and
> ran the full battery: full pytest **319 passed / 2 skipped / 0
> failed** (21:50 — the 2 skips are the opt-in `CADREV_GOLDEN=1`
> golden module; Dustin's 60/63 golden baseline at this commit
> stands, the 3 mismatches are the `inbox/` inputs that never enter
> git); `run_local_tests.py --tier medium --skip-pytest` **46/46
> PASS** (all three 5-10 arc sector-union fixtures match Dustin's
> STATE table: max dev 0.0157 / 0.0107 / 0.0027 mm). Then Dustin
> asked for the recovery-policy mouse-over text: the combobox
> tooltip still carried the pre-`aa88284` claim "exit 0 then means
> an approximation was applied" — corrected to the exit-5 semantics
> ("applied approximation exits 5 (APPROXIMATED) ... Exit 0 always
> means a faithful parametric reconstruction"). The ToolTip
> reference is kept as `self.recovery_tip` and pinned by a new
> smoke check so the hover text can't silently drift again (it
> already did once). Smoke **153/153**; AST GUI tests **33
> passed**.
>
> **Follow-up 4 (2026-12-30, Dustin: "push fixtures/stl/stock
> extremely simple.stl" → "will likely fail for now, but add it
> where appropriate"):** Pushed the fixture as `e6e173e` (on-disk
> name `Stock_Extremely_Simple.stl`; the `:Zone.Identifier` sidecar
> is gitignored). Pre-push mesh check: watertight, genus 0 (Euler
> 2), single body, 1128 tris, 25.00 × 6.50 × 58.91 mm, 6738.57
> mm³ — matches Dustin's stats (Steel, 52.898 g @ 0.008 g/mm³).
> First E2E (default flags, `e6e173e`): **DECLINED exit 2** — 0
> solids reconstructed (153 plane patches, 137 non-axis-aligned,
> box grouping fails, `vol_ratio=nan`), no output; worse than a
> fidelity reject. Registered in both registries:
> `local_test_tiers.json` (family Stock, **stabilizing**, smoke
> false — exit 2 ∈ XFAIL set) + `fixtures/manifest.json` (new
> `Stock_Extremely_Simple` family, Dustin's GT `volume_dustin =
> 6738.577` + decline record, Shoulder_Pad pattern). Verified:
> single-part harness run → **XFAIL "declined" → LOCAL TESTS
> PASSED**; full tier now 24 real (18 passing + 6 stabilizing).
> Tracker/golden deliberately untouched: `gen_golden.py` sources
> from the latest `runs.csv` run and the opt-in completeness test
> compares ledger ↔ latest run (runs.csv unchanged → still 63
> names); the next `track_runs.py --set all` + `gen_golden.py`
> picks the fixture up automatically (declined parts pin as
> exit-2/no-output entries, like `Stock_A3_*.step`).
>
> **Follow-up 5 (2026-12-30, Dustin: "do the same for the other
> stock_ files"):** `Stock_Simple.stl` + `Stock_Very_Simple.stl`
> pushed as `63ac5a2` (Very_Simple is the same 127584 bytes as
> Stock.stl but a different sha256 — not a duplicate). Both
> watertight, genus 1 (Euler 0, one through-hole); Dustin's GT
> stats match the meshes to <0.01 mm³. First E2E (tree `4346b27`):
> both **FIDELITY_FAILED exit 4** with the same two-stage
> signature — the raw additive reconstruct fails hard (Simple: 4
> solids, body-0 volume -95.4%, genus 1→0, dev 72.69 mm;
> Very_Simple: 1 solid, -91.4%, genus 1→0, dev 45.91 mm — the
> RESULT line reports this stage for Very_Simple), but the
> **fillet-fallback solid preserves the hole** (Euler 0→0,
> topology match) at excellent volume (Simple +0.83%, Very_Simple
> **-0.046%**); the only remaining gate failure is **surface
> deviation**: 1.5241 > 0.6812 mm / 3.6414 > 0.3786 mm. Both
> registered **stabilizing** (family Stock; full tier now 26 real:
> 18 passing + 8 stabilizing) + manifest families with Dustin's
> GT. Verified: harness single-part runs → both XFAIL → LOCAL
> TESTS PASSED. Stock family now 7 entries (4 STL + 3 STEP), all
> stabilizing. Tracker/golden untouched (same reasoning as
> follow-up 4).
>
> **Follow-up 6 (2026-12-30, Dustin: "swap stock_very_simple.stl
> for stock.stl in any tests ... then delete stock.stl"):** Push
> part already done (`e6e173e` + `63ac5a2` on origin). Reference
> check: the only live consumer is `tests/test_recovery.py:21`
> (`DECLINED` fixture); the rest are historical artifacts
> (output_step reports, comparison logs) left alone. The swap
> premise turned out false — the two files are the same nominal
> part (identical 84-byte header, 2550 tris, volume identical to
> 1e-4 mm³, Euler 0) but different triangle payloads and different
> pipeline behavior: **Stock.stl exits 2 (DECLINED), Very_Simple
> exits 4 (fidelity)**. Verified: swapping the test reference
> breaks `test_simple_approximates_declined_mesh` (assert 4 == 5 —
> recovery "could not approximate the failing region", global
> deviation); Stock.stl is the repo's only declined→prism-path
> fixture. Stock_Extremely_Simple.stl (also exit 2) verified as a
> passing alternative (2 passed). **Dustin's call: KEEP
> Stock.stl** — no delete, no swap; tree restored byte-identical
> and both DECLINED tests re-verified green. GOTCHA: never swap
> one file for the other in tests — same part name, different
> exit behavior.
>
> **Follow-up 7 (2026-12-30, NEW FEATURE BRANCH `feature/planar-decimation` — planar decimation for faceted files):** Dustin commissioned a new feature: a tool that takes `.stl` / `.3mf` / triangulated `.step`/`.stp` and reduces triangle count **only where it cannot affect the geometry** (over-tessellated flat faces — from 2-triangle quads up to thousands of triangles on a single plane). Use case: "freeing flat surfaces for editing while making no changes." **Status at this handoff: design + corpus recon complete; NO feature code written yet** (Dustin: "prepare a handoff before you get to writing any code").
>
> **Workflow (agreed):** work happens in a **separate git worktree** `/home/dustin/cadrev-planar-decimation` on branch **`feature/planar-decimation`**, branched from `origin/main` (`9f9d62d`, Grok's tip then — origin has since advanced to `da8da1d`, Grok's `--recovery=mix`/`best` work, so rebase the branch onto the latest origin/main before merging) — NOT from the stale local `main` (`d3bb549`), and NOT in the main checkout (Grok is editing files there right now). Dustin will have **Grok merge the branch into main** later; it may fall 20+ commits behind → keep the footprint **additive** (new module + tests + new doc; no `main.py`/README edits while Grok is active) for a conflict-free merge. **Doc updates (STATE/HANDOFF) go on main only, never on the feature branch** (avoids newest-first doc conflicts). **GOTCHA:** `git worktree add -b feature/planar-decimation origin/main` auto-set the branch's upstream to **origin/main** — a bare `git push` would target main; push explicitly with `git push -u origin feature/planar-decimation` (G11).
>
> **Dustin's decisions (2026-12-30):** output format = **STEP/STP** (accept `.step`/`.stp` in, write `.step` by default) — the point is freeing flat surfaces for CAD editing, so output stays in the STEP family; input = faceted files. Planarity = **default tol 1e-6 mm + a `--strict` flag** (exact-coplanar only); deviation always measured + reported; tol-only (non-exact) patches stay faceted on STEP export (merging a ~1-nm-off wire into a true planar face risks sewing cracks). **Synthetic test STLs allowed** ("Feel free to create any .stl files you need"). Edits to existing files OK if they don't bloat the project or hurt runtime — but stay additive on the branch.
>
> **Algorithm (v1):** group adjacent triangles into planar patches (shared-edge + normal-angle + within-tol distance test) → retessellate each patch's boundary polygon (holes included) using **only its boundary vertices** (ear-clipping with hole-bridging, implemented in-module) → drop every interior vertex of the patch. Non-planar regions stay bit-identical. Safety by construction: patch boundaries never change → adjacent faces untouched → watertightness/genus/volume preserved; verified after the fact, and if any invariant breaks the tool refuses to write and keeps the original. **v2 opt-in (not v1):** collinear-boundary "straightening" (touches interfaces with neighboring faces). No new pip packages (shared venv): numpy + the repo's own `io3mf.py`/`stl_io.py` + in-module ear-clipping. Verified absent: lib3mf, networkx, shapely, mapbox_earcut, triangle, open3d, fast-simplification. Present: trimesh 5.2.6, numpy 2.5.5, scipy 1.18.1, cadquery 2.8.0 (OCP), pymeshlab 2025.7.
>
> **STEP export plan (phases 2–3):** per planar patch build ONE planar B-Rep face from its boundary wires (outer + hole wires, `BRepBuilderAPI_MakeFace`); non-planar triangles stay individual faces; sew (`BRepBuilderAPI_Sewing`) → `BRepBuilderAPI_MakeSolid` → `BRepCheck_Analyzer` validity gate → export STEP (cadquery `exporters.export`) → re-import + compare volume/face-count. **De-risk spike WRITTEN but NOT yet run:** `work/step_spike.py` on the feature branch (subdivided box → merge 6 planar patches → sew solid → STEP round-trip; commit `a6a7045`). **Running it is the first next step.**
>
> **Corpus audit (2026-12-30, all 66 `fixtures/stl/*.stl`, tol 1e-6; scripts `work/decimate_analysis.py` + `work/funnelcake_analysis.py` on the feature branch — commit `a6a7045`; findings recorded here):** only **3 of 66** fixtures have ANY reducible triangles — Chair_Tray (208), Filament_Feeder_Meshbody (112), Part_Holder (162) = **482 tris total (~0.05% of corpus)**. Everything else is already minimally tessellated on flat faces (CAD exporters merge coplanar facets). **Funnel_Cake (Dustin's question):** largest flat face = 439 tris but **0 interior vertices** — count is boundary-driven (437 boundary verts + 3 loops → min triangulation 439 = current, provably minimal); all 5 Funnel_Cake files are 100% faceted (no curved surfaces). → Excellent **no-op/invariant** test cases, useless for positive-reduction tests. **Design insight:** on a flat face, triangle count is driven by boundary complexity, not over-tessellation; a boundary-preserving decimator can only remove INTERIOR vertices (G12). Positive-reduction tests therefore need **synthetic over-tessellated meshes** (Dustin approved).
>
> **Phasing (each commit tested, on the branch):** (1) mesh engine `decimate.py` (planar-patch grouping + hole-aware ear-clipping + invariants) → (2) STEP export (sewn shell → solid → validated) → (3) single-face merge for flat patches → (4) CLI `decimate.py IN OUT [--planar-tol T] [--strict]` + `DECIMATE.md` + `tests/test_decimate.py`. Integration into `main.py` deferred to a tiny separate change on main after Grok's merge. Tracker/golden/runs.csv untouched by this feature.
>
> **Next steps:** (1) run `step_spike.py` to de-risk the STEP B-Rep path; (2) build `decimate.py` engine + in-memory unit tests; (3) generate synthetic test meshes; (4) STEP export + single-face merge; (5) CLI + docs. No open blocking questions — Dustin's two decisions (STEP out; tol+strict) are made.
>
> **Follow-up 8 (2026-12-30, late night — planar-decimation PHASE 1 SHIPPED as `15ed0ab`; GUI log option shipped on main `2b87cd0`):** Follow-up 7's next steps (1)–(3) are DONE. (1) `step_spike.py` RAN GREEN (`79d72a0`: subdivided box → 6 planar patches → sew → validated solid → STEP round-trip; fixed a toy-mesh + boundary_loops bug en route — the spike's angle-sort loop walker is a TOY; phase 2 must reuse `decimate.py`'s real loop-walking). (2) `decimate.py` engine + (3) synthetic test meshes DONE: `tests/test_decimate.py` 19 tests green, committed `15ed0ab` on `feature/planar-decimation`, pushed (G11; `--force-with-lease` over old-base `a6a7045` — the remote branch predated the rebase). Gates: per-patch boundary-edge-set, new-degeneracy-only refusal, watertight-input volume backstop (`DEFAULT_VOL_TOL = 1e-4`). Real-fixture verification: Chair_Tray −208 / Filament_Feeder −112 / Part_Holder −148 tris, all exact vs potential, watertight in/out. Full worktree pytest at `15ed0ab`: 335 passed / 10 skipped, exit 0. Dustin's GUI log-behavior fallback task DONE on main (`2b87cd0`, pushed): per-run / daily / append(5 MB, roll) modes persisted as `log_mode`, testable via `batch_report_path()` (AST convention), headless smoke green. Remaining: step (4) — integrate phase 2 (STEP export; drafted + sandbox-validated 15/15 + 10/10, see the Latest block + `work/preserve_20261230/` on the feature branch) then phase 3 single-face merge; step (5) CLI + `DECIMATE.md`. Integration into `main.py` deferred to a tiny separate change on main after Grok's merge (unchanged plan).
>
> **Follow-up 9 (2026-12-30, late night II — planar-decimation PHASE 2 SHIPPED as `d334062`; degenerate-tri DECISION NEEDED):** Follow-up 8's remaining step (4) is DONE: phase 2 STEP export committed as `d334062` on `feature/planar-decimation` (pushed; `step_export.py` 323 lines + 10 tests; full worktree pytest 345/10 exit 0 = gate). Real-fixture validation: Chair Tray + Part_Holder export VALID solids with 0 fallbacks and exact round-trips (Δ 1.4e-13 / 4.3e-15) — tol-only/drift patches (up to 2e-6 mm, the engine's 2×tol global-gate bound) are absorbed gracefully, so phase 3's exact-coplanarity filter is a policy refinement, not a correctness fix. **NEW OPEN DECISION (blocks full-corpus export, NOT phase 3):** Filament_Feeder cannot export end-to-end — 83 zero-area collinear slivers are topologically load-bearing (drop → 133 boundary edges) yet impossible as faces; engine preserves them verbatim (phase-1 stance, verified in=83 out=83), step_export refuses them. Options A (engine preprocessing collapse) / B (export preprocessing collapse) / C (accept + document) — analysis in `FINDINGS_degenerate_20261230.md` (feature worktree `work/preserve_20261230/`, uncommitted). Dustin to pick before or alongside phase 3. Then: phase 3 single-face merge → phase 4 CLI + `DECIMATE.md`.

> **Latest (2026-12-29):** Exit-4 Layer 3 Phase 1 is implemented for the main
> path: `fidelity.check(..., collector=None)` and a trailing `reason=...` on
> the main `RESULT: FIDELITY_FAILED` line. Tests: `tests/test_fidelity_reasons.py`;
> verification details are in the top entry of `work/STATE.md`. GUI parsing and
> the skip-fillets/chamfers/spheroid emitters remain for the local GUI agent /
> deferred Phase 2. Older entries below describe the earlier plan.


> Successor session (2026-12-29, night, cont. 5): Dustin's three
> follow-up requests, all answered —
> **(1) All-input coverage (his question: "how many stl/3mf/step inputs
> had different outputs after the torus fillet code? Did you test every
> last part in fixtures?")**: ALL 155 on-disk pipeline inputs (fixtures/**
> + inbox/**) compared both sides of `6729f61`. The 63 ledger fixtures
> came from the committed v4 comparison; the **92 non-ledger inputs**
> were hashed by the new `work/comparison_20261229/run_full_inputs.py`
> (same gen_golden fingerprint/geometry-hash method; isolated worktrees
> `2d7dd49` = `6729f61^` vs `6729f61`; results in
> `logs_v4/full_inputs_{before,after}.json`; docs in
> `per_part_comparison_v4.md` § "All-input coverage"). **Answer: exactly
> 2 of 155 changed — both copies of the byte-identical Shoulder_Pad mesh
> (`fixtures/stl/` + `inbox/`, exit 4→0); 153/155 identical** (exit code
> + geometry hash). **Harness bug found + fixed mid-run**: the first
> pass named outputs after the inputs, keeping their extension — but
> `cq.exporters.export()` picks the format from the **output**
> extension, so `.stl`/`.3mf` inputs received STL/3MF bytes where
> main.py re-imports STEP (38 spurious exit-1 "STEP File could not be
> loaded", identical both sides → first-pass diff still apples-to-apples,
> but no real geometry hashes for those files; the ledger comparison
> never had the bug — gen_golden always writes `.step`). Fixed (outputs
> always `out_<input>.step`), both sides re-run clean; see gotcha G10.
> **(2) Shoulder_Pad promoted** per Dustin ("Please promote sholder
> pad"): `local_test_tiers.json` real_parts entry `status: "passing"`;
> verified with a targeted tier run → **1 PASS** (was XPASS). First
> verified at v4 (`6729f61`: exit 0, dev 0.3880 mm, vol +0.479%), then
> RE-verified at v5 (`bc66785`, see below: exit 0, dev 0.3172 mm, vol
> +0.05%) — the promotion note tracks the latest.
> **(3) Layer 3 (machine-readable exit-4 reasons) precise plan** written
> up in `work/PLAN_exit4_useful.md` § Layer 3 — collector dict on
> `fidelity.check` (default None, zero behavior change) → `reason=`
> token appended to the main-path `RESULT: FIDELITY_FAILED` line; GUI
> prefers the token with prose fallback; full compatibility audit
> (RESULT_RE has no end anchor; gen_golden unaffected; only
> test_cavities.py:82 parses stdout and reads body lines, unchanged).
> **Awaiting Dustin's sign-off — NOT implemented** (main.py/fidelity.py
> are his). Note for the plan: a `metrics` param existed on
> `fidelity.check` in `94bbf22` and Dustin's revert `2e19aef` removed it
> as part of unwinding that commit's candidate-preference behavior —
> the new proposal is report-only, no candidate logic.
>
> **Mid-session, Dustin pushed `bc66785`** (Shoulder_Pad v5 — general
> groove edge fillet detection + analytic recovery; `analytic_relief.py`
> +348 / `sculpted_plate.py` +29 / tests / **ledger regenerated**:
> 80 faces 47 CYL/25 PLANE/8 TORUS, 27,231.418 mm³ = +0.052% vs mesh,
> geometry_hash `1fb91f43…`, generated at his unpushed local tree
> `4cf9714`): rebased on top (fast-forward, no conflicts). VERIFIED at
> `bc66785`: `tests/test_shoulder_pad.py` + `test_analytic_relief.py`
> **11 passed**; targeted tier run **1 PASS, max dev 0.3172 mm** (his
> STATE's dev number, exact). His STATE entry's printed face/volume
> (102 faces / 27,301.52 mm³) does NOT match the ledger he committed
> (80 / 27,231.418) — golden pin **2/2 PASS** (445.81 s) at this HEAD
> proves the ledger == pushed code (all 63 fixtures; the other 62
> unchanged, so `bc66785` is output-neutral outside Shoulder_Pad), so
> the STATE prose is stale intermediate-run text and the ledger is
> authoritative (its volume matches his own "+0.052%" claim to the
> digit). The `tree: 4cf9714` stamp was his local commit at generation;
> its contents match the pushed tree.
>
> Successor session (2026-12-29, night, cont. 3): fetched Dustin's two
> mid-session pushes — **`2e19aef`** (reverts `94bbf22`'s shared edits
> in assemble.py/fidelity.py; adds `sculpted_plate.py` fallback wired
> into main.py on fidelity failure) and **`2d7dd49`** (new
> `analytic_relief.py`: orientation-agnostic groove + lengthwise
> fillet detectors, wired as `sculpted_plate.recover()`'s primary
> path; Shoulder_Pad now 68 pure-analytic faces, +0.496% vol, dev
> 0.5324 mm vs 0.4456 limit → still exit 4; ledger entry regenerated).
> **Inspected before rebasing:** fidelity.py's revert only removed the
> `metrics` param from `check()` — **stdout print formats unchanged**
> (all my parser regexes still valid; `check()` callers all use the
> 2-arg form); main.py's new fallback prints `main: sculpted-plate
> fallback skipped:` which my `fidelity_lines` prefixes correctly
> EXCLUDE (only `main: --skip` matches); skip-marker lines unmoved
> (main.py:477, 605); RESULT line shifted 1016→1028 (format same).
> Rebased clean (one STATE.md conflict: my entry kept on top, Dustin's
> v3 entry below). **Gotcha hit + fixed:** my first conflict-resolution
> script used `re.S` on the whole pattern, so the `>>>>>>>` marker's
> `.*` ran to EOF and silently truncated STATE.md to 68 lines (caught
> via the commit stat showing 2210 deletions; restored the full 2171-line
> ledger from origin and re-inserted my entry — amended before push).
> Post-rebase fast checks green: gui_smoke **109/109**, `test_units.py`
> + `test_planar_polyhedra.py` **33 passed**. Full verification of
> Dustin's pipeline commits at this HEAD (`e1d2411`) **GREEN**: golden
> pin `CADREV_GOLDEN=1` **2/2 passed** (320 s — his regenerated
> Shoulder_Pad ledger entry reproduces byte-for-byte), full pytest
> **275 passed / 2 skipped / 0 failed** (1350 s; = 273@6e56659 + his
> new `test_analytic_relief.py` tests + shoulder-pad updates).
> Per-part before/after capture (Dustin request: "comparison of every
> part in every test before and after the latest change") **DONE — one-off
> snapshot committed in `work/comparison_20261229/`** (README has method +
> reproduce steps): live runs in isolated worktrees (`cadrev_before`
> @`011ed61` vs `cadrev_after` @`e1d2411`, same 63 fixtures via
> `gen_golden.py --only`, inbox/ copied in, TMPs isolated). **Result:
> 62/63 parts byte-identical; only `inbox/Shoulder_Pad.stl` changed** (exit
> 4→4, vol 28,737.26→27,352.46 mm³, 30→68 faces, tier max dev
> 1.6720→0.5324 mm — 3.1× better, still XFAIL vs 0.4456 limit). Live
> captures match BOTH committed ledgers exactly (0 drift before, 0
> mismatch after). Full pytest before 272P/3S → after 274P/3S (worktree;
> main tree 275P/2S), **0 result flips** (+4 analytic_relief, shoulder_pad
> restructured 4→2, 8 pipeline IDs path-renamed). Full tier before
> 365P/4F/6XFAIL/3S → after 367P (same 4F/6XFAIL/3S; +2 = pytest stage
> only; 4 FAILs = known user-GT harness failures, same both sides).
> Logs for all test packages: pytest -v + junit ×2, tier logs + 77
> per-test logs ×2 + per-module junit ×2, golden captures ×2. Generated
> `steps/*.step` outputs deliberately excluded (reproducible; geometry
> pinned by hashes).
> **Cont. 4 (same day): Dustin pushed `6729f61` mid-capture** — general
> toroidal fillet detector + drafted lengthwise runouts in
> `analytic_relief.py`/`sculpted_plate.py` → **Shoulder_Pad now PASSES
> (exit 0)**, 68 pure-analytic faces, dev 0.3880 mm vs 0.4456 limit,
> ledger regenerated (v4 STATE entry below). Rebased both my commits on
> top of it (STATE.md conflict again — same pattern: my entry on top,
> his below): new hashes **`9919a6b`** (GUI Layers 1+2) + **`da41d69`**
> (comparison snapshot); the `e1d2411`/`1a14210` hashes in the snapshot
> docs are the pre-rebase originals (pipeline content == `2d7dd49`).
> Fast checks GREEN at the new HEAD: gui_smoke **109/109**,
> `test_units`+`test_planar_polyhedra`+`test_analytic_relief`+
> `test_shoulder_pad` **41 passed**. Golden pin at the new HEAD
> **GREEN 2/2** (436 s — his regenerated exit-0 Shoulder_Pad ledger
> reproduces on the v4 pipeline); full pytest **GREEN 277 passed /
> 2 skipped / 0 failed** (1270 s; = 275@`e1d2411` + v4's new toroidal
> band tests). Extended before/after capture (after=`6729f61`, same
> 63-fixture method) **DONE** → `work/comparison_20261229/logs_v4/` +
> `per_part_comparison_v4.md`: 62/63 identical, Shoulder_Pad **exit
> 4→0** (vol 27,347.860614 mm³, dev 0.3880 mm, tier XFAIL→XPASS —
> registry promotion is Dustin's call), +2 toroidal tests PASS / 0
> flips, live capture == his committed v4 ledger 63/63.
>
> Successor session (2026-12-29, night, cont. 2): **exit-4 fidelity
> diagnostics Layers 1+2 landed** (Dustin: "make exit code 4 in the gui
> more useful") per `work/PLAN_exit4_useful.md` — GUI-only, no pipeline
> changes (no pin/tier re-verification, by design). New
> `fidelity_summary()` parses fidelity.py's stdout into a one-line
> digest (volume error, deviation vs. limit, topology, body-count
> mismatch, unmatched/extra solids, unfilled-volume deficit,
> --skip intentional-deviation context) → exit-4 Note `Exit 4:
> fidelity gate failed — <summary>` (mid-clipped ≤140 chars via
> `_clip_middle`); result records gain `fidelity_summary` +
> `fidelity_lines` (raw lines, " | "-joined, cap 2000; recorded for
> every run, displayed only for exit 4). **Batch reports consolidated
> to csv-only** (Dustin's call; grep-verified nothing reads them):
> .md/.json writers dropped, csv gains the two fidelity columns,
> `extrasaction="ignore"` for robustness. Regexes verified against
> fidelity.py:295-379 + main.py:476-494/604-632/686-687/1016-1018
> (inf/nan-tolerant fields); one plan correction: the "keeps exit 0"
> skip marker only prints on exit-0 runs — the reliable marker is
> "deviation at omitted … is intentional" (main.py:477, 605).
> VERIFIED: `work/gui_smoke.py` **109/109** (was 77; +32 incl. the
> real `_run_worker` end-to-end via fake Popen + recorded
> `_update_row`), `test_units.py` + `test_planar_polyhedra.py` **33
> passed**. **Layer 3 deferred** pending Dustin's sign-off (RESULT-line
> `reason=` tokens touch his files + run_local_tests.py RESULT_RE).
>
> Successor session (2026-12-29, night, cont.): Dustin's **`6e56659`**
> — `--skip-chamfers[=off|low|med|high]` (default off; bare = low;
> unknown `=level` exits 3; parsed by `extract_skip_chamfers` before
> `parse_args` so its signature is unchanged) + new `chamfers.py`
> post-processor (`main._apply_skip_chamfers`, runs after the faithful
> pipeline and after `--skip-fillets` when both given). Low removes
> convex planar edge chamfer strips (support normals 60–135°, strip
> area ≤ 0.6× the smaller support), corner chamfer facets bounded only
> by such strips, and convex conical rim chamfers, via
> `BRepAlgoAPI_Defeaturing`; keeps countersinks/hole-mouth cones,
> concave chamfers, cones, tapers, wedges, polygon sides, fillets.
> Med/High are stubs that log "not yet implemented" and run Low.
> Validity gate: valid + manifold + same solid count + same Euler/closed
> state + deviation ≤ max(5 mm, 0.25 diag), else previous output kept.
> VERIFIED green: golden pin **2/2** (default off output-neutral →
> ledger valid, no regen; 5:16), `tests/test_skip_chamfers.py` +
> `tests/test_skip_fillets.py` **48 passed** (25 chamfer + 23 fillet).
> **GUI chamfer wiring landed** (completes the fine-grained
> fillet/chamfer request): the "Ignore chamfers" control was RESERVED
> because the pipeline had no chamfer stripping — it now emits
> `--skip-chamfers low|med|high` via `CHAMFER_LEVEL_FLAGS` (same word
> set as fillets, round-tripped through `main.extract_skip_chamfers`
> in smoke); help/tooltip/frame text updated (6 spots said RESERVED).
> `work/gui_smoke.py` chamfer checks flipped to expect emission
> (+round-trip + no-double-append) → **77/77**; full pytest at
> `6e56659`: see §1.
>
> Successor session (2026-12-29, night): Dustin's **`c49801c`** — the
> real `--skip-fillets=high` (was stub→med): med + suppression of
> deeply integrated blends (`tubular_joint.py` `recover_component
> (skip_fillets=True)` omits gusset fillets/washouts/corner spheres +
> gusset edge rounds — Tent_Frame 234→45 faces, 0 TORUS, exit 0;
> `revolved.py` `sharpen_profile_fillets(aggressive=True)` sharpens
> parallel-edge 90° shoulder rounds + line-to-arc blends; same in
> `assemble.py`), with a high→med→low→faithful fallback chain.
> VERIFIED green: golden pin **2/2** (off/low/med output-neutral →
> ledger valid, no regen), `tests/test_skip_fillets.py` **23 passed**
> (old `..._and_high_maps_to_med` test split into 4 new High tests +
> fallback test; net +4), full pytest **248 passed / 2 skipped / 0
> failed** (= 244@94bbf22 + 4; 24:24). GUI text updated to the real
> High semantics (5 spots said "not yet implemented"). Also landed
> **GUI folder memory** (Dustin request): working dir (`cwd`) +
> destination folder (`dest`) persist in gui_settings.json and restore
> at startup; the file/folder dialogs reopen in the folder they were
> last pointed at (`last_folder`, updated on every successful pick —
> Add Files uses the first selected file's folder). `work/gui_smoke.py`
> extended with 27 checks (dialog initialdir precedence, restore path
> with a patched SETTINGS_PATH, no-write guard on Dustin's real
> settings) → **69/69**; `test_units.py` + `test_planar_polyhedra.py`
> 33 passed.
>
> Successor session (2026-12-29, evening): fetched Dustin's two new
> pushes — **`84f4b81`** (Chair Tray, Tent Frame, Part_Holder promoted
> stabilizing→passing in `local_test_tiers.json`; `gen_golden.py
> --only PATH...`) and **`94bbf22`** (Shoulder_Pad analytic corners:
> torus-supported outer corners + exported-analytic-solid selection by
> surface deviation; `fidelity.check` gains optional `metrics` param —
> backward compatible; Dustin regenerated ONLY the Shoulder_Pad ledger
> entry with his new `--only` flag). VERIFIED green at `94bbf22`:
> **golden pin 2/2** — all 63 fixtures match exit + geometry hash, so
> his ledger regen is valid; targeted `tests/test_shoulder_pad.py`
> 4/4; **full overnight tier 337 PASS / 4 FAIL / 6 XFAIL / 2 SKIP**
> (1031 s, exit 1) — the 4 FAILs are EXACTLY the known user-GT
> harness failures (green state); reconciliation vs the old baseline:
> 2 XPASS→PASS (the two promoted parts now expected-PASS), pytest 244
> PASS/2 SKIP = 240 + 4 new shoulder_pad tests, Shoulder_Pad now in the
> tier as XFAIL (dev **1.6720 mm**, improved from 2.4464; still exit 4,
> volume +5.58% — underside bevel/grip groove unmodeled, per Dustin's
> STATE). Promotions verified live: Part_Holder PASS (−0.2392%, 0.9556
> mm, 239 s), Tent_Frame PASS (−0.1528%), Chair Tray PASS (−0.4429%).
> Registry now 17 passing / 5 stabilizing (22 real parts). Also landed
> my **GUI fine-grained fillet/chamfer levels** (Dustin request):
> `_build_command` now emits explicit `--skip-fillets low|med|high`
> (was: bare flag = low regardless of drop-down — Medium/High silently
> did nothing); `FILLET_LEVEL_FLAGS` mapping; stale "stubs" text
> corrected everywhere (help dialog, tooltip, comments); chamfer stays
> RESERVED (pipeline has no chamfer stripping; `assemble.py` is
> never-edit); `work/gui_smoke.py` extended → **42/42**; e2e sanity:
> `--skip-fillets med` exit 0 with med message. Tier tracking stays
> opt-in (`--log-run`); no tracker run by design (pin proves 62/63
> outputs identical; the 1 changed fixture is recorded in Dustin's
> STATE + regenerated ledger).
>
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

- Full pytest at `6e56659`: **273 passed / 2 skipped / 0 failed**
  (21:05) = 248@c49801c + 25 new `tests/test_skip_chamfers.py` IDs
  (targeted chamfer+fillet run 48 passed beforehand). Prior full run
  at `c49801c`: **248 passed / 2 skipped / 0 failed**
  (24:24) = 244@94bbf22 + 4 (Dustin's `c49801c` split the old
  `test_skip_fillets_api_levels_and_high_maps_to_med` into 4 new High
  tests + a fallback test; net +4, file now 23 IDs). Prior full run at
  `94bbf22` (tier pytest stage): 244 passed / 2 skipped / 0 failed
  across 19 files (= 240 at `06e910f` + 4 new
  `tests/test_shoulder_pad.py`; skips = golden-pin-without-env +
  environment-dependent). Collection-count quirk explained: 229
  collected at `fe831e8` (225 clean-tree + 4 G2 inbox-stock params) →
  242 at `06e910f` → 246 at `94bbf22`.
  Harness `test_fixtures.py`: exit 1 with **exactly 4 known user-GT
  FAILs** (Chair_Tray rel 5.8e-3, Filament_Feeder not-watertight,
  Part_Holder not-watertight/euler −23, Tent_Frame input rel 1.4e-3),
  rest OK. That 4-FAIL state IS green; the FAILs are input-mesh
  properties. **GT ruling (Dustin):** the original .step volumes are GT
  (Chair_Tray GT = 763,200 mm³; the .stl inputs are approximations —
  Chair_Tray .stl is 10× scale).
- **Full overnight tier** (`run_local_tests.py --tier full`, 8
  workers): last full run at `94bbf22`: **337 PASS / 4 FAIL / 6 XFAIL
  / 2 SKIP** (exit 1, 1031 s) — green. Reconciliation vs the `920b9f1`
  baseline (305/4/6/2XPASS/2): the 2 XPASS became PASS because
  `84f4b81` promoted Tent_Frame + Chair Tray to passing (now
  expected-PASS, not xfail-expected); pytest +4 (shoulder_pad);
  Shoulder_Pad appears as XFAIL (exit 4, dev 1.6720 mm — Dustin's
  `94bbf22` improved it from 2.4464 but the part is still untuned:
  volume +5.58%, underside bevel/grip groove unmodeled). Remaining 6
  XFAIL: Filament_Feeder, Stock ×4, Shoulder_Pad. The 4 FAILs are
  exactly the known user-GT harness failures. Registry: **17 passing /
  5 stabilizing** (22 real parts); Part_Holder promotion DONE
  (`84f4b81`). Medium tier may now exceed its old 5–15 min target
  (Part_Holder ~395 s; Dustin noted this in his STATE). Not re-run at
  `c49801c` — but the tier runs main.py at default flags and the pin
  (2/2, all 63 fixtures, exit + geometry hash) proves the default
  path is unchanged there, so the tier state above still holds;
  pytest + pin were re-verified at `c49801c` directly.
- Tier tracking is **opt-in** (`--log-run`); overnight runs without it
  leave `work/runs.csv` untouched (by design — see G9).
- **`94b57f2` output-value diff (verified):** ZERO changes — `--skip-fillets`
  defaults off; all 62 STEP outputs identical, zero exit-code changes.
- runs.csv: 945 data rows + header, 0 dups, 17 distinct runs (latest
  run `20261229@a4627c9`, 63 rows incl. Shoulder_Pad exit 4 +3.04%;
  GT/rel columns empty for it — `volume_dustin: null`). No run stamped
  `94bbf22` — tier tracking is opt-in and the golden pin proves the
  only output change since `a4627c9` is Shoulder_Pad (already recorded
  in Dustin's STATE + regenerated ledger). Tracker semantics: max_dev =
  max over ALL fidelity blocks (≠ Dustin's harness, which is
  final-block only — G1).
- **Golden default-output pin (Dustin request 2026-12-28):**
  `work/golden_outputs.json` (tree `a4627c9`, 63 fixtures; Dustin
  regenerated ONLY the Shoulder_Pad entry at `94bbf22` via his new
  `gen_golden.py --only PATH...`) +
  `work/gen_golden.py`
  (regenerate) + `tests/test_golden_outputs.py`
  (opt-in verify: `CADREV_GOLDEN=1 pytest tests/test_golden_outputs.py`,
  ~9 min under load; 2 aggregate tests loop all 63 fixtures).
  **Re-verified green at `94bbf22` (2/2)** — Dustin's ledger regen is
  valid; earlier re-verified at `06e910f` (63/63, `f282cbd`
  output-neutral) and at `a4627c9`. Pins that main.py flag-OFF output
  is unchanged vs the older
  versions, so the default path can't silently diverge. **Pass criterion
  = geometry fingerprint hash** (volume/area/faces/types/solids/
  manifold), NOT raw STEP bytes — see gotcha G8 (OCCT serialisation
  noise). Default pytest suite is untouched (test skips without the env
  var). No cad-logic files modified.
- Fresh-clone self-containment verified at `675edf6`: 193 passed /
  8 skipped (skips = inbox-dependent tests, by design).
- GUI on-screen smoke **109/109** (`DISPLAY=:0`; script is the committed
  `work/gui_smoke.py` — rerun if the GUI changes; it was formerly
  `/tmp` scratch). Also committed: `work/compare_step_values.py`
  (run-over-run STEP output diff; run from repo root).
  Help lives ONLY in the menubar (`a5e0fb4`). "Fillet / Chamfer
  Simplification" frame (`53a47cb`): Ignore fillets checkbox +
  Off/Low/Med/High and a parallel chamfer control; both persisted in
  gui_settings.json. **Fine-grained level emission (2026-12-29):**
  `_build_command` emits explicit `--skip-fillets low|med|high` via
  `FILLET_LEVEL_FLAGS` (before it emitted a bare flag = low for every
  level, so Medium/High silently did nothing); smoke cross-validates
  every emitted word against `main._SKIP_FILLET_WORDS`; High text now
  matches Dustin's `c49801c` (deeply integrated blend suppression +
  med fallback). **Chamfer wiring (2026-12-29, Dustin's `6e56659`):**
  the chamfer control was RESERVED while the pipeline had no chamfer
  stripping; it now emits `--skip-chamfers low|med|high` via
  `CHAMFER_LEVEL_FLAGS` (same word set; its med/high currently run as
  low until Dustin implements them), skipped when the template already
  carries the flag; smoke round-trips every word through
  `main.extract_skip_chamfers` + checks no-double-append + chamfer-Off
  emits nothing. **Folder memory (2026-12-29, Dustin request):**
  `cwd`/`dest`/`last_folder` persist in gui_settings.json (saved on
  close, restored at startup via `_saved_dir`); Add Files / Browse…
  dialogs reopen in the last folder (`_dialog_initialdir` precedence:
  last_folder → dest → cwd → None). 27 new smoke checks incl. a
  patched-SETTINGS_PATH restore phase + a no-write guard on Dustin's
  real settings file. **Exit-4 diagnostics + csv-only reports
  (2026-12-29, this session):** +32 smoke checks — parser one-liners vs
  synthetic fidelity stdout (worst-of, mismatch, unmatched/extra,
  unfilled deficit, skip context, garbage/empty/all-PASS → None,
  inf/nan fields), `fidelity_lines` join+cap, `_clip_middle`, the real
  `_run_worker` end-to-end via fake Popen + recorded `_update_row`
  (parsed note ≤140 chars; unparseable exit 4 → generic note + empty
  csv cells), csv-only report with `fidelity_summary`/`fidelity_lines`
  columns + Options-off.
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
  exit+geometry match vs the `232f9b4` ledger) → `f282cbd`
  `--skip-fillets` levels off|low|med|high (output-neutral at default
  off; pin 63/63) → `84f4b81` tier promotions (Chair Tray, Tent Frame,
  Part_Holder → passing; `gen_golden.py --only`) → `94bbf22`
  Shoulder_Pad analytic corners + counterbored holes (**dev
  2.4464→1.6720 mm**, still exit 4; `fidelity.check` optional
  `metrics` param; ledger regen for Shoulder_Pad only — pin 63/63
  verifies it) → `c49801c` real `--skip-fillets=high` (deeply
  integrated blend suppression + high→med fallback; off/low/med
  output-neutral — pin 63/63; pytest 248/2/0) → `6e56659`
  `--skip-chamfers` (new `chamfers.py` post-processor; low removes
  convex edge strips + conical rim chamfers, med/high stub→low;
  default off output-neutral — pin 2/2; 48 chamfer+fillet tests).
  Plus my `cf532d9` GUI night-feedback + `a5e0fb4` Help-button
  removal + `bd37818` fine-grained fillet-level emission + folder
  memory (`6cb366b`) + chamfer wiring (`c1acf7a`) + exit-4 diagnostics
  Layers 1+2 + csv-only reports (this session).

## 3. Open items awaiting Dustin (do NOT act unilaterally)

- Shoulder_Pad (new fixture 2026-12-29, `bdb0836`/`a4627c9`): **GT
  skipped** per Dustin 2026-12-29 (no original STEP) — `volume_dustin:
  null`; harness `user_stl_section` patched to skip the volume check on
  null GT (tracker + tier-runner were already None-safe); mesh vol kept
  as `volume_mesh`. Fix ownership RESOLVED — Dustin's `94bbf22` added
  analytic corners + counterbored holes (dev 2.4464→1.6720 mm, still
  exit 4), `6729f61` (toroidal fillet detector) flipped it to **exit 0**
  (dev 0.3880 mm), and `bc66785` (v5 groove edge fillets) improved it
  again (dev 0.3172 mm, vol +0.05%). **Promoted to `passing`** in
  `local_test_tiers.json` per Dustin's request 2026-12-29 (verified at
  both v4 and v5: targeted tier run PASS, was XPASS). No GT-volume
  check exists for it (`volume_dustin: null`).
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
- **NEW 2026-12-31 (night III, docs session):** two consolidation docs on
  this branch (pushed 2026-12-31 per Dustin's go-ahead):
  `work/GROK_BRIEF_spring_winder_parametric_20261231.md` — the complete
  issue inventory + mission brief for the Grok assignment "fully parametric
  non-triangulated Spring Winder model" (the current exit-0 on
  `fix/spring-winder-exit0` @ `fa9475b` is a decimation/mesh fallback, NOT
  parametric; parametric is still rc=4 on every branch).
  `work/OPEN_QUESTIONS_AND_DECISIONS_20261231.md` — the single consolidated
  sweep of EVERY still-relevant question/decision for Dustin from every
  work branch and document (Q1–Q29 with doc + line refs, incl. the golden
  ledger (A)/(B)/(C) decision, push go-aheads, and the branch integration
  plan). Read that doc first for the morning rulings.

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
- **G7. Fresh clone for self-containment checks:** recreate on demand
  (`git clone` origin/main into /tmp/opencode — EPHEMERAL — or
  /home/dustin/cadrev-scratch/; run pytest there). The old
  `/tmp/opencode/fresh_clone` was removed in the 2026-12-31 reboot rescue
  (HEAD `675edf6` was an ancestor of origin/main — zero unique content).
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
- **G9. Tier tracking is opt-in** (`run_local_tests.py --log-run`);
  overnight runs without it leave `work/runs.csv` untouched (by design
  — a tracker run duplicates 62/63 rows when the pin proves neutrality).
  `append_tracking` stamps `git rev-parse --short HEAD` at COMPLETION,
  so do not commit while a tier is running or the run is mislabelled.
  GUI fine-grained levels note: `_build_command` skips the flag when the
  user template already contains `--skip-fillets` (any form, incl.
  `--skip-fillets=med`).
- **G10. Export format follows the OUTPUT file's extension.**
  `cq.exporters.export(shape, path)` (reconstruct.py:646,
  assemble.py:7943) writes STEP/STL/3MF according to `path`'s
  extension — and main.py re-imports its own output as STEP
  (main.py:855). A batch/comparison driver that names outputs after
  the input (`out_x.stl`) therefore receives STL bytes where STEP is
  expected → exit 1 + "STEP File could not be loaded" on re-import
  (hit 2026-12-29 in the first all-inputs pass: 38/92 spurious
  failures, all mesh inputs; STEP inputs were fine). Always force
  `.step` output names (strip the input extension — fixed in
  `run_full_inputs.py`). `gen_golden.py` was always correct
  (`golden_<name>.step`). Related: `shutil.copyfile(fallback.step,
  out_path)` copies STEP bytes regardless of the out name, which is
  why the 3 fallback-routed STLs "passed" despite the bug.
- **G11. The feature branch `feature/planar-decimation`'s upstream is
  `origin/main`.** `git worktree add -b feature/planar-decimation
  origin/main` auto-set the branch's upstream, so a bare `git push`
  (or `git push origin HEAD`) would target **main**. Always push
  explicitly: `git push -u origin feature/planar-decimation` (which
  also re-points the upstream at the feature branch). Added 2026-12-30
  for the planar-decimation feature (follow-up 7).
- **G12. Flat-face triangle count is boundary-driven, not
  over-tessellation.** A boundary-preserving decimator (retessellating
  a planar patch using only its boundary vertices) can only remove
  INTERIOR vertices; a patch whose triangulation already uses only
  boundary vertices — minimum count `nb + 2·(loops−1) − 2` — is
  untouchable. All Funnel_Cake files and the vast majority of
  CAD-derived fixtures are in this already-minimal state (corpus audit
  2026-12-30: only 3 of 66 fixtures have any interior redundancy). Such
  files are no-op/invariant test cases, not reduction tests;
  positive-reduction tests need synthetic over-tessellated meshes.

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

## 8. ACTIVE MISSION — angle_tests fillet mission (Dustin, 2027-01-01; read FIRST next session)

### 8.1 Mission (Dustin's directive, verbatim constraints)

1. **Fix the filleted edges at the top and bottom corners** of
   `EZ-Up Canopy Leg Support.stl` (on disk: `Ez-Up Canopy Leg Support.stl`)
   and `Canopy Awning Overhang.stl` → produce **CORRECT** output —
   Dustin: "not just exit 0, but correct". Gate PASS alone does NOT count
   (see §8.3: Ez-Up passes the gate with flattened corners).
2. Then the **other `fixtures/stl/angle_tests` files** (the 9 committed
   fixtures — incl. the open Level 3 routing case — see §8.2 note).
3. Then **`inbox/`** (46 parts; starting triage numbers below).
4. Every correction must be **GENERALIZED** (advance the project for as
   many input parts as possible) and **PARAMETRIC (B-Rep) ONLY** — no
   mesh fixes, ever.
5. **Study / test / document every reconstruction failure** with a good
   solution idea — a running failure catalog is a mission deliverable
   (suggest `work/ANGLE_TESTS_FILLET_MISSION_20270101.md` on the branch).
6. Dustin: "feel free to move the files to your test branch first if you
   want" — **done**: the 8 mission STLs are already in the worktree
   (untracked; md5-verified identical to the `inbox/` copies). Commit
   them as fixtures on the branch when convenient.

**Where:** `/home/dustin/cadrev-angle_tests` (branch `angle_tests` @
`480dca5`, pushed). The worktree has **NO `.venv`** — run
`/home/dustin/cadrev/.venv/bin/python main.py ...` from the worktree dir
(verified working). `/home/dustin/cadrev` stays on `main` (§1 standing
rule). `main.py`, `section_slabs.py` etc. are NEVER-EDIT-unasked (§1
rule 1) — if a fix needs them, ask Dustin first; prefer fixes inside the
`tilted_features.py` / `planar_polyhedra.py` / `reconstruct.py` chains.

### 8.2 Verified starting state (branch triage, 2027-01-01, `480dca5`, 8 parts run in parallel; all outputs WATERTIGHT/MANIFOLD)

| Part | rc | dev max | limit | in vol mm³ | out vol mm³ | route / key facts |
|---|---|---|---|---|---|---|
| Canopy Awning Overhang | 4 | 7.0375 | 0.5145 | 40206.4473 | 39725.9158 (−1.195%) | subtractive assemble; 4 hole cylinders (R=21.0 span 357.6° NOT full, R=16.8 full, R=10.0 ×2 span 64.3°, R=3.25 ×2 full); 577 planes; topology match (Euler −2, genus 2) |
| Ez-Up Canopy Leg Support | **0** | 0.7732 | 1.3224 | 95034.8832 | 95284.7783 (+0.263%) | additive FAILS (98.28% unfilled → 14 arc prisms) → **fillet fallback passes gate but flattens BOTH corner fillet loops** (§8.3) |
| Filament Bearing Roller | 4 | 6.0844 | 0.8653 | 99804.5649 | 100013.1655 (+0.209%) | subtractive; 9 hole cylinders; tori=2 |
| M&P 15-22 Bolt Block | 4 | 1.2101 | 0.4706 | 58226.0364 | 58068.0800 (−0.271%) | subtractive; 1 hole cylinder |
| Prusa Core One Foot | 4 | 3.6482 | 0.5140 | 48309.7654 | 48708.8159 (+0.826%) | subtractive; 6 hole cylinders; tori=1 cones=1 |
| Prusa Core One Spool Holder | 4 | 4.0100 | 0.5290 | 87951.6527 | 87502.0833 (−0.511%) | subtractive; 5 hole cylinders; tori=1 cones=2 |
| Roof Pipe Holder | 4 | 96.2616 | 1.5011 | 1986855.7755 | 1202541.2740 (−39.5%) | additive → 6 solids; topology MISMATCH (Euler −4→2, genus 3→0); **"unfilled volume" warning; main triage said dev 6.1839 — same out vol; DISCREPANCY, re-verify** |
| Trailer Light Bracket - Bent 15 Degree | 4 | 3.7212 | 0.8399 | 30442.4184 | 30861.3216 (+1.376%) | subtractive; 1 hole cylinder; 26660 plane patches; genus 15 |

- **vs main-branch inbox triage (`07a48e4`,
  `cadrev-scratch/inbox_triage_07a48e4_20270101.txt`): identical rc/dev/vol
  for 7/8** — the branch's planar-fallback fix moves none of these 8.
  Only Roof Pipe Holder differs (dev 6.1839 main vs 96.2616 branch; same
  output volume — fidelity-pairing or input-prep difference; re-verify
  before trusting either number).
- **Other angle fixtures (committed, 9):** 8 rc=0 @ dev 0.0000;
  `Funny Pyramid Mirrored - Level 3 Fillets Chamfers` rc=4 — the open
  routing class "boxes in 0 solid(s)" (`reconstruct.py:627`), shared with
  the 4 inbox rc=2 parts; fix direction = oblique planar-patch
  reconstruction (see `work/ANGLE_TESTS_ROOT_CAUSE_20270101.md` on the
  branch).
- **Inbox starting point:** 8 rc=0 / 4 rc=2 / 34 rc=4 across 46 parts
  (same triage file). 46 files on disk match the triage exactly — no new
  arrivals as of this handoff.

### 8.3 Ez-Up anatomy — the "exit 0 but WRONG" case (first target)

Verified failure chain from the branch log
(`cadrev-scratch/mission_probe_angle_tests_20270101/Ez-Up Canopy Leg
Support.log`):

1. Input: 16680 faces; patches cylinders=14 planes=377 spheres=0 tori=0
   cones=0. Route: `reconstruct (no hole features -> additive
   reconstruct)`. Input characterization: watertight, Euler 2, bbox
   **34.5 × 34.0 × 260.0 mm** — the Z extent matches the z=0/z=260
   fillet loops exactly (fillets sit on the part's top/bottom end
   faces); 16301/25020 adjacent-face pairs have 0-2° dihedral
   (extremely over-tessellated curves — the shallow-ridge machinery's
   home turf).
2. **Pass 1 fails the gate correctly:** 14 sector/arc prisms, unfilled
   volume 93400.5673 mm³ = **98.28% of input** (output 1634.3 vs input
   95034.9 mm³); `WARNING: unfilled volume ... possible missing
   flat-block/concave-fill region`; fidelity body-count mismatch 1→14;
   dev 33.15 >> 1.32 → FAIL.
3. **Pass 2 rescues the gate but flattens the corners:** `main: additive
   result failed fidelity; trying subtractive assembly for filleted
   features` (`main.py:1073`) → section slabs (axis=1, slabs=9) → 1
   solid, vol 95284.7783. But the fillet fitter reports:
   - `face-fillets: z=260.00 area=679 loop0 len=181.6 at (0.3, -0.8,
     260.0) fallback (round coverage 0.0% < 90%; round 0.0%)` ← **TOP
     corner**
   - `face-fillets: z=0.00 area=678 loop0 len=179.9 at (0.4, -0.8, 0.0)
     fallback (round coverage 0.0% < 90%; round 0.0%)` ← **BOTTOM corner**
4. Gate then PASSES at dev 0.7732 < limit 1.3224 → **rc=0 with the top
   and bottom corner fillets flattened.** Two vertical outer corners ARE
   recovered (`rounded outer corner recovered (axis 2, corner 10/11):
   ruled`) — so corner machinery exists; the z=0/z=260 loops specifically
   get 0% round coverage.

**Why the gate misses it:** the flattened corners cost only 0.77 mm,
inside the 1.32 mm limit (limit = max(0.02, 0.005·diag)). Mission "correct"
= the z=0/z=260 fillet loops recovered as true round fillets (coverage
≥ `min_round`, see §8.5 config) — NOT merely gate PASS.

**First diagnostic question:** what does the round-coverage fitter SEE on
those two loops? Candidates: the fillet band is tessellated shallow
(shallow-ridge gate interference), the loop plane/normal is misassigned,
the cap-face search fails (log variant "cap face not found",
`tilted_features.py:1706`), or the loop is found but its boundary samples
don't fit a circle (spread/coverage math at :1418-1421).

### 8.4 Canopy Awning Overhang anatomy (second target)

- 4170 tris, heavily tessellated curves: median dihedral 2.767°, 761
  hinges ∥ +Z, 208 ∥ +X — classic over-tessellated rounds/fillets.
- Patch census: cylinders R=21.0 (span 357.6°, NOT full — open/merged
  band), R=16.8 (full), R=10.0 ×2 (span 64.3° — partial arcs, suspicious
  split), R=3.25 ×2 (full); 577 planes; 4 hole cylinders → subtractive
  assemble.
- Output: vol error only 1.195% (passes the 2% volume check) but dev
  7.0375 >> 0.5145 → rc=4; topology matches (Euler −2, genus 2).
- Failure mode: tessellated curved surfaces (fillets/rounds) coarsely
  approximated — the partial R=10 arcs and the non-full R=21 cylinder are
  the visible suspects.

### 8.5 Code map (mission extension points — branch `angle_tests`)

| Location | What |
|---|---|
| `tilted_features.py:1273-1278` | fillet acceptance config: `conservative {min_round: 0.90, spread_abs/rel: 0.15}`, `aggressive {min_round: 0.75, spread: 0.25}` |
| `tilted_features.py:1418-1421` | round-coverage gate → `"round coverage %.1f%% < %.0f%%"` |
| `tilted_features.py:1700` | `face-fillets: ... fallback` log (Ez-Up's failure point) |
| `tilted_features.py:1706 / 1710 / 1721 / 1818` | outcome variants: cap face not found / loop not found on result / PASS already complete / PASS but sharp edges not closable analytically |
| `main.py:1073` | `"trying subtractive assembly for filleted features"` — the fallback that rescued Ez-Up (NEVER-EDIT-unasked) |
| `main.py:959` | conical-feature variant of the same fallback |
| `planar_polyhedra.py:17 / :20 / :252` | `MAX_SHALLOW_COMPONENT = 8`; `_shallow_band_too_large`; `recover()` — the branch's shallow-ridge fix; likely extension point for fillet-band recognition |
| `reconstruct.py:486 / :627` | `choose_route`; `"boxes in N solid(s)"` — the Level 3 / inbox rc=2 routing failure |
| `fidelity.py:423` | `check()`; limit = max(0.02, 0.005·diag); SAMPLES=2000 |
| `work/ANGLE_TESTS_ROOT_CAUSE_20270101.md` (branch) | prior root-cause + band-size-rule fix; Level 3 still open |

### 8.6 First steps (next-session checklist)

1. §0 ritual; confirm main @ `ac2a7c6` clean (except untracked
   `fixtures/stl/angle_tests/` copies — removable, never commit from
   main) and worktree @ `480dca5` + the 8 untracked STLs.
2. Re-run the two canopy parts to confirm §8.2 numbers (branch may have
   moved; trust re-runs, not this table).
3. **Ez-Up:** diagnose why round coverage = 0% on the z=0/z=260 loops
   (§8.3 diagnostic question). Fix generalized + parametric. Verify:
   (a) loops recovered — coverage ≥ min_round, no `fallback` log line;
   (b) gate still PASS; (c) **geometry inspection proves round corners**
   (input-vs-output comparison via trimesh on the input + re-tessellated
   STEP — the gate alone is NOT sufficient, Ez-Up proves it);
   (d) regressions: `tests/test_planar_polyhedra.py` + full suite before
   any merge.
4. **Canopy Awning:** same loop; attack the partial-arc / non-full-cylinder
   patch merges first.
5. Then the other 6 angle STLs + Level 3 routing; then inbox (triage file
   = starting numbers). Document EVERY failure + solution idea as you go
   (mission deliverable).
6. Commit the 8 STLs as fixtures on the branch at some point (they're
   mission inputs; md5-verified vs inbox).
7. Evidence: branch triage logs/rc/characterization JSON already
   promoted to `cadrev-scratch/mission_probe_angle_tests_20270101/`
   (18 files). Any NEW probe outputs: promote keepers out of
   `/tmp/opencode/` before session end.

### 8.7 Verification loop (mission)

- Per part: `cd /home/dustin/cadrev-angle_tests &&
  /home/dustin/cadrev/.venv/bin/python main.py "fixtures/stl/angle_tests/<name>.stl"
  out/<name>.step` → check rc + `fidelity:` lines + `face-fillets:` lines.
- Correctness beyond the gate is MANDATORY (geometry inspection — see
  §8.6 step 3c). The mission's definition of done per part: fillets
  geometrically present AND gate PASS AND regression suite green.
- Full suite on the branch before any merge; log naming
  `cadrev-scratch/pytest_logs/angle_tests_<sha>_full.log`. Suite counts
  are environment-dependent (main checkout 2 skips; worktrees 10);
  ~30-35 min; 32 cores — parallel per-part runs are safe.

### 8.8 Mission gotchas

- **Ez-Up rc=0 ≠ correct.** Never treat gate PASS as mission done.
- Roof Pipe Holder dev discrepancy (main 6.18 vs branch 96.26, same out
  vol) — re-verify before trusting either.
- Level 3 "boxes in 0 solid(s)" is ONE open routing class shared with the
  4 inbox rc=2 parts (non-axis-aligned plane patches) — one fix
  direction, don't treat as 5 separate bugs.
- Shallow-band evidence (from the prior fix): genuine parts' largest
  shallow band ≤ 3; tessellated curves ≥ 20; `MAX_SHALLOW_COMPONENT = 8`.
- `fixtures/3mf/tetris_T__fine.3mf` deleted on purpose — never re-add.
- The 4 inbox rc=2 parts + Level 3 are DECLINED (rc=2) routing failures,
  not fidelity failures — the mission's "fix" for them is the routing
  class fix, and they may legitimately stay declined until then.
