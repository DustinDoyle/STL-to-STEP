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


def test_skip_fillets_api_levels():
    import assemble
    norm = assemble.normalize_skip_fillets
    assert norm(False) == "off" and norm(None) == "off"
    assert norm(True) == "low"
    assert norm("medium") == "med" and norm("MED") == "med"
    assert norm("high") == "high" and norm("HIGH") == "high"
    assert assemble._med_level("high") and assemble._med_level("med")
    assert not assemble._med_level("low") and not assemble._med_level("off")
    assert assemble._high_level("high")
    assert not assemble._high_level("med") and not assemble._high_level("low")
    assert not assemble._high_level("off")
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


def test_high_sharpens_revolved_parallel_shoulder_and_line_to_arc():
    import numpy as np
    import revolved

    # 90 deg concave shoulder fillet (R=2) between two parallel vertical lines
    # (r=12 and r=14), plus a 90 deg dome (R=12) that must stay intact.
    shoulder_profile = [
        ("line", np.array([0.0, -11.5]), np.array([12.0, -11.5])),
        ("line", np.array([12.0, -11.5]), np.array([12.0, -8.5])),
        ("arc", np.array([12.0, -8.5]),
         np.array([12.58578654, -7.08578638]), np.array([14.0, -6.5])),
        ("line", np.array([14.0, -6.5]), np.array([14.0, 6.5])),
        ("line", np.array([14.0, 6.5]), np.array([12.0, 6.5])),
        ("line", np.array([12.0, 6.5]), np.array([12.0, 8.5])),
        ("arc", np.array([12.0, 8.5]),
         np.array([8.48610217, 16.98446096]), np.array([0.0, 20.5])),
    ]
    _, n_med = revolved.sharpen_profile_fillets(shoulder_profile, aggressive=False)
    assert n_med == 0
    sharp, n_high = revolved.sharpen_profile_fillets(shoulder_profile, aggressive=True)
    assert n_high == 1
    assert sum(1 for s in sharp if s[0] == "arc") == 1  # dome kept
    # Sharp step corner at (12, -6.5) -> (14, -6.5)
    assert any(
        s[0] == "line"
        and np.linalg.norm(s[1] - np.array([12.0, -6.5])) < 1e-6
        and np.linalg.norm(s[2] - np.array([14.0, -6.5])) < 1e-6
        for s in sharp
    )

    # Line-to-arc fillet (R=2) blending a vertical cylinder (r=10) into a
    # larger curved arc (R=20, centered at (0, 0), intersecting r=10 at z=sqrt(300)).
    r_dom = 20.0
    r_fil = 2.0
    # Center of fillet circle tangent to line r=10 and circle (0,0,R=20):
    # r_c = 10 - 2 = 8, sqrt(r_c^2 + z_c^2) = 20 - 2 = 18 -> z_c = sqrt(18^2 - 8^2)
    z_c = float(np.sqrt(18.0**2 - 8.0**2))
    c_fil = np.array([8.0, z_c])
    p_start = np.array([10.0, z_c])
    u_tan = c_fil / np.linalg.norm(c_fil)
    p_end = u_tan * r_dom
    a1 = np.arctan2(p_start[1] - c_fil[1], p_start[0] - c_fil[0])
    a2 = np.arctan2(p_end[1] - c_fil[1], p_end[0] - c_fil[0])
    am = 0.5 * (a1 + a2)
    p_mid = c_fil + r_fil * np.array([np.cos(am), np.sin(am)])
    a_dome1 = np.arctan2(p_end[1], p_end[0])
    a_dome2 = 0.5 * np.pi
    p_dome_mid = r_dom * np.array([np.cos(0.5 * (a_dome1 + a_dome2)),
                                   np.sin(0.5 * (a_dome1 + a_dome2))])
    line_arc_profile = [
        ("line", np.array([0.0, 0.0]), np.array([10.0, 0.0])),
        ("line", np.array([10.0, 0.0]), p_start),
        ("arc", p_start, p_mid, p_end),
        ("arc", p_end, p_dome_mid, np.array([0.0, r_dom])),
    ]
    _, n_la_med = revolved.sharpen_profile_fillets(line_arc_profile, aggressive=False)
    assert n_la_med == 0
    sharp_la, n_la_high = revolved.sharpen_profile_fillets(line_arc_profile, aggressive=True)
    assert n_la_high == 1
    assert sum(1 for s in sharp_la if s[0] == "arc") == 1
    hit_expected = np.array([10.0, np.sqrt(300.0)])
    assert np.linalg.norm(sharp_la[1][2] - hit_expected) < 1e-4
    assert np.linalg.norm(sharp_la[2][1] - hit_expected) < 1e-4


