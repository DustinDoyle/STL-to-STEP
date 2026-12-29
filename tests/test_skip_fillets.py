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


def _parse(args):
    import main
    return main.parse_args(args)[-1]


@pytest.mark.parametrize("args,level", [
    (["in.stl", "out.step"], "off"),
    (["--skip-fillets", "in.stl", "out.step"], "low"),
    (["in.stl", "out.step", "--skip-fillets"], "low"),
    (["--skip-fillets", "med", "in.stl", "out.step"], "med"),
    (["--skip-fillets", "medium", "in.stl", "out.step"], "med"),
    (["in.stl", "out.step", "--skip-fillets", "high"], "high"),
    (["--skip-fillets=med", "in.stl", "out.step"], "med"),
    (["in.stl", "--skip-fillets=off", "out.step"], "off"),
    (["in.stl", "out.step", "--skip-fillets=low"], "low"),
])
def test_skip_fillets_level_parsing(args, level):
    assert _parse(args) == level


def test_skip_fillets_unknown_level_is_usage_error():
    proc = subprocess.run(
        [PY, os.path.join(ROOT, "main.py"), "--skip-fillets=xyz", "in.stl", "out.step"],
        cwd=ROOT, capture_output=True, text=True)
    assert proc.returncode == 3
    assert "invalid level" in proc.stderr


def test_skip_fillets_api_levels_and_high_maps_to_med():
    import assemble
    norm = assemble.normalize_skip_fillets
    assert norm(False) == "off" and norm(None) == "off"
    assert norm(True) == "low"
    assert norm("medium") == "med" and norm("MED") == "med"
    assert norm("high") == "high"
    # High is a stub: it is treated as Med everywhere.
    assert assemble._med_level("high") and assemble._med_level("med")
    assert not assemble._med_level("low") and not assemble._med_level("off")
    with pytest.raises(ValueError):
        norm("xyz")


def test_med_sharpens_contour_corner_rounds_low_keeps_them():
    import assemble
    # Outer contour of a square with one rounded corner, arc tessellated.
    import numpy as np
    R = 10.0
    # Rounded corner centred at (40, 10): arc from (40, 0) to (50, 10).
    pts = [(0.0, 0.0), (40.0, 0.0)]
    for k in range(1, 8):
        t = np.radians(-90.0 + 90.0 * k / 8.0)
        pts.append((40.0 + R * np.cos(t), 10.0 + R * np.sin(t)))
    pts += [(50.0, 10.0), (50.0, 70.0), (0.0, 70.0)]
    poly = np.asarray(pts, float)
    # Patch angles follow perp_basis of the +z axis.
    a = np.array([0.0, 0.0, 1.0])
    e1, e2 = assemble.perp_basis(a)
    v = np.array([0.0, -1.0])  # direction from centre to arc start (40, 0)
    start = np.degrees(np.arctan2(v @ e2[:2], v @ e1[:2])) % 360.0
    patch = {"axis": a, "point": np.array([40.0, 10.0, 0.0]), "radius": R,
             "angle_start_deg": start, "angle_span_deg": 90.0}
    sharp, n = assemble._sharpen_contour_polygon(2, poly, [patch], 1e-3)
    assert n == 1
    assert len(sharp) == 4  # arc start (40, 0) lies on the bottom edge
    assert np.min(np.linalg.norm(sharp - np.array([50.0, 0.0]), axis=1)) < 1e-6
    # Contour sharpening is disabled outside the Med simplification rebuild.
    assert not assemble._med_contour_rebuild.get()


def test_med_removes_mesh_axis_revolved_profile_arc(tmp_path):
    src = os.path.join(ROOT, "fixtures/synthetic_revolved/cone_torus__medium.stl")
    low = tmp_path / "cone_torus_low.step"
    proc = _run(src, low, skip=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert _stats(low)["types"].get("TORUS", 0) == 1

    med = tmp_path / "cone_torus_med.step"
    proc = subprocess.run(
        [PY, os.path.join(ROOT, "main.py"), str(src), str(med), "--skip-fillets=med"],
        cwd=ROOT, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "mesh-axis revolved profile fillet arc" in proc.stdout
    stats = _stats(med)
    assert stats["solids"] == 1 and stats["manifold"]
    assert stats["types"].get("TORUS", 0) == 0
    assert stats["volume"] == pytest.approx(16593.3405, rel=1e-4)
