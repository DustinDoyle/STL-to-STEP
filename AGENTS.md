# Project Context & Rules (`~/cadrev`)
- **Environment:** Always run Python commands using the active virtual environment (`python` / `pytest` inside `.venv`).
- **Context Protection (CRITICAL):** NEVER read or print raw `.stl`, `.obj`, `.ply`, `.step`, or `.brep` files directly. Always inspect mesh topology, bounding boxes, normals, or face counts via short Python scripts (`trimesh` or `open3d`).
- **CAD Output:** When generating parametric models (`cadquery` or `build123d`), export clean `.step` files and validate watertightness/manifold status before finishing.
- **Coding Style:** Keep scripts modular—separate mesh loading/segmentation from parametric B-Rep reconstruction so files stay small and easy to debug.
- **Handoff:** Read `work/STATE.md` at session start (current status, key decisions, open items, gotchas). Update it and `git commit` at the end of any substantial work session.
