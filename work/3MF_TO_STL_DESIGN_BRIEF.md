# Design Brief: Robust `.3mf` to `.stl` Converter (`convert_3mf.py` & `stl_io.py` Integration)

## 1. Objective & Context

Build a deterministic, dependency-minimal `.3mf` to `.stl` converter in Python 3.12 that extracts clean, watertight, millimeter-scaled binary `.stl` meshes ready for analytic B-Rep reverse-engineering (`hinge.py` -> `reconstruct.py` / `assemble.py`) in `DustinDoyle/STL-to-STEP`.

* **Target Environment:** Python 3.12 virtualenv (`.venv/bin/python`) with `trimesh`, `numpy`, `scipy`, `cadquery==2.8.0`, and `OCP==7.9.3.1` already installed. Avoid adding heavy external C++ dependencies unless strictly necessary; rely on standard library (`zipfile`, `xml.etree.ElementTree`, `pathlib`, `argparse`, `json`) + `trimesh` + `numpy`.
* **Core Goal:** Turn messy, real-world `.3mf` files (from PrusaSlicer, Bambu Studio, OrcaSlicer, Printables/MakerWorld, and CAD exports) into isolated, valid, millimeter-normalized `.stl` files—stripping out slicer metadata volumes, negative parts, and non-geometric artifacts that would otherwise corrupt cylindrical/planar segmentation in `hinge.py`.

---

## 2. Core Functional Requirements (Must-Haves)

### A. Archive & XML Parsing
1. **ZIP Structure & Entry Discovery:**
   * Do not hardcode `3D/3dmodel.model`. Parse `[Content_Types].xml` and `_rels/.rels` to find the primary root model part (`application/vnd.ms-package.3dmanufacturing-3dmodel+xml`), falling back to `3D/3dmodel.model`.
2. **3MF Production Extension (`p:path`):**
   * Complex assemblies store geometry in external sub-models (e.g., `3D/Objects/object_1.model`) referenced via `p:path` attributes on `<component>` elements (`xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06"`). The loader must resolve cross-file object IDs seamlessly.
3. **Recursive Scene-Graph & Affine Transforms:**
   * Traverse `<build><item objectid="..." transform="..."/></build>` and nested `<object><components><component objectid="..." transform="..."/></components></object>`.
   * 3MF `transform` strings are 12 floats representing a 4 x 3 row-major affine matrix (`m00 m01 m02 m10 m11 m12 m20 m21 m22 m30 m31 m32`), where `(m30, m31, m32)` is translation. Convert properly to a 4 x 4 homogeneous matrix (column-vector convention: transpose the 3x3 linear block and place `(m30, m31, m32)` in the translation column) and compose parent-to-child transforms recursively.
4. **Unit Normalization:**
   * Read `<model unit="...">` on the root model (and verify sub-models). Valid 3MF units and exact conversion multipliers to **millimeters**:
     * `micron`: `0.001`
     * `millimeter` (default if omitted): `1.0`
     * `centimeter`: `10.0`
     * `inch`: `25.4`
     * `foot`: `304.8`
     * `meter`: `1000.0`

### B. Slicer-Specific Filtering (Critical for Real-World `.3mf` Files)
Project `.3mf` files saved by slicers contain non-part meshes that must be classified and filtered:

1. **PrusaSlicer (`Metadata/Slic3r_PE.config` & `Metadata/Slic3r_PE_model.config`):**
   * Parse object/volume metadata to identify `type` attributes:
     * `ModelPart` -> **Keep**
     * `NegativeVolume` -> **Flag / Optional Boolean Subtract** (never export as a positive solid)
     * `Modifier` (infill/layer-height modifier meshes) -> **Exclude**
     * `SupportBlocker` / `SupportEnforcer` -> **Exclude**
2. **Bambu Studio & OrcaSlicer (`Metadata/model_settings.config` & `Metadata/project_settings.config`):**
   * Parse XML `<object id="...">` and `<part id="..." subtype="...">`:
     * `normal_part` -> **Keep**
     * `negative_part` -> **Flag / Optional Boolean Subtract**
     * `modifier_part`, `support_blocker`, `support_enforcer` -> **Exclude**
   * Detect and exclude auto-generated wipe/prime towers if present in metadata or build plate items.
3. **3MF Core Object `type` Attribute:**
   * Check `<object id="..." type="...">` in the `.model` XML:
     * `model` (default) -> **Keep**
     * `support`, `solidsupport`, `surface`, `other` -> **Exclude** (unless `--include-non-model` flag is passed).

