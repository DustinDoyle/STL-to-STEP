# angle_tests family — "most parts don't reconstruct": Root Cause & Fix

Date: 2027-01-01 · Branch: `angle_tests` (from `main@901e9b9`;
re-baselined 2027-01-01 onto `main@07a48e4` — see "Re-baseline" below)
Status: DIAGNOSIS + FIX (band-size rule implemented & verified; Level 3
Fillets Chamfers remains an open routing case — see "Level 3" below).
Dustin, overnight: "investigate/fix why most parts in
`fixtures/stl/angle_tests` fail reconstruction — parametrically, not via
triangle meshes."

## TL;DR

| Part | Tris | Before | After | Mechanism |
|---|---|---|---|---|
| Rectangular Pyramid | 6 | ✅ rc=0 | ✅ rc=0, dev 0.0000 | no shallow inter-region hinge → fallback always accepted |
| Pyramid with Line Top | 8 | ✅ rc=0 | ✅ rc=0, dev 0.0000 | same |
| Funny Pyramid Mirrored | 20 | ❌ rc=2 | ✅ rc=0, dev 0.0000 | **shallow-ridge gate** (fixed) |
| Funny Pyramid w/ Vertical Bottom | 16 | ❌ rc=2 | ✅ rc=0, dev 0.0000 | **shallow-ridge gate** (fixed) |
| Funny Pyramid Mirrored – Level 2 Flat Strait | 48 | ❌ rc=2 | ✅ rc=0, dev 0.0000 | **shallow-ridge gate** (fixed) |
| Short Trapazoid w/ Vertical Bottom | 20 | ❌ rc=2 | ✅ rc=0, dev 0.0000 | **shallow-ridge gate** (fixed) |
| Funny Pyramid Mirrored – Level 3 Fillets Chamfers | 860 | ❌ rc=4 | ❌ rc=4 | **routing** (open; not the gate) |
| Angle_Tent_12deg *(new, synthetic)* | 8 | — | ✅ rc=0, dev 0.0000 | regression fixture for the gate |
| Angle_Shallow_Truss *(new, synthetic)* | 16 | — | ✅ rc=0, dev 0.0000 | regression fixture for the gate |

All nine are watertight, genus-0, exact-planar solids. Six were declined by a
single heuristic; the fix is a **parametric B-Rep** change (the planar-polyhedron
fallback now builds exact solids from shallow-ridged planes) — no triangle-mesh
output anywhere. Level 3 fails for a different, upstream reason and is left open.

## Root cause — the shallow-ridge gate

`planar_polyhedra._build` groups coplanar triangles into planar regions, then
rejects the whole input if **any** two adjacent regions meet at a shallow angle:

```python
# OLD (rejected everything with a < 30° ridge)
sharp = np.cos(np.deg2rad(MIN_SHARP_ANGLE))   # 30°
for i in range(len(f)):
    for j in adj[i]:
        if labels[i] != labels[j] and np.dot(normals[i], normals[j]) > sharp:
            return None
```

The intent was to decline *tessellated curved surfaces* (a fine cylinder/cone is
just a chain of nearly-coplanar facets) rather than export them as facet soup.
But a **genuine low-complexity polyhedron** can also meet at shallow ridges:
Dustin's pyramids/trapezoids join exact planes with ~17.5° hinges (dihedral
percentile 17.5° on the 16-face part). The blanket rule could not tell the two
apart and declined all of them → `main.py` printed
`SUMMARY: 0 solids reconstructed ... NOTHING TO RECONSTRUCT` → exit 2.

### Proof the gate is the sole cause

Disabling it (`MIN_SHARP_ANGLE = 0.0`, diagnostic only, reverted) made all four
declined parts reconstruct at **0.000% volume error, 0.0000 mm deviation** —
i.e. the exact planes were already recoverable; only the gate stood in the way.

### The structural discriminator

Measured per part: planar-region count and the **largest shallow-connected
band** (regions joined by < 30° hinges, union-find; no depth cap):

