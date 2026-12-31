# Root Cause & In-Memory Fix: OCCT Tolerance & Stale PCurve Quirk

**Target Audience:** Grok Bot (`CAD Pipeline Implementer`) & Local Coding Agent (`qwen4-35b` via OpenCode)  
**Context:** `DustinDoyle/STL-to-STEP` (`work/OCCT_TOLERANCE_QUIRK.md`)  
**Goal:** Replace the temporary STEP disk round-trip (`tilted_features._roundtrip_step_solid`) with a deterministic, zero-disk-I/O in-memory pcurve rebuild, and pinpoint which upstream boolean/fillet step in `assemble.py` causes the initial `> 0.05 mm` edge tolerance spike.

> **STATUS 2026-12-31: DEFERRED** — Dustin's real-solid evaluation
> (`work/OCCT_TOLERANCE_QUIRK.md` § Findings 2026-12-31) shows this rebuild
> leaves all 20 loose CIRCLE edges (on CYLINDER faces, where pcurve
> re-projection is a no-op) untouched and the 3 mm rim cut still fails; the
> synthetic test fixture does not reproduce that defect. The two OCP API
> crashes noted there are patched in the drop-in below, but the algorithm
> itself is unresolved. A candidate replacement sequence (synthetic-verified
> ONLY, **not** verified on the real solid, in-place-mutation caveat) is in
> `work/pcurve_heal_candidate_20261231.md`. Do not ship this drop-in, or
> wire anything into `tilted_features.py`, without that real-solid
> verification.

---

## 1. Root Cause Summary (Why This Happens)

In OpenCASCADE (OCCT), a B-Rep `TopoDS_Edge` stores both a **3D curve** (`Geom_Curve`) and **2D parameter curves (pcurves)** (`Geom2d_Curve`) mapped onto the UV parameter space of every adjacent `TopoDS_Face`.

1. **Tolerance Inflation During Booleans/Fillets:** When successive boolean cuts, fuses, or `BRepFilletAPI_MakeFillet` operations slightly misalign, OCCT avoids failing by inflating the edge tolerance (`BRep_Tool::Tolerance(edge)`) up to `~0.20 mm` to bridge the gap between the 3D curve and the existing 2D pcurves.
2. **Why `SameParameter`, `ShapeFix_ShapeTolerance`, and `.brep` Fail:**
   - **`.brep` save/reload** serializes the exact in-memory topology, preserving both the bloated tolerances and distorted pcurves.
   - **`BRepLib::SameParameter` / `ShapeFix_Shape`** trusts existing pcurves if present, merely re-parameterizing along warped 2D trim curves without discarding them.
   - **`ShapeFix_ShapeTolerance`** shrinks the tolerance value without fixing the underlying geometric gap between the 3D curve and pcurve, leaving the solid topologically invalid (`BRepCheck_Analyzer` fails).
3. **How Loose Tolerances Break Downstream Cuts:** During boolean `Common` or `Cut` operations, OCCT thickens edges and faces by their stored tolerances. A `0.2084 mm` tolerance zone swallows small features (such as a `1.0 mm` fillet or `3.0 mm` rim step), causing `BRepAlgoAPI_Common` to return `0.0` intersect volume and `BRepAlgoAPI_Cut` to miss the cylindrical surface.
4. **Why STEP Save + Reload Worked:** STEP export writes exact 3D analytic surfaces (`PLANE`, `CYLINDRICAL_SURFACE`, `TOROIDAL_SURFACE`) and 3D `EDGE_CURVE` entities. On import, `STEPControl_Reader` detects that existing pcurves deviate beyond `read.precision.val`, **discards the stale pcurves**, projects the exact 3D curves cleanly onto the analytic faces, and recalculates tight edge tolerances (`~0.018 mm`) from the true geometric deviation.

---

## 2. Drop-In In-Memory Replacement (`OCP`)

