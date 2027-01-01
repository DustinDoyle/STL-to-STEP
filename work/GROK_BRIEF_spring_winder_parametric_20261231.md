# GROK BRIEF — Spring Winder Top/Bottom: fully parametric (non-triangulated) reconstruction

Dustin's note: The following is the issue as the Qwen local agent see's it. This brief created by the local Qwen agent only exists to help Grok solve the design issue.

Date: 2026-12-31 · Author: OpenCode session (diagnosis + exit-0 fallback work)
Requested by: Dustin — "have Grok try and solve it to produce a fully
parametric non triangulated model."
Status: OPEN — no parametric solution exists yet. This brief is the
complete issue inventory so Grok does not re-derive any of it.

Companion documents (read in this order):
1. `work/SPRING_WINDER_ROOT_CAUSE_20261231.md` — the full failure-chain
   diagnosis (commits `611a117` + `b920dd3`, branch
   `diagnose/spring-winder-quality`).
2. `work/CURRENT_HANDOFF.md` §2 "Latest (2026-12-31 night II)" on branch
   `fix/spring-winder-exit0` (worktree `/home/dustin/cadrev-fix-spring-winder-exit0`) — the
   exit-0 mesh-fallback work + dead ends + decision memo.
3. `work/OCCT_TOLERANCE_TRACE_20261231.md` + `work/OCCT_TOLERANCE_QUIRK.md`
   — the OCCT tolerance/pcurve context (Top's mesher refusal is the same
   failure class).

---

## 0. The mission, precisely

Produce, for BOTH `fixtures/stl/Spring Winder Top.stl` and
`fixtures/stl/Spring Winder Bottom.stl`, a STEP file that is:

- **fully parametric**: a B-Rep whose faces are true analytic/parametric
  surfaces (plane, cylinder, torus, B-spline/quadric), NOT a triangulated
  mesh dressed up as a solid, NOT a sewn pile of planar facets;
- **non-triangulated**: face count should look like a CAD model (the
  current parametric output for Top is ~1,144 analytic faces), not like a
  mesh (the current exit-0 output is 15,958 / 5,830 planar facets);
- **faithful**: passes the project's fidelity gate (rc=0 = EXIT_OK):
  volume error ≤ 2 %, euler match, deviation within the per-fixture limit
  (measured: Top 0.75 mm, Bottom 0.5931 mm), both sampling directions
  (in→out, out→in);
- **general purpose**: no Spring-Winder-specific hacks (Dustin's standing
  requirement for every fix).

**Why this is still open:** both fixtures DO exit 0 today on branch
`fix/spring-winder-exit0` (`fa9475b`, pushed 2026-12-31) — but only
via a **decimation fallback**: the cleaned input mesh is decimated and
converted to a planar-facet STEP. That is exactly the "triangulated"
outcome Dustin is asking Grok to beat. The **parametric** route still
fails on both fixtures (rc=4) — on `main`, on
`diagnose/spring-winder-quality`, and on `fix/spring-winder-exit0`.

---

## 1. Fixtures and ground truth (all numbers verified deterministic)

| | Spring Winder Top | Spring Winder Bottom |
|---|---|---|
| File | `fixtures/stl/Spring Winder Top.stl` | `fixtures/stl/Spring Winder Bottom.stl` |
| Input faces | 26,954 (main body) **+ 10-face stray sliver** | 10,600, clean |
| Input watertight | NO (non-manifold 4-way edge where sliver touches) | YES |
| Input euler | −65 raw / **−66 cleaned** (genus 34) | **−10** (genus 6) |
| Input volume | 84,284.782 raw / **84,284.7879** cleaned mm³ | 64,120.1370 mm³ |
| Dustin's CAD spec | **84,254.939** mm³ (mesh rel 3.5e-4) | **64,113.026** mm³ (rel 1.1e-4) |
| Surface character | helical slab stack, 36 hole cylinders, curved | **71.8 % truly curved** (cylindrical patches R = 1.6 / 2.5 / 4.75 / 5.6 mm) |
| Current parametric result | 83,986.4507 mm³ / euler −68 / **rc=4** | 64,460.0368 mm³ / euler −8 / **rc=4** |
| Current exit-0 route (mesh) | 84,284.7879 / −66 / rc=0 via decimation | 64,120.1370 / −10 / rc=0 via decimation |

