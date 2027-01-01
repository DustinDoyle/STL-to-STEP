# OPEN QUESTIONS & DECISIONS FOR DUSTIN — consolidated sweep, 2026-12-31

_2026-12-31 (night III, documentation session). Dustin asked for ONE place
with **every still-relevant question and decision from every work branch and
every document**, with all pertinent details and references to document +
line number. This is that place. Nothing here has been acted on — every item
is blocked on Dustin unless marked otherwise._

**Sources swept (all read in full or to the relevant section):**
- `work/STATE.md` (historical ledger; §7 open-items list at lines 3174–3417;
  session entries through the 2026-12-31 night entry)
- `work/CURRENT_HANDOFF.md` (diagnose branch `b920dd3`, main-repo checkout;
  §3 open items at lines 944–973)
- `/home/dustin/cadrev-fix-spring-winder-exit0/work/CURRENT_HANDOFF.md` + `STATE.md` (fix branch
  `fix/spring-winder-exit0` @ `fa9475b`; night-II block)
- `/home/dustin/cadrev-planar-decimation/work/CURRENT_HANDOFF.md` (feature
  branch `feature/planar-decimation` @ `42e2ed7`, pushed; §3 at lines
  677–705)
- `work/FILLETS.md` §4 (lines 222–272), `stl_to_step_gui.md` §Future (lines
  94–101), `work/TODO_ANALYSIS_20261228.md` (kept live per Dustin)
- `work/SPRING_WINDER_ROOT_CAUSE_20261231.md`,
  `work/regression_bf4f4da_20261230/REGRESSION_DOSSIER.md`,
  `work/OCCT_TOLERANCE_FIX_HANDOFF.md`, `work/OCCT_TOLERANCE_QUIRK.md`,
  `work/OCCT_TOLERANCE_TRACE_20261231.md`,
  `work/pcurve_heal_candidate_20261231.md`
- NEW this session: `work/GROK_BRIEF_spring_winder_parametric_20261231.md`
  (the Spring Winder parametric mission brief)

