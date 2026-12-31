"""Spring Winder Top/Bottom corpus tests (feature-branch decimation corpus).

Fixtures dropped in by Dustin 2026-12-30 (untracked on main at the time,
committed here with this suite).  These are the first REAL curved parts in
the decimation corpus -- everything in test_decimate.py is synthetic.

Measured ground truth (trimesh, force="mesh"):

  Spring Winder Top.stl     V=13416 F=26964  watertight=False  vol=84284.782
                            euler=-65, 0 slivers; TWO connected components:
                            a 26954-face body plus a stray 10-face
                            negative-volume (-0.005 mm^3) artifact.
  Spring Winder Bottom.stl  V=5290  F=10600  watertight=True   vol=64120.137
                            euler=-10 (genus 6), 0 slivers, single shell.

What the corpus pins:

  * decimation runs on both parts without tripping an invariant, and
    preserves volume / bbox / COM / inertia to tight tolerance
    (Dustin's shape-preservation invariants),
  * Bottom (clean watertight shell) completes the full STEP round-trip
    despite its genus-6 topology,
  * Top declines at STEP export (stray multi-body component -> the sewn
    shape is not a single valid solid), matching the CLI's DECLINED=2
    semantics on a real fixture rather than a synthetic open mesh.

Spec provenance: Dustin's CAD specs (density 0.00785 g/mm^3) are pinned in
test_fixtures_match_specs within tessellation tolerance -- the STL is a
tessellated export of the CAD model, so small volume/area deltas are
expected, not regressions.
"""
import os
import sys

for _v in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_v, "1")

import numpy as np
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import decimate as D
import step_export as S

trimesh = pytest.importorskip("trimesh")

FIXTURE_DIR = os.path.join(ROOT, "fixtures", "stl")
TOP = os.path.join(FIXTURE_DIR, "Spring Winder Top.stl")
BOTTOM = os.path.join(FIXTURE_DIR, "Spring Winder Bottom.stl")

pytestmark = pytest.mark.skipif(
    not (os.path.isfile(TOP) and os.path.isfile(BOTTOM)),
    reason="Spring Winder Top/Bottom fixtures not present",
)

# Dustin's CAD specs (2026-12-30).  The STLs are tessellated exports of the
# CAD model, so volume/area agree to ~0.05% and bbox/COM to ~0.01 mm.
SPEC = {
    "Spring Winder Top.stl": {
        "volume": 84254.939,          # mm^3
        "area": 29381.954,            # mm^2
        "extents": (76.00, 45.45, 121.002),
        "com": (-1.124, 5.30, -15.278),
    },
    "Spring Winder Bottom.stl": {
        "volume": 64113.026,
        "area": 19541.257,
        "extents": (75.00, 20.85, 89.502),
        "com": (-4.207, -71.23, -11.111),
    },
}


def _load(path):
    return trimesh.load(path, force="mesh")


def _mesh_stats(mesh):
    return {
        "volume": float(mesh.volume),
        "area": float(mesh.area),
        "extents": np.asarray(mesh.extents, dtype=np.float64),
        "com": np.asarray(mesh.center_mass, dtype=np.float64),
        "inertia": np.asarray(mesh.moment_inertia, dtype=np.float64),
    }


def _assert_shape_preserved(before, after):
    """Decimation must not move the shape: volume, bbox, COM, inertia."""
    b, a = _mesh_stats(before), _mesh_stats(after)
    assert a["volume"] == pytest.approx(b["volume"], rel=1e-9)
    assert np.allclose(a["extents"], b["extents"], atol=1e-6)
    assert np.allclose(a["com"], b["com"], atol=1e-6)
    assert np.allclose(a["inertia"], b["inertia"], rtol=1e-6)


# --------------------------------------------------------------------------
# spec provenance
# --------------------------------------------------------------------------
@pytest.mark.parametrize("name", ["Spring Winder Top.stl",
                                  "Spring Winder Bottom.stl"])
def test_fixtures_match_specs(name):
    """The committed STLs match Dustin's CAD specs within tessellation
    tolerance (volume/area < 0.1%, bbox/COM < 0.02 mm)."""
    mesh = _load(os.path.join(FIXTURE_DIR, name))
    spec = SPEC[name]
    assert mesh.volume == pytest.approx(spec["volume"], rel=1e-3)
    assert mesh.area == pytest.approx(spec["area"], rel=1e-3)
    assert np.allclose(mesh.extents, spec["extents"], atol=0.02)
    assert np.allclose(mesh.center_mass, spec["com"], atol=0.02)


# --------------------------------------------------------------------------
# Bottom: clean watertight shell -> full round-trip
# --------------------------------------------------------------------------
def test_bottom_decimation_preserves_shape():
    mesh = _load(BOTTOM)
    assert mesh.is_watertight
    res = D.decimate_mesh(mesh.vertices, mesh.faces, collapse_degenerate=True)
    st = res.stats
    assert st["watertight_in"] is True
    assert st["watertight_out"] is True
    assert st["rel_volume_delta"] < 1e-9
    assert st["n_tri_out"] <= st["n_tri_in"]
    out = trimesh.Trimesh(vertices=res.verts, faces=res.tris, process=False)
    _assert_shape_preserved(mesh, out)


def test_bottom_step_roundtrip(tmp_path):
    """Genus-6 single shell sews into one valid solid and round-trips."""
    mesh = _load(BOTTOM)
    res = D.decimate_mesh(mesh.vertices, mesh.faces, collapse_degenerate=True)
    out_path = str(tmp_path / "spring_winder_bottom.step")
    step_res = S.mesh_to_step(res.verts, res.tris, out_path,
                              tol=D.DEFAULT_TOL)
    report = S.verify_step(out_path, solid=step_res.solid)
    assert report["valid"] is True
    assert report["rel_volume_delta"] < 1e-9
    assert step_res.stats["volume"] == pytest.approx(mesh.volume, rel=1e-6)


# --------------------------------------------------------------------------
# Top: stray multi-body component -> decimates, but declines at STEP
# --------------------------------------------------------------------------
def test_top_decimation_runs_and_preserves_shape():
    """Top is not watertight (stray 10-face negative-volume component), so
    the watertight/volume invariants do not gate it; decimation still runs
    and preserves the shape."""
    mesh = _load(TOP)
    assert not mesh.is_watertight
    res = D.decimate_mesh(mesh.vertices, mesh.faces, collapse_degenerate=True)
    st = res.stats
    assert st["watertight_in"] is False
    assert st["watertight_out"] is False
    assert st["n_tri_out"] <= st["n_tri_in"]
    out = trimesh.Trimesh(vertices=res.verts, faces=res.tris, process=False)
    _assert_shape_preserved(mesh, out)


def test_top_step_export_declines(tmp_path):
    """The stray second component makes the sewn shape unusable as a solid:
    mesh_to_step raises StepExportError (the CLI maps this to DECLINED=2)."""
    mesh = _load(TOP)
    res = D.decimate_mesh(mesh.vertices, mesh.faces, collapse_degenerate=True)
    out_path = str(tmp_path / "spring_winder_top.step")
    with pytest.raises(S.StepExportError):
        S.mesh_to_step(res.verts, res.tris, out_path, tol=D.DEFAULT_TOL)
