"""Coplanar sector-union fill (flat-block / concave-fill option c)."""
import os
import sys

import cadquery as cq
import numpy as np
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import fidelity
import hinge
import main
import planes
import reconstruct
import sector_union

ARC = os.path.join(ROOT, "fixtures", "stl",
                   "5-10_arc_with_flats_extruded_medium_detail.stl")
TRUE_VOLUME = (np.pi * 100.0 / 4.0 + 25.0 + np.pi * 25.0 / 4.0) * 20.0


def _additive(stl, out):
    h = out + ".hinge.json"
    p = out + ".planes.json"
    hinge.main(stl, json_out=h, min_fam=20)
    planes.main(stl, json_out=p)
    reconstruct.main([h, p], out)
    return cq.importers.importStep(out).solids().vals()


def _arc_flat_arc(path, r_big, side, r_small, height, rotate_deg=0.0):
    """Extruded profile: quarter disc R=r_big, side x side square, quarter disc R=r_small.

    Same layout as the 5-10 fixture: big arc centred at the origin spanning
    x in [-r_big, 0], square x in [0, side], y in [0, side], small arc centred
    at (0, side) spanning out to x = r_small.
    """
    big = (cq.Workplane("XY").moveTo(0, 0).lineTo(-r_big, 0)
           .threePointArc((-r_big / np.sqrt(2), r_big / np.sqrt(2)), (0, r_big))
           .close().extrude(height))
    square = (cq.Workplane("XY").box(side, side, height, centered=False))
    small = (cq.Workplane("XY").moveTo(0, side).lineTo(r_small, side)
             .threePointArc((r_small / np.sqrt(2), side + r_small / np.sqrt(2)),
                            (0, side + r_small))
             .close().extrude(height))
    solid = big.union(square).union(small)
    if rotate_deg:
        solid = solid.rotate((0, 0, 0), (0, 0, 1), rotate_deg)
    cq.exporters.export(solid, path, tolerance=0.002, angularTolerance=0.05)
    truth = (np.pi * r_big ** 2 / 4.0 + side * side + np.pi * r_small ** 2 / 4.0) * height
    return truth


def test_medium_5_10_additive_fills_flat_block(tmp_path):
    solids = _additive(ARC, str(tmp_path / "add.step"))
    assert len(solids) == 1
    s = solids[0]
    assert s.isValid()
    assert reconstruct.check_manifold(s) == 0
    kinds = [f.geomType() for f in s.Faces()]
    assert "BSPLINE" not in kinds and "BEZIER" not in kinds
    assert kinds.count("CYLINDER") == 2
    assert s.Volume() == pytest.approx(TRUE_VOLUME, rel=1e-6)
    src = sum(b["volume"] for b in fidelity._load_input(ARC))
    assert abs(s.Volume() - src) / src < 0.005


def test_medium_5_10_cli_uses_additive_fill(tmp_path, capsys):
    out = str(tmp_path / "cli.step")
    assert main.run(ARC, out) == main.EXIT_OK
    text = capsys.readouterr().out
    assert "sector-union fill: accepted" in text
    assert "WARNING: unfilled volume" not in text
    assert "accepted filleted assembly fallback" not in text


def test_fallback_report_when_pass_disabled(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CADREV_SECTOR_UNION", "0")
    solids = _additive(ARC, str(tmp_path / "off.step"))
    lines = [l for l in capsys.readouterr().out.splitlines()
             if "WARNING: unfilled volume" in l]
    assert len(solids) == 2
    assert len(lines) == 1
    assert "flat-block/concave-fill" in lines[0]


def test_fallback_report_when_union_rejected(tmp_path, monkeypatch, capsys):
    # Force the acceptance gate to reject the union: the sector-only output
    # and its unfilled-volume warning must be preserved.
    monkeypatch.setattr(sector_union, "_metrics",
                        lambda path, solids: dict(vol_err=0.0, dev=0.0, n_in=1,
                                                  euler_in=2, euler_out=[2]))
    solids = _additive(ARC, str(tmp_path / "rej.step"))
    text = capsys.readouterr().out
    assert len(solids) == 2
    assert "sector-union fill: rejected" in text
    assert "WARNING: unfilled volume (additive reconstruction)" in text


@pytest.mark.parametrize("dims,rot", [
    ((16.0, 8.0, 6.0, 12.0), 0.0),
    ((7.0, 3.0, 4.0, 25.0), 30.0),
])
def test_synthetic_arc_flat_arc_is_filled(tmp_path, dims, rot):
    stl = str(tmp_path / "synthetic.stl")
    truth = _arc_flat_arc(stl, *dims, rotate_deg=rot)
    solids = _additive(stl, str(tmp_path / "synthetic.step"))
    assert len(solids) == 1
    s = solids[0]
    assert reconstruct.check_manifold(s) == 0
    assert all(f.geomType() in ("PLANE", "CYLINDER") for f in s.Faces())
    assert s.Volume() == pytest.approx(truth, rel=2e-3)
