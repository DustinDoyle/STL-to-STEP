"""Regression pin: Spring Winder Top/Bottom pipeline behavior (Dustin
2026-12-30 fixture drop).

Both parts are complex curved fixtures that currently exceed the
analytic-reconstruction envelope: main.run() still produces a watertight,
manifold single solid for each, but the fidelity gate rejects them
(EXIT_FIDELITY=4, output retained for inspection).  Measured 2026-12-30
(cadquery 2.8.0 / OCP, deterministic):

  Spring Winder Top.stl     rc=4  input vol  84284.782 mm^3 (euler -65)
                            output vol 399113.947 mm^3 (euler -54)
                            373.53% volume error, deviation max 38.772 mm
  Spring Winder Bottom.stl  rc=4  input vol  64120.137 mm^3 (euler -10)
                            output vol  64460.037 mm^3 (euler -8)
                            0.530% volume error, deviation max 6.559 mm
                            (genus 6 -> 5 topology mismatch)

2026-12-31 UPGRADE (root cause: work/SPRING_WINDER_ROOT_CAUSE_20261231.md;
fix: fidelity._tessellate refinement-ladder re-meshing of mesher-refused
faces + a drop log in section_slabs): Top's axis-1 section-slab solid --
0.35% volume error -- was being silently discarded because OCCT refused to
tessellate two of its faces at the base deflection, and section_slabs
dropped the candidate on that ValueError; the pipeline then fell back to
its bounding-box box (the 373% / 38.77 mm numbers above).  With the heal,
Top reconstructs as the 7-slab solid.  Measured 2026-12-31 (deterministic):

  Spring Winder Top.stl     rc=4  input vol  84284.782 mm^3 (euler -65)
                            output vol  83986.451 mm^3 (euler -68)
                            0.354% volume error, deviation max 6.911 mm
                            (reason=deviation,topology; the euler mismatch
                            and input closed=False come from the input's
                            stray non-manifold sliver -- root-cause doc)

Bottom is UNCHANGED by the fix (its slab compare never hit the
tessellation failure; its 6.56 mm deviation is the structural limit of
line+arc slabs on 71.8% curved surface).

Dustin's CAD specs (volume 84254.939 / 64113.026 mm^3 at density
0.00785 g/mm^3) match the STL inputs within tessellation tolerance and
are pinned here through fidelity's own input loader.

If the pipeline ever reconstructs these faithfully (EXIT_OK), this test
must be updated deliberately with the new evidence -- do not loosen it
blindly.  The decimation-side corpus tests live on the
feature/planar-decimation branch (tests/test_decimate_spring_winder.py).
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
from reconstruct import check_manifold

FIXTURE_DIR = os.path.join(REPO, "fixtures", "stl")

# (fixture, dustin_spec_volume, pinned_output_volume, output_euler)
CASES = [
    ("Spring Winder Top.stl", 84254.939, 83986.4507, -68),
    ("Spring Winder Bottom.stl", 64113.026, 64460.0368, -8),
]


@pytest.mark.parametrize("name,spec_volume,out_volume,out_euler", CASES)
def test_spring_winder_pipeline_fidelity_pinned(name, spec_volume,
                                                out_volume, out_euler,
                                                tmp_path):
    stl = os.path.join(FIXTURE_DIR, name)
    if not os.path.isfile(stl):
        pytest.skip(f"{name} fixture not present")

    # The STL input matches Dustin's CAD spec within tessellation tolerance.
    in_body = fidelity._load_input(stl)[0]
    assert in_body["volume"] == pytest.approx(spec_volume, rel=1e-3)

    out = str(tmp_path / name.replace(".stl", ".step"))
    rc = main_mod.run(stl, out)

    # Current behavior: the gate rejects the reconstruction (output kept).
    assert rc == main_mod.EXIT_FIDELITY
    assert os.path.isfile(out)

    solids = cq.importers.importStep(out).solids().vals()
    assert len(solids) == 1
    s = solids[0]
    assert s.isValid()
    assert check_manifold(s) == 0

    out_body = fidelity._solid_body(s)
    assert out_body["volume"] == pytest.approx(out_volume, rel=0.02)
    assert out_body["euler"] == out_euler
    # The reconstruction is topology-mismatched; that is part of why the
    # gate fails (Top: -65 -> -68 via the input's stray sliver,
    # Bottom: genus 6 -> 5).
    assert out_body["euler"] != in_body["euler"]
