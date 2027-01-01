# Spring Winder Parametric Reconstruction (2026-12-31)

Branch: `grok/spring-winder-parametric` (branched from `origin/diagnose/spring-winder-quality` @ `f637d4d`; commits `0af1a39`, `5845288`, and docs are local, not yet pushed).

## 1. Diagnosis

Neither Spring Winder part is helical. Both are **Y-axis stepped extrusions** with analytic walls (planes + circular-arc cylinders), countersink cones, and outer-rim chamfers / oblique planar cuts:

- **Spring Winder Bottom** (clean watertight mesh, volume `64,120.1370 mm³`, CAD spec `64,113.026 mm³`, Euler `-10`, genus `6`, deviation limit `0.5931 mm`):
  - 96.0% of surface area is Y-planes and Y-aligned walls; the remaining ~3.9% is 45° cones/planes (two countersinks plus a 2.0 mm × 45° outer-rim chamfer band at local `y ∈ [8.0, 10.0]`).
  - Previously failed on axis=1 because: (a) `_segment_contour` treated short-span (`< 25°`) circular runs as arc failures, shattering large-radius finely tessellated arcs; (b) three-point arcs in `_make_wire` could take the complementary long way round; (c) independently fitted adjacent slabs had `~1e-3 mm` seam mismatches that made the axis=1 fuse invalid; (d) `_fuse_shapes` did not unpack multi-island `Compound` slabs; and (e) the 45° outer-rim chamfer band had no tapered-band recovery.

- **Spring Winder Top** (raw mesh volume `84,284.7825 mm³`, CAD spec `84,254.939 mm³`, raw Euler `-65` due to a stray 10-face negative-volume sliver; hygiene-cleaned volume `84,284.7879 mm³`, cleaned Euler `-66`, genus `34`, deviation limit `0.7497 mm`):
  - 80.9% of surface area is Y-planes and Y-walls.
  - Major non-Y features are **three large oblique planar faces** (40° roof `n=(0, +0.7660, +0.6428)` area `3,080.2 mm²`, 30° underside `n=(0, -0.8660, -0.5000)` area `479.2 mm²`, 30° transition roof `n=(0, +0.8660, +0.5000)` area `382.8 mm²` split across the center slot, where the two roof planes form a concave corner) plus 45° edge chamfers.
  - **Why Stage A alone made Top's undrafted slab look worse (`-0.35% -> -1.19%`, `6.91 -> 8.21 mm`):** before Stage A, `_make_wire` emitted bulging complementary arcs (e.g., loop 1 at `y=7.75` had wire face area `1,300.38` vs true polygon area `1,245.32`, inflating slab volumes up to `+2.3%`), which accidentally masked the missing volume of the un-cut oblique roof. Fixing the bulging arcs made each slab contour faithful (and dropped faces from `1,144` to `364`), exposing the true error of flat-slab approximation until the oblique cutter landed.
  - **Engraved-text issue on Top:** The curved back wall (`R=52`, `|X| < 12.5`, `Y ∈ [7.5, 18.5]`, `Z < -49`) carries ~`1.00 mm` deep engraved text (`R=51` vs `52`), which reaches `1.0007 mm` deviation (`25.7%` of engraving-region points `> 0.75 mm`), exceeding the `0.7497 mm` limit even on an otherwise faithful analytic body.

## 2. What Landed

### Commit `26533c6` — `section_slabs: robust arcs, seam canonicalization, island fuse`
1. `_arc_status(p, tol)`: distinguishes `"short"` (still on a circle, span `< 25°` or small sagitta) from `"bad"` (leaves circle / non-monotonic); `_segment_contour` only increments `arc_fail` on `"bad"`.
2. `_arc_within_samples(edge, s, axis, margin=0.35)` in `_make_wire`: falls back to a line if a three-point arc bulges outside its sample bounding box by `> 0.35 mm`.
3. `_fuse_shapes`: unpacks multi-solid `Compound` slabs before fusing so disjoint islands are preserved.
4. `_canonicalize_loop(poly, registry)`: reuses an earlier slab's 2D contour when area agrees within 0.5%, bbox within 0.08 mm, and vertex Hausdorff distance `< 0.25 mm`.