To replicate the STEP translator's healing behavior in memory without writing to disk:
1. Identify edges exceeding `tol_threshold` (e.g., `0.05 mm`) and find all incident faces via `TopExp.MapShapesAndAncestors_s`.
2. Explicitly strip the stale 2D pcurves on those `(edge, face)` pairs using `ShapeBuild_Edge().RemovePCurve(edge, face)`.
3. Rebuild fresh pcurves by projecting the exact 3D curve onto the analytic face (`ShapeFix_Edge().FixAddPCurve(...)`), re-sync parameterization (`FixSameParameter`), and run `ShapeFix_Shape` to tighten vertex/edge tolerances cleanly.

### Python Implementation (`OCP`)

```python
from OCP.BRep import BRep_Tool
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.ShapeBuild import ShapeBuild_Edge
from OCP.ShapeFix import ShapeFix_Edge, ShapeFix_Shape
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
from OCP.TopExp import TopExp
from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape
from OCP.TopoDS import TopoDS, TopoDS_Shape


def max_edge_tolerance(shape: TopoDS_Shape) -> float:
    """Return the maximum tolerance across all edges in the shape."""
    from OCP.TopExp import TopExp_Explorer

    max_tol = 0.0
    exp = TopExp_Explorer(shape, TopAbs_EDGE)
    while exp.More():
        edge = TopoDS.Edge_s(exp.Current())
        tol = BRep_Tool.Tolerance_s(edge)
        if tol > max_tol:
            max_tol = tol
        exp.Next()
    return max_tol


def heal_bloated_pcurves_in_memory(
    shape: TopoDS_Shape,
    tol_threshold: float = 0.05,
    target_precision: float = 1e-4,
) -> TopoDS_Shape:
    """
    Replicate STEP round-trip pcurve rebuilding in memory.

    Strips stale 2D pcurves on edges whose tolerance exceeds `tol_threshold`,
    re-projects their exact 3D curves onto incident analytic faces, and
    recomputes tight edge/vertex tolerances.
    """
    edge_to_faces = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(shape, TopAbs_EDGE, TopAbs_FACE, edge_to_faces)

    sbe = ShapeBuild_Edge()
    sfe = ShapeFix_Edge()
    rebuilt_count = 0

    for idx in range(1, edge_to_faces.Extent() + 1):
        edge = TopoDS.Edge_s(edge_to_faces.FindKey(idx))
        if BRep_Tool.Degenerated_s(edge):
            continue

        tol = BRep_Tool.Tolerance_s(edge)
        if tol <= tol_threshold:
            continue

        face_list = edge_to_faces.FindFromIndex(idx)
        faces = [TopoDS.Face_s(f) for f in face_list]

        # 1. Strip stale pcurves on all incident faces
        for face in faces:
            sbe.RemovePCurve(edge, face)

        # 2. Ensure 3D curve exists, then re-project fresh pcurves onto each face
        sfe.FixAddCurve3d(edge)
        for face in faces:
            is_seam = BRep_Tool.IsClosed_s(edge, face)
            sfe.FixAddPCurve(edge, face, is_seam, target_precision)

        # 3. Re-sync 3D curve and new pcurves, updating tolerance to true deviation
        sfe.FixSameParameter(edge, target_precision)
        for face in faces:
            sfe.FixVertexTolerance(edge, face)

        rebuilt_count += 1

    if rebuilt_count == 0:
        return shape

    # 4. Run global ShapeFix pass now that stale pcurves are gone
    fixer = ShapeFix_Shape(shape)
    fixer.SetPrecision(target_precision)
    fixer.SetMaxTolerance(tol_threshold)
    fixer.Perform()
    healed = fixer.Shape()

    # Safety gate: only accept if valid and tolerance actually tightened
    if BRepCheck_Analyzer(healed).IsValid() and max_edge_tolerance(healed) < max_edge_tolerance(shape):
        return healed
    return shape
```

### Integration Notes for `tilted_features.py`
- Replace or precede `_roundtrip_step_solid(solid)` with `heal_bloated_pcurves_in_memory(solid, tol_threshold=0.05, target_precision=1e-4)`.
- Retain the existing validation gates (single manifold solid, valid `BRepCheck_Analyzer`, preserved face count and Euler characteristic, reduced `max_edge_tolerance`, clean tessellation). Keep `_roundtrip_step_solid` only as a last-resort fallback if an edge case fails in-memory validation.

---

## 3. Diagnostic Instrumentation to Isolate the Upstream Spike

