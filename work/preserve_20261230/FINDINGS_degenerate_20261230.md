# Degenerate-triangle findings (2026-12-30, late night) — PIPELINE GAP

Probes: `work/preserve_20261230/check_degenerate.py` +
`check_degen_neighborhood.py` (read-only, trimesh I/O).

## The problem

`step_export.build_faces` refuses any triangle with cross-norm <= AREA_EPS
(1e-12) — a zero-area triangle cannot become a valid B-Rep face
(step_export.py:190-193). The `decimate` engine DELIBERATELY PRESERVES input
degeneracies verbatim (decimate.py:542-545: "kept verbatim ... those are the
user's data, not our doing"; its degenerate gate only refuses NEW degeneracies).

**These two policies collide.** Confirmed empirically on the intended pipeline:

```
Filament_Feeder_Meshbody.stl:
  decimate: 25836 -> 25724 tris; degenerate in=83 out=83 (all preserved)
  step_export(decimated): FAILED "83 degenerate triangle(s) cannot be exported"
```

So `decimate -> step_export` CANNOT export Filament_Feeder — 1 of the 3
reducible real fixtures. (Chair Tray and Part_Holder export fine: valid
solids, round-trip deltas 1.4e-13 / 4.3e-15, 0 fallbacks.)

## Structure of the 83 degeneracies (Filament_Feeder)

- ALL are **collinear-but-distinct** slivers (0 coincident-vertex): vertex b
  lies ON segment a-c, so the triangle is a zero-area "folded flat" flap.
  Example tri (2,3,4): edge lengths 1.556 + 4.444 = 6.000 (3 between 2 and 4).
- Clustered with consecutive vertex indices -> artifacts of a structured
  tessellation (grid cells that collapsed to zero area).
- **Geometrically inert:** dropping them changes signed volume by only
  -7.3e-11 (they contribute no area/volume).
- **Topologically load-bearing:** the mesh is watertight ONLY with them.
  Dropping all 83 opens 133 boundary edges (count 2 -> 1) -> NOT watertight.
  They cannot simply be deleted.

## Local topology (why they're stuck)

Degenerate tri (2,3,4), b=3 on segment (2,4):
- edge (2,3) <-> real tri 1 = (1,3,2)
- edge (3,4) <-> real tri 2 = (1,4,3)
- edge (2,4) [long] <-> real tri 9525 = (2,4,95)

Tris 1+2 share edge (1,3) and, since 3 is on segment (2,4), together tile
triangle (1,2,4). So the sliver is wedged along the REAL edge (2,4), and
vertex 3 is a degree-3 T-vertex. The sliver's edges are all shared with real
tris, so skipping the sliver leaves edges (2,3),(3,4),(2,4) as shell boundary
-> sewing can't close (NbFreeEdges gate rejects).

## Proposed fix (needs Dustin's sign-off — it's a policy + scope call)

**Sliver collapse** (removes collinear zero-area slivers while preserving
watertightness + volume): for sliver (a,b,c) with b on segment (a,c), merge
the two tris adjacent to the sliver's short edges and drop the sliver + vertex
b. In the analyzed case: merge tris (1,3,2)+(1,4,3) -> (1,2,4), drop sliver
(2,3,4) + vertex 3; edge (2,4) stays shared by (1,2,4) and (2,4,95) ->
watertight preserved, volume unchanged. I verified this locally preserves the
edge census.

Where it belongs (options):
- **(A) decimate engine preprocessing** — collapse slivers before patch
  grouping. Cleanest (engine's job is a clean reduced mesh) but REVERSES the
  phase-1 "preserve user data" stance. Needs its own tests + Dustin's OK.
- **(B) step_export preprocessing** — collapse slivers before face building.
  Keeps the engine's stance; export becomes able to handle real scans. Still
  a mesh-changing op needing tests.
- **(C) accept the limitation** — document "pipeline requires degeneracy-free
  input"; Filament_Feeder is a known non-exportable fixture.

General sliver collapse is a real mesh-cleanup algorithm (the Filament case is
the benign "two adjacent tris share a vertex" form, but the general case where
they don't is harder). Not a 5-line fix.

## Recommendation

Commit phase 2 as-is (its degenerate refusal is correct + documented; the
synthetic gate suite validates the general pipeline). Track degenerate cleanup
as a first-class follow-up — Dustin to pick A/B/C. Do NOT reverse the
engine's preserve-degeneracies stance unilaterally overnight.