# decimate.py — shape-preserving planar decimation → STEP

Reduce the triangle count of a faceted (mostly planar) mesh **without
changing its shape**, then export a validated STEP solid. This is the
phase-4 CLI over the `decimate` engine (phase 1) and the `step_export`
B-Rep builder (phase 2), including the collinear-sliver collapse added
2026-12-30.

`decimate.py` is additive on `feature/planar-decimation`: a new module,
its tests, and this doc. It does **not** touch `main.py` or the README —
wiring the CLI into the main pipeline is a separate, later change on
`main` (after Grok's merge).

## Running

Activate the venv, then from the repo root:

```
python decimate.py IN OUT [--planar-tol T] [--strict]
```

| Argument | Meaning |
| :--- | :--- |
| `IN` | Faceted mesh to decimate: `.stl`, `.3mf` (via trimesh) or `.step`/`.stp` (tessellated with cadquery). |
| `OUT` | STEP output path — must end in `.step` or `.stp` (Dustin's decision, 2026-12-30: output stays in the STEP family). |
| `--planar-tol T` | Planarity distance tolerance (mm) for patch grouping. Default `1e-6`. |
| `--strict` | Merge only **exactly-coplanar** patches (forces tol → 0). |

Importing `decimate` stays lightweight (numpy only): the trimesh /
cadquery / OCP imports are lazy, inside the CLI and I/O helpers, so
`import decimate` never pulls in the heavy B-Rep stack.

## Pipeline

```
load (trimesh | cadquery tessellate)
  → decimate_mesh            sliver collapse + planar retessellation
  → step_export.mesh_to_step sew → solid → validate → write STEP
  → step_export.verify_step  re-import, exactly 1 solid, volume gate
```

Each stage is gated. The decimation stage refuses (`DECLINED`) if the
output would crack a watertight input, change its signed volume beyond
tolerance, or add degenerate triangles. The STEP stage refuses if the
sewn shape is not a single closed shell, or the re-imported solid's
volume disagrees with the in-memory one.

## Exit codes

Follow the repo contract (same as `main.py`):

**0** OK · **1** ERROR (unreadable input / crash) · **2** DECLINED (pipeline
ran but the shape can't be represented — open mesh, multi-shell part) ·
**3** USAGE (bad args / extension / missing file) · **4** FIDELITY
(STEP round-trip volume gate failed).

A successful run ends with a machine-readable line:

```
RESULT: OK exit=0 in=… out=… tris_in=… tris_out=… faces=… volume=…
```

## Shape preservation

Decimation is **shape-preserving by construction**:

- **Collinear sliver collapse** removes zero-width spikes (a triangle
  whose vertices are collinear but distinct) by merging the sliver and
  its neighbours. Each collapse is a net −2 triangles. Degree>3 slivers
  whose link is a *backtracking slit* are deferred and resolved by
  collapsing the spike tip first (cascading spike-tip resolution); a
  slit that cannot be resolved is left **verbatim** rather than cracked.
- **Planar retessellation** replaces each planar patch's over-tessellation
  with a minimal triangulation of the same polygon, keeping the patch's
  boundary and orientation.
- **Invariants** are checked on every run: watertight in/out, signed
  volume delta, and no *new* degenerate triangles. A refused patch is left
  untouched, never cracked.

## Corpus results (fixtures/stl, 2026-12-30)

| Input | Tris in → out | Slivers collapsed | STEP faces | Volume | Exit |
| :--- | :--- | :--- | :--- | :--- | :--- |
| Chair Tray | 29332 → 29124 | 0 | 16991 (4188 patch) | 758810 | 0 OK |
| Part_Holder | 62758 → 62610 | 0 | 44177 (4546 patch) | 296227 | 0 OK |
| Filament_Feeder | 25836 → 25558 | 83 | — | — | 2 DECLINED |

Chair Tray and Part_Holder export as valid single solids that round-trip
with `rel_volume_delta ≈ 1e-12` or better. Filament_Feeder collapses all
83 of its collinear slivers (unblocking face building — 0 degenerate
refusals) but then **DECLINES**: see the limitation below.

## Known limitations

- **Multi-shell parts DECLINE.** Filament_Feeder is one physical part
  whose tessellation splits into **6 disjoint closed shells** (gaps
  0.0006–0.0048 mm, no shared boundary curves). Sewing yields a 6-shell
  `TopAbs_COMPOUND`, not a single shell, and the single-solid STEP export
  honestly refuses. This is a pre-existing part structure, not a
  decimation artifact; single-solid export of it needs a decision
  (multi-solid export support, a mesh-repair/weld step, or accepting the
  limitation). Naive vertex welding was probed and rejected — it creates
  42–174 coincident-vertex degeneracies and breaks the census.
- **Retessellation vs. STEP re-grouping.** `mesh_to_step` re-groups the
  (already retessellated) mesh into patches, and that grouping is
  tolerance-sensitive: retessellated patches sit right at the planarity
  limit (worst deviation ≈ `tol`), so the STEP face count can differ
  slightly from exporting the raw mesh directly (Chair Tray: 16991 faces
  via the CLI vs 16978 raw). Both are valid solids with identical volume;
  the delta is ~0.08%. Collapsing retessellation out of the STEP-only
  path (sliver-collapse → `mesh_to_step` directly) is a candidate future
  optimization.
- **Single-face merge is a policy question, not a correctness need.**
  `step_export` already absorbs all tolerance-only patches gracefully
  (0 fallbacks), so merging lone patch faces into neighbours is a
  refinement awaiting sign-off, not a fix.

## Relationship to main.py

`main.py` keeps its own mesh→STEP reconstruction path. This CLI is the
standalone decimation tool; integrating it (e.g. as a `--decimate`
pre-pass or a new subcommand) is deferred to a tiny separate change on
`main` so the feature branch stays additive and reviewable.