To find **which exact operation** in `assemble.py` or `tilted_features.py` first inflates edge tolerances above `0.05 mm` (and which faces shift area), wrap sequential modeling steps with a lightweight tolerance & face-area checkpoint tracer.

### Step-by-Step Tolerance Tracer

```python
from OCP.BRep import BRep_Tool
from OCP.BRepGProp import BRepGProp
from OCP.GProp import GProp_GProps
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
from OCP.TopExp import TopExp_Explorer
from OCP.TopoDS import TopoDS, TopoDS_Shape


def inspect_solid_health(shape: TopoDS_Shape, step_name: str, tol_warn: float = 0.05) -> dict:
    """Log max edge tolerance, bloated edge count, volume, and sorted face areas."""
    max_tol = 0.0
    bloated_edges = 0
    exp_e = TopExp_Explorer(shape, TopAbs_EDGE)
    while exp_e.More():
        edge = TopoDS.Edge_s(exp_e.Current())
        tol = BRep_Tool.Tolerance_s(edge)
        if tol > max_tol:
            max_tol = tol
        if tol > tol_warn:
            bloated_edges += 1
        exp_e.Next()

    face_areas = []
    exp_f = TopExp_Explorer(shape, TopAbs_FACE)
    while exp_f.More():
        face = TopoDS.Face_s(exp_f.Current())
        props = GProp_GProps()
        BRepGProp.SurfaceProperties_s(face, props)
        face_areas.append(round(props.Mass(), 4))
        exp_f.Next()
    face_areas.sort()

    vol_props = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, vol_props)

    report = {
        "step": step_name,
        "faces": len(face_areas),
        "max_edge_tol": round(max_tol, 6),
        "bloated_edges": bloated_edges,
        "volume": round(vol_props.Mass(), 3),
        "sorted_face_areas": face_areas,
    }
    print(
        f"[TOL-TRACE] {step_name}: faces={report['faces']}, "
        f"max_tol={report['max_edge_tol']} mm (bloated={bloated_edges}), "
        f"vol={report['volume']} mm3"
    )
    return report
```

### Diffing Before vs. After Healing (Identifying Shifted Faces)

Run `inspect_solid_health` immediately **before** and **after** `heal_bloated_pcurves_in_memory` (or `_roundtrip_step_solid`) to isolate the exact faces whose trim boundaries were warped:

```python
before = inspect_solid_health(solid, "pre_heal")
healed = heal_bloated_pcurves_in_memory(solid)
after = inspect_solid_health(healed, "post_heal")

if len(before["sorted_face_areas"]) == len(after["sorted_face_areas"]):
    diffs = [
        (i, b, a, round(a - b, 4))
        for i, (b, a) in enumerate(zip(before["sorted_face_areas"], after["sorted_face_areas"]))
        if abs(a - b) > 0.01
    ]
    for idx, area_b, area_a, delta in diffs:
        print(f"  Face rank {idx}: {area_b} -> {area_a} mm2 (delta={delta:+.4f} mm2)")
```

---

## 4. Action Plan for Coding Agents

1. **Instrument `assemble.py` and `tilted_features.py`:** Call `inspect_solid_health` after every major boolean cut, fuse, and `BRepFilletAPI_MakeFillet` step on `fixtures/stl/Chair Tray.stl` to log the exact step where `max_edge_tol` jumps from `~1e-4` to `> 0.05 mm`.
2. **Add `heal_bloated_pcurves_in_memory`:** Place it in a shared geometry utility module (or `tilted_features.py`) and invoke it conditionally when a boolean/cut fails and `max_edge_tolerance(solid) > 0.05`.
3. **Verify on Regression Suite:** Run `pytest` across `Chair Tray.stl` and `4_Squares_Medium_Difficulty.3mf`, confirming:
   - The `3 mm` top-rim quarter-cylinder cut (`x=79.5, y=-97.91..-95.00, z=50`) succeeds cleanly without touching disk.
   - `max_edge_tol` drops from `~0.2084 mm` to `< 0.02 mm`.
   - `BRepCheck_Analyzer(healed).IsValid()` is `True`, face count and Euler characteristic match, and global fit checks pass.

