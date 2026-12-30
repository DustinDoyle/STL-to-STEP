# FILLETS.md — fillet handling: current behavior, design options, open questions

_Drafted 2026-12-24 while building adversarial fixtures. Dustin flagged
fillets as a MAJOR use case appearing on many incoming STLs._

## 1. Topology facts (measured, not assumed)

- A fillet along a **straight edge** between two planes is a **cylindrical**
  patch (90° sector for a box edge). `filleted_box4` STEP: 4 CYLINDER faces.
- Where three fillets meet at a **corner**, OCC builds a **spherical** blend.
  `filleted_box_all` STEP: 12 CYLINDER + 8 SPHERE + 6 PLANE faces.
- A fillet along a **curved edge** would be **toroidal** — covered by the
  `filleted_cyl` fixture (cylinder R10 H30, top rim filleted r=3): the rim
  blend is a torus band, the only toroidal case in the fixture set.
- In **STL** form all of the above arrive as tessellated triangle strips;
  there is no surface-type information left — only adjacency + curvature.

## 2. What the pipeline does today

### 2a. STEP path — CONFIRMED structurally (2026-12-24)

The box rule's behaviour on holed/filleted shapes is determined by a
`planes.py` mechanism that is easy to miss: **`plane_patches` groups EVERY
face (any surface type) by `canon(normalAt())`** — the normal at the
parameter-space centre — and clusters offsets. `build_boxes` then skips
faces whose pseudo-normal is not axis-aligned (`|n_dom| < axis_tol=0.999`)
but COUNTS axis-aligned pseudo-normals as box levels. Consequences
(all pinned in `test_fixtures.py` EXPECT_BOXES):

- `plate_holes`: hole walls (full cylinders) get pseudo-normals (1,0,0)
  at x=±15 → **4 X levels → rejected on LEVELS**, not by the volume guard.
- `filleted_box4`: fillet bands get diagonal (0.707,0.707,0) pseudo-normals
  → skipped as non-axis-aligned → levels clean {±30},{±20},{0,20} → 0.90%
  removal under vol_tol=1% → **accepted as a pure box** (48000 vs true
  47570.8, ratio 1.009). This is FRAGILE: whether a filleted box is
  accepted depends on where normalAt() lands on each curved face and on
  the removal staying under 1%. See open question 2.
- `filleted_box_all` (5.0% removal) and `chamfered_box` (2.1%): rejected
  by the volume guard. `rotated_cyl`, `filleted_cyl`, `twobody_cyl`:
  rejected on levels. All analytic STEP cylinders invisible to hinge.py
  (1 face each < min_fam) → 0 tessellated-cyl patches, by design.

### 2b. STL path — CONFIRMED by the matrix 2026-12-24 (§5)

All predictions below were confirmed by the characterization run; measured
numbers in §5.

- **Partial 90-deg edge fillets: recovered via the cluster path
  (2026-12-25 evening).** For a filleted box the band mask |N.a| < band_tol
  also admits the flat side faces (their normals are also ⊥ the fillet axis),
  and FULL adjacency fuses side faces + bands into ONE component holding 4
  arcs with 4 distinct centres + flat patches — the single-fit residual gate
  rejects that mixture, which is why the pre-cluster-search code yielded
  **0 patches at every level** (min_fam sweep {50,20,8,4}: no change — the
  problem was component connectivity, not the family-count gate). The
  RANSAC cluster path (split_circle_clusters + CLUSTER_RESID_SAFETY/FLOOR
  gates + the face-band support check `len(fids2)*2 >= len(inl)`) now
  recovers the true bands anyway: `filleted_box4` → 4 patches (R=5, h=20,
  90-deg span, full_circle=False) at EVERY level; `filleted_box_all` →
  12 at coarse, only the 2 Z-axis bands at medium/fine (§4 Q5 — an
  UNRESOLVED policy question, not a bug with a known fix).
- Sphere corner patches are general curvature -> the single-fit residual
  gate rejects them (by design). But their tessellation verts sit 1e-4..1e-3
  off the adjacent fillet circles, inside the cluster inlier band
  `max(1e-3, 1e-4·R)`; at medium/fine each contaminating vert pushes the
  X/Y-family RANSAC refit RMS to ~1e-5 = 10× the 1e-6 cluster gate → the
  X/Y families are rejected there (§4 Q5). OCCT's sphere tessellation is
  asymmetric, so which families survive is per-tessellation luck.
