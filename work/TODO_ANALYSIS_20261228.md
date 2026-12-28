# TODO analysis & solution ideas — 2026-12-28 (night)

Dustin's directive: "go through my todo list and come up with solution ideas."
There is no single TODO file, no GitHub issues/projects/gists (all verified
empty tonight), so this document treats the in-repo open-items ledgers as
the todo list: **STATE.md §7**, **work/FILLETS.md §4**, **stl_to_step_gui.md
§Future**, plus the blocked/awaiting-ruling items from the session ledger.

Each entry: current state → solution ideas (ranked; effort/risk noted) →
what an agent can do tonight vs what needs Dustin's ruling.

---

## A. User test shapes (STATE §7 #1) — intake & GT ruling

**State:** 4 user STL families registered (Chair_Tray, Tent_Frame,
Filament_Feeder, Part_Holder) + Angle_Bracket_Fillet ×4. All E2E exit-4
FIDELITY-REJECT (no crashes). Harness FAILs on 4 are real mesh/GT signals.
Still promised by Dustin: cylinders, cubes, cones, tetris blocks, pill,
football with real dimensions.

**Ideas:**
1. **GT-ruling worksheet — integrate with Dustin's new registry.** His
   `8a2fb30` `local_test_tiers.json` already sorts real parts into
   `passing` (14) / `stabilizing` (8: the 4 user families + Stock×4),
   with a documented promote/demote path. Don't build a parallel system:
   extend each registry entry with the ruling fields it lacks — `gt_source`
   (STL-is-GT vs CAD source exists), `expected_watertight`, `expected_euler`,
   `accepted_dev_mm` — and let `run_local_tests.py` XFAIL logic read them.
   Agent can scaffold the schema + populate measured values tonight;
   Dustin only fills verdict fields. (Night data point: Part_Holder input
   is not watertight, euler −23 vs registry want −22 — exactly the kind
   of field that would make this self-adjudicating.)
2. **Intake automation.** A `work/intake.py` that hashes new inbox files,
   detects family by filename prefix, computes bbox/volume/watertight/Euler,
   and appends a proposed manifest row + harness pin suggestion. Dustin
   reviews a diff, not raw files. (Routing rule already: STL→fixtures/stl/,
   STEP→top level; new inbox files ignored until Dustin rules.)
