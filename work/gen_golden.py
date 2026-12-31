#!/usr/bin/env python
"""Generate work/golden_outputs.json -- the golden default-output pin.

Runs main.py (flag OFF = default behaviour) over every fixture in the
latest work/runs.csv run and records, per fixture:
  * exit code
  * timestamp-normalised SHA256 of the output STEP (the STEP FILE_NAME
    creation timestamp is the only run-to-run nondeterminism; it is
    replaced by <TS> before hashing, so the hash pins geometry bytes)
  * a geometry fingerprint (solids/faces/types/volume/area/manifold)
    for human-readable diagnostics when a pin ever breaks

The ledger is the reference; tests/test_golden_outputs.py (opt-in via
CADREV_GOLDEN=1) re-runs the pipeline and asserts the hashes still
match.  Regenerate deliberately when default output intentionally
changes:  .venv/bin/python work/gen_golden.py [--workers N]

Dustin 2026-12-28: "It would be nice to have for as long as we can,
before the two files diverge too far."  No cad-logic files are touched
by this tool.
"""
import argparse
import collections
import csv
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# The generator lives in work/; put the repo root on sys.path so the
# fingerprint step can import project modules (reconstruct, etc.).
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
MAIN = os.path.join(ROOT, "main.py")
RUNS = os.path.join(ROOT, "work", "runs.csv")
GOLDEN = os.path.join(ROOT, "work", "golden_outputs.json")
TMP = "/tmp/opencode"
# ISO timestamps embedded by the STEP writer (FILE_NAME line); the only
# observed run-to-run difference (verified 2026-12-28 on prism96).
TS_RE = re.compile(rb"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}")


def fixture_list():
    """The 62 tracker fixtures from the latest runs.csv run."""
    rows = list(csv.reader(open(RUNS)))[1:]
    runs = list(dict.fromkeys(r[0] for r in rows))
    latest = runs[-1]
    return latest, [r[1] for r in rows if r[0] == latest]


def normalized_sha256(path):
    data = open(path, "rb").read()
    return hashlib.sha256(TS_RE.sub(b"<TS>", data)).hexdigest(), len(data)


def fingerprint(path):
    import cadquery as cq
    from reconstruct import check_manifold
    solids = cq.importers.importStep(path).solids().vals()
    counts = collections.Counter()
    vol = area = 0.0
    manifold = True
    for s in solids:
        for f in s.Faces():
            counts[f.geomType()] += 1
        vol += s.Volume()
        area += s.Area()
        manifold = manifold and (check_manifold(s) == 0 and s.isValid())
    return {"solids": len(solids),
            "faces": sum(counts.values()),
            "types": dict(sorted(counts.items())),
            "volume": round(vol, 6),
            "area": round(area, 6),
            "manifold": bool(manifold)}


def geometry_hash(fingerprint):
    """Stable hash of the geometry fingerprint.

    Raw STEP bytes are NOT a reliable pin: OCCT serialisation emits
    epsilon-level noise (e.g. -1.2e-16 vs 0.0 coordinates) that varies
    run-to-run and under parallel load even though the solid is
    identical (verified 2026-12-28 on Angle_Bracket_Fillet_Medium/Hard).
    The geometry fingerprint (volume/area/faces/types/solids/manifold)
    is the deterministic invariant, so that is what the golden check
    compares.  This hash is a stable, human-diffable digest of it.
    """
    blob = json.dumps(fingerprint, sort_keys=True).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def run_one(path, safe_name):
    env = dict(os.environ, OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1",
               MKL_NUM_THREADS="1")
    out = os.path.join(TMP, "golden_" + safe_name + ".step")
    os.makedirs(TMP, exist_ok=True)
    if os.path.exists(out):
        os.remove(out)
    t0 = time.time()
    try:
        proc = subprocess.run([sys.executable, MAIN, path, out],
                              cwd=ROOT, env=env, capture_output=True,
                              text=True, timeout=900)
        rc = proc.returncode
    except subprocess.TimeoutExpired:
        rc = -1
    secs = round(time.time() - t0, 1)
    entry = {"exit": rc, "secs": secs, "sha256": None, "bytes": None,
             "geometry_hash": None, "fingerprint": None}
    if os.path.exists(out) and os.path.getsize(out) > 0:
        h, n = normalized_sha256(out)
        entry["sha256"] = h          # forensic only (serialisation noise)
        entry["bytes"] = n
        try:
            entry["fingerprint"] = fingerprint(out)
            entry["geometry_hash"] = geometry_hash(entry["fingerprint"])
        except Exception as exc:  # diagnostic only; sha256 still recorded
            entry["fingerprint"] = {"error": str(exc)}
        os.remove(out)  # keep /tmp clean; the ledger holds the pin
    return path, entry


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument(
        "--only",
        nargs="+",
        metavar="PATH",
        help="Update/add only these fixture path(s) in the existing ledger.",
    )
    args = ap.parse_args()
    run_id, all_fixtures = fixture_list()
    if args.only:
        existing = json.load(open(GOLDEN, encoding="utf-8"))
        results = dict(existing.get("fixtures", {}))
        fixtures = list(dict.fromkeys(args.only))
    else:
        existing = None
        results = {}
        # Additional regression fixture (see work/regression_bf4f4da_20261230/).
        fixtures = list(dict.fromkeys(
            all_fixtures + ["fixtures/3mf/4_Squares_Medium_Difficulty.3mf"]))
    git = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT,
                         capture_output=True, text=True).stdout.strip()
    print(f"golden generation: {len(fixtures)} fixtures, tree {git}, "
          f"workers {args.workers}", flush=True)
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futures = {ex.submit(run_one, p, p.replace(os.sep, "_")): p
                   for p in fixtures}
        for fut in futures:
            path, entry = fut.result()
            results[path] = entry
            name = os.path.basename(path)
            print(f"  exit {entry['exit']:>2}  {name:46s} "
                  f"{entry['secs']:>7.1f}s  "
                  f"{(entry['sha256'] or '-')[:12]}", flush=True)
    ledger = {
        "_comment": ("Golden default-output pin (main.py flag OFF). "
                     "geometry_hash = SHA256 of the geometry fingerprint "
                     "(volume/area/faces/types/solids/manifold) -- the "
                     "deterministic invariant the golden check compares. "
                     "sha256 = raw STEP bytes with ISO timestamps normalised; "
                     "RECORDED FOR FORENSICS ONLY -- OCCT serialisation emits "
                     "epsilon-level noise (e.g. -1.2e-16 vs 0.0 coordinates) "
                     "that varies run-to-run under parallel load even when the "
                     "solid is identical, so raw bytes are NOT the pass "
                     "criterion. Regenerate deliberately: work/gen_golden.py. "
                     "Verify: CADREV_GOLDEN=1 pytest tests/test_golden_outputs.py"),
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "tree": git,
        "source_run": existing.get("source_run", run_id) if existing else run_id,
        "n_fixtures": len(results),
        "fixtures": results,
    }
    with open(GOLDEN, "w", encoding="utf-8") as f:
        json.dump(ledger, f, indent=2, sort_keys=True)
    n_out = sum(1 for e in results.values() if e["sha256"])
    print(f"wrote {GOLDEN} ({len(results)} fixtures, {n_out} with output)")

if __name__ == "__main__":
    main()
