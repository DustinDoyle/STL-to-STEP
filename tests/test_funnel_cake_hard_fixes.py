"""Regression tests for Funnel_Cake_Hard fixes:
1. _dedup_cones() preserves distinct coaxial cones with different slopes/z-ranges.
2. hinge.py short-wide full-cylinder fallback recovers R=50 h=23mm base tier
   without admitting false spherical/toroidal latitude bands.
3. revolved.py failure-only fallback recovers Funnel_Cake_Hard's revolved base
   while Funnel_Cake_Medium remains on the unchanged standard path.
"""
import contextlib
import io
import json
import os
import sys
from collections import defaultdict

import numpy as np
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import assemble
import cone_fit
import hinge
import revolved
import stl_io

STL_DIR = os.path.join(ROOT, "fixtures", "stl")
REV_DIR = os.path.join(ROOT, "fixtures", "synthetic_revolved")


def test_dedup_cones_preserves_distinct_coaxial_cones():
    hard = os.path.join(STL_DIR, "Funnel_Cake_Hard_Difficulty.stl")
    cones = cone_fit.detect_cones(hard)
    assert len(cones) == 5

    # Distinct coaxial Z-axis cones at different z-ranges/slopes must all survive:
    # top 15-deg conical recess (R=0..5), z=50..52 chamfer (R=25..29), z=73..75 chamfer (R=23..25).
    z_origin_cones = [
        c for c in cones
        if abs(c["axis"][2]) > 0.99
        and np.hypot(c["point"][0], c["point"][1]) < 0.5
    ]
    assert len(z_origin_cones) == 3
    max_radii = sorted(max(c["radius_start"], c["radius_end"]) for c in z_origin_cones)
    assert abs(max_radii[0] - 5.0) < 0.05
    assert abs(max_radii[1] - 25.0) < 0.05
    assert abs(max_radii[2] - 29.0) < 0.05

    # Medium also retains both coaxial Z-axis chamfers (z=50..52 and z=73..75).
    med = os.path.join(STL_DIR, "Funnel_Cake_Medium_Difficulty.stl")
    med_cones = cone_fit.detect_cones(med)
    assert len(med_cones) == 2


def test_hinge_short_wide_full_cylinder_fallback(tmp_path):
    hard = os.path.join(STL_DIR, "Funnel_Cake_Hard_Difficulty.stl")
    out_json = str(tmp_path / "hard_hinge.json")
    with contextlib.redirect_stdout(io.StringIO()):
        hinge.main(hard, json_out=out_json, min_fam=20)
    with open(out_json) as fh:
        patches = json.load(fh)["patches"]

    r50 = [p for p in patches if abs(p["radius"] - 50.0) < 0.05]
    assert len(r50) >= 1
    p0 = r50[0]
    h = p0["axial_span"][1] - p0["axial_span"][0]
    assert abs(h - 23.0) < 0.1
    assert p0["angle_span_deg"] >= 330.0
    assert p0["rel_resid"] <= 1e-5

    # Spherical fixtures must still emit zero false cylinders.
    for rel_path in (
        os.path.join("stl", "football_b10_a30__medium.stl"),
        os.path.join("synthetic_revolved", "hollow_sphere__medium.stl"),
    ):
        path = os.path.join(ROOT, "fixtures", rel_path)
        if not os.path.exists(path):
            continue
        sp_json = str(tmp_path / (os.path.basename(path) + ".json"))
        with contextlib.redirect_stdout(io.StringIO()):
            hinge.main(path, json_out=sp_json, min_fam=20)
        with open(sp_json) as fh:
            sp_patches = json.load(fh)["patches"]
        assert sp_patches == [], f"false cylinder on {rel_path}: {sp_patches}"


def test_revolved_failure_only_fallback_recovers_funnel_cake_hard(tmp_path):
    hard = os.path.join(STL_DIR, "Funnel_Cake_Hard_Difficulty.stl")
    N, _C, vids, vxyz = hinge.load_faces(hard, 6)
    faces = stl_io.load_faces(hard)
    T = np.array([vxyz[v] for v in vids], dtype=float)
    comp_fids = np.arange(len(T), dtype=np.int64)

    out_json = str(tmp_path / "hard_hinge.json")
    with contextlib.redirect_stdout(io.StringIO()):
        hinge.main(hard, json_out=out_json, min_fam=20)
    with open(out_json) as fh:
        patches = json.load(fh)["patches"]

    classes = defaultdict(list)
    for pt in patches:
        if pt.get("type") == "plane" or "axis" not in pt:
            continue
        classes[assemble.classify_patch(pt, faces)].append(pt)
    cones = cone_fit.detect_mesh_cones(N, vids, vxyz)

    fams = assemble.coaxial_families(classes["boss"])
    assert len(fams) == 1
    extra_excl = list(cones) + list(classes.get("concave_fillet", []))
    solid = revolved.build_revolved_base(
        fams[0], classes.get("hole", []), T, comp_fids,
        extra_excluded=extra_excl)
    assert solid is not None
    assert solid.isValid()
    assert len(solid.Solids()) == 1
    # Revolved base (before non-coaxial hole/bore cuts) should be slightly
    # larger than the final Hard volume (360,120 mm3) and include the R=50 tier.
    assert 362000.0 < solid.Volume() < 375000.0
    bb = solid.BoundingBox()
    assert abs(bb.xmax - 50.0) < 0.1 and abs(bb.zmax - 100.0) < 0.1
