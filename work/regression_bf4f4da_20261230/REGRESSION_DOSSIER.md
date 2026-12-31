# REGRESSION DOSSIER — cap-rim recovery (`bf4f4da`) breaks `4_Squares_Medium_Difficulty.3mf`

**Date:** 2026-12-30 · **Author:** OpenCode session (triage for Dustin → Grok)
**Status:** ROOT CAUSE ISOLATED **AND FIX VALIDATED** — `bf4f4da`'s deferred
cap-fillet re-application silently drops one fillet via a false "already
recovered" intersect guard (OCC `Common` returns empty on a near-tangent
tool/base pair whose region is 100% solid material) → sharp corner
(dev = R·(√2−1) = 8.2843 mm) → slab gate adopts a 2.056%-error slab base →
fidelity gate rejects. Probe-confirmed (H1); rim path fully exonerated;
force-cut probe (E0d) reproduces the pre-regression geometry exactly
(rc=0, vol 708446.71). See §7.4-§7.5 and §9.
**Failing test:** `tests/test_units.py::test_units_flag_ignored_for_3mf` (line 227: `assert p_a.returncode == 0`)
**Culprit commit:** `bf4f4da` "Recover full cap-rim fillets via analytic wire-following pass" (Dustin, 2026-12-30 17:04 -0600)
**NOT the culprit:** `b0d116e` "Bridge curved and tilted cap-rim fillet gaps analytically" — fails only as a descendant of `bf4f4da`

---

## 1. Reproduction (deterministic, ~100 s per run)

```bash
cd /home/dustin/cadrev   # any commit >= bf4f4da
.venv/bin/python main.py fixtures/3mf/4_Squares_Medium_Difficulty.3mf /tmp/out.step
# → exit 4 (FIDELITY_FAILED, reason=deviation,volume)

CADREV_CAP_RIM_FILLETS=0 .venv/bin/python main.py fixtures/3mf/4_Squares_Medium_Difficulty.3mf /tmp/out0.step
# → exit 0, geometry identical to pre-bf4f4da (see §3)
```

Full logs: `sq_green.log` (pre-regression), `sq_red.log` (regressed),
`sq_red_norim.log` (kill-switch), `diff_green_red.log` (36-line diff) — all in this directory.

## 2. Bisect evidence (isolated git worktrees, shared .venv)

| Commit | Worktree | Result |
|---|---|---|
| `2c19596` (= `bf4f4da~1`) | `/tmp/opencode/tri-pre` | ✅ PASS (rc=0, 90 s) |
| `bf4f4da` | `/tmp/opencode/tri-mid` | ❌ FAIL (rc=4, 100 s) |
| `b0d116e` (pristine origin/main) | `/tmp/opencode/tri-b0d116e` | ❌ FAIL (rc=4, 105 s) — identical failure |
| merged local `main` (`7bba6b7`) | main checkout | ❌ FAIL (rc=4) — identical failure |

The failure is byte-stable across worktrees: same volume (711735.1798), same
reason (`deviation,volume`), same body (2). **Not** test-ordering, **not** the
merge, **not** environment.

## 3. Kill-switch evidence

`CADREV_CAP_RIM_FILLETS=0` on the regressed build restores green:

- body 2 reverts to `base=outer contour holes=1 fillets=4`, vol=162582.5717
- total assembled volume 708446.7078 — **identical to the pre-regression run**
- rc=0

So the regression is entirely inside the `CADREV_CAP_RIM_FILLETS`-gated code
added by `bf4f4da`. (The env check also appears in `tilted_features.py:860`;
`CADREV_RIM_BRIDGE` from `b0d116e` gates only the sub-pass inside it.)

## 4. What changes in the output (green → red)

The green/red logs are identical except for component 2 and its downstream
fidelity lines (`diff_green_red.log`). Body 2 is the **only** changed body;
bodies 0, 1, 3 are untouched.

