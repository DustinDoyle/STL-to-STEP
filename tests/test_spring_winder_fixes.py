"""Regression pin: Spring Winder Top/Bottom pipeline behavior (Dustin
2026-12-30 fixture drop).

Measured history (cadquery 2.8.0 / OCP, deterministic):

2026-12-30 baseline (pre-tessellation-heal):
  Spring Winder Top.stl     rc=4  input vol  84284.782 mm^3 (euler -65)
                            output vol 399113.947 mm^3 (euler -54)
                            373.53% volume error, deviation max 38.772 mm
  Spring Winder Bottom.stl  rc=4  input vol  64120.137 mm^3 (euler -10)
                            output vol  64460.037 mm^3 (euler -8)
                            0.530% volume error, deviation max 6.559 mm
                            (genus 6 -> 5 topology mismatch)

2026-12-31 tessellation-heal (work/SPRING_WINDER_ROOT_CAUSE_20261231.md):
  Spring Winder Top.stl     rc=4  input vol  84284.782 mm^3 (euler -65)
                            output vol  83986.451 mm^3 (euler -68)
                            0.354% volume error, deviation max 6.911 mm

2026-12-31 parametric slab + chamfer-band draft (work/SPRING_WINDER_PARAMETRIC_20261231.md):
  - section_slabs fixes: short-vs-bad arc status, arc bbox guard in _make_wire,
    compound unpacking in _fuse_shapes, cross-slab loop canonicalization, and
    gated outer-rim chamfer-band DraftAngle with mesh-derived angle.
  Spring Winder Bottom.stl  rc=0 (EXIT_OK)
                            input vol  64120.137 mm^3 (CAD spec 64113.026)
                            output vol 64112.553 mm^3 (error 0.012% vs mesh,
                            0.0007% vs spec), Euler -10 -> -10 (genus 6 match),
                            deviation max 0.0221 mm (in->out 0.0201, out->in
                            0.0221, limit 0.5931 mm), 122 analytic faces
                            (68 plane, 49 cylinder, 5 cone, 0 B-splines).
  Spring Winder Top.stl     rc=4 (EXIT_FIDELITY; oblique roof/underside cuts,
                            stray-sliver hygiene, and 1.00 mm engraved back-wall
                            text remain open)
                            output vol 83280.416 mm^3 (error 1.192%),
                            Euler -65 -> -68, deviation max 8.206 mm,
                            364 analytic faces (270 plane, 94 cylinder, 0 B-splines).

Dustin's CAD specs (volume 84254.939 / 64113.026 mm^3 at density
0.00785 g/mm^3) match the STL inputs within tessellation tolerance and
are pinned here through fidelity's own input loader.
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

# (fixture, dustin_spec_volume, expected_rc, pinned_output_volume, output_euler, expect_euler_match)
CASES = [
    ("Spring Winder Bottom.stl", 64113.026, main_mod.EXIT_OK, 64112.5528, -10, True),
    ("Spring Winder Top.stl", 84254.939, main_mod.EXIT_FIDELITY, 83280.4155, -68, False),
]


@pytest.mark.parametrize(
    "name,spec_volume,expected_rc,out_volume,out_euler,expect_euler_match",
    CASES,
)
def test_spring_winder_pipeline_fidelity_pinned(
    name, spec_volume, expected_rc, out_volume, out_euler, expect_euler_match,
    tmp_path,
):
    stl = os.path.join(FIXTURE_DIR, name)
    if not os.path.isfile(stl):
        pytest.skip(f"{name} fixture not present")

    # The STL input matches Dustin's CAD spec within tessellation tolerance.
    in_body = fidelity._load_input(stl)[0]
    assert in_body["volume"] == pytest.approx(spec_volume, rel=1e-3)

    out = str(tmp_path / name.replace(".stl", ".step"))
    rc = main_mod.run(stl, out)

    assert rc == expected_rc
    assert os.path.isfile(out)

    solids = cq.importers.importStep(out).solids().vals()
    assert len(solids) == 1
    s = solids[0]
    assert s.isValid()
    assert check_manifold(s) == 0
    assert not any(
        f.geomType() in ("BSPLINE", "BEZIER", "OTHER") for f in s.Faces()
    )

    out_body = fidelity._solid_body(s)
    rel_tol = 0.005 if expected_rc == main_mod.EXIT_OK else 0.02
    assert out_body["volume"] == pytest.approx(out_volume, rel=rel_tol)
    assert out_body["euler"] == out_euler
    if expect_euler_match:
        assert out_body["euler"] == in_body["euler"]
    else:
        assert out_body["euler"] != in_body["euler"]
