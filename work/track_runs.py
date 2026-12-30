#!/usr/bin/env python3
"""Run-to-run fidelity tracker (Dustin directive 2026-12-28).

Runs main.py E2E over named fixture input sets, parses each run's exit
code / output volume / max surface deviation, and APPENDS one row per
input to work/runs.csv -- a committed, spreadsheet-readable history so
volume and deviation drift between test runs is visible at a glance.

Usage:
  .venv/bin/python work/track_runs.py --set funnel          # one set
  .venv/bin/python work/track_runs.py --set all             # every set
  .venv/bin/python work/track_runs.py --list                # show sets

Input sets (see SETS below): funnel, tetris, stl-all, step, all.
GT volume source: fixtures/manifest.json (shapes.measured_volume for
registry shapes, user_stl.*.files.*.volume_dustin for Dustin's GTs).
"""
import argparse
import csv
import json
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FIX = os.path.join(ROOT, "fixtures")
INBOX = os.path.join(ROOT, "inbox")
CSV_PATH = os.path.join(HERE, "runs.csv")
MAIN = os.path.join(ROOT, "main.py")

EXIT_VERDICT = {0: "OK", 1: "ERROR", 2: "DECLINED", 3: "USAGE",
                4: "FIDELITY-REJECT", 5: "APPROXIMATED"}

VOL_RE = re.compile(r"RESULT: (?:OK|FIDELITY_FAILED|APPROXIMATED) exit=(\d+) .*?"
                     r"volume=([\d.eE+-]+)")
DEV_RE = re.compile(r"deviation max=([\d.eE+-]+)")


def _manifest():
    with open(os.path.join(FIX, "manifest.json")) as fh:
        return json.load(fh)


def _gt_volume(man, path):
    """Ground-truth volume for an input path, or None."""
    base = os.path.basename(path)
    name = os.path.splitext(base)[0]
    shapes = man.get("shapes", {})
    # registry shapes: <name>__<level>.stl / .3mf
    m = re.match(r"(.+)__(?:coarse|medium|fine)$", name)
    if m and m.group(1) in shapes:
        return shapes[m.group(1)].get("measured_volume")
    if name in shapes:
        return shapes[name].get("measured_volume")
    # Dustin user STL families: match by file name inside user_stl
    for fam in man.get("user_stl", {}).values():
        for lvl, info in fam.get("files", {}).items():
            if info.get("file") == base:
                return info.get("volume_dustin")
    return None


def _sets():
    stl_dir = os.path.join(FIX, "stl")
    tetris = [os.path.join(stl_dir, "tetris_%s__%s.stl" % (t, lv))
              for t in ("L", "T") for lv in ("coarse", "medium", "fine")]
    tetris = [p for p in tetris if os.path.exists(p)]
    # fixtures/3mf/tetris_T__fine.3mf EXCLUDED per Dustin 2026-12-28:
    # "misnamed collection of files" -- not a single tetris_T body, so the
    # tetris_T GT (32000 mm^3) does not apply.  Dustin then deleted the
    # file from disk and removed its .gitignore rule; do not re-add to any
    # test plan.
    # Dustin user STL families: resolve each manifest file entry from
    # inbox/ first, then fixtures/stl/ (files landed in both places).
    funnel = []
    for fam in _manifest().get("user_stl", {}).values():
        for info in fam.get("files", {}).values():
            for d in (INBOX, stl_dir):
                p = os.path.join(d, info["file"])
                if os.path.exists(p):
                    funnel.append(p)
                    break
    stl_all = sorted(
        p for p in (os.path.join(stl_dir, f)
                    for f in os.listdir(stl_dir)
                    if re.search(r"__(?:coarse|medium|fine)\.stl$", f))
        if os.path.exists(p)) if os.path.isdir(stl_dir) else []
    step = [os.path.join(FIX, n + ".step") for n in
            ("football_b10_a30", "Stock_A3_Simple",
             "Stock_A3_Very_Simple", "Stock_with_A3_v2")]
    step = [p for p in step if os.path.exists(p)]
    return {
        "funnel": funnel,
        "tetris": tetris,
        "stl-all": stl_all,
        "step": step,
    }


