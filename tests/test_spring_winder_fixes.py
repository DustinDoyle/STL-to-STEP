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
                            output vol 84109.00 mm^3 (error 0.209% vs mesh,
                            0.173% vs spec), Euler -66 -> -66 (match),
                            deviation max 1.677 mm (in->out 1.624, out->in
                            1.677, limit 0.7497 mm), 261 analytic faces
                            (186 plane, 75 cylinder, 0 B-splines) after 2D
                            convex-hull prism oblique-cut bounding.

Dustin's CAD specs (volume 84254.939 / 64113.026 mm^3 at density
0.00785 g/mm^3) match the STL inputs within tessellation tolerance and
are pinned here through fidelity's own input loader.

2027-01-01: the max-deviation figures above are no longer history-only
-- test_spring_winder_pipeline_fidelity_pinned asserts them per case
(pinned_dev column, rel 5%) by parsing the pipeline's own fidelity gate
stdout ("deviation max=" line), which is the source of truth for the
gate decision and for the figures recorded above.
"""
import contextlib
import io
import os
import re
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

# (fixture, dustin_spec_volume, expected_rc, pinned_output_volume, output_euler,
#  pinned_max_deviation_mm)
# Max deviation is the Stage D headline metric (2026-12-31 hull-prism oblique
# cut: Top 2.4920 -> 1.6770 mm) and is pinned exactly as fidelity.check()
# computes it -- _sample() is deterministic (linspace stride + extremes, no
# RNG), so both directions reproduce run-to-run (verified 2026-12-31 E2E).
CASES = [
    ("Spring Winder Bottom.stl", 64113.026, main_mod.EXIT_OK, 64112.5528, -10, 0.0221),
    ("Spring Winder Top.stl", 84254.939, main_mod.EXIT_FIDELITY, 84108.9975, -66, 1.6770),
]


@pytest.mark.parametrize(
    "name,spec_volume,expected_rc,out_volume,out_euler,pinned_dev",
    CASES,
)
def test_spring_winder_pipeline_fidelity_pinned(
    name, spec_volume, expected_rc, out_volume, out_euler, pinned_dev, tmp_path,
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
    # Capture the pipeline's own fidelity-check stdout so the deviation
    # pin reflects the REAL gate computation (its input cleaning, solid
    # import and tessellation choices included).  A test-side
    # reconstruction via fidelity._load_input/_group_cavities/_solid_body
    # is NOT equivalent -- it measured 1.8336 mm on Top where the gate
    # itself computed 1.6770 mm (2027-01-01); the gate is the source of
    # truth, and this line is what the E2E logs and the module-history
    # block above record.
    with contextlib.redirect_stdout(io.StringIO()) as cap:
        rc = main_mod.run(stl, out)
    fidelity_text = cap.getvalue()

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

    # Max surface deviation, parsed from the pipeline's own fidelity gate
    # output (the same "deviation max=" line fidelity.check() prints and
    # the module-history block above records).  Pins the output's geometry
    # quality, which the volume and Euler pins alone cannot catch (e.g. the
    # pre-Stage-D rectangular oblique cut passed the old pins at 2.49 mm on
    # Top).
    m = re.search(r"deviation max=([\d.]+) mm", fidelity_text)
    assert m is not None, "fidelity gate did not report a deviation"
    dev = float(m.group(1))
    assert dev == pytest.approx(pinned_dev, rel=0.05)


def test_oblique_cut_prism_uses_hull_for_nonrectangular_footprint():
    """Large oblique plane with a triangular 2D footprint builds a smaller
    pure-planar hull prism instead of an over-cutting rectangular box."""
    import numpy as np
    import section_slabs

    # Triangular footprint in (X, Z) with axis=1 (Y): hull area = 0.5 * bbox
    rng = np.random.default_rng(7)
    u = rng.uniform(0.0, 20.0, size=200)
    v = rng.uniform(0.0, 20.0, size=200)
    mask = (u + v) <= 20.0
    pts = np.column_stack([u[mask] + 10.0, np.full(mask.sum(), 5.0), v[mask] + 10.0])
    pmin = pts.min(axis=0)
    pmax = pts.max(axis=0)
    body = {"lo": np.array([0.0, 0.0, 0.0]), "hi": np.array([40.0, 20.0, 40.0])}
    ns = [np.array([0.0, -0.8660254, -0.5])]

    box = section_slabs._make_oblique_cut_box(pmin, pmax, ns, 1, body, is_large=True)
    prism = section_slabs._make_oblique_cut_prism(pts, pmin, pmax, ns, 1, body, is_large=True)

    assert prism.isValid()
    assert all(f.geomType() == "PLANE" for f in prism.Faces())
    assert prism.Volume() < 0.75 * box.Volume()
