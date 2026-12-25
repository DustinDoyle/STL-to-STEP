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
INBOX_STEPS = [p for p in (STOCK_V1, STOCK_V2) if os.path.exists(p)]


def test_inbox_stock_files_present():
    assert os.path.exists(STOCK_V1), f"Missing {STOCK_V1}"
    assert os.path.exists(STOCK_V2), f"Missing {STOCK_V2}"


def test_modules_import_cleanly():
    for mod in ("planes", "cylfit", "hinge", "hinge2", "faces", "solids"):
        if os.path.exists(os.path.join(ROOT, f"{mod}.py")):
            __import__(mod)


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
        # Sanity check that reconstructed stock dimensions stay within plausible millimeter scale
        assert 10.0 <= bb.xlen <= 100.0
        assert 100.0 <= bb.ylen <= 350.0
        assert 50.0 <= bb.zlen <= 200.0