def _run_one(path, timeout=900):
    env = dict(os.environ, OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1",
               MKL_NUM_THREADS="1")
    out = os.path.join("/tmp/opencode", "track_" +
                       os.path.basename(path) + ".step")
    os.makedirs("/tmp/opencode", exist_ok=True)
    t0 = time.time()
    try:
        proc = subprocess.run(
            [sys.executable, MAIN, path, out], cwd=ROOT, env=env,
            capture_output=True, text=True, timeout=timeout)
        rc, stdout = proc.returncode, proc.stdout
    except subprocess.TimeoutExpired:
        return {"path": path, "exit": -1, "verdict": "TIMEOUT",
                "volume": None, "max_dev": None, "secs": timeout}
    secs = time.time() - t0
    volume = max_dev = None
    mv = VOL_RE.search(stdout)
    if mv:
        volume = float(mv.group(2))
    devs = [float(m) for m in DEV_RE.findall(stdout)]
    if devs:
        max_dev = max(devs)
    return {"path": path, "exit": rc, "verdict": EXIT_VERDICT.get(rc, "?"),
            "volume": volume, "max_dev": max_dev, "secs": secs}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", default="all",
                    help="comma-separated: funnel,tetris,stl-all,step,all")
    ap.add_argument("--run-id", default=None)
    ap.add_argument("--list", action="store_true")
    args = ap.parse_args()

    sets = _sets()
    if args.list:
        for k, v in sets.items():
            print("%-8s %d inputs" % (k, len(v)))
        return

    want = [s.strip() for s in args.set.split(",")]
    inputs = []
    for s in want:
        if s == "all":
            for v in sets.values():
                inputs.extend(v)
        elif s in sets:
            inputs.extend(sets[s])
        else:
            print("unknown set %r (use --list)" % s)
            sys.exit(3)
    seen, uniq = set(), []
    for p in inputs:
        if p not in seen:
            seen.add(p)
            uniq.append(p)

    run_id = args.run_id or time.strftime("%Y%m%d") + "@" + \
        subprocess.run(["git", "rev-parse", "--short", "HEAD"],
                       cwd=ROOT, capture_output=True,
                       text=True).stdout.strip()
    man = _manifest()

    rows = []
    with ThreadPoolExecutor(max_workers=min(8, len(uniq) or 1)) as ex:
        for res in ex.map(lambda p: _run_one(p), uniq):
            gt = _gt_volume(man, res["path"])
            rel = None
            if gt and res["volume"] is not None:
                rel = (res["volume"] - gt) / gt * 100.0
            rows.append({
                "run_id": run_id,
                "input": os.path.relpath(res["path"], ROOT),
                "exit": res["exit"],
                "verdict": res["verdict"],
                "gt_volume_mm3": "" if gt is None else "%.4f" % gt,
                "out_volume_mm3": "" if res["volume"] is None
                else "%.4f" % res["volume"],
                "rel_err_pct": "" if rel is None else "%.4f" % rel,
                "max_dev_mm": "" if res["max_dev"] is None
                else "%.4f" % res["max_dev"],
                "secs": "%.1f" % res["secs"],
            })

    rows.sort(key=lambda r: r["input"])
    new_file = not os.path.exists(CSV_PATH)
    fields = ["run_id", "input", "exit", "verdict", "gt_volume_mm3",
              "out_volume_mm3", "rel_err_pct", "max_dev_mm", "secs"]
    with open(CSV_PATH, "a", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fields, lineterminator="\n")
        if new_file:
            w.writeheader()
        w.writerows(rows)

    # completeness check: re-read and confirm every row appended parsed OK
    with open(CSV_PATH) as fh:
        rd = list(csv.DictReader(fh))
    assert len(rd) >= len(rows), "runs.csv append failed completeness check"
    assert all(r["run_id"] for r in rd[-len(rows):]), "missing run_id"

    print("run_id=%s  %d rows appended -> %s" % (run_id, len(rows), CSV_PATH))
    hdr = "%-46s %5s %-15s %14s %14s %9s %9s"
    print(hdr % ("input", "exit", "verdict", "gt_vol", "out_vol",
                  "rel_err%", "max_dev"))
    for r in rows:
        print(hdr % (r["input"], r["exit"], r["verdict"],
                     r["gt_volume_mm3"], r["out_volume_mm3"],
                     r["rel_err_pct"], r["max_dev_mm"]))


if __name__ == "__main__":
    main()