### C. Mesh Conditioning for Analytic B-Rep Fitting
Because `hinge.py` relies on vertex normals, face adjacency, and exact geometric residuals (`max_rel_resid`, `band_tol`), exported STLs must be clean:

1. **Vertex Deduplication (`merge_vertices`):** 3MF stores indexed vertices, which is superior to STL, *except* when sub-components touch or share seams. Merge duplicate vertices within a tight tolerance (`1e-8` mm) without collapsing fine bevels/fillets.
2. **Degenerate & Duplicate Face Removal:** Strip zero-area triangles and duplicate faces (`nondegenerate_faces`, `unique_faces`).
3. **Negative Determinant (Mirrored Transform) Detection:** If an instance transform has `det(M_3x3) < 0` (mirrored part on build plate), applying it inverts triangle winding. Automatically flip face winding (`faces[:, ::-1]`) when `det < 0`, then verify outward normals (`trimesh.repair.fix_winding` / `fix_normals`).
4. **Disconnected Component Splitting:** Split multi-body meshes (`mesh.split(only_watertight=False)`) into individual solid bodies when requested, naming outputs predictably (e.g., `<stem>__part01_<name>.stl`).

---

## 3. Quirks, Gotchas & Edge Cases (Agent Warnings)

* **Gotcha 1 — `trimesh.load(..., force='mesh')` Trap:**
  * *Why it fails:* Calling `force='mesh'` concatenates all build items—including PrusaSlicer/Bambu modifier boxes, support blockers, and negative volumes—into a single non-manifold triangle soup. It also discards per-object names and metadata IDs.
  * *Rule:* **Never** use `force='mesh'` on `.3mf` files. Always inspect the XML metadata first, load as a scene graph (`force='scene'`) or parse the XML + `trimesh` geometries explicitly so object IDs map 1-to-1 with slicer metadata.
* **Gotcha 2 — Negative Volumes (`NegativeVolume` / `negative_part`):**
  * *Why it fails:* Users frequently add cylindrical screw holes or cutouts directly inside PrusaSlicer/Bambu Studio using negative volume primitives. Simply dropping them leaves holes missing; exporting them as regular parts creates floating cylinders.
  * *Rule:* Default to excluding them with a clear CLI warning, **and** provide an `--apply-negatives` mode (using `trimesh.boolean.difference` via Manifold/Blender or OpenCascade `BRepAlgoAPI_Cut` if available in `.venv`) to subtract `negative_part` meshes from their parent `normal_part` before STL export.
* **Gotcha 3 — Build-Plate Positioning vs. Local Part Coordinates:**
  * *Why it fails:* Slicers apply Z-height offsets, auto-bed-leveling rotations, or arbitrary XY plate arrangements in `<build><item transform="...">`. A tilted part on a build plate breaks axis-aligned box detection in `planes.py` (`vol_tol` checks).
  * *Rule:* Support two transform modes:
    * `--preserve-world` (default): Applies full `<build>` + `<component>` transforms (respects assembly mating).
    * `--local-coords`: Applies internal `<component>` transforms (keeping multi-part sub-assemblies intact) while stripping the top-level `<build><item>` plate placement transform, or optionally re-aligns the largest planar face to Z=0.
* **Gotcha 4 — Curved Surfaces Exported at Ultra-Coarse Tessellation:**
  * *Why it matters for `STL-to-STEP`:* `hinge.py` uses `min_fam=50` by default and needs `min_fam=20` for coarse meshes. Include a diagnostic summary in the converter output (triangle count, bounding box in mm, watertight status, Euler characteristic `chi = V - E + F`, and estimated `min_fam` hint for `hinge.py`).
* **Gotcha 5 — Triangle Winding & `stl_io.py` Compatibility:**
  * *Context:* `STL-to-STEP` already has an orientation repair routine (`s-rule BFS` in `stl_io.py`). Ensure exported binary STLs already have consistent outward normals so `stl_io.py` passes cleanly without warnings, and verify that `stl_io.py` can invoke the `.3mf` extractor transparently when given a `.3mf` path.
* **Gotcha 6 — Floating-Point Precision in Binary STL:**
  * *Why it fails:* 3MF stores double-precision (`float64`) coordinates; binary STL truncates to 32-bit floats (`float32`). If a part sits far from the origin (e.g., `X = 50000 mm` from a CAD world-origin export), `float32` truncation introduces visible stair-stepping on cylinders.
  * *Rule:* Detect large origin offsets (> 1000 mm from `(0,0,0)`), warn the user, and offer a `--center` flag to shift the bounding-box center (or minimum Z corner) to the origin before `float32` STL serialization.

