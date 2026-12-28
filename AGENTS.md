# Project Context \& Rules (`\~/cadrev`)

* **Environment:** Always run Python commands using the active virtual environment (`python` / `pytest` inside `.venv`).
* **Context Protection (CRITICAL):** NEVER read or print raw `.stl`, `.obj`, `.ply`, `.step`, or `.brep` files directly. Always inspect mesh topology, bounding boxes, normals, or face counts via short Python scripts (`trimesh` or `open3d`).
* **CAD Output:** When generating parametric models (`cadquery` or `build123d`), export clean `.step` files and validate watertightness/manifold status before finishing. Treat `.out` logs and JSON artifacts in `out/` as unverified until they pass a JSON parse/completeness check (no truncation, expected top-level keys, non-zero counts).
* **Coding Style:** Keep scripts modular—separate mesh loading/segmentation from parametric B-Rep reconstruction so files stay small and easy to debug.
* **Handoff:** At session start read `work/CURRENT_HANDOFF.md` — the canonical, always-current handoff (ground rules, verified baseline, gotchas, verification loops) — then `work/STATE.md` (current status, key decisions, open items, gotchas). Before ending a session or handing off artifacts, update `work/CURRENT_HANDOFF.md` (in place; dated `work/HANDOFF_*.md` files are historical snapshots) and `work/STATE.md`—explicitly separating verified handoff outputs from partial/diagnostic/truncated runs—and `git commit`.