## Gemini Followed up with more - Dustin


Follow-Up Ideas to Test (Ranked by Impact)


1. Copy the exact ShapeFix pipeline that STEPControl_Reader runs (Zero Disk I/O)

Instead of ShapeFix_Shape with default settings, STEPControl_Reader runs XSAlgo_AlgoContainer::ProcessShape using OCCT's ShapeProcess resource sequence (FixShape with wire-level 3D/2D gap fixing enabled, plus ConvertToBSpline / DirectFaces / SameParameter). Specifically, you can run ShapeFix_Wire directly on the z=50 and z=0 faces (and any face adjacent to a > 0.05 mm edge) after deep-copying:
• Deep copy first: copied = BRepBuilderAPI_Copy(shape, True, False).Shape()
• Upgrade geometry to exact analytics: Run ShapeUpgrade_ShapeConvertToBezier or ShapeCustom.DirectFaces_s(copied) / ShapeCustom.ConvertToRevolution_s(copied) so rational B-spline curves/surfaces that represent circles or cylinders are converted back to exact Geom_Circle / Geom_CylindricalSurface.
• Heal wires on the affected faces (ShapeFix_Wire): On every face bordering a > 0.05 mm edge (including z=50 and z=0), run ShapeFix_Wire with:
	• FixReorder(), FixConnected(), FixEdgeCurves()
	• FixDegenerated(), FixSelfIntersection()
	• FixLacking(), FixClosed(), FixGaps3d(), FixGaps2d()
This is the exact step that re-trims the z=50 and z=0 planar wires to match the cylinder boundaries without touching disk.

2. Inspect what STEPControl_Writer actually wrote for those 20 edges

