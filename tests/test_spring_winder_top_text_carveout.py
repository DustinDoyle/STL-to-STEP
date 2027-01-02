"""Twin of the Spring Winder Top pinned fidelity test with the engraved-text
region carved out (Dustin 2027-01-01: "add another twin test, but with a
carve out for the text if the test is both clean and implementation is
doable").  Test-side only: the production gate is UNCHANGED per Dustin's
2026-12-31 ruling (work/SPRING_WINDER_PARAMETRIC_20261231.md §Decision) —
Top stays exit 4 until the engraved text is modeled; no exit-5 allowance,
no production region exclusion.

Carve-out region (documented Stage D methodology, same file):
    |X| < 12.5,  Y in [7.5, 18.5],  Z < -49
The curved back wall (R=52) carries ~1.00 mm deep engraved text (R=51 vs
52), which alone exceeds the 0.7497 mm fidelity limit.

What this twin pins (measured on main @ 07a48e4, deterministic):
  1. Production gate unchanged: rc == EXIT_FIDELITY (reason=deviation).
  2. The twin's UNMASKED re-measurement reproduces the pipeline's own
     fidelity numbers (dev 1.5670 mm, limit 0.7497) — the proof that the
     measurement path (same input prep + fidelity's own primitives) is
     faithful, so the masked numbers below are trustworthy.
  3. The carve-out box captures the text at its documented ~1.00 mm depth
     (in-box in->out max 1.0001 mm over 618/4006 input samples).
  4. CARVE-OUT PIN: removing the text region does NOT move the headline
     max (both direction hotspots sit outside the box) and it still
     exceeds the limit — the remaining gap is the documented
     non-engraving hotspots (underside-to-back-wall transition near
     [-3.4, -1.1, -50.2]; flange region near [38.2, -7.3, -29.1];
     ~2.1% of in->out samples > limit).  So carving out the text alone
     does not restore the gate: this test is a regression pin that
     isolates the text's contribution, NOT a demonstration that the rest
     of the part passes.  Any change to the text geometry or to those
     hotspots must consciously re-pin the values below.

Measurement mirrors main.py's input prep (fidelity input = the
mesh_hygiene.strip_stray_components-cleaned STL, main.py _run) and uses
fidelity's own _sample/_distances (deterministic: linspace stride +
extremes, no RNG; VTK closest-point is deterministic).
"""
import os
import sys

import numpy as np
import pytest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

import cadquery as cq
import fidelity
import main as main_mod
import mesh_hygiene
import stl_io

FIXTURE_DIR = os.path.join(REPO, "fixtures", "stl")
FIXTURE = "Spring Winder Top.stl"

# Pins measured 2027-01-01 on main @ 07a48e4 (Grok fidelity-concave UV
# fix), deterministic across runs (2x CLI + this test's own run).
PIN_RETAINED_VOLUME = 84044.0680   # mm^3, 0.025% below the 0.5%-rel pin
PIN_OUTPUT_EULER = -66             # genus 34, matches hygiene-cleaned input
PIN_UNMASKED_IN_OUT = 1.5670       # mm, the pipeline gate's own headline
PIN_UNMASKED_OUT_IN = 1.1719       # mm
PIN_ENGRAVING_IN_OUT = 1.0001      # mm, text depth inside the carve-out box
PIN_MASKED_DEV = 1.5670            # mm, carve-out does not move the max


def _engraving_mask(pts):
    """True where a sample point lies in the documented engraved-text box
    (work/SPRING_WINDER_PARAMETRIC_20261231.md, Stage D breakdown)."""
    x, y, z = pts[:, 0], pts[:, 1], pts[:, 2]
    return (np.abs(x) < 12.5) & (y >= 7.5) & (y <= 18.5) & (z < -49.0)


def test_top_engraved_text_carveout_twin(tmp_path):
    stl = os.path.join(FIXTURE_DIR, FIXTURE)
    if not os.path.isfile(stl):
        pytest.skip(f"{FIXTURE} fixture not present")

    # --- run the production pipeline, unchanged ---
    out = str(tmp_path / "Spring Winder Top.step")
    rc = main_mod.run(stl, out)

    # 1. Production gate unchanged (Dustin 2026-12-31 ruling).
    assert rc == main_mod.EXIT_FIDELITY
    assert os.path.isfile(out)

    solids = cq.importers.importStep(out).solids().vals()
    assert len(solids) == 1
    b = fidelity._solid_body(solids[0])
    assert b["volume"] == pytest.approx(PIN_RETAINED_VOLUME, rel=0.005)
    assert b["euler"] == PIN_OUTPUT_EULER

    # --- twin re-measurement: mirror main.py's input prep exactly ---
    cand_v, cand_f = mesh_hygiene.load_stl(stl)
    clean_v, clean_f, strays = mesh_hygiene.strip_stray_components(
        cand_v, cand_f)
    work = stl
    if strays:
        # main.py writes the cleaned mesh and checks fidelity against it.
        work = str(tmp_path / "cleaned_input.stl")
        stl_io.write_binary_stl(work, clean_v, clean_f)
    inputs = fidelity._group_cavities(fidelity._load_input(work))
    assert len(inputs) == 1
    a = inputs[0]

    pts_in = fidelity._sample(a)
    pts_out = fidelity._sample(b)
    d_in = fidelity._distances(pts_in, b)
    d_out = fidelity._distances(pts_out, a)
    limit = max(fidelity.MIN_DEVIATION_ABS,
                fidelity.MAX_DEVIATION_REL * a["diag"])

    # 2. Unmasked re-measurement reproduces the pipeline's own gate numbers
    #    (cleanliness proof: the masked measurement below is on the same
    #    faithful path).
    assert d_in.max() == pytest.approx(PIN_UNMASKED_IN_OUT, rel=0.05)
    assert d_out.max() == pytest.approx(PIN_UNMASKED_OUT_IN, rel=0.05)

    # 3. The carve-out box captures the text at its documented depth.
    m_in = _engraving_mask(pts_in)
    m_out = _engraving_mask(pts_out)
    assert m_in.sum() > 0, "carve-out box captures no input samples"
    assert d_in[m_in].max() == pytest.approx(PIN_ENGRAVING_IN_OUT, abs=0.05)

    # 4. Carve-out pin: the text is NOT the only gap.  Removing the box
    #    leaves the headline max untouched (both hotspots are outside it)
    #    and still above the limit — documented non-engraving hotspots.
    d_in_m = fidelity._distances(pts_in[~m_in], b)
    d_out_m = fidelity._distances(pts_out[~m_out], a)
    dev_m = max(d_in_m.max(), d_out_m.max())
    assert dev_m == pytest.approx(PIN_MASKED_DEV, rel=0.05)
    assert dev_m > limit, (
        "carve-out deviation unexpectedly below the limit — if the "
        "non-engraving hotspots were fixed, re-pin and update the ledgers")