- `filleted_cyl` STL prediction CONFIRMED: ONE patch at every level,
  R=10.0000, full_circle=True, axial span exactly 27.0000 (= 30 − rim
  fillet r=3): the torus equatorial ring joins the side band via the tangent
  seam, but the torus upper half tilts out of the band → span stops at 27.
  **A fillet TRUNCATES the recoverable axial span by its radius.**
- `plate_holes` / `twobody_cyl` STL: hole bands are disjoint components →
  recovered at EVERY level (no level-dependence; even coarse passes
  min_faces=40 with 52 facets/hole). plate_holes: 4×R=4.0000 h=10.0000;
  twobody_cyl: 1×R=10 h=30 + 4×R=4 h=10 at every level.
- `rotated_cyl` STL: hinge recovers the arbitrary (1,1,1)/√3 axis at every
  level (coarse support 52 ≥ min_fam=20). Coarse span 346.2° → genuine
  sector (full_circle=False); medium/fine → full circle. Post-fix h is
  exactly 40.0000 (see §6 bug 2: pre-fix it was 39.9757 = 40·|a|, |a|=
  0.999393, because dec=3 quantised axis rows are not unit-norm).
- reconstruct.py is **additive-only**: each cylinder patch becomes its own
  solid and they are compounded. Holes and fillets are SUBTRACTIVE features,
  so end-to-end output for filleted/holed parts is geometrically wrong even
  when segmentation is right (overlap double-counting in the compound).
  Confirmed: plate_holes recon = 4 disjoint cylinders, vol ratio 0.091.

## 3. Design options for correct fillet handling

- **A. Report-only (low risk, quick).** Classify detected cylindrical patches
  as fillet-candidates (span ~90°, adjacent plane patches, convex/concave
  orientation) and emit a feature report: R, axial extent, location, adjacent
  planes. No B-Rep output change. Useful immediately for triangle-reduction
  decisions and for telling the user "your fillets are here, radii these".
- **B. Subtractive reconstruction (the real fix, medium complexity).**
  Reconstruct the enclosing box, then CUT hole cylinders and fillet removal
  tools: per straight-edge fillet, removal = (r x r square - quarter circle)
  prism along the edge; per corner, cube-minus-sphere-octant tool. Requires
  patch classification (boss vs hole vs fillet) from angular span + adjacency
  to plane patches + outward orientation, and boolean assembly order in
  reconstruct.py. This is a reconstruct.py redesign: "emit primitives" ->
  "assemble a feature tree".
- **C. Mesh-only acceptance.** Treat fillets as tessellated detail (the
  accepted intermediate goal: triangle-count reduction without detail loss);
  never parametrize them. Honest but leaves the ultimate goal (parametric
  CAD out) unmet for filleted parts.

Recommendation: A now (cheap, informative, unblocks real-shape triage),
B as the follow-on project once real STLs confirm the tessellation densities
and fillet-on-curved-edge (torus) cases we must support.

### 3-B IMPLEMENTED (2026-12-25): assemble.py

`assemble.py` implements option B as a SEPARATE module (reconstruct.py's
additive contract is unchanged and still smoke-tested): one solid per
connected mesh component, base = component bbox box (or the boss cylinder
when a full-circumference convex patch exists), then subtract hole
cylinders / 90-deg spandrel fillet prisms / corner (cube - sphere octant)
tools. Corner-blend sphere centres Q come from a least-squares intersection
of the three fillet axis lines (measured: the fba STEP SPHERE centres sit
exactly there).

**OCC fuzzy boolean is load-bearing (FUZZ_TOL = 1e-5 mm).** The filleted-box
geometry is intrinsically degenerate for BRepAlgoAPI: spandrel side faces and
corner-tool cube faces are exactly coplanar with the base's face planes, and
fillet cylinders are tangent along the tangent lines. Without fuzzy mode the
sequential cut chain accumulates non-manifold edges (4- and 6-ancestor) and
can null a cut entirely (measured: fba coarse corner 0 removed the WHOLE
60x40x20 box). With `cut(..., tol=1e-5)` every fixture assembles to its
expected volume, BRepCheck-valid. Geometric tool overshoot was tried first
and made things WORSE (it perturbs the tangency structure); fuzzy-only is
the minimal fix. Residual: fba assembles with 8 one-ancestor edges -- these
are the sphere-face SEAM/degenerate-pole edges and are present in the real
fixture STEP too (identical count), i.e. intrinsic to the geometry, not a
defect. `check_manifold` will report NOT MANIFOLD for fba; that is the
expected characterization, not a regression.