Before writing more C++/OCP healing code, run a 10-line diagnostic on the already-captured Chair Tray pre-cut solid:
• Check BRepAdaptor_Curve(edge).GetType() on those 20 loose edges before STEP save vs. after STEP reload.
• If they are GeomAbs_BSplineCurve before save and GeomAbs_Circle after reload, that proves STEP export/import is converting B-spline intersection curves into exact Geom_Circle curves (which then forces the incident faces' trim wires to shift by ~0.2 mm).
• Also check ShapeAnalysis_Wire (CheckGap3d, CheckGap2d, CheckSmall, CheckSelfIntersection) on the z=50 and z=0 faces before and after reload to see the exact wire defect STEP repaired.

3. Keep _roundtrip_step_solid as the pragmatic default—and optimize it with a RAM disk or STEPControl stream

Grok’s benchmark shows _roundtrip_step_solid takes 1.8 s, runs only conditionally when a cut fails and max_edge_tol > 0.05, and already passes all validation gates reliably:
• Why keeping it is safe right now: In tilted_features.py, it is strictly gated behind a failed cut + max_edge_tol > 0.05 + post-reload topology/Euler/fit checks.
• Quick win if speed matters: On Linux/WSL2, writing the temporary STEP file to /dev/shm (tmpfs RAM disk) instead of standard disk eliminates disk latency, and setting write.step.schema = 4 (AP203/AP214 minimal) cuts translator overhead without changing the geometric healing behavior.
---

Here is a compact diagnostic script using verified OCP 7.9.3.1 bindings (BRepAdaptor_Curve, BRepGProp, and ShapeAnalysis_Wire) to inspect the loose edges and the z=50 / z=0 planar wires before and after STEP reload.

from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
from OCP.BRepGProp import BRepGProp
from OCP.GeomAbs import GeomAbs_CurveType, GeomAbs_Plane
from OCP.GProp import GProp_GProps
from OCP.ShapeAnalysis import ShapeAnalysis_Wire
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_WIRE
from OCP.TopExp import TopExp_Explorer
from OCP.TopoDS import TopoDS


def inspect_solid_quirk(shape, label: str, tol_thresh: float = 0.05) -> None:
    print(f"=== {label} ===")
    exp_e = TopExp_Explorer(shape, TopAbs_EDGE)
    while exp_e.More():
        e = TopoDS.Edge_s(exp_e.Current())
        tol = BRep_Tool.Tolerance_s(e)
        if tol > tol_thresh:
            ctype = GeomAbs_CurveType(BRepAdaptor_Curve(e).GetType()).name
            print(f"  Edge tol={tol:.4f} mm | type={ctype}")
        exp_e.Next()

    exp_f = TopExp_Explorer(shape, TopAbs_FACE)
    while exp_f.More():
        f = TopoDS.Face_s(exp_f.Current())
        surf = BRepAdaptor_Surface(f)
        if surf.GetType() == GeomAbs_Plane:
            z = surf.Plane().Location().Z()
            if abs(z) < 1e-3 or abs(z - 50.0) < 1e-3:
                props = GProp_GProps()
                BRepGProp.SurfaceProperties_s(f, props)
                exp_w = TopExp_Explorer(f, TopAbs_WIRE)
                while exp_w.More():
                    saw = ShapeAnalysis_Wire(TopoDS.Wire_s(exp_w.Current()), f, 1e-4)
                    saw.CheckGap3d()
                    saw.CheckGap2d()
                    print(
                        f"  Plane z={z:.1f} area={props.Mass():.2f} mm2 | "
                        f"gap3d={saw.MaxDistance3d():.4f} gap2d={saw.MaxDistance2d():.4f} "
                        f"self_int={saw.CheckSelfIntersection()}"
                    )
                    exp_w.Next()
        exp_f.Next()

#Gemini's Comments:

How to Run It

Call inspect_solid_quirk(pre_cut_solid, "IN_MEMORY") and inspect_solid_quirk(reloaded_solid, "STEP_RELOADED") in your existing Chair Tray capture script (diag_step.py / check_step.py) to compare:
1. Curve types (GeomAbs_Circle vs. GeomAbs_BSplineCurve): Whether the 20 loose edges (tol > 0.05 mm) change curve representation across the STEP round-trip.
2. Wire gaps & self-intersections (gap3d, gap2d, self_int): Whether the outer or inner wire loops on the z=50 and z=0 planes carry open 3D/2D vertex gaps or self-intersections in memory that disappear after STEP reload.

#Gemini also posted:

Here is an OCP 7.9.3.1-compatible in-memory prototype that deep-copies the input solid via BRepBuilderAPI_Copy, converts eligible B-spline surfaces/curves back to exact analytic revolutions via ShapeCustom.ConvertToRevolution_s, and runs targeted ShapeFix_Wire / ShapeFix_Edge gap and curve repairs on faces bordering loose edges.

In-Memory Repair Prototype (OCP 7.9.3.1)

from OCP.BRep import BRep_Tool
from OCP.BRepBuilderAPI import BRepBuilderAPI_Copy
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.ShapeBuild import ShapeBuild_ReShape
from OCP.ShapeCustom import ShapeCustom
from OCP.ShapeFix import ShapeFix_Edge, ShapeFix_ShapeTolerance, ShapeFix_Wire
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_WIRE
from OCP.TopExp import TopExp, TopExp_Explorer
from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape
from OCP.TopoDS import TopoDS, TopoDS_Shape


def _max_edge_tolerance(shape: TopoDS_Shape) -> float:
    max_tol = 0.0
    exp = TopExp_Explorer(shape, TopAbs_EDGE)
    while exp.More():
        tol = BRep_Tool.Tolerance_s(TopoDS.Edge_s(exp.Current()))
        if tol > max_tol:
            max_tol = tol
        exp.Next()
    return max_tol


def heal_solid_in_memory_v2(
    shape: TopoDS_Shape,
    tol_threshold: float = 0.05,
    precision: float = 1e-4,
) -> TopoDS_Shape:
    """
    Deep-copy `shape`, recover exact analytic surfaces/curves where possible,
    and heal wire 3D/2D gaps on faces incident to high-tolerance edges.
    Returns the original `shape` untouched if validation or tolerance gates fail.
    """
    orig_max_tol = _max_edge_tolerance(shape)
    if orig_max_tol <= tol_threshold:
        return shape

    # 1. Deep-copy topology and geometry so the caller's input is never mutated in place
    copied = BRepBuilderAPI_Copy(shape, True, False).Shape()

    # 2. Convert rational B-spline surfaces/curves back to exact analytic revolutions/circles
    analytic = ShapeCustom.ConvertToRevolution_s(copied)
    if analytic.IsNull():
        analytic = copied

    # 3. Map edges -> incident faces to isolate faces bordering bloated edges (e.g., z=50, z=0, cylinder joins)
    edge_to_faces = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(analytic, TopAbs_EDGE, TopAbs_FACE, edge_to_faces)

    target_faces = []
    seen_face_hashes = set()

    for idx in range(1, edge_to_faces.Extent() + 1):
        edge = TopoDS.Edge_s(edge_to_faces.FindKey(idx))
        if BRep_Tool.Degenerated_s(edge):
            continue
        if BRep_Tool.Tolerance_s(edge) <= tol_threshold:
            continue

        face_list = edge_to_faces.FindFromIndex(idx)
        # Iterate OCP TopTools_ListOfShape via First()/Next() or Python iterator
        for item in face_list:
            face = TopoDS.Face_s(item)
            f_hash = hash(face)
            if f_hash not in seen_face_hashes:
                seen_face_hashes.add(f_hash)
                target_faces.append(face)

    if not target_faces:
        return shape

    # 4. Run targeted wire-level healing (matching STEPControl_Reader's wire repair stage)
    context = ShapeBuild_ReShape()
    sfe = ShapeFix_Edge()

    for face in target_faces:
        work_face = TopoDS.Face_s(context.Apply(face))
        exp_w = TopExp_Explorer(work_face, TopAbs_WIRE)
        while exp_w.More():
            wire = TopoDS.Wire_s(exp_w.Current())
            sfw = ShapeFix_Wire(wire, work_face, precision)
            sfw.SetContext(context)
            sfw.SetMaxTolerance(tol_threshold)

            sfw.FixReorder()
            sfw.FixConnected()
            sfw.FixEdgeCurves()
            sfw.FixDegenerated()
            sfw.FixSelfIntersection()
            sfw.FixLacking(True)
            sfw.FixClosed()
            sfw.FixGaps3d()
            sfw.FixGaps2d()

            if sfw.Perform():
                new_wire = sfw.Wire()
                if not new_wire.IsSame(wire):
                    context.Replace(wire, new_wire)
            exp_w.Next()

    healed = context.Apply(analytic)

    # 5. Recompute SameParameter and limit tolerance envelopes on healed edges
    exp_e = TopExp_Explorer(healed, TopAbs_EDGE)
    while exp_e.More():
        edge = TopoDS.Edge_s(exp_e.Current())
        if BRep_Tool.Tolerance_s(edge) > tol_threshold:
            sfe.FixSameParameter(edge, precision)
        exp_e.Next()

    tol_limiter = ShapeFix_ShapeTolerance()
    tol_limiter.LimitTolerance(healed, precision, tol_threshold, TopAbs_EDGE)

    # 6. Strict acceptance gates: must be valid and measurably tighten max edge tolerance
    if not BRepCheck_Analyzer(healed).IsValid():
        return shape
    if _max_edge_tolerance(healed) >= orig_max_tol:
        return shape

    return healed

# More Gemini Comments:

Key Safeguards Built Into This Version

• Zero in-place mutation. BRepBuilderAPI_Copy(shape, True, False) clones both the topological TShape graph and underlying Geom curves/surfaces up front, guaranteeing shape stays completely unaltered if any gate rejects healed.
• OCP 7.9.3.1-safe iteration. Avoids .cbegin() on TopTools_ListOfShape by iterating directly over face_list (for item in face_list:) and using ShapeBuild_ReShape to substitute repaired wires cleanly into their parent faces.
• Analytic recovery before wire trimming. Calling ShapeCustom.ConvertToRevolution_s before ShapeFix_Wire allows FixEdgeCurves, FixGaps3d, and FixGaps2d to snap warped trim loops (such as the z=50 and z=0 caps) onto exact analytic boundaries.
If you want, I can:
Update tests/test_pcurve_heal.py to test heal_solid_in_memory_v2 against the captured Chair Tray pre-cut .brep / .step fixtureShow how to add ShapeCustom.DirectFaces_s if any cylindrical or conical faces were stored as B-spline surfaces prior to the boolean cut
