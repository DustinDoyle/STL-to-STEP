#!/usr/bin/env python3
"""Throwaway characterization: run the pipeline over the new adversarial
fixtures and print a compact behavior matrix (scratch, /tmp/opencode)."""
import contextlib
import io
import json
import os
import re
import subprocess
import sys

# Pin BLAS threads before numpy import -- see the note in test_fixtures.py
# (OpenBLAS MAX_THREADS=64 oversubscribes this 32-core host and busy-spins
# between the pipeline's small BLAS calls: 5-48x slowdowns, deadlock risk).
for _v in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_v, "1")

sys.path.insert(0, "/home/dustin/cadrev")
os.chdir("/home/dustin/cadrev")

import hinge
import planes
import reconstruct

NEW = ("plate_holes", "filleted_box4", "filleted_box_all", "filleted_cyl",
       "chamfered_box", "rotated_cyl", "twobody_cyl")
LEVELS = (("coarse", 20), ("medium", 50), ("fine", 50))


def summarize_patches(patches):
    if not patches:
        return "0 patches"
    out = []
    for pt in patches:
        if pt["type"] == "cylinder":
            h = abs(pt["axial_span"][1] - pt["axial_span"][0])
            ax = pt["axis"]
            out.append(f"cyl R={pt['radius']:.4f} span={pt['angle_span_deg']:.1f} "
                       f"full={pt['full_circle']} h={h:.4f} "
                       f"ax=({ax[0]:+.3f},{ax[1]:+.3f},{ax[2]:+.3f}) "
                       f"nf={pt['n_faces']}")
        else:
            out.append(f"plane n={pt['normal']} off={pt['offset']:.3f} "
                       f"solid={pt['solid']} nf={pt['n_faces']}")
    return "; ".join(out)


def run_case(tag, path, min_fam, with_recon=True):
    jh = f"/tmp/opencode/ch_{tag}.hinge.json"
    jp = f"/tmp/opencode/ch_{tag}.planes.json"
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        hinge.main(path, json_out=jh, min_fam=min_fam)
    with open(jh) as fh:
        patches = json.load(fh)["patches"]
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        planes.main(path, json_out=jp)
    with open(jp) as fh:
        pln = json.load(fh)["patches"]
    line = f"{tag:34s} hinge=[{summarize_patches(patches)}]"
    # box rule via full reconstruct (it computes per-solid volumes itself)
    rbuf = io.StringIO()
    rpath = f"/tmp/opencode/ch_{tag}.recon.step"
    if os.path.exists(rpath):
        os.remove(rpath)
    if with_recon:
        with contextlib.redirect_stdout(rbuf):
            reconstruct.main([jh, jp], out_path=rpath)
        out = rbuf.getvalue()
        m = re.search(r"boxes in (\d+) solid", out)
        nbox = m.group(1) if m else "?"
        if "nothing to reconstruct" in out:
            line += f" boxes={nbox} recon=EMPTY"
        else:
            mv = re.search(r"volume: source=([\d.]+)\s+reconstructed=([\d.]+)\s+ratio=([\d.]+)", out)
            man = "WATERTIGHT/MANIFOLD" if "WATERTIGHT/MANIFOLD" in out else "NOT-MANIFOLD"
            line += f" boxes={nbox} recon_vol={mv.group(2) if mv else '?'} ratio={mv.group(3) if mv else '?'} {man}"
            if os.path.exists(rpath):
                import cadquery as cq
                bb = cq.importers.importStep(rpath).val().BoundingBox()
                line += f" bbox=({bb.xlen:.2f},{bb.ylen:.2f},{bb.zlen:.2f})"
    print(line)
    print()


def _spawn(tag, path, min_fam):
    """Run ONE case in a fresh interpreter.

    Each case runs in a fresh interpreter.  History: this matrix appeared to
    "degrade state-dependently" (case N 13-60x slower in-process, indefinite
    pegged-core hangs after the last artifact, blamed on BLAS threads / WSL2
    along the way).  Root cause was a real bug: reconstruct.deviation_report
    used source_cache.setdefault(src, source_faces(src)), and setdefault
    evaluates its default eagerly -- re-reading + re-orienting the whole
    source once per patch, O(patches*faces) OCP calls.  Fixed 2026-12-24;
    per-case isolation kept anyway as cheap robustness (bounds memory,
    contains any future state-dependent pathology).
    """
    rc = subprocess.run([sys.executable, os.path.abspath(__file__),
                         "--case", tag, path, str(min_fam)]).returncode
    if rc != 0:
        print(f"!!! {tag}: child exited rc={rc}", flush=True)


if len(sys.argv) > 1 and sys.argv[1] == "--case":
    run_case(sys.argv[2], sys.argv[3], int(sys.argv[4]))
    sys.exit(0)

want = set(sys.argv[1:])          # optional shape filter, e.g.
                                  # `characterize.py plate_holes filleted_cyl`
for name in NEW:
    if want and name not in want:
        continue
    _spawn(f"{name}.step", f"fixtures/{name}.step", 50)
    for level, mf in LEVELS:
        _spawn(f"{name}__{level}", f"fixtures/stl/{name}__{level}.stl", mf)
