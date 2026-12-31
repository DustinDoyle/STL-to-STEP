# OVERNIGHT RUN BRIEF — 2026-12-26 (Dustin's request)

You are a fresh instance of the cadrev coding agent. Your mission tonight is
BATCH RUNS + LOGGING + IDEAS ONLY. Dustin's exact words: run everything in
inbox that hasn't been run on the new files; run every STL in fixtures/stl
with outputs placed in a timestamped out/ subfolder; write a human-readable
chart log; brainstorm code improvements but DO NOT EDIT ANY EXISTING FILE.

## 0. Hard rules (from AGENTS.md + Dustin's standing decisions)

- Working dir: /home/dustin/cadrev. Run ALL python via `.venv/bin/python`.
- CONTEXT PROTECTION: never read or print raw .stl/.obj/.ply/.step/.brep
  files. Inspect meshes only through short scripts (trimesh / cadquery /
  open3d) that report topology, bboxes, volumes, face counts.
- Scratch scripts go in /tmp/opencode/ DURING the session ONLY — it is
  EPHEMERAL (wiped on reboot). Promote anything worth keeping before the
  session ends: permanent scratch → /home/dustin/cadrev-scratch/; docs/tools
  → work/ (committed); evidence to preserve → /home/dustin/cadrev-artifacts/.
- Parallelism = N worker PROCESSES x 1 BLAS thread each. NEVER threads.
  Set per worker: OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1
  MKL_NUM_THREADS=1 NUMEXPR_NUM_THREADS=1. Machine has 32 cores; use 8-16
  worker processes, never more.
- Graceful skips are ONLY allowed for missing input data. Anything else must
  fail loudly IN THE LOG (record traceback, continue the queue). Never weaken
  an assertion, never delete/skip fixtures to go faster.
- DO NOT MODIFY ANY EXISTING FILE in the repo: no source, no tests, no
  fixtures, no manifest, no STATE.md, no README, nothing in inbox/. New files
  only: anything under out/<TS>/ plus ONE final report
  work/OVERNIGHT_REPORT_<TS>.md.
