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


def test_hinge_recovers_transverse_y_hole_on_funnel_cake_hard(tmp_path):
    hard = os.path.join(STL_DIR, "Funnel_Cake_Hard_Difficulty.stl")
    out_json = str(tmp_path / "hard_hinge_y.json")
    with contextlib.redirect_stdout(io.StringIO()):
        hinge.main(hard, json_out=out_json, min_fam=20)
    with open(out_json) as fh:
        patches = json.load(fh)["patches"]

    y_holes = [
        p for p in patches
        if abs(p["axis"][1]) > 0.99
        and abs(p["radius"] - 2.5) < 0.05
        and abs(p["point"][2] - 62.5) < 0.1
    ]
    assert len(y_holes) >= 1
    yh = max(y_holes, key=lambda p: len(p["face_ids"]))
    assert len(yh["face_ids"]) == 508
    assert yh["full_circle"] is True
    assert yh["angle_span_deg"] >= 350.0


def test_cone_fit_recovers_full_countersink_on_funnel_cake_hard():
    hard = os.path.join(STL_DIR, "Funnel_Cake_Hard_Difficulty.stl")
    cones = cone_fit.detect_cones(hard)
    csinks = [
        c for c in cones
        if abs(c["axis"][2]) > 0.99
        and abs(c["point"][0]) < 0.2
        and abs(c["point"][1] + 45.0) < 0.2
    ]
    assert len(csinks) == 1
    cs = csinks[0]
    assert cs["angle_span_deg"] >= 340.0
    assert abs(min(cs["radius_start"], cs["radius_end"]) - 2.5) < 0.05
    assert abs(max(cs["radius_start"], cs["radius_end"]) - 3.5) < 0.05


