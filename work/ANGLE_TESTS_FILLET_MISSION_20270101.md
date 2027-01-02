# angle_tests fillet mission — Ez-Up Canopy Leg Support (trap part)

Date: 2027-01-01 · Branch: `angle_tests` · Fixture:
`fixtures/stl/angle_tests/Ez-Up Canopy Leg Support.stl`

Mission: the part exited **rc=0 with wrong geometry** (fidelity gate PASSed but
the reconstructed solid had 8 Y-axis cylinders instead of the true Z-axis
rounds/cones). Eliminate the rc=0/wrong-geometry failure mode, make the fix
generalized + parametric (B-Rep only), and verify by census — not by exit code
or gate alone. Companion diagnosis: `ANGLE_TESTS_ROOT_CAUSE_20270101.md`.

## TL;DR

| Stage | Symptom | Root cause | Fix |
|---|---|---|---|
| Axis ranking | Y(1) picked → 8 Y-axis cylinders | `_score_axis_fast` blind to 45° chamfer bands | band-aware scoring (merge `_find_chamfer_bands` edges) |
| Band rebuild | DraftAngle/loft/oblique all dead | wrong neutral profile; oblique ruled faces → BSPLINE (0-BSPLINE contract) | analytic boolean band build (PLANE/CYLINDER/CONE only) |
| Seam fuse | ~7e-07 sliver faces trip zero-area guard → build None | **build order**: bands built LAST, seam faces don't snap | flip order to bands FIRST (they register params slabs snap to) |

Result: rc=0, single valid watertight/manifold solid,
`{PLANE:160, CYLINDER:57, CONE:4}`, **all 57 cylinders on Z**, 0 BSPLINE,
volume error 0.085 %, deviation 0.706 mm < 1.322 limit, Euler 2=2.

## Ground truth (raw mesh frame x∈[0,34.5] y∈[0,34] z∈[0,260])

- Every z-slice is ONE non-convex loop, euler=2, no holes: outer rectangle +
  fixed inner C-box (opening on +x). Only the outer −x/±y walls chamfer; the
  inner box is static.
- z-structure levels `[0, 3, 6, 254, 257.538, 260]`:
  - collar z∈[0,3], area 677.6, with a **0.5 mm ledge at z=3**;
  - bottom chamfer band z∈[3,6], wide at the **bottom** (band_map wide_lo),
    ~44.94°;
  - waist z∈[6,254], area 355.0 (constant);
  - top chamfer band z∈[254,257.538], wide at the **top**, ~45.0°;
  - top slab z∈[257.538,260].
- True band volumes ≈ 1472.5 (bottom) / 1810.2 (top). `_band_mesh_volume`
  references 1467.5 / 1817.0.
- Corner radius changes across the band (R2@(2,2) → R4@(4.5,4.5)), so the
  corner centre/radius are **not** constant → no single revolve/draft works.

## Failure catalog

### F1 — wrong-axis cylinders (the reported bug)
**Symptom:** rc=0, fidelity PASS, but `recover_component` chose axis=1 (Y) and
produced 8 Y-axis cylinders.
**Root cause:** `_score_axis_fast(body, axis)` ranked axes by a plain score that
is blind to the 45° chamfer bands; the chamfer facets made Y look like an axis
of revolution.
**Fix:** band-aware scoring — inside `_score_axis_fast(body, axis, cones=None)`
merge `_find_chamfer_bands` edges into the level set before scoring. VERIFIED:
Z now ranks #1; end-to-end `recover_component` returns axis=2.

### F2 — DraftAngle is structurally dead here
**Why:** the neutral profile is wrong — the collar is not the chamfer start
(0.5 mm ledge at z=3) and the corner centre/radius change along the band
(R2@(2,2)→R4@(4.5,4.5)). A single draft/revolve cannot reproduce both walls and
corners.
**Decision:** abandon DraftAngle for this part; fall through to the analytic
build. DraftAngle remains first in the fallback chain for parts where it is
valid.

### F3 — LOFT / ThruSections dead for the wall chamfers
**Why:** the oblique ruled straight-edge faces come out as **BSPLINE**, which
the 0-BSPLINE contract hard-rejects (checks at section_slabs.py lines
808/992/1917/1958/2009). Any loft-based band build is unusable.
**Decision:** no loft; build the band from analytic primitives only.

### F4 — oblique-plane path dead end
**Why:** `_find_oblique_planes` min_area filter plus cone normals that don't
chain → returns None.
**Decision:** skip; the analytic band build subsumes it.

### F5 — analytic boolean band build (the validated solution)
Extrude the RAW mesh **wide-end** section into a `prism`, then cut:
- (a) 3 wall-wedge triangular prisms → PLANE chamfers;
- (b) 2 corner tools = (quadrant box − cone solid) → CONE corners.
Chamfered walls are identified by ray-cast-offset snapping against
`expected=(hi-lo)·tan(ang)` with tolerance [0.3Δ, 1.8Δ]; chamfered corners are
arcs whose BOTH adjacent segments are chamfered walls AND whose own arc
ray-casts snap. Wedge tool: ξ(z)=Δ−(Δ/h)(z−lo) (wide_lo) or Δ·(z−lo)/h; corner
cone apex z=hi+Rn·h/Δ (wide_lo) or lo−Rn·h/Δ, slope s=Δ/h, radius(z) reproduces
R1@waist→R4@wide. Wide-end sampling at ε=min(0.05,0.1h) (tol 0.015; tol 0.04
over-merges the wide profile, losing ~45 mm²). Validated standalone on both
bands (volumes, thin-slab cross-sections, 0-BSPLINE census, watertight).

