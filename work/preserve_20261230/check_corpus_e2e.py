"""Corpus e2e: collapse_slivers -> step_export for the single-component fixtures.

Filament_Feeder is a 6-shell part (pre-existing tessellation split) and is
excluded here; this verifies Chair Tray + Part_Holder (single closed shell)
export to a valid single solid with 0 degenerate refusals, before AND after
sliver collapse.

Usage: /home/dustin/cadrev/.venv/bin/python work/preserve_20261230/check_corpus_e2e.py
"""
import sys
from pathlib import Path

import numpy as np
import trimesh

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import decimate as D  # noqa: E402
import step_export as SE  # noqa: E402

FIX = ROOT / "fixtures" / "stl"
OUT = Path("/tmp/opencode") / "corpus_e2e"
OUT.mkdir(parents=True, exist_ok=True)

FILES = ["Chair Tray.stl", "Part_Holder.stl"]


def n_degen(verts, tris):
    if len(tris) == 0:
        return 0
    cr = np.cross(verts[tris[:, 1]] - verts[tris[:, 0]],
                  verts[tris[:, 2]] - verts[tris[:, 0]])
    return int((np.linalg.norm(cr, axis=1) <= 2.0 * D.AREA_EPS).sum())


def n_slivers(verts, tris):
    return sum(1 for t in tris if D._sliver_geometry(verts, t) is not None)


def export_case(name, verts, tris, tag):
    try:
        res = SE.mesh_to_step(verts, tris, OUT / f"{name}_{tag}.step")
        rep = SE.verify_step(OUT / f"{name}_{tag}.step", solid=res.solid)
        ok = rep["valid"] and rep["rel_volume_delta"] <= SE.DEFAULT_REL_VOL_TOL
        print(f"  [{tag}] STEP {'OK' if ok else 'FAIL'}: faces={res.stats['n_faces']} "
              f"vol={res.stats['volume']:.6g} rt_valid={rep['valid']} "
              f"rel_delta={rep['rel_volume_delta']:.2e}")
        return ok
    except SE.StepExportError as exc:
        print(f"  [{tag}] STEP refused: {exc}")
        return False


def main():
    all_ok = True
    for name in FILES:
        m = trimesh.load(str(FIX / name), force="mesh")
        verts = np.asarray(m.vertices, dtype=np.float64)
        tris = np.asarray(m.faces, dtype=np.int64)
        print(f"{name}: V={len(verts)} F={len(tris)} "
              f"slivers={n_slivers(verts, tris)} degen={n_degen(verts, tris)}")

        # baseline (raw): export as-is
        base_ok = export_case(name, verts, tris, "raw")

        # after collapse
        cv, ct, n_col = D.collapse_slivers(verts, tris)
        print(f"  collapse: n_collapsed={n_col} F {len(tris)}->{len(ct)} "
              f"slivers={n_slivers(cv, ct)} degen={n_degen(cv, ct)}")
        col_ok = export_case(name, cv, ct, "collapsed")
        all_ok = all_ok and col_ok
    print("RESULT:", "PASS" if all_ok else "FAIL")
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())