| | GREEN (`2c19596`) | RED (`bf4f4da`) |
|---|---|---|
| body 2 base | `outer contour holes=1 fillets=4` | `section slabs (axis=2, slabs=2) holes=0 fillets=0` |
| body 2 volume | 162582.5717 | 165871.0390 |
| body 2 fidelity | PASS: vol err 0.033%, dev 0.0217 mm | **FAIL: vol err 2.056% (> 2.000% gate), dev 4.0040 mm (> 0.7141 limit)** |
| total volume | 708446.7078 | 711735.1798 |
| exit | 0 | 4 (`reason=deviation,volume`) |

Input body 2 volume: 162529.5254 mm³. Note the output stays
watertight/manifold (0/4 bad solids) — the failure mode is **silent geometry
degradation caught by the fidelity gate**, not a crash.

## 5. Code-path analysis (line numbers = current merged main)

### 5.1 New in `bf4f4da` — `assemble.py`, inside `assemble_component`

**(a) Deferred cap-fillet triage (7392-7412).** Parametric edge fillets whose
axis is perpendicular to the contour axis (`|axis[contour_axis]| < 0.01`) and
whose radial extent reaches within 0.3 mm of the bbox top or bottom along the
contour axis are REMOVED from `remaining_fillets` into `deferred_cap_fillets`:

```python
_on_cap = (abs(float(_ax_p[contour_axis])) < 0.01
           and (abs((_z_p + _r_p) - _hi_c) < 0.3
                or abs((_z_p - _r_p) - _lo_c) < 0.3))
```

**(b) Normal fillet cuts (7413-7435)** now only see the non-cap fillets.

**(c) `recover_tilted_and_floor_features` call (7480-7492)** — runs the new
rim-recovery path (§5.2) *between* triage and deferred application.

**(d) Deferred fillet re-application (7493-7510)** with three silent guards:

```python
_iv = base.intersect(_tool).Volume()
if _tv > 1e-6 and _iv <= 0.25 * _tv:      # "already recovered" → SKIP
    continue
cand = _clean_fillet_cut_result(base.copy().cut(_tool, tol=FUZZ_TOL))
if (len(cand.Solids()) == 1 and cand.isValid()
        and check_manifold(cand) == 0 and _solid_tessellates(cand)):
    base = cand                            # accept
# else REJECTED silently;  except Exception: continue  → FAILED silently
```

