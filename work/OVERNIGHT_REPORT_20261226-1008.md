# OVERNIGHT REPORT — TS=20261226-1008

Overnight batch-run mission complete. Both queues finished; every file's outcome is
logged. No repo source/test/fixture/manifest file was modified; nothing was
git-added/committed/pushed. The only new tracked-tree file is this report (left
uncommitted for Dustin's morning review, per the brief's override of the
commit-at-handoff rule).

## Counts

| queue | ran | failed (crash) | skipped | notes |
|---|---|---|---|---|
| A — inbox/ (8 files: 4 Funnel_Cake STL + 4 MP5 STEP) | 8 | 0 | 0 | MP5 Simple/Very_Simple: honest "nothing to reconstruct" (0 hinge patches), no STEP by design; MP5 Stock_with_A3 v1/v2: outputs written, big ratio flags explained (RUN_LOG C4) |
| B — fixtures/stl/ (49 STL) | 49 | 0 | 0 | 1 file had 1 crashing stage (see Top errors); 12 fork workers, BLAS pinned to 1 thread each, largest-first |
| smoke (plumbing) | 1 | 0 | 0 | cube_20__coarse scratch copy: full chain, exact 8000 mm³, manifold |

- **Total:** 58 records in `out/20261226-1008/results.jsonl` (A=8, B=49, smoke=1);
  348 raw stage logs under `out/20261226-1008/raw/` — every log accounted for.
- **Stage exits:** 347/348 exit 0. The single non-zero: `5-10_arc_with_flats_extruded_fine_detail`
  assemble (ValueError, below). Zero timeouts, zero spawn failures.
- **Abort rule** (same tool 3 consecutive same-cause failures): never triggered.
- **Wall time:** Queue A ≈ 9.4 min (sequential, drivers started 11:28:48, ended
  11:38:09); Queue B ≈ 31.9 min wall on 12 workers (ended 12:00:39; 130 min
  stage-time sum → 4.1× aggregate parallel speedup). Slowest files:
  filleted_box_all__fine 1782 s, filleted_cyl__fine 1709 s, pill_R5_L20__fine
  1698 s (the three ~200K-triangle fine levels; classify stage alone ≈ 35% of each).
- **Out of scope, listed per brief:** `fixtures/stl/5-10_arc_with_flats_extruded.step`
  (not run). `feature_tree.py` library-only confirmed; `hybrid.py` HAS an argparse
  `__main__` contrary to the brief's "library-only" claim — treated as library-only,
  diagnostic-imported instead (RUN_LOG C6).

## Key results

- **Funnel_Cake reproduces the STATE §6 reference exactly** (Medium: source
  364,317.19 / hinge 10 cyl patches / additive recon 472,220.51 = 1.296× /
  assemble 367,921.94 = +0.99%, watertight). The tiered-stack fix (bd33495) is stable.
- **assemble option B generalizes across all four difficulty levels** (never run
  before tonight): +0.99% / +0.03% / +0.03% / +0.03% — all ≤ +1%, 1 watertight solid.
- **Recon-ratio families all explained** (RUN_LOG C5): cube/cyl/prism/rotated ≈ 1.0;
  plate_holes 0.0914 (hole cylinders only); filleted_box4 0.0330 (fillet sectors
  only); filleted_box_all 0.0086; twobody_cyl 0.364; pill 0.7500 EXACTLY (spherical
  caps lost — no sphere primitive); filleted_cyl 0.911 (torus rim lost).
- **MP5 v1/v2 identical assembled volume (554,068.80) is not a bug** — both sources'
  patch-bearing component is bbox-congruent; assemble emits the enclosing full block
  while the sources are partial stock (3.5×/4.0× ratio flags are source-comparison
  artifacts, RUN_LOG C4).
- **cone_fit works**: 1 cone in cone_R10_H25 (all levels) + 1 analytic cone in MP5
  v1 — but cones.json is orphaned (reconstruct/assemble consume hinge+planes only).

## Top errors (verbatim in out/20261226-1008/RUN_LOG.md §ERRORS)

1. `5-10_arc_with_flats_extruded_fine_detail` assemble: unhandled
   `ValueError: fillet tool: span 89.9813 deg != 90 (unsupported)` — assemble.py:283
   tolerance is 1e-3°, fine tessellation is 0.0187° off exact 90° (~19×). The run's
   only crash; the driver's flag text ("manifold check") anticipated differently —
   corrected in RUN_LOG C3.
2. Library diagnostic: hybrid residual simplification dead —
   `ModuleNotFoundError: No module named 'fast_simplification'` (hybrid_report.json,
   verbatim via diag_library.log). achieved_ratio pinned at 1.0 vs target 0.3.
3. Cosmetic: hinge.py:79 hardcodes "Euler V=8844" in every mesh summary print
   (8844 = MP5 v2 vertex count, not computed). NOT fixed — hard rule: no source edits.

## Top 5 ideas (full list with problem/proposed/benefit/risk/effort: out/20261226-1008/IDEAS.md)

1. **assemble.py fillet-span tolerance** (1e-3° → tessellation-aware ~0.5°): fixes
   the only crash; S effort.
2. **fast_simplification dependency** (or pure-numpy decimator fallback): revives
   hybrid's achieved_ratio target; S/M, Dustin's call.
3. **Ownership split, empirically settled:** assemble (subtractive) is tonight's most
   accurate tool (≤ +1% Funnel_Cake, exact on 6 fixture families); additive stays a
   coverage tool. Route holed shapes to assemble using feature_classify's boss/hole
   labels; M effort.
4. **classify-from-JSON fast path + intra-file stage DAG:** classify is the slowest
   stage (56.9 s mean, 35% of stage time) because it re-runs hinge+planes in-process;
   hinge/planes/cone_fit are independent given the source; M effort.
5. **Sphere/torus vocabulary:** pill 0.7500-exact, filleted_cyl 0.911, football
   rejected, filleted_box_all +5.05% — one whole ratio family missing from the
   primitive vocabulary (FILLETS.md §1 already names the surface types); L effort.

## Pointers

- Charts, volumes, verbatim errors, comments C1–C10: `out/20261226-1008/RUN_LOG.md`
- Machine-readable records: `out/20261226-1008/results.jsonl` (58 lines)
- Raw stage logs: `out/20261226-1008/raw/` (348 files)
- Brainstorm: `out/20261226-1008/IDEAS.md` (13 ideas; brief §5 seeds all verified)
- Library diagnostic: `out/20261226-1008/diag_library.log`, `out/20261226-1008/diag_hybrid/`
- Queue snapshots: `out/20261226-1008/queue{A,B}_files.txt`, `queue_snapshot.txt`
- Environment note: git HEAD moved bd33495 → cae0b47 mid-run (Dustin's STATE.md-only
  commit; no source changed during the run). This host's `nproc(1)` honors
  OMP_NUM_THREADS (BLAS pin makes it report 1 core; real affinity 32).

Mission complete — stopping here per the brief.
