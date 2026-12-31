"""Diagnostics for unfilled flat-block / concave-fill regions."""
import os
import sys

import cadquery as cq
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import assemble
import fidelity
import hinge
import main
import planes
import reconstruct

ARC = os.path.join(ROOT, "fixtures", "stl",
                   "5-10_arc_with_flats_extruded_medium_detail.stl")
CUBE = os.path.join(ROOT, "fixtures", "stl", "cube_20__medium.stl")


def _gaps(capsys):
    return [line for line in capsys.readouterr().out.splitlines()
            if "WARNING: unfilled volume" in line]


@pytest.fixture
def additive_arc(tmp_path, monkeypatch, capsys):
    # Exercise the sector-only fallback and its unfilled-volume diagnostics.
    monkeypatch.setenv("CADREV_SECTOR_UNION", "0")
    h = str(tmp_path / "hinge.json")
    p = str(tmp_path / "planes.json")
    out = str(tmp_path / "additive.step")
    hinge.main(ARC, json_out=h, min_fam=20)
    planes.main(ARC, json_out=p)
    reconstruct.main([h, p], out)
    lines = _gaps(capsys)
    return cq.importers.importStep(out).solids().vals(), lines


def test_additive_arc_reports_missing_flat_block(additive_arc):
    additive_arc, lines = additive_arc
    assert len(lines) == 1
    assert "additive reconstruction" in lines[0]
    source = sum(b["volume"] for b in fidelity._load_input(ARC))
    output = sum(s.Volume() for s in additive_arc)
    missing = source - output
    assert len(additive_arc) == 2
    assert output == pytest.approx(1963.4136, abs=0.001)
    assert missing == pytest.approx(496.7278, abs=0.001)
    assert f"{missing:.4f} mm3" in lines[0]
    assert f"{100 * missing / source:.3f}% of input" in lines[0]
    assert "2 sector/arc prism(s)" in lines[0]
    assert "flat-block/concave-fill" in lines[0]

    final = fidelity.final_unfilled_volume_message(ARC, additive_arc)
    assert "final output" in final
    assert "input bodies=1 output solids=2" in final
    assert "residual topology gap: body-count mismatch" in final
    assert "2 sector/arc prism(s)" in final


