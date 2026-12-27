# HANDOFF: primitives.py mesh seed criterion is tessellation-scale dependent

- **Date:** 2026-12-26
- **Status:** RESOLVED 2026-12-26/27 — fix landed upstream as cf81620
  (density-scaled fallback seeds), pulled locally and verified on the full
  fixture matrix (76 OK / 0 FAIL). See §12 Resolution; residual risks there.
- **Severity:** real detection miss (user-visible wrong volume), plus latent
  fragility in both detectors
- **Repo:** /home/dustin/cadrev (local `main` canonical; origin =
  git@github.com:DustinDoyle/STL-to-STEP.git; NEVER push without Dustin)

## 1. Problem

`primitives.py`'s mesh-path seed criterion for BOTH detectors — sphere
(primitives.py:257) and torus (primitives.py:792), identical expression:

```python
wN = np.linalg.eigvalsh((dN.T @ dN) / float(len(Nf)))
if wN[2] < 1e-4 or wN[1] < 0.05 * wN[2]:
    continue
```

uses an **absolute** eigenvalue floor (`1e-4`) on the face-normal covariance
of each face's depth-2 adjacency ring. That floor is not
tessellation-invariant: as the mesh is refined, the 2-ring geodesic patch
shrinks, the spread of face normals over the patch falls, and the covariance
eigenvalues fall with it. Measured law: **median wN[2] × n_faces ≈ constant**
for a fixed shape (filleted_cyl: 11.5 / 10.2 / 9.8 across coarse/medium/fine
— three density decades, product constant to ~15%). So `wN[2] ∝ 1/n_faces`,
and the absolute floor acts as a **hard face-density cutoff**: any shape/level
tessellated above ~1e5 faces (for this curvature scale) produces zero seeds
and the detector returns [] via the early-out (primitives.py:795-796).

**Confirmed user-visible miss:** `filleted_cyl__fine.stl` (201,276 faces)
detects **0 tori** (coarse/medium correctly detect 1). Consequence in the
option-B assembler: the prims-path assembled volume is 8482.300176 vs
manifest 9311.555491 (rel 8.9e-2) — the rim-fillet torus cut never fires.

**Latent:** the sphere detector shares the same formula. filleted_box_all
fine survives with a ~1% margin (borderline seed wN[2] = 1.01e-4 vs floor
1e-4; 506 seeds total). One more refinement step, or a different shape, and
sphere detection fails identically. This is not hypothetical — it is the
fcyl-fine failure mode observed from the other side.

## 2. Code locations (all in primitives.py unless noted)

| line | what |
|---|---|
| 257 | sphere seed gate: `if wN[2] < 1e-4 or wN[1] < 0.05 * wN[2]` |
| 792 | torus seed gate: identical expression |
| 795-796 | torus early-out `if not seeds: return []` — the fcyl-fine failure point |
| 224-232 | sphere-path prefilter (adjacent-normal dots ≥ 0.9995 → not curved); the torus path has NO equivalent prefilter |
| 329-335 | sphere angular-coverage gate `wU[1] < 0.015` on UNIT-SPHERE direction covariance — **scale-invariant** (directions are normalized); this is the model for a scale-free fix |
| 757-759 | docstring: min_verts=12 exists because "a 7-parameter torus can interpolate an 8-vertex ellipsoid pole cap (football_b10_a30 coarse)" — evidence the gates were tuned against fixture false-positives before |

## 3. Mechanism, quantified

- Seed test: eigenvalues of the face-normal covariance over the depth-2
  face-adjacency ring of face f. Doubly-curved (elliptic/hyperbolic) patches
  get 2 substantial eigenvalues; planes get ~0; cylinder/cone walls get 1
  (caught by the ratio test `wN[1] < 0.05·wN[2]`).
- The 2-ring covers a fixed NUMBER of faces, so its geodesic area shrinks as
  tessellation density grows; normal spread ∝ patch extent × curvature;
  covariance eigenvalues ∝ spread². Net: **wN[2] ∝ 1/n_faces** (verified:
  filleted_cyl median wN[2] = 2.47e-2 @ 464 faces, 1.19e-3 @ 8,564,
  4.87e-5 @ 201,276 — product 11.5 / 10.2 / 9.8).
