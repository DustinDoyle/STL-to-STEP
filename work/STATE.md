# STATE.md — handoff document

_Last updated: 2026-12-25 (tested inbox/MP5_Stock_A3_Very_Simple.step end to
end: pipeline yields "nothing to reconstruct" — the part is a general/freeform
faceted solid outside the box/cylinder primitive vocabulary; graceful, correct
rejection, not a bug. See §6 for the measurement)._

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
- Full test suite: `.venv/bin/python test_fixtures.py` (~28 min; the
  ~200K-triangle fine levels dominate: filleted_cyl-fine ~240 s,
  filleted_box_all-fine ~180 s, pill-fine ~155 s, football-fine ~75 s).
  Diagonal-axis shapes need h tolerance 1e-5 (dec=6 vertex rounding
  mixes three rounded coords through the projection); axis-aligned
  shapes are exact.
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
| `fixtures/` | 15 STEP + 45 STL ground truth + `manifest.json` (exact dims + expected volumes + expected_euler + surface_types). All 15 shapes ok=True |
| `inbox/` | real user parts: MP5_Stock_with_A3.step (2 solids), _v2.step (1 solid) |
| `work/FILLETS.md` | fillet handling memo: topology facts, design options A/B/C, open questions for Dustin |
| `work/characterize.py` | scratch tool: pipeline behaviour matrix for the adversarial fixtures |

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
- **Very_Simple test (2026-12-25):** inbox/MP5_Stock_A3_Very_Simple.step =
  1 solid, 1116 faces (all PLANE), 1275 verts, Euler V−E+F=2 (genus 0, no
  holes), vol 15979.29 mm³, bbox 25 × 30.5 × 64.63. Full pipeline
  (hinge→planes→reconstruct) → **"nothing to reconstruct"**, no output STEP.
  Cylinder path: 0 patches — best circle fit over 247 hinge-dir families is
  rel_resid ~0.02–0.37 vs the 1e-4 gate (general-curvature regime); Y-sections
  are non-circular (radial std 6.0 about centroid). Box path: rejected,
  levels/axis=[19,2,4] (needs 2/2/2), 386 non-axis-aligned faces. Sections vary
  along all 3 axes → not a prism/extrusion. **Conclusion: the part is a
  general/freeform faceted solid (organic, consistent with an MP5 stock) — it
  is outside the primitive vocabulary (box/cylinder/sector), so the rejection
  is correct behaviour, not a bug.** Parametrising it needs freeform surface
  reconstruction (B-spline/NURBS fitting) — a new capability, related to open
  item #4. inbox/MP5_Stock_A3_Simple.step (4009 faces, vol 71684.85, bbox
  25 × 105.5 × 82.49) is the denser sibling; both new files are untracked.
- Git: root repo on `main`; CAD extensions pinned binary in `.gitattributes`
  (verified byte-exact blobs). No remote yet.
- **Adversarial fixtures added 2026-12-24 (open items #2/#3 CLOSED for
  synthetic coverage):** make_fixtures.py now builds 7 new shapes —
  plate_holes (4 through-holes R=4, genus 4 → euler −6), filleted_box4
  (4 vertical edges r=5; removal 0.90% is UNDER reconstruct's 1% vol_tol,
  so the box rule accepts it as a pure box — documented tolerance edge
  case), filleted_box_all (all 12 edges r=5; 5.0% removal → vol guard
  rejects; STEP has 12 CYL + 8 SPHERE faces), chamfered_box (4 vertical
  edges chamfered 5), rotated_cyl (R=8 H=40, axis (1,1,1), off-origin
  base), twobody_cyl (holed plate + cylinder, 2 solids, euler −4),
  filleted_cyl (R=10 H=30, top rim filleted r=3 → TORUS band; closed-form
  vol 2865π + 31.5π²). Generator extended for multi-solid shapes,
  per-shape expected_euler, surface-type histograms in manifest. All
  analytic volumes match ~1e-14; pre-existing STEP fixtures differ ONLY by
  header timestamp (geometry byte-identical); all 15 shapes ok=True.