Harness wiring: test_fixtures.py pins option-B volumes per family in
EXPECT_ASSEMBLE_VOL (true CAD volume, 1e-6 relative; fba is coarse-only --
medium/fine hit the Q5 tessellation leak) and requires the
"NOTHING TO ASSEMBLE" sentinel + no output file for zero-patch families.

### 3-C Flat-block / concave-fill gap (2026-12-28)

The additive reconstruction of the 5-10 fixture emits only two sector prisms
(R=10 and R=5, total 1963.4137 mm3), leaving out the 5 x 5 x 20 mm flat block
(500 mm3). That block is bounded by two real walls (y=0, x=5) and two internal
interfaces with the arc/sector prisms (x=0, y=5). The interfaces are not
boundary faces of the union, so the box rule sees only one plane level along
X and Y and no pure plane-based rule can emit the block.

- **(a) Implemented, retained as fallback:** keep the honest sector-only additive output and
  explicitly report unfilled volume in mm3 and percent when the total output
  volume is more than the existing 2% fidelity tolerance below the input.
  reconstruct.py labels the additive-stage diagnostic; main.py reports the
  final retained output after all fallbacks. Over-filled outputs and normal
  passing solids do not get a final unfilled-volume warning. Geometry, exit
  codes, and fidelity thresholds are unchanged.
- **(c) Implemented 2026-12-29 (see below); original proposal:** boolean-union
  sector prisms when their radial faces are coplanar with already-detected
  walls, filling the exact rectangular region analytically.
- **(b) Avoided for now:** convex-hull / tangent-plane fills risk over-filling
  and producing non-analytic results.

The existing main-pipeline subtractive fallback already recovers the complete
5-10 solid at all three detail levels (exit 0); that fallback is preserved.
In that case only the additive-stage diagnostic describes the intermediate gap.

#### Option (c) coplanar sector-union fill (2026-12-29)

Option (c) is implemented (2026-12-29) in `sector_union.py`, called by
`reconstruct.main` after sector-prism recovery and the normal fusion step.
It is geometry-driven: no fixture name, fixed dimension, or fixed axis is used.

- **Mechanism:** find partial-cylinder sector prisms sharing one extrusion axis
  and axial span, and require at least one sector radial face to be coplanar
  with a detected planar wall. Arrange the sector radial lines and detected
  side-wall lines in the cross-section, excluding tessellation chords of the
  sectors. Each bounded cell whose center lies inside the input mesh, outside
  all recovered solids, and which touches a radial line is extruded over the
  shared span. These polygonal extrusions are fuzzy-fused with the solids at
  1e-4 mm, and coplanar faces are merged with `ShapeUpgrade_UnifySameDomain`.
  No convex hull is used.
- **Gates:** accept only one valid manifold solid, no B-spline or Bezier
  surfaces, Euler characteristic matching the single input body, and both
  absolute volume error and maximum bidirectional surface deviation improved.
- **Fallback:** if no fill is found, a gate rejects the union, or an exception
  occurs, retain the previous sector-only result and its unfilled-volume
  report (option a). The existing main-pipeline subtractive fallback remains
  available.
- **Toggle:** enabled by default; `CADREV_SECTOR_UNION=0` disables it.

Results for `5-10_arc_with_flats_extruded` (true volume 2463.4954 mm3).
Deviations are input-to-output / output-to-input. The "before" additive
columns describe the intermediate sector-only result; the previous default
CLI already reached a complete solid through the subtractive fallback.

| Detail | Before additive volume | Before additive deviation (mm) | Before final CLI volume; deviation (mm); faces | After filled volume | After deviation (mm) | After volume error vs mesh |
|---|---:|---:|---:|---:|---:|---:|
| Low | 1963.4137 | 5.0000 / 3.3333 | 2463.4954; 0.0137 / 0.0157; 6 | 2463.4954 | 0.0137 / 0.0157 | +0.200% |
| Medium | 1963.4136 | 5.0000 / 3.3333 | 2463.4954; 0.0071 / 0.0107; 6 | 2463.4953 | 0.0071 / 0.0107 | +0.136% |
| Fine | 1963.4137 | 5.0000 / 3.3333 | 2463.2148; 0.0052 / 0.0044; 38 | 2463.4953 | 0.0027 / 0.0024 | +0.017% |

