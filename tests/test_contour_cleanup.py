import os
import sys

import cadquery as cq
import numpy as np
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import assemble as A
from contour_cleanup import clean_loop, strip_needles, log_rejected_cut, _signed_area, _euler
from fidelity import _solid_body


@pytest.fixture(autouse=True)
def default_tolerance(monkeypatch):
    monkeypatch.delenv("CADREV_CONTOUR_CLEANUP_TOL", raising=False)


RECT = np.array([[0., 0.], [20., 0.], [20., 20.], [0., 20.]])


@pytest.mark.parametrize("reverse", [False, True])
def test_clean_loop_removes_needles_and_preserves_orientation(reverse):
    p = np.array([
        [0., 0.], [20., 0.],
        [20., 8.], [18., 8.03], [20., 8.07],
        [20., 20.],
        [10.03, 20.], [10., 17.], [9.97, 20.],
        [0., 20.],
    ])
    if reverse:
        p = p[::-1].copy()
    before = p.copy()
    out = clean_loop(p)
    expected = RECT[::-1] if reverse else RECT
    np.testing.assert_allclose(out, expected)
    np.testing.assert_array_equal(p, before)
    assert np.sign(_signed_area(out)) == np.sign(_signed_area(p))
    assert clean_loop(out) is out


def test_clean_loop_keeps_real_narrow_notch():
    # Four-corner rectangular notch, and a pointed notch wider than the limit.
    rectangular = np.array([
        [0., 0.], [20., 0.], [20., 20.],
        [10.6, 20.], [10.6, 15.], [10., 15.], [10., 20.],
        [0., 20.],
    ])
    pointed = np.array([
        [0., 0.], [20., 0.], [20., 20.],
        [10.6, 20.], [10.3, 15.], [10., 20.],
        [0., 20.],
    ])
    assert clean_loop(rectangular) is rectangular
    assert clean_loop(pointed, needle_width=0.25) is pointed


def test_clean_loop_clean_rectangle_is_identity():
    p = RECT.copy()
    assert clean_loop(p) is p
    cw = RECT[::-1].copy()
    assert clean_loop(cw) is cw
    as_list = RECT.tolist()
    assert clean_loop(as_list) is as_list


def test_clean_loop_merges_duplicates_and_collinear_points():
    p = np.array([
        [0., 0.], [0., 1e-7],
        [10., 0.], [20., 0.],
        [20., 20.], [20. + 1e-7, 20.],
        [0., 20.], [0., 0.],
    ])
    out = clean_loop(p)
    np.testing.assert_array_equal(out, RECT)


def test_clean_loop_is_conservative():
    p = np.array([[0., 0.], [20., 0.], [20., 20.],
                  [10.1, 20.], [10., 17.], [9.9, 20.], [0., 20.]])
    # A zero change budget rejects any cleanup that alters the area.
    assert clean_loop(p) is not p
    assert clean_loop(p, max_area_change=0.0) is p

    line = np.array([[0., 0.], [1., 0.], [2., 0.], [3., 0.]])
    assert clean_loop(line) is line
    short = np.array([[0., 0.], [1., 0.]])
    assert clean_loop(short) is short


def test_strip_needles_alias_and_environment(monkeypatch):
    p = np.array([[0., 0.], [20., 0.], [20., 20.],
                  [10.3, 20.], [10., 17.], [9.7, 20.], [0., 20.]])
    np.testing.assert_array_equal(
        A._drop_polygon_needles(p, width=0.7), strip_needles(p, width=0.7))
    assert len(strip_needles(p, width=0.7)) == len(p) - 1
    assert clean_loop(p) is p
    monkeypatch.setenv("CADREV_CONTOUR_CLEANUP_TOL", "0.7")
    np.testing.assert_array_equal(clean_loop(p), RECT)
    monkeypatch.setenv("CADREV_CONTOUR_CLEANUP_TOL", "0")
    assert clean_loop(p) is p
    monkeypatch.setenv("CADREV_CONTOUR_CLEANUP_TOL", "invalid")
    assert clean_loop(p) is p


def test_boolean_cut_with_cleaned_needle_preserves_euler(capsys):
    base = cq.Solid.makeBox(20, 20, 10)
    profile = np.array([
        [5., 5.], [15., 5.], [15., 15.],
        [10.03, 15.], [10., 3.], [9.96, 15.],
        [5., 15.],
    ])
    raw = base.cut(A.build_planar_hole_tool(2, 5, 11, profile, eps=0))
    cleaned_profile = clean_loop(profile)
    cut = base.cut(A.build_planar_hole_tool(2, 5, 11, cleaned_profile, eps=0))

    before = _solid_body(base)["euler"]
    after = _solid_body(cut)["euler"]
    assert len(cut.Solids()) == 1
    assert cut.isValid()
    assert after == before == 2
    assert cut.Volume() == pytest.approx(3500.)
    raw_euler = _euler(raw)
    assert raw_euler != before

    log_rejected_cut(axis=2, level=5, poly=profile, base=base, cand=raw)
    lines = capsys.readouterr().out.strip().splitlines()
    assert len(lines) == 1
    assert "cut rejected: topology changed" in lines[0]
    assert "axis Z, level 5.000" in lines[0]
    assert "CADREV_CONTOUR_CLEANUP_TOL" in lines[0]

def test_clean_loop_preserves_subdivided_edges_on_clean_contour():
    p = np.array([[0., 0.], [10., 0.], [20., 0.],
                  [20., 20.], [0., 20.]])
    assert clean_loop(p) is p
    np.testing.assert_array_equal(clean_loop(p, collinear_tol=1e-7), RECT)


def test_rejection_logs_are_deduplicated_per_reconstruction(capsys):
    from contour_cleanup import dedupe_rejection_logs

    @dedupe_rejection_logs
    def inner():
        log_rejected_cut(axis=1, level=116.576, poly=RECT,
                         euler_before=-22, euler_after=-23)
        # Same location with a different rejected topology is still the same cut.
        log_rejected_cut(axis=1, level=116.576, poly=RECT,
                         euler_before=-22, euler_after=-24)

    @dedupe_rejection_logs
    def outer():
        inner()
        inner()
        log_rejected_cut(axis=1, level=116.576, poly=RECT + 30,
                         euler_before=-22, euler_after=-23)

    outer()
    assert len(capsys.readouterr().out.strip().splitlines()) == 2
    # A new reconstruction call reports its own rejected cuts again.
    outer()
    assert len(capsys.readouterr().out.strip().splitlines()) == 2
