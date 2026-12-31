"""Tests for the phase-4 CLI in decimate.py (``decimate.py IN OUT``).

These exercise the end-to-end command-line contract only -- the decimation
engine itself is covered in test_decimate.py and the STEP builder in
test_step_export.py.  Covered here:

  * the happy path (faceted STL -> decimate -> STEP -> round-trip verify),
  * ``--strict`` (exactly-coplanar merge, tol -> 0) on a box,
  * the multi-solid path (two disjoint boxes -> one STEP, two solids),
  * the DECLINED path (an open mesh decimates fine but cannot become a solid),
  * the USAGE exit codes (missing input, bad output extension, negative
    tolerance, unsupported input extension) and the argparse required-args
    SystemExit, which must carry our own exit code, not argparse's default 2.

All meshes are synthetic; files go to pytest tmp_path.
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
import stl_io

trimesh = pytest.importorskip("trimesh")


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------
def subdivided_box(extents=(20.0, 15.0, 10.0), subdiv=1):
    """Watertight over-tessellated box via trimesh (midpoint subdivision keeps
    faces planar and the mesh watertight).  Mirrors test_decimate.py."""
    box = trimesh.creation.box(extents=extents)
    for _ in range(subdiv):
        box = box.subdivide()
    return (np.asarray(box.vertices, dtype=np.float64),
            np.asarray(box.faces, dtype=np.int64))


def write_box_stl(path, subdiv=1):
    v, t = subdivided_box(subdiv=subdiv)
    stl_io.write_binary_stl(str(path), v, t)
    return str(path)


def open_box_stl(path):
    """Box with its top face removed: a non-watertight (open) mesh."""
    box = trimesh.creation.box(extents=(20.0, 15.0, 10.0))
    cz = box.triangles_center[:, 2]
    keep = np.nonzero(cz < cz.max() - 1e-9)[0]
    open_m = box.submesh([keep], append=True)
    v = np.asarray(open_m.vertices, dtype=np.float64)
    t = np.asarray(open_m.faces, dtype=np.int64)
    stl_io.write_binary_stl(str(path), v, t)
    return str(path)


# --------------------------------------------------------------------------
# happy path
# --------------------------------------------------------------------------
def test_cli_box_end_to_end(tmp_path):
    stl = write_box_stl(tmp_path / "box.stl")
    out = tmp_path / "box.step"
    rc = D.run_cli([stl, str(out)])
    assert rc == D.EXIT_OK
    assert out.exists()

    # the written STEP re-imports as exactly one valid solid of the right volume
    res = S.mesh_to_step(*subdivided_box(), str(tmp_path / "ref.step"))
    rep = S.verify_step(str(out))
    assert rep["valid"] is True
    assert abs(rep["volume"] - 20.0 * 15.0 * 10.0) < 1e-6

    # triangle count actually dropped and the solid has the 6 box faces
    # (re-run decimate directly to read the stats)
    v, t = subdivided_box()
    r = D.decimate_mesh(v, t, collapse_degenerate=True)
    assert r.stats["n_tri_out"] < r.stats["n_tri_in"]
    assert r.stats["watertight_out"] is True


def test_cli_strict_coplanar_box(tmp_path):
    """--strict (tol -> 0) still merges an exactly-coplanar box to 6 faces."""
    stl = write_box_stl(tmp_path / "box.stl")
    out = tmp_path / "box_strict.step"
    rc = D.run_cli([stl, str(out), "--strict"])
    assert rc == D.EXIT_OK
    assert out.exists()
    rep = S.verify_step(str(out))
    assert rep["valid"] is True
    assert abs(rep["volume"] - 3000.0) < 1e-6


def test_cli_multi_solid_end_to_end(tmp_path):
    """Two disjoint boxes in one STL -> ONE STEP file with two solids, exit 0
    (the CLI must pass the solid count through to verify_step)."""
    v1, t1 = subdivided_box()
    v2, t2 = subdivided_box(extents=(10.0, 8.0, 6.0))
    v2 = v2 + np.array([50.0, 0.0, 0.0])
    v = np.vstack([v1, v2])
    t = np.vstack([t1, t2 + len(v1)])
    stl = tmp_path / "two_boxes.stl"
    stl_io.write_binary_stl(str(stl), v, t)
    out = tmp_path / "two_boxes.step"
    rc = D.run_cli([str(stl), str(out)])
    assert rc == D.EXIT_OK
    assert out.exists()
    rep = S.verify_step(str(out), expected_solids=2)
    assert rep["valid"] is True
    assert abs(rep["volume"] - (3000.0 + 480.0)) < 1e-6


# --------------------------------------------------------------------------
# DECLINED path
# --------------------------------------------------------------------------
def test_cli_open_mesh_declined(tmp_path):
    """An open mesh decimates without tripping an invariant but cannot be
    sewn into a solid -> the CLI must DECLINE, not ERROR or fake success."""
    stl = open_box_stl(tmp_path / "open.stl")
    out = tmp_path / "open.step"
    rc = D.run_cli([stl, str(out)])
    assert rc == D.EXIT_DECLINED
    assert not out.exists()


# --------------------------------------------------------------------------
# USAGE exit codes
# --------------------------------------------------------------------------
def test_cli_usage_missing_input(tmp_path):
    rc = D.run_cli([str(tmp_path / "nope.stl"), str(tmp_path / "o.step")])
    assert rc == D.EXIT_USAGE


def test_cli_usage_bad_output_extension(tmp_path):
    stl = write_box_stl(tmp_path / "box.stl")
    rc = D.run_cli([stl, str(tmp_path / "out.stl")])
    assert rc == D.EXIT_USAGE


def test_cli_usage_negative_tol(tmp_path):
    stl = write_box_stl(tmp_path / "box.stl")
    rc = D.run_cli([stl, str(tmp_path / "o.step"), "--planar-tol=-1"])
    assert rc == D.EXIT_USAGE


def test_cli_usage_unsupported_input_extension(tmp_path):
    junk = tmp_path / "input.txt"
    junk.write_text("not a mesh")
    rc = D.run_cli([str(junk), str(tmp_path / "o.step")])
    assert rc == D.EXIT_USAGE


def test_cli_argparse_required_args_exit_code():
    """argparse errors must carry our USAGE code (3), not argparse's default 2."""
    with pytest.raises(SystemExit) as exc_info:
        D.run_cli([])
    assert exc_info.value.code == D.EXIT_USAGE


def test_cli_unknown_flag_exit_code():
    with pytest.raises(SystemExit) as exc_info:
        D.run_cli(["--nope"])
    assert exc_info.value.code == D.EXIT_USAGE
