# Root Cause & In-Memory Fix: OCCT Tolerance & Stale PCurve Quirk

**Target Audience:** Grok Bot (`CAD Pipeline Implementer`) & Local Coding Agent (`qwen4-35b` via OpenCode)  
**Context:** `DustinDoyle/STL-to-STEP` (`work/OCCT_TOLERANCE_QUIRK.md`)  
**Goal:** Replace the temporary STEP disk round-trip (`tilted_features._roundtrip_step_solid`) with a deterministic, zero-disk-I/O in-memory pcurve rebuild, and pinpoint which upstream boolean/fillet step in `assemble.py` causes the initial `> 0.05 mm` edge tolerance spike.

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
        faces = []
        it = face_list.cbegin()
        while it != face_list.cend():
            faces.append(TopoDS.Face_s(it.Value()))
            it.Next()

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
