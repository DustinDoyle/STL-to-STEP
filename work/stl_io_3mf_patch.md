# `stl_io.py` Integration Patch for Direct `.3mf` Support

This guide shows how to hook `convert_3mf.load_3mf_meshes()` directly into `stl_io.py` (and `hinge.py` if input extensions are checked there) so `.venv/bin/python hinge.py my_part.3mf` works out-of-the-box without manually converting to `.stl` first.

---

## 1. Helper Wrapper to Add to `stl_io.py`

Add the following import and helper function to `stl_io.py`. It transparently detects `.3mf` paths, runs `load_3mf_meshes()`, warns on multi-body assemblies, and returns a conditioned `trimesh.Trimesh` (or `(vertices, faces)` tuple depending on what your existing `stl_io.py` loader returns).

```python
from pathlib import Path
import sys
import numpy as np
import trimesh

from convert_3mf import load_3mf_meshes


def load_mesh_from_3mf(
    path: str | Path,
    *,
    part_index: int = 0,
    local_coords: bool = False,
    apply_negatives: bool = False,
) -> trimesh.Trimesh:
    """
    Load a conditioned millimeter-scale Trimesh from a .3mf archive.

    If the .3mf contains multiple disconnected printable bodies, selects `part_index`
    (default 0) and logs a warning listing all available bodies so the user can
    split them via `convert_3mf.py` if needed.
    """
    parts = load_3mf_meshes(
        path,
        split_bodies=True,
        local_coords=local_coords,
        apply_negatives=apply_negatives,
        include_modifiers=False,
    )
    if not parts:
        raise ValueError(f"No printable solid bodies found in .3mf archive: {path}")

    for w in parts[0]["warnings"]:
        print(f"[3MF WARN] {w}", file=sys.stderr)

    if len(parts) > 1:
        names = ", ".join(f"[{i}] {p['name']}" for i, p in enumerate(parts))
        print(
            f"[3MF WARN] Archive contains {len(parts)} bodies ({names}). "
            f"Using index {part_index} ({parts[part_index]['name']}). "
            "Run `convert_3mf.py` to export all bodies as separate .stl files.",
            file=sys.stderr,
        )

    if part_index < 0 or part_index >= len(parts):
        raise IndexError(f"part_index {part_index} out of range for {len(parts)} bodies in {path}")

    selected = parts[part_index]
    print(
        f"[3MF] Loaded '{selected['name']}' | tris={len(selected['mesh'].faces)} | "
        f"watertight={selected['is_watertight']} | suggested min_fam={selected['recommended_min_fam']}",
        file=sys.stderr,
    )
    return selected["mesh"]
```

---

## 2. Wiring Into Your Existing `stl_io.py` Entry Point

Inside `stl_io.py`, locate the primary mesh-loading function (typically `load_stl(path)` or `load_mesh(path)`):

```python
def load_stl(path: str | Path) -> trimesh.Trimesh:
    p = Path(path)
    if p.suffix.lower() == ".3mf":
        mesh = load_mesh_from_3mf(p)
        # Run your existing s-rule BFS orientation repair here if desired;
        # convert_3mf already enforces outward normals, so it will pass cleanly.
        return mesh

    # ... existing .stl loading and s-rule BFS orientation logic ...
```

*(Note: If `stl_io.py` returns `(vertices, faces)` NumPy arrays instead of a `trimesh.Trimesh` object, return `np.asarray(mesh.vertices, dtype=np.float64), np.asarray(mesh.faces, dtype=np.int64)` from the `.3mf` branch.)*

---

## 3. Check Extension Dispatch in `hinge.py`

In `hinge.py`, verify how input file extensions are routed between STEP and mesh loaders:

```python
ext = Path(input_path).suffix.lower()
if ext in {".step", ".stp"}:
    # existing STEP faceted loader
    ...
elif ext in {".stl", ".3mf"}:
    # route both .stl and .3mf through stl_io
    ...
else:
    raise ValueError(f"Unsupported input format: {ext}")
```

---

## 4. Quick Smoke Test After Applying

Once added, verify the direct pipeline hook with:

```bash
.venv/bin/python -c "import stl_io; m = stl_io.load_mesh_from_3mf('inbox/sample.3mf'); print(m.extents, m.is_watertight)"
.venv/bin/python hinge.py inbox/sample.3mf
```
