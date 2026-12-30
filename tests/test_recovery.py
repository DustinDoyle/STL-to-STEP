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

import main
import recovery
from reconstruct import check_manifold

PY = sys.executable
PASSING = os.path.join(ROOT, "fixtures/stl/5-10_arc_with_flats_extruded_low_detail.stl")
DECLINED = os.path.join(ROOT, "fixtures/stl/Stock.stl")
FIDELITY_FAILED = os.path.join(ROOT, "fixtures/stl/cone_R10_H25__coarse.stl")


class _Proc:
    def __init__(self, returncode, stdout):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = ""


def _cli(src, out, *flags, capsys):
    """Run the CLI in-process (same argument handling as main.py)."""
    code = main.main([str(src), str(out), *flags])
    return _Proc(code, capsys.readouterr().out)


_BASE_RUN = main.run
_CACHE = {}


def _cached_run(src, out, **kw):
    """main.run, reusing an earlier identical default run of the same input."""
    import shutil
    key = (str(src), tuple(sorted(kw.items())))
    if key in _CACHE:
        code, path = _CACHE[key]
        shutil.copyfile(path, out)
        return code
    code = _BASE_RUN(src, out, **kw)
    if os.path.isfile(out):
        keep = out + ".cached"
        shutil.copyfile(out, keep)
        _CACHE[key] = (code, keep)
    return code


def _geometry(path):
    # Ignore the header timestamp and OCCT's per-process product counter.
    with open(path) as fh:
        text = fh.read()
    head, _, body = text.partition("DATA;")
    import re
    return re.sub(r"Open CASCADE STEP translator [0-9. ]+", "", body)


def _solids(path):
    return cq.importers.importStep(str(path)).solids().vals()


def test_recovery_flag_is_documented():
    proc = subprocess.run([PY, os.path.join(ROOT, "main.py"), "--help"],
                          cwd=ROOT, capture_output=True, text=True)
    assert proc.returncode == 0
    assert "--recovery" in proc.stdout


@pytest.mark.parametrize("args,mode", [
    (["in.stl", "out.step"], "parametric"),
    (["--recovery=simple", "in.stl", "out.step"], "simple"),
    (["--recovery", "simple", "in.stl", "out.step"], "simple"),
    (["in.stl", "out.step", "--recovery", "MIX"], "mix"),
    (["in.stl", "--recovery=best", "out.step"], "best"),
    (["--recovery=parametric", "in.stl", "out.step"], "parametric"),
])
def test_extract_recovery(args, mode):
    rest, got = main.extract_recovery(args)
    assert got == mode
    assert rest == ["in.stl", "out.step"]
    # parse_args keeps its return signature
    assert len(main.parse_args(rest)) == 6


@pytest.mark.parametrize("args", [
    ["in.stl", "out.step", "--recovery=bogus"],
    ["in.stl", "out.step", "--recovery", "bogus"],
    ["in.stl", "out.step", "--recovery"],
    ["in.stl", "out.step", "--recovery", "--units", "mm"],
])
def test_unknown_recovery_exits_3(args):
    with pytest.raises(SystemExit) as exc:
        main.extract_recovery(args)
    assert exc.value.code == 3


def test_api_unknown_recovery_raises(tmp_path):
    with pytest.raises(ValueError):
        main.run(PASSING, str(tmp_path / "o.step"), recovery="bogus")


def test_parametric_default_matches_explicit(tmp_path):
    a, b = tmp_path / "a.step", tmp_path / "b.step"
    assert _cached_run(PASSING, str(a)) == 0
    assert _cached_run(PASSING, str(b), recovery="parametric") == 0
    assert _geometry(a) == _geometry(b)


@pytest.mark.parametrize("mode", ["simple", "mix", "best"])
def test_successful_run_unchanged_by_mode(tmp_path, mode):
    a, b = tmp_path / "a.step", tmp_path / "b.step"
    assert _cached_run(PASSING, str(a)) == 0
    assert _cached_run(PASSING, str(b), recovery=mode) == 0
    assert _geometry(a) == _geometry(b)


def test_simple_approximates_declined_mesh(tmp_path, capsys):
    out = tmp_path / "simple.step"
    proc = _cli(DECLINED, out, "--recovery", "simple", capsys=capsys)
    assert proc.returncode == 5, proc.stdout + proc.stderr
    assert "recovery: simple approximated body 0" in proc.stdout
    assert proc.stdout.count("main: NOTE: exit 5") == 1
    last = [l for l in proc.stdout.splitlines() if l.startswith("RESULT:")][-1]
    assert last.startswith("RESULT: APPROXIMATED exit=5 ")
    assert last.endswith("recovery=simple kind=prism")
    assert "fidelity: body 0" in proc.stdout
    solids = _solids(out)
    assert len(solids) == 1
    s = solids[0]
    assert s.isValid() and check_manifold(s) == 0
    assert len(s.Faces()) < 60  # coarse, editable prism
    assert all(f.geomType() == "PLANE" for f in s.Faces())


def _write_pocket_case(path):
    """Box with a through hole and a spherical blind pocket on top.

    The parametric run recovers the pocket as a narrow through hole, so it
    fails fidelity (exit 4) while the box and the real hole are correct.
    """
    box = cq.Workplane("XY").box(40, 30, 10, centered=(False, False, False))
    box = box.cut(cq.Workplane("XY").center(8, 8).circle(3).extrude(10))
    part = box.cut(cq.Workplane("XY").sphere(6).translate((28, 20, 10)))
    cq.exporters.export(part, str(path), tolerance=0.1, angularTolerance=0.3)


