"""Regression pin: Spring Winder Top/Bottom pipeline behavior (Dustin
2026-12-30 fixture drop).

Both parts are complex curved fixtures that exceed the analytic-
reconstruction envelope; main.run() now exits 0 for both via the
decimation-recovery fallback (EXIT_OK).  History, measured with
cadquery 2.8.0 / OCP (deterministic):

2026-12-30 baseline -- the fidelity gate rejected both reconstructions
(EXIT_FIDELITY=4, output retained for inspection):

  Spring Winder Top.stl     rc=4  input vol  84284.782 mm^3 (euler -65)
                             output vol 399113.947 mm^3 (euler -54)
                             373.53% volume error, deviation max 38.772 mm
  Spring Winder Bottom.stl  rc=4  input vol  64120.137 mm^3 (euler -10)
                             output vol  64460.037 mm^3 (euler -8)
                             0.530% volume error, deviation max 6.559 mm
                             (genus 6 -> 5 topology mismatch)

2026-12-31 UPGRADE 1 (root cause: work/SPRING_WINDER_ROOT_CAUSE_20261231.md;
fix: fidelity._tessellate refinement-ladder re-meshing of mesher-refused
faces + a drop log in section_slabs): Top's axis-1 section-slab solid --
0.35% volume error -- was being silently discarded because OCCT refused to
tessellate two of its faces at the base deflection, and section_slabs
dropped the candidate on that ValueError; the pipeline then fell back to
its bounding-box box.  With the heal, Top reconstructs as the 7-slab solid
(rc=4, 0.354% volume error, deviation max 6.911 mm -- still fidelity-
gated: the residual deviation is the structural limit of line+arc slabs
on curved spring surfaces).

2026-12-31 UPGRADE 2 (exit 0, this branch fix/spring-winder-exit0):
mesh_hygiene strips Top's inverted 10-face stray shell (the root-cause
doc's non-manifold artifact), and _run_with_fallbacks gains a
decimation-recovery last resort (decimate + direct STEP export, fidelity-
checked) for EXIT_DECLINED/EXIT_FIDELITY .stl/.3mf inputs.  fidelity
also now skips mesher-refused faces whose area is <= ZERO_AREA_FACE_EPS
(Top's decimated STEP carried two zero-width needle faces, areas
8.8e-9 and 5.9e-12 mm^2, that no OCCT deflection can triangulate;
volume/Euler/closedness are B-Rep-derived, deviation sampling is
unaffected).  Measured end-to-end through main.run() 2026-12-31
(deterministic):

  Spring Winder Top.stl     rc=0  cleaned input vol 84284.788 mm^3
                                 (euler -66, stray shell removed)
                             output vol  84284.788 mm^3 (euler -66)
                             1 solid / 15958 faces, valid, manifold,
                             rel_volume_delta 4.2e-11, 133.9 s
  Spring Winder Bottom.stl  rc=0  input vol 64120.137 mm^3 (euler -10)
                             output vol  64120.137 mm^3 (euler -10)
                             1 solid / 5830 faces, valid, manifold,
                             rel_volume_delta 9.4e-13, 63.6 s

Dustin's CAD specs (volume 84254.939 / 64113.026 mm^3 at density
0.00785 g/mm^3) match the STL inputs within tessellation tolerance
(rel 3.5e-4 / 1.1e-4) and are pinned through fidelity's own input
loader; the decimated output preserves the (cleaned) input topology
exactly (euler -66 / -10).

If the pipeline behavior for these fixtures ever changes, update this
test deliberately with the new evidence -- do not loosen it blindly.
The decimation-side corpus tests live in tests/test_decimate_spring_winder.py.
"""
import os
import sys

import cadquery as cq
import pytest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

import fidelity
import main as main_mod
import mesh_hygiene
from reconstruct import check_manifold

FIXTURE_DIR = os.path.join(REPO, "fixtures", "stl")


def _cleaned_body(stl):
    """The input body as the exit-0 path sees it: raw load, vertex merge,
    stray-component strip (mesh_hygiene), then fidelity's body metrics."""
    verts, faces = mesh_hygiene.load_stl(stl)
    verts, faces = mesh_hygiene.merge_vertices(verts, faces)
    verts, faces, _report = mesh_hygiene.strip_stray_components(verts, faces)
    v, f = fidelity._mesh(verts[faces])
    return fidelity._body(v, f)


# (fixture, dustin_spec_volume, pinned_output_volume, output_euler)
CASES = [
    ("Spring Winder Top.stl", 84254.939, 84284.7879, -66),
    ("Spring Winder Bottom.stl", 64113.026, 64120.1370, -10),
]


@pytest.mark.parametrize("name,spec_volume,out_volume,out_euler", CASES)
def test_spring_winder_pipeline_exit_ok_pinned(name, spec_volume,
                                               out_volume, out_euler,
                                               tmp_path):
    stl = os.path.join(FIXTURE_DIR, name)
    if not os.path.isfile(stl):
        pytest.skip(f"{name} fixture not present")

    # The raw STL matches Dustin's CAD spec within tessellation tolerance.
    in_body = fidelity._load_input(stl)[0]
    assert in_body["volume"] == pytest.approx(spec_volume, rel=1e-3)

    out = str(tmp_path / name.replace(".stl", ".step"))
    rc = main_mod.run(stl, out)

    # Exit-0 behavior: the decimation-recovery fallback produces a valid,
    # manifold single solid whose fidelity check passes.
    assert rc == main_mod.EXIT_OK
    assert os.path.isfile(out)

    solids = cq.importers.importStep(out).solids().vals()
    assert len(solids) == 1
    s = solids[0]
    assert s.isValid()
    assert check_manifold(s) == 0

    out_body = fidelity._solid_body(s)
    assert out_body["volume"] == pytest.approx(out_volume, rel=1e-4)
    assert out_body["volume"] == pytest.approx(spec_volume, rel=1e-3)
    assert out_body["closed"]
    assert out_body["euler"] == out_euler

    # The decimation path preserves the cleaned input's topology and
    # volume exactly (rel_volume_delta <= 1e-10 measured); the cleaned
    # euler is the contract the fidelity gate enforces.
    cleaned = _cleaned_body(stl)
    assert cleaned["closed"]
    assert cleaned["euler"] == out_euler
    assert cleaned["volume"] == pytest.approx(out_volume, rel=1e-4)
