# In-memory pcurve-heal: candidate sequence (synthetic-verified ONLY)

_2026-12-31. Status: **CANDIDATE — verified on the synthetic corrupted-box
fixture only, NOT on the real Chair Tray solid.** This is an option for the
deferred in-memory-heal proposal (`OCCT_TOLERANCE_FIX_HANDOFF.md` /
`pcurve_heal_proposal.py`, deferred per `OCCT_TOLERANCE_QUIRK.md` Findings), not
shipped behavior. Do not wire it into `tilted_features.py` without the
real-solid verification below._

## Why this is a candidate at all

The current proposal's rebuild (`RemovePCurve` -> `FixAddCurve3d` ->
`FixAddPCurve` -> `FixSameParameter`) is circular: `FixAddCurve3d` rebuilds
the 3D curve from the pcurves that were just removed, and `FixAddPCurve`
then fails. Its `ShapeFix_Shape` pass also cannot *lower* stored tolerance.
Two probe facts drive the candidate:

1. **`BRep_Builder.UpdateEdge(E, Tol)` only raises tolerance, never lowers
   it** (probed: 0.5 stays 0.5 when asked for 1e-6). In-place tolerance
   tightening must go through `ShapeFix_ShapeTolerance`.
2. **`ShapeFix_ShapeTolerance.SetTolerance` invalidates an unfixed solid**
   (the QUIRK doc's "What did not help" note) — but on a shape whose geometry
   was already made consistent by `ShapeFix_Shape`, it tightens tolerances
   safely. Ordering is the whole trick.

The candidate sequence is NOT in the Findings' list of failed variants (its
"No final ShapeFix_Shape" is the opposite failure), so it is genuinely
untried on the real solid.

## The sequence

1. For each edge with `BRep_Tool.Tolerance_s(edge) > tol_threshold`
   (skip degenerated): `ShapeBuild_Edge().RemovePCurve(edge, face)` on every
   incident face.
2. Re-project the exact 3D curve: `BRepLib.BuildPCurveForEdgeOnPlane_s(edge,
   face)` per face (no-op on non-planar faces; OCCT re-derives trims from the
   3D curve either way).
3. `ShapeFix_Shape(shape)` with `SetPrecision(target_precision)` +
   `Perform()` — restores validity, volume, and boolean behavior.
4. `ShapeFix_ShapeTolerance().SetTolerance(healed, target_precision)` —
   tightens every stored tolerance, now that the geometry is consistent.
5. Safety gate: accept only if `BRepCheck_Analyzer(healed).IsValid()` and
   `max_edge_tolerance(healed) < max_edge_tolerance(shape)`; else return the
   input.

## Synthetic result (corrupted rim box, the test fixture)

All seven assertions of `test_heal_bloated_pcurves_restores_tight_tolerance_and_cut`
pass: valid, 6 faces, **max_tol 0.21 -> 1e-4 (< 1e-3)**, Common = 4.292037
mm3 (~4.292 expected), Cut valid / 7 faces / 3995.708 mm3 (~3995.7 expected).
The no-op path (clean solid below threshold) returns the input unchanged.

## Why synthetic-passing is NOT sufficient (read the QUIRK Findings)

- **The real defect is different geometry.** The 20 loose edges
  (0.08..0.2084 mm) on the real Chair Tray solid are **CIRCLE edges shared by
  two CYLINDER faces**, flagged `SameParameter=True`. `BuildPCurveForEdgeOnPlane`
  is a **no-op on cylinder faces**, so on the real solid step 2 does nothing
  and tightening rests entirely on steps 3+4 (`ShapeFix_Shape` + `SetTolerance`)
  acting on circle-cylinder edges. That is **unverified**.
- **The fixture does not reproduce the bug.** Per the QUIRK Findings, the
  corrupted box comes out invalid with a wrong volume rather than "a small cut
  misses," and the unhealed cut is never checked. Passing the fixture therefore
  proves the mechanism works on a planar-face defect, not on the production one.
