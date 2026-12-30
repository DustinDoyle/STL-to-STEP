# STL-to-STEP

Mesh in, parametric CAD out. This project reconstructs clean analytic B-Rep
solids (boxes, cylinders, sectors, stepped solids of revolution) from mesh
files (STL) or faceted STEP inputs, with watertightness / manifold / volume
validation against ground truth.

```
STEP | STL ──▶ hinge.py ──▶ patches JSON ──▶ reconstruct.py ──▶ B-Rep STEP
                                │                                + validation
                                └──────────▶ assemble.py (subtractive reconstruction)
```

## What it does

- **Segmentation** (`hinge.py`): cylindrical band detection, plane-patch
  extraction, per-solid splitting, STL orientation repair (s-rule BFS).
- **Reconstruction** (`reconstruct.py`): additive rebuild — box detection with
  volume guards, cylinder/sector recovery, volume-checked against the source.
- **Subtractive reconstruction** (`assemble.py`): one solid per mesh component;
  base primitive with hole/fillet/corner cutting tools (OCC fuzzy booleans).
- **Validation**: exported STEP files are checked watertight / manifold, with
  volume agreement against ground-truth manifests. Shapes outside the primitive
  vocabulary (general freeform solids) are *rejected with an explanation* —
  that is correct behaviour, not a bug.

## Ground-truth fixtures

`fixtures/` holds 15 parametric STEP shapes (cube, cylinders, cones, filleted
and chamfered boxes, football, pill, tetris pieces, arc-with-flats extrusion,
two-body cylinder, …) plus 49 STL mesh exports at coarse/medium/fine detail
levels, with `manifest.json` recording exact dims, expected volumes, Euler
characteristic, and surface types for every shape.

## Usage

Requires Python 3.12 and: `cadquery==2.8.0`, `OCP==7.9.3.1`, `trimesh`,
`scipy`, `numpy`, `pytest`. A virtualenv is the supported way to run everything
(`.venv/bin/python`, never system python).

```bash
# segment a source (STEP or STL)
.venv/bin/python hinge.py <input> [dec merge json_out min_fam max_rel_resid band_tol min_axial_frac]
#   defaults: inbox/MP5_Stock_with_A3_v2.step 6 0.5 <none> 50 1e-4 0.002 0.5
#   coarse STL fixtures need min_fam=20

# additive reconstruction (patch JSON -> validated STEP)
.venv/bin/python reconstruct.py [-o out.step] [--full-span 350] <patches.json> [...]

# subtractive reconstruction (hinge JSON -> STEP)
.venv/bin/python assemble.py <hinge.json> [...] [-o out.step]

# full pipeline
.venv/bin/python main.py <input.stl|step|3mf> <output.step>

# omit simple constant-radius edge fillets on prismatic and revolved
# parts, leaving sharp edges/rims for easier editing.
# Levels: --skip-fillets[=off|low|med|high]; bare --skip-fillets = low.
# med also sharpens contour-baked outer corner rounds and mesh-axis
# revolved profile fillet arcs.
# high additionally suppresses deeply integrated blends (tubular-joint
# gusset-to-tube fillets/washouts and gusset edge rounds, parallel-edge
# 90 deg shoulder rounds, and line-to-arc revolved fillet blends), falling
# back to med if invalid or topology changes; a rejected med falls back to low.
# Default (flag absent) is unchanged. Holes, pockets, steps and chamfers
# are kept. When simplification is applied, fidelity is
# still reported against the filleted input, but a faithful pass keeps exit 0
# because the extra deviation is intentional.
.venv/bin/python main.py --skip-fillets <input> <output.step>

# omit simple chamfers so the STEP is easier to edit.
# Levels: --skip-chamfers[=off|low|med|high]; bare --skip-chamfers = low.
# low removes convex planar edge chamfers (and the corner chamfer facets
# between them) on prismatic parts and convex conical rim chamfers on
# revolved parts. med and high are not yet implemented and behave like low.
# Countersinks, hole-mouth cones, tapers, cones, concave chamfers and
# structural angled faces are kept. May be combined with --skip-fillets
# (fillets are simplified first, then chamfers). The faithful result is
# kept if the simplified solid is invalid or its topology changes.
.venv/bin/python main.py --skip-chamfers <input> <output.step>

# recovery policy: --recovery=parametric|simple|mix|best (default parametric).
# parametric: full analytic recovery (existing behavior).
# simple: runs the full analytic recovery first. If that run fails fidelity
# (exit 4) and the disagreement is one localized region, only that region of
# the retained analytic solid is replaced by a simple analytic edit (fill or
# cut its bounding box, or fill it and cut a rectangular pocket); the other
# recovered features stay. Kept only if valid and better; otherwise the
# retained output and exit 4 stay. If the run declines (exit 2) with no
# output, each body becomes an extruded section prism (last resort).
# mix: parametric first. On a fidelity failure (exit 4) with one localized
# failing region, a B-spline patch is fitted to the input mesh in that region
# (21x21 interpolated grid, split the restored opening face and sew the patch
# in). It replaces the region only if it is substantially better: its fidelity
# score is at most 0.5x the retained score, and the solid is valid, manifold,
# with the same solid count and topology no worse (exit 5). Otherwise exit 4.
# best: on exit 4 with one localized region, scores the retained output, the
# simple analytic candidate and the freeform candidate, and keeps the lowest
# score (exit 5 if a fallback wins, exit 4 if the retained output wins).
# mix and best on a decline (exit 2) reuse simple's prism fallback (exit 5).
# Score = volume_error/0.02 + deviation/limit + 3 if topology mismatches
# + 3 if not manifold.
# An applied approximation exits 5 (APPROXIMATED): inspect the STEP before
# use. If the parametric run itself succeeds, every mode still exits 0.
# Exit codes: 0 OK (pure parametric), 1 error, 2 declined (no output),
# 3 usage, 4 fidelity failure (output retained), 5 approximated (--recovery
# fallback applied). --skip-fillets and --skip-chamfers preserve exit 5.
.venv/bin/python main.py --recovery=simple <input> <output.step>

# regenerate the fixture ground truth
.venv/bin/python make_fixtures.py
```