---

## 4. Nice-to-Have Features & Stretch Options

1. **Direct `stl_io.py` Hook (Seamless Pipeline Support):**
   * Update `stl_io.py` so `hinge.py my_part.3mf` works out-of-the-box without requiring a manual pre-conversion step, while keeping `convert_3mf.py` available as a standalone batch CLI.
2. **Manifest / Sidecar JSON Metadata Output (`--emit-manifest`):**
   * Output a `<part>.3mf.json` sidecar recording original 3MF units, object names, plate ID, skipped modifier counts, watertightness, volume (mm^3), Euler number, and applied transforms—matching the schema style of `fixtures/manifest.json` in `STL-to-STEP`.
3. **Plate Selection (`--plate N`):**
   * Bambu Studio / OrcaSlicer `.3mf` files support multiple build plates (`Metadata/plate_1.json`, `plate_2.json`, etc.). Allow filtering exports by build plate index.
4. **3MF Beam Lattice & Color/Material Stripping:**
   * Gracefully ignore or warn on 3MF Beam Lattice extensions (`xmlns:b="http://schemas.microsoft.com/3dmanufacturing/beamlattice/2017/02"`) and strip vertex/triangle color properties cleanly.
5. **Batch Directory Mode & Dry-Run Inspection (`--inspect`):**
   * `--inspect file.3mf` prints a clean tree of all objects, sub-components, slicer roles (`normal_part`, `modifier`, `negative_part`), triangle counts, dimensions, and watertightness without writing any files.

---

## 5. CLI & API Specification

### CLI Interface (`convert_3mf.py`)
```text
.venv/bin/python convert_3mf.py <input.3mf> [options]

Options:
  -o, --out-dir DIR        Output directory (default: same dir or inbox/)
  --inspect                Print scene tree, slicer part roles, and mesh stats only
  --split-bodies           Export each disconnected solid as a separate .stl (default: True)
  --merge-plate            Merge all valid printable parts on the plate into one .stl
  --plate INT              Filter by Bambu/Orca build plate number (1-indexed)
  --local-coords           Strip top-level build-plate placement transforms
  --center                 Center part near origin before float32 STL export
  --apply-negatives        Boolean-subtract slicer negative volumes from parent parts
  --include-modifiers      Include slicer modifiers/support blockers (default: False)
  --emit-manifest          Write JSON metadata report alongside exported STL(s)
  --strict-watertight      Exit non-zero if any exported solid is not watertight/manifold
```

### Python Module API (for `stl_io.py` integration)
```python
from pathlib import Path
import trimesh

def load_3mf_meshes(
    path: str | Path,
    *,
    split_bodies: bool = True,
    local_coords: bool = False,
    apply_negatives: bool = False,
    include_modifiers: bool = False,
) -> list[dict]:
    """
    Returns a list of dicts:
    {
        "name": str,
        "mesh": trimesh.Trimesh,   # Normalized to mm, validated normals
        "volume_mm3": float,
        "is_watertight": bool,
        "euler_number": int,
        "source_unit": str,
        "warnings": list[str],
    }
    """
```

---

## 6. Verification & Acceptance Criteria

Before considering the implementation complete, the agent must verify:

1. **Unit-Conversion Test:** Generate synthetic `.3mf` files in `inch`, `micron`, and `meter` units containing a 20 x 20 x 20 mm equivalent cube and verify exported STL bounding box is 20.000 x 20.000 x 20.000 mm.
2. **Mirrored Instance Test:** Verify an `<item>` with a negative-determinant transform (e.g., `scale = (-1, 1, 1)`) exports with positive volume and outward-facing normals (`mesh.is_volume == True`).
3. **Slicer Metadata Filtering Test:** Test against a mock PrusaSlicer/Bambu `.3mf` containing one `normal_part` cylinder, one `modifier` cube, and one `negative_part` hole; verify the modifier is excluded and `--apply-negatives` cuts the hole accurately.
4. **End-to-End `STL-to-STEP` Round-Trip:** Export one of the `fixtures/` STEP models (e.g., `filleted_box_all` or `cylinder`) to `.3mf`, convert it with `convert_3mf.py`, and run it through `hinge.py` -> `reconstruct.py` / `assemble.py` to confirm full volume agreement with `fixtures/manifest.json`.