**Branch state (verified 2026-12-31; push column updated after the same-
night push per Dustin's go-ahead):**

| Branch | Tip | Location | Pushed? |
|---|---|---|---|
| `main` | `bdeba26` | — | yes (== origin/main) |
| `diagnose/spring-winder-quality` | `f637d4d` | `/home/dustin/cadrev` (checkout) | **YES 2026-12-31** |
| `feature/planar-decimation` | `42e2ed7` | `/home/dustin/cadrev-planar-decimation` | yes (per `9ce4744`) |
| `fix/spring-winder-exit0` | `3a7e9bb` (fa9475b + docs) | `/home/dustin/cadrev-fix-spring-winder-exit0` (worktree) | **YES 2026-12-31** |

> 2026-12-31 reboot rescue: the fix-branch worktree moved out of
> `/tmp/opencode` to `/home/dustin/cadrev-fix-spring-winder-exit0`; ~1.5 GB
> of scratch rescued to `/home/dustin/cadrev-artifacts/tmp-rescue-20261231/`
> (README maps it); four regeneratable scratch worktrees + `fresh_clone`
> removed after verification. Permanent scratch pad going forward =
> `/home/dustin/cadrev-scratch/` (see AGENTS.md).

**Reply format:** anything works — inline answers ("Q1: A. Q2: push both.
Q20: not yet.") or a new dated STATE entry. Items are independent.

---

## A. Spring Winder exit-0 branch (tonight's work — `fix/spring-winder-exit0` @ `fa9475b`)

### Q1. Golden-output ledger: options (A)/(B)/(C) — THE decision blocking a clean handoff

Default-on decimation recovery flips exactly 2 of the 64 `work/golden_outputs.json`
entries (both exit 4 → 0):
- `cone_R10_H25__coarse`: fidelity-reject → decimated STEP ≈ input.
- `Filament_Feeder_Meshbody`: retained parametric output was 18 solids /
  3,048.83 mm³ (3.5% of input volume — "garbage"); decimated output is
  6 solids / 86,652.83 mm³ ≈ input mesh — **arguably MORE faithful**
  (refs: fix-worktree `work/CURRENT_HANDOFF.md` lines 165–170).
- football/spheroid pins UNCHANGED (the spheroid branch's fidelity failure
  early-returns BEFORE the decimation hook — by design; lines 171–175).
- The other 4 non-zero ledger entries are `.step` inputs (extension gate
  excludes them; lines 176–177).

Options (fix-worktree handoff lines 177–189):
- **(A)** keep default-on + regenerate the 2 entries via
  `.venv/bin/python work/gen_golden.py`. NOT done: the ledger is a pinned
  corpus contract — regenerating is Dustin's call.
- **(B)** default-off: flip the `run(decimation_recovery=...)` kwarg default
  to False and re-pin `tests/test_spring_winder_fixes.py` to pass
  `decimation_recovery=True` (fixtures then exit 0 only via the Python API /
  a future CLI flag).
- **(C)** a narrower gate — **no principled mesh-level distinction found**:
  the fallback's success criterion "decimated STEP ≈ input" holds for every
  sound mesh, so cone/Filament_Feeder cannot be excluded without a policy
  line (lines 186–189).

Until decided: the opt-in golden check (`CADREV_GOLDEN=1`) mismatches on
exactly those 2 entries — **EXPECTED, not a regression; the check is skipped
by default, so the default suite stays green** (lines 190–192; full-suite
status at lines 229–233: 414 passed / 10 skipped / 0 failed).

### Q2. ~~Push go-ahead for the two local branches~~ — **ANSWERED 2026-12-31: PUSHED**

**Answer (Dustin, 2026-12-31: "Please push the development branch and main
to github"):** `diagnose/spring-winder-quality` (`d59d25f`) and
`fix/spring-winder-exit0` (`fa9475b`) pushed to origin with `-u`; `main`
was already up-to-date at `bdeba26` (== `origin/main`). What remains in
this item is only the MERGE into main (§F) — still Dustin's call.

Original question (kept for reference):

- `diagnose/spring-winder-quality` @ `b920dd3` (Fix A/B; both fixtures rc=4,
  re-pinned) — "LOCAL ONLY, NOT pushed — Dustin's morning go-ahead required"
  (main-repo `work/STATE.md` lines 8–11; open item (a) at line 64).
- `fix/spring-winder-exit0` @ `fa9475b` (exit-0 via decimation fallback +
  mesh hygiene; full suite 414/10/0; tier smoke 353 PASS/2 SKIP) —
  "**Not pushed.** Next: Dustin's (A)/(B)/(C) call; tier medium/full; if
  adopted, the same integration onto main after his merge of
  `diagnose/spring-winder-quality` + `feature/planar-decimation`"
  (fix-worktree handoff lines 236–238).
- `feature/planar-decimation` @ `42e2ed7` is ALREADY pushed (per `9ce4744`,
  docs-only main commit "planar-decimation feature complete ... next =
  merge"; main-repo `work/STATE.md` lines 149–152) — no go-ahead needed,
  but the MERGE into main is Dustin's (see §F below).

### Q3. Tier medium/full have not been run on the fix branch

Smoke passed (353 PASS / 2 SKIP, including the harness `real` section
through the new hygiene hook — "the main unverified risk area is now
verified at smoke level", fix-worktree handoff lines 221–225), but
**tier medium/full NOT run yet** (lines 234–235). The hygiene hook touches
every .stl/.3mf input, so medium/full is the remaining verification. Run
them now, or after Dustin's Q1/Q2 decisions?

### Q4. `section_slabs.py` 4-line drop-logging change (Fix B) — review/revert?

The bare `except Exception: continue` that silently discarded Top's valid
0.35%-error candidate now logs the discard
(`section-slab candidate axis=... discarded: <Exc>: <msg>`) —
main-repo `work/STATE.md` lines 41–44. ⚠ `section_slabs.py` is on
Dustin's leave-alone list (he commits to it nightly, may be mid-thought);
the change is 4 lines, diagnostic-only, flagged for review/revert. Also in
`work/SPRING_WINDER_ROOT_CAUSE_20261231.md` (Fix B section).

### Q5. Mesh-hygiene side effect on a non-Spring-Winder fixture — OK to keep?

The stray-component rule also removes ONE isolated open triangle (a
tessellation crack) from the pocket test fixture (a cadquery sphere-cut
export): 705 → 704 faces. The parametric result is unchanged (still
fidelity-fails, same volumes). Flagged because it is a behavior change on
non-Spring-Winder inputs (fix-worktree handoff lines 194–201). The rule
itself is conservative and general purpose: remove only if
face-disconnected from the primary component AND < 1% of faces AND
degenerate; the largest component is never removed
(`mesh_hygiene.py`, tests `tests/test_mesh_hygiene.py` 10/10 green).

### Q6. Spring Winder registration — tiers / manifest / golden / tracker?

Verified 2026-12-31 (grep across both trees): Spring Winder appears in
NO corpus artifact — not in `local_test_tiers.json`, not in
`fixtures/manifest.json`, not in `work/golden_outputs.json`, not in
`work/runs.csv`. The pin test `tests/test_spring_winder_fixes.py` is the
ONLY artifact tracking these fixtures (its docstring explicitly allows
re-pinning with new evidence). Dustin's GT numbers are already known
(84,254.939 / 64,113.026 mm³ — pinned at test lines 65–66).
Registration questions:
- Register GT in `fixtures/manifest.json` (precedent: the 4 user STLs,
  main-repo `work/STATE.md` lines 1987–1988, items 9–11)?
- Add to a tier in `local_test_tiers.json` (`passing` once parametric,
  or `stabilizing` meanwhile)?
- Add to `work/golden_outputs.json` (interacts with Q1)?

---

## B. Fixture / ground-truth rulings (pre-existing, still open)

### Q7. The 4 user-GT harness FAILs — his ruling on what counts as a defect

All 4 are harness mesh-segmentation checks (watertight / euler /
volume-vs-GT on the segmented MESH), not pipeline-exit failures; they fail
identically on every branch (refs:
`work/regression_bf4f4da_20261230/REGRESSION_DOSSIER.md` lines 363–366 +
368–374 "same both sides, not caused by the regression"; main-repo
`work/STATE.md` line 1988 item (14) for the per-fixture detail; first-ever
full-tier run 279 PASS / 4 FAIL at lines 1825–1828; open item at
`work/CURRENT_HANDOFF.md` lines 958–959 and planar-decimation handoff
lines 691–692):
- **Chair_Tray**: mesh vol 758,809.69 vs GT 763,200 = **−0.575%**, 6× the
  harness's 1e-3 tolerance ("his GT likely CAD-side, not this export").
- **Tent_Frame_2-375_Cuts**: 1,876,540.17 vs 1,874,000 = **+0.136%**,
  marginally over the 1e-3 tolerance (4-sig-fig rounding of the mesh would
  be 1.877e6, not 1.874e6).
- **Filament_Feeder_Meshbody**: **not watertight** (euler −19; volume fine,
  +0.0033% vs GT) — needs mesh repair/re-export or a gate accommodation.
- **Part_Holder**: reader disagreement — trimesh + stl_io say watertight /
  euler −22 (62,758 facets); OCCT `StlAPI_Reader` (used by the harness)
  yields 62,757 faces / not watertight / euler −23 (OCCT weld tolerance
  merges one facet). No file-level defect found.

The ruling needed: do input-mesh properties count as pipeline defects?
Confirm the GTs or grant per-family tolerance? (Chair_Tray E2E is Grok's
domain regardless.)

### Q8. Tent_Frame 18.9× GT E2E — fix ownership TBD

Separate from Q7's harness check: Tent_Frame's E2E reconstruction produces
35,461,537.74 mm³ = **18.9×** the GT, genus 2 → 1, max dev 389.23 mm
(exit 4 FIDELITY-REJECT). "Recorded in manifest, fix ownership TBD
(Grok/Dustin)" (main-repo `work/STATE.md` line 1988, item (11)). Who owns
it?

### Q9. Shoulder_Pad — GT is null; anything further wanted?

GT skipped per Dustin 2026-12-29 (no original STEP) — `volume_dustin:
null`; harness skips the volume check on null GT; mesh vol kept as
`volume_mesh`. Fix ownership RESOLVED (his `94bbf22` analytic corners +
counterbored holes, `6729f61` toroidal fillet detector → exit 0 dev 0.3880
mm, `bc66785` v5 groove edge fillets → dev 0.3172 mm); **promoted to
`passing`** in `local_test_tiers.json` per his request (refs: main-repo
`work/CURRENT_HANDOFF.md` lines 946–957; planar-decimation handoff lines
679–690). Only open sliver: if a CAD-side GT ever surfaces, register it.
Low priority.

### Q10. Promised shape batch — cylinders, cubes, cones, tetris blocks, pill, football with real dimensions

Still promised (main-repo `work/STATE.md` §7 #1, lines 3176–3180;
`work/TODO_ANALYSIS_20261228.md` section A, lines 14–20;
`work/CURRENT_HANDOFF.md` lines 970–971). Format guidance already
delivered: STEP preferred for B-Rep path; STL at multiple resolutions;
manifest with exact dimensions; descriptive filenames. Routing rule
already in place (STL → `fixtures/stl/`, STEP → top level; new inbox files
ignored until Dustin rules — TODO_ANALYSIS lines 36–38).

### Q11. Funnel_Cake — two geometry questions + harness registration

Diagnosis/resolution history in main-repo `work/STATE.md` §7 #12 (lines
3287–3347). Exit 0 achieved both ways (`41ef154` revolved tiered-profile
+ his `0a74122`/`3f56c65` Fix 4 for Hard; lines 3336–3347, 1983). Still
open, per lines 3321–3323:
- **z50–52 chamfer vs fillet confirmation** (his call on the true geometry).
- **Exact top-edge (z100) feature size**.
- **Harness registration** (`test_fixtures.py` manifest stl_exports entry)
  "still NOT done — the harness is level-triplet-shaped (coarse/medium/
  fine) and this is a single real-print file; left as Dustin's call"
  (lines 3344–3347).

### Q12. Football / revolution-only policy for FUTURE families

Football itself is CLOSED (his `85065c4` `spheroid.py`; medium/fine exit 0;
coarse honestly stays exit 4 — `work/TODO_ANALYSIS_20261228.md` section E,
lines 103–116). The GENERAL policy question remains (main-repo
`work/STATE.md` line 1984 item (5): "should revolution-only shapes be
accepted?"; `work/CURRENT_HANDOFF.md` line 966; TODO_ANALYSIS B.3 lines
39–45): for any FUTURE revolution-only family — keep DECLINED (honest) vs
grow a dedicated analytic module per family (his demonstrated pattern:
`planar_polyhedra` → `revolved` → `spheroid`, each a small dedicated
fallback module wired into `main.py`'s chain)?

---

## C. Policy / design decisions (STATE §7 + FILLETS §4 + GUI §Future)

### Q13. FILLETS §4 Q1 — fillet option A/B/C (status check)

`work/FILLETS.md` lines 224–225: "Which option(s)? (A/B/C above; B is the
only one that produces correct parametric output for filleted parts.)"
PARTIALLY SUPERSEDED: the 2026-12-27/28 policy decisions (main-repo
`work/STATE.md` §7 #4, lines 3200–3209) kept the fillet-specific fallback
in `main.py` (not a catch-all) and resolved fba-fine (12 exact 90° fillets,
exit 0); the option-B routing recipe (4th post-fidelity-failure branch in
`main.py`, code sketch + verification checklist) lives in
`work/HANDOFF_filleted_box_fidelity_exit4_20261227.md`. Confirm: is B
(subtractive reconstruction as the correct parametric output for filleted
parts) still wanted, or is the current state final?

### Q14. FILLETS §4 Q2 — box-rule `vol_tol=0.01` policy

`work/FILLETS.md` lines 226–230: the box rule currently ACCEPTS
`filleted_box4` (0.90% material removal) as a pure box. Is
"lightly-filleted box → box" an acceptable approximation, or should the box
rule reject any shape whose plane patches don't tile a closed box?
Prototype idea on file (TODO_ANALYSIS B.1, lines 55–59): a closure check
behind a flag rather than lowering `vol_tol` globally (lowering risks
regressions on tessellated curved surfaces) — agent can build once Dustin
decides. Also flagged in `work/CURRENT_HANDOFF.md` lines 960–961.

### Q15. FILLETS §4 Q3 — torus support for curved edges

`work/FILLETS.md` lines 231–242: do incoming STLs have fillets on CURVED
edges (toroidal blends)? First real-shape signal: Dustin's
Angle_Bracket_Fillet family reports torus patches on Medium (2) / Hard (6)
— genuine toroidal blends vs detector artifacts UNVERIFIED; also
135°-miter-span fillets (assemble.py's 90° span guard blocks the whole
family — handoff §9). **Grok Bot owns the general-span fillet tool + torus
support per Dustin** (main-repo `work/STATE.md` lines 3210–3214). TODO
guidance: do not design torus handling until a real toroidal-blend STL
arrives verified (TODO_ANALYSIS B.2, lines 61–64).

### Q16. FILLETS §4 Q4 — typical tessellation density of incoming STLs

`work/FILLETS.md` lines 243–246: fillet detectability hinges on
facets-per-arc vs `min_faces=40`. If Dustin's files are typically coarse,
a different detector may be needed for thin fillet strips (adjacency-driven
normal-cone analysis instead of the family-count gate). Dustin to answer
from his slicer/export habits.

### Q17. FILLETS §4 Q5 — level asymmetry: MOOT, deficiency documented

`work/FILLETS.md` lines 247–272: the {12,2,2} asymmetry was superseded by
Dustin's own `c3ae43e` trim-and-refit (medium recovers all 12; fine 15) and
re-baselined to {coarse:12, medium:12, fine:15} on his call (lines
262–269). **The fine-level 3-cluster over-count remains a documented
deficiency** (lines 270–272); the corner-sphere-aware exclusion is the
clean-fix candidate "if it ever matters" — but `hinge.py` is Grok
territory: "Do not touch; record only" (TODO_ANALYSIS B.3, lines 65–70).
No action unless Dustin wants the generic guard scheduled. (Related:
STATE line 1983 item (4) records his `e2942ae` band-mask lift to 12 at all
levels — superseded by the re-baseline above.)

### Q18. Flat-block / concave-fill — when to schedule option (c)?

Main-repo `work/STATE.md` §7 #7 (lines 3217–3225): decision recorded
2026-12-28 — **(a) now** (sector-only output + unfilled-volume report; his
`678d6b7` made the report live), **(c) later** (boolean-union sector prisms
when radial faces are coplanar with detected walls), avoid (b) (convex-hull
fill). Implementation idea + risk note in TODO_ANALYSIS section C (lines
72–85): OCCT boolean before the fidelity gate, behind a flag, measured on
the 5-10 fixture + full matrix before defaulting. Also
`work/CURRENT_HANDOFF.md` lines 962–963. Question: schedule (c), or leave
on the backlog?

### Q19. Analytic STEP path — cheap vs proper, undecided

Main-repo `work/STATE.md` §7 #8 (lines 3226–3230): `hinge.py` sees 0
cylinder patches in fixture STEP by design (tessellated-family method).
- **Cheap unblock**: tessellate STEP → existing mesh path (zero new
  reconstruction code; needs Dustin's sign-off that mesh-path tolerance on
  tessellated analytic faces is acceptable — it is for fidelity purposes).
- **Proper fix**: direct surface reader emitting cylinder/plane/sphere
  patches from analytic faces (OCCT `BRepAdaptor`); TODO_ANALYSIS section D
  (lines 87–101) recommends deferring until a REAL STEP user part lands
  (his format guidance says STEP preferred for the B-Rep path).
Also `work/CURRENT_HANDOFF.md` lines 964–965; planar-decimation handoff
lines 697–698.

### Q20. Git LFS threshold policy

Main-repo `work/STATE.md` §7 #5 (line 3215): "Git remote / LFS if repo
grows (inbox STEP files are 18 MB each)"; planar-decimation handoff line
702: "introduce when .git > 200 MB". **Measured 2026-12-31: `.git` is 79 MB**
(2,662 loose objects, 0 bytes packed) — under half the threshold. Confirm
the 200 MB trigger (or pick another), or leave as-is until it trips.

### Q21. Human workflow / driver design — go-ahead?

Main-repo `work/STATE.md` §7 #13 (lines 3349–3353): 3-step plan proposed
2026-12-25 evening (harness topology assertions → per-run fidelity report
JSON → `cadrev file.stl` driver with SUCCESS/PARTIAL/DECLINED semantics).
"Awaiting Dustin's go-ahead; do not start without it." TODO_ANALYSIS
section G (lines 133–139) notes the missing piece: a single exit-code
semantics table in README (0=OK 1=ERROR 2=DECLINED 3=USAGE 4=FIDELITY
5=APPROXIMATED).

### Q22. `.3mf` → `.stl` conversion MODE in the GUI

Main-repo `work/STATE.md` §7 #16 (lines 3392–3417): the CLI
`convert_3mf.py` is BUILT, Dustin-reviewed and committed (night of
2026-12-27; "LOCAL COMMITS ONLY, no push until he reviews it in the
morning" — it is committed and on main). The remaining scope is the
user-facing GUI conversion MODE, "which Dustin will redo after the GUI per
his instruction" (lines 3405–3407). GUI-mode idea on file: a radio button
swapping the command template to `convert_3mf.py` (TODO_ANALYSIS section F,
lines 123–128). Also `stl_to_step_gui.md` lines 86–92 (CLI covers the
conversion meanwhile).

### Q23. GUI future items

`stl_to_step_gui.md` §Future (lines 94–101), all "Dustin, 2026-12-27 — not
started":
- **Options window** (more options to be added later).
- **Dark mode** (ttk theme colors; TODO_ANALYSIS F.2 lines 129–131).
- `.3mf` → `.stl` conversion mode in the GUI (= Q22).
- Possibly: **distinct Status for DECLINED (exit 2) vs ERROR** (row color).
Also flagged in `work/CURRENT_HANDOFF.md` lines 967–968; planar-decimation
handoff lines 700–701.

### Q24. One REAL multi-body part as E2E regression

Main-repo `work/STATE.md` §7 #2 (lines 3181–3184): multi-body compounds
covered synthetically (`twobody_cyl`, all 5 cylinders recovered at every
level); "Still worth running one REAL multi-body part with cylindrical
features as end-to-end regression when it arrives." No action until such a
part exists (or Dustin supplies one — ties to Q10).

---

## D. OCCT tolerance / pcurve-heal (deferred work)

### Q25. pcurve-heal candidate — evaluate on the real solid, or stay deferred?

Status: **DEFERRED** (`work/OCCT_TOLERANCE_FIX_HANDOFF.md` line 7: Dustin's
real-solid evaluation found all 20 loose CIRCLE edges on CYLINDER faces
stay loose; the 3 mm cut still fails). A candidate replacement sequence
exists (`work/pcurve_heal_candidate_20261231.md` lines 3–8) but is
**synthetic-verified ONLY** (corrupted-box fixture) — "Do not wire it into
`tilted_features.py` without the real-solid verification below."
The decision (main-repo `work/STATE.md` lines 139–147): **Dustin/Grok
decide whether to evaluate the candidate sequence (or Dustin's v2
prototype) on the captured pre-cut Chair Tray solid** — adopt ONLY if it
tightens the 20 circle edges AND the 3 mm cut yields the clean 1 mm
cylinder; keep `_roundtrip_step_solid` as fallback either way. Note:
heal functions still live only in the proposal file + handoff doc (design
smell: move to a production module if adopted).

### Q26. Floor-fillet #3 as the diagnostic focus (trace recommendation)

`work/STATE.md` lines 144–145 + `work/OCCT_TOLERANCE_TRACE_20261231.md`:
the trace localizes the FIRST loose-tolerance source to
`recover_pocket_floor_fillets()` fillet build #3 (15 target edges: max tol
5.1e-6 → 0.1615 mm, 18 loose edges) — "the better diagnostic focus (source,
not symptom)". Ties to Q25: whichever route is chosen, #3 is where the
investigation starts. (Related: `work/OCCT_TOLERANCE_QUIRK.md` Findings.)

---

## E. Spring Winder parametric reconstruction (the NEW assignment)

### Q27. Hand the Grok brief to Grok? Which direction to prioritize?

`work/GROK_BRIEF_spring_winder_parametric_20261231.md` (NEW, this session)
is the complete issue inventory for the mission Dustin assigned: "have Grok
try and solve it to produce a fully parametric non triangulated model" for
Spring Winder Top/Bottom. Current state: both fixtures exit 0 ONLY via the
decimation fallback (non-parametric planar facets); the **parametric** route
still fails on both (rc=4) on every branch. Brief §7 lists the triage
directions (from `work/SPRING_WINDER_ROOT_CAUSE_20261231.md` lines 80–100,
"candidate fix directions 1–4 for Dustin/Grok to triage"):
1. Curved-capable section template / new dedicated family module for curved
   high-genus helical parts (Bottom's blocker: 71.8% curved surface vs
   lines+arcs-only slabs).
2. Adoption-gate honesty (Q28 below).
3. Top input sliver handling (Q29 below) + upstream report.
4. Mesher-refusal hardening / never create needle faces.
Questions: hand the brief over as-is? Prioritize directions? (Dustin's
standing rule applies to every fix: general purpose, no
Spring-Winder-specific hacks.)

### Q28. Adoption-gate honesty — `assemble.py` is never-edit → Dustin only

The assemble adoption gate (`assemble.py:7711–7720`) accepted Bottom's
candidate whose OWN compare said `passed=False` (dev 6.5587 > limit; euler
−8 vs −10) because it was "better than the bbox base" — the fidelity gate
then correctly rejected it (rc=4). Root-cause doc direction 3; brief Issue
1.4 + §7.2. Any change there needs Dustin (hard rule: `assemble.py` /
`tilted_features.py` never edited by agents).

### Q29. Top's input sliver — report upstream?

The stray 10-face negative-volume sliver (−0.00537816 mm³, fused at a
4-way non-manifold edge) is a fixture defect worth reporting to whoever
exported the STL (root-cause doc lines 98–100, direction 4; main-repo
`work/STATE.md` lines 67–68: "(c) Top's input sliver is a fixture defect
worth reporting upstream"). Local handling already exists and is tested
(`mesh_hygiene.py` on `fa9475b`; cleaned Top: vol 84,284.7879, euler −66).
It also blocks the planar-decimation route's closed-2-manifold gate.

---

## F. Integration plan (sequence — not a question, for after the rulings)

Refs: fix-worktree handoff lines 236–238; main-repo `work/STATE.md` lines
149–152 (`9ce4744` "next = merge"); `9ce4744` itself.

1. Dustin reviews/merges **`diagnose/spring-winder-quality`** (`b920dd3`)
   into main — Fix A/B; needs his Q4 call on the `section_slabs.py` logging.
2. Dustin merges **`feature/planar-decimation`** (`42e2ed7`, already
   pushed) into main — worktree suite was 380 passed / 10 skipped / 0 failed.
3. Apply the **Q1 golden decision**: (A) regenerate 2 entries via
   `work/gen_golden.py`, or (B) flip the kwarg default + re-pin tests.
   (C was explored and rejected — no principled narrower gate.)
4. Merge/rebase **`fix/spring-winder-exit0`** (`fa9475b`) on top → run
   tier medium/full (Q3) → full pytest (baseline 414/10/0) → push (Q2
   answered 2026-12-31 — both branches already on origin; this step is
   the merge into main).
5. Hand the **Grok brief** to Grok (Q27) — the parametric goal supersedes
   the decimation exit-0 for these two fixtures once achieved; the
   decimation fallback remains the last-resort safety net for other
   fixtures per the Q1 outcome.

---

## G. Recently closed (context only — no action needed)

- **bf4f4da regression** (4_Squares_Medium 3MF): FIXED by Grok (`9362f5c`),
  green on main; dossier → Grok → fix loop CLOSED
  (`work/regression_bf4f4da_20261230/REGRESSION_DOSSIER.md` §9;
  `9ce4744`; main-repo `work/STATE.md` lines 149–150).
- **Spheroid/ellipsoid gap** (STATE §7 #14): CLOSED by Dustin's `85065c4`
  (`spheroid.py`; TODO_ANALYSIS section E lines 103–116).
- **Seed-floor bug** (STATE §7 #15): CLOSED via Dustin's `cf81620`
  (main-repo `work/STATE.md` lines 3384–3386: "#15 FULLY CLOSED").
- **filleted_box_all {12,2,2} asymmetry** (FILLETS §4 Q5): moot/superseded
  (FILLETS.md lines 262–269; see Q17).
- **Fillet policy #4 (a)/(b)**: decided 2026-12-27, resolved 2026-12-28
  (main-repo `work/STATE.md` lines 3200–3209; see Q13 for the residual B
  question).
- **Cluster-gate policy** (STATE §7 #9): RESOLVED 2026-12-25 option (b)
  (lines 3231–3234). **Fixture-suite runtime** (§7 #11): RESOLVED via
  process pool, ~3.3× (lines 3262–3286).
- **tetris_T__fine.3mf**: IGNORED per Dustin ("misnamed collection of
  files"), deleted from disk, .gitignore rule removed — "do not re-add to
  any test plan" (line 1980).
- **Shoulder_Pad fix ownership**: RESOLVED (see Q9).
- **Funnel_Cake_Hard**: exit 0 via Dustin's `0a74122`/`3f56c65` (line 1983
  item (4); remaining geometry questions under Q11).
- **OCCT tolerance pcurve proposal**: reviewed + deferred via Dustin's
  `bdeba26` (current main HEAD; see Q25/Q26 for the residual decision).
- **Units handling** (`--units` / `--out-units`) + GUI options/units
  drop-downs + filename-robustness suite: implemented and pinned
  (lines 1988 items 12, 16, 17; `tests/test_units.py` 26 tests,
  `tests/test_filename_robustness.py` 15 tests).

---

_End of sweep. 29 questions (Q1–Q29) + integration plan + closed-items
context. Every item traced to its source document and line. If an item
above is stale by the time Dustin reads it (he commits nightly), the
dated STATE/handoff entries cited win over this doc._
