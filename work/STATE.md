# STATE.md — handoff document

_Last updated: 2026-12-24 (end of STL-support session)._

**Session protocol:** the agent working on this project should read this file at
session start, and update it (then `git commit`) at the end of any substantial
work session. Keep sections short; move detail here, not into chat history.

---

## 1. Project goal

Mesh → parametric pipeline: segment STEP/STL inputs into primitive patches
(JSON), then reconstruct clean analytic B-Rep (boxes, cylinders, sectors) with
watertightness/manifold/volume validation. Ultimate goal: mesh files in,
parametric CAD files out. Triangle-count reduction without detail loss is the
accepted intermediate step.

## 2. How to run

- Always use the venv: `.venv/bin/python` (never system python). Available:
  pytest 9.2.0, trimesh 5.2.6, scipy, cadquery 2.8.0 / OCP 7.9.3.1 (no open3d).
- Segment a source (STEP or STL):
  `.venv/bin/python hinge.py <path> <dec> <merge> <json_out> <min_fam> <max_rel_resid> <band_tol> <min_axial_frac>`
  Defaults: `inbox/MP5_Stock_with_A3_v2.step 6 0.5 <none> 50 1e-4 0.002 0.5`.
  Coarse STL fixtures need `min_fam=20`.
- Reconstruct: `.venv/bin/python reconstruct.py [-o out.step] [--full-span 350] <patch.json> [...]`
- Full test suite: `.venv/bin/python test_fixtures.py` (~10 min; pill-fine ~190 s, football-fine ~85 s).
- Regenerate fixtures: `.venv/bin/python make_fixtures.py`.

## 3. Architecture / data flow

`STEP|STL → hinge.py (segmentation) → patches JSON (schema 1) → reconstruct.py → B-Rep STEP + validation`

| file | role |
|---|---|
| `hinge.py` | segmentation CLI: cylindrical band detection, plane patches, STL dispatch |
| `planes.py` | plane patch extraction; per-solid split (`"solid"` field); STL → `solid=-1` |
| `stl_io.py` | STL I/O: `load_faces` (OCP `StlAPI_Reader`), `orient_faces` (s-rule BFS), `mesh_volume`, `mesh_stats`, `cq_face_reversed` |
| `reconstruct.py` | per-`(source, solid)` grouping; box detection + volume guard; cylinder/sector rebuild; validation |
| `make_fixtures.py` | ground-truth fixture generator |
| `test_fixtures.py` | standalone test script (STEP + STL sections) |
| `hinge2_reference.py`, `cylfit.py`, `faces.py`, `solids.py` | legacy / reference only |
| `fixtures/` | 8 STEP + 24 STL ground truth + `manifest.json` (exact dims + expected volumes) |
| `inbox/` | real user parts: MP5_Stock_with_A3.step (2 solids), _v2.step (1 solid) |

**Segment→reconstruct contract:** `face_ids` in a patch JSON index the source's
deterministic face order (per file + OCP version). Reconstruction re-opens the
source to run deviation checks — JSONs are not valid across source edits.

## 4. Key decisions (and why)

- **Per-solid box decomposition:** face→solid map via `TopExp.MapShapesAndAncestors_s`
  FACE→SOLID in `planes.py`; plane patches carry additive `"solid"` field (schema
  stays 1). `reconstruct.py` groups by `(source, solid)`; STL patches carry
  `solid=-1`; box guard volume for STL = welded-mesh volume.
- **Box rule:** 2-distinct-levels-per-axis AND volume cross-check (`vol_tol=0.01`).
- **STL orientation:** never trust file winding or stored normals. Normalize
  topologically (s-rule BFS), then flip each component to positive volume.
  **s-rule needs canonical sorted-edge direction:** equivalence computed from
  sorted vertex-id edge `(min,max)`, NOT TopExp cyclic ordering.
- **`mesh_volume` is vertex-order independent:** V = (1/3)·Σ(centroid·normal)·area.
- **Degenerate (zero-area) triangles** are dropped from topology structures.
- **Cylinder bands:** family loop builds components from FULL adjacency
  restricted to band faces; `fit_patches(..., max_rel_resid=1e-4)` gate;
  `full_circle` patch flag classifies wrap explicitly (uniform unique-angle gaps
  ⇒ full circle; one dominant empty arc ⇒ genuine sector).
- **`band_tol=0.002`** (was 0.005): at 0.005 four equatorial cap facets (tilt
  0.004969) leaked into the pill-fine band, overshooting axial span to 20.0994
  (+0.5% recon volume). 0.002 sits in the clean gap between chord-strip normals
  (exactly ⊥ axis for Z-aligned; ≤~1.4e-3 off-axis from dec=3 axis quantisation)
  and cap-facet tilt. Dropping a few chord-strip faces is harmless (ring minus
  facets still fits exactly); under refinement span error bounded ~4·R·band_tol.
- **`min_axial_frac=0.5` stubbiness prior** rejects spherical-zone pancakes and
  spheroid equatorial/polar slivers (all false positives had ext/R ≤ 0.21; true
  patches ≥ 3.0).