- The ratio test (`wN[1] ≥ 0.05·wN[2]`) IS scale-invariant (median ratio
  0.28-0.36 at all three filleted_cyl levels). Only the absolute floor is
  density-dependent. fcyl-fine: 1,859 faces pass the floor, 169,133 pass
  the ratio, **pass_both = 0** (the two tests reject disjoint populations;
  identifying the 1,859 is an open question — §8).

## 4. Measured evidence (2026-12-26, this session)

Detection counts, full fixture matrix (S=spheres, T=tori), all levels:

| family | coarse | medium | fine |
|---|---|---|---|
| chamfered_box | 0/0 | 0/0 | 0/0 |
| cone_R10_H25 | 0/0 | 0/0 | 0/0 |
| cube_20 | 0/0 | 0/0 | 0/0 |
| cyl_R10_H30 | 0/0 | 0/0 | 0/0 |
| filleted_box4 | 0/0 | 0/0 | 0/0 |
| **filleted_box_all** | **8/0** | **8/0** | **8/0** (level-stable; fine borderline, §1) |
| **filleted_cyl** | **0/1** | **0/1** | **0/0 ← THE MISS** |
| football_b10_a30 | 0/0 | 0/0 | 0/0 (tripwire holds) |
| pill_R5_L20 | 2/0 | 2/0 | 2/0 (level-stable) |
| plate_holes | 0/0 | 0/0 | 0/0 |
| prism96_R5_H40 | 0/0 | 0/0 | 0/0 |
| rotated_cyl | 0/0 | 0/0 | 0/0 |
| tetris_L / tetris_T | 0/0 | 0/0 | 0/0 |
| twobody_cyl | 0/0 | 0/0 | 0/0 |

Seed counts under the combined criterion (filleted_cyl): coarse 464 faces →
390 seeds; medium 8,564 → 6,844; fine 201,276 → **0**.

Gate-relaxation sweep on filleted_cyl fine (proves the failure is upstream
of every tunable gate — the seed criterion is hardcoded, not an API param):
default → 0 tori; max_rel_resid=1e-1 → 0; min_faces=2/min_verts=3 → 0;
min_profile_rings=1/min_span_deg=1 → 0; normal_cos_tol=0.5 → 0;
max_seeds=4000 → 0; ALL relaxed simultaneously → **0**. Do not waste time
tuning max_rel_resid/min_faces/etc. — they cannot reach the seed stage.