| Input | regions | largest shallow band |
|---|---|---|
| Funny Pyramid Mirrored | 12 | 3 |
| Funny Pyramid w/ Vertical Bottom | 9 | 2 |
| Level 2 Flat Strait | 25 | 2 |
| Short Trapazoid | 10 | 2 |
| Pyramid with Line Top / Rectangular Pyramid | 5 | 1 |
| **cylinder 64-seg** | 66 | **64** |
| **cone 64-seg** | 65 | **64** |
| **sphere ico-3** | 1280 | **1280** |
| **cylinder 20-seg** | 22 | **20** |
| cylinder 12-seg | 14 | 4 (hinges ≈ 30°, borderline) |

A genuine polyhedron's shallow ridges stay in **small bands (≤ 3 here)**; a
tessellated smooth surface chains them into **one large band (≥ 20)**. A full
smooth ring below 30° needs ≥ 13 facets, so the separation is wide and stable.

## The fix — band-size rule (`planar_polyhedra.py`)

Replaced the per-hinge blanket rejection with a tessellation-signature check:

```python
MAX_SHALLOW_COMPONENT = 8

def _shallow_band_too_large(labels, adj, normals, sharp):
    # union-find over regions joined by shallow (< MIN_SHARP_ANGLE) hinges;
    # decline only when the largest band exceeds MAX_SHALLOW_COMPONENT.
    ...
    return max(sizes.values()) > MAX_SHALLOW_COMPONENT
```

Threshold rationale (`MAX_SHALLOW_COMPONENT = 8`):
- genuine `angle_tests` parts measure **≤ 3** → accepted (margin 5);
- a 12-segment cylinder (band 4, already accepted by the old code because its
  hinges sit at exactly 30°) stays accepted → **no behavior regression**;
- 20-/32-section cylinders and finer (band ≥ 20) stay declined → the existing
  `test_planar_fallback_rejects_open_and_curved_meshes` (32-seg cylinder) still
  passes, and fine tessellations are still not exported as facets.

This keeps the heuristic's original protection while accepting exact shallow
polyhedra — a parametric change (exact B-Rep planes/sewn shells), consistent
with the repo's B-Rep-not-mesh policy.

## Verification

- **9/9 fixtures** through `main.py <in> <out.step>`: 8 × rc=0 at 0.0000 mm
  deviation / 0.000% volume error; Level 3 still rc=4 (see below).
- **Old-vs-new:** with the fix stashed, `Angle_Tent_12deg`,
  `Angle_Shallow_Truss` and `Funny Pyramid Mirrored` all return
  `recover() is None` (rejected); with the fix, all reconstruct. The new
  fixtures are therefore valid regression tests.
- **Suite:** `tests/test_planar_polyhedra.py` + `tests/test_units.py` →
  **34 passed** (before adding the new tests), including the 32-seg cylinder
  rejection and both Tetris conversions.

## New tests (`tests/test_planar_polyhedra.py`)

- `test_shallow_ridge_polyhedra_accepted` — tent + truss fixtures reconstruct
  at analytic volumes (19,130.09 / 32,400.0 mm³).
- `test_angle_tests_parts_previously_declined_now_accepted` — Dustin's four
  previously-declined parts now yield valid manifold solids.
- `test_shallow_band_threshold_boundary` — `_shallow_band_too_large` is False at
  exactly `MAX_SHALLOW_COMPONENT`, True at +1 (pins the threshold).

## New fixtures (`fixtures/stl/angle_tests/`)

- **Angle_Tent_12deg.stl** — ridge tent, 100×60 base, 12° roof slopes; the two
  roof planes meet at a **24°** shallow hinge (the minimal accepted case).
  Watertight, genus 0, exact planes, volume 19,130.09 mm³ (½·60·30tan12°·100).
- **Angle_Shallow_Truss.stl** — non-convex extruded zigzag
  (0,0)-(30,8)-(60,2)-(90,8)-(120,0) × 60 mm; two convex ridge hinges (~26.2°)
  and one **concave** valley hinge (~22.6°), all shallow. Volume 32,400.0 mm³
  (shoelace 540 × 60). Exercises concave shallow hinges too.

Both are generated with the repo's own `stl_io.write_binary_stl`; the generator
is kept at `/home/dustin/cadrev-scratch/probe_scripts/make_angle_fixtures.py`.

## Level 3 — open routing case (NOT the gate)