## Tests

```bash
.venv/bin/python -m pytest tests/ -q        # all unit and regression tests
.venv/bin/python test_fixtures.py           # full ground-truth suite
```

The fixture suite runs every fixture shape through the complete pipeline
(segment → reconstruct → assemble → volume check) and compares against the
manifest. It uses a fork-based process pool (one worker process per task, BLAS
pinned to 1 thread per worker — never threads, to avoid oversubscription);
default 8 workers, ~3× faster than serial. Options: `--workers N`,
`--levels coarse,medium,fine`, `--filter SUBSTR`. Wall time is floored by the
slowest single task (`filleted_box_all__fine`).

### Local multi-tier tests

Run these from the repository root in WSL:

```bash
.venv/bin/python run_local_tests.py --tier smoke
.venv/bin/python run_local_tests.py --tier medium
.venv/bin/python run_local_tests.py --tier full
```

| Tier | Target | Contents |
|---|---|---|
| `smoke` | under 2–3 minutes | Fast pytest tests (7 files, excluding two slow individual tests), 6 coarse core fixtures, 3 synthetic plates, and 3 fast passing real parts |
| `medium` | may exceed the previous 5–15 minutes | All pytest tests, all 15 core shapes at medium detail, all 8 synthetic plates, 5 synthetic revolved fixtures, and all 18 passing real parts |
| `full` | overnight | All pytest tests, the complete `test_fixtures.py` suite (45 core STL cases across coarse, medium, and fine), all 8 synthetic plates, all 23 synthetic revolved fixtures, and all 26 registered real parts (18 passing, 8 stabilizing), plus automatically discovered stabilizing parts |

Part_Holder takes about 395 seconds, so the medium tier may exceed its previous 5–15 minute target.

The tiers are configured in `local_test_tiers.json`. Smoke's
`pytest_deselect` list defers slow pytest files and individual tests to
`medium` and `full`; plain `.venv/bin/python -m pytest tests/ -q` still runs
everything. The runner pins numerical-library threads to one per process and,
by default, uses one fewer worker than the available CPUs, up to six, further
limited by available memory.