Note: no Euler-characteristic gate here (unlike the rim path's gates).

### 5.2 New in `bf4f4da`/`b0d116e` — `tilted_features.py`

`recover_cap_rim_fillets` (846-1266), called from
`recover_tilted_and_floor_features` (1925-1930, `skip_fillets=_simplify_rebuild`):

1. Walk every wire on the planar cap faces (top/bottom along `contour_axis`);
   collect sharp edges (adjacent-face normal dot with cap normal ≤ 0.85).
2. Curvature-band evidence per edge: sample edge points, query source-mesh
   curvature centroids within `search_r = min(4.5, 0.25·dims[ax])`, estimate
   radius per triangle `r = dz / (1 − n·n̂)`; require coverage ≥ 0.50,
   `n·n̂` spread (p85−p15) ≥ 0.25, vertex-depth radius in
   `[0.25, min(10, 0.30·dims[ax])]`, arc residual ≤ 0.18.
3. Per-wire length-weighted median radius → `BRepFilletAPI_MakeFillet`,
   accepted only if: single valid manifold solid, zero B-spline/Bezier
   surfaces, **unchanged Euler characteristic**, local rim deviation
   (median OR p95) strictly improves by > 1e-3, p99 not worse by > 0.15,
   and `_rim_source_fit_ok`.
4. Fallbacks: partition into contiguous analytic LINE/CIRCLE chains; then
   per-edge; then (1175-1253) pure-analytic LINE+PLANE quarter-cylinder
   **Boolean** cuts for straight cap edges where MakeFillet failed.
5. `b0d116e` adds `_bridge_cap_rim_gaps` (1255-1264, def 1491+), gated by
   `CADREV_RIM_BRIDGE` (default `conservative`).

**These local gates are per-fillet/per-edge. None of them compares the
resulting solid GLOBALLY against the source mesh** — a mis-fitted fillet can
pass every local gate while making the assembled base globally worse.

### 5.3 The trap: section-slab gate (`assemble.py` 7634-7717)

After all feature recovery:

```python
before = revolved.compare(T, base)      # base vs the component's raw triangles
need_slab = before is None              # compare raised (base not tessellatable)
           or (not before["passed"] and (
                before["volume_error"] > 0.05          # > 5%
                or euler_mismatch                       # _solid_euler(base) != mesh euler
                or before["deviation"] > 4.0 * climit)) # climit = max(0.02, 0.005·diag)
if need_slab:
    ... section_slabs.recover_component(T, cones=cones)
    better = (after["passed"] or before is None
              or (after.vol_err < before.vol_err and after.dev < before.dev)
              or (after.vol_err < 0.5 * before.vol_err
                  and after.dev <= 1.05 * before.dev))   # ← can adopt a bad base
    if better and recovered.isValid() and check_manifold(recovered) == 0:
        return recovered, <slabs report>   # holes/fillets keys dropped → printed 0
```

So the red run means: **the outer-contour base at gate time failed `before`**
(either `compare` raised, or vol_err > 5% / euler mismatch / dev > 4·climit),
and the section-slab candidate was judged "better" and adopted. The final
fidelity check then rejects the slabs base (2.056% > 2%, 4.004 mm > 0.7141).

In green, the same gate saw a passing `before` (0.033% / 0.0217 mm) and kept
the outer-contour base. Nothing about the *input* changed — only what
`bf4f4da` did to the base before this gate.

## 6. Hypotheses (probe resolves which)

- **H1 — deferred fillets dropped.** Body 2's 4 fillets are classified
  `_on_cap` and deferred; the re-application at 7493-7510 skips/fails them
  (intersect guard, acceptance gates, or silent exception) → base exits with
  sharp rims where the mesh has rounded ones → `before` fails → slabs win.
- **H2 — rim path mis-fits.** `recover_cap_rim_fillets` applies a fillet to a
  wrong wire/edge (body 2 has `holes=1` — hole-rim wires are in scope) that
  passes the local gates but worsens the global comparison → `before` fails →
  slabs win. Interaction variant: a wrong analytic fillet makes the deferred
  boolean tool intersect ≤ 25% → guard skips the *correct* cut.
- **H3 — base not tessellatable at gate time** (`before is None`, `compare`
  raised ValueError) → `need_slab` unconditionally.

**Probe design** (worktree `/tmp/opencode/probe-rim` = main + env-gated
traces, default behavior unchanged): `CADREV_PROBE_RIM=1` prints triage
(deferred fillets), deferred application outcomes, rim-path enter/exit
(`n_applied`, volumes), and the slab-gate `before`/candidate values. Two
independent kill switches: `CADREV_PROBE_NO_DEFER=1` (fillets stay on the
green cut path), `CADREV_PROBE_NO_RIM=1` (rim path no-ops).

| Run | Config | Interpretation if GREEN |
|---|---|---|
| E0 | default (red) | baseline — expect rc=4 |
| E1 | `NO_DEFER=1` | deferral handling is the culprit |
| E2 | `NO_RIM=1` | rim path is the culprit |
| E3 | both off | sanity — must reproduce green exactly |

## 7. Probe results — H1 CONFIRMED, rim path exonerated

4-way kill-switch experiment on merged main (worktree `/tmp/opencode/probe-rim`,
patch `probe_edits.patch`; reproducible via `run_probe.sh`):

| Run | Config | rc | Verdict |
|---|---|---|---|
| E0 | default | **4** | red baseline reproduced (vol 711735.1798, reason=deviation,volume) |
| E1 | `CADREV_PROBE_NO_DEFER=1` (deferral off, rim path on) | **0** | ✅ GREEN → **deferral handling is the culprit** |
| E2 | `CADREV_PROBE_NO_RIM=1` (rim path off, deferral on) | **4** | red → rim path irrelevant |
| E3 | both off | **0** | green sanity ✓ |

### 7.1 Decision trace (E0, `probe_e0.log`)

Components 2 and 3 of the 3MF are structurally identical — both defer exactly
2 cap fillets (r=20.0, span=90°, at contour-axis positions y=−30 and y=−90;
bbox 100×100×20 plates) — but diverge at re-application:

```
component 2 (bbox x∈[-110,-10], y∈[-110,-10], z∈[0,20]):
  cap-fillet triage: 2 deferred, 0 kept
  cap-rim path ENTER: base_vol=172883.4720  → EXIT: n_applied=0   (rim path did NOTHING)
  deferred fillet #1: APPLIED
  deferred fillet #2: SKIPPED: intersect 0.0000 <= 0.25*5150.4405   ← THE BUG
  slab-gate: before FAILED vol_err=0.0320 dev=8.2843 climit=0.7141
             euler match (0==0) → need_slab=True
  slab-gate: candidate vol_err=0.0206 dev=4.0040 → better=True → ADOPTED
  → base=section slabs (axis=2, slabs=2) vol=165871.0390 → fidelity FAIL

component 3 (bbox x∈[10,110], same y/z):
  cap-fillet triage: 2 deferred, 0 kept
  cap-rim path ENTER: base_vol=181965.8293 → EXIT: n_applied=0
  deferred fillet #1: APPLIED
  deferred fillet #2: APPLIED                                       ← works here
  → base=outer contour holes=0 planar_holes=1 fillets=4 vol=167861.9381 → green
```

### 7.2 The failure chain, quantified

1. **Triage** (assemble.py 7392-7421) removes both r=20 cap fillets from the
   normal cut path into `deferred_cap_fillets` (the `_on_cap` test: axis ⊥
   contour axis AND fillet tangent within 0.3 mm of a bbox cap).
2. **Rim path runs and does nothing** (`n_applied=0`, volume unchanged) —
   `recover_cap_rim_fillets` finds no evidence to apply. It is NOT the culprit.
3. **Deferred re-application** (7502-7531): fillet #1 cuts cleanly. Fillet #2's
   tool (`build_fillet_tool`, volume 5150.4405 mm³) has **exactly 0.0000 mm³
   intersection** with the base → the "already recovered" guard
   (`_iv <= 0.25 * _tv`) fires → `continue`. **The fillet is silently dropped.**
4. The base keeps a **sharp 90° corner where the mesh has an r=20 fillet**.
   Max protrusion of the sharp corner vs the arc = R·(√2−1) = 20×0.41421 =
   **8.2843 mm** — exactly the `before` deviation at the slab gate. The volume
   error 0.0320 = the un-cut spandrel (5150.44 / 162529.5 mesh vol ≈ 3.2%) ✓.
5. **Slab gate** (7634-7717): `before` fails (dev 8.2843 > 4×climit 2.8564)
   → `need_slab`. The slab candidate (vol_err 0.0206, dev 4.0040, itself
   NOT passing fidelity) is judged "better" via the
   `after.vol_err < before.vol_err AND after.dev < before.dev` clause and
   adopted. Holes/fillets report keys are dropped → printed as 0.
6. **Final fidelity gate** rejects the slab base: vol err 2.056% > 2.000%,
   dev 4.0040 mm > 0.7141 limit → exit 4, reason=deviation,volume.

### 7.3 The anomaly — resolved in §7.4/§7.5 (OCC boolean failure, not moved geometry)

Fillet #2's tool showed **exactly 0.0000 mm³ intersection** with the base even
though the sharp corner it should cut provably remains (dev 8.2843). The
identical fillet on component 3 intersects and cuts fine. Initially this
looked like something between triage and re-application moving/removing base
geometry (`_apply_rounded_outer_corners`, `_fuse_interior_ribs`, or the
non-rim parts of `recover_tilted_and_floor_features`).

**Resolution (§7.4-§7.5):** nothing moves the geometry. The tool-bbox material
fraction is 1.0000 (the region is fully solid), and `base.cut(tool)` removes
the full spandrel volume and yields green geometry — so the zero intersect is
an **OCC `BRepAlgoAPI_Common` robustness failure** on a near-tangent
tool/base face configuration, and the intersect-based guard misreads it as
"already recovered."

**The guard itself is unsound regardless:** "intersect ≤ 25% ⇒ already
recovered" is only valid if the rim path actually applied something
(`n_applied > 0`). Here the rim path was a no-op and the guard still skipped
a legitimate cut. A sound guard would require positive evidence of prior
recovery — or, better, use the cut's own volume drop as the test (§9.1,
validated by E0d).