### F6 — corner-tool P2 z-placement bug (found while porting)
**Symptom:** ported corner tool vol 605.738 vs probe 590.433; bbox z mismatch.
**Root cause:** `P2` left `p[axis]=0.0`, so the quadrant box sat at z∈[0,3.1]
instead of inside the band. **Fix:** `p[axis] = z0`. After the fix the port
reproduces the probe exactly (corner tool vol 589.9).

### F7 — seam slivers block the drafted build (this session's blocker)
**Symptom:** after `_fuse_shapes`+`_unify_same_domain`, horizontal PLANE
patches of area ~7e-07 sit exactly on the seam planes (z=3/6/254/257.538) and
trip the zero-area guard (`section_slabs.py` ~line 1794,
`if any(f.Area() < 1e-6 ...): return None`) → `_build_along_axis_drafted`
returns None even though the fuse is a single valid manifold solid.
**Diagnosis path:**
- Minimal band+waist fuse reproduced the needles; topology showed needle-shaped
  boolean scars (vertices ~0.0006 apart, ~0.21 long) at the band↔slab seam.
- Fuzzy-tolerance fuse was tried and **rejected**: tol 1e-5/1e-4/5e-4 left the
  needles; 1e-3 → 3 solids; 2e-3 → catastrophic (only the band survived).
- Canonicalization wiring (`_canonicalize_loop`/`_canonicalize_segments` on the
  band's wide/narrow loops + fitted narrow profile) did **not** change the
  slivers — the snaps weren't the source.
- **Actual root cause — build order.** `order` sorted the bands **LAST**
  (key `(1 if band else 0, -height)`), so the waist slab was built first and
  registered its profile; the band's narrow-end fit then failed to snap exactly
  onto the waist's slice, leaving near-coincident seam faces → boolean needles.
**Fix:** flip the sort key to `(0 if band else 1, -height)` so **bands build
FIRST** and register the seam parameters the slabs snap to. This matches the
documented intent. VERIFIED: min face area jumps from 6.99e-07 to 1.4e-4
(well above the 1e-6 guard), the fuse is clean, and the drafted build returns a
solid.

## Final architecture

`_build_along_axis_drafted(body, axis, bands, cones)`:
1. Detect levels; add band endpoints; build `band_map` (wide-side per band).
2. Extend adjacent narrower slabs across each band (`extend_lo`/`extend_hi`).
3. Build parts **bands first**, then slabs, sharing a loop/segment
   canonicalization registry so seam faces snap to identical parameters.
4. `_fuse_shapes` → require 1 valid manifold solid → optional `_cut_local_cones`
   → `_unify_same_domain` → zero-area guard.
Fallback order in `_build_drafted_band`: DraftAngle → analytic band build →
`_loft_band`. Analytic face carries the wide-end hole loops (hole cutters only
when NOT analytic).

## Verification (census, not just rc/gate)

- Probe #13 (`probe_ezup_patched.py`): Z ranks #1; drafted solid
  `{PLANE:160, CYLINDER:57, CONE:4}`; all 57 cylinder axes = (0,0,±1);
  compare passed, volume_error 0.00085, Euler 2=2; `recover_component` adopts
  it (axis=2, n_slabs=5).
- 3D bbox of recovered solid vs mesh: max |diff| = 0.11 mm; volume rel_err
  0.00085.
- Full pipeline `main.py`: additive route fails fidelity (14 sector prisms,
  1.7 % vol — known), filleted-assembly fallback wins → rc=0, solids=1,
  vol=94954.1989, fidelity PASS.
- Exported STEP census (`step_census.py`): solids=1,
  `{PLANE:160, CYLINDER:57, CONE:4}`, all cylinders Z-axis, 0 BSPLINE/BEZIER,
  4 CONE.
- Cross-section perimeters match within ~0.16 at z=1.5/4.5/130/255.75/258.75.

## Files changed

- `section_slabs.py` (committed with the failure-catalog doc): band-aware `_score_axis_fast`;
  `_find_chamfer_bands`; band helpers `_band_mesh_volume`, `_fit_band_profile`,
  `_band_ray_hit`, `_band_offset_profile`, `_band_joints`, `_band_wedge_tool`,
  `_band_corner_tool`, `_build_band_analytic`; `_build_drafted_band` fallback
  chain + `narrow_level`; `_build_along_axis_drafted` narrow_level computation,
  canonicalization wiring, **and the build-order flip**.

## Evidence / scratch

- Probes #10–#13 + logs: `/home/dustin/cadrev-scratch/mission_ezup_probe_20270101/`
  (`out/probe_ezup_patched.log`, `out/pipeline_ezup.step`,
  `out/probe13_drafted_z.step`, `out/probe13_recovered.step`).
- Debug tools promoted from ephemeral `/tmp/opencode/` to
  `/home/dustin/cadrev-scratch/mission_ezup_probe_20270101/scripts/`:
  `trace_drafted.py` (instrumented drafted build), `dbg_partsliver.py`
  (seam-needle topology), `bbox_check.py`, `step_census.py` (STEP face
  census), `e2e_band.py` (validated standalone band build),
  `cmp_corner.py`, `xsec_check2.py`.
- Full-suite run log: `out/regression_full2.log`.

## Open items

- Full regression suite: **359 passed / 10 skipped / 0 failed**
  (`out/regression_full2.log`, 2027-01-02; matches the pre-mission
  baseline counts — no regressions from the `section_slabs.py` changes).
- ~0.05 mm potential step at band wide ends (eps wide-end sampling vs `expected`
  offset) — cosmetic, within deviation tolerance; watch at seams if it recurs.