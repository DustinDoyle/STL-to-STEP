"""Probe: run main.py's pipeline on Spring Winder Top/Bottom, report behavior."""
import sys, time, os
sys.path.insert(0, "/home/dustin/cadrev")
import cadquery as cq
import main as M

FIX = "/home/dustin/cadrev/fixtures/stl"
OUT = "/tmp/opencode"

for name in ["Spring Winder Top.stl", "Spring Winder Bottom.stl"]:
    print(f"===== {name} =====", flush=True)
    stl = os.path.join(FIX, name)
    out = os.path.join(OUT, "sw_" + name.replace(" ", "_").replace(".stl", ".step"))
    t0 = time.time()
    try:
        rc = M.run(stl, out)
    except Exception as exc:
        print(f"EXCEPTION ({type(exc).__name__}): {exc}", flush=True)
        continue
    dt = time.time() - t0
    print(f"rc={rc} in {dt:.1f}s", flush=True)
    if rc == M.EXIT_OK and os.path.isfile(out):
        solids = cq.importers.importStep(out).solids().vals()
        print(f"  solids={len(solids)}", flush=True)
        for i, s in enumerate(solids):
            bb = s.BoundingBox()
            print(f"  solid {i}: valid={s.isValid()} "
                  f"vol={s.Volume():.3f} "
                  f"bbox=({bb.xlen:.3f},{bb.ylen:.3f},{bb.zlen:.3f})", flush=True)
    print(flush=True)