Spec numbers live in `tests/test_spring_winder_fixes.py:65-66`. Dustin's
CAD specs match the STL inputs, so **the inputs are correct; every
degradation is in reconstruction** (root-cause doc line 117-118).

Fidelity gate mechanics: `revolved.compare` → `fidelity.check` →
`fidelity._tessellate` meshes the output STEP and samples both solids;
volume/euler/closedness are B-Rep-derived. Exit codes (HARD contract):
0=OK, 1=ERROR, 2=DECLINED, 3=USAGE, 4=FIDELITY, 5=APPROXIMATED.

---

## 2. Pipeline map (where the work happens)

- `main.py` — `run()` → `_run` → `_run_with_fallbacks` (the fallback
  chain). Re-imports its own output as STEP (`main.py:855`). On
  `fix/spring-winder-exit0` it also has: the hygiene hook in `_run`,
  `_recover_decimated` + the decimation hook + the `--recovery`
  suppression gate, and `run(..., decimation_recovery=True)`.
- `reconstruct.py:486` `choose_route` → `assemble.py` base-body chain
  (~7600–7735): **bbox box → tubular joint → section slabs → else return
  bbox**. STEP export at `assemble.py:7943`. Candidate adoption gate at
  `assemble.py:7711-7720` (see Issue 1.4 — it accepts candidates whose
  own compare says `passed=False`).
- `section_slabs.py` `recover_component` — the section-slab template:
  cross-sections fitted to **line segments + circular arcs, 0 BSplines by
  design**; documented for "prismatic / stepped bodies". Discard point at
  `section_slabs.py:758-761` (was a bare `except Exception: continue`;
  now logs — see Issue 2.2). **This file is on Dustin's nightly-commit
  list.**
- `fidelity.py` — `_tessellate` (was lines 147–161 pre-fix): raises
  `ValueError("could not tessellate a B-Rep face")` when any output face
  has no triangulation. Now has: per-face refinement-ladder retry
  (`_retessellate_face`, `b920dd3`) and the zero-area skip
  (`ZERO_AREA_FACE_EPS = 1e-6` mm², `fa9475b`).
- Family modules — Dustin's demonstrated pattern: **one small dedicated
  fallback module per geometry family, wired into main.py's chain**
  (`planar_polyhedra.py` → `revolved.py` `41ef154` tiered solids of
  revolution → `spheroid.py` `85065c4` football). Spring Winder is the
  next family this pattern has never covered: **curved + high-genus
  helical**.
- `decimate.py` + `mesh_to_step` (branch `feature/planar-decimation`,
  `42e2ed7`, pushed): planar-patch decimation engine + sewn B-Rep STEP
  export + CLI `decimate.py IN OUT [--planar-tol T] [--strict]` +
  closed-2-manifold input gate. Produces **planar-facet** B-Reps — a
  faithful mesh route, but NOT parametric.
- `mesh_hygiene.py` (new on `fix/spring-winder-exit0`): raw STL load
  (`process=False`), exact-duplicate vertex merge, conservative stray-
  component removal (remove only if face-disconnected from the primary
  AND < 1 % of faces AND degenerate; the largest component is never
  removed). Hooked into `_run` for .stl/.3mf inputs; original files never
  modified.
- Tests: `tests/test_spring_winder_fixes.py` (the fixture pins; its
  docstring explicitly allows re-pinning with new evidence),
  `tests/test_decimate_spring_winder.py`, `tests/test_mesh_hygiene.py`,
  `tests/test_fidelity_zero_area.py`.

