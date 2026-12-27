# OVERNIGHT REPORT — TS=20261227-0301

Mission: build the robust `.3mf` → `.stl` converter (STATE §7 #16) per
Dustin's overnight instruction — promote his WIP, integrate `.3mf` routing
into `stl_io.py`, add tests, verify E2E against `fixtures/3mf/`, docs,
morning report. **LOCAL COMMITS ONLY — nothing pushed, fetched, or pulled.**
Tree is clean except one untracked mystery file (flagged below; left as-is).

## Commits (local main, in order, all unpushed)

| commit | subject | contents |
|---|---|---|
| `24826ac` | promote Dustin's WIP .3mf converter + tests to repo root (as-is) | `git mv work/convert_3mf.py → convert_3mf.py`, `git mv work/test_3mf.py → tests/test_3mf.py` — his bytes, preserved verbatim for review |
| `a384286` | fix: repair string literals corrupted by WIP editor | mechanical repair: `\n` escapes inside non-triple-quoted strings had become real newlines; state-machine fix; both files py_compile clean |
| `5d0d4ce` | feat(stl_io): route .3mf through mesh readers + routing tests | `is_3mf()`/`is_mesh()` predicates (`is_stl` untouched); `_tris_from_3mf` (convert_3mf conditioning + float32 rounding); `read_3mf_faces` (temp binary STL → StlAPI_Reader → orient_faces); `load_faces`/`mesh_stats`/`try_load_binary_stl_arrays` accept `.3mf`; array processing refactored into shared `_arrays_from_triangles`; 9 new integration tests |
| (next) | docs: README layout, GUI doc, STATE.md, this report | see "Docs updated" below |

`git diff --stat 42db105..HEAD` touches exactly: `convert_3mf.py` (moved),
`stl_io.py` (+127/-7), `tests/test_3mf.py` (moved + extended). **Zero edits
to hinge.py / planes.py / reconstruct.py / assemble.py / fidelity.py /
main.py / fixtures/ / inbox/ / manifest.**

## Counts

| check | result | notes |
|---|---|---|
| Full pytest suite | **34 passed** | 14 pipeline (`tests/test_pipeline.py`, untouched, green before and after) + 20 `tests/test_3mf.py` (Dustin's 11 promoted + 9 overnight integration tests appended after his last line; his tests unmodified) |
| `convert_3mf.py` on 4_Squares fixture | RC=0 | 4 per-body STLs, all watertight, tris sum 27,376, volume sum 708317.6127 mm³ (= fast-path raw soup to 1e-10) |
| `convert_3mf.py` on Funnel Cake fixture | RC=0 | 1 STL, watertight, 4,730 tris, 363902.6857 mm³ |
| `main.py` on 4_Squares `.3mf` | RC=0 | 4 solids, WATERTIGHT/MANIFOLD, per-body fidelity PASS (≤0.033%), assembled 708413.35 mm³, min_fam=50 auto |
| `main.py` on Funnel Cake `.3mf` | RC=4 | 1 solid 279820.4881 mm³ (matches documented value exactly); RC=4 = per-body fidelity gate (error 23.1%, Euler −10→0) — **pre-existing since 7b2ec5a**, unchanged by this work |
| Mystery `tetris_T__fine.3mf` (converter) | RC=0 | 12/12 bodies watertight, 350,982 tris, volume sum 317239.096 mm³ — adversarial plate handled cleanly |
| Mystery `tetris_T__fine.3mf` (main.py) | RC=1 | crashes at `assemble.py:334`: `fillet tool: span 17.0893 deg != 90 (unsupported)` — pre-existing pipeline limitation (see Dustin's call below) |

## Key decision: float32 rounding in `_tris_from_3mf` is MANDATORY

The converter conditions the `.3mf` soup and `stl_io._tris_from_3mf` rounds
every coordinate to the float32 grid before handing it to the pipeline.
Probed empirically (`/tmp/opencode/probe_float32_trap.py`, 2026-12-27):

- **Exact float64 rim coords → hinge `split_circle_clusters` accepts 0
  circles.** Machine-eps fit residuals fall below `CLUSTER_RESID_FLOOR=1e-12`
  (hinge.py:131) and the degeneracy gate at hinge.py:214-218 rejects them as
  "algebraically degenerate". The gate's rationale comment (hinge.py:115-129)
  documents that it *assumes* a float32 noise floor (~1e-8..1e-7 rel) from
  real STL-class data.
- **float32-rounded rim coords → 1 circle, R=10.0**, pipeline vxyz exactly on
  the float32 grid. This matches main.py's own precision contract (it writes a
  temp float32 binary STL for `.3mf` input, main.py:144-152) and keeps the
  hinge gate's assumption true regardless of source precision.

Without the rounding, exact-concyclic coordinates (integer or full-precision
CAD values) would silently disable circle detection. The new test
`test_hinge_circle_gate_sees_float32_noise_floor` pins this behaviour.

## Version probe: the documented 748656.07 mm³ is stale (annotated, not fixed)

4_Squares assembled-volume trajectory across local main commits (each
pipeline commit moves it *toward* the raw soup 708317.61):

| commit | assembled vol (mm³) |
|---|---|
| 0240171 / ced58b6 | 748655.05 |
| c3ae43e / 7b2ec5a | 733203.46 |
| 19e304d | 730337.54 |
| ff03e8d | 714604.18 |
| 8445bcd | 708413.35 |
| HEAD today (2 runs) | 708413.35 |

- The 748656.07 quoted in STATE.md §6 and the GUI doc era predates the
  19e304d..8445bcd reconstruction improvements; annotated inline in
  STATE.md §6, left un-deleted (history).
- Run-to-run jitter: the version-probe's HEAD run printed 708414.63 for the
  same commit that today's 42db105 worktree run + HEAD run both printed
  708413.3474 — ~2e-6 rel (BLAS-ordering class non-determinism, not
  commit-driven, not caused by the stl_io patch: the pre-patch 42db105
  worktree run shows the same value). Funnel Cake is deterministic at
  279820.4881 everywhere.
- Funnel Cake RC=4 is the per-body fidelity gate added in 7b2ec5a; it has
  failed on this fixture since then, independent of this work.

## Mystery file — FLAGGED, left untouched

`fixtures/3mf/tetris_T__fine.3mf` — 4.4 MB, 7 zip entries, PrusaSlicer
export (Slic3r_PE.config present), appeared **2026-12-27 03:27:30** with no
crontab/sync/slicer explanation found. md5 `9c54877f548083892c37b30f0c592d42`
(recorded so Dustin can spot changes). Contains 12 bodies (350,982 tris
total). **Left untracked on purpose: not committed, not git-added, no test
references it** (untracked files can vanish; tests must not depend on them).
Used read-only as an adversarial converter input — see Counts above.
Dustin should decide whether it belongs in `fixtures/` (+ manifest) or not.

## For Dustin's morning review (decisions, not fixes — scope boundary)

1. **`is_stl` call sites** (per the overnight brief, logged not edited):
   `planes.py:337`, `planes.py:464`, `planes.py:468`, `hybrid.py:113`,
   `reconstruct.py:599`. Via `main.py` these are safe: main.py converts
   `.3mf` → temp binary STL (`input.stl`) before invoking hinge/planes/
   reconstruct, so every downstream stage sees `.stl`. If `.3mf` is ever
   passed **directly** to `planes.main`, the `is_stl` else-branch calls
   `cq.importers.importStep` and will fail; `hybrid._source_volume`
   returns None; `reconstruct` skips the volume cache. Switching those to
   `is_mesh()` would make direct calls work — your call.
2. **Mystery tetris file** (above): commit as fixture + manifest entry, or
   remove? Also its main.py RC=1 exposes that `assemble.py:334` rejects
   fillet spans ≠ 90° (the plate has a 17.09° one) — pre-existing, not
   touched.
3. **Funnel Cake RC=4**: the fidelity gate (7b2ec5a) fails this fixture
   (23.1% volume error, Euler −10→0) at every commit since 7b2ec5a —
   unchanged by this work; your call whether the fixture or the gate moves.
4. **No GUI conversion mode this round** (scope boundary): the GUI already
   reconstructs `.3mf` inputs via main.py (filetypes accept it); pure
   `.3mf` → `.stl` mesh export is the CLI route (`convert_3mf.py`) —
   documented in stl_to_step_gui.md. GUI mode remains a Future item.
5. **Perf note:** each pipeline entry point re-parses a `.3mf` archive it
   is given directly (hinge.load_faces → fast path → `load_3mf_meshes`;
   planes.py:433 → `read_3mf_faces` → temp STL → StlAPI_Reader;
   reconstruct.py:368). Via main.py this is moot (one io3mf parse, then a
   temp .stl everywhere). For direct multi-module use a cache keyed on
   (path, mtime, size) would remove the re-parses — not done this round.
6. **`--apply-negatives`**: `_boolean_subtract` tries engine="manifold"
   then "blender"; neither is guaranteed installed — degrades gracefully
   with warnings. Not exercised against a negative-bearing fixture tonight
   (none in fixtures/3mf/).

## Docs updated

- `README.md`: repository-layout table gained main.py, io3mf.py,
  convert_3mf.py, stl_to_step_gui.py, primitives.py, tests/test_3mf.py;
  stl_io row notes `.3mf` routing.
- `stl_to_step_gui.md`: "3MF / STEP inputs" section documents the CLI
  conversion route for today; Future item updated.
- `work/STATE.md`: §6 dated entry (this build, commits, E2E numbers);
  §7 #16 status → BUILT — pending Dustin review, NOT pushed; stale
  748656.07 annotated inline.

## Rules compliance

- No `git push`/`fetch`/`pull`; no history rewriting. Local commits only.
- All Python via `.venv/bin/python`; no new dependencies (`.3mf` parsed
  with stdlib zipfile+ElementTree — trimesh's 3mf loader would need
  networkx, absent).
- No raw `.stl`/`.obj`/`.ply`/`.step`/`.brep` ever read/printed directly;
  inspection via trimesh/numpy/cadquery scripts only. `.3mf` read as
  zip+XML.
- fixtures/, inbox/, manifest, and all pipeline logic untouched; no test
  weakened or deleted. Scratch in `/tmp/opencode/`.
- Final tree state: clean except the untracked mystery fixture (flagged).

## Pointers

- Converter CLI: `.venv/bin/python convert_3mf.py --help`
  (`--inspect`, `--batch DIR`, `-o OUT`, `--merge-plate`, `--emit-manifest`, …)
- Tests: `.venv/bin/python -m pytest tests/ -q` → 34 passed
- E2E artifacts (scratch, gitignored): `/tmp/opencode/e2e_final/`
  (main.py logs + .step read-back verified via cadquery; converter STL
  exports verified watertight via trimesh)
- float32-trap probe: `/tmp/opencode/probe_float32_trap.py`;
  version probe: `/tmp/opencode/probe_versions.sh`

---

## Addendum (2026-12-27 night→morning): Grok-commit verification + push

Dustin authorized "push + pull to GitHub" before sleep; this addendum covers
the overnight verification pass and the push it led to.

- **Grok's incoming commits** pulled via `git pull --rebase`; ALL authored as
  DustinDoyle — Grok operated under Dustin's GitHub account. TWO waves:
  ede9eda..a9e02ce (morning) and c94d19a..9aac80d (15:47–16:10, arrived
  mid-session: non-rectangular outer contours, blind pockets, thin perimeter
  fillets, analytic arc chains; assemble.py +1128 / hinge.py +156). Both
  rebases clean; pytest 34/34 green on the final rebased tree.
- **Matrix regression bisected:** full matrix is 73 OK / 2 FAIL — both
  `filleted_box_all` failures are PRE-EXISTING, first-bad-commit `c3ae43e`
  (Dustin's own trim/refit recovery, already on origin/main); reproduces
  identically on a pristine `9192da0` worktree. Not caused by Grok or the
  local commits. The second wave SHIFTED the failure signature (medium
  patches 10→12, recon vol 5497.79→7068.58; fine 14→15, 6007.94→6989.69)
  but did not fix it. Logged as STATE §7 #19 for Dustin's morning call.
- **Grok's 8 synthetic plates:** 0/8 pass via the STEP path (0 cylinder
  patches — the known §7 #8 limitation, "by design"). STL/mesh path: 5/8
  pre-second-wave with exactly Grok's documented failure set (pocket_step,
  stepped_notched, varied_fillets); POST-second-wave (9aac80d) 8/8 pass —
  the wave cuts the pockets/steps/fillets correctly (volumes = manifest
  EXACT). Plates regenerate byte-identically from
  `make_synthetic_plates.py`; fixtures/ + manifest left untouched.
- **Mystery `fixtures/3mf/tetris_T__fine.3mf` resolved:** derived export of
  the tracked `tetris_T` fixture shape; deliberately left untracked.
- **`.3mf` E2E re-verified post-rebase:** 4_Squares rc=0 (4 solids,
  708450.92 mm³); Funnel Cake rc=4 (pre-existing fidelity gate).
- **Pushed** local main → origin/main (7 rebased commits + state update);
  remote verified. Bisect worktrees removed.
