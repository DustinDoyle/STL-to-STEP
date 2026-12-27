# `.3mf` Integration Proposal & Architecture Notes for `STL-to-STEP`

**Target Codebase:** `DustinDoyle/STL-to-STEP`  
**Files Audited:** `stl_io.py` [cite: 2], `hinge.py` [cite: 1]  
**Companion Modules:** `convert_3mf.py`, `tests/test_3mf.py`  
**Audience:** Downstream coding agent auditing the full repo + `stl_to_step_gui.py` prior to applying patches.

---

## 1. Key Findings from `stl_io.py` & `hinge.py` Audit

Inspecting your actual `stl_io.py` [cite: 2] and `hinge.py` [cite: 1] revealed four critical architectural contracts that make `.3mf` integration **significantly cleaner and faster** than a naive OCCT `StlAPI_Reader` wrapper:

1. **The `BinaryMesh` Fast-Path Contract (`stl_io.py`):**
   * `stl_io.py` already bypasses slow per-triangle OpenCascade `BRep` face construction whenever possible via `try_load_binary_stl_arrays(path, dec, return_stats=True)` and `try_load_binary_mesh(path, dec)` -> `BinaryMesh` [cite: 2].
   * `hinge.py`'s `load_faces(path, dec)` calls `stl_io.try_load_binary_stl_arrays(path, dec)` first and only falls back to `stl_io.load_faces(path)` (OCCT `cq.Face` list) when `try_load_binary_stl_arrays` returns `None` [cite: 1].
   * **Implication:** If `stl_io.py` feeds conditioned `.3mf` triangle arrays directly into the same array-backed `BinaryMesh` / `(N, C, vids, vxyz)` pipeline—or serializes/buffers an in-memory binary STL stream—`.3mf` files get the **exact same vectorized speed, `BinaryMesh` interface, `mesh_stats()`, and `dec`-decimal vertex welding** as binary STLs, without touching `planes.py`, `reconstruct.py`, or `assemble.py`.

2. **Downstream Callers (`planes.py`, `reconstruct.py`, `assemble.py`) Rely on `stl_io` Helpers:**
   * Notice `BinaryMesh` docstring: *"Array-backed source mesh shared by assembly and reconstruction"* [cite: 2], plus `stl_io.is_stl(path)` and `stl_io.mesh_stats(faces, dec)` [cite: 2].
   * **Action for Next Agent:** Before editing `stl_io.py`, run `grep -rn "is_stl\|try_load_binary\|load_faces\|mesh_stats" .` across `planes.py`, `reconstruct.py`, `assemble.py`, `hybrid.py`, and `stl_to_step_gui.py`. Any caller branching on `stl_io.is_stl(path)` (for example, to set `solid = -1` on mesh plane patches vs. STEP solids, or to trigger mesh-volume divergence guards in `reconstruct.py`) must treat `.3mf` identically to `.stl`.

3. **Zero Changes Required in `hinge.py` (If Routed Through `stl_io.py`):**
   * `hinge.py` does **not** check file extensions itself—it delegates completely to `stl_io.try_load_binary_stl_arrays(path, dec)` and `stl_io.load_faces(path)` [cite: 1].
   * Updating `stl_io.py` automatically enables `.3mf` support in `hinge.py` CLI (`python hinge.py part.3mf ...`) with zero changes to `hinge.py`'s segmentation or circle-fitting logic [cite: 1].

4. **Multi-Body `.3mf` Assemblies vs. Single-Mesh Pipeline Assumption:**
   * `hinge.py` -> `planes.py` -> `assemble.py` expects a single mesh input path (`planes.py` splits disconnected components per solid, while `reconstruct.py` treats mesh inputs as `solid=-1`) [cite: 1, 2].
   * Real-world `.3mf` archives often contain **multiple distinct parts on a build plate** alongside slicer modifiers (`Modifier` / `modifier_part`) and negative volumes (`NegativeVolume` / `negative_part`).
   * Therefore:
     * **CLI / Batch / GUI workflows** should use `convert_3mf.load_3mf_meshes()` to split multi-body `.3mf` archives into individual `.stl` files (or let the user pick a specific part/plate in the GUI).
     * **Direct `stl_io` loading (`hinge.py part.3mf`)** should load printable parts, concatenate them (or select a single body if specified), emit clear warnings when multiple bodies or skipped modifiers exist, and feed the resulting triangles into the `BinaryMesh` array pipeline.

---

## 2. Proposed Changes to `stl_io.py`

### A. Add Mesh-Format Predicate (`is_mesh_file`) Alongside `is_stl`
Keep `is_stl(path)` intact for backwards compatibility with any caller checking specifically for `.stl`, and add `is_3mf(path)` + `is_mesh(path)`:

```python
def is_stl(path):
    return os.path.splitext(str(path))[1].lower() == ".stl"


def is_3mf(path):
    return os.path.splitext(str(path))[1].lower() == ".3mf"


def is_mesh(path):
    """True for triangle-mesh formats (.stl, .3mf) as opposed to B-Rep STEP."""
    return os.path.splitext(str(path))[1].lower() in {".stl", ".3mf"}
```