football_b10_a30 fine: 91,849 faces pass the seed stage (spheroid is doubly
curved everywhere) — its correct 0/0 outcome is enforced DOWNSTREAM by the
sphericity/residual gates, not by seeding. After any floor change, football
must stay 0/0 (STATE §7 #14 tripwire).

Prims-path assembled volumes (Part B, hinge→prims doc→assemble, STEP
re-imported): pill exact at all 3 levels (rel 1.2e-8 / 5.9e-9 / 3.9e-10);
filleted_cyl coarse/medium exact (1.8e-8 / 6.7e-9), fine 8482.300176
(rel 8.9e-2 ✗ — the miss); filleted_box_all coarse exact (4.3e-9),
medium/fine 47416.2975/47416.2977 (rel 4.0e-2 ✗); football/cube_20:
"NOTHING TO ASSEMBLE" sentinel at all levels (0 hinge patches).

fba medium/fine interaction with the hinge-side Q5 leak (FILLETS.md §4 Q5):
hinge-only assemble gives 47892.699124/47892.699090 (2 patches); the prims
path removes 476.40 mm³ (→ 47416.30) but still sits +4% over manifest
(45592.182246). Coarse is exact on both routes. The prims path is doing
real work at medium/fine — it is the incomplete Q5 base that keeps the
volume off-manifest, not the sphere cuts.

Detection timing (performance note): cost scales superlinearly with mesh
density — filleted_cyl fine 100.7s+103.2s (spheres+tori), pill fine
117.1s+165.4s, fba fine 105.3s+111.6s, football fine 99.7s+130.5s.
`detect_tori` re-runs `detect_mesh_spheres` internally (sphere-face
exclusion), so torus families pay ~2× sphere-detection cost. If the fixture
suite pins detection at all levels, the fine-level tasks grow by ~100-280 s
each (suite wall ~8 min → ~11-12 min at TF_WORKERS=8). Dustin's call on
medium-only vs all-levels pinning.

## 5. What is NOT the cause (ruled out)

- Not a tunable threshold: full gate-relaxation sweep → still 0 (§4).
- Not sphere-face exclusion: filleted_cyl fine detects 0 spheres, so the
  `sph` mask passed to detect_mesh_tori is empty.
- Not the residual/span/size acceptance gates: unreachable — the seed stage
  returns [] before any of them runs.

## 6. Constraints any fix must satisfy

1. **Planes must stay rejected.** The absolute floor is what rejects planar
   patches: for a plane wN = (0,0,0), and the ratio test alone passes them
   (0 < 0·0 is false → `continue` not taken → plane becomes a seed). Any
   fix that removes/relativizes the floor needs an independent plane
   rejection (e.g. the sphere path's dots.min() ≥ 0.9995 prefilter at
   :224-232, which the torus path lacks).
2. **Negative controls are the regression gate.** After any change, the full
   45-row detection table (§4) must reproduce: all 0/0 families stay 0/0
   (cone especially — cone walls must not become sphere/torus seeds),
   football stays 0/0, pill stays 2/0, fba stays 8/0.
3. **Full suite is the end-to-end gate:** `TF_WORKERS=8 .venv/bin/python
   test_fixtures.py` (~8 min) must stay 76/0, and pytest
   `tests/test_pipeline.py` 14 passed.
4. **primitives.py is Dustin's file** — get his go-ahead before changing it.

## 7. Fix options (for Dustin / the receiving agent)

- **A. Scale-normalize the floor:** make the criterion density-invariant,
  e.g. floor on `wN[2] · n_faces` (the §3 product is ~10-11.5 for
  filleted_cyl across all levels — a floor on the product, or on
  `wN[2] / mean_eigenvalue_scale`, would be tessellation-invariant).
  Calibrate the constant against the fixture matrix, not one shape.
- **B. Ratio-only criterion + plane gate:** drop the absolute floor, add an
  explicit planarity rejection (dots-based prefilter like :224-232, or a
  floor on eigenvalue SUM relative to mesh scale). Riskiest for cylinder/cone
  false-positives on tiny patches; needs the full negative-control sweep.
- **C. Leave as-is, document as known limitation:** the fixture pin (in
  progress, STATE §7 #15) records measured behavior — filleted_cyl fine
  would be pinned (0,0) with a root-cause comment. Cheapest; enshrines the
  miss as "expected" until someone revisits.

Option A looks best-principle (the :329-335 unit-sphere gate shows the
scale-free pattern already exists in this file); option C is what happens
by default this session if no decision is made. **Dustin's call.**

## 8. Open questions for the fixer

- The 1,859 filleted_cyl-fine faces that pass the absolute floor but fail
  the ratio test (wN[1] ≤ 4.9e-5): which population are they? Candidates:
  cylinder-wall faces, torus inner-equator (K<0 saddle band), torus-cylinder
  seam faces. The repro script below prints the breakdown; 5 minutes of
  digging would sharpen §3.
- Why does filleted_box_all fine survive (borderline 1.01e-4) while
  filleted_cyl fine dies? Expected answer: corner-sphere patches have higher
  curvature (smaller radius → larger normal spread per patch). Confirm before
  relying on it — the margin is 1%.
- Performance: detect_tori's internal detect_mesh_spheres re-run doubles
  torus-family detection cost. A combined `detect(path) -> (spheres, tori)`
  sharing one sphere pass would halve it. primitives.py surface change →
  Dustin's approval.

## 9. Repro (self-contained; /tmp is ephemeral — this block is the source of truth)

Run from the repo root with `.venv/bin/python`. BLAS pinning included.

```python
# repro_seed_scale.py — all §3/§4 measurements in one script
import sys, os, io, contextlib
for v in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS",
          "NUMEXPR_NUM_THREADS", "BLAS_NUM_THREADS"):
    os.environ[v] = "1"
sys.path.insert(0, "/home/dustin/cadrev")
os.chdir("/home/dustin/cadrev")
import numpy as np
import hinge, primitives

def ring_eigs(path, dec=6):
    """Per-face 2-ring normal-covariance eigenvalues (un-gated)."""
    with contextlib.redirect_stdout(io.StringIO()):
        N, C, vids, vxyz = hinge.load_faces(path, dec)
    n_faces = len(N)
    adj = primitives._build_adj(n_faces, hinge.adjacency(vids))
    W = []
    for f in range(n_faces):
        ring = primitives._k_ring(f, adj, depth=2)
        if len(ring) < 4:
            W.append(None); continue
        Nf = N[ring]
        dN = Nf - Nf.mean(axis=0)
        W.append(np.linalg.eigvalsh((dN.T @ dN) / float(len(Nf))))
    return n_faces, W

for lv in ("coarse", "medium", "fine"):
    p = f"fixtures/stl/filleted_cyl__{lv}.stl"
    n, W = ring_eigs(p)
    w2 = np.asarray([w[2] for w in W if w is not None])
    ok = sum(1 for w in W if w is not None
             and w[2] >= 1e-4 and w[1] >= 0.05 * w[2])
    print(f"{lv:7s} faces={n:7d} pass_both={ok:7d} "
          f"w2_med={np.median(w2):.3e} w2_max={w2.max():.3e} "
          f"product(w2_med*n)={np.median(w2)*n:.1f}")
# Expected (2026-12-26): coarse pass_both=390 w2_med=2.47e-2 product=11.5
# medium pass_both=6844 w2_med=1.19e-3 product=10.2
# fine   pass_both=0    w2_med=4.87e-5 product=9.8
```

Gate-relaxation sweep (proves §5): call `primitives.detect_mesh_tori(N, C,
vids, vxyz, **kw)` on filleted_cyl fine with kw = each gate relaxed in turn
and all-at-once (setup as in repro above); every variant returns [].

## 10. Hard rules for the receiving agent

- `.venv/bin/python` only. NEVER read/print raw .stl/.obj/.ply/.step/.brep —
  inspect via hinge.load_faces / trimesh / OCP scripts.
- Scratch scripts in /tmp/opencode (EPHEMERAL — anything worth keeping goes
  in the repo, e.g. this file).
- Validate watertight/manifold/volume (re-import the exported STEP) before
  calling CAD output done.
- NEVER `git push` without Dustin's explicit go-ahead. NEVER `git add`
  inbox/MP5_Stock_A3_*.step (18 MB). `out/` and `inbox/` are gitignored.
- Flat repo layout is load-bearing — do not move modules.
- Read work/STATE.md at session start; update it and commit locally before
  handing off. test_fixtures.py is the fixture suite (76 checks, ~3 min wall
  post-upstream perf commits, TF_WORKERS=8); tests/test_pipeline.py is pytest
  (14 checks).
- primitives.py and test_fixtures.py changes: Dustin's approval required
  (both are his files / adopted upstream).

## 11. Related state

- work/STATE.md §7 #15: the fixture pinning work (this session) recorded
  measured detection counts per family×level in test_fixtures.py
  (EXPECT_PRIMS). filleted_cyl fine was pinned (0,0) WITH a pointer to
  this handoff; cf81620 landed and flipped that entry to bare (0,1) —
  §12 Resolution below.
- FILLETS.md §4 Q5: the hinge-side analog of the tessellation leak
  (filleted_box_all medium/fine hinge finds only 2 Z-band patches). Same
  root phenomenon (tessellation density changes what the segmenters see),
  different code.
- STATE §7 #14: football spheroid negative control — must stay 0/0.
- This session's raw measurement data: /tmp/opencode/pin_prims_results.json
  (45 detection rows + 15 assemble rows) — EPHEMERAL; the tables in §4 are
  the durable copy.

## 12. Resolution (2026-12-26/27)

**Fix:** `cf81620` (Dustin, upstream): "Add density-scaled fallback seeds
for dense sphere and torus meshes" (55+/18- across primitives.py +
test_fixtures.py). Mechanism verified in code (primitives.py):

- `_dense_seed_floor(n) = min(1e-4, 1/max(n,1))` (:105-112).
- Torus seed loop (:804-842): the RATIO test `wN[1] >= 0.05*wN[2]` is
  applied first (:816); ratio-passers with `wN[2] < 1e-4` are collected as
  fallback candidates only when `wN[2] >= fallback_floor` (:818-821); the
  fallback engages only `if not seeds` (:823-824), and when spheres exist
  the fallback rings are re-checked excluding sphere faces (:825-834). The
  fallback relaxes ONLY the absolute floor — never the ratio test. The
  sphere detector got the analogous fallback in the same commit.
- Test pins: EXPECT_PRIMS filleted_cyl = (0,1) at all levels
  (test_fixtures.py:248).

**Verification:** full fixture matrix pulled at cf81620 → GREEN 76 OK /
0 FAIL, 183 s wall TF_WORKERS=8 (/tmp/opencode/suite_cf81620.log).
fcyl-fine (201,276 faces) now detects the rim torus; the §1 fine-level
miss is gone.

**Probe program** (Dustin-approved synthetic mixed-density probes; scratch
scripts/logs in /tmp/opencode/ — EPHEMERAL, the tables/facts below are the
durable copy):

### Risk #1 (mixed-density meshes can still miss dense curved regions)

Empirically CONFIRMED as a risk, but the boundary is numerical, not a face
count:

- Probe matrix (probe_mixed_density.py/.log): T0/T1/T2/T2b MATCH (both
  tori detected, order-independent); T3 DIFFERS — B2=(25,12.5)@128k
  detected with only 2,351/128k faces + a near-duplicate
  (24.4244,12.4723)/447 faces (rel=6.3e-5, survives `_dedup_tori` because
  d_center=0.8063 > 0.75 tol); T4 (1M torus alone) → 0 tori; T5/T6
  (mixed with 1M B) miss B; T7/T7b/T7c (500k alone/mixed) → 0 tori.
- Seed-gate frac scan (probe_density_scan.py/.log, R10/r5): frac≥1e-4 =
  1.000 @250k faces, 0.299 @500k, 0.000 @1M. At 250k frac=1.0 yet
  detection still fails → the miss is DOWNSTREAM of seeding, not seed
  starvation. T4 trace (probe_t4_trace.py): the fallback DID fire (838,502
  fallback seeds ≥ floor) — fallback suppression is ruled out; the final
  residual gate (rel = rms/r ≤ 1e-4) kills every candidate (degenerate
  fits: R0≈0.1-0.7, one negative R0=−19.98 vs truth 15).
- NEW — detection flips on ABSOLUTE GEOMETRY SCALE, not BLAS threading
  (probe_blas_scale.py/.log, 2×2 @500×200=200k faces): R15/r7.5 → 1 torus
  100% coverage, identical with BLAS pinned (=1) and default; R10/r5 → 0
  tori in BOTH modes. All detector tolerances scale with r, so the
  detector is mathematically scale-invariant — the flip is float rounding
  noise deciding a borderline outcome. (probe_real_density.py with BLAS=1
  showed 0 tori at 125k-1M for R10/r5 while the unpinned R15/r7.5 matrix
  detected 200k: consistent, the earlier "BLAS sensitivity" was this scale
  effect misattributed.)
- B2's partial coverage is intrinsic, not a body-body interaction
  (probe_t3_alone.py: B2 alone → 5 fragments, 882/128k faces = 0.7%).
- CONCLUSION: every mixing variant missed the dense body (≥500k faces), so
  risk #1 is real — but there is NO clean face-count threshold: detection
  at ≳128k faces is chaotic in (face count × absolute geometry scale ×
  face ordering). It is a numerical-stability boundary in the
  fit/refine/residual stage; no seed-stage fix (cf81620 included) can or
  should chase it, and fixture pins cannot encode it.

### Risk #2 (sphere prefilter upstream of fallback)

CONFIRMED mechanistically AND empirically:

- Code: the prefilter (primitives.py:239-241, `dots.min() >= 0.9995`)
  rejects a face when any adjacent-normal angle ≤ acos(0.9995) = 1.812°.
  When no face passes, `curved=[]` → early `return []` BEFORE seeding /
  fallback — the cf81620 fallback lives downstream and can never fire.
- Empirical (probe_sphere_prefilter.py/.log): S0 (60×30 sphere): all
  3,480 faces pass the prefilter → detected. S1 (400×200): 0 faces pass
  (min-dot 0.999877) → 0 spheres. Boundary at n_u ≈ 180-200 (180×90 all
  pass, 200×100 all rejected): a HARD threshold, not density-gradual.
- CONCLUSION: dense sphere meshes (≳190 u-segments) are missed regardless
  of mixing. Latent (no current fixture hits it); it is a prefilter design
  question for Dustin — do not change primitives.py without his go-ahead.

### Residual risks / open items after the fix

- Risk #1's boundary is chaotic by nature; nothing to pin. If dense-body
  misses ever surface on real parts, the lever is the fit/refine stage
  (Dustin's file), not the seed gates.
- Risk #2 prefilter: hard threshold at n_u≈180-200; only matters for
  sphere meshes finer than ~190 u-segments.
- STATE §7 open items #1/#4/#7/#8/#13/#14 remain awaiting Dustin's
  decisions.