- **In-place mutation caveat.** Steps 1-2 mutate the input `TShape` in place
  (`RemovePCurve` / `BuildPCurveForEdgeOnPlane`); the step-5 safety gate can
  return an input that has *already been modified*. This is the same defect
  the Findings flag in the current proposal ("edits its input in place, even
  when it returns the original as 'rejected'"). A copy (`BRepBuilderAPI_Copy`)
  before healing would be needed before any adoption.

## Required verification before adoption

Run the candidate on the **captured pre-cut Chair Tray solid** (the same
capture used for the face diff in `OCCT_TOLERANCE_QUIRK.md` Findings) and
require: the 20 circle edges tighten (target < 0.05 mm, STEP round-trip gets
0.0006..0.018), the solid stays single/valid/manifold/tessellatable with
preserved Euler + face count, and the 3 mm rim step cut then produces the
clean 1 mm cylinder. Only then consider replacing
`tilted_features._roundtrip_step_solid` (keep the round-trip as last-resort
fallback, per the handoff doc's integration notes).

## Reproduce (synthetic)

```python
# /tmp/opencode scratch; regenerate with the venv python.
# Sequence under test (operates on the test module's _build_corrupted_rim_box):
from OCP.BRepLib import BRepLib
from OCP.ShapeBuild import ShapeBuild_Edge
from OCP.ShapeFix import ShapeFix_Shape, ShapeFix_ShapeTolerance
from OCP.TopExp import TopExp
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape
from OCP.TopoDS import TopoDS

def heal_candidate(shape, tol_threshold=0.05, target_precision=1e-4):
    m = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(shape, TopAbs_EDGE, TopAbs_FACE, m)
    sbe = ShapeBuild_Edge()
    n = 0
    for i in range(1, m.Extent() + 1):
        e = TopoDS.Edge_s(m.FindKey(i))
        if BRep_Tool.Degenerated_s(e) or BRep_Tool.Tolerance_s(e) <= tol_threshold:
            continue
        faces = [TopoDS.Face_s(f) for f in m.FindFromIndex(i)]
        for f in faces:
            sbe.RemovePCurve(e, f)
        for f in faces:
            try:
                BRepLib.BuildPCurveForEdgeOnPlane_s(e, f)
            except Exception:
                pass
        n += 1
    if n == 0:
        return shape
    fx = ShapeFix_Shape(shape)
    fx.SetPrecision(target_precision)
    fx.Perform()
    healed = fx.Shape()
    ShapeFix_ShapeTolerance().SetTolerance(healed, target_precision)
    from OCP.BRepCheck import BRepCheck_Analyzer
    if (BRepCheck_Analyzer(healed).IsValid()
            and max_edge_tolerance(healed) < max_edge_tolerance(shape)):
        return healed
    return shape
```

## Related unverified options (Dustin, 2026-12-31)

- `work/OCCT_TOLERANCE_FIX_HANDOFF.md` § "Gemini Followed up with more"
  (commit `ee266ed`) contains a second prototype,
  `heal_solid_in_memory_v2`: deep copy first, `ConvertToRevolution_s`,
  targeted `ShapeFix_Wire`, `ShapeFix_ShapeTolerance.LimitTolerance`,
  strict gates. Also **unverified on the real solid**; the trace doc
  agrees it does "not yet justify ... replacing the STEP translator with
  a proposed `ShapeFix_Wire` / pcurve pipeline".
- `work/OCCT_TOLERANCE_TRACE_20261231.md` (commit `17eba02`) localizes
  the **first** loose-tolerance source to `recover_pocket_floor_fillets()`
  fillet build #3 (floor index 2) — upstream of any pcurve heal, so a
  pcurve-level fix (this candidate or v2) treats the symptom, not the
  source. Its recommendation #4 applies to this candidate: test on a
  deep copy, require the full gate set, do not substitute based on
  synthetic evidence, keep the STEP fallback.

Probes that produced the facts above (regenerable scratch):
`/tmp/opencode/probe_heal2.py` (original-algorithm circularity),
`probe_updateedge.py` (UpdateEdge only raises), `probe_sft.py`
(SetTolerance on ShapeFix'd shape), `probe_final.py` (all seven assertions).