Before deviations above were measured across both sector-only solids. All three detail levels exit 0 before and after. The filled
additive result at every level is one valid solid with 6 faces (2 cylinders,
4 planes), Euler 2, no B-splines, and no unfilled-volume warning; the
subtractive fallback is no longer needed. Remaining deviation against the
mesh comes mainly from tessellation.

Verification: full pytest (excluding `test_gui_unit_choices_cover_known_units`)
306 passed, 10 skipped, 1 deselected, 0 failed. Regression tests are in
`tests/test_sector_union.py`, including synthetic parts of different sizes and
a rotated part; `tests/test_unfilled_volume.py` retains the fallback diagnostic
coverage with the pass disabled. Cube 20 medium, 4 Squares medium (3MF),
Angle Bracket Fillet Medium, Funnel Cake Hard, Chair Tray, and Part Holder
all exit 0 with the same volumes, face counts, and face types as `bb18243`.
Golden check: 60/63 match; the three mismatches are missing `inbox/` inputs
(Funnel Cake Hard, Funnel Cake Medium, Shoulder Pad). The 5-10 fixtures are
not pinned in the golden ledger.

## 4. Open questions for Dustin

1. Which option(s)? (A/B/C above; B is the only one that produces correct
   parametric output for filleted parts.)
2. Box-rule policy: `vol_tol=0.01` currently ACCEPTS `filleted_box4` (0.90%
   material removal) as a pure box. Is "lightly-filleted box -> box" an
   acceptable approximation, or should the box rule reject any shape whose
   plane patches don't tile a closed box? (Tighter policy = lower vol_tol or
   an extra closure check.)
3. Do incoming STLs have fillets on CURVED edges (toroidal blends) or only
   straight edges? Torus handling is not designed yet.

   **UPDATE 2026-12-27 night (first real user shapes):** Dustin's
   Angle_Bracket_Fillet family (×4 densities, manifest user_stl) shows
   BOTH new facts: (a) fillets along 45° MITER edges → 2× 135.0°-span
   cylinder patches per file at every density (span = 180° − dihedral;
   §1's "90° sector for a box edge" is not the only real case, and
   assemble.py's 90° span guard blocks the whole family — handoff §9);
   (b) E2E prims report torus patches on Medium (2) / Hard (6) — first
   real-shape torus signal; genuine toroidal blends vs detector artifacts
   unverified.
4. Typical tessellation density of incoming STLs? Fillet detectability hinges
   on facets-per-arc vs min_faces=40 (see §2). If files are coarse, we may
   need a different detector for thin fillet strips (e.g. adjacency-driven
   normal-cone analysis instead of the family-count gate).
5. **filleted_box_all level asymmetry — ACCEPT OR FIX? (2026-12-25 evening,
   MECHANISM IDENTIFIED).** Observed: coarse recovers all 12 edge fillets;
   medium/fine only the 2 Z-axis bands. Mechanism: sphere-corner-patch
   tessellation verts sit 1e-4..1e-3 off the fillet circles; the cluster
   inlier band `max(1e-3, 1e-4·R)` admits them; each contaminant pushes the
   X/Y-family RANSAC refit RMS to ~1e-5 = 10× the 1e-6 cluster gate → the
   X/Y families are rejected at medium/fine. No unambiguously correct fix
   exists: tightening the inlier-band floor below float32 ulp (R=5 → ulp ≈
   4e-7) breaks band detection generally. Current policy: ACCEPT the
   asymmetry (tests pin {coarse:12, medium:2, fine:2}); the alternative is
   a corner-sphere-aware exclusion (detect general-curvature verts and
   exclude them from circle-inlier sets) — that is real work with its own
   false-negative risk. DUSTIN: is the asymmetry acceptable, or should the
   corner-exclusion fix be scheduled?

   **UPDATE 2026-12-27 (moot — superseded by c3ae43e + wave 2).** Dustin's
   own trim-and-refit recovery (c3ae43e, hinge.py +91/−2) lifted the leak
   effect: medium now recovers all 12 true bands (4/4/4 per axis, h exact)
   and fine recovers 15 (4 X + 6 Y + 5 Z — 3 duplicate clusters with
   corner-vert-inflated spans, R off ≤7e-5, deterministic). The old pinned
   baseline {12,2,2} was therefore too pessimistic, NOT a regression; on
   Dustin's call the test expectations were re-baselined 2026-12-27 to
   {coarse:12, medium:12, fine:15} (see test_fixtures.py comments). The
   fine-level 3-cluster over-count remains a documented deficiency; the
   corner-sphere-aware exclusion above is still the clean-fix candidate if
   it ever matters.

## 5. Characterization matrix (measured 2026-12-24, post-fix code;
   box-family rows refreshed 2026-12-25 evening after the cluster-path +
   face-band-support-check work; filleted_box_all rows refreshed
   2026-12-27 post-c3ae43e + Grok wave 2)