def test_simple_approximates_localized_failing_region(tmp_path, capsys):
    src = tmp_path / "pocket.stl"
    _write_pocket_case(src)
    failed = tmp_path / "failed.step"
    assert main.run(str(src), str(failed)) == 4
    before = _solids(failed)
    assert len(before) == 1
    out = tmp_path / "simple.step"
    proc = _cli(src, out, "--recovery=simple", capsys=capsys)
    assert proc.returncode == 5, proc.stdout + proc.stderr
    assert "recovery: simple localized the fidelity failure to one region" in proc.stdout
    assert "recovery: simple approximated the failing region" in proc.stdout
    last = [l for l in proc.stdout.splitlines() if l.startswith("RESULT:")][-1]
    assert last.startswith("RESULT: APPROXIMATED exit=5 ")
    assert last.endswith("recovery=simple kind=localized")
    assert "the fidelity gate was NOT passed" in proc.stdout
    after = _solids(out)
    assert len(after) == 1
    s = after[0]
    assert s.isValid() and check_manifold(s) == 0
    # The wrongly recovered through hole became a blind rectangular pocket,
    # and the real through hole at (8, 8) is kept.
    assert sum(f.geomType() == "CYLINDER" for f in before[0].Faces()) == 2
    assert sum(f.geomType() == "CYLINDER" for f in s.Faces()) == 1
    assert abs(s.Volume() - before[0].Volume()) > 1.0


def test_simple_keeps_exit_4_when_region_cannot_be_improved(tmp_path, capsys):
    failed = tmp_path / "failed.step"
    assert main.run(FIDELITY_FAILED, str(failed)) == 4
    out = tmp_path / "simple.step"
    proc = _cli(FIDELITY_FAILED, out, "--recovery=simple", capsys=capsys)
    assert proc.returncode == 4, proc.stdout + proc.stderr
    assert "recovery: simple could not approximate the failing region" in proc.stdout
    assert "keeping the retained output and exit 4" in proc.stdout
    assert _geometry(failed) == _geometry(out)


@pytest.mark.parametrize("mode", ["mix", "best"])
def test_mix_best_stub_behaves_like_parametric(tmp_path, mode, capsys):
    out = tmp_path / "stub.step"
    proc = _cli(FIDELITY_FAILED, out, f"--recovery={mode}", capsys=capsys)
    assert proc.returncode == 4, proc.stdout + proc.stderr
    assert f"recovery: {mode} is not yet implemented; using parametric" in proc.stdout


def test_simple_with_skip_flags(tmp_path, capsys):
    src = tmp_path / "pocket.stl"
    _write_pocket_case(src)
    out = tmp_path / "skip.step"
    proc = _cli(src, out, "--recovery=simple", "--skip-fillets=low",
                "--skip-chamfers=low", capsys=capsys)
    assert proc.returncode == 5, proc.stdout + proc.stderr
    assert "main: --skip-fillets level=low" in proc.stdout
    assert "main: --skip-chamfers level=low" in proc.stdout
    solids = _solids(out)
    assert len(solids) == 1 and solids[0].isValid()


def test_prism_candidates_single_solid():
    import fidelity
    body = fidelity._load_input(DECLINED)[0]
    cands = list(recovery.prism_candidates(body))
    assert cands
    assert any(len(shape.Solids()) == 1 for _, shape in cands)


def test_approximation_exit_5_preserved_by_skip_passes(tmp_path, monkeypatch, capsys):
    out = tmp_path / "approx.step"
    chamfered = cq.Solid.makeBox(20, 20, 20)
    chamfered = cq.Workplane(obj=chamfered).edges("|Z").chamfer(2).val()
    plain = cq.Solid.makeBox(20, 20, 20)

    def declined(in_path, out_path, *args, **kwargs):
        return 2

    monkeypatch.setattr(main, "_run_with_fallbacks", declined)
    monkeypatch.setattr(recovery, "approximate_mesh",
                        lambda in_path: ([chamfered], ["recovery: simple test"]))

    box_stl = tmp_path / "box.stl"
    cq.exporters.export(chamfered, str(box_stl))
    calls = []

    def fillets(in_path, out_path, min_fam, code, **kwargs):
        calls.append(("fillets", code))
        return code

    import chamfers
    monkeypatch.setattr(main, "_apply_skip_fillets", fillets)

    def remove(solid):
        calls.append(("chamfers", None))
        return plain, {"strips": 4, "corners": 0, "cones": 0}

    monkeypatch.setattr(chamfers, "simplify_solid", remove)
    code = main.run(str(box_stl), str(out), fidelity_check=False,
                    recovery="simple", skip_fillets="low", skip_chamfers="low")
    log = capsys.readouterr().out
    assert code == 5, log
    assert calls == [("fillets", 5), ("chamfers", None)]
    assert "RESULT: APPROXIMATED exit=5" in log
    assert log.strip().splitlines()[-1].endswith("(--skip-chamfers)")
    assert log.strip().splitlines()[-1].startswith("RESULT: APPROXIMATED exit=5 ")
    assert "the fidelity gate result is unavailable" in log
    assert len(_solids(out)[0].Faces()) == 6

    # Actual chamfer detection and removal, with the same exit code.
    monkeypatch.undo()
    cq.exporters.export(chamfered, str(out))
    capsys.readouterr()
    assert main._apply_skip_chamfers(str(box_stl), str(out), 5,
                                     fidelity_check=False) == 5
    log = capsys.readouterr().out
    assert "main: --skip-chamfers applied" in log, log
    assert "RESULT: APPROXIMATED exit=5" in log