`Funny Pyramid Mirrored - Level 3 Fillets Chamfers.stl` (860 tris) has a
**159-region** shallow band — real fillet/chamfer tessellation — so the fallback
correctly keeps declining it (band ≫ 8). Its rc=4 comes from **upstream
routing**, not the planar gate:

1. `choose_route` finds **1 cylinder patch** (a mis-fit fillet fragment,
   R=15, span 79.9°) + **203 plane patches** (190 non-axis-aligned).
2. The cylinder patch is built as a **33,981 mm³ sector solid**; the 203 planes
   become **"boxes in 0 solid(s)"** (the box template can't use non-axis-aligned
   planes) → output is **0.63% of the input volume** (5,412,370 mm³ in).
3. The pipeline logs `WARNING: unfilled volume ... possible missing
   flat-block/concave-fill region ... No additional fill applied` and the
   fidelity gate correctly FAILs (99.4% volume error) → rc=4.
4. `--skip-fillets --skip-chamfers` changes nothing. `sector_union.py` (option-c
   fill) fills gaps *between* prisms bounded by walls; here the missing volume is
   the **entire main body** of planes that never became prisms, so there is
   nothing for the fill to bound.

**Fix direction (future, parametric):** reconstruct the body from oblique
planar patches (build polyhedral/prismatic solids from arbitrary-plane regions,
not just axis-aligned boxes), or teach the fillet recognizer to merge the
fillet facets into proper cylinder/chamfer templates before routing. This is a
larger piece of work than the overnight gate fix; left documented and open.

## Files changed (this branch)

- `planar_polyhedra.py` — band-size rule (+51/−5).
- `tests/test_planar_polyhedra.py` — 3 new tests, `defaultdict` import.
- `fixtures/stl/angle_tests/` — Dustin's 7 parts + 2 new synthetic fixtures
  (80 KB total, committed as regression data).
- `work/ANGLE_TESTS_ROOT_CAUSE_20270101.md` — this document.

## Re-baseline onto Grok's new code (2027-01-01, `main@07a48e4`)

Grok pushed two production changes after `beb19e1`: **Stage F**
(`section_slabs.py` shared `seg_registry` + underside oblique wedge fill —
already in this branch via the `beb19e1` merge) and the
**fidelity-concave fix** (`fidelity.py`: UV face classification via
`BRepTopAdaptor_FClass2d` that drops/refines phantom triangles OCCT's
incremental mesher bridges across concave cutouts or inner wires;
`main@07a48e4`). `origin/main@07a48e4` was merged into `angle_tests`
(→ `bf0e74f`, clean) and **all 9 fixtures re-run on the merged state**:

| Result | Parts | Detail |
|---|---|---|
| ✅ rc=0, dev 0.0000 mm | 8 (all Dustin parts except Level 3 + both synthetics) | unchanged vs pre-Stage-F/pre-fidelity-fix baseline |
| ❌ rc=4 | Level 3 Fillets Chamfers | fidelity FAIL: vol error **99.372%**, deviation max **265.0891 mm** (limit 3.1349); output 33,981.02 mm³ = **0.63%** of input — same routing failure as documented above |

**The fidelity fix does not change any angle_tests outcome.** The eight
passing parts reconstruct at exact-analytic geometry (0.0000 mm deviation —
measurement-side changes cannot move them), and Level 3 fails on *volume*
error (99.372%), which is independent of the deviation-measurement path the
fidelity fix touches. The gate/fix analysis above stands unchanged on the
new baseline.

Side effect worth recording: the same fidelity fix **resolved the ST60
inbox regression signal** documented in `work/STATE.md` at `beb19e1`
(there, `cavities.recover`'s rescue solid measured dev 4.8086 mm → rc=4;
on `07a48e4` the identical rescue measures **0.8114 mm** < 0.8420 limit →
rc=0, vol err 0.026%). The 4.8086 mm was a phantom-triangle artifact of
the old fidelity measurement, not a geometry change — see STATE.md for the
full retraction.

Full suite on `bf0e74f`: **359 passed / 10 skipped / 0 failed**
(32:47, exit=0; log `cadrev-scratch/pytest_logs/
angle_tests_bf0e74f_full.log`) — the +2 vs `b59230e` (357/10) are
Grok's two new concave-U tests in `tests/test_fidelity_reasons.py`.