- **`components()`** uses scipy `connected_components` when available, pure-Python
  union-find fallback (equivalence verified on random graphs). `fit_patches`
  groups via one stable argsort, not per-cid masks.
- **Analytic STEP cylinders (1 face) are invisible** to hinge.py's ≥40-face
  tessellated-family method — by design; the hinge path targets mesh/faceted inputs.
- **STL resolution sweep:** call `solid.exportStl(path, tolerance=tol,
  angularTolerance=ang, ascii, relative=False)` directly; both tolerances must
  decrease together (BRepMesh re-meshes on linear-deflection decrease but ignores
  angular-only changes). Levels: coarse (1.0, 0.5), medium (0.1, 0.1), fine (0.01, 0.02).

## 5. Conventions

- **Angle convention:** `angle_start_deg`/`span` are in the `perp_basis` frame
  (right-handed CCW). Spans ≥350° (`--full-span`) rebuild as full cylinders.
- **Patch schema (schema 1):** cylinder keys = type, axis, point, radius, resid,
  rel_resid, n_faces, n_verts, face_ids, angle_start_deg, angle_span_deg,
  full_circle, axial_span, r_min, r_max; plane keys = type, solid, normal,
  offset, n_faces, face_ids, area, bbox.
- **Fixture naming:** `<shape>__<level>.stl` in `fixtures/stl/`; dims + expected
  volumes in `fixtures/manifest.json` (`shapes` + `stl_exports` sections).

## 6. Current status (verified)

- Segmentation matrix correct across all 24 STL fixtures + STEP prism96:
  cyl/pill/prism96 → 1 patch, exact R, `full_circle=True`, exact axial span at
  all resolutions; cone/football/cube/tetris → 0 patches at all resolutions.
- End-to-end STL reconstruction: cyl → full solid vol=πR²H watertight (ratio
  converges 1.0098→1.0000 coarse→fine); pill → R=5 h=20 watertight (midsection
  only, by design); prism96 → watertight; cube STL → 1 box 8000.0 exact;
  tetris STL → correctly rejected.
- MP5 regression: v1 (2 solids, levels [9,7,7]/[421,4,54]) and v2 (1 solid)
  both → "nothing to reconstruct" (correct; all-PLANE, box-only path yields nothing).
- Full test suite: **ALL FIXTURE TESTS PASSED.**
- `tests/test_pipeline.py` (pytest, user-authored draft): **repaired 2026-12-24,
  12 passed / 1 skipped.** Fixes: syntax error line 38 (missing RHS on the
  descending-counts assert), cwd-fragile relative paths (now anchored to project
  ROOT), sys.path bootstrap for module imports, subprocess timeouts 120→300 s.
  Exposed and fixed a real bug in `solids.py` (`BRepAdaptor_Surface` needs a
  `TopoDS_Face`; `exp.Current()` returns generic `TopoDS_Shape` → downcast with
  `TopoDS.Face_s`).
- MP5 empirical facts (measured): v2 = 1 solid, 17068 faces, **all PLANE type**,
  vol 138670.74 mm³, extents 25.00 × 214.50 × 103.32; v1 = 2 solids. Despite
  the all-PLANE surface types, `hinge.py` recovers faceted cylindrical bands
  (R=1.25, span 208.4°) from both files — the tessellated-family method works
  on faceted exports; "nothing to reconstruct" refers to the *box* path only.
- Git: root repo on `main`; CAD extensions pinned binary in `.gitattributes`
  (verified byte-exact blobs). No remote yet.

## 7. Open items / next steps

1. **User test shapes pending** — promised: cylinders, cubes, cones, tetris
   blocks, pill, football with real dimensions, STL at various resolutions.
   Format guidance delivered: STEP preferred for B-Rep path; STL at multiple
   resolutions; manifest with exact dimensions; descriptive filenames.
2. **Multi-body compounds** — MP5 v1 (2 disjoint solids w/ air gap) is the
   reference case; per-solid box decomposition handles it. Still need a real
   multi-body part **with cylindrical features** as end-to-end regression.
3. **Holes / fillets / chamfers / off-origin placements** untested — exercise
   paths the synthetic fixtures don't cover.
4. Git remote / LFS if repo grows (inbox STEP files are 18 MB each).
5. `hinge2_reference.py` stays reference-only (imports stable signatures from hinge).

## 8. Gotchas

- `cq.Workplane.revolve` axis points are GLOBAL coords; revolving a full ellipse
  about its major axis cancels (volume 0) — use a half-ellipse profile closed by
  a segment on the axis.
- cq 2.8.0 / OCP 7.9.3.1: no `cq.importers.importStl`; STL read = OCP
  `StlAPI_Reader().Read(shp, path)`.
- In `hinge.py`, `g1`/`g2` from `hinge_dirs` are face indices, not vertex indices.
- Never read/print raw `.stl`/`.obj`/`.ply`/`.step`/`.brep` (AGENTS.md rule);
  inspect topology/bbox/normals/face-counts via short scripts.
- Scratch JSONs/logs go to `/tmp/opencode/`, not the repo.