---

## 3. Every issue found (chronological, with references)

### Phase 1 — Diagnosis (`611a117`; root-cause doc)

**Issue 1.1 — Top input defect: stray negative-volume sliver.**
The Top STL is NOT watertight: main body (26,954 faces, watertight, euler
−66) + a stray **10-face negative-volume sliver (−0.00537816 mm³)** fused
at one 4-way non-manifold edge. Whole-mesh euler −65. Consequences:
(a) any euler match against the raw mesh is impossible (−65 is
unmatchable by a clean solid); (b) the planar-decimation route's
closed-2-manifold input gate DECLINES Top (`test_top_step_export_declines`
green — a per-component volume check does NOT separate the sliver,
union-find merges it through the non-manifold edge); (c) it is a fixture
defect worth reporting upstream (root-cause doc lines 21-25, 52-56,
98-100, 175; direction 4). Note: removing the sliver does NOT change the
parametric failure — verified: `revolved.compare` fails identically on the
clean component (root-cause doc lines 24-25).

**Issue 1.2 — Top killer: OCCT mesher refusal at base deflection.**
`fidelity._tessellate` meshes at `linear = diag·2e-4 ≈ 0.03 mm` and
raises when ANY face has no triangulation. Face #5 of the slab solid — a
PLANE face at y=3.0 (slab cap, area 210.26 mm², 4 wires, 22 edges, all
edges ≥ 0.33 mm, `BRepCheck_Analyzer` valid) — gets **no triangulation at
deflections 0.5 / 0.1 / 0.01 mm**; it meshes fine at 0.001 mm (1,004
nodes) and 1e-5 (7,279 nodes). Deterministic across rebuilds. Same
tolerance/deflection-interaction class as the earlier pcurve QUIRK work
(`work/OCCT_TOLERANCE_TRACE_20261231.md`) — NOT a sliver effect.
(root-cause doc lines 32-42.)

**Issue 1.3 — Top silent drop → catastrophic bbox fallback.**
`section_slabs.recover_component` (`section_slabs.py:758-761`) wrapped the
compare in a bare `except Exception: continue` → the valid 0.35 %-error
candidate was discarded with NO log line → no template fit →
`assemble.py:7735 return base, report` returned the **bbox box**: output
399,113.9 mm³ = 95.5 % of the 417,965.7 mm³ bbox (part fill ratio only
20.2 %) → 373 % volume error, 38.77 mm deviation, rc=4. (root-cause doc
lines 43-50.)

**Issue 1.4 — Bottom: template structurally cannot represent the part.**
Input is perfectly clean (Issue 1.1 is Top-only). Section slabs WERE
adopted (axis=0, 11 slabs, 64,654.6, volume_error 0.0083) — but 71.8 % of
the surface is truly curved and the slab template fits lines+arcs only
(0 BSplines by design). Worse, the assemble adoption gate
(`assemble.py:7711-7720`) accepted a candidate whose OWN compare said
`passed=False` (dev 6.5587 > limit; euler −8 vs −10 — one handle
collapsed) because it was "better than the bbox base". The fidelity gate
then correctly rejected it (rc=4). Deviation localization (exact
`fidelity._distances`, 2,180 samples): > 1 mm on 8.9 % of sampled
surface, spread over the whole part (slab misfit everywhere); worst points
(> 6 mm) at the x=+37.5 end slab boundary, y≈−70…−78, z≈23. (root-cause
doc lines 58-78.)

**Issue 1.5 — Top euler unmatchable even after fixing everything else.**
Even with the mesher refusal fixed, the axis-1 slab's euler (−68) ≠ mesh
euler (−65): the sliver makes any euler match impossible on the RAW mesh
(topology-only failure reason). On the CLEANED mesh (−66) it is matchable
in principle. (root-cause doc lines 52-56.)

