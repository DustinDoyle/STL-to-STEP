# OCCT in-memory vs saved-STEP tolerance quirk

_Recorded 2026-12-31 after `9362f5c`. Status: **mitigated, not understood.**_

## Observations

Seen on Chair Tray (`fixtures/stl/Chair Tray.stl`), on the solid built just
before the per-loop pass cuts the 3 mm top-rim step at x=79.5,
y=-97.91..-95.00, z=50:

| Property | In memory | After STEP save + reload |
|---|---|---|
| Faces / face types | 168, same types | 168, same types |
| Max edge tolerance | 0.2084 mm | 0.0184 mm |
| Volume (`BRepGProp`) | 759329.82 mm3 | 759117.48 mm3 (-212.35) |
| Surface area | 200478.40 mm2 | 200163.69 mm2 (-314.7) |
| Quarter-cylinder step tool: `intersect` volume | 0.0 | 0.688 mm3 (expected about 0.688) |
| Same tool: `cut` result | planar faces, no cylinder | clean 1 mm cylinder |

- Tighter integration precision (eps 1e-6 / 1e-4) does not close the volume gap,
  so it is not an integration error.
- Sorted per-face areas differ by up to about 190 mm2 between the two solids,
  so some trimmed face boundaries or pcurves are rebuilt by the STEP
  translation. **Exactly which faces has not been identified.**

## What did not help

- Tightening tolerances directly (ShapeFix_ShapeTolerance limit / set) made the
  solid invalid.
- A native BREP save + reload kept the loose tolerances and the volume gap.
- Fuzzy booleans (1e-5..1e-3), outward tool pads (0.01..0.2 mm), ShapeFix
  (precision up to 0.05), UnifySameDomain and SameParameter did not make the
  in-memory cut work.

Only a STEP save + reload gave a valid solid with tighter tolerances.

## Related but distinct: 4_Squares regression

In `fixtures/3mf/4_Squares_Medium_Difficulty.3mf` (see
`work/regression_bf4f4da_20261230/REGRESSION_DOSSIER.md`), OCC `Common`
returned an empty result when tool faces sat about 0.03 mm off the base faces,
so an "already recovered" intersect guard wrongly skipped a real fillet. The
cut itself worked. Cut-and-verify alone fixed it; no save + reload was involved.

## Current mitigation (`9362f5c`)

1. **Cut-and-verify:** intersect-volume gates in `assemble.py` (deferred cap
   fillets) and `tilted_features.py` (straight-edge rim fallback, per-loop
   quarter-cylinder cut, torus bridge, tilted-line bridge) now do the cut and
   check the result (material removed or face count changed, one valid
   manifold solid that tessellates, plus the existing Euler and fit gates).
2. **Conditional STEP save + reload** (`tilted_features._roundtrip_step_solid`):
   used only in the per-loop pass, when a cut fails and the solid's max edge
   tolerance is above 0.05 mm. The reloaded solid must stay single, valid,
   manifold and tessellatable, keep its Euler characteristic and face count,
   and actually have tighter tolerance; otherwise the original is kept. The
   retried cut must pass the same gates.
3. **Like-for-like comparison:** when the reload was used, the final global-fit
   check also compares against a reloaded copy of the previous solid
   (comparison only).

This relies on a side effect of the STEP translator, not on documented OCCT
behavior. It could change with an OCCT or cadquery upgrade.

## Follow-up items

- [ ] **Investigate which face boundaries are rebuilt.** Diff the in-memory and
      reloaded solids face by face (area, wire/edge count, per-edge tolerance,
      pcurve vs 3D-curve deviation via `BRepLib::CheckSameRange` /
      `ShapeAnalysis_Edge`) and find which upstream operation (cut, fuse,
      fillet) first leaves the 0.2 mm tolerances.
- [ ] Once known, try a targeted in-memory repair (for example rebuilding
      pcurves only on those edges with `BRepLib::BuildPCurveForEdgeOnPlane` /
      `ShapeFix_Edge`) that could replace the STEP save + reload.
- [ ] Find out whether the reported in-memory volume (and so volume-based
      gates elsewhere) is trustworthy when edge tolerances are loose.
- [ ] Recheck this note after any OCCT / cadquery version change.

Diagnostic scripts from the original investigation (box-local, not in repo):
`/workspace/gr31-logs/diag_vol.py`, `diag_step.py`, `check_step.py`.