### Commit `56d530b` — `section_slabs: gated chamfer-band DraftAngle (Spring Winder Bottom exit 0)`
1. `_find_chamfer_bands(body, axis, cones)`: detects outer-rim sloped bands with consistent mesh-derived angle (`≥ 85%` within 5° of median), excluding triangles on small detected local cones (countersinks).
2. `_build_drafted_band` / `_build_along_axis_drafted`: samples the wide section from the adjacent wider slab's midpoint, selects outer walls by p80 neutral-edge inset vs `band_h * tan(angle)`, drafts inward with `BRepOffsetAPI_DraftAngle`, cuts hole loops, and extends the adjacent narrower slab across the band so any boss on top of the chamfered flange restores its unchamfered wall.
3. **Gate:** runs only when the undrafted slab fails `revolved.compare`, adopted only if valid, manifold, 0 B-splines, Euler error not worse, and global fit improves.

### Commit `0af1a39` — `mesh_hygiene: conservative stray-sliver removal before reconstruction`
Ported `mesh_hygiene.py` + `tests/test_mesh_hygiene.py` (10/10 PASS) from `origin/fix/spring-winder-exit0` and wired a 14-line pre-pass in `main.py` (no decimation fallback). Removes only face-disconnected, `< 1%` face-count, degenerate (negative-volume, open, or zero-volume) shells before segmentation and fidelity checking; original file is untouched. On Top, removes the 10-face `-0.0054 mm³` inverted sliver so cleaned input Euler is `-66`.