### Phase 2 — Fix A/B (`b920dd3`, branch `diagnose/spring-winder-quality`, pushed 2026-12-31)

**Fix A — `fidelity._tessellate` per-face refinement-ladder retry.**
`_retessellate_face`: `BRepTools.Clean_s` + `BRepMesh_IncrementalMesh` on
the refused face alone at base/10, /100, /1000, /10000, floor 1e-7 mm;
original ValueError only when the ladder exhausts. **Empirical finding
that shaped the design: whole-solid re-mesh at finer deflection does NOT
work (2 faces still missing at /100); per-face isolation DOES** (Top's
slab faces recover at /100 and /10). Side effect (intended): every
candidate gate wrapping `fidelity._tessellate` (incl.
`assemble._solid_tessellates`) now evaluates mesher-refused candidates on
actual geometry instead of auto-rejecting them.

**Fix B — `section_slabs.py` drop logging** (4 lines; the bare `continue`
now prints the discarded candidate + exception). Flagged for Dustin:
`section_slabs.py` is on his nightly-commit list.

**Result (deterministic full `main.py` runs):** Top base bbox → section
slabs (axis=1, 7 slabs); volume 399,113.9 (373.5 % err) → **83,986.45
(0.354 % err)**; deviation 38.77 → **6.91 mm** (limit 0.75); euler −54 →
−68; rc stays 4 (reasons deviation,topology). **Bottom byte-identical**
(64,460.0368 / −8 / rc=4). The final fidelity gate on Top's STEP output
ALSO heals two faces (heal and slab adoption are coupled). (root-cause doc
lines 146-169.)

### Phase 3 — the exit-0 attempt (`fa9475b`, branch `fix/spring-winder-exit0`, pushed 2026-12-31)

Goal was EXIT_OK for both fixtures. The parametric route still fails, so
exit 0 was reached via a **decimation last-resort fallback** — which is
faithful but NOT parametric. Issues found on the way:

**Issue 3.1 — input hygiene is required before any faithful route.**
Top's sliver breaks the closed-2-manifold gate and the euler match; the
raw mesh also carries duplicate-vertex noise. `mesh_hygiene.py` (new,
general purpose): raw load `process=False` → exact-duplicate merge →
conservative stray removal (face-disconnected + < 1 % faces + degenerate;
largest component never removed). Cleaned Top: vol 84,284.7879, euler
−66. Bottom needs nothing (clean in → clean out).

**Issue 3.2 — the decimation fallback + a preemption bug.**
`_recover_decimated` (main.py): hygiene → merge → `decimate_mesh`
(collapse_degenerate) → `mesh_to_step` → `verify_step` → fidelity gate
against the CLEANED input. Wired into `_run_with_fallbacks` AFTER the
spheroid branch (the spheroid branch's fidelity failure early-returns
BEFORE the hook — pre-existing structure, keeps football/spheroid pins
green), gated `(EXIT_DECLINED, EXIT_FIDELITY) × (.stl, .3mf)`.
**Bug found by `tests/test_recovery.py`: the hook initially stole the
exit-4 baton from `--recovery` modes** (parametric/simple/mix/best must
own that baton). Fixed: the hook is ALWAYS suppressed when
`recovery != "parametric"`. New `run(decimation_recovery=True)` kwarg
(default ON per the recorded exit-0 decision; trailing/optional — caller
back-compat verified; no CLI flag — parse_args' 6-tuple is pinned).

**Issue 3.3 — the decimated STEP STILL has unmeshable needle faces.**
Top's planar-facet STEP contains two needle faces (areas 8.8e-9 /
5.9e-12 mm²) that the OCCT mesher refuses at EVERY refinement level.
Fixed by the **zero-area skip** in `fidelity._tessellate`: a
refinement-ladder-refused face with area ≤ `ZERO_AREA_FACE_EPS = 1e-6`
mm² is skipped (logged); above it still raises. Safe because
volume/euler/closedness are B-Rep-derived and a zero-area face's interior
lies on neighbours' boundary edges. **Takeaway for Grok: needle faces are
intrinsic to reconstructing this geometry — a parametric model must not
produce them (or the gate must tolerate them).**

