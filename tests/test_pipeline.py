import glob
import os
import subprocess
import sys

# Pin BLAS threads before numpy import -- see the note in test_fixtures.py:
# this venv's OpenBLAS is MAX_THREADS=64, which oversubscribes a 32-core
# host and busy-spins between the pipeline's small BLAS calls (5-48x
# slowdowns, occasional deadlock).
for _v in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_v, "1")

import numpy as np
import pytest
import cadquery as cq

# Anchor everything to the project root so the suite works from any cwd.
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

PY = sys.executable

STOCK_V1 = os.path.join(ROOT, "inbox", "MP5_Stock_with_A3.step")
STOCK_V2 = os.path.join(ROOT, "inbox", "MP5_Stock_with_A3_v2.step")
# inbox/ is a gitignored drop zone (policy 2026-12-26, Dustin: same
# treatment as out/). The MP5 ground-truth stocks live outside git; on a
# fresh clone without them the inbox-dependent tests below skip rather
# than fail. File inventory + characterizations for re-acquisition are
# in work/STATE.md.
INBOX_STEPS = [p for p in (STOCK_V1, STOCK_V2) if os.path.exists(p)]


def test_inbox_stock_files_present():
    missing = [p for p in (STOCK_V1, STOCK_V2) if not os.path.exists(p)]
    if missing:
        pytest.skip("inbox/ ground-truth stocks not present (inbox/ is "
                    "gitignored by policy): "
                    + ", ".join(os.path.basename(p) for p in missing))


# Required pipeline modules. The old os.path.exists guard meant a deleted or
# renamed module passed silently -- that is exactly the rot the smoke tests
# below pin, so the guard is gone: a missing module is a test failure now.
REQUIRED_MODULES = ("planes", "cylfit", "hinge", "hinge2_reference", "faces",
                    "solids", "reconstruct", "stl_io")


def test_modules_import_cleanly():
    for mod in REQUIRED_MODULES:
        assert os.path.exists(os.path.join(ROOT, f"{mod}.py")), \
            f"required module {mod}.py is missing"
        __import__(mod)


def test_solids_static_contract():
    """Smoke test for the solids.py helper contract.

    `static` is the single source of truth for the OCP static-vs-instance
    method quirk (BRepBndLib.Add_s vs Add, BRepGProp.VolumeProperties_s vs
    plain). Consumers must bind the very same function objects solids.py
    exports; if a helper is renamed or removed, this fails loudly instead of
    rotting silently (the failure mode Dustin flagged 2026-12-25).
    """
    import solids
    for name in ("static", "get_bbox", "collect", "face_hist"):
        assert callable(getattr(solids, name, None)), f"solids.{name} missing"
    import reconstruct
    assert reconstruct.static is solids.static, \
        "reconstruct.py no longer binds solids.static"
    import make_fixtures
    assert make_fixtures.face_hist is solids.face_hist, \
        "make_fixtures.py no longer binds solids.face_hist"
    if not os.path.exists(STOCK_V2):
        pytest.skip("inbox/ ground truth not present (inbox/ is gitignored "
                    "by policy): skipping the end-to-end STEP exercise; the "
                    "import/binding contract above was still verified")
    # exercise the helpers end-to-end on a real STEP (contract is useful, not
    # just importable). face_hist/get_bbox take raw TopoDS_Shape (the
    # convention make_fixtures.py follows: face_hist(comp.wrapped)).
    shape = cq.importers.importStep(STOCK_V2).val().wrapped
    hist = solids.face_hist(shape)
    assert sum(hist.values()) > 0, f"face_hist returned empty on {STOCK_V2}"
    bb = solids.get_bbox(shape)
    assert bb[3] > bb[0] and bb[4] > bb[1] and bb[5] > bb[2], \
        f"get_bbox returned degenerate box {bb}"


def test_hinge_dir_hist_index_alignment():
    import hinge
    sample_dirs = np.array([
        [1.0, 0.0, 0.0],
        [0.0, 1.0, 0.0],
        [1.0, 0.0, 0.0],
        [0.0, 0.0, 1.0],
        [0.0, 1.0, 0.0],
    ])
    U, cnt, inv = hinge.dir_hist(sample_dirs, dec=6)
    assert len(U) == len(cnt) == 3
    # dir_hist returns directions/counts sorted by count descending: [2, 2, 1]
    assert list(cnt) == sorted(cnt, reverse=True), (
        f"Expected descending counts, got {list(cnt)}")
    # inv remaps each input row to its index in the count-sorted U
    assert np.allclose(U[inv], sample_dirs), "dir_hist inv index mismatch bug still present!"


@pytest.mark.parametrize("step_path", INBOX_STEPS)
@pytest.mark.parametrize("script", ["planes.py", "cylfit.py", "hinge.py", "solids.py"])
def test_cli_scripts_run_cleanly_on_mp5_stocks(script, step_path):
    script_path = os.path.join(ROOT, script)
    if not os.path.exists(script_path):
        pytest.skip(f"{script} not present")
    res = subprocess.run([PY, script_path, step_path], capture_output=True, text=True,
                         timeout=300, cwd=ROOT)
    assert res.returncode == 0, f"{script} failed on {step_path}:\n{res.stderr}"
    assert len(res.stdout.strip()) > 0, f"{script} produced empty output on {step_path}"


def test_hinge_recovers_cylinders_on_mp5_stock_v2():
    if not os.path.exists(STOCK_V2):
        pytest.skip("inbox/MP5_Stock_with_A3_v2.step not present "
                    "(inbox/ is gitignored by policy)")
    res = subprocess.run([PY, os.path.join(ROOT, "hinge.py"), STOCK_V2],
                         capture_output=True, text=True, timeout=300, cwd=ROOT)
    assert res.returncode == 0, res.stderr
    assert "comps>=40 faces: 0" not in res.stdout or "R=" in res.stdout, (
        "hinge.py still reports 0 qualifying cylindrical components and recovered no radii on MP5_Stock_with_A3_v2.step"
    )


def test_exported_steps_in_out_are_valid_brep():
    out_steps = sorted(glob.glob(os.path.join(ROOT, "out", "*.step"))
                       + glob.glob(os.path.join(ROOT, "out", "*.stp")))
    if not out_steps:
        pytest.skip("No STEP files exported to out/ yet")
    for path in out_steps:
        shape = cq.importers.importStep(path).val()
        assert shape.isValid(), f"Exported STEP {path} failed B-Rep validity check"
        assert shape.Volume() > 100.0, f"Exported STEP {path} volume implausibly small: {shape.Volume()}"
        bb = shape.BoundingBox()
        # Sanity check that reconstructed stock dimensions stay within plausible millimeter scale.
        # Bounds are part-agnostic on purpose: out/ accumulates parts of very different
        # scales (Funnel_Cake 100^3, 5-10_arc 15x10x20, plate_holes 60x40x10, ...), so
        # per-axis floors must not encode any one part's dimensions (the old ylen>=100 /
        # zlen>=50 floors were Funnel_Cake-specific and false-failed every smaller
        # legitimate part). 1..1000 mm per axis still fails loudly on order-of-magnitude
        # scale regressions. The 1e-6 mm float tolerance covers OCC's bbox landing
        # ~2e-8 mm below an exactly-round part's true dimension.
        assert 1.0 - 1e-6 <= bb.xlen <= 1000.0 + 1e-6
        assert 1.0 - 1e-6 <= bb.ylen <= 1000.0 + 1e-6
        assert 1.0 - 1e-6 <= bb.zlen <= 1000.0 + 1e-6
