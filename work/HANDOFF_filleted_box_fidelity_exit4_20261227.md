# HANDOFF: filleted_box families fail E2E with exit 4 — routing gap in main.py (fix recipe)

- **Date:** 2026-12-27
- **Status:** ROUTING IMPLEMENTED (`20415ac`) & POLICY DECIDED (2026-12-27):
  §4 gating = keep fillet-specific fallback (do not expand to catch-all);
  §6 `fba-fine` = RESOLVED via option 1 (corner-sphere-aware band
  exclusion in `hinge.py`): 12 exact 90° fillets, exit 0, vol 45592.1821. §9
  `Angle_Bracket_Fillet` ×4 now all exit 0 (`d07af2f`). **ADDENDUM §9 (2026-12-27 night): real user shapes
  (Angle_Bracket_Fillet family) received — GENUINE 135°-span fillet
  patches + real tori; a general-span fillet tool is now real-shape
  requirement, and the §4 routing fix alone will NOT make that family
  exit 0.** Nothing here is a regression: exit 4 is the fidelity gate
  doing its documented job on a documented pipeline limitation.
- **Severity:** user-visible failure (GUI exit 4 on two fixture families),
  but expected behavior under the current additive-only reconstruction
  contract (work/FILLETS.md §2b, §5 finding #5).
- **Repo:** /home/dustin/cadrev — local `main` canonical; origin =
  git@github.com:DustinDoyle/STL-to-STEP.git. `git fetch` before every
  push; Dustin pushes mid-session. NEVER `git add`
  `fixtures/3mf/tetris_T__fine.3mf` (deliberately untracked).

## 1. Reported symptom

Dustin: *"filleted_box4_all__fine.stl failed for me on the gui exit 4
fidelity"*.

- **The filename does not exist.** It conflates two fixture families:
  `fixtures/stl/filleted_box4__fine.stl` and
  `fixtures/stl/filleted_box_all__fine.stl`. **Both families fail E2E
  with exit 4 at ALL THREE LODs** (reproduced 2026-12-27, §2) — so the
  report is consistent with either (or both) files; there is no
  fine-level-only defect to chase.
- Exit 4 = `EXIT_FIDELITY` (main.py contract: 0 OK / 1 ERROR /
  2 DECLINED / 3 USAGE / 4 FIDELITY_FAILED): the fidelity gate measured
  >2% volume error between the reconstructed STEP and the input mesh.
  The gate is working as designed; the GUI is not at fault (its note
  column now explains exit codes in plain English, commit 2b3abff).

## 2. Reproduction (measured 2026-12-27, HEAD 49f4590)

E2E via `.venv/bin/python main.py fixtures/stl/<name>__<level>.stl out.step`:

| fixture | LOD | exit | E2E volume | true volume | ratio | why this volume |
|---|---|---|---|---|---|---|
| filleted_box4 | coarse | 4 | 49570.7966 | 47570.7963 | 1.042 | 1 box (48000) + 4 sector prisms (500π) double-counted |
| filleted_box4 | medium | 4 | 1570.7961 | 47570.7963 | 0.033 | box rule REJECTS levels/axis=[12,12,2] → only 4 sector prisms |
| filleted_box4 | fine | 4 | 1570.7963 | 47570.7963 | 0.033 | same as medium |
| filleted_box_all | coarse | 4 | 11257.3715 | 45592.1822 | 0.247 | 12 hinge sector prisms (2250π) + 8 prims spheres |
| filleted_box_all | medium | 4 | 11257.3738 | 45592.1822 | 0.247 | same |
| filleted_box_all | fine | 4 | 11178.4805 | 45592.1822 | 0.245 | 6989.6901 sectors (15 patches, 3 dup clusters) + 4188.79 spheres |

The additive E2E volume is geometrically incomplete **by design**: fillets
are subtractive features; `reconstruct.py` is additive-only (FILLETS.md
§2b, §5 finding #5). No segmentation bug is involved — the hinge layer
detects the true bands correctly (FILLETS.md §5 matrix).

**Option B (assemble.py) verified empirically today** against the exact
`route_jsons` list main.py builds (hinge + planes + prims, main.py
lines 214-228):

| fixture | LOD | assembled volume | rel err | solids | fidelity gate |
|---|---|---|---|---|---|
| filleted_box4 | coarse | 47570.7963 | 8.6e-10 | 1 | PASS |
| filleted_box4 | medium | 47570.7964 | 5.4e-10 | 1 | PASS |
| filleted_box4 | fine | 47570.7963 | 5.5e-10 | 1 | PASS |
| filleted_box_all | coarse | 45592.1824 | 4.3e-09 | 1 | PASS |
| filleted_box_all | medium | 45592.1821 | 2.2e-09 | 1 | PASS |
| filleted_box_all | fine | — | — | — | **assemble RAISES** `ValueError: fillet tool: span 25.6329 deg != 90 (unsupported)` (§6) |

So option-B routing fixes **5 of the 6 combinations outright**; fba-fine
additionally needs the §6 hinge-level call.

## 3. Root cause (two layers)

**Layer 1 — additive-only contract (documented, not a bug).**
`reconstruct.py` compounds each detected patch as its own solid; holes and
fillets are subtractive, so the additive compound over- or under-counts
(§2 ratios). The 2%-volume fidelity gate correctly rejects. FILLETS.md
§2b/§5#5 have documented this since 2026-12-24.

**Layer 2 — E2E routing gap (the actual gap to fix).** `main.py` invokes
`assemble.assemble_main` only inside three post-fidelity-failure
fallbacks (lines 257-346 at HEAD 49f4590):

1. **lines 257-275** — fires when `cones` is non-empty;
2. **lines 276-303** — fires when any cylinder/torus/cone patch axis is
   NOT axis-aligned (`revolved_axes.is_axis_aligned`);
3. **lines 304-346** — fires for input meshes with internal cavities
   (`fidelity._group_cavities`) or a single rotationally-symmetric body.

An axis-aligned filleted box trips **none** of them: no cones, every hinge
axis is axis-aligned, no cavities, and the fallback-3 symmetry test does
not claim these meshes (empirically: exit 4 with the additive volume).
The additive result therefore stands and the gate exits 4. Option B exists,
works (§2), and is simply never invoked for this feature class.

## 4. Fix recipe (main.py, option-B routing)

Add a **fourth post-fidelity-failure branch** in `main.py`, inserted
between the current line 346 (end of the revolved-fallback `except`) and
line 347 (`if not faithful:` → RESULT FIDELITY_FAILED). Follow the exact
pattern of the three existing fallbacks — try assemble, keep **only** if
the same fidelity gate passes:

```python
            if (not faithful and decision and ext in (".stl", ".3mf")
                    and decision.get("route") == "reconstruct"
                    and _fillet_signature(route_jsons)):   # gate per §4 below
                print("main: additive result failed fidelity; "
                      "trying subtractive assembly for edge fillets")
                try:
                    import assemble
                    fallback = os.path.join(td, "fillet_fallback.step")
                    assemble.assemble_main(route_jsons, out_path=fallback)
                    alt = (cq.importers.importStep(fallback).solids().vals()
                           if os.path.isfile(fallback) else [])
                    if alt and fidelity.check(work, alt):
                        import shutil
                        shutil.copyfile(fallback, out_path)
                        solids = alt
                        vol = sum(s.Volume() for s in solids)
                        faithful = True
                        print("main: accepted subtractive fillet fallback")
                except Exception as exc:
                    print(f"main: subtractive fillet fallback skipped: {exc}")
```

with a small helper, e.g.:

```python
def _fillet_signature(route_jsons):
    """True if the hinge patch set looks like box-edge fillets: >=1
    cylinder patch with a ~90-degree angular span (FILLETS.md §2b)."""
    try:
        patches = reconstruct.load_patches(route_jsons)
    except Exception:
        return False
    return any(p.get("type") == "cylinder"
               and abs(p.get("angle_span_deg", 0.0) - 90.0) < 1.0
               for p in patches)
```

**Hard rules (do not deviate):**

- The assembled result is kept **only** when `fidelity.check(work, alt)`
  passes — same contract as the existing three fallbacks. Never trust
  assemble output blindly.
- Wrap in `try/except` exactly like the siblings: on fba-fine, assemble
  raises `ValueError` (§6); the branch must degrade to today's exit 4,
  not crash the pipeline.
- Keep the exit-code contract stable (0/1/2/3/4).
- Do NOT touch `reconstruct.py`'s additive contract, the fidelity gate, or
  `test_fixtures.py`'s `EXPECT_ASSEMBLE_VOL` pins — no pytest test pins
  these two families' E2E, so the routing change is suite-neutral (verify:
  pytest stays 79/79).

**Gating policy — DECIDED 2026-12-27 (keep fillet-specific fallback; do not expand to catch-all):**

- **(a) Fillet-signature gate (conservative, sketched above; recommended
  default):** fires only for the box-edge-fillet class. Minimal behavior
  change; exactly fixes the reported failure.
- **(b) Catch-all:** fire the assemble fallback on ANY additive fidelity
  failure (no signature test). This would also rescue `plate_holes` and
  `twobody_cyl` STL, which have the SAME additive-only E2E gap (FILLETS.md
  §2b/§5#5: plate_holes recon ratio 0.091, twobody_cyl likewise) — but
  that is a broader behavior change Dustin has not signed off on. If
  Dustin picks (b), run the full fixture matrix first and re-baseline any
  expectations that move.

## 5. Expected results after the routing fix

- filleted_box4 coarse/medium/fine: **exit 0**, volume 47570.796
  (rel ~5e-10), 1 solid.
- filleted_box_all coarse/medium: **exit 0**, volume 45592.182
  (rel ~2-4e-09), 1 solid.
- filleted_box_all fine: **still exit 4** (assemble raises on the §6
  fragments) until the hinge-level call in §6 is made. That is the honest
  outcome; do not paper over it (e.g. by loosening the fidelity gate or by
  teaching `build_fillet_tool` arbitrary spans — §6).
- Note the manifold caveat is unchanged: fba's assembled solid carries 8
  one-ancestor edges (sphere seam/degenerate poles, intrinsic to the
  geometry — FILLETS.md §3-B); `check_manifold` reporting NOT MANIFOLD for
  fba is expected characterization, not a regression.

## 6. fba-fine blocker — Q5 tessellation leak (RESOLVED 2026-12-28)

**RESOLVED (2026-12-28):** Implemented corner-sphere-aware band exclusion in `hinge.py` (`_coplanar_face_mask` + `_cylindrical_band_mask`), excluding band faces that lack an axial hinge along `a`, are not part of an exact coplanar flat wall, and carry a smooth non-axial hinge. `filleted_box_all__fine.stl` now recovers 12 exact 90.0° fillets (4 X h=50.0, 4 Y h=30.0, 4 Z h=10.0; zero fragments, zero axial span inflation), the corner-tool null boolean disappears, and full `main.py` exits **0 (PASS)** with vol 45592.1821 mm³ (0.000% error, 0.0129 mm max dev, watertight/manifold). `test_fixtures.py` pins updated to 12 patches / h=50.0 / closed-form `2250*pi`.


**STATUS NOTE (2026-12-28, HEAD c2143b5, post-Dustin 20415ac):** fba-fine
E2E still exit 4 with unchanged additive volume (11178.4805, ratio 0.245)
— no user-visible change. But the internal failure mode shifted: Dustin's
new fidelity-gated fillet fallback now fires ("trying subtractive assembly
for filleted features") and dies in `assemble_component`'s corner-tool cut
(assemble.py:3909, `base.cut(build_corner_tool(Q, octant_signs(trio), R),
tol=FUZZ_TOL)`) with `ValueError: Null TopoDS_Shape object` (OCCT bool
returned null) → "filleted assembly fallback skipped" → exit 4. Bisected on
the hinge JSON (15 cylinders): clean-11-only subset → SAME null;
fragments-only subset → assembles fine (1 solid, manifold, vol 47991.8242).
**The null is NOT caused by the 4 artifact fragments** — the trigger is the
clean 90° fillet arrangement (corner-triple path in the new arbitrary-span
geometry). Options 1-3 below (hinge-side de-fragmentation) remain valid for
patch-count accuracy (15 vs 12 true bands), but the fba-fine exit-4 at HEAD
is a corner-tool boolean failure in the new code; root cause is Grok Bot's.
(Easy/Medium Angle_Bracket do NOT hit the null — their fillet fallback
produces 1 solid that then fails fidelity.)

Measured 2026-12-27 (`hinge.main(fba__fine.stl, min_fam=50)` — the value
main.py's auto heuristic picks for the 209,180-triangle file): **15
patches = 11 exact 90.0° spans + 4 partial-span fragments**:

| fragment | R | span° | axis | axial h |
|---|---|---|---|---|
| idx 3 | 5.0000 | 25.6329 | (0,1,0) | 30.0 |
| idx 7 | 4.9999 | 15.3799 | (0,1,0) | 30.0 |
| idx 8 | 4.9999 | 29.6207 | (0,1,0) | 30.0171 |
| idx 9 | 5.0000 | 20.5063 | (0,0,1) | 10.0 |

`assemble.build_fillet_tool` rejects any span != 90° **by design** ("other
spans are rejected loudly rather than silently mis-cut" — the spandrel
prism geometry assumes a quarter-circle profile). This is the documented
fine-level over-count: FILLETS.md §4 Q5 UPDATE (2026-12-27) — fine
recovers 15 patches (X 4 + Y 6 + Z 5) with 3 duplicate clusters; the
Y-fragment count here matches that memo. fb4 is unaffected (4 clean 90°
patches at every level).

Options (**DECIDED 2026-12-27:** prefer **Option 1** — corner-sphere-aware exclusion in `hinge.py`; options 2 and 3 are lower priority; implementation deferred):

1. **Corner-sphere-aware exclusion in hinge.py** (the clean fix named in
   FILLETS.md §4 Q5): detect general-curvature (corner blend) verts and
   exclude them from circle-inlier sets. Real work with its own
   false-negative risk; would also de-duplicate the 15→12 over-count.
2. **Merge same-axis fragments in hinge.py** before writing JSON: if the
   partial spans sharing an axis+R partition a 90° sweep, snap-merge to one
   90° patch. Cheaper, but treats the symptom at the serialization layer.
3. **Accept fba-fine exit 4** as honest rejection (current documented
   policy family behavior) and ship only the §4 routing fix.

**Do NOT** "fix" this inside `assemble.py` by accepting arbitrary spans
*indiscriminately*: the fba-fine fragments are cluster artifacts, not
genuine partial fillets, and a general-span spandrel cutter fed blindly
would silently mis-cut. (NUANCE, §9: the real Angle_Bracket shapes carry
GENUINE 135° spans — there, a general-span tool is a real requirement.
Distinguish artifact fragments from genuine geometry before deciding.)

## 7. Verification checklist (after implementing)

```bash
cd /home/dustin/cadrev
# E2E matrix (expect §5): fb4 all exit 0; fba coarse/medium exit 0; fba fine exit 4
for n in filleted_box4 filleted_box_all; do for l in coarse medium fine; do
  .venv/bin/python main.py fixtures/stl/${n}__${l}.stl /tmp/opencode/out_${n}_${l}.step
  echo "$n $l -> $?"
done; done
# harness pins unchanged (fb4 all levels, fba coarse assemble volumes)
.venv/bin/python test_fixtures.py --filter filleted_box --levels coarse,medium,fine --workers 1
# full suite stays green
.venv/bin/python -m pytest -q          # expect 79/79
git fetch origin                       # Dustin pushes mid-session; rebase if behind
```

Then update `work/STATE.md` (§6 dated entry + §7 open items if the §6
decision changed scope) and commit. Never stage
`fixtures/3mf/tetris_T__fine.3mf`.

## 8. Related open questions (unchanged, Dustin's)

- FILLETS.md §4 Q1 (option A/B/C policy) and Q2 (box-rule vol_tol:
  filleted_box4 STEP is accepted as a pure box at 0.90% removal) remain
  open; this handoff implements option B's *routing* only.
- The additive-only E2E gap for `plate_holes` / `twobody_cyl` STL is the
  same class of failure; gating option §4(b) would cover them too.
- **§9 (addendum 2026-12-27 night): real user shapes landed** —
  Angle_Bracket_Fillet family, genuine 135° spans + real tori. Read it
  before implementing §4: the routing fix alone leaves that family at
  exit 4.

## 9. Addendum (2026-12-27 night): real user shapes hit the same span guard

**STATUS UPDATE (2026-12-28): `20415ac` implemented the general-span
convex fillet tool + fidelity-gated fillet fallback (`Very_Easy` exit 0),
`24c879d` decoupled `_outer_contour_base()` from protruding interior ribs,
and `d07af2f` added additive interior rib + edge-blend reconstruction.
All four `Angle_Bracket_Fillet` files (`Very_Easy`, `Easy`, `Medium`,
`Hard`) now pass full CLI exit 0 (~0.004% volume error, 0.012–0.018 mm
max deviation).**

Dustin delivered the first REAL user-shape family:
`fixtures/stl/Angle_Bracket_Fillet_{Very_Easy,Easy,Medium,Hard}.stl`
(committed fa6a7de; ground-truth volumes in `fixtures/manifest.json` →
new `user_stl` section; mesh-sanity pins via
`test_fixtures.py user_stl_section`, all 4 OK). Dustin: *"Right now very
easy almost can be done with our code, Grok Bot is working to get all of
them working."*

Measured 2026-12-27 night (HEAD fa6a7de):

- **All four E2E exit 4** — same additive-only class as §1-§3: additive
  volumes 11780.97 / 12611.41 / 13151.12 / 16508.77 vs true
  1.079e5 / 1.090e5 / 1.102e5 / 1.113e5 (ratios 0.109 / 0.116 / 0.119
  / 0.148).
- **Hinge detects GENUINE 135.0°-span cylinder patches — 2 per file in
  all four files** (span identical across tessellation densities → real
  geometry, NOT cluster artifacts). Span = 180° − dihedral angle, so a
  135° span is a fillet along a 45° miter edge — exactly what an angle
  bracket has. Medium additionally shows 2× 67.5° (= 135/2, suspected
  fragmentation of one fillet); Hard shows 1× 111.4° (unexplained span).
- **Option B is blocked family-wide by the same 90° span guard**: Hard's
  E2E fired the rotated-revolved fallback (oblique axes present) →
  `assemble` raised `ValueError: fillet tool: span 135.0000 deg != 90
  (unsupported)` → "fallback skipped" → exit 4. Very_Easy/Easy/Medium
  fired no fallback (axes read axis-aligned / no cavities) → additive
  result stood.
- **E2E prims detect tori on Medium (2) and Hard (6)** — the first REAL
  torus case (FILLETS.md §4 Q3 asked whether incoming STLs carry
  fillets-on-curved-edges; now answered: yes). `assemble.py` has no torus
  tool (FILLETS.md §3-B: hole cylinders / spandrel prisms / corner
  spheres only), so even a general-span fix leaves torus features
  under-removed.

**Consequences for the fix (Grok Bot):**

1. The §4 routing fix alone will NOT make this family exit 0: with the
   fillet-signature gate (|span−90°|<1°) the new branch does not even
   fire; with the catch-all gate it fires, assemble raises on the 135°
   patches, the except degrades, exit 4 stands. The family needs the
   **general-span fillet tool** (spandrel prism generalized to arbitrary
   sweep angle) — a design call for Dustin, now real-shape work rather
   than artifact cleanup.
2. Distinguish artifact fragments from genuine geometry before accepting
   non-90° spans: fba-fine's 15.4-29.6° fragments are artifacts (§6);
   Angle_Bracket's 2× 135.0° per file are genuine. A span-accepting tool
   must not be fed the fragments blindly.
3. Torus support (FILLETS.md §4 Q3) is now real-shape work too.
4. Harness pins for this family are deliberately mesh-sanity-only
   (`user_stl_section`): E2E/patch pins deferred until the routing +
   span-tool decisions land, to avoid re-baseline churn. When they land,
   add the pins per the project's "pin current behavior" convention.