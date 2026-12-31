# Spring Winder Top/Bottom — Low-Quality STEP Output: Root Cause

Date: 2026-12-31 · Branch: `diagnose/spring-winder-quality` (from `bdeba26`)
Status: DIAGNOSIS + FIX (fix direction 1 implemented 2026-12-31, see
"Fix status" below; pushed 2026-12-31 per Dustin's go-ahead). Evidence
reproduced deterministically on current `main` (both fixtures exit=4 with
the exact pinned numbers from `tests/test_spring_winder_fixes.py`).

## TL;DR

| Part | Pinned failure | Actual mechanism |
|---|---|---|
| **Top** | rc=4, vol 399,113.9 vs in 84,284.8 (373% err), dev 38.77 mm | A **valid, 0.35%-error** section-slab solid was built but **silently discarded** because OCCT refused to tessellate one of its faces at the fidelity deflection (~0.03 mm); the pipeline then fell back to the **bounding-box box** (output = 95.5% of bbox). |
| **Bottom** | rc=4, vol 64,460.0 vs in 64,120.1 (0.53% err), dev 6.56 mm, genus 6→5 | Input mesh is perfectly clean; the **section-slab template cannot represent the part** (71.8% of its surface is truly curved; slabs fit lines+arcs only, 0 BSplines by design), yet the assemble adoption gate **accepted it anyway** (`passed=False` + euler mismatch) because it was "better than the bbox base". The fidelity gate then correctly rejected it. |

Both are template/routing mismatches for genuinely curved, high-genus helical
geometry — not validity bugs. Outputs are watertight, manifold, single solids.

## Top — exact failure chain

1. **Input defect (minor, not the cause):** the STL is not watertight — main body
   (26,954 faces, watertight, euler −66) + a stray 10-face negative-volume sliver
   (−0.005 mm³) fused at one 4-way non-manifold edge. Whole-mesh euler −65.
   Removing the sliver does **not** change any downstream outcome (verified:
   `revolved.compare` fails identically on the clean component).
2. **Routing:** `choose_route` (reconstruct.py:486) → `assemble` (36 hole
   cylinders). Base-body chain in `assemble.py` (~7600–7735): bbox box →
   tubular joint → section slabs → else return bbox.
3. **Slab construction succeeds for axis=1 (Y):** 7 slabs, volume **83,986.5**
   vs input 84,284.8 → **0.35% error**, `isValid()=True`, 1,144 analytic faces,
   0 BSplines. (Axes 0 and 2 build nothing: `sol=None`.)
4. **The killer — tessellation refusal:** `revolved.compare` →
   `fidelity._solid_body` → `fidelity._tessellate` (fidelity.py:147–161) meshes
   at `linear = diag·2e-4 ≈ 0.03 mm` and raises
   `ValueError("could not tessellate a B-Rep face")` when any face has no
   triangulation. **Face #5** of the slab solid — a PLANE face at y=3.0
   (slab cap, area 210.26 mm², 4 wires, 22 edges, all edges ≥ 0.33 mm,
   `BRepCheck_Analyzer` valid) — gets **no triangulation at deflections
   0.5 / 0.1 / 0.01 mm**; it meshes fine at **0.001 mm** (1,004 nodes) and
   1e-5 (7,279 nodes). Deterministic across rebuilds. This is the same
   tolerance/deflection-interaction class as the earlier pcurve QUIRK work
   (`work/OCCT_TOLERANCE_TRACE_20261231.md`), not a stray-sliver effect.
5. **Silent drop:** `section_slabs.recover_component` (section_slabs.py:758–761)
   wraps the compare in a bare `except Exception: continue` → the 0.35%-error
   candidate is discarded with **no log line** (neither "tubular-joint recovery
   skipped" nor "section-slab recovery skipped" appears in the run log).
6. **Fallback:** no template fits → `assemble.py:7735 return base, report`
   returns the **bbox box**. Output = 399,113.9 mm³ = **95.5% of the 417,965.7
   mm³ bounding box** (part fill ratio is only 20.2%) → 373% volume error,
   38.77 mm deviation (bbox corners), euler mismatch → fidelity FAIL, rc=4.

**Note:** even with face #5 fixed, the axis-1 slab's euler (−68) ≠ mesh euler
(−65) — the input's non-manifold sliver makes any euler match impossible — so
fidelity would still FAIL on topology. But the output would have been ~0.35%
volume error instead of 373%. The tessellation drop is what converted a
near-faithful result into the bbox fallback.

## Bottom — exact failure chain

1. **Input is clean:** watertight, winding-consistent, single component,
   10,600 faces, euler −10 (genus 6), 0 non-manifold edges, no degenerates.
2. **Routing:** `assemble` (39 hole cylinders). Section slabs adopted for
   axis=0 (X), 11 slabs, volume 64,654.6 (compare volume_error 0.0083).
3. **Why it cannot fit:** faceted fraction **71.8%** (run log line 651–652:
   "faceted area (needs fitting): 14019.8 mm^2 / faceted fraction: 71.8%").
   The surface is dominated by true curvature (cylindrical patches R =
   1.6 / 2.5 / 4.75 / 5.6). `section_slabs` is documented for "prismatic /
   stepped bodies" and fits cross-sections to line segments + circular arcs
   with **0 BSplines** — it structurally cannot represent these curved faces.
4. **Wrong adoption:** compare returns `passed=False` (deviation 6.5587 >
   limit; euler −8 vs mesh −10 — one handle collapsed), but the assemble gate
   (assemble.py:7711–7720) only requires "better than bbox base + valid +
   manifold": volume_error 0.0083 < 0.5 × bbox's 1.18 → adopted.
5. **Fidelity gate correctly rejects:** dev max 6.5587 > 0.5931 limit,
   topology mismatch → rc=4. Deviation localization (exact
   `fidelity._distances`, 2,180 samples): >1 mm on 8.9% of sampled surface
   spread over the whole part (slab misfit everywhere), worst points (>6 mm,
   4 samples) at the x=+37.5 end slab boundary, y≈−70…−78, z≈23.

## Candidate fix directions (NOT implemented — for Dustin/Grok to triage)

1. **Top, smallest lever:** make the tessellation check in
   `section_slabs.recover_component` (or `fidelity._tessellate`) retry at a
   finer deflection or run `ShapeFix_Face` before declaring a candidate
   unusable; at minimum, log the drop instead of a bare `continue`.
   (Touches `section_slabs.py` / `fidelity.py` — neither is on the
   never-edit list, but confirm with Dustin.)
2. **Top, honest fallback:** when every analytic template is dropped, fall
   back to the mesh itself rather than the bbox box. The faithful
   mesh→STEP decimation route exists on `feature/planar-decimation`
   (`test_decimate_spring_winder.py`: Bottom completes a full STEP
   round-trip; Top declines at export **because of the input sliver** —
   correct behavior for a closed-2-manifold gate).
3. **Bottom:** no analytic template can fit 71.8% curved surface; the
   adoption gate should not accept a candidate whose own compare says
   `passed=False` with an euler mismatch when a faithful route exists.
   Same decimation-route answer as Top.
4. **Input hygiene (both):** the Top STL's stray negative-volume sliver is a
   fixture defect worth reporting upstream; it also makes the decimation
   route decline Top.

## Evidence / reproduction

- Fresh runs on current main (branch tree): `main.py` on both fixtures →
  exit=4 both; volumes 64,460.0368 (Bottom) / 399,113.9 (Top) — matches
  `tests/test_spring_winder_fixes.py` pins exactly. Logs:
  `/home/dustin/cadrev-artifacts/tmp-rescue-20261231/sw_bottom.log` +
  `sw_top.log` (rescued from /tmp/opencode 2026-12-31).
- Prior full-pipeline logs: `work/regression_bf4f4da_20261230/tier_full/
  20261230-204547-full-gu2ge4qr/logs/086_..._Bottom.stl.log`,
  `087_..._Top.stl.log` (routing + facet-coverage lines quoted above).
- Probe scripts (rescued to `/home/dustin/cadrev-artifacts/tmp-rescue-20261231/`
  on 2026-12-31):
  `inspect_spring_winder.py` (input inspection), `diag_spring_winder.py`
  (template fit + output), `diag_probes.py` (slab build per axis),
  `diag_verify.py` (compare raises; sliver-removal control),
  `diag_final.py` (deviation localization + per-face tessellation),
  `diag_face5.py` (face #5 anatomy + deflection sweep).
- Dustin's CAD specs (84,254.939 / 64,113.026 mm³) match the STL inputs, so
  the inputs are correct; the degradation is entirely in reconstruction.

## Fix status (2026-12-31, branch `diagnose/spring-winder-quality`; PUSHED 2026-12-31 per Dustin's go-ahead)

Fix direction 1 implemented (general purpose, not Spring-Winder-specific):

1. **`fidelity.py` — `_tessellate` robustness (the fix):** when the solid-level
   mesher leaves a face without a triangulation, `_retessellate_face` retries
   that face alone on a refinement ladder (`BRepTools.Clean_s` +
   `BRepMesh_IncrementalMesh` at base/10, /100, /1000, /10000, floor 1e-7 mm).
   Empirical finding that shaped the design: **whole-solid re-meshing at finer
   deflection does NOT work** (still 2 missing faces at /100), while
   per-face isolation succeeds (Top's slab faces recover at /100 and /10).
   The original `ValueError` is raised only if the ladder is exhausted, so
   behavior is identical for well-behaved solids (retry fires only on
   failure). Side effect (intended): `assemble._solid_tessellates` and every
   candidate-acceptance gate that wraps it now evaluates mesher-refused
   candidates on their actual geometry instead of auto-rejecting them.
2. **`section_slabs.py` — drop logging:** the bare
   `except Exception: continue` in `recover_component` now prints
   `section-slab candidate axis=... depth=... discarded: <Exc>: <msg>`,
   matching the existing "recovery skipped" log style. (Note: `section_slabs.py`
   is on Dustin's nightly-commit list; this is a 4-line diagnostic change —
   revert if he objects.)
3. **`tests/test_spring_winder_fixes.py` — deliberate pin update** (the
   docstring explicitly allows it with new evidence): Top output pin
   399,113.9465/euler −54 → **83,986.4507/euler −68**; Bottom pin unchanged.

### Measured results (deterministic, full `main.py` runs)

| Part | Before | After |
|---|---|---|
| Top base | bbox box | **section slabs (axis=1, 7 slabs)** |
| Top volume | 399,113.9 (373.5% err) | **83,986.45 (0.354% err)** |
| Top deviation | 38.77 mm | **6.91 mm** (in→out 5.52, out→in 6.91; limit 0.75) |
| Top euler | −54 | **−68** (input −65; sliver-induced, topology-only reason) |
| Top rc / reasons | 4 / deviation,topology,volume | 4 / deviation,topology |
| Bottom | 64,460.04 / euler −8 / rc=4 | **UNCHANGED** (byte-identical volume) |

Notes:
- Top is still rc=4: euler −68 ≠ −65 (input's stray sliver makes any euler
  match impossible) and deviation 6.91 mm > 0.75 mm limit. Faithful EXIT_OK
  for Top would need the decimation route (`feature/planar-decimation`) or
  input hygiene (fix direction 4). The fix converts a catastrophic bbox
  fallback into a near-faithful analytic result — the intended "smallest lever".
- The final fidelity gate on Top's STEP output ALSO heals two faces (log lines
  814–815 of the run) — without fix 1 the gate itself would have crashed with
  `ValueError` on this output. Heal and slab adoption are coupled.
- Verification so far: `revolved.compare` no longer raises on the slab solid;
  `tests/test_spring_winder_fixes.py` 2 passed; `test_fidelity_reasons.py` +
  `test_chair_tray_fixes.py` + `test_cap_rim_fillets.py` 37 passed (the
  `_solid_tessellates` consumers — no regressions); full suite in progress.

### Still open (unchanged diagnosis)

- **Bottom:** structurally unfixable by line+arc slabs (71.8% curved surface);
  needs the decimation route or an adoption-gate change (directions 2–3).
- **Top input sliver:** fixture defect worth reporting upstream (direction 4).
