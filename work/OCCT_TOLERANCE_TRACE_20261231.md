# OCCT loose-edge tolerance trace (2026-12-31)

**Status:** first operation that creates a loose tolerance is identified on the Chair Tray reproduction. The geometric reason OCCT assigns it, and the best permanent repair, are still unknown.

## Result

A fresh end-to-end run of `fixtures/stl/Chair Tray.stl` at repository commit `ee266ed` was instrumented at `BRepFilletAPI_MakeFillet.__init__` / `.Build`. For each fillet, the trace measured the input and output shape's maximum edge tolerance and count of edges above 0.05 mm. It also recorded Python call frames for results above that threshold.

The first tolerance jump was:

| Fillet build | Caller | Input max / loose edges | Output max / loose edges | Detail |
|---|---|---:|---:|---|
| #1 | `recover_pocket_floor_fillets()` | 0.00000510 mm / 0 | 0.00000510 mm / 0 | floor index 0, radius 1.55 mm, 4 target edges |
| #2 | `recover_pocket_floor_fillets()` | 0.00000510 mm / 0 | 0.00000510 mm / 0 | floor index 1, radius 1.60 mm, 1 target edge |
| **#3** | **`recover_pocket_floor_fillets()`** | **0.00000510 mm / 0** | **0.16151851 mm / 18** | **floor index 2, radius 1.55 mm, 15 target edges** |

The call path for #3 was `assemble_component()` → `recover_tilted_and_floor_features()` → `recover_pocket_floor_fillets()` → `mk.Build()` (`tilted_features.py`, around line 674 at the traced revision). The next fillet build received a solid with the 0.16151851 mm tolerance, confirming this result was retained. Thus the pocket-floor fillet pass—not the later rim cut—is where this run first creates loose edges.

During the subsequent cap-rim recovery, a fillet build raised the maximum further to **0.20841098 mm** (36 edges above 0.05 mm); later accepted/retained states had that same maximum, with the loose-edge count reaching 40 and then 48 in intermediate builds. A later `Shape.cut` result still had max tolerance 0.20841098 mm. That is consistent with the previously observed pre-step-cut value (~0.2084 mm). The rim operation worsens/propagates the problem, but is not the first source.

The complete pipeline still finished successfully, and the per-loop quarter-cylinder step cut used the existing conditional STEP round-trip fallback. Therefore this trace establishes the first operation on this reproduction; it does **not** show that removing or changing that fillet alone fixes the final rim cut.

## How this was measured

- Used the repository's documented Python 3.12 / CadQuery 2.8.0 / OCP 7.9.3.1 environment.
- Ran the real `main.py` pipeline on the tracked Chair Tray STL, not a synthetic shape.
- Wrapped `BRepFilletAPI_MakeFillet` construction and `Build()` at runtime; measured edge tolerances on the exact input and output shapes without changing geometry.
- Logged callers for each result above 0.05 mm and confirmed later fillet inputs inherited the raised value.
- The temporary tracing script, clone, output STEP, and logs were removed after the run. No project source was modified for this experiment.

This is operation-level localization, not a root-cause diagnosis. The trace did not identify which edges were newly loose in each result, the incident faces, pcurve-to-3D-curve deviation, or whether the source is a particular corner/intersection in the 15-edge fillet group.

## Recommended next investigation

1. **Capture a reproducible BREP pair at the boundary.** In a local diagnostic run, save the exact shape immediately before and immediately after floor index 2's `MakeFillet` result is accepted. Keep these diagnostic artifacts local if repository policy requires it; the trace output alone is not enough to diagnose the individual edge geometry.
2. **Diff topology and geometry, not only maximum tolerance.** Match edges across the pair by curve type, length, center/endpoints, and adjacent face types. For new or changed edges record edge/vertex tolerances, `SameParameter`, 3D-curve and each incident face's pcurve ranges, and pcurve/3D deviation using available OCCT checks such as `ShapeAnalysis_Edge` / `BRepLib` checks. Record the adjacent faces and wire membership. This should distinguish a genuinely inaccurate fillet intersection from a stale or inconsistent pcurve and show whether the 18 edges are the same family as the 20 high-tolerance circular edges seen later.
3. **Run controlled operation ablations on the same captured input.** Re-run with only floor index 2 omitted, then with its 15 target edges partitioned into smaller groups (and, separately, with the first cap-rim operation omitted). Compare validity, volume/surface area, tolerance distribution, the final 3 mm step cut, and source-fit gates. This can narrow the responsible edge subset without guessing from the final solid. Treat these runs as diagnostics, not accepted behavior changes.
4. **Keep the STEP fallback while testing a repair.** Do not tighten tolerance numbers directly. Test any candidate repair on a deep copy and require valid single-solid topology, preserved Euler/face expectations, acceptable fit/volume, reduced tolerance, and successful quarter-cylinder cut. The earlier in-memory pcurve healer failed on the real Chair Tray solid, so it should not be substituted based on the synthetic test alone.

## Current handling recommendation

Retain the conditional STEP round-trip for now: it is gated behind a failed per-loop cut and loose tolerances, and is currently the only demonstrated route that recovers the real Chair Tray step cut. The new trace makes the floor fillet at index 2 the best place to focus the next diagnostic pass, but it does not yet justify changing that fillet or replacing the STEP translator with a proposed `ShapeFix_Wire` / pcurve pipeline. If a repair succeeds, compare its runtime and geometry against the established STEP path before making it the default.