def test_high_sharpens_contour_parallel_shoulder_round():
    import assemble
    import numpy as np

    R = 10.0
    # Stepped contour with a 90 deg concave shoulder round between two
    # parallel vertical edges at x=40 and x=50 (arc centered at (50, 10)).
    pts = [(0.0, 0.0), (40.0, 0.0), (40.0, 10.0)]
    for k in range(1, 8):
        t = np.radians(180.0 - 90.0 * k / 8.0)
        pts.append((50.0 + R * np.cos(t), 10.0 + R * np.sin(t)))
    pts += [(50.0, 20.0), (50.0, 70.0), (0.0, 70.0)]
    poly = np.asarray(pts, float)
    a = np.array([0.0, 0.0, 1.0])
    e1, e2 = assemble.perp_basis(a)
    v = np.array([0.0, 1.0])  # direction from (50, 10) to (50, 20)
    start = np.degrees(np.arctan2(v @ e2[:2], v @ e1[:2])) % 360.0
    patch = {"axis": a, "point": np.array([50.0, 10.0, 0.0]), "radius": R,
             "angle_start_deg": start, "angle_span_deg": 90.0}
    _, n_med = assemble._sharpen_contour_polygon(2, poly, [patch], 1e-3, aggressive=False)
    assert n_med == 0
    sharp, n_high = assemble._sharpen_contour_polygon(2, poly, [patch], 1e-3, aggressive=True)
    assert n_high == 1
    assert np.min(np.linalg.norm(sharp - np.array([40.0, 20.0]), axis=1)) < 1e-6


def test_high_removes_revolved_shoulder_fillet_med_keeps_it(tmp_path):
    src = os.path.join(
        ROOT, "fixtures/synthetic_revolved/torus_fillet_spherical_dome_rotated__medium.stl")
    med = tmp_path / "dome_med.step"
    proc_m = subprocess.run(
        [PY, os.path.join(ROOT, "main.py"), str(src), str(med), "--skip-fillets=med"],
        cwd=ROOT, capture_output=True, text=True)
    assert proc_m.returncode == 0, proc_m.stdout + proc_m.stderr
    st_m = _stats(med)
    assert st_m["types"].get("TORUS", 0) == 1

    high = tmp_path / "dome_high.step"
    proc_h = subprocess.run(
        [PY, os.path.join(ROOT, "main.py"), str(src), str(high), "--skip-fillets=high"],
        cwd=ROOT, capture_output=True, text=True)
    assert proc_h.returncode == 0, proc_h.stdout + proc_h.stderr
    assert "not yet implemented" not in proc_h.stdout
    assert "--skip-fillets applied" in proc_h.stdout
    st_h = _stats(high)
    assert st_h["solids"] == 1 and st_h["manifold"]
    assert st_h["types"].get("TORUS", 0) == 0
    assert st_h["types"].get("SPHERE", 0) == 1
    assert st_h["types"].get("PLANE", 0) == 3
    assert st_h["volume"] == pytest.approx(14790.6185, rel=1e-4)


def test_high_falls_back_to_med_when_rejected(tmp_path, monkeypatch, capsys):
    import assemble
    import main

    src = os.path.join(ROOT, "fixtures/stl/Angle_Bracket_Fillet_Very_Easy.stl")
    out = tmp_path / "bracket_fallback.step"
    orig_reason = assemble._med_rejection_reason

    def fake_reason(faithful, candidate):
        if assemble._high_level(assemble._skip_fillets_level.get()):
            return "forced high rejection"
        return orig_reason(faithful, candidate)

    monkeypatch.setattr(assemble, "_med_rejection_reason", fake_reason)
    code = main.run(src, str(out), skip_fillets="high")
    captured = capsys.readouterr().out
    assert code == 0
    assert "skip-fillets high: result rejected (forced high rejection); falling back to med" in captured
    st = _stats(out)
    assert st["solids"] == 1 and st["manifold"]
    assert st["faces"] == 8 and st["types"] == {"PLANE": 8}
    assert st["volume"] == pytest.approx(115313.7085, rel=1e-4)