Run: `.venv/bin/python work/characterize.py <shapes...>` (per-case
subprocess isolation; scratch artifacts in /tmp/opencode/ch_*.json).
min_fam: coarse=20, medium/fine=50 (production defaults otherwise).

| shape | input | hinge patches | R | h | full_circle | span° (c/m/f) | recon |
|---|---|---|---|---|---|---|---|
| plate_holes | STEP | 0 | — | — | — | — | EMPTY (planes: 4 X-levels → rejected) |
| plate_holes | STL c/m/f | 4 cyl | 4.0000 | 10.0000 | True | 346.2 / 357.1 / 359.4 | 4 cylinders, vol 2010.619 (= 4·π·16·10), WATERTIGHT |
| filleted_box4 | STEP | 0 | — | — | — | — | 1 box 48000, ratio 1.0090 (0.90% removal < 1% guard — §4 Q2) |
| filleted_box4 | STL c/m/f | 4 cyl | 5.0000 | 20.0000 | False | 90.0 (all levels) | 4 disjoint sector prisms, sum vol 500π=1570.796 (measured 1570.7966/61/63), MANIFOLD |
| chamfered_box | all | 0 | — | — | — | — | EMPTY (2.1% removal > 1% guard) |
| rotated_cyl | STEP | 0 | — | — | — | — | EMPTY |
| rotated_cyl | STL coarse | 1 cyl | 8.0000 | 40.0000 | **False** | 346.2 | sector prism 7733.15, ratio 0.9710 |
| rotated_cyl | STL medium | 1 cyl | 8.0000 | 40.0000 | True | 357.1 | full cyl 8042.478 (= π·64·40), ratio 1.0004 |
| rotated_cyl | STL fine | 1 cyl | 8.0000 | 40.0000 | True | 359.4 | full cyl 8042.478, ratio 1.00002 |
| twobody_cyl | STEP | 0 | — | — | — | — | EMPTY (plate: 4 X-levels; cyl: 1) |
| twobody_cyl | STL c/m/f | 5 cyl | 10 + 4×4 | 30 + 4×10 | True | 346.2→359.4 | 11435.397 (= π·100·30 + 4·π·16·10), WATERTIGHT |
| filleted_box_all | STEP | 0 | — | — | — | — | EMPTY (5.0% removal > guard; 12 cyl + 8 sphere faces invisible) |
| filleted_box_all | STL coarse | 12 cyl | 5.0000 | 10/30/50 (4 each: Z/X/Y axes) | False | 90.0 | 12 disjoint sector prisms, sum vol 2250π=7068.584 (measured 7068.5842), MANIFOLD |
| filleted_box_all | STL medium | 12 cyl | 5.0000 | 10/30/50 (4 each: Z/X/Y axes) | False | 90.0 | 12 disjoint sector prisms, sum vol 2250π=7068.583 (measured 7068.5825), MANIFOLD — post-c3ae43e, §4 Q5 update |
| filleted_box_all | STL fine | 15 cyl | ~5.0000 | 10/30/50 (Z×5, Y×6, X×4) | False | 90.0 | 15 sector prisms, sum vol 6989.6901 (pinned; ~1.1% under 2250π — 3 duplicate clusters, documented deficiency) |
| filleted_cyl | STEP | 0 | — | — | — | — | EMPTY |
| filleted_cyl | STL c/m/f | 1 cyl | 10.0000 | **27.0000** | True | 346.2→359.4 | 8482.30 (= π·100·27), ratio 0.920→0.911 |