- **Characterization matrix COMPLETE (2026-12-24):** measured behaviour of
  all 7 adversarial shapes × {STEP, coarse, medium, fine} recorded in
  work/FILLETS.md §5; test_fixtures.py STL expectations extended to match
  (EXPECT_STL_CYLS/_CYL_R/_CYL_H/_FULL, EXPECT_RECON_VOL (per-level
  dicts), EXPECT_RECON_EMPTY (per-shape level sets)). Key fillet findings:
  hinge recovers full-circumference bands at every level but NEVER partial
  90° edge fillets (component-connectivity mechanism, FILLETS.md §2b —
  min_fam sweep proves it); a rim fillet truncates the recoverable axial
  span by exactly its radius (filleted_cyl h=27=30−3); denser tessellation
  leaks fillet facet normals into the box-rule level sets
  ([2,2,2]→[10,10,2]) making "filleted box → box" acceptance
  resolution-dependent (FILLETS.md §4 Q2).
- **Two real bugs found & fixed during characterization (2026-12-24):**
  (1) `reconstruct.deviation_report` setdefault eager-evaluation →
  O(patches×faces) source re-reads (the "in-process degradation"/pegged-core
  mystery: medium 13×, fine 60× slowdowns); fixed + per-case subprocess
  isolation in characterize.py kept as robustness. (2) `hinge.py` quantised
  axis rows are not unit-norm → axial spans scaled by |a| (rotated_cyl
  h=39.9757 instead of 40); fixed by normalising the candidate axis in
  main(). Details: work/FILLETS.md §5.
- test_fixtures.py: euler check now parameterised per shape (manifest
  expected_euler; stl_section signature changed to take manifest_shapes).
- work/FILLETS.md: fillet design memo (option A report-only / B subtractive
  reconstruction / C mesh-only) + §4 open questions for Dustin (fillets are a
  MAJOR use case per Dustin 2026-12-24).

## 7. Open items / next steps

1. **User test shapes pending** — promised: cylinders, cubes, cones, tetris
   blocks, pill, football with real dimensions, STL at various resolutions.
   Format guidance delivered: STEP preferred for B-Rep path; STL at multiple
   resolutions; manifest with exact dimensions; descriptive filenames.
2. ~~Multi-body compounds~~ — COVERED synthetically 2026-12-24:
   twobody_cyl (holed plate + cylinder, 2 solids, euler −4) recovers all 5
   cylinders at every level. Still worth running one REAL multi-body part
   with cylindrical features as end-to-end regression when it arrives.
3. ~~Holes / fillets / chamfers / off-origin placements~~ — COVERED
   synthetically 2026-12-24 (7 adversarial fixtures + matrix in
   work/FILLETS.md §5). Real shapes may still expose tessellation densities
   or fillet-on-curved-edge (torus) cases we haven't seen.
4. **Fillet handling decision (Dustin)** — work/FILLETS.md §3 options
   A/B/C + §4 questions. Matrix finding: hinge CANNOT see partial edge
   fillets (component-connectivity); option A (report-only fillet
   candidates) is the cheap unblock, B (subtractive reconstruction) is the
   only correct parametric output for filleted parts.
5. Git remote / LFS if repo grows (inbox STEP files are 18 MB each).
6. `hinge2_reference.py` stays reference-only (imports stable signatures from hinge).

## 8. Gotchas

- `cq.Workplane.revolve` axis points are GLOBAL coords; revolving a full ellipse
  about its major axis cancels (volume 0) — use a half-ellipse profile closed by
  a segment on the axis.
- cq 2.8.0 / OCP 7.9.3.1: no `cq.importers.importStl`; STL read = OCP
  `StlAPI_Reader().Read(shp, path)`.
- In `hinge.py`, `g1`/`g2` from `hinge_dirs` are face indices, not vertex indices.
- **`dict.setdefault(k, f(k))` evaluates `f(k)` EAGERLY, every call** — this
  caused the "in-process degradation" mystery (O(patches×faces) source
  re-reads in reconstruct.deviation_report; 13–60× slowdowns, pegged-core
  "hangs after last artifact"). Grep for setdefault with expensive defaults.
- Hinge axis-candidate rows are quantised to dec=3 cells and are NOT
  unit-norm; anything projecting onto them (`t = (P−point)·a`) must
  normalise first (fixed in hinge.main 2026-12-24).
- Never read/print raw `.stl`/`.obj`/`.ply`/`.step`/`.brep` (AGENTS.md rule);
  inspect topology/bbox/normals/face-counts via short scripts.
- Scratch JSONs/logs go to `/tmp/opencode/`, not the repo.