3. **Football/revolution-only policy** — CLOSED 2026-12-28 by Dustin's
   `85065c4` (dedicated `spheroid.py` analytic fallback; football
   medium/fine now exit 0). The general policy question remains for any
   FUTURE revolution-only family: keep DECLINED (honest) vs grow a
   dedicated analytic module per family (Dustin's demonstrated pattern:
   planar_polyhedra → revolved → spheroid, each a small dedicated
   fallback module wired into main.py's fallback chain).

## B. Fillet handling (STATE §7 #4; FILLETS.md §3/§4)

**State:** Option-B additive path exists (assemble.py, committed). fba-fine
resolved 2026-12-28 (12 exact fillets, exit 0). Angle_Bracket_Fillet family
shows genuine 135° miter spans + torus patches on Medium/Hard — Grok Bot
owns the general-span fillet tool per Dustin.

**Ideas:**
1. **Q2 box-rule policy** (`vol_tol=0.01` accepts filleted_box4 as a box,
   0.90% material removal): if Dustin wants strictness, add a closure
   check (plane patches must tile a closed box) rather than lowering
   vol_tol globally — lower vol_tol risks regressions on tessellated
   curved surfaces. Agent can prototype the closure check behind a flag
   and measure matrix impact; no policy change until Dustin decides.
2. **Q3 torus support:** do not design until a real toroidal-blend STL
   arrives (Angle_Bracket torus patches unverified genuine vs artifact).
   When real: same pattern as sphere/torus tools in assemble.py
   (match_rim_torus exists) — likely small.
3. **Q5 sphere-corner tessellation leak** (fba medium/fine over-count
   15 vs 12): documented deficiency; the corner-sphere-aware band
   exclusion in hinge.py fixed the fine case. A generic
   "exclude inliers within R±tol of a detected sphere corner" guard would
   cover coarse/medium too — but that's hinge.py = Grok territory. Do not
   touch; record only.

## C. Flat-block / concave-fill gap (STATE §7 #7)

**State:** Decision recorded 2026-12-28: (a) accept sector-only + report
unfilled volume NOW; (c) boolean-union sector prisms LATER; (b) convex-hull
fill avoided.

**Ideas:**
1. For (c) later: when sector prisms' radial faces are coplanar with
   detected walls, fuse via OCCT boolean before the fidelity gate. Effort
   medium; risk = boolean failures on messy tessellation → keep behind a
   flag, measure on the 5-10 fixture + full matrix before defaulting.
2. Meanwhile (a) is live: the unfilled-volume report already surfaces in
   the fidelity JSON; harness could pin the reported unfilled volume per
   fixture so regressions in fill behavior are caught. Cheap; agent can do.

## D. Analytic STEP path (STATE §7 #8)

**State:** hinge.py sees 0 cylinder patches in fixture STEP by design
(tessellated-family method). Undecided.

**Ideas:**
1. **Cheap unblock (agent-doable, low risk):** tessellate STEP → existing
   mesh path. Makes the STEP fixture work end-to-end with zero new
   reconstruction code. Needs a decision that mesh-path tolerance on
   tessellated analytic faces is acceptable (it is for fidelity purposes:
   the gate compares volumes/deviations, not patch types).
2. **Proper fix:** direct surface reader emitting cylinder/plane/sphere
   patches from analytic faces (OCCT BRepAdaptor). Bigger; only worth it
   when real STEP user parts arrive (Dustin's format guidance says STEP
   preferred for B-Rep path). Defer until a real STEP part lands.

## E. Spheroid/ellipsoid coverage gap (STATE §7 #14) — CLOSED by Dustin

**State:** RESOLVED 2026-12-28 by Dustin's `85065c4`: new `spheroid.py`
(436 lines) does analytic prolate/oblate spheroid recovery (exact
volume-weighted centroid/covariance + 7-DOF Sampson refinement, gated by
distance/volume/normal/meridian/azimuth checks) and builds exact B-Rep
Solids of Revolution (0 BSplines; oblate uses 2×180° sewn faces to dodge
an OCCT STEP round-trip volume-collapse bug). football_b10_a30 medium/
fine flipped exit 2 DECLINED → exit 0 PASS; coarse honestly stays exit 4
(chordal deficit of the 512-tri inscribed mesh even vs the GT STEP).
My earlier ideas (ellipsoid primitive / revolved.py probe) are moot.
Remaining related policy (A.3, football/revolution-only shapes) is now
moot for football itself; keep watching for the next revolution-only
family when Dustin's promised shapes arrive.

## F. .3mf → .stl conversion mode (STATE §7 #16; GUI §Future)

**State:** convert_3mf.py CLI exists (Dustin reviewed, committed). GUI
conversion mode is a future feature Dustin will redo after the GUI.

**Ideas:**
1. GUI mode = a radio button ("Convert 3mf→stl") that swaps the command
   template to `convert_3mf.py` with the chosen flags; units drop-down
   already exists for the STL path and maps to `--units` there. Low risk;
   agent can implement behind the existing template mechanism + pin with a
   smoke test on DISPLAY=:0.
2. Dark mode + distinct DECLINED vs ERROR status (GUI §Future): both are
   GUI-local; agent can do overnight. Dark mode via ttk theme colors;
   DECLINED status row color distinct from ERROR (exit 2 vs 1/4).

## G. Human workflow / driver design (STATE §7 #13)

**State:** 3-step plan proposed 2026-12-25 evening; awaiting Dustin's
go-ahead; do not start without it.

**Ideas (for Dustin's decision):** the plan is sound; the missing piece is
a **single exit-code semantics table** in README (0=OK 1=ERROR 2=DECLINED
3=USAGE 4=FIDELITY) + a `cadrev file.stl` driver that wraps main.py with
SUCCESS/PARTIAL/DECLINED wording. Agent can draft the driver as a
proof-of-concept in work/ (not main path) so Dustin can judge the shape
without committing pipeline changes.

## H. Repo hygiene (STATE §7 #5)

**State:** .git = 51 MB, fixtures = 85 MB. LFS not urgent.

**Ideas:** threshold policy — introduce LFS only when .git > 200 MB or a
single file > 50 MB. Record the threshold in STATE so the decision is
pre-made, not re-litigated nightly. Agent can add one line to STATE §7.

## I. Blocked / awaiting Dustin (no agent action; record-only)

- Chair Tray E2E exit 4 — Grok's domain. Latest data point (014fe8e):
  out 760,399.87 mm³ (rel −0.37%), dev 10.99 mm, still exit-4.
- **Tent_Frame E2E — RESOLVED 2026-12-28 by Dustin's `8cd52f7`.** New
  `tubular_joint.py` (919 lines) recovers the 3-way orthogonal tubular
  corner joint as pure-analytic B-Reps: exit 4 → **exit 0 PASS** (−0.014%
  vol, Euler −2→−2 exact, 135 faces 62 CYL/44 PLANE/24 TORUS/5 SPHERE,
  0 BSplines, dev 2.8890 vs limit 2.9098). History: tracker drift at
  `b044f5f` had already moved it 35.46M mm³ (+1792%) → 1.75M mm³
  (−6.51%); `8cd52f7` closes it. The harness FAIL line for Tent_Frame is
  the INPUT mesh's volume-vs-GT check (rel 1.4e-3) — unchanged by his
  fix, still a GT-ruling item.
- **Filament_Feeder not watertight (input mesh) — GT ruling needed.**
  UPDATE `b044f5f` (Dustin): E2E reconstruction now +0.053% vol (was
  −96.48%), 6/6 exact Euler/genus, 847 pure-analytic faces, 0 BSplines —
  still exit 4 on the deviation limit (2.8 mm vs limit). The harness
  FAIL is the INPUT mesh's watertightness, unchanged by his fix.
- Part_Holder reader weld — **verify whether Dustin's edbe17c resolved it**
  (harness run in progress tonight; result appended to STATE).
- football/revolution-only policy — see A.3.
- **Deviation-number semantics differ between the two trackers** (verified
  2026-12-28 night, not a defect): `work/runs.csv` max_dev_mm = max over
  ALL fidelity blocks in the run (worst observed; Filament_Feeder 165.42);
  Dustin's `run_local_tests.py` max_dev = max within the FINAL fidelity
  block only (last judgment; Filament_Feeder 19.00, Part_Holder 2.48 vs
  tracker 107.41). Chair_Tray/Tent_Frame agree exactly (single dominant
  block). Do not chase the difference as drift; runs.csv semantics stay
  append-only as-is.

## J. Night verification data points (2026-12-28)

- Full pytest at cf532d9 (= edbe17c + GUI commit): **189 passed**.
- test_fixtures.py harness: exit 1, exactly the 4 known user-GT FAILs
  (Chair_Tray rel 5.8e-3, Filament_Feeder not watertight, Part_Holder
  not watertight/euler −23 vs −22, Tent_Frame rel 1.4e-3); 56 OK.
- Dustin's `run_local_tests.py`: smoke **117 PASS / exit 0**; medium
  **231 PASS / 0 FAIL / exit 0**; full **279 PASS / 4 FAIL / 8 XFAIL /
  exit 1** — the 4 FAILs are the known user-GT fixture-harness checks,
  the 8 XFAILs are the stabilizing real parts (exit 2/4 by design).
  First full-tier run of Dustin's harness: everything else green.

---

*Prepared by the overnight agent, 2026-12-28. Nothing in this document
changes policy; items marked "Dustin's call" stay blocked until he rules.*