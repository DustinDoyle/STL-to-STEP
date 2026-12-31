# Coplanarity probe findings (2026-12-30, late night)

Probe: `work/preserve_20261230/check_coplanarity.py` (read-only, trimesh I/O).
Question: do tol-only (non-exactly-coplanar) planar patches exist in the real
corpus? Dustin's decision: **"tol-only (non-exact) patches stay faceted on
STEP export (merging a ~1-nm-off wire into a true planar face risks sewing
cracks)."** This shapes phase 3 (single-face merge for flat patches).

## Method

For each of the 3 reducible fixtures: group at the engine default tol
(1e-6 mm), then for every patch >= 3 tris measure max |n.v - d| over the
patch's OWN vertices, where (n, d) is the plane of the patch's FIRST triangle
(the engine's reference plane, same one the global gate uses).

## Results

| Fixture | tris | patches >=3 tris | == 0 (exact) | (0, 1e-15] | (1e-15, 1e-12] | (1e-12, 1e-9] | (1e-9, 1e-6] | > 1e-6 |
|---|---|---|---|---|---|---|---|---|
| Chair Tray | 29332 | 362 | 191 | 7 | 125 | 0 | 39 | 0 |
| Filament_Feeder | 25836 | 367 | 279 | 0 | 81 | 0 | 7 | 0 |
| Part_Holder | 62758 | 1413 | 761 | 13 | 396 | 4 | 210 | **29** |

Max deviation per fixture: Chair Tray 7.031e-07, Filament_Feeder 8.023e-07,
Part_Holder 1.999e-06 mm.

## Mechanism (decimate.py:162-219)

1. Pairwise union-find: adjacent tris (shared edge, normals within `angle`)
   merge when each tri's verts lie within `tol` of the OTHER's plane.
2. Global planarity gate (line 216): a patch is KEPT only if EVERY vertex lies
   within **2*tol** of the FIRST triangle's plane; else the patch is dropped
   entirely.

So the 29 Part_Holder "drift" patches (max 1.999e-6, just under the 2e-6
cutoff) are chained-drift patches that passed the 2*tol gate. This is the
documented, bounded behavior — NOT a bug. Every surviving patch is within
2*tol of its reference plane.

## Conclusions for phase 3

- Tol-only patches are COMMON (up to 46% of Part_Holder's mergeable patches
  have nonzero deviation; 652/1413). Dustin's decision has real teeth.
- "Exact" patches (dev == 0) are the safe majority for single-face merging:
  191/362, 279/367, 761/1413.
- Phase 3 single-face merge should gate on EXACT coplanarity (dev == 0, or
  <= a float-noise epsilon like 1e-12) and leave tol-only patches faceted.
  The 29 >1e-6 Part_Holder patches must NOT become single faces.
- ANSWERED by `check_real_fixture_step.py` (real-fixture STEP probe): the
  CURRENT phase-2 step_export absorbs drift/tol-only patches GRACEFULLY —
  Chair Tray and Part_Holder (which has all 29 >1e-6 drift patches) both
  export VALID solids with **0 fallbacks** and exact STEP round-trips
  (rel_delta 1.4e-13 / 4.3e-15). OCCT's MakeFace(plane, wire) + sewing
  tolerate ~2e-6 mm non-planarity without cracks. So Dustin's "sewing cracks"
  concern did NOT materialize empirically; the exact-coplanarity filter for
  phase 3 is a POLICY refinement (avoid marginal faces), not a correctness
  necessity. (Caveat: Part_Holder's solid-vs-mesh volume differs by ~3e-9
  rel — the planarized tol-only faces shift the boundary slightly; still
  3 orders below the 1e-6 gate.)
- SEPARATE, bigger blocker found by the same probe: Filament_Feeder fails on
  83 pre-existing zero-area sliver tris (see
  `FINDINGS_degenerate_20261230.md`) — that is the real pipeline gap, and a
  policy/scope call for Dustin, not something to fix unilaterally.