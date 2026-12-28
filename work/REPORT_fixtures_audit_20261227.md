# Fixture audit — every input under `fixtures/` through `main.py` E2E

- **Date:** 2026-12-27/28 — audit run at HEAD `26b3f0d` (Dustin's `e2942ae` hinge corner-sphere exclusion + `26b3f0d` full-round-top ribs / wall bosses).
- **Method:** all 137 model files under `fixtures/` (`*.step` top-level, `3mf/`, `stl/`, `synthetic_plates/`, `synthetic_revolved/`) run through `main.py` with default settings (`OMP_NUM_THREADS=1`, auto min_fam), 30-min timeout each, 8 parallel workers. Volume compared to `fixtures/manifest.json` ground truth (1% tolerance). Per-file logs: `/tmp/opencode/audit_logs/`; raw results: `/tmp/opencode/audit_results_run2_fixed.json`.

## Verdict summary

| Verdict | Count | Meaning |
|---|---|---|
| **OK (exit 0)** | 85 | processed; 79 volume-verified vs ground truth (<=1%), 6 no manifest GT to compare |
| **FIDELITY-REJECT (exit 4)** | 33 | fidelity gate rejected the reconstruction (by design) |
| **DECLINED (exit 2)** | 19 | pipeline ran but produced no reconstructable solids |
| ERROR / TIMEOUT | 0 | no crashes, no timeouts |

Exit-code contract: 0 OK / 1 ERROR / 2 DECLINED / 3 USAGE / 4 FIDELITY. No exit-1 or exit-3 occurred on fixture inputs.

*Post-audit addition (2026-12-28):* `fixtures/stl/Funnel_Cake_Hard_Difficulty.stl` (Dustin) arrived after this run — current `fixtures/` inventory is 138 model files. Its E2E: exit 4 (FIDELITY_REJECT) — see Funnel Cake section below.

## FIDELITY-REJECT (exit 4) — gated by design

Output volumes below are the *rejected* reconstructions main.py retains for inspection; rel err vs manifest GT shows how far off the gate caught.

| File | out vol | GT vol | rel err |
|---|---|---|---|
| `3mf/tetris_T__fine.3mf` | 332025.2322 | 32000.0 | 9.38e+00 |
| `synthetic_revolved/spherical_cap.step` | 4188.7902 | 904.7786842338596 | 3.63e+00 |
| `synthetic_revolved/nested_cone_torus_ring.step` | 104351.2436 | 52125.26316416082 | 1.00e+00 |
| `synthetic_revolved/hemisphere.step` | 7238.2295 | 3619.114736935442 | 1.00e+00 |
| `synthetic_plates/plate_mitered_rounds.step` | 261.7994 | 96339.49745463798 | 9.97e-01 |
| `synthetic_plates/plate_blind_cone.step` | 1206.3716 | 81587.25684204303 | 9.85e-01 |
| `synthetic_plates/plate_varied_fillets.step` | 1421.223 | 90338.9365740117 | 9.84e-01 |
| `filleted_box_all.step` | 4188.7902 | 45592.18224617533 | 9.08e-01 |
| `filleted_cyl.step` | 1243.5702 | 9311.555491169072 | 8.66e-01 |
| `synthetic_revolved/cylinder_through_bore.step` | 7402.2033 | 28815.887768516644 | 7.43e-01 |
| `synthetic_revolved/tiered_spherical_cavity.step` | 4247.4333 | 15335.160939722979 | 7.23e-01 |
| `synthetic_revolved/tiered_solid.step` | 9126.9377 | 31640.179564093873 | 7.12e-01 |
| `synthetic_revolved/tiered_solid_rotated.step` | 9126.9377 | 31640.179564093873 | 7.12e-01 |
| `synthetic_revolved/tiered_blind_bore.step` | 9126.9377 | 29833.763788279746 | 6.94e-01 |
| `synthetic_revolved/tiered_through_bore.step` | 9126.9377 | 29048.36562488229 | 6.86e-01 |
| `synthetic_revolved/tiered_through_bore_rotated.step` | 9126.9377 | 29048.36562488229 | 6.86e-01 |
| `synthetic_revolved/tiered_stepped_bore.step` | 9126.9377 | 28775.047064019986 | 6.83e-01 |
| `pill_R5_L20.step` | 1047.1976 | 2094.3951023931954 | 5.00e-01 |
| `synthetic_revolved/hollow_sphere.step` | 8674.9845 | 5801.4744336291515 | 4.95e-01 |
| `synthetic_revolved/stepped_dome_rotated.step` | 7238.2295 | 13483.715669207399 | 4.63e-01 |
| `synthetic_revolved/torus_fillet_spherical_dome_rotated.step` | 8343.6252 | 14857.750086662736 | 4.38e-01 |
| `synthetic_revolved/cylinder_dome.step` | 7238.2295 | 12666.901579274054 | 4.29e-01 |
| `synthetic_revolved/cylinder_dome_rotated.step` | 7238.2295 | 12666.901579274054 | 4.29e-01 |
| `synthetic_revolved/cone_spherical_cap_rotated.step` | 21676.1503 | 15568.894192945534 | 3.92e-01 |
| `synthetic_revolved/cylinder_dome_through_bore_rotated.step` | 7238.2295 | 11767.48089223107 | 3.85e-01 |
| `synthetic_revolved/cylinder_spherical_zone.step` | 7238.2295 | 11479.387201192309 | 3.69e-01 |
| `synthetic_revolved/capsule_rotated.step` | 14476.4589 | 16286.016316209498 | 1.11e-01 |
| `synthetic_revolved/cone_torus.step` | 19553.3747 | 17995.00057556129 | 8.66e-02 |
| `synthetic_revolved/cone_torus_rotated.step` | 19553.3747 | 17995.00057556129 | 8.66e-02 |
| `filleted_box4.step` | 48000.0 | 47570.796326794894 | 9.02e-03 |
| `stl/cone_R10_H25__coarse.stl` | 2617.9939 | 2617.993877991494 | 8.41e-09 |
| `stl/Stock.stl` | 21940.3145 | — |  |
| `stl/Stock_with_A3_v2.step` | 11035.2987 | — |  |

## DECLINED (exit 2)

| File | GT vol |
|---|---|
| `chamfered_box.step` | 47000.0 |
| `cyl_R10_H30.step` | 9424.77796076938 |
| `football_b10_a30.step` | 12566.370614359172 |
| `plate_holes.step` | 21989.380701702532 |
| `rotated_cyl.step` | 8042.47719318987 |
| `stl/Stock_A3_Simple.step` | — |
| `stl/Stock_A3_Very_Simple.step` | — |
| `stl/football_b10_a30__coarse.stl` | 12566.370614359172 |
| `stl/football_b10_a30__fine.stl` | 12566.370614359172 |
| `stl/football_b10_a30__medium.stl` | 12566.370614359172 |
| `synthetic_plates/plate_mixed_fillets.step` | 82086.5840131754 |
| `synthetic_plates/plate_mixed_holes.step` | 78730.34259602589 |
| `synthetic_plates/plate_pocket_step.step` | 68393.62842102151 |
| `synthetic_plates/plate_slot_hole.step` | 60700.973656735856 |
| `synthetic_plates/plate_stepped_notched.step` | 54711.947012028184 |
| `synthetic_revolved/cylinder_cylindrical_cavity.step` | 20106.192982974673 |
| `tetris_L.step` | 24000.0 |
| `tetris_T.step` | 32000.0 |
| `twobody_cyl.step` | 31414.158662471913 |

## Exit 0, no ground truth in manifest

- `3mf/4_Squares_Medium_Difficulty.3mf`
- `3mf/Funnel Cake Test.3mf`
- `stl/5-10_arc_with_flats_extruded_fine_detail.stl`
- `stl/5-10_arc_with_flats_extruded_low_detail.stl`
- `stl/5-10_arc_with_flats_extruded_medium_detail.stl`
- `stl/Funnel_Cake_Medium_Difficulty.stl`

## Funnel Cake family — Dustin GT vs measured mesh (PENDING his verification)

Dustin supplied GT 2026-12-28: Medium 3.644e5, Easy 3.640e5, 'Very Easy' 3.662e5 mm^3; bbox 100x100x100 for all. Measured (trimesh, all watertight, bbox 99.991 x 99.996 x 100.000):

| File | tris | euler | mesh vol | Dustin GT | delta |
|---|---|---|---|---|---|
| `fixtures/stl/Funnel_Cake_Easiest_Difficulty.stl` | 3506 | -4 | 366089.9444 | 3.662e5 | +0.03% |
| `fixtures/stl/Funnel_Cake_Very_Easy_Difficulty.stl` | 3908 | -6 | 365360.4570 | 3.655e5 | +0.038% |
| `fixtures/stl/Funnel_Cake_Easy_Difficulty.stl` | 4730 | -10 | 363902.6858 | 3.640e5 | +0.027% |
| `fixtures/stl/Funnel_Cake_Medium_Difficulty.stl` | 9692 | -10 | 364317.1949 | 3.644e5 | +0.023% |
| `fixtures/stl/Funnel_Cake_Hard_Difficulty.stl` | 19642 | -10 | 360120.1082 | 3.602e5 | +0.022% |
| `fixtures/3mf/Funnel Cake Test.3mf` | 4730 | -10 | 363902.6857 | (= Easy geometry) | — |

**Observation (RESOLVED 2026-12-28):** Dustin's GT numbers all sit ~+0.025% above the mesh volumes (consistent slicer/CAD offset). His 'Very Easy' 3.662e5 was a **mislabeled Easiest** number — he confirmed this himself ('I had the wrong name, use my number for easiest'); it matches the Easiest mesh (366090, +0.03%) far better than the Very_Easy file's (365360, +0.23%). All five ladder files promoted to fixtures/stl/ per his routing policy (stl -> fixtures/stl, step -> fixtures top level); Easiest/Easy/Medium/Hard registered + harness-pinned (rel 2.2-3.0e-4). Very_Easy GT supplied 2026-12-28 (3.655e5; mesh 365360.4570, pin rel 3.8e-4) — ladder COMPLETE, 5/5 pins. E2E ladder: Easiest 366193.53 / Very_Easy 365460.65 / Easy 363994.95 / Medium 364405.31 / Funnel Cake Test.3mf 363994.55 all exit 0; Hard exit 4 (fidelity gate, genus 6->0). Also per Dustin 2026-12-28: 5-10_arc_with_flats_extruded.step deleted from git; Stock_A3_Simple / Stock_A3_Very_Simple / Stock_with_A3_v2 .step moved fixtures/stl/ -> fixtures/ top level (fixtures/stl/ now step-file-free).

**Hard (received 2026-12-28):** first Funnel_Cake E2E failure — exit 4 (FIDELITY_REJECT): input 360,120.1082 mm^3 -> output 285,975.2805 (err 20.589%), Euler -10 -> 2 (genus 6 -> 0), max dev 21.09 mm. The Hard file is geometrically far denser than its siblings (20,475 hinge rows, 7,668 merged hinge directions; R=2.5/12.5/25 cylinder patches, several near-full 350-356 deg spans); the reconstruction collapses the genus-6 topology to a single genus-0 solid and the gate correctly rejects it. Mesh sanity registered + harness-pinned (volume pin passes at rel 2.2e-4); E2E fidelity is the open item. Full-family ladder volumes: Easiest 366,089.94 > Very_Easy 365,360.46 > Medium 364,317.19 > Easy 363,902.69 > Hard 360,120.11.

**Scale note (Dustin, 2026-12-28):** Fusion 360 displays the Easiest STL as 3.661e8 mm^3 (~1 m cube) — the classic unitless-STL import scale issue: exactly 1000x volume / 10x linear vs the true 3.661e5 mm^3. The file itself is correct at mm scale (all four Funnel Cake files: watertight, bbox 99.991 x 99.996 x 100.000, consistent volumes); no repo fix needed. Spelling audit: 'Easiest' is spelled correctly and consistently everywhere it appears (only tracked mention: work/OVERNIGHT_BRIEF.md:54, matches the real filename).

## Notable findings

1. **fba-fine RESOLVED** (Dustin's `e2942ae`): `filleted_box_all__fine.stl` now E2E exit 0 — verified independently: volume 45592.1821 (0.000% err), max dev 0.0129 mm, WATERTIGHT/MANIFOLD. The corner-sphere-aware hinge exclusion also eliminated the 15-patch fragmentation (now 12 exact 90° bands) and the Null-TopoDS corner-tool bool.
2. **ABF family all exit 0** (verified at `fea1e24`/`26b3f0d`): volumes within 0.03% of Dustin's GT.
3. **`tetris_T__fine.3mf` exit 4** (was RC=1 crash pre-`20415ac`): the 17°-span crash class is fixed; the 12-body PrusaSlicer plate now reaches the per-body fidelity gate: 12 -> 12 solids, 9 PASS / 3 FAIL (body 1 volume error 91.0%, bodies 8/9 ~3-4% with 2-4 mm deviation) — rejected by design.
4. **`tetris_L.step` / `tetris_T.step` (top-level STEP inputs) DECLINED** while all 6 tetris STL counterparts pass — the STEP path declines these (no reconstructable cylindrical/plane patches found at default min_fam).
5. **`Stock_A3_Simple.step` moved exit 4 -> exit 2** between audit runs (run 1 at `fea1e24` vs run 2 at `26b3f0d`) — behavioural change from Dustin's two commits; both are non-OK, contract-clean.
6. **`fixtures/stl/5-10_arc_with_flats_extruded.step` deleted on disk, still tracked in git** (uncommitted working-tree deletion; an identical file exists in `inbox/`). Not touched by this audit — Dustin's call whether to `git rm` the tracked copy.
7. **Systematic STEP-vs-mesh asymmetry on synthetic families:** all 23 `synthetic_revolved/*.step` fail (22x exit 4, 1x exit 2) while all 23 `__medium.stl` pass; all 8 `synthetic_plates/*.step` fail (5x exit 2, 3x exit 4) while all 8 `__fine.stl` pass. The B-Rep STEP path is stricter than the mesh path on these families (known asymmetry; top-level fixture .step inputs are mixed — 3 OK, 5 DECLINED, 4 exit 4).