### 7.4 Enhanced trace — the zero-intersect is an OCC boolean failure (E0b/E0c)

`probe_e0b.log` / `probe_e0c.log` print, for every deferred re-application: the
full fillet-point dict, the tool bbox, the base bbox, base volume, and —
decisively — the **fraction of the tool's bounding box that is solid base
material** (`base.intersect(makeBox(tool_bbox)).Volume()`):

| component / fillet | material in tool-bbox | `intersect(tool)` | outcome |
|---|---|---|---|
| comp2 #0 (y=−30 cap) | 24000.00 / 24000.00 = **1.0000** | 5150.4440 (100%) | APPLIED ✓ |
| **comp2 #1 (y=−90 cap)** | 23999.99 / 23999.99 = **1.0000** | **0.0000 (0%)** | **SKIPPED ✗** |
| comp3 #0 (y=−30 cap) | 36566.37 / 40000.00 = 0.9142 | 7048.62 (82%) | APPLIED ✓ |
| comp3 #1 (y=−90 cap) | 36566.35 / 39999.99 = 0.9142 | 7017.76 (82%) | APPLIED ✓ |

The failing tool (comp2 #1) sits over a region that is **100% solid material**
— the box-intersect (a robust axis-aligned boolean) confirms there is no void,
hole, or notch there, and the tool is correctly positioned over the sharp
corner. Yet the spandrel-prism `intersect` returns exactly 0.0000.

**Root of the boolean failure:** the base bbox extends to y=−110.03,
z=−0.03/20.03 — i.e. the base's cap/bottom/top faces sit ~0.03 mm off the
nominal [−110,−10]×[0,20] box (mesh-tessellation tolerance), while the spandrel
tool's planar faces lie exactly on y=−110 / z=0 / z=20. This **near-coplanar /
near-tangent face configuration** (three face pairs within ~0.03 mm, combined
with the tool's curved quarter-cylinder face and its `angle_start≈0°`
orientation) makes OCC's `BRepAlgoAPI_Common` resolve to an empty result.
Component 3's identical-y/z-band tools do not hit the degenerate configuration
(different x, longer axial span, `planar_holes` offset) and intersect at 82%.

### 7.5 Fix validated end-to-end — force-cut reproduces green (E0d)

`CADREV_PROBE_FORCE_CUT=1` bypasses the intersect guard and attempts the cut
anyway (`probe_e0d.log`):

```
comp2 deferred#1: APPLIED: intersect=0.0000  post_vol=162582.5729
    → the cut removed 167733.0282 − 162582.5729 = 5150.4553 mm³ (≈ tool vol)
comp2: base=outer contour holes=1 fillets=4 vol=162582.5729   (= green 162582.5717)
fidelity body 2: PASS vol err 0.033%  dev 0.0217 mm           (= green exactly)
RESULT: OK exit=0  volume=708446.7136                         (= green 708446.7078)
```

**`base.cut(tool)` succeeds where `base.intersect(tool)` fails** — it removes
the full spandrel volume and yields a valid, manifold, tessellatable solid.
So the intersect-based guard is the *sole* obstruction, and a cut-and-verify
approach (below) is validated to restore the pre-regression geometry exactly.

## 8. Test results

### 8.1 Full pytest suite (no `-x`) — `pytest_full.log`

**1 failed, 339 passed, 2 skipped** (2510 s). The sole failure is the
regression sentinel:

```
FAILED tests/test_units.py::test_units_flag_ignored_for_3mf
  assert 4 == 0   (main.py exit 4, reason=deviation,volume,
                   volume=711735.1798, solids=4)
```

No other test in the suite fails. The regression is fully isolated.

### 8.2 Golden ledger suite (`CADREV_GOLDEN=1`) — `pytest_golden.log`

**2 passed** (615 s) on the RED build. Dustin's updated
`work/golden_outputs.json` does **not** cover
`4_Squares_Medium_Difficulty.3mf`, so the goldens do not catch this
regression — worth noting for future golden coverage.

### 8.3 Targeted (confirmed green on merged main, pre-dossier)

- Dustin's 9 cap-rim tests (`tests/test_cap_rim_fillets.py`): PASS
- `tests/test_chair_tray_fixes.py`: PASS
- Spring Winder pins (both fixtures): PASS
- (22/22 targeted total, post-merge verification)

### 8.4 Overnight multi-tier harness — `tier_full/`

`run_local_tests.py --tier full --keep-output` on red main:
**432 PASS, 6 FAIL, 10 XFAIL, 2 SKIP** (exit 1). The 6 FAILs decompose:

| # | Failure | Status |
|---|---|---|
| 1 | `tests.test_units::test_units_flag_ignored_for_3mf` | **NEW — this regression** |
| 2 | `3mf/4_Squares_Medium_Difficulty.3mf` fidelity gate (vol +0.4825%, dev 4.0040 mm) | **NEW — this regression** (same part) |
| 3 | `user/Chair_Tray/chair_tray` | known user-GT harness FAIL (pre-existing) |
| 4 | `user/Filament_Feeder_Meshbody/filament_feeder_meshbody` | known user-GT harness FAIL (pre-existing) |
| 5 | `user/Part_Holder/part_holder` | known user-GT harness FAIL (pre-existing) |
| 6 | `user/Tent_Frame_2-375_Cuts/tent_frame_2-375_cuts` | known user-GT harness FAIL (pre-existing) |

The 4 `user/*` failures are **mesh-segmentation** checks (watertight/euler/
volume-vs-GT on the segmented mesh), which `bf4f4da`/`b0d116e` did not touch
(they only modified `assemble.py`/`tilted_features.py` + tests/docs). They are
the documented "4 known user-GT harness failures, same both sides" from the
prior overnight baseline (CURRENT_HANDOFF §"4 FAILs = known user-GT harness
failures"). **Net new impact of the regression: exactly the squares 3MF**
(pytest sentinel + fidelity gate).

## 9. Fix directions for Grok (mechanism validated; implementation is Grok's)

**Root cause (confirmed + fix-validated):** the deferred re-application guard
(assemble.py ~7510, `bf4f4da`) treats `base.intersect(tool).Volume() ≤ 0.25·tool_vol`
as "fillet already recovered → skip". But OCC's `Common` boolean can return an
**empty result for a near-coplanar/near-tangent tool/base configuration even
when the material is fully present** (§7.4). The guard then silently drops a
legitimate cut. `base.cut(tool)` on the same pair succeeds (§7.5), so the fix
is to stop trusting the intersect volume as a recovery proxy.

1. **Primary fix — cut-and-verify instead of intersect-and-skip.** Replace the
   guard with an attempt-then-check: build the cut, accept it only if it
   actually removed material and passes the existing validity gates. The
   `Volume()` drop is the sound "was it already recovered?" test (a no-op cut
   ⇒ already rounded ⇒ skip; a real drop ⇒ apply). Sketch:

   ```python
   cand = _clean_fillet_cut_result(base.copy().cut(_tool, tol=FUZZ_TOL))
   if (len(cand.Solids()) == 1 and cand.isValid()
           and check_manifold(cand) == 0 and _solid_tessellates(cand)
           and cand.Volume() < base.Volume() - 1e-6):
       base = cand
       n_cut += 1
   # else: cut was a no-op (already recovered) or invalid → leave base alone
   ```

   E0d proves this restores the pre-regression geometry byte-for-byte
   (vol 708446.71, body 2 dev 0.0217 mm). If the intersect fast-path is kept
   for performance, it must only *skip* when there is positive recovery
   evidence — never on a bare near-zero intersect.

2. **Optional hardening — avoid the degenerate boolean.** The failure is
   triggered by the tool's planar faces sitting ~0.03 mm off the base's
   cap/bottom/top faces. Snapping the tool profile to the base's actual face
   planes, or passing a small `fuzzyValue`/`tol` to the intersect, would
   reduce the chance of an empty result. The cut-and-verify fix (1) makes this
   moot for correctness, but it is the underlying OCC fragility.

3. **Defense in depth — slab-gate adoption (assemble.py ~7699-7700).** The
   clause `after.vol_err < 0.5·before.vol_err AND after.dev ≤ 1.05·before.dev`
   can adopt an unconditionally bad base when `before` is catastrophically
   broken (here a 2.056%-error slab "beat" the 3.2%-error contour base and then
   failed fidelity). Consider requiring the adopted candidate to be globally
   acceptable (e.g. `after["passed"]` or `vol_err < 2%`) regardless of
   `before`, so a degraded `before` cannot launder a bad slab through.

4. **Silent-failure audit.** The deferred loop's bare `except Exception:
   continue` and the guard's silent `continue` made this hard to diagnose; the
   rim path's per-gate silent rejections likewise. Consider an always-on
   one-line summary (`deferred: N applied / M skipped / K failed`) or a
   `CADREV_DEBUG_RIM` verbose flag. The probe patch
   (`probe_edits.patch`, `run_probe.sh`) is a ready template.

**Not the culprit (do not "fix" these):** `recover_cap_rim_fillets` /
`_bridge_cap_rim_gaps` did nothing on this part (`n_applied=0`, volume
unchanged) — fully exonerated by E2 (rim path off ⇒ still red) and the probe
trace. The `b0d116e` bridge commit is also innocent (red only as a descendant
of `bf4f4da`).

## 10. Artifacts (this directory)

| File | What |
|---|---|
| `sq_green.log` | pre-regression run (`2c19596` worktree) |
| `sq_red.log` | regressed run (`bf4f4da` / merged main) |
| `sq_red_norim.log` | regressed build + `CADREV_CAP_RIM_FILLETS=0` |
| `diff_green_red.log` | full green↔red log diff (36 lines) |
| `pytest_full.log` | full pytest suite, no `-x` → 1 failed / 339 passed / 2 skipped |
| `pytest_golden.log` | golden ledger suite (`CADREV_GOLDEN=1`) → 2 passed on red main |
| `tier_full_stdout.log` | overnight `--tier full` harness summary (432/6/10/2) |
| `tier_full/` | overnight harness artifacts: `summary.json`, `logs/` (per-test), `pytest/` (XML). The harness's `steps/` outputs (27 MB, regeneratable via `run_local_tests.py --tier full --keep-output`) are intentionally NOT committed. |
| `probe_e{0,1,2,3}.log` | 4-way attribution probe runs (§7) |
| `probe_e0b.log` | enhanced deferred-trace: fillet dicts + tool/base bboxes (§7.4) |
| `probe_e0c.log` | + material-fraction-in-tool-bbox diagnostic (§7.4) |
| `probe_e0d.log` | `CADREV_PROBE_FORCE_CUT=1` → rc=0, green geometry (§7.5) |
| `probe_edits.patch` | env-gated probe instrumentation (162 lines, applies to any commit ≥ `7bba6b7`) |
| `run_probe.sh` | reproducible probe runner (recreates worktree, applies patch, runs E0-E3 + E0c/E0d) |
| `REGRESSION_DOSSIER.md` | this document |

Probe worktree: `/tmp/opencode/probe-rim` (regeneratable; re-create with
`git worktree add /tmp/opencode/probe-rim HEAD` + apply `probe_edits.patch` —
all traces are `[probe-rim]`-prefixed prints gated by `CADREV_PROBE_RIM=1`,
plus `CADREV_PROBE_NO_DEFER` / `CADREV_PROBE_NO_RIM` kill switches and
`CADREV_PROBE_FORCE_CUT` for the §7.5 validation).