**Issue 3.4 — DEAD END: `snap_near_collinear` (do not retry).**
Implemented in `mesh_hygiene.py` to feed `decimate.collapse_slivers`
(snap T-vertices of near-collinear slivers onto their opposite edge).
Probe-verified dead end: snapping removes 2 clean needles yet leaves 4
**exactly-degenerate** triangles whose vertex links are non-planar
(residual 1.3e-6…3.2e-6 mm vs threshold ~1e-7) or SLIT (mutual-deferral
deadlock) — both hard guards in the already-merged, tested `decimate.py`.
`collapse_slivers` provably cannot remove them; a second `decimate_mesh`
pass re-runs the same guards. Code REMOVED before commit. (Worktree
`work/CURRENT_HANDOFF.md` §2 lines 138-148.)

**Issue 3.5 — the planar-decimation route is also non-parametric.**
`feature/planar-decimation` (`42e2ed7`, pushed): Bottom completes a full
STEP round-trip (sewn B-Rep, validated); Top DECLINES at export because of
the input sliver (correct behavior for the closed-2-manifold gate). But
the output is a **planar-facet B-Rep** (20,497 faces on Chair Tray, of
which only 805 are exact-coplanarity-merged patches at `EXACT_COPLANAR_TOL
= 1e-12`) — faithful, but triangulated. Dustin's "non triangulated"
requirement rules this route out as the final answer. (`DECIMATE.md` on
that branch documents the corpus table + known limitations.)

**Issue 3.6 — side effects the exit-0 work surfaced (relevant context).**
- Golden ledger (`work/golden_outputs.json`, 64 fixtures, opt-in
  `CADREV_GOLDEN=1`): default-on decimation flips 2 entries (cone_R10_H25
  exit 4→0; Filament_Feeder exit 4→0 with arguably MORE faithful output:
  86,652.83 mm³ ≈ input vs 3,048.83 mm³ retained parametric garbage).
  Pending Dustin's (A)/(B)/(C) decision — see
  `work/OPEN_QUESTIONS_AND_DECISIONS_20261231.md` Q1.
- The stray-removal rule also removes one isolated open triangle (a
  tessellation crack) from the pocket test fixture (705→704 faces);
  parametric result unchanged. Behavior change on non-Spring-Winder
  inputs — flagged.
- `tests/test_recovery.py` (4 pins) + `tests/test_unfilled_volume.py`
  (4 pins) pin the retained-parametric + exit-4 contract; they now pass
  `decimation_recovery=False` explicitly (strict pre-decimation contract).
- OCCT loading drops sliver triangles → input-vs-OCCT volume diffs ~1e-4
  rel are NORMAL (gotcha G5, `work/CURRENT_HANDOFF.md` §6). STEP bytes are
  NOT a reliable pin — geometry fingerprint only (G8). trimesh emits
  benign RuntimeWarnings on degenerate synthetic meshes (do not fail
  tests on them).

### Phase 4 — OCCT tolerance/pcurve context (same failure class)

**Issue 4.1 — the tolerance QUIRK.** OCCT behaves differently in-memory
vs after STEP save+reload; loose pcurves/tolerances break booleans and
cuts. Dustin's trace (`work/OCCT_TOLERANCE_TRACE_20261231.md`) localizes
the FIRST loose-tolerance source to `recover_pocket_floor_fillets()`
fillet build #3 (15 target edges: max tol 5.1e-6 → 0.1615 mm, 18 loose
edges). Dustin's pcurve-heal proposal is **DEFERRED**
(`work/OCCT_TOLERANCE_FIX_HANDOFF.md` line 7: real solid — all 20 loose
CIRCLE edges on CYLINDER faces stay loose, 3 mm cut still fails). A
synthetic-verified candidate sequence exists
(`work/pcurve_heal_candidate_20261231.md`, NOT real-solid-verified, do
not wire in without the documented verification). If Grok's parametric
model hits mesher/boolean refusals on curved faces, this is the context.

