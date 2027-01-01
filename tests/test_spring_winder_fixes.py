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
    ("Spring Winder Bottom.stl", 64113.026, main_mod.EXIT_OK, 64109.7701, -10),
    ("Spring Winder Top.stl", 84254.939, main_mod.EXIT_FIDELITY, 84065.0362, -66),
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


def test_poly_hausdorff_2d_handles_different_vertex_sampling_on_same_rectangle():
    """Two slices of the same straight wall with different vertex positions along
    edges must have ~0 boundary Hausdorff distance so _canonicalize_loop matches."""
    import numpy as np
    import section_slabs

    p = np.array([[0.0, 0.0], [10.0, 0.0], [20.0, 0.0], [20.0, 10.0], [0.0, 10.0]])
    q = np.array([[0.0, 0.0], [4.0, 0.0], [16.0, 0.0], [20.0, 0.0], [20.0, 5.0], [20.0, 10.0], [0.0, 10.0]])
    assert section_slabs._poly_hausdorff_2d(p, q) < 1e-9
    reg = []
    out1 = section_slabs._canonicalize_loop(p, reg)
    out2 = section_slabs._canonicalize_loop(q, reg)
    assert out1 is out2


def test_unify_same_domain_collapses_stacked_boxes():
    """Two coplanar stacked boxes unify from 10 faces down to 6 with volume & Euler intact."""
    import cadquery as cq
    import section_slabs

    b1 = cq.Solid.makeBox(10.0, 5.0, 10.0, cq.Vector(0, 0, 0))
    b2 = cq.Solid.makeBox(10.0, 5.0, 10.0, cq.Vector(0, 5.0, 0))
    fused = b1.fuse(b2).Solids()[0]
    unified = section_slabs._unify_same_domain(fused)
    assert unified.isValid()
    assert len(unified.Faces()) == 6
    assert unified.Volume() == pytest.approx(1000.0, rel=1e-6)
