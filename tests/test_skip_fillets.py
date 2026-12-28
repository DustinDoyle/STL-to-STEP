import collections
import os
import subprocess
import sys

for _v in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_v, "1")

import cadquery as cq
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from reconstruct import check_manifold

PY = sys.executable


def _run(src, out, skip=False):
    cmd = [PY, os.path.join(ROOT, "main.py")]
    if skip:
        cmd.append("--skip-fillets")
    cmd += [src, str(out)]
    proc = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
    return proc


def _stats(path):
    solids = cq.importers.importStep(str(path)).solids().vals()
    counts = collections.Counter()
    for solid in solids:
        counts.update(face.geomType() for face in solid.Faces())
    return {
        "solids": len(solids),
        "faces": sum(counts.values()),
        "types": dict(counts),
        "volume": sum(s.Volume() for s in solids),
        "manifold": all(check_manifold(s) == 0 and s.isValid() for s in solids),
    }


def test_skip_fillets_flag_is_documented():
    proc = subprocess.run(
        [PY, os.path.join(ROOT, "main.py"), "--help"],
        cwd=ROOT, capture_output=True, text=True)
    assert proc.returncode == 0
    assert "--skip-fillets" in proc.stdout


def test_default_preserves_plate_fillets(tmp_path):
    src = os.path.join(ROOT, "fixtures/synthetic_plates/plate_varied_fillets__fine.stl")
    out = tmp_path / "plate_default.step"
    proc = _run(src, out, skip=False)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    stats = _stats(out)
    assert stats["manifold"]
    assert stats["types"].get("TORUS", 0) + stats["types"].get("CYLINDER", 0) >= 4
    assert stats["faces"] > 7


def test_skip_fillets_removes_plate_edge_fillets(tmp_path):
    src = os.path.join(ROOT, "fixtures/synthetic_plates/plate_varied_fillets__fine.stl")
    out = tmp_path / "plate_skip.step"
    proc = _run(src, out, skip=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "--skip-fillets applied" in proc.stdout
    stats = _stats(out)
    assert stats["solids"] == 1 and stats["manifold"]
    assert stats["types"].get("TORUS", 0) == 0
    # One cylindrical through-hole remains; perimeter fillet cylinders are gone.
    assert stats["types"].get("CYLINDER", 0) == 1
    assert stats["volume"] > 90338.0


def test_skip_fillets_removes_cylinder_rim(tmp_path):
    src = os.path.join(ROOT, "fixtures/stl/filleted_cyl__medium.stl")
    out = tmp_path / "cyl_skip.step"
    proc = _run(src, out, skip=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    stats = _stats(out)
    assert stats["solids"] == 1 and stats["manifold"]
    assert stats["types"].get("TORUS", 0) == 0
    assert stats["types"].get("CYLINDER", 0) == 1
    assert stats["volume"] == pytest.approx(9424.7779, rel=1e-4)


def test_skip_fillets_removes_funnel_cake_rim_fillets(tmp_path):
    src = os.path.join(ROOT, "fixtures/stl/Funnel_Cake_Medium_Difficulty.stl")
    out = tmp_path / "funnel_skip.step"
    proc = _run(src, out, skip=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "omitted 2 revolved profile fillet arc(s)" in proc.stdout
    stats = _stats(out)
    assert stats["solids"] == 1 and stats["manifold"]
    assert stats["types"].get("TORUS", 0) == 0
    # Six holes stay: cylindrical walls remain, chamfer cones remain.
    assert stats["types"].get("CYLINDER", 0) == 13
    assert stats["types"].get("CONE", 0) == 2
    assert stats["volume"] == pytest.approx(364011.3056, rel=1e-4)


def test_skip_fillets_sharpens_filleted_box(tmp_path):
    src = os.path.join(ROOT, "fixtures/stl/filleted_box_all__medium.stl")
    out = tmp_path / "box_skip.step"
    proc = _run(src, out, skip=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    stats = _stats(out)
    assert stats["solids"] == 1 and stats["manifold"]
    assert stats["faces"] == 6
    assert stats["types"] == {"PLANE": 6}
    assert stats["volume"] == pytest.approx(48000.0, rel=1e-6)