- DO NOT git commit, git push, or git add anything. Leave the tree for
  morning review (this intentionally overrides AGENTS.md's commit-at-handoff
  rule per Dustin's instruction).
- Do not delete anything from out/ or inbox/. out/ is gitignored; so is
  inbox/. trimesh is installed; shapely and rtree are NOT — do not pip
  install; work around using the committed STEP-comparison tool
  work/compare_step_values.py (the old fc_*.py scratch probes were lost
  in the 2026-12-28 /tmp wipe; scratch scripts now go in
  /home/dustin/cadrev-scratch/ per AGENTS.md — /tmp/opencode is
  ephemeral).

## 1. Setup (do first, in this order)

1. Read /home/dustin/cadrev/AGENTS.md and /home/dustin/cadrev/work/STATE.md
   (STATE.md §7 lists the known issues you will brainstorm against).
2. Verify the environment: `.venv/bin/python -c "import trimesh, cadquery,
   numpy; print('ok')"` and record `git log --oneline -1` + `git status
   --short` in the log (the tree may show uncommitted changes from the day
   session — that is expected; do not touch them).
3. Fix the timestamp ONCE, at your start: `TS=$(date +%Y%m%d-%H%M)`.
   Create out/$TS/ and out/$TS/raw/. EVERY artifact you produce goes under
   out/$TS/ (this is Dustin's "date and time stamp from when the process
   first started"). Record TS in every log file.
4. Snapshot the queues: `ls -la inbox/ fixtures/stl/ > out/$TS/queue_snapshot.txt`.
   Process exactly this snapshot. If new files appear in inbox/ mid-run
   (Dustin may drop them), note them in the log but do NOT chase them.

## 2. Queue A — inbox/ (run EVERY file; "hasn't been run on the new files")

As of brief-writing, inbox/ holds: Funnel_Cake_{Easiest,Easy,Very_Easy}_Difficulty.stl
(never run — Dustin added them 2026-12-26 ~03:06), Funnel_Cake_Medium_Difficulty.stl
(run 2026-12-26 02:35; re-run it anyway for a consistent set), and 4 MP5_*.step
files (only ever hinge-smoke-tested by pytest, never run end-to-end).
Process every file present in YOUR snapshot, STL and STEP alike.

For each source file <src> (name it <name> = basename without extension),
run the FULL current toolchain and persist every output:

  a. hinge segmentation:
     `.venv/bin/python hinge.py <src> 6 0.5 out/$TS/<name>.hinge.json`
     (CLI: [path] [dec=6] [merge=0.5] [json_out] [min_fam=50]
     [max_rel_resid=1e-4] [band_tol=0.002] [min_axial_frac=0.5]; the args
     above use all defaults except path/json_out)
  b. planes:  `.venv/bin/python planes.py <src> out/$TS/<name>.planes.json`
     (CLI: argv[1]=source, argv[2]=json_out)
  c. cones:   `.venv/bin/python cone_fit.py <src> out/$TS/<name>.cones.json`
  d. classify:`.venv/bin/python feature_classify.py <src> --json-out out/$TS/<name>.classify.json`
  e. reconstruct (additive):
     `.venv/bin/python reconstruct.py out/$TS/<name>.hinge.json out/$TS/<name>.planes.json -o out/$TS/<name>.recon.step`
     Try hinge+planes together first; if the planes JSON schema is rejected,
     re-run with hinge JSON only and LOG the incompatibility verbatim.
  f. assemble (option B):
     `.venv/bin/python assemble.py out/$TS/<name>.hinge.json -o out/$TS/<name>.assembled.step`
  g. feature_tree.py and hybrid.py are LIBRARY modules (no __main__ CLI).
     Do not modify them. Optionally import them from a scratch script
     (/home/dustin/cadrev-scratch/ — NOT /tmp/opencode, which is
     ephemeral) for a diagnostic pass on 1-2 representative files; log
     what you tried and what happened.

For the MP5 *.step sources the same chain applies — hinge.py, planes.py and
reconstruct.py accept STEP sources (reconstruct's validation re-opens the
source STEP). Record what works and what doesn't.

Reference numbers for Funnel_Cake_Medium (verified 2026-12-26, post-fix):
source volume 364,317.19 mm^3; hinge finds 10 cylinder patches
(R50/R37.5/R25/R12.5 + 6x R2.5 holes, rel-resid <= 9.3e-5); reconstruct
additive sums to 472,220.51 (1.296x source — additive mode inverts holes
to proud columns; KNOWN limitation, do not "fix"); assemble option B now
produces 1 watertight solid 367,921.94 (+0.99% — tiered-stack fix landed
2026-12-26). Compare the other three Funnel_Cake difficulties against
these; log ratios.

Validate every JSON you produce (AGENTS.md): parse it, check expected
top-level keys, non-zero counts where expected — treat unvalidated artifacts
as unverified. Validate every STEP via re-import (cadquery importers:
solids, summed volume, bbox, manifold check — pattern in the committed
work/compare_step_values.py).

## 3. Queue B — fixtures/stl/*.stl (49 files; the 1 .step there is OUT
## OF SCOPE per Dustin's "every stl" — list it in the log, do not run it)

Same full chain (a-f above) for each of the 49 STLs. These are the same
geometries test_fixtures.py validates against fixtures/manifest.json
(coarse/medium/fine levels) — your job is PERSISTED OUTPUTS + TIMING, not
manifest re-validation. If a run's volume disagrees wildly with the
manifest's expected_volume, LOG it; do not change any test or fixture.

Parallelize with a fork process pool (the project's established pattern:
test_fixtures.py uses --workers / TF_WORKERS, default 8; you may use 8-16).
One BLAS thread per worker. Keep a per-stage wall-clock timer.

## 4. Logging — out/$TS/RUN_LOG.md (human-readable CHART format)

Markdown tables ("chart format"), at minimum:
- Header: TS, host (nproc, free RAM), git HEAD + dirty state, python version.
- Chart 1, per-file totals: file | type | bytes | stages-ok | total wall s | notes.
- Chart 2, per-stage timing: file | stage | wall seconds | exit code | error tail.
- Chart 3, volumes: file | source vol (trimesh) | hinge patches (count, radii) |
  planes patches | recon vol + ratio vs source | assemble vol + ratio | manifest
  expected (if known) — flag any ratio outside [0.5, 2.0] loudly.
- ERRORS section: every traceback VERBATIM with file+stage.
- COMMENTS section: anything worthwhile — anomalies, slow stages, suspicious
  classifications, empty/missing outputs, surprises vs STATE.md expectations.
Save raw stdout/stderr per run under out/$TS/raw/<name>.<stage>.log.

## 5. Brainstorm — out/$TS/IDEAS.md (ideas only, ZERO code edits)

Read work/STATE.md §7 (open items/gotchas) and FILLETS.md if present, then
brainstorm code changes that would help the known issues. Seed list (verify
each against what you actually observe tonight; add your own):
- reconstruct additive mode inverts holes to proud columns and never fuses
  overlapping solids (Funnel_Cake 1.30x). What would a subtractive/fusing
  mode need? Who owns it (reconstruct vs assemble vs hybrid)?
- hinge.py emits ZERO plane patches for Funnel_Cake; planes.py is a separate
  tool Dustin wrote — should plane patches be merged into the hinge JSON
  schema, or should reconstruct consume planes.py output by default?
- assemble.py's new tiered-stack path (2026-12-26) approximates chamfer/
  fillet/cove transitions with straight cone frusta (+0.99% on Funnel_Cake).
  Does it generalize? What breaks on non-axis-aligned tier stacks?
- Suite wall-clock floor: each fine STL is parsed/oriented 3-4x per task
  (sanity, hinge, reconstruct, assemble) — intra-task stage parallelism or
  pipeline dedup (Dustin deferred this; re-evaluate with tonight's timings).
- trimesh.contains unavailable (no rtree); shapely absent blocks
  polygons_full — would installing them (a requirements addition, Dustin's
  call) simplify inspection tooling?
- Funnel_Cake's unpatched surfaces (z0/25/50/75/100 shelves, z50-52 chamfer,
  z75 cove, top-edge ~1mm break): which tool should own them?
- Whether feature_classify/feature_tree/hybrid should be wired into the
  default path or stay report-only.
For each idea: problem / proposed change / expected benefit / risk / effort.
Do NOT implement anything. Do NOT edit any file. IDEAS.md only.

## 6. Done criteria + final report

When both queues are complete (every file has a logged outcome, including
failures), write work/OVERNIGHT_REPORT_<TS>.md: concise human summary —
counts (ran / failed / skipped), total wall time, top errors, top 5 ideas,
pointers to out/$TS/RUN_LOG.md and out/$TS/IDEAS.md. Then STOP. Do not
start work beyond the queues. If the same tool fails 3 consecutive times
for the same cause, stop retrying it, log it, and finish the report early
rather than burning the night.
