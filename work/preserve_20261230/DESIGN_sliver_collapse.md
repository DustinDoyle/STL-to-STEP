# Option A design — sliver collapse in the decimate engine (2026-12-30)

Dustin's call: **option A** — `decimate_mesh` collapses zero-area *collinear
slivers* before patch grouping, so its output is clean for every downstream
consumer (notably `step_export`). This reverses the phase-1 "preserve input
degeneracies verbatim" stance **for collinear slivers only**; coincident-vertex
degeneracies are still preserved (see contract below).

## What a sliver is (and is not)

A *sliver* = a triangle whose 3 vertices are **pairwise distinct** but
**collinear** (cross-product norm <= AREA_EPS), with one vertex (the
**T-vertex**) lying on the segment between the other two (**endpoints**).
Example (Filament_Feeder): tri (2,3,4), edge lens 1.556 + 4.444 = 6.000, so
vertex 3 is the T-vertex on segment (2,4).

NOT a sliver (left verbatim, phase-1 contract preserved):
- coincident-vertex degeneracies, e.g. `[[0,0,1]]` or `V2[1]=V2[0]`
  (the cases `test_degenerate_gate_tolerates_input_artifacts` and
  `test_malformed_patch_left_untouched` rely on).
- slivers whose local topology does not match the clean pattern below ->
  skipped, kept verbatim (conservative).

## The collapse (locally verified watertight + volume preserving)

For sliver (endpoints e0,e1; T-vertex b on segment e0-e1):
1. T1 = the triangle adjacent across short edge (e0,b)  [the other than sliver]
2. T2 = the triangle adjacent across short edge (e1,b)
3. Require T1 and T2 share an edge (b,d) -> common apex vertex d (d not in
   {e0,e1,b}).
4. Require T-vertex b has **degree exactly 3** (edges (e0,b),(e1,b),(b,d);
   exactly 3 incident tris = sliver,T1,T2). Higher degree -> skip (removing b
   would dangle other tris).
5. Replace {sliver, T1, T2} with ONE triangle on vertices {e0,e1,d}; drop b.

Edge census: removed edges (e0,b),(e1,b),(b,d) each had count 2 and vanish
with their tris; surviving edges (e0,e1),(e1,d),(d,e0) keep count 2 ->
watertight preserved. Volume: the merged tri == union of T1+T2 (b collinear on
e0-e1), so signed volume is unchanged (Filament: -7.3e-11 total, inert).

## Orientation (CRITICAL - a flipped merged tri silently changes volume)

The merged triangle lies in the plane of T1/T2 (all coplanar: d + the
e0-e1 line). For a consistently-oriented mesh its normal must match T1's (and
T2's). Method: build candidate [e0,e1,d]; if dot(normal(cand), normal(T1)) < 0
use the reversed [e0,d,e1]. Requires normal(T1) non-degenerate (else skip).
Verified against the directed-edge derivation on a 2D fixture: merged =
[e0,e1,d] chosen to match T1 normal == the [a,d,c] cyclic form from the
Filament trace. Do NOT trust a fixed order - always orient against T1.

## Multi-sliver handling

Slivers may share tris/vertices. Collapse iteratively: each pass finds
currently-collapsible slivers whose {sliver,T1,T2,d} are unclaimed, collapses
them, rebuilds adjacency, repeats until a pass collapses nothing. One pass
collapses all non-conflicting slivers.

## Placement + contract

- New public `collapse_slivers(verts, tris) -> (verts, tris)` in decimate.py;
  `decimate_mesh` calls it as preprocessing (before `group_planar_patches`),
  gated by a new kwarg (default ON per Dustin). Unused T-vertices may remain
  in `verts`; `decimate_mesh`'s get_vid dedup drops them.
- `verify_invariants` unchanged: it still refuses only NEW degeneracies and
  gates watertight/volume. Collapse only REMOVES degeneracies, so
  n_degenerate_out <= n_degenerate_in always holds.
- stats gains `n_slivers_collapsed`.

## Test plan

- unit: collinear sliver on a closed surface collapses; watertight in/out;
  volume preserved; coincident-vertex degen untouched; degree>3 T-vertex
  skipped; chain/multi slivers; merged-tri orientation (volume sign).
- regression: full existing suite green.
- corpus: Filament_Feeder decimate -> 0 degenerate out; decimate->step_export
  now SUCCEEDS (the phase-2 blocker).