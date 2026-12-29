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

import chamfers
from reconstruct import check_manifold

PY = sys.executable
CHAMFERED_BOX = os.path.join(ROOT, "fixtures/stl/chamfered_box__medium.stl")


def _cli(src, out, *flags):
    return subprocess.run(
        [PY, os.path.join(ROOT, "main.py"), *flags, str(src), str(out)],
        cwd=ROOT, capture_output=True, text=True)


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


def _solid_stats(solid):
    counts = collections.Counter(f.geomType() for f in solid.Faces())
    return len(solid.Faces()), round(solid.Volume(), 3), dict(counts)


def test_skip_chamfers_flag_is_documented():
    proc = subprocess.run([PY, os.path.join(ROOT, "main.py"), "--help"],
                          cwd=ROOT, capture_output=True, text=True)
    assert proc.returncode == 0
    assert "--skip-chamfers" in proc.stdout


@pytest.mark.parametrize("args,level", [
    (["in.stl", "out.step"], "off"),
    (["--skip-chamfers", "in.stl", "out.step"], "low"),
    (["in.stl", "out.step", "--skip-chamfers"], "low"),
    (["--skip-chamfers", "med", "in.stl", "out.step"], "med"),
    (["--skip-chamfers", "medium", "in.stl", "out.step"], "med"),
    (["in.stl", "out.step", "--skip-chamfers", "high"], "high"),
    (["--skip-chamfers=high", "in.stl", "out.step"], "high"),
    (["--skip-c", "in.stl", "out.step"], "low"),
    (["--skip-fillets", "high", "in.stl", "out.step"], "off"),
    (["--skip-f", "in.stl", "out.step"], "off"),
])
def test_skip_chamfers_level_parsing(args, level):
    import main
    rest, got = main.extract_skip_chamfers(args)
    assert got == level
    assert "in.stl" in rest and "out.step" in rest


def test_skip_chamfers_does_not_consume_fillet_levels():
    import main
    rest, got = main.extract_skip_chamfers(["--skip-fillets", "high", "a", "b"])
    assert got == "off" and rest == ["--skip-fillets", "high", "a", "b"]
    assert main.parse_args(rest)[-1] == "high"


def test_skip_chamfers_unknown_level_is_usage_error():
    proc = subprocess.run(
        [PY, os.path.join(ROOT, "main.py"), "--skip-chamfers=xyz", "in.stl", "out.step"],
        cwd=ROOT, capture_output=True, text=True)
    assert proc.returncode == 3
    assert "invalid level" in proc.stderr


def test_normalize_skip_chamfers():
    norm = chamfers.normalize_skip_chamfers
    assert norm(False) == "off" and norm(None) == "off"
    assert norm(True) == "low"
    assert norm("medium") == "med" and norm("HIGH") == "high"
    with pytest.raises(ValueError):
        norm("xyz")


def test_default_keeps_box_chamfers(tmp_path):
    out = tmp_path / "default.step"
    proc = _cli(CHAMFERED_BOX, out)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    st = _stats(out)
    assert st["faces"] == 10
    assert st["volume"] == pytest.approx(47000.0, rel=1e-6)


def test_skip_fillets_alone_keeps_box_chamfers(tmp_path):
    out = tmp_path / "fillets.step"
    proc = _cli(CHAMFERED_BOX, out, "--skip-fillets=high")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    st = _stats(out)
    assert st["faces"] == 10
    assert st["volume"] == pytest.approx(47000.0, rel=1e-6)


@pytest.mark.parametrize("flags", [
    ("--skip-chamfers",),
    ("--skip-chamfers=low",),
    ("--skip-chamfers=med",),
    ("--skip-chamfers", "high"),
    ("--skip-fillets=high", "--skip-chamfers=low"),
])
def test_skip_chamfers_sharpens_chamfered_box(tmp_path, flags):
    out = tmp_path / "sharp.step"
    proc = _cli(CHAMFERED_BOX, out, *flags)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "--skip-chamfers applied" in proc.stdout
    st = _stats(out)
    assert st["solids"] == 1 and st["manifold"]
    assert st["faces"] == 6 and st["types"] == {"PLANE": 6}
    assert st["volume"] == pytest.approx(48000.0, rel=1e-6)


def test_skip_chamfers_api(tmp_path):
    import main
    out = tmp_path / "api.step"
    code = main.run(CHAMFERED_BOX, str(out), skip_chamfers="low")
    assert code == 0
    assert _stats(out)["faces"] == 6


def test_direct_shapes_low_rules():
    # Top-perimeter chamfers and all-edge chamfers (with corner facets).
    top = cq.Workplane("XY").box(60, 40, 20).faces(">Z").edges().chamfer(3).val()
    res, counts = chamfers.simplify_solid(top)
    assert counts["strips"] == 4
    assert _solid_stats(res)[:2] == (6, 48000.0)

    allev = cq.Workplane("XY").box(60, 40, 20).edges().chamfer(3).val()
    res, counts = chamfers.simplify_solid(allev)
    assert counts["strips"] == 12 and counts["corners"] == 8
    assert _solid_stats(res)[:2] == (6, 48000.0)

    # Hole is kept when the vertical edge chamfers are removed.
    holed = (cq.Workplane("XY").box(60, 40, 20).edges("|Z").chamfer(5)
             .faces(">Z").workplane().hole(8).val())
    res, counts = chamfers.simplify_solid(holed)
    assert counts["strips"] == 4
    faces, vol, types = _solid_stats(res)
    assert faces == 7 and types.get("CYLINDER") == 1
    assert vol == pytest.approx(48000.0 - 3.14159265 * 16 * 20, abs=1e-2)


def test_direct_shapes_kept():
    wedge = (cq.Workplane("XZ").polyline([(0, 0), (40, 0), (0, 20)])
             .close().extrude(30).val())
    hexp = cq.Workplane("XY").polygon(6, 30).extrude(10).val()
    csk = (cq.Workplane("XY").box(60, 40, 10).faces(">Z").workplane()
           .cskHole(6, 12, 90).val())
    cone = cq.Solid.makeCone(10, 0, 25)
    for solid in (wedge, hexp, csk, cone):
        res, counts = chamfers.simplify_solid(solid)
        assert not any(counts[k] for k in ("strips", "corners", "cones"))
        assert _solid_stats(res) == _solid_stats(solid)


def test_revolved_rim_chamfer_removed_but_not_countersink():
    rim = cq.Workplane("XY").circle(10).extrude(30).faces(">Z").edges().chamfer(2).val()
    res, counts = chamfers.simplify_solid(rim)
    assert counts["cones"] == 1
    faces, vol, types = _solid_stats(res)
    assert types.get("CONE", 0) == 0
    assert vol == pytest.approx(3.14159265 * 100 * 30, rel=1e-6)