**Real-world parts.** Each entry in `real_parts` has a `path`, `family`,
`status`, and optional `smoke` flag, notes, expected `volume`, and `solids`.

- `passing`: the part must convert successfully. All passing parts run in
  `medium` and `full`; only those with `"smoke": true` also run in `smoke`.
- `stabilizing`: the part is still being worked on and runs by default only in
  `full`. A declined conversion (exit 2) or fidelity rejection (exit 4) is
  reported as `XFAIL` and does not fail the run, unless `--strict` is given.
  Crashes, timeouts, and missing files still fail. If a stabilizing part
  succeeds, it is reported as `XPASS`.

To **promote** a part, verify it with `--only-real --real-set stabilizing
--real-filter "Chair Tray" --strict`, then edit its entry in
`local_test_tiers.json`: change `"status": "stabilizing"` to
`"status": "passing"` and update its `note`. It will then run in `medium` and
`full`. Also set `"smoke": true` only if it is fast enough for the smoke tier.
To demote a regressed part, set its status back to `stabilizing` and
`"smoke": false`. Add new parts to `real_parts` as `stabilizing`; unregistered
STL and 3MF files in `fixtures/stl/` and `fixtures/3mf/` are automatically
included in `full` as stabilizing. The private `inbox/` directory is not scanned.

```bash
# Preview tiers and commands
.venv/bin/python run_local_tests.py --list
.venv/bin/python run_local_tests.py --tier medium --dry-run

# Run selected real parts only
.venv/bin/python run_local_tests.py --only-real --real-set stabilizing --real-filter "Chair Tray"
.venv/bin/python run_local_tests.py --only-real --real-set all --real-filter "Funnel_Cake,Angle_Bracket"

# Add stabilizing parts to medium, and limit parallelism
.venv/bin/python run_local_tests.py --tier medium --include-stabilizing --workers 2

# Run the full tier overnight, appending end-to-end results to work/runs.csv
nohup .venv/bin/python run_local_tests.py --tier full --log-run > /tmp/stl-to-step-full.log 2>&1 &
```

Each run saves logs and `summary.json` in a unique directory under
`out/local_tests/` (ignored by git) and prints stage and case timings.
`--log-run` is the only option that writes to the tracked `work/runs.csv`.
See `.venv/bin/python run_local_tests.py --help` for all options.

## Repository layout

| path | role |
|---|---|
| `hinge.py` | segmentation CLI (cylindrical bands, planes, STL dispatch) |
| `planes.py` | plane patch extraction; per-solid split |
| `main.py` | CLI entry point: mesh/3MF/STEP input → reconstructed STEP |
| `stl_io.py` | STL I/O: load, orientation, mesh volume/stats; routes `.3mf` |
| `io3mf.py` | stdlib `.3mf` reader (zip+XML, units → mm, item transforms) |
| `convert_3mf.py` | `.3mf` → `.stl` converter CLI (inspect / batch export) |
| `stl_to_step_gui.py` | tkinter batch GUI front-end for `main.py` |
| `reconstruct.py` | additive B-Rep reconstruction + validation |
| `assemble.py` | subtractive reconstruction (option B) |
| `primitives.py` | sphere/torus detection (seed-based primitive fitting) |
| `cone_fit.py`, `feature_classify.py`, `feature_tree.py`, `hybrid.py` | experimental analysis tools |
| `make_fixtures.py` | ground-truth fixture generator |
| `test_fixtures.py` | standalone parallel fixture suite |
| `run_local_tests.py`, `local_test_tiers.json` | local smoke / medium / full test tiers and real-part registry |
| `tests/test_pipeline.py` | pytest unit tests |
| `tests/test_3mf.py` | pytest: 3MF reader/converter + stl_io `.3mf` routing |
| `fixtures/` | ground-truth STEP + STL + manifest |
| `work/` | internal engineering notes (`STATE.md`, `FILLETS.md`) |
| `inbox/` | gitignored drop zone for user-supplied parts (not in the repo) |

## License

MIT — see [LICENSE](LICENSE).
