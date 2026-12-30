#!/usr/bin/env python
"""Hash every non-ledger pipeline input in an isolated worktree.

Complements the 63-fixture golden-ledger comparison with the remaining
on-disk inputs (fixtures/** + inbox/**), so the before/after diff covers
ALL 155 pipeline inputs, not just the ledger subset.  Uses the exact
same geometry-hash method as work/gen_golden.py (fingerprint ->
geometry_hash), runs main.py as a subprocess with single-threaded env,
and never touches the main tree's out/ or ledgers.

Usage (run from the main repo root):
    .venv/bin/python work/comparison_20261229/run_full_inputs.py \
        --worktree /tmp/opencode/cadrev_v4_after \
        --side after \
        [--workers 8]

Writes work/comparison_20261229/logs_v4/full_inputs_<side>.json with
{input: {exit, secs, geometry_hash, fingerprint, sha256}} for the 92
inputs not covered by work/golden_outputs.json.

Outputs are always named out_<input>.step (input extension stripped):
cq.exporters.export() chooses the format from the output extension, and
main.py re-imports its own output as STEP, so a .stl/.3mf output name
would corrupt the comparison (2026-12-29 harness bug, fixed; the
golden-ledger comparison never had it -- gen_golden always writes .step).
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(ROOT, "work"))

EXTS = (".stl", ".3mf", ".step", ".stp")
TIMEOUT = 900


def disk_inputs(base):
    found = []
    for sub in ("fixtures", "inbox"):
        top = os.path.join(base, sub)
        for root, _dirs, files in os.walk(top):
            for f in files:
                if f.lower().endswith(EXTS):
                    found.append(os.path.relpath(os.path.join(root, f), base))
    return sorted(found)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--worktree", required=True)
    ap.add_argument("--side", required=True, choices=("before", "after"))
    ap.add_argument("--workers", type=int, default=8)
    args = ap.parse_args()

    wt = os.path.abspath(args.worktree)
    ledger = set(json.load(
        open(os.path.join(ROOT, "work", "golden_outputs.json")))["fixtures"])
    targets = [p for p in disk_inputs(wt) if p not in ledger]
    print(f"[{args.side}] {len(targets)} non-ledger inputs in {wt}",
          flush=True)

    # gen_golden's fingerprint/geometry_hash (same invariant as the ledger)
    import gen_golden

    # the worktree's own modules must resolve for reconstruct.check_manifold
    sys.path.insert(0, wt)

    tmpdir = tempfile.mkdtemp(prefix=f"fullin_{args.side}_")
    logdir = os.path.join(HERE, "logs_v4", f"fullin_{args.side}_logs")
    os.makedirs(logdir, exist_ok=True)

    env = dict(os.environ, OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1",
               MKL_NUM_THREADS="1", NUMEXPR_NUM_THREADS="1")

    def run_one(rel):
        src = os.path.join(wt, rel)
        # Strip the input extension: cq.exporters.export() picks the format
        # from the OUTPUT extension, so a .stl/.3mf output name would make
        # the pipeline write STL/3MF bytes that main.py's STEP re-import
        # cannot parse (found 2026-12-29; outputs must always be .step).
        safe = (os.path.splitext(rel)[0]
                .replace("/", "__").replace(" ", "_"))
        out = os.path.join(tmpdir, f"out_{safe}.step")
        if os.path.exists(out):
            os.remove(out)
        t0 = time.time()
        try:
            proc = subprocess.run(
                [sys.executable, os.path.join(wt, "main.py"), src, out],
                cwd=wt, env=env, capture_output=True, text=True,
                timeout=TIMEOUT)
            rc = proc.returncode
            stdout = proc.stdout
        except subprocess.TimeoutExpired:
            rc, stdout = -1, "(timeout)"
        secs = round(time.time() - t0, 1)
        entry = {"exit": rc, "secs": secs, "geometry_hash": None,
                 "sha256": None, "fingerprint": None}
        if os.path.exists(out) and os.path.getsize(out) > 0:
            h, _n = gen_golden.normalized_sha256(out)
            entry["sha256"] = h
            try:
                entry["fingerprint"] = gen_golden.fingerprint(out)
                entry["geometry_hash"] = gen_golden.geometry_hash(
                    entry["fingerprint"])
            except Exception as exc:
                entry["fingerprint"] = {"error": str(exc)}
            os.remove(out)
        if rc != 0 or entry["geometry_hash"] is None:
            with open(os.path.join(logdir, safe + ".log"), "w") as fh:
                fh.write(stdout or "")
        return rel, entry

    results = {}
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        for rel, entry in ex.map(run_one, targets):
            results[rel] = entry
            print(f"[{args.side}] {rel}: exit={entry['exit']} "
                  f"hash={(entry['geometry_hash'] or '')[:12] or 'NONE'} "
                  f"({entry['secs']}s)", flush=True)

    out_path = os.path.join(HERE, "logs_v4", f"full_inputs_{args.side}.json")
    with open(out_path, "w") as fh:
        json.dump({"side": args.side, "worktree": wt,
                   "commit": subprocess.run(
                       ["git", "rev-parse", "--short", "HEAD"], cwd=wt,
                       capture_output=True, text=True).stdout.strip(),
                   "fixtures": results}, fh, indent=1, sort_keys=True)
    print(f"[{args.side}] wrote {out_path} ({len(results)} entries)")


if __name__ == "__main__":
    main()