### Commit `5845288` — `section_slabs: gated cluster-bounded oblique-plane cutter (Top Euler -66 match, 2.49 mm dev)`
1. `_find_oblique_planes(body, axis)`: flood-fills face-connected coplanar oblique triangle patches (`0.05 < |n_axis| < 0.99`, `n·n0 > 0.9985`, `|c·n0 - d0| < 0.2 mm`), so disconnected coplanar patches get their own tight bounding boxes.
2. `_build_oblique_cut_tools(planes, axis, body)`: detects concave pairs among large patches (`area ≥ max(100, 0.004*diag²)`, bboxes within 2 mm, each cluster extending `> 0.5 mm` into the other's positive half-space) and intersects their positive half-spaces; bounds each cut box to the cluster's own cross-sectional extent (snapping only edges already within `min(2.5, 4% span)` of the outer body boundary) extended along the extrusion axis.
3. `_build_along_axis_oblique`: uses the `0.999` planar-level threshold (avoiding spurious cylinder tangents while keeping small planar landings; standard `_planar_levels` stays at `0.995` so non-oblique fixtures are untouched), multi-height slab sampling (picking max-area height when area varies `> 8%` across a slab), and applies cluster-bounded oblique cuts.
4. **Gate:** runs only when the undrafted slab fails `revolved.compare` and large oblique patches exist; adopted only if valid, manifold, 0 B-splines, Euler error not worse, and global fit improves.
5. Re-pinned `tests/test_spring_winder_fixes.py` (Bottom `EXIT_OK`, Euler `-10`; Top `EXIT_FIDELITY` `reason=deviation` only, Euler `-66 == -66`, vol `84,070.38`).

## 3. Before / After Numbers (through `main.py`)

| Part | Stage | Exit | Volume (mm³) | Err vs mesh / CAD spec | Euler (in -> out) | Max dev in->out / out->in (limit) | p95 in->out / out->in | Faces by type (BSplines) |
|---|---|---:|---:|---:|---:|---:|---:|---|
| **Bottom** | Baseline (`f637d4d`) | 4 | 64,460.04 | +0.530% / +0.541% | -10 -> -8 (MISMATCH) | 6.5587 max (0.5931) | — | 164: 159P, 3Co, 2Cy (0) |
| **Bottom** | Stage A (`26533c6`) | 4 | 64,515.31 | +0.616% / +0.627% | -10 -> -10 (MATCH) | 0.9876 / 1.6658 (0.5931) | — | 115: 64P, 49Cy, 2Co (0) |
| **Bottom** | **Stage B/C (`5845288`)** | **0** | **64,112.55** | **-0.012% / -0.0007%** | **-10 -> -10 (MATCH)** | **0.0201 / 0.0221 (0.5931)** | **0.0081 / 0.0076** | **122: 68P, 49Cy, 5Co (0)** |
| **Top** | Baseline (`f637d4d`) | 4 | 83,986.45 | -0.354% / -0.319% | -65 -> -68 (MISMATCH) | 6.911 max (0.7497) | — | 1,144: 927P, 217Cy (0) |
| **Top** | Stage A/B (`56d530b`) | 4 | 83,280.42 | -1.192% / -1.157% | -65 -> -68 (MISMATCH) | 5.5158 / 8.2057 (0.7497) | 2.5093 / 4.2456 | 364: 270P, 94Cy (0) |
| **Top** | Stage C (`5845288`) | 4 | 84,070.38 | -0.254% / -0.219% | -66 -> -66 (MATCH) | 2.4920 / 1.7100 (0.7497) | 0.2536 / 0.3220 | 259: 184P, 75Cy (0) |
| **Top** | **Stage D (2D hull prism)** | **4** | **84,109.00** | **-0.209% / -0.173%** | **-66 -> -66 (MATCH)** | **1.6236 / 1.6770 (0.7497)** | **0.2552 / 0.3273** | **261: 186P, 75Cy (0)** |

### Top Deviation Breakdown (16,000-sample measurement on `c1_Top.step`)
- **All surface:** `in->out` p50 `0.0010`, p95 `0.2536`, p99 `0.9001`, max `2.5187 mm` (`1.59%` > 0.75 mm); `out->in` p50 `0.0010`, p95 `0.3220`, p99 `0.8866`, max `2.7717 mm` (`1.39%` > 0.75 mm).
- **Excluding back-wall engraving (`|X|<12.5, Y∈[7.5,18.5], Z<-49`):** `in->out` p95 `0.2365`, p99 `0.8179`, max `2.5187 mm` (`1.31%` > 0.75 mm); `out->in` p95 `0.3111`, p99 `0.8813`, max `2.7717 mm` (`1.36%` > 0.75 mm).
- **Engraving region only:** `in->out` p95 `0.9976`, max `1.0007 mm` (`25.70%` > 0.75 mm); `out->in` p95 `0.7377`, max `0.9604 mm` (`4.73%` > 0.75 mm).
- **Diagnosis of the two non-engraving hotspots (> 0.75 mm):**
  1. **`[-17, -4.3, 47]` (`local [20.4, 3.0, 101.6]`, `2.6–2.8 mm` `out->in`):** verified via `BRepClass3d_SolidClassifier` to be **`TopAbs_IN`** (strictly inside the STEP solid) — **not a B-Rep geometry error**. It is an OCCT `BRepMesh_IncrementalMesh` triangulation bridge across the concave `y=3.0` planar face (`face 96`, the same face noted in `work/SPRING_WINDER_ROOT_CAUSE_20261231.md`).
  2. **`[-4, -2, -51]` (`~2.5 mm` `in->out`):** a real 1,469-triangle curved blend/fillet (`area ~197 mm²`, `n_med ≈ [0.29, -0.85, 0]`) where the 30° underside plane blends into the `X=31.1` wall and `R=52` curved back wall, plus a `1.2–1.7 mm` step along the 30° transition roof `plane(2)`. Overlap-weighted slab sampling was tested and regressed Euler `-66 -> -68` without reducing `[-4, -2, -51]`, so `5845288` was kept unchanged.

## 4. Regression & Golden Results (all verified on Stage C `5845288`)

- **Chair Tray:** exit 0, 172 faces (`95P, 52Cy, 20T, 5Co`), volume `759,115.9948 mm³` (+0.040%), Euler `-6` — exact baseline.
- **Part_Holder:** exit 0, 1,873 faces (`1819P, 54Cy`), volume `295,415.6595 mm³` (-0.274%), Euler `-22` — exact baseline.
- **4_Squares_Medium_Difficulty.3mf:** exit 0, 4 solids, 50 faces, volume `708,446.7136 mm³` — exact baseline.
- **Spring Winder Bottom:** exit 0, 122 faces, volume `64,112.5528 mm³` (-0.012%), Euler `-10`, max dev `0.0221 mm`.
- **Full pytest suite (all 28 files, `-k "not test_gui_unit_choices_cover_known_units"`):** **346 passed, 0 failed, 10 skipped, 1 deselected** (chunk 1: 289 passed / 1 deselected; chunk 2: 41 passed; chunk 3: 12 passed; chunk 4: 4 passed / 10 skipped).
- **Golden suite (`/workspace/gr28-logs/golden_all.py`, 62 fixtures):** **0 changes vs `golden_baseline.log`** (only the 4 pre-existing ledger diffs remain).

## 5. Remaining Next Steps

1. **Top non-engraving hotspots (~1.3% of surface > 0.75 mm):** address the local `Y=3.0` flange step/fillet (`[-17, -4.3, 47]`) and the underside-to-back-wall transition (`[-4, -2, -51]`).
2. **Top engraved-text gate decision (for Dustin):** the `1.00 mm` deep back-wall text exceeds the `0.7497 mm` fidelity limit (`1.0007 mm` max) even with a faithful analytic body; decide whether to keep exit 4, allow documented exit 5 (approximated), or recover engraved pockets.
3. **Slab adoption gate in `assemble.py`:** tighten so a failed slab candidate is not adopted merely for beating the bbox, without regressing existing fixtures.

## Decision 2026-12-31 (Dustin): engraved text on Top

Keep the fidelity gate as-is. Spring Winder Top stays exit 4 until the ~1.00 mm
deep back-wall engraved text is modeled. No exit-5 allowance and no
region exclusion for it.


## 6. Follow-on Stage D (2026-12-31): 2D Convex-Hull Prism Oblique-Cut Bounding

### Root cause of the `[-4, -2, -51]` (~2.5 mm) hotspot on Top
- `primitives.detect_primitives` found 0 spheres and 0 tori on Top; `cone_fit.detect_cones` found 6 Y-axis cones (none at `[-4, -2, -51]`).
- Connected-component analysis of the non-engraving triangles with `d > 0.75 mm` revealed that the 30° underside plane (`plane(1)`, `n=(0, -0.8660, -0.5000)`, area `479.2 mm²`) has a **non-rectangular 2D footprint** in the cross-sectional `(X, Z)` plane: convex-hull area `501.5 mm²` vs 2D bbox area `691.1 mm²` (ratio `0.73`), with boundary `(31.1, 16.0) -> (31.1, 8.4) -> (34.3, 0.1)`.
- The previous rectangular `_make_oblique_cut_box` over-cut the corner `X ∈ [30.85, 34.4], Z ∈ [0, 8], Y ∈ [3.2, 9.2]` where real back-wall + curved blend geometry sits, inflating the hotspot from `~1.48 mm` (before `plane(1)`) to `2.54 mm` (after `plane(1)`).
- Direct `BRepFilletAPI_MakeFillet` on the main crease edges around `[-4, -2, -51]` failed in OCCT, and the remaining small curved blend (`~89 mm²`) fits neither a clean sphere nor a clean cylinder (p90 residual `~0.76 mm`).

### What landed (`section_slabs.py` + `tests/test_spring_winder_fixes.py`)
- Added general helper `_make_oblique_cut_prism(pts, pmin, pmax, ns, axis, body, is_large, pad_tan=0.25)`: when a large oblique planar cluster has a non-rectangular 2D footprint (`hull_area < 0.88 * bbox_area`), it extrudes the cluster's snapped 2D convex hull along `axis` (pure analytic planar faces, 0 B-splines) instead of an axis-aligned box; otherwise it falls back to `_make_oblique_cut_box`.
- Added unit test `test_oblique_cut_prism_uses_hull_for_nonrectangular_footprint` and updated Top's pinned output volume to `84108.9975 mm³`.

### Top Metrics After Stage D (`main.py` + 16,000-sample breakdown via `fidelity._distances`)
- **Exit / Fidelity:** `rc=4` (`reason=deviation` only), **`fidelity.check` max `1.6770 mm`** (`in->out 1.6236`, `out->in 1.6770`, limit `0.7497`) — **-32.7% max deviation** vs `2.4920 mm` on `8e70fb7` (`-0.8684 mm` on `in->out`).
- **Volume:** `84,109.00 mm³` (`-0.209%` vs cleaned mesh `84,284.79`, `-0.173%` vs CAD spec `84,254.94`, improved from `-0.254%` / `-0.219%`).
- **Topology & Faces:** **Euler `-66 -> -66` (genus 34 exact match)**, watertight manifold, **261 pure analytic faces (`186 PLANE, 75 CYLINDER`, 0 B-splines)**.
- **16k-sample breakdown:**
  - **All surface:** `in->out` p50 `0.0010`, p95 `0.2552`, p99 `0.9135`, **max `1.8143 mm`** (`1.65%` > 0.75 mm); `out->in` p50 `0.0010`, p95 `0.3273`, p99 `0.8818`, max `2.6388 mm` (`1.43%` > 0.75 mm, false `TopAbs_IN` triangulation bridge on concave `face 96`).
  - **Excluding engraving (`|X|<12.5, Y∈[7.5,18.5], Z<-49`):** `in->out` p50 `0.0009`, p95 `0.2211`, p99 `0.8394`, **max `1.8143 mm`** (`1.37%` > 0.75 mm); `out->in` p50 `0.0009`, p95 `0.3145`, p99 `0.8771`, max `2.6388 mm` (`1.39%` > 0.75 mm).
  - **Engraving only:** `in->out` p95 `0.9963`, max `1.0005 mm` (`22.97%` > 0.75 mm); `out->in` p95 `0.7545`, max `0.9852 mm`.
- **`[-4, -2, -51]` hotspot status:** **Partially closed — dropped 40% (`2.54 mm -> 1.53 mm`)** and is no longer the #1 `in->out` hotspot. The remaining `1.53 mm` at `[-3.0, 0.0, -51.8]` is the genuine small curved blend (`~89 mm²`), and the #1 `in->out` hotspot is now `1.81 mm` at `[-8.3, 0.2, -4.2]` along the 30° transition roof `plane(2)`. No fragile or B-spline blend was forced.
- **Regressions & Goldens:** Bottom (`rc=0`, 122 faces, `0.0221 mm`), Chair Tray (`rc=0`), Part_Holder (`rc=0`), 4_Squares (`rc=0`), and all 62 goldens match `golden_baseline.log` with **0 diffs**. Full 28-file pytest suite: **347 passed, 0 failed, 10 skipped, 1 deselected**.


## 7. Follow-on Stage E (2027-01-01): Plate-Seam Unification & Per-Loop Cap-Face Chamfer Recovery

Branch: `grok/spring-winder-visual` (branched from `origin/main` @ `569613f`).

### Root causes of the two user-observed visual defects
1. **Stacked multi-layer plate seams on both Bottom and Top:**
   - `_canonicalize_loop` previously used **vertex-to-vertex** Hausdorff distance on raw triangle-slice polygons. Two slices of the exact same straight wall hit triangle diagonals at different positions along the edge (e.g. Bottom slabs `[-77.15, -75.15]` and `[-75.15, -70.15]` had `da = 0.0001%` and `db = 0.0013 mm`, yet vertex Hausdorff `10.77 mm`), so adjacent slabs were fitted independently with `~0.01–0.05 mm` steps and different arc-to-line breakpoints. That left tiny horizontal sliver faces (`14` on Bottom, `52` on Top) that also blocked `ShapeUpgrade_UnifySameDomain`.
   - On Top, adjacent slabs `[-7.30, -4.30]` and `[-4.30, 0.20]` have different whole-loop areas (open top slots on `[-7.30, -4.30]`), so whole-loop canonicalization could not match their shared handle side walls (`X = ±37.5`, `Z = 69.0`, `R = 15.0` rounded corners).
2. **Stepped / notched face-chamfer boundaries on Top:**
   - Top's front (`Y = 0.20`) and back (`Y = -7.30`) handle faces have continuous `1.0 mm × 45°` chamfers (`~959 mm²` of 45° triangles across straight edges + rounded corner cones).
   - Previously, `_build_oblique_cut_tools` cut only the straight planar 45° segments (`plane(4..7, 9)`) as isolated half-spaces and skipped the 45° conical corner arcs, leaving sharp notches where straight chamfers met unchamfered corner cylinders (`0 CONE` faces).

### What landed (`section_slabs.py` + `tests/test_spring_winder_fixes.py`)
1. **`_poly_hausdorff_2d` in `_canonicalize_loop`:** exact symmetric point-to-segment boundary Hausdorff distance so slices of the same wall match regardless of triangle-diagonal vertex placement.
2. **`_canonicalize_segments` inside `_make_wire`:** optional cross-slab `seg_registry` snapping newly fitted 2D lines (`|d·d0| > 0.9998`, offset `≤ 0.05 mm`) and arcs (`||c-c0|| ≤ 0.25`, `|r-r0| ≤ 0.25`, radial max `≤ 0.10 mm`) to earlier slabs' parameters so shared walls and breakpoints align even when whole loops differ.
3. **Thickest-first slab registration in `_build_along_axis_drafted` + gated `_unify_same_domain`:** registers the thickest non-band plate slab first so stacked plate layers and the drafted chamfer band share one canonical outer wire, then runs gated `ShapeUpgrade_UnifySameDomain(faces=True, edges=True, lin=1e-3, ang=1e-3)` (accepting only if single solid, valid, manifold, 0 B-splines, Euler unchanged, volume within 0.2%).
4. **Gated per-loop cap-face chamfer recovery (`_apply_cap_chamfers`):** inside `_build_along_axis_oblique`, cuts major structural oblique planes first (`axial_height > 2.5 mm` or `area > 150 mm²`), unifies same-domain faces, then inspects each planar cap face's outer and inner boundary wires for sharp perpendicular-wall edges backed by ~45° mesh chamfer triangles. Applies `BRepFilletAPI_MakeChamfer` around consistent loops/chains (recovering both straight 45° planes and curved 45° corner cones), gated on validity, manifoldness, 0 B-splines, and unchanged Euler.
5. **Unit tests:** added `test_poly_hausdorff_2d_handles_different_vertex_sampling_on_same_rectangle` and `test_unify_same_domain_collapses_stacked_boxes`; updated pinned Bottom (`64109.06`) and Top (`83935.75`) volumes in `tests/test_spring_winder_fixes.py`.

### Before (`569613f`) vs After (`grok/spring-winder-visual`)
- **Spring Winder Bottom:**
  - Exit: **`rc=0`** (unchanged)
  - Faces: `122` (`68P, 49Cy, 5Co`, 14 tiny Y-seam faces) -> **`110` (`59P, 46Cy, 5Co`, 0 B-splines, 8 tiny Y-seam faces)** — `Y = -75.15` arch & side-wall seam completely eliminated!
  - Volume: `64,112.55 mm³` (-0.012% vs mesh / -0.001% vs spec) -> **`64,109.06 mm³` (-0.017% vs mesh / -0.006% vs spec)**
  - Euler: **`-10 -> -10`** (exact match)
  - `fidelity.check` max: `0.0221 mm` -> **`0.0201 mm`** (`in->out 0.0201`, `out->in 0.0184`, limit `0.5931`); 16k p95 `0.0078 / 0.0080 mm`.
- **Spring Winder Top:**
  - Exit: `rc=4` (`reason=deviation` only; fidelity gate & engraved-text decision unchanged)
  - Faces: `261` (`186P, 75Cy, 0Co`) -> **`265` (`184P, 69Cy, 12Co`, 0 B-splines)** — **12 exact 45° corner cones** recovered continuously around front & back handle rims; left side wall (`X = -37.5`) unified into one unbroken face across `Y = -7.3..0.2`.
  - Volume: `84,109.00 mm³` (-0.209% vs mesh / -0.173% vs spec) -> **`83,935.75 mm³` (-0.414% vs mesh / -0.379% vs spec)**
  - Euler: **`-66 -> -66`** (exact genus 34 match)
  - `fidelity.check` max: `1.6770 mm` -> **`1.6777 mm`** (`in->out 1.6236`, `out->in 1.6777`, limit `0.7497`); **16k p95 dropped 27% on `in->out` (`0.2552 -> 0.1864 mm`) and 38% on `out->in` (`0.3273 -> 0.2044 mm`)**!
- **Visual renders (`/workspace/gr34-logs/`):** `before_Bottom.png`, `after_Bottom.png`, `before_Top.png`, `after_Top.png`, `compare_Bottom_arch.png`, `compare_Top_corner.png`, `compare_Top_bottom.png`.
- **Remaining noted items:** on Bottom, the `Y = -77.15` (`1 mm` slab) boundary stays separate because `slab [0, 1]` and `slab [1, 8]` have a real `2.92 mm` local contour difference; on Top's bottom view (`7d2873a6`), two thin grooves remain in the recessed 30° underside `plane(1)` where adjacent slabs meet beneath the angled cut. Neither was forced with non-analytic geometry.


## 8. Follow-on Stage F (2027-01-01): Bottom Arch Seam & Top Underside `plane(1)` Grooves

### 1. Spring Winder Bottom — `Y = -77.15` (`slab [0, 1]` vs `slab [1, 8]`)
- **Mesh diagnosis (mixed: real dimple step + artifact arch seam):**
  - At `X = +37.50, Y = -77.15`, the `2.9204 mm` contour difference is **real geometry**: the 31st of Bottom's 1 mm-deep circular dimples (`R = 1.6 mm`, `X ∈ [34.58, 37.50], Z ∈ [-32.22, -29.03]`) breaks out through the `X = +37.50` outer side wall on `Y ∈ [-77.15, -68.15]` while `Y ∈ [-78.15, -77.15]` is solid. That step is real and must stay.
  - However, because the whole-loop canonicalizer could not match `slab [0, 1]` to `slab [1, 8]`, `slab [0, 1]`'s opposite `R = 52.0` back arch was fitted independently and left a **spurious seam ring** across the `R = 52.0` arch and its 45° chamfer cone.
- **Universal fix (`section_slabs.py`):** threaded `seg_registry` through `_build_drafted_band` and `_build_along_axis_drafted` so the drafted chamfer band and every stacked plate slab snap shared line/arc segments to one canonical analytic curve even when whole loops differ locally.

### 2. Spring Winder Top — Recessed 30° Underside `plane(1)` Grooves
- **Mesh diagnosis (100% artifact):** the STL's 30° underside `plane(1)` (`n=(0, -0.8660, -0.5000)`) is a single flat, unbroken plane with zero horizontal steps at `Y = -4.30`, `Y = 0.20`, or `Y = 0.70`.
- **Root cause:** slabs overlapped by an underside oblique plane (`n[axis] < -0.05`) were sliced at heights where `plane(1)` had already cut back the cross-section (`Z = -40.7, -45.1, -49.5`), leaving empty air wedges behind `plane(1)` (`144.3 mm²` at `Y = 0.20`, `15.8 mm²` at `Y = -4.30`, `12.8 mm²` at `Y = 0.70`) that the oblique half-space cutter could not fill.
- **Universal fix (`section_slabs.py`):** in `_build_along_axis_oblique`, whenever a slab `[lo, hi]` is overlapped by an underside oblique plane (`n[axis] < -0.05`), extrude the un-cut upper section (`hi + 0.10` when inside the plane's span, else `hi - min(0.08, 0.05*h)`) clipped to the plane's padded 3D bounding box and append it to `parts` before fusing and cutting with the exact oblique plane.

### Before (`901e9b9`) vs After (`grok/spring-winder-seams`)
- **Spring Winder Bottom:**
  - Exit: **`rc=0`** (unchanged)
  - Faces: `110` (`59P, 46Cy, 5Co`) -> **`106` (`58P, 44Cy, 4Co`, 0 B-splines)** — entire `R = 52.0` back arch unified into ONE unbroken cylinder across `Y = [-78.16, -57.29]` and its 45° chamfer cone unified from 2 pieces into 1; real `2.92 mm` dimple breakout at `X = +37.5, Y = -77.15` preserved.
  - Volume: `64,109.06 mm³` (`-0.017%` vs mesh / `-0.006%` vs spec) -> **`64,109.77 mm³` (`-0.016%` vs mesh / `-0.005%` vs spec)**
  - Euler: **`-10 -> -10`** (exact match)
  - `fidelity.check` max: **`0.0201 mm`** (`in->out 0.0201`, `out->in 0.0194`, limit `0.5931`); 16k p95 `0.0085 / 0.0085 mm`.
- **Spring Winder Top:**
  - Exit: **`rc=4`** (`reason=deviation` only; fidelity gate & engraved-text decision unchanged)
  - Faces: `265` (`184P, 69Cy, 12Co`) -> **`287` (`197P, 78Cy, 12Co`, 0 B-splines)** — **all 3 grooves inside `plane(1)` completely eliminated** (0 groove faces remaining); all 12 corner cones intact.
  - Volume: `83,935.75 mm³` (`-0.414%` vs mesh / `-0.379%` vs spec) -> **`84,044.07 mm³` (`-0.286%` vs mesh / `-0.250%` vs spec)**
  - Euler: **`-66 -> -66`** (exact genus 34 match)
  - `fidelity.check`: **`in->out` max improved `1.6236 -> 1.5670 mm`** (`out->in 3.0000 mm` is the pre-existing concave-face `TopAbs_IN` triangulation bridge on `face 96` at `[-18.55, -4.3, 47.39]`, already `3.0000 mm` in 16k sampling on `901e9b9`).
  - **16k p95 dropped 34% on `in->out` (`0.1864 -> 0.1236 mm`) and 22% on `out->in` (`0.2044 -> 0.1600 mm`).**
- **Verification (abbreviated per Dustin's instruction):** `pytest tests/test_spring_winder_fixes.py tests/test_mesh_hygiene.py` **15/15 passed**; `Chair Tray` (`rc=0`), `4_Squares` (`rc=0`, 4/4 PASS), `Part_Holder` (`rc=0`) all pass; `golden_all.py` **62/62 bit-identical** to `/workspace/gr33-logs/golden_baseline.log`.
- **Renders (`/workspace/gr36-logs/`):** `compare_Bottom_arch_seam_opaque.png`, `compare_Top_plane1_grooves_opaque.png`, `compare_Bottom_arch_seam.png`, `compare_Top_plane1_grooves.png`.