> **Agent Audit Note:** Check every call site of `stl_io.is_stl(` in `planes.py`, `reconstruct.py`, `assemble.py`, `cone_fit.py`, `feature_classify.py`, `hybrid.py`, and `stl_to_step_gui.py`. Anywhere `is_stl(path)` is used to distinguish "triangle mesh path" from "STEP B-Rep path" (e.g. `solid=-1` tagging or `try_load_binary_mesh`), switch that check to `stl_io.is_mesh(path)`.

---

### B. Extract Shared Array-Builder Helper from `try_load_binary_stl_arrays`
Currently, `try_load_binary_stl_arrays(path, dec=6, return_stats=False)` parses the 84-byte binary STL header and then runs vectorized normal calculation, degenerate filtering, 6-decimal welding (`_weld_arrays`), BFS orientation repair, signed-volume normalization, and `_array_stats` on `tris` (`(N, 3, 3)` `float64` array) [cite: 2].

Refactor the array-processing half of `try_load_binary_stl_arrays` into an internal helper `_arrays_from_triangles(tris, dec=6, return_stats=False)` so both binary `.stl` and `.3mf` share the **exact same welding, BFS orientation, and `BinaryMesh` statistics code**:

```python
def _tris_from_3mf(
    path,
    *,
    local_coords: bool = False,
    apply_negatives: bool = False,
    plate: int | None = None,
    merge_bodies: bool = True,
) -> np.ndarray | None:
    """Load conditioned millimeter triangles (N, 3, 3) float64 from a .3mf file."""
    from convert_3mf import load_3mf_meshes
    import trimesh

    parts = load_3mf_meshes(
        path,
        split_bodies=True,
        local_coords=local_coords,
        apply_negatives=apply_negatives,
        include_modifiers=False,
        plate=plate,
    )
    if not parts:
        return None

    for w in parts[0]["warnings"]:
        print(f"[3MF WARN] {w}", file=sys.stderr)

    if len(parts) > 1:
        names = ", ".join(f"[{i}] {p['name']}" for i, p in enumerate(parts))
        if merge_bodies:
            print(
                f"[3MF WARN] Archive contains {len(parts)} printable bodies ({names}); "
                "merging all printable bodies for pipeline ingestion. "
                "Use convert_3mf.py or the GUI part picker to isolate individual parts.",
                file=sys.stderr,
            )
            combined = trimesh.util.concatenate([p["mesh"] for p in parts])
            return np.asarray(combined.triangles, dtype=np.float64)
        return np.asarray(parts[0]["mesh"].triangles, dtype=np.float64)

    return np.asarray(parts[0]["mesh"].triangles, dtype=np.float64)
```

Then inside `try_load_binary_stl_arrays(path, dec=6, return_stats=False)` (or a unified `try_load_mesh_arrays` alias):

```python
def try_load_binary_stl_arrays(path, dec=6, return_stats=False):
    """Read a binary STL or .3mf directly into (N, C, vids, vxyz), as hinge.load_faces."""
    if is_3mf(path):
        tris = _tris_from_3mf(path)
        if tris is None or len(tris) == 0:
            return None
        return _arrays_from_triangles(tris, dec=dec, return_stats=return_stats, check_delicate=False)

    if not is_stl(path):
        return None
    # ... existing binary STL buffer unpacking -> tris (N, 3, 3) float64 ...
    return _arrays_from_triangles(tris, dec=dec, return_stats=return_stats, check_delicate=True)
```

---

### C. Update `load_faces(path)` & `mesh_stats(faces, dec=6)` Fallback Paths
In `stl_io.py`, ensure the non-fast-path fallbacks also recognize `.3mf` [cite: 2]:

```python
def load_faces(path):
    """Deterministic face list for a source file (STEP, STL, or 3MF)."""
    import cadquery as cq
    if is_3mf(path):
        import io
        tris = _tris_from_3mf(path)
        if tris is None:
            raise RuntimeError(f"No printable mesh geometry found in {path}")
        import trimesh
        m = trimesh.Trimesh(vertices=tris.reshape(-1, 3), faces=np.arange(len(tris) * 3).reshape(-1, 3), process=False)
        buf = io.BytesIO()
        m.export(buf, file_type="stl")
        # Write temp or use StlAPI_Reader if OCCT cq.Face objects are explicitly requested
        ...
    if is_stl(path):
        return orient_faces(read_faces(path))[0]
    return cq.importers.importStep(path).faces().vals()
```

And in `mesh_stats(faces, dec=6)` [cite: 2]:

```python
    if isinstance(faces, (str, os.PathLike)):
        mesh = try_load_binary_mesh(faces, dec)
        if mesh is not None and mesh.stats is not None:
            return dict(mesh.stats, edge_incidence_hist=dict(mesh.stats["edge_incidence_hist"]),
                        bbox=None if mesh.stats["bbox"] is None else list(mesh.stats["bbox"]))
        faces = read_faces(faces) if is_stl(faces) else load_faces(faces)
```
*(Because `try_load_binary_mesh` delegates to `try_load_binary_stl_arrays`, `.3mf` files will automatically hit the fast `mesh.stats` path here as well [cite: 2].)*

