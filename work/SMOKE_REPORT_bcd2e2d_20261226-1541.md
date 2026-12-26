# SMOKE REPORT — bcd2e2d (mesh torus detector + sphere/torus assemble cuts)

Session TS4=20261226-1541. Tests commits 0d1f077 ("Add STL mesh torus
detector and torus reconstruction builder") + bcd2e2d ("Integrate sphere
corner and torus rim-fillet cuts into assemble.py"), pulled on top of
42d9470. Dustin lifted the session's "do not modify repo files" rule this
afternoon (it existed only to avoid double changes while Grok worked), so
this handoff is committed per AGENTS.md/§9 (locally; nothing pushed).

## Verdict: 59/59 CLI stages exit 0; all regressions exact; new torus path
verified analytically correct.

## New capability: mesh torus detection (0d1f077)

- filleted_cyl__medium: **1 torus detected, EXACT** — center (0,0,27),
  R=7.0, r=3.0. Analytic expectation for the rim fillet (R10 H30 cylinder,
  top rim filleted r=3): tube circle radius = 10−3 = 7 at z = 30−3 = 27 ✓.
  The RANSAC detector (_axis_candidates → _circle_fit_2d → _refine_torus,
  support/orientation gates) nails it on the tessellated mesh.
- filleted_cyl recon now: 2 solids, 9725.8702 = 1.0445× manifest (additive:
  cylinder h=27 [truncated span, documented] + FULL torus primitive 1243.57);
  `--fuse`: 9104.0852 = 0.9777×, 1 solid, manifold. Same full-primitive
  overcount story as the pill's full spheres; fuse trims interior overlap.
- reconstruct.py accepts tori docs (type=torus, build_torus → full torus
  solid) — wiring verified via the above.
- MP5 analytic STEP (with_A3): still 2 spheres + 3 tori, rms=0. Mesh path
  (v2, Simple, Very_Simple): 0 spheres / 0 tori — honest, unchanged.
- football (spheroid): 0/0 — correct rejection; ellipsoid coverage gap
  remains (open item).

## Assemble-side additions (bcd2e2d) — not separately smoke-tested

New assemble_component signature (spheres=/tori= kwargs) + tools:
sphere_corner_signs/build_sphere_corner_tool, _torus_is_rim/
match_rim_torus/build_torus_rim_tool, match_cap_sphere/
build_hemisphere_cap, _apply_primitives. The harness exercises assemble via
the route cases (fcmed/plate/twobody/arc-fine — all exit 0, volumes exact),
but NOT via direct assemble on fbox_all/filleted_cyl with sphere/torus
documents. If Dustin wants those paths pinned, extend the harness with
assemble cases feeding *.spheres.json (not done this session — context handoff
point).

## Regression table (TS4 vs TS3 — all identical)

FC Medium default 472,220.5116 (10 solids, all manifold) / route=assemble
367,921.9403; plate route 21,989.3807 = 1.0000× manifest; twobody route
31,414.159 = 1.0000×; plate additive 2010.6193; cube 8000.0; fbox4
1570.7961 (recon=route); arc-fine assemble 2463.4954 WATERTIGHT (sliver
cleanup holds); arc-fine recon 1963.4137 = 0.797139×; cone 2617.9939
= 1.0000×, bad_edges [0]; pill fuse 2094.3951 = 1.000000× manifest exact;
fcmed fuse 357,613.465 = 0.9816× source (3 solids, manifold); hybrid
achieved_ratio 0.2773 vs target 0.3 (numpy_fallback, unchanged).

## Pointers

- Artifacts: out/20261226-1541/ (59 raw logs, JSONs, STEPs,
  smoke_console.out copy at out/20261226-1541/smoke_console.out — harness
  tee'd to /tmp/opencode/smoke_run4.out; console copy saved this session).
- Prior rounds: work/SMOKE_REPORT_20261226-1342.md (dca495c),
  work/SMOKE_REPORT_42d9470_20261226-1445.md (42d9470),
  work/OVERNIGHT_REPORT_20261226-1008.md (overnight mission).
- Harness: /tmp/opencode/smoke_new.py (cases 1–9; /tmp is ephemeral).
- Git: HEAD = bcd2e2d = origin/main; handoff commit follows this report;
  NOT pushed (Dustin's call).
