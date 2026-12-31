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

2026-12-31 parametric slab + chamfer-band draft + oblique-plane cutter + hygiene
(work/SPRING_WINDER_PARAMETRIC_20261231.md):
  - section_slabs fixes: short-vs-bad arc status, arc bbox guard in _make_wire,
    compound unpacking in _fuse_shapes, cross-slab loop canonicalization,
    gated outer-rim chamfer-band DraftAngle, and gated cluster-bounded
    oblique-plane half-space cutter (with concave pair intersection).
  - mesh_hygiene: conservative removal of Top's stray 10-face inverted sliver
    so cleaned input Euler is -66 (genus 34).
  Spring Winder Bottom.stl  rc=0 (EXIT_OK)
                            input vol  64120.137 mm^3 (CAD spec 64113.026)
                            output vol 64112.553 mm^3 (error 0.012% vs mesh,
                            0.0007% vs spec), Euler -10 -> -10 (genus 6 match),
                            deviation max 0.0221 mm (in->out 0.0201, out->in
                            0.0221, limit 0.5931 mm), 122 analytic faces
                            (68 plane, 49 cylinder, 5 cone, 0 B-splines).
  Spring Winder Top.stl     rc=4 (EXIT_FIDELITY; reason=deviation only --
                            topology now matches Euler -66 -> -66, genus 34;
                            remaining deviation is local curved transitions +
                            1.00 mm engraved back-wall text)
                            output vol 84070.381 mm^3 (error 0.254% vs mesh,
                            0.219% vs spec), Euler -66 -> -66 (match),
                            deviation max 2.492 mm (in->out 2.492, out->in
                            1.710, limit 0.7497 mm), 259 analytic faces
                            (184 plane, 75 cylinder, 0 B-splines).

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
import mesh_hygiene
from reconstruct import check_manifold

FIXTURE_DIR = os.path.join(REPO, "fixtures", "stl")

# (fixture, dustin_spec_volume, expected_rc, pinned_output_volume, output_euler)
CASES = [
    ("Spring Winder Bottom.stl", 64113.026, main_mod.EXIT_OK, 64112.5528, -10),
    ("Spring Winder Top.stl", 84254.939, main_mod.EXIT_FIDELITY, 84070.3812, -66),
]


@pytest.mark.parametrize(
    "name,spec_volume,expected_rc,out_volume,out_euler",
    CASES,
)
def test_spring_winder_pipeline_fidelity_pinned(
    name, spec_volume, expected_rc, out_volume, out_euler, tmp_path,
):
    stl = os.path.join(FIXTURE_DIR, name)
    if not os.path.isfile(stl):
        pytest.skip(f"{name} fixture not present")

    # The STL input matches Dustin's CAD spec within tessellation tolerance.
    in_body = fidelity._load_input(stl)[0]
    assert in_body["volume"] == pytest.approx(spec_volume, rel=1e-3)

    # Hygiene-cleaned input topology (what main.py checks against).
    rv, rf = mesh_hygiene.load_stl(stl)
    cv, cf, _ = mesh_hygiene.strip_stray_components(rv, rf)
    mv, mf = mesh_hygiene.merge_vertices(cv, cf)
    import trimesh
    clean_euler = int(trimesh.Trimesh(vertices=mv, faces=mf, process=False).euler_number)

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
    assert out_body["volume"] == pytest.approx(out_volume, rel=0.005)
    assert out_body["euler"] == out_euler
    assert out_body["euler"] == clean_euler
