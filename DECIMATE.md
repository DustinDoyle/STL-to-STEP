# decimate.py — shape-preserving planar decimation → STEP

Reduce the triangle count of a faceted (mostly planar) mesh **without
changing its shape**, then export a validated STEP solid. This is the
phase-4 CLI over the `decimate` engine (phase 1), the `step_export`
B-Rep builder (phase 2), the phase-3 exact-coplanarity merge gate, and
the collinear-sliver collapse / multi-solid export added 2026-12-30.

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
  → step_export.mesh_to_step manifold gate → sew → solid(s) → validate → STEP
  → step_export.verify_step  re-import, expected solid count, volume gate
```

Each stage is gated. The decimation stage refuses (`DECLINED`) if the
output would crack a watertight input, change its signed volume beyond
tolerance, or add degenerate triangles. The STEP stage:

- requires a **closed 2-manifold** input (every undirected edge shared by
  exactly two triangles) — open meshes (boundary edges) and non-manifold
  contact (an edge shared by >2 faces, e.g. two surfaces touching) are
  declined up front;
- merges each **exactly-coplanar** patch (phase-3 gate, deviation
  ≤ `EXACT_COPLANAR_TOL = 1e-12` from its reference plane) into ONE face;
  tolerance-only patches stay faceted (Dustin's decision — see
  `work/preserve_20261230/FINDINGS_coplanarity_20261230.md`);
- sews into one solid per closed shell — **N disjoint shells export as N
  solids in one STEP compound** (multi-component parts);
- accepts a solid only if `BRepCheck_Analyzer` validates it (an invalid
  solid is offered to `ShapeFix_Solid`, accepted only if repaired-valid
  *and* volume-unchanged within `MAX_REPAIR_REL_VOL`), and the re-imported
  solid count + total volume agree with the exported shape.

## Exit codes

Follow the repo contract (same as `main.py`):

**0** OK · **1** ERROR (unreadable input / crash) · **2** DECLINED (pipeline
ran but the shape can't be represented — open or non-manifold mesh) ·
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

## Corpus results (fixtures/stl, 2026-12-30, post phase-3 + multi-solid)

| Input | Tris in → out | Slivers collapsed | STEP faces (patch / tri) | Solids | Volume | Exit |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| Chair Tray | 29332 → 29124 | 0 | 20497 (805 / 19692) | 1 | 758810 | 0 OK |
| Part_Holder | 62758 → 62610 | 0 | 46498 (2565 / 43933) | 1 | 296227 | 0 OK |
| Filament_Feeder | 25836 → 25558 | 83 | 20811 (1174 / 19637) | **6** (1 repaired) | 86652.8 | 0 OK |

Chair Tray, Part_Holder and Filament_Feeder all export as valid STEP solids
that round-trip with `rel_volume_delta ≤ 8e-12`. Filament_Feeder — the
multi-component part — collapses all 83 of its collinear slivers and now
exports its **6 disjoint closed shells as one STEP compound of 6 solids**
(was `DECLINED` before multi-solid support; see the limitation below). One
of its solids needed `ShapeFix_Solid` (a pinched merged-patch wire sewed
into a BRepCheck-invalid solid; the repair was volume-stable, so it was
accepted). The face counts above are with the phase-3 exact-coplanarity
gate: retessellation leaves many patches a few nm off their reference
plane (chained drift, bounded by the 2·tol planarity gate), and those
tolerance-only patches stay faceted rather than becoming marginal merged
faces — which is why the CLI face counts are higher than the pre-phase-3
"merge everything" numbers (Chair Tray 16991 → 20497, Part_Holder 44177 →
46498). Both are valid solids with identical volume.

## Known limitations

- **Multi-shell parts export as solid compounds.** Filament_Feeder is one
  physical part whose tessellation splits into **6 disjoint closed shells**
  (gaps 0.0006–0.0048 mm, no shared boundary curves). `mesh_to_step` now
  sews each closed shell into its own solid and exports them as **one STEP
  compound of 6 solids** (was a single-solid refusal before multi-solid
  support). Naive vertex welding is still rejected — it creates 42–174
  coincident-vertex degeneracies and breaks the census; the compound path
  keeps each shell's topology intact instead.
- **Open / non-manifold meshes DECLINE.** The STEP stage requires a closed
  2-manifold input. Spring Winder Top still declines: besides its stray
  10-face sliver (negative volume, −0.0054 mm³), the sliver touches the
  body along a **non-manifold edge** (shared by 4 faces), so no clean solid
  can be sewn from it. This is pre-existing broken tessellation, not a
  decimation artifact. (Spring Winder Bottom — a genus-6 single closed
  shell — exports fine.)
- **Phase-3 gate raises CLI face counts.** The exact-coplanarity merge gate
  facets tolerance-only patches, and retessellation leaves many patches a
  few nm off their reference plane (chained drift up to ~2·tol). So CLI
  face counts are higher than the pre-phase-3 "merge everything" numbers
  (Chair Tray 16991 → 20497). This is Dustin's intended policy (avoid
  marginal merged faces); see the corpus table above.
- **Retessellation vs. STEP re-grouping.** `mesh_to_step` re-groups the
  (already retessellated) mesh into patches, and that grouping is
  tolerance-sensitive, so the STEP face count can differ slightly from
  exporting the raw mesh directly. Both are valid solids with identical
  volume. Collapsing retessellation out of the STEP-only path
  (sliver-collapse → `mesh_to_step` directly) is a candidate future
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