def test_funnel_cake_hard_e2e_exit_zero(tmp_path):
    import subprocess

    hard = os.path.join(STL_DIR, "Funnel_Cake_Hard_Difficulty.stl")
    out_step = str(tmp_path / "funnel_cake_hard.step")
    env = dict(os.environ, OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1", MKL_NUM_THREADS="1")
    proc = subprocess.run(
        [sys.executable, os.path.join(ROOT, "main.py"), hard, out_step],
        capture_output=True, text=True, env=env, timeout=180,
    )
    assert proc.returncode == 0, proc.stdout[-1000:] + proc.stderr[-500:]
    assert "Euler=-10 -> -10" in proc.stdout
    assert "genus=6 -> 6" in proc.stdout
    assert "fidelity: PASS" in proc.stdout


def _make_revolved_rim_cut_tool(rw, zp, f):
    import cadquery as cq
    import numpy as np

    eps = 0.3
    s2 = float(np.sqrt(2.0))
    p_h = cq.Vector(rw - f, 0.0, zp)
    p_v = cq.Vector(rw, 0.0, zp - f)
    p_m = cq.Vector(rw - f * (1.0 - 1.0 / s2), 0.0, zp - f * (1.0 - 1.0 / s2))
    q1 = cq.Vector(rw - f, 0.0, zp + eps)
    q2 = cq.Vector(rw + eps, 0.0, zp + eps)
    q3 = cq.Vector(rw + eps, 0.0, zp - f)
    wire = cq.Wire.assembleEdges([
        cq.Edge.makeThreePointArc(p_v, p_m, p_h),
        cq.Edge.makeLine(p_h, q1),
        cq.Edge.makeLine(q1, q2),
        cq.Edge.makeLine(q2, q3),
        cq.Edge.makeLine(q3, p_v),
    ])
    tool = cq.Solid.revolve(wire, [], 360.0, cq.Vector(0, 0, 0), cq.Vector(0, 0, 1))
    if tool.Volume() < 0:
        tool = cq.Solid(tool.wrapped.Reversed())
    return tool


def test_synthetic_variable_rim_revolved_solid(tmp_path):
    """Variable-radius rim fillets (R=1, R=2.5, sharp) separated by cutouts recover analytically."""
    import subprocess
    from collections import Counter
    import cadquery as cq
    import numpy as np
    from OCP.BRepAdaptor import BRepAdaptor_Surface

    R_base, H_base = 40.0, 15.0
    R, H = 30.0, 35.0
    solid = cq.Solid.makeCylinder(R_base, H_base, cq.Vector(0, 0, 0), cq.Vector(0, 0, 1)).fuse(
        cq.Solid.makeCylinder(R, H - H_base, cq.Vector(0, 0, H_base), cq.Vector(0, 0, 1))
    )
    # Cut R=1.0 on [285, 90] (span 165 deg) and R=2.5 on [90, 270] (span 180 deg);
    # leave [270, 285] sharp.
    for f, start_deg, span_deg in [(1.0, 285.0, 165.0), (2.5, 90.0, 180.0)]:
        wedge = cq.Solid.makeCylinder(
            R + 5.0, 10.0, cq.Vector(0, 0, H - 5.0), cq.Vector(0, 0, 1), span_deg
        ).rotate((0, 0, 0), (0, 0, 1), start_deg)
        solid = solid.cut(_make_revolved_rim_cut_tool(R, H, f).intersect(wedge))
    # Three vertical R=2.5 through-holes separating the sectors at 90, 270, 285 deg.
    for deg in (90.0, 270.0, 285.0):
        ang = np.radians(deg)
        hole = cq.Solid.makeCylinder(
            2.5, H + 4.0,
            cq.Vector(R * float(np.cos(ang)), R * float(np.sin(ang)), -2.0),
            cq.Vector(0, 0, 1),
        )
        solid = solid.cut(hole)

    in_stl = str(tmp_path / "var_rim.stl")
    out_step = str(tmp_path / "var_rim.step")
    cq.exporters.export(solid, in_stl, tolerance=0.01, angularTolerance=0.08)

    env = dict(os.environ, OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1", MKL_NUM_THREADS="1")
    proc = subprocess.run(
        [sys.executable, os.path.join(ROOT, "main.py"), in_stl, out_step],
        capture_output=True, text=True, env=env, timeout=120,
    )
    assert proc.returncode == 0, proc.stdout[-1000:] + proc.stderr[-500:]

    rec = cq.importers.importStep(out_step).val()
    assert len(rec.Solids()) == 1
    ftypes = Counter(f.geomType() for f in rec.Faces())
    assert ftypes.get("BSPLINE", 0) == 0

    torus_rmins = sorted(
        round(BRepAdaptor_Surface(f.wrapped).Torus().MinorRadius(), 2)
        for f in rec.Faces()
        if f.geomType() == "TORUS"
    )
    assert len(torus_rmins) == 2
    assert abs(torus_rmins[0] - 1.0) < 0.05
    assert abs(torus_rmins[1] - 2.5) < 0.05

    # Verify sharp edge exists at r=R, z=H inside [270, 285]
    sharp_found = False
    for e in rec.Edges():
        bb = e.BoundingBox()
        if abs(bb.zmin - H) < 0.05 and abs(bb.zmax - H) < 0.05:
            pts = [e.positionAt(t) for t in (0.0, 0.5, 1.0)]
            if all(abs(np.hypot(p.x, p.y) - R) < 0.05 for p in pts):
                mid_ang = float(np.degrees(np.arctan2(pts[1].y, pts[1].x)) % 360.0)
                if 272.0 <= mid_ang <= 283.0:
                    sharp_found = True
    assert sharp_found


def test_uniform_rim_revolved_solid_stays_unchanged(tmp_path):
    """Uniform circumferential rim fillet must not trigger variable-rim sector cutting."""
    import cadquery as cq
    import numpy as np
    import trimesh
    import revolved

    R, H, F = 30.0, 25.0, 1.5
    solid = cq.Solid.makeCylinder(R, H, cq.Vector(0, 0, 0), cq.Vector(0, 0, 1))
    solid = solid.cut(_make_revolved_rim_cut_tool(R, H, F))
    for deg in (90.0, 270.0):
        ang = np.radians(deg)
        hole = cq.Solid.makeCylinder(
            2.5, H + 4.0,
            cq.Vector(R * float(np.cos(ang)), R * float(np.sin(ang)), -2.0),
            cq.Vector(0, 0, 1),
        )
        solid = solid.cut(hole)

    in_stl = str(tmp_path / "uniform_rim.stl")
    cq.exporters.export(solid, in_stl, tolerance=0.01, angularTolerance=0.08)
    m = trimesh.load(in_stl, force="mesh")
    T = np.asarray(m.triangles, float)

    rim = {
        "kind": "arc", "arc_idx": 2, "prev_idx": 1, "nxt_idx": 3,
        "Rw": R, "Zp": H, "s_r": -1.0, "s_z": -1.0,
        "len_r": R, "len_z": H, "f0": F,
    }
    sectors = revolved._sample_rim_sectors(
        T, np.zeros(3), np.array([0.0, 0.0, 1.0]),
        np.array([1.0, 0.0, 0.0]), np.array([0.0, 1.0, 0.0]), rim,
    )
    assert sectors is None


def test_funnel_cake_hard_variable_rim_sectors(tmp_path):
    """Funnel_Cake_Hard recovers R=1, R=2, sharp sectors and 3 cutouts at z=50, r=37.5."""
    import subprocess
    from collections import Counter
    import cadquery as cq
    import numpy as np
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    import fidelity

    hard = os.path.join(STL_DIR, "Funnel_Cake_Hard_Difficulty.stl")
    out_step = str(tmp_path / "funnel_cake_hard_rim.step")
    env = dict(os.environ, OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1", MKL_NUM_THREADS="1")
    proc = subprocess.run(
        [sys.executable, os.path.join(ROOT, "main.py"), hard, out_step],
        capture_output=True, text=True, env=env, timeout=180,
    )
    assert proc.returncode == 0, proc.stdout[-1000:] + proc.stderr[-500:]

    rec = cq.importers.importStep(out_step).val()
    assert len(rec.Solids()) == 1
    ftypes = Counter(f.geomType() for f in rec.Faces())
    assert ftypes.get("BSPLINE", 0) == 0

    rim_tori = []
    for f in rec.Faces():
        if f.geomType() == "TORUS":
            tor = BRepAdaptor_Surface(f.wrapped).Torus()
            if abs(tor.Location().Z() - 48.5) < 2.0 and abs(tor.MajorRadius() - 36.0) < 2.0:
                rim_tori.append((round(tor.MajorRadius(), 3), round(tor.MinorRadius(), 3)))
    rim_tori.sort(key=lambda x: x[1])
    assert len(rim_tori) == 2
    assert abs(rim_tori[0][1] - 1.0) < 0.02
    assert abs(rim_tori[1][1] - 2.0) < 0.02

    # Sharp circular edge on the 273.8..278.7 deg sector
    sharp_edges = [
        e for e in rec.Edges()
        if abs(e.BoundingBox().zmin - 50.0) < 0.05
        and abs(e.BoundingBox().zmax - 50.0) < 0.05
        and all(abs(np.hypot(e.positionAt(t).x, e.positionAt(t).y) - 37.5) < 0.05 for t in (0.0, 0.5, 1.0))
    ]
    assert len(sharp_edges) == 1
    mid_p = sharp_edges[0].positionAt(0.5)
    mid_ang = float(np.degrees(np.arctan2(mid_p.y, mid_p.x)) % 360.0)
    assert 274.0 <= mid_ang <= 278.5

    # Rim-region deviation < 0.10 mm
    a = fidelity._group_cavities(fidelity._load_input(hard))[0]
    b = fidelity._solid_body(rec)
    for x, y in ((a, b), (b, a)):
        p = x["v"]
        r = np.hypot(p[:, 0], p[:, 1])
        mask = (r >= 34.5) & (r <= 38.0) & (p[:, 2] >= 47.5) & (p[:, 2] <= 50.5)
        d = fidelity._distances(p[mask], y)
        assert float(d.max()) < 0.10
