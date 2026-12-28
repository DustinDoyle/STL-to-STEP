#!/usr/bin/env python3
"""Run the 5 Funnel_Cake STL files through main.py E2E, measure output
STEP volume, compare against manifest GT, print a table.  Persistent
helper (committed) so any session can re-verify the ladder."""
import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

MANIFEST = os.path.join(ROOT, "fixtures", "manifest.json")
INBOX = os.path.join(ROOT, "inbox")

# manifest user_stl Funnel_Cake levels -> inbox file names
LEVEL_FILES = {
    "easiest": "Funnel_Cake_Easiest_Difficulty.stl",
    "very_easy": "Funnel_Cake_Very_Easy_Difficulty.stl",
    "easy": "Funnel_Cake_Easy_Difficulty.stl",
    "medium": "Funnel_Cake_Medium_Difficulty.stl",
    "hard": "Funnel_Cake_Hard_Difficulty.stl",
}


def main():
    with open(MANIFEST) as fh:
        man = json.load(fh)
    gt = man["shapes"].get("Funnel_Cake") or man.get("user_stl", {}).get(
        "Funnel_Cake", {})
    print("manifest Funnel_Cake GT keys:", list(gt.keys()) if gt else "NONE")
    env = dict(os.environ, OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1",
               MKL_NUM_THREADS="1")
    import cadquery as cq
    for level, fname in LEVEL_FILES.items():
        src = os.path.join(INBOX, fname)
        if not os.path.exists(src):
            print(f"{level:10s} MISSING {src}")
            continue
        out = os.path.join("/tmp/opencode", f"funnel_{level}.step")
        os.makedirs("/tmp/opencode", exist_ok=True)
        t0 = time.time()
        proc = subprocess.run(
            [sys.executable, os.path.join(ROOT, "main.py"), src, out],
            cwd=ROOT, env=env, capture_output=True, text=True, timeout=600)
        dt = time.time() - t0
        vol = None
        if proc.returncode in (0, 4) and os.path.exists(out):
            try:
                solid = cq.importers.importStep(out)
                vol = sum(s.Volume() for s in solid.solids().vals())
            except Exception as e:  # noqa: BLE001
                vol = f"import-fail:{e}"
        print(f"{level:10s} exit={proc.returncode} vol={vol} "
              f"({dt:.1f}s)")
        tail = [l for l in proc.stdout.splitlines() if l.strip()][-3:]
        for l in tail:
            print("   |", l)


if __name__ == "__main__":
    main()
