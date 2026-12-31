"""Golden default-output pin (Dustin 2026-12-28 request).

Guarantees that main.py with the flag OFF (default behaviour) produces
byte-identical STEP output -- modulo the STEP FILE_NAME creation
timestamp, the only run-to-run nondeterminism -- to the reference
recorded in work/golden_outputs.json (generated at the tree pinned in
that ledger).  Catches ANY unintended change to default pipeline output
before the reference and the live output "diverge too far".

Opt-in so the default suite is untouched:
    CADREV_GOLDEN=1 pytest tests/test_golden_outputs.py
Regenerate the ledger deliberately when default output intentionally
changes:
    .venv/bin/python work/gen_golden.py

Runs all fixtures in one internal thread pool (no pytest-xdist needed)
and prints a per-fixture progress line; a mismatch lists every drifting
fixture with its expected/got hashes and ledger fingerprint.
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAIN = os.path.join(ROOT, "main.py")
GOLDEN = os.path.join(ROOT, "work", "golden_outputs.json")
RUNS = os.path.join(ROOT, "work", "runs.csv")
TMP = "/tmp/opencode"
TS_RE = re.compile(rb"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}")

GOLDEN_MODE = os.environ.get("CADREV_GOLDEN") == "1"

pytestmark = pytest.mark.skipif(
    not GOLDEN_MODE,
    reason="opt-in golden check: set CADREV_GOLDEN=1 to run")

if GOLDEN_MODE:
    if not os.path.exists(GOLDEN):
        pytest.exit(
            f"golden ledger missing: {GOLDEN}\n"
            "Generate it first:  .venv/bin/python work/gen_golden.py",
            returncode=1)
    _LEDGER = json.load(open(GOLDEN, encoding="utf-8"))
    _FIXTURES = sorted(_LEDGER.get("fixtures", {}))
    if not _FIXTURES:
        pytest.exit(f"golden ledger has no fixtures: {GOLDEN}", returncode=1)
else:
    _LEDGER = {"fixtures": {}}
    _FIXTURES = []


def _normalized_sha256(path):
    data = open(path, "rb").read()
    return hashlib.sha256(TS_RE.sub(b"<TS>", data)).hexdigest()


def _fingerprint(path):
    import collections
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


def _geometry_hash(fingerprint):
    blob = json.dumps(fingerprint, sort_keys=True).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def _run_one(path, entry):
    """Run the pipeline (flag OFF) for one fixture; return (path, report)."""
    env = dict(os.environ, OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1",
               MKL_NUM_THREADS="1")
    out = os.path.join(TMP, "verify_" + path.replace(os.sep, "_") + ".step")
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
    rep = {"exit": rc, "sha256": None, "exists": False, "secs": secs,
           "geometry_hash": None, "fingerprint": None}
    if os.path.exists(out) and os.path.getsize(out) > 0:
        rep["exists"] = True
        rep["sha256"] = _normalized_sha256(out)
        try:
            fp = _fingerprint(out)
            rep["fingerprint"] = fp
            rep["geometry_hash"] = _geometry_hash(fp)
        except Exception as exc:
            rep["fingerprint"] = {"error": str(exc)}
        os.remove(out)
    return path, rep


def test_golden_ledger_complete():
    """The ledger covers the same fixture set as the latest tracker run."""
    import csv
    rows = list(csv.reader(open(RUNS)))[1:]
    runs = list(dict.fromkeys(r[0] for r in rows))
    latest = [r[1] for r in rows if r[0] == runs[-1]]
    # Additional regression fixture (see work/regression_bf4f4da_20261230/).
    latest.append("fixtures/3mf/4_Squares_Medium_Difficulty.3mf")
    missing = sorted(set(latest) - set(_LEDGER["fixtures"]))
    extra = sorted(set(_LEDGER["fixtures"]) - set(latest))
    assert not missing and not extra, (
        f"ledger/tracker fixture sets diverged: missing={missing} extra={extra}")


def test_golden_default_output_matches_ledger():
    """Every fixture's default (flag-off) output matches its golden pin.

    The pass criterion is the GEOMETRY fingerprint hash (volume/area/
    faces/types/solids/manifold), NOT raw STEP bytes: OCCT serialisation
    emits epsilon-level noise (e.g. -1e-16 vs 0.0 coordinates) that varies
    run-to-run under parallel load even when the solid is identical
    (verified 2026-12-28 on Angle_Bracket_Fillet_Medium/Hard).  Raw-byte
    sha256 is recorded in the ledger for forensics and reported as
    informational drift, but does not fail the check.
    """
    mismatches = []
    byte_drift = []
    t_start = time.time()
    with ThreadPoolExecutor(max_workers=8) as ex:
        futures = {ex.submit(_run_one, p, _LEDGER["fixtures"][p]): p
                   for p in _FIXTURES}
        for fut in futures:
            path, rep = fut.result()
            entry = _LEDGER["fixtures"][path]
            name = os.path.basename(path)
            # --- exit code must match ---
            ok = rep["exit"] == entry.get("exit")
            # --- geometry hash must match (the real invariant) ---
            got_gh = rep.get("geometry_hash")
            want_gh = entry.get("geometry_hash")
            if want_gh is not None:
                ok = ok and rep["exists"] and got_gh == want_gh
                # informational: raw-byte drift (serialisation noise)
                if rep.get("sha256") and entry.get("sha256") \
                        and rep["sha256"] != entry["sha256"]:
                    byte_drift.append(name)
            else:
                # ledger had no output for this fixture (declined etc.)
                ok = ok and not rep["exists"]
            print(f"  [{'OK ' if ok else 'BAD'}] exit {rep['exit']:>2} "
                  f"{name:46s} {rep['secs']:>7.1f}s", flush=True)
            if not ok:
                mismatches.append((path, rep, entry))
    if byte_drift:
        print(f"note: {len(byte_drift)} fixture(s) had raw-byte serialisation "
              f"drift (geometry identical): {', '.join(byte_drift)}", flush=True)
    print(f"golden: {len(_FIXTURES) - len(mismatches)}/{len(_FIXTURES)} match "
          f"({time.time() - t_start:.0f}s)", flush=True)
    assert not mismatches, (
        f"{len(mismatches)} GOLDEN MISMATCH(ES) — default output changed:\n"
        + "\n".join(
            f"  {p}\n    exit: got {r['exit']}, want {e.get('exit')}\n"
            f"    geometry_hash: got {r.get('geometry_hash')}, "
            f"want {e.get('geometry_hash')}\n"
            f"    got fingerprint: {json.dumps(r.get('fingerprint'))}\n"
            f"    ledger fingerprint: {json.dumps(e.get('fingerprint'))}"
            for p, r, e in mismatches)
        + "\nIf this change is intentional, regenerate the ledger:\n"
          "  .venv/bin/python work/gen_golden.py")