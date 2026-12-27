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

# regenerate the fixture ground truth
.venv/bin/python make_fixtures.py
```

## Tests

```bash
.venv/bin/python -m pytest tests/ -q        # unit tests (~1 min)
.venv/bin/python test_fixtures.py           # full ground-truth suite
```

The fixture suite runs every fixture shape through the complete pipeline
(segment → reconstruct → assemble → volume check) and compares against the
manifest. It uses a fork-based process pool (one worker process per task, BLAS
pinned to 1 thread per worker — never threads, to avoid oversubscription);
default 8 workers, ~3× faster than serial. Options: `--workers N`,
`--levels coarse,medium,fine`, `--filter SUBSTR`. Wall time is floored by the
slowest single task (`filleted_box_all__fine`).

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
| `tests/test_pipeline.py` | pytest unit tests |
| `tests/test_3mf.py` | pytest: 3MF reader/converter + stl_io `.3mf` routing |
| `fixtures/` | ground-truth STEP + STL + manifest |
| `work/` | internal engineering notes (`STATE.md`, `FILLETS.md`) |
| `inbox/` | gitignored drop zone for user-supplied parts (not in the repo) |

## License

MIT — see [LICENSE](LICENSE).