---

## 3. Design Notes & Gotchas for the GUI (`stl_to_step_gui.py`) & Repo Audit Agent

Since `stl_to_step_gui.py` is currently being updated and another agent will review the entire repo before applying patches, pass along these specific architectural notes:

### 1. GUI File Picker & Multi-Body `.3mf` UX (`stl_to_step_gui.py`)
* **File Dialog Filters:** Add `*.3mf` to the file open dialog alongside `*.stl` and `*.step;*.stp`.
* **Multi-Part / Multi-Plate `.3mf` Handling in GUI:**
  * Unlike an `.stl`, a `.3mf` dropped into the GUI may contain **multiple bodies** (e.g., an assembly on a build plate) or **multiple plates** (Bambu Studio / OrcaSlicer).
  * **Recommended GUI flow:** When a user selects a `.3mf` file, call `convert_3mf.load_3mf_meshes(path, split_bodies=True)` first:
    * If `len(parts) == 1`: Load directly into the pipeline (displaying `source_unit`, `is_watertight`, and `recommended_min_fam` in the GUI status panel).
    * If `len(parts) > 1`: Present a lightweight selection dialog or dropdown listing each body (`[01] Bracket_Body (1420 tris, watertight)`, `[02] Spare_Cap ...`) with options to **"Convert Selected Body"**, **"Batch-Convert All Bodies to Separate STEPs"**, or **"Merge Plate"**.
  * **GUI Toggles Worth Exposing for `.3mf`:**
    * `Strip build-plate placement (--local-coords)` — helpful when a slicer rotated/shifted a part on the bed and the user wants axis-aligned reconstruction.
    * `Subtract slicer negative volumes (--apply-negatives)` — cuts Bambu/Prusa negative-volume holes before running `hinge.py`.
    * `Auto-tune min_fam` — `convert_3mf` returns `recommended_min_fam` (`20` for `< 1500` triangles, `50` otherwise), matching `hinge.py`'s documented guidance for coarse meshes [cite: 1].

### 2. Precision & Welding Interaction (`float64` 3MF vs. `float32` Binary STL)
* Notice in `stl_io.py` (`_weld_arrays`): binary STLs cast vertices to `<f4` (`float32`) before `round(x, dec)` because binary STL on disk only has `float32` precision [cite: 2].
* 3MF files store `float64` coordinates in XML. However, `hinge.py`'s `CLUSTER_RESID_FLOOR = 1e-12` comment notes: *"Real circle data carries the float32 noise floor (~1e-8..1e-7 rel) and never approaches machine eps"* [cite: 1].
* **Important Check for Next Agent:** Test whether `float64` coordinates from a CAD-exported `.3mf` produce circle residuals below `CLUSTER_RESID_FLOOR = 1e-12` in `hinge.py`'s `split_circle_clusters()` [cite: 1]. If a clean CAD-exported `.3mf` cylinder fits to `~1e-15` rel-resid, `split_circle_clusters()` could falsely reject it as algebraically degenerate (`rel2 > CLUSTER_RESID_FLOOR`) [cite: 1]!
  * **Safeguard:** Either round `.3mf` vertices to `float32` (`tris.astype(np.float32).astype(np.float64)`) inside `_tris_from_3mf` to match the exact noise floor `hinge.py` expects, or verify `split_circle_clusters()` on `float64` CAD `.3mf` cylinders during fixture testing.

### 3. `dec` (Welding Decimal) & Large Coordinate Offsets
* `stl_io.py` welds topology at `dec=6` (`1e-6` mm) [cite: 2].
* If a `.3mf` comes from a CAD assembly far from `(0, 0, 0)` (e.g., `50,000 mm` away), `float32` truncation + `dec=6` welding can behave differently than parts centered near the origin. `convert_3mf.py` already emits a warning when `dist_from_origin > 1000.0` mm and supports `center=True`.

### 4. Repo-Wide Audit Checklist for the Next Agent
Before finalizing the patch across the codebase, the next agent should run these checks:
1. **`grep` for `.stl` / `is_stl` assumptions:** Verify `planes.py`, `reconstruct.py`, `assemble.py`, `hybrid.py`, and `stl_to_step_gui.py` do not hardcode `.endswith(".stl")` when checking for mesh inputs.
2. **Fixture Round-Trip Verification:** Add a test in `tests/test_3mf.py` (or `test_fixtures.py`) that converts `fixtures/cylinder__medium.stl` and `fixtures/filleted_box_all__medium.stl` into `.3mf` archives, runs `hinge.py` -> `reconstruct.py` / `assemble.py` directly on the `.3mf` paths, and confirms identical STEP volumes against `fixtures/manifest.json`.
3. **GUI Threading / Progress Hooks:** If `stl_to_step_gui.py` runs `hinge.py` / `reconstruct.py` / `assemble.py` in background worker threads or subprocesses, ensure `.3mf` warnings (`[3MF WARN] ...` on `stderr`) are surfaced cleanly in the GUI log pane rather than failing subprocess exit-code checks.