---

## 4. Dead ends (verified — do NOT retry)

1. **`snap_near_collinear` → `collapse_slivers`** for the exactly-
   degenerate triangles (Issue 3.4).
2. **Whole-solid re-mesh at finer deflection** for mesher-refused faces
   (Issue: 2 faces still missing at /100; per-face isolation is the only
   thing that works — `b920dd3` message).
3. **Per-component volume check to separate Top's sliver** from the body
   (union-find merges them through the non-manifold edge; the
   face-disconnectedness + face-count test in `mesh_hygiene.py` is the
   working rule).
4. **Regenerating the golden ledger overnight** (pinned corpus contract —
   Dustin's call; options memo in the worktree handoff §2/§3).

---

## 5. What success looks like (acceptance criteria)

1. Both fixtures exit **0 (EXIT_OK)** from `main.py` on the cleaned
   input, via a **parametric** route — no decimation fallback, no bbox
   fallback, no spheroid/revolved misroute. (The decimation fallback may
   remain as a last resort for OTHER fixtures; it must not be what makes
   these two pass.)
2. Output STEP: single solid (multi-solid only if documented), watertight,
   `BRepCheck` valid, faces are analytic/parametric surfaces (inspect face
   types via OCP — no planar-facet soup; a ~10³-face analytic model is the
   target shape, ~1.6e4 facets is not).
3. Fidelity PASS: volume error ≤ 2 % (target: within Dustin's CAD specs —
   Top 84,254.939, Bottom 64,113.026 mm³; the cleaned inputs are within
   rel 3.5e-4 / 1.1e-4 of spec), **euler match** (−66 Top / −10 Bottom on
   the cleaned input), deviation within the gate limits (Top 0.75 mm,
   Bottom 0.5931 mm as measured).
4. No needle faces below the zero-area gate in the output (or a principled
   reason they must exist).
5. General purpose: the fix must help the CLASS (curved, high-genus
   helical parts), not just these two files. No Spring-Winder-specific
   branches in shared code.
6. Test suite green: full pytest on the branch (baseline on
   `fa9475b`: 414 passed / 10 skipped / 0 failed; tier smoke: 353 PASS /
   2 SKIP). Re-pin `tests/test_spring_winder_fixes.py` on the new evidence
   (its docstring explicitly allows it). The golden opt-in check stays
   per Dustin's (A)/(B)/(C) decision (Q1 in the open-questions doc).
7. Docs protocol: `work/STATE.md` top entry (verified vs partial
   separated) + `work/CURRENT_HANDOFF.md` update + commit. **No push
   without Dustin's go-ahead.**

---

## 6. Standing constraints (repo rules — from AGENTS.md + handoff §1)

- Dustin's note: These rules are mostly for the Qwen local agent, Grok has its own rules (which are still the same as before)

- **Never edit:** `assemble.py`, `tilted_features.py`, `hinge.py`,
  `cone_fit.py`, `primitives.py`, `tests/test_segmentation_cleanup.py`,
  `tests/test_chair_tray_fixes.py` (Grok's own — do not regress).
- **Leave alone unless Dustin explicitly asks** (he commits to them
  nightly, may be mid-thought): `main.py`, `section_slabs.py`,
  `spheroid.py`, `tubular_joint.py`. Dustin commissioned this task, but
  confirm scope with him before editing these — the exit-0 branch DID
  modify `main.py` (hygiene hook + decimation fallback + kwarg) with his
  "feel free to keep iterating" blessing; `section_slabs.py` got a
  4-line logging change that is flagged for his review.
- **Exit-code contract is HARD** (0/1/2/3/4/5 — never change).
- **Venv only:** `/home/dustin/cadrev/.venv/bin/python`. **Never read raw
  `.stl/.obj/.ply/.step/.brep`** — inspect via trimesh/OCP scripts
  (AGENTS.md). Use `OMP_NUM_THREADS=1` for deterministic runs.
- **Chair_Tray / Tent_Frame E2E: record-only for everyone else; Grok owns
  Chair_Tray.**
- `inbox/` files are IGNORED until Dustin rules; never `git add` inbox.
- CAD output rule: clean `.step` exports, validate watertightness/manifold
  before finishing; `out/` logs + JSON artifacts are unverified until
  JSON-parsed.
- Keep scripts modular: separate mesh loading/segmentation from
  parametric B-Rep reconstruction (AGENTS.md).

---

## 7. Suggested directions (for triage — NOT prescriptions)

From the root-cause doc's "Candidate fix directions" (lines 80-100) plus
everything the exit-0 session learned:

1. **Curved-capable section template (Bottom's blocker).** `section_slabs`
   needs BSpline cross-sections / surface fitting — 71.8 % of Bottom's
   surface is curved and lines+arcs structurally cannot represent it.
   Alternatively a NEW dedicated family module for curved helical parts
   (Dustin's pattern: `planar_polyhedra` → `revolved` → `spheroid` →
   next), wired into `main.py`'s fallback chain BEFORE the decimation
   hook. Note the chain-order gotcha: the spheroid branch early-returns
   before the decimation hook in `_run_with_fallbacks`.
2. **Adoption-gate honesty (root-cause direction 3).** The assemble gate
   (`assemble.py:7711-7720`) should not accept a candidate whose own
   compare says `passed=False` with an euler mismatch when a faithful
   route exists. `assemble.py` is NEVER-EDIT → this needs Dustin.
3. **Top input sliver (root-cause direction 4).** Either report upstream
   AND handle via `mesh_hygiene.py` (reusable from `fa9475b`; conservative
   rules already tested — `tests/test_mesh_hygiene.py`), or ShapeFix at
   load. The sliver also blocks the planar-decimation manifold gate.
4. **Mesher refusal hardening.** The per-face ladder is in (`b920dd3`).
   Remaining idea from the root-cause doc: run `ShapeFix_Face` before
   declaring a candidate unusable. For a parametric model, the deeper fix
   is to not CREATE needle/degenerate faces at all (Issue 3.3).
5. **pcurve tolerance quirk.** If curved-face booleans/meshing misbehave,
   see Issue 4.1; the trace doc points at `recover_pocket_floor_fillets()`
   fillet build #3 as the first loose-tolerance source; the candidate heal
   sequence needs real-solid verification before adoption.
6. **Reuse what exists, don't rebuild it:** `mesh_hygiene.py` (input
   cleaning), `fidelity.py` ladder + zero-area skip (gate robustness),
   `decimate.py`/`mesh_to_step` (faithful mesh route — the interim exit-0
   safety net), `revolved.py` (tiered profiles — the closest existing
   family to helical geometry).

---

## 8. Reproduction & evidence

```bash
cd /home/dustin/cadrev                      # or a worktree of a branch below
OMP_NUM_THREADS=1 /home/dustin/cadrev/.venv/bin/python main.py \
    "fixtures/stl/Spring Winder Top.stl" /home/dustin/cadrev-scratch/top.step
OMP_NUM_THREADS=1 /home/dustin/cadrev/.venv/bin/python main.py \
    "fixtures/stl/Spring Winder Bottom.stl" /home/dustin/cadrev-scratch/bottom.step
# inspect output geometry via OCP (NEVER read raw STEP by hand):
#   solids, faces, face surface types, volume, euler, validity, watertight
```

Branch state (all verified 2026-12-31; pushed per Dustin's go-ahead —
both dev branches + `feature/planar-decimation` are on origin; `main`
unchanged at `bdeba26` == origin/main):

| Branch | Tip | Where | State |
|---|---|---|---|
| `main` | `bdeba26` | `/home/dustin/cadrev` checkout is on `diagnose/...` (see below) | == origin/main; suite green (349/2 at `d5190e1`) |
| `diagnose/spring-winder-quality` | `f637d4d` | `/home/dustin/cadrev` (current checkout) | pushed 2026-12-31; Fix A/B; both fixtures rc=4 (pinned 83,986.4507/−68, 64,460.0368/−8) |
| `feature/planar-decimation` | `42e2ed7` | `/home/dustin/cadrev-planar-decimation` | PUSHED; planar-facet route; worktree suite 380/10/0 |
| `fix/spring-winder-exit0` | `3a7e9bb` | `/home/dustin/cadrev-fix-spring-winder-exit0` (worktree) | pushed 2026-12-31; exit-0 via decimation fallback + hygiene; full suite 414/10/0; tier smoke 353/2; golden opt-in mismatches 2 entries (pending Dustin) |

> 2026-12-31 reboot rescue: the four detached scratch worktrees
> (`probe-rim` — its uncommitted `assemble.py`/`tilted_features.py` probe
> edits are byte-identical to the committed
> `work/regression_bf4f4da_20261230/probe_edits.patch`; `tri-b0d116e`,
> `tri-mid`, `tri-pre` — clean, commits on origin/main) and the derived
> `fresh_clone/` were REMOVED from `/tmp/opencode` after verification
> (zero unique content); recreation commands: rescue README
> (`/home/dustin/cadrev-artifacts/tmp-rescue-20261231/README.md`) +
> dossier lines 455-456. The fix-branch worktree moved to
> `/home/dustin/cadrev-fix-spring-winder-exit0`.

Key evidence:
- `work/SPRING_WINDER_ROOT_CAUSE_20261231.md` — full failure chains,
  fix status, still-open list (lines 171-175).
- `tests/test_spring_winder_fixes.py:65-66` — Dustin's CAD specs + the
  current pins; the docstring allows re-pinning with new evidence.
- Probe scripts (rescued 2026-12-31 to
  `/home/dustin/cadrev-artifacts/tmp-rescue-20261231/`):
  `inspect_spring_winder.py`, `diag_spring_winder.py`, `diag_probes.py`,
  `diag_verify.py`, `diag_final.py`, `diag_face5.py` (root-cause doc
  lines 111-116).
- Prior full-pipeline logs: `work/regression_bf4f4da_20261230/tier_full/
  20261230-204547-full-gu2ge4qr/logs/086_..._Bottom.stl.log`,
  `087_..._Top.stl.log` (routing + facet-coverage lines quoted in the
  root-cause doc).

---

## 9. Grok's existing ownership (context — don't duplicate, don't conflict)

- **bf4f4da regression: FIXED by Grok (`9362f5c`), on main, green.** The
  dossier→Grok→fix loop is CLOSED (`work/regression_bf4f4da_20261230/
  REGRESSION_DOSSIER.md` §9 was the assignment).
- **Angle_Bracket_Fillet family:** genuine 135° miter spans + torus
  patches → general-span fillet tool + torus support are real-shape
  requirements; **Grok Bot owns the fix per Dustin** (STATE §7 #4,
  `work/STATE.md:3214`; FILLETS.md §3; handoff §9 of
  `work/HANDOFF_filleted_box_fidelity_exit4_20261227.md`).
- **Chair_Tray E2E:** Grok's domain; everyone else record-only.
- **pcurve-heal candidate:** Dustin/Grok decide whether to evaluate it on
  the captured pre-cut Chair Tray solid (`work/STATE.md:139-147`).
- **THIS BRIEF:** Spring Winder Top/Bottom parametric reconstruction.

Good luck. Start by re-running the two fixtures on the branch of your
choice and confirming the failure mode matches §3 — then pick a direction
from §7 and validate it against §5.