def test_default_arc_fallback_has_no_final_gap(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CADREV_SECTOR_UNION", "0")
    out = str(tmp_path / "arc.step")
    assert main.run(ARC, out) == main.EXIT_OK
    lines = _gaps(capsys)
    assert len(lines) == 1
    assert "(additive reconstruction)" in lines[0]
    solids = cq.importers.importStep(out).solids().vals()
    assert len(solids) == 1
    assert solids[0].isValid()
    assert solids[0].Volume() == pytest.approx(2463.4954, abs=0.001)


def test_default_arc_sector_union_has_no_gap(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("CADREV_SECTOR_UNION", raising=False)

    def no_fallback(*args, **kwargs):
        return 0, True

    monkeypatch.setattr(assemble, "assemble_main", no_fallback)
    out = str(tmp_path / "arc.step")
    assert main.run(ARC, out) == main.EXIT_OK
    assert _gaps(capsys) == []
    solids = cq.importers.importStep(out).solids().vals()
    assert len(solids) == 1
    assert solids[0].isValid()
    assert solids[0].Volume() == pytest.approx(2463.4954, abs=0.001)
    assert fidelity.final_unfilled_volume_message(ARC, solids) is None


def test_final_underfilled_output_reports_gap(tmp_path, monkeypatch, capsys):
    out = str(tmp_path / "underfilled.step")

    def partial(paths, out_path=None, **kwargs):
        cq.exporters.export(cq.Solid.makeBox(20, 20, 15), out_path)
        return {"route": "assemble", "reason": "test partial output"}

    monkeypatch.setattr(reconstruct, "route_main", partial)
    # decimation_recovery=False: this test pins the gap diagnostics of the
    # RETAINED parametric output; the default run would exit 0 via the
    # decimation-recovery fallback on this sound cube mesh.
    assert main.run(CUBE, out, decimation_recovery=False) == main.EXIT_FIDELITY
    lines = _gaps(capsys)
    assert len(lines) == 1
    assert "(final output): 2000.0000 mm3 (25.000% of input)" in lines[0]
    assert "sector/arc" not in lines[0]
    assert os.path.isfile(out)


def test_final_arc_gap_when_fallback_unavailable(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CADREV_SECTOR_UNION", "0")

    def no_fallback(*args, **kwargs):
        return 0, True

    monkeypatch.setattr(assemble, "assemble_main", no_fallback)
    out = str(tmp_path / "arc.step")
    # decimation_recovery=False: pins the gap diagnostics of the RETAINED
    # parametric output (the default run would exit 0 via the
    # decimation-recovery fallback on this sound arc mesh).
    assert main.run(ARC, out, decimation_recovery=False) == main.EXIT_FIDELITY
    lines = _gaps(capsys)
    assert len(lines) == 2
    assert "(additive reconstruction)" in lines[0]
    assert "(final output): 496.7278 mm3 (20.191% of input)" in lines[1]
    assert "2 sector/arc prism(s)" in lines[1]
    assert len(cq.importers.importStep(out).solids().vals()) == 2


@pytest.mark.parametrize("output", [1000.0, 999.0, 980.0, 1020.0, 3210.0,
                                    float("nan")])
def test_quiet_for_matching_small_errors_and_overfill(output):
    assert fidelity.unfilled_volume_message(1000.0, output) is None


@pytest.mark.parametrize("source", [0.0, -1.0, float("nan"), float("inf")])
def test_quiet_for_invalid_input_volume(source):
    assert fidelity.unfilled_volume_message(source, 0.0) is None


def test_normal_cube_is_quiet(tmp_path, capsys):
    out = str(tmp_path / "cube.step")
    assert main.run(CUBE, out) == main.EXIT_OK
    assert _gaps(capsys) == []

    h = str(tmp_path / "h.json")
    p = str(tmp_path / "p.json")
    hinge.main(CUBE, json_out=h, min_fam=20)
    planes.main(CUBE, json_out=p)
    reconstruct.main([h, p], str(tmp_path / "additive_cube.step"))
    assert _gaps(capsys) == []


@pytest.mark.parametrize("height", [20.0, 30.0])
def test_matching_and_overfilled_solids_are_quiet(height):
    solid = cq.Solid.makeBox(20, 20, height)
    assert fidelity.final_unfilled_volume_message(CUBE, [solid]) is None


def test_overfilled_pipeline_failure_is_quiet(tmp_path, monkeypatch, capsys):
    def oversized(paths, out_path=None, **kwargs):
        cq.exporters.export(cq.Solid.makeBox(20, 20, 60), out_path)
        return {"route": "assemble", "reason": "test oversized output"}

    monkeypatch.setattr(reconstruct, "route_main", oversized)
    # decimation_recovery=False: pins the strict retained-output contract
    # (the default run would exit 0 via the decimation-recovery fallback).
    assert main.run(CUBE, str(tmp_path / "over.step"),
                    decimation_recovery=False) == main.EXIT_FIDELITY
    assert _gaps(capsys) == []


def test_successful_cavity_recovery_suppresses_final_gap(tmp_path, monkeypatch, capsys):
    def partial(paths, out_path=None, **kwargs):
        cq.exporters.export(cq.Solid.makeBox(20, 20, 15), out_path)
        return {"route": "assemble", "reason": "test partial output"}

    monkeypatch.setattr(reconstruct, "route_main", partial)
    monkeypatch.setattr(main, "_recover_cavities", lambda *args: True)
    assert main.run(CUBE, str(tmp_path / "recovered.step")) == main.EXIT_OK
    assert _gaps(capsys) == []


def test_diagnostic_error_preserves_exit_code(tmp_path, monkeypatch, capsys):
    def partial(paths, out_path=None, **kwargs):
        cq.exporters.export(cq.Solid.makeBox(20, 20, 15), out_path)
        return {"route": "assemble", "reason": "test partial output"}

    def broken(*args):
        raise RuntimeError("diagnostic unavailable")

    monkeypatch.setattr(reconstruct, "route_main", partial)
    monkeypatch.setattr(fidelity, "final_unfilled_volume_message", broken)
    # decimation_recovery=False: pins that the exit code survives a
    # broken diagnostic (the default run would exit 0 via the
    # decimation-recovery fallback on this sound cube mesh).
    assert main.run(CUBE, str(tmp_path / "under.step"),
                    decimation_recovery=False) == main.EXIT_FIDELITY
    assert _gaps(capsys) == []