### Findings (fillet-specific)

1. **Hinge detects full-circumference bands AND (since 2026-12-25 evening)
   partial 90-deg edge fillets.** plate_holes (4/4 holes), twobody_cyl
   (5/5), rotated_cyl (1/1), filleted_cyl side wall (1/1) are recovered at
   EVERY tessellation level; filleted_box4 now yields 4/4 bands at every
   level and filleted_box_all 12 at coarse (X/Y families drop out at
   medium/fine — §4 Q5). The recovery rides the RANSAC cluster path +
   face-band support check, NOT the family-count gate (min_fam sweep
   {50,20,8,4}: no change — the component-connectivity mechanism in §2b
   still fuses band+wall faces into one component; the cluster path is what
   extracts the circles from it).
2. **A fillet truncates the recoverable axial span by its radius.**
   filleted_cyl: h = 27 = 30 − 3 (rim fillet) exactly, all levels.
   The torus equator joins the side band through the band mask
   (|N·axis| < band_tol) but the torus upper half tilts out → span stops.
   Edge-fillet bands are NOT truncated the same way: filleted_box4's
   vertical bands span the full h=20 (the fillet runs the whole edge
   between the flat top/bottom faces); filleted_box_all's bands span
   edge_length − 2r at the corner-sphere junctions.
3. **Tessellation density fights the box rule.** filleted_box4 levels/axis
   go [2,2,2] (coarse → box accepted) → [4,4,2] (medium) → [10,10,2]
   (fine): denser tessellation puts more fillet facet normals into the X/Y
   pseudo-normal families, adding offset levels until the 2-levels-per-axis
   rule rejects. The Z family stays 2 (vertical fillets have n_z = 0).
   So "lightly filleted box → box" acceptance is resolution-DEPENDENT —
   strengthens §4 Q2 (the policy call is Dustin's). NOTE (2026-12-25):
   the STL recon for the box families now rides the hinge cylinder path
   (EXPECT_RECON_VOL pins), so this planes-path behaviour is no longer
   test-pinned for STL — it survives only in the STEP-path EXPECT_BOXES
   pins and this memo.
4. **Arbitrary axes work end-to-end.** rotated_cyl (axis ∝ (1,1,1),
   off-origin) is segmented at every level; coarse correctly reports a
   genuine sector (full_circle=False, 346.2°), medium/fine report full
   circles. Post-fix the axial span is exactly 40.0000 (§6 bug 2).
5. **Additive-only reconstruction confirmed on holes.** plate_holes recon =
   4 disjoint cylinders (ratio 0.091 of source); hole material is not
   subtracted — §3 option B remains the only correct fix. Since
   2026-12-25 evening the box families ride the same additive hinge path:
   filleted_box4 recon = 4 disjoint sector prisms (sum 500π, ratio 0.033
   of source), filleted_box_all coarse = 12 (sum 2250π) — geometrically
   incomplete by design (fillets are subtractive features; the sectors are
   the additive remnants hinge can see).

### Bugs found & fixed during characterization

1. `reconstruct.deviation_report` used
   `source_cache.setdefault(src, source_faces(src))` — setdefault evaluates
   its default EAGERLY, re-reading + re-orienting the whole source once per
   patch: O(patches × faces) OCP calls (measured: ~4 min on a 2K-tri STL,
   ~40 min on 10K, unbounded on 200K). This was the "in-process
   degradation" / pegged-core mystery (medium 13×, fine 60×). Fixed with an
   explicit membership test; per-case subprocess isolation in
   characterize.py kept as cheap robustness.
2. `hinge.py` axis candidates are quantised to dec=3 cells and are NOT
   unit-norm ((0.577,0.577,0.577) → |a| = 0.999393); `t = (P−point)·a`
   scaled the reported axial span by |a| (rotated_cyl h = 39.9757 instead
   of 40). Fixed: normalise the candidate axis in `main()` before use.
   Direction unchanged → band masks / merges / full-circle tests unaffected.
3. BLAS thread oversubscription (scipy-openblas MAX_THREADS=64 on 32
   cores): pinned OMP/OPENBLAS/MKL=1 in all entry scripts (5–48×
   slowdowns, occasional spin deadlock without it).
