#!/usr/bin/env python
"""Build the per-part before/after comparison for Dustin's latest change.

Inputs (produced by the capture chains in work/comparison_20261229/logs/):
  * /tmp/opencode/cadrev_before/work/golden_outputs.json  (live, tree 011ed61)
  * /tmp/opencode/cadrev_after/work/golden_outputs.json   (live, tree e1d2411)
  * /home/dustin/cadrev/work/golden_outputs.json          (Dustin's committed
    ledger at 2d7dd49 -- third column to confirm the live captures agree)

Outputs:
  * per_part_comparison.csv   one row per fixture (63), before vs after
  * per_part_comparison.md    human summary (changed parts first)

Usage:  .venv/bin/python build_comparison.py   (from this directory)
"""
import csv
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
BEFORE = "/tmp/opencode/cadrev_before/work/golden_outputs.json"
AFTER = "/tmp/opencode/cadrev_after/work/golden_outputs.json"
COMMITTED = "/home/dustin/cadrev/work/golden_outputs.json"
BEFORE_COMMITTED_REF = "011ed61"  # committed ledger the before tree started from


def load(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)["fixtures"]


def load_before_committed():
    out = subprocess.run(
        ["git", "show", f"{BEFORE_COMMITTED_REF}:work/golden_outputs.json"],
        cwd="/home/dustin/cadrev", capture_output=True, text=True,
        check=True).stdout
    return json.loads(out)["fixtures"]


def fmt_fp(fp, key):
    if not isinstance(fp, dict):
        return ""
    v = fp.get(key)
    if isinstance(v, float):
        return f"{v:.6f}"
    return "" if v is None else str(v)


def fp_types(fp):
    t = (fp or {}).get("types") or {}
    return ",".join(f"{k}:{v}" for k, v in sorted(t.items()))


def main():
    before, after, committed = load(BEFORE), load(AFTER), load(COMMITTED)
    before_committed = load_before_committed()
    paths = sorted(set(before) | set(after) | set(committed)
                   | set(before_committed))
    rows = []
    for p in paths:
        b, a, c = before.get(p), after.get(p), committed.get(p)
        bc = before_committed.get(p)
        bf, af = (b or {}).get("fingerprint") or {}, (a or {}).get("fingerprint") or {}
        rows.append({
            "fixture": p,
            "before_exit": (b or {}).get("exit"),
            "after_exit": (a or {}).get("exit"),
            "before_vol": fmt_fp(bf, "volume"),
            "after_vol": fmt_fp(af, "volume"),
            "before_area": fmt_fp(bf, "area"),
            "after_area": fmt_fp(af, "area"),
            "before_faces": fmt_fp(bf, "faces"),
            "after_faces": fmt_fp(af, "faces"),
            "before_types": fp_types(bf),
            "after_types": fp_types(af),
            "before_manifold": fmt_fp(bf, "manifold"),
            "after_manifold": fmt_fp(af, "manifold"),
            "before_hash": ((b or {}).get("geometry_hash") or "")[:16],
            "after_hash": ((a or {}).get("geometry_hash") or "")[:16],
            "before_secs": (b or {}).get("secs"),
            "after_secs": (a or {}).get("secs"),
            "identical": "YES" if (b or {}).get("geometry_hash") ==
                         (a or {}).get("geometry_hash") and
                         (b or {}).get("exit") == (a or {}).get("exit")
                         else "NO",
            "committed_match": "YES" if (a or {}).get("geometry_hash") ==
                               (c or {}).get("geometry_hash") and
                               (a or {}).get("exit") == (c or {}).get("exit")
                               else "NO",
            "before_committed_match": "YES" if (b or {}).get("geometry_hash") ==
                                      (bc or {}).get("geometry_hash") and
                                      (b or {}).get("exit") == (bc or {}).get("exit")
                                      else "NO",
        })
    csv_path = os.path.join(HERE, "per_part_comparison.csv")
    with open(csv_path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)

    changed = [r for r in rows if r["identical"] == "NO"]
    mismatched_committed = [r for r in rows if r["committed_match"] == "NO"]
    before_drift = [r for r in rows if r["before_committed_match"] == "NO"]
    lines = [
        "# Per-part before/after comparison -- Dustin's latest change",
        "",
        f"* **before:** tree `011ed61` (pipeline == `6e56659`, last verified "
        "green baseline), live run 2026-12-29",
        "* **after:** tree `e1d2411` (== Dustin's `2d7dd49`), live run 2026-12-29",
        "* **method:** `work/gen_golden.py --only <all 63 ledger fixtures>` in "
        "isolated git worktrees, identical inputs (untracked `inbox/` copied "
        "into both), identical tooling; geometry_hash = SHA256 of the "
        "volume/area/faces/types/solids/manifold fingerprint",
        f"* **fixtures compared:** {len(rows)}",
        f"* **identical (exit + geometry hash):** "
        f"{sum(1 for r in rows if r['identical'] == 'YES')}/{len(rows)}",
        f"* **changed:** {len(changed)}"
        + (": " + ", ".join(r["fixture"] for r in changed) if changed else ""),
        f"* **live 'after' vs Dustin's committed ledger mismatches:** "
        f"{len(mismatched_committed)}"
        + (": " + ", ".join(r["fixture"] for r in mismatched_committed)
           if mismatched_committed else " (captures reproduce his regen)"),
        f"* **live 'before' vs the `{BEFORE_COMMITTED_REF}` committed ledger "
        f"mismatches (input drift check):** {len(before_drift)}"
        + (": " + ", ".join(r["fixture"] for r in before_drift)
           if before_drift else " (no input drift since the old ledger)"),
        "",
        "## Changed parts",
        "",
    ]
    if not changed:
        lines.append("(none)")
    for r in changed:
        lines += [
            f"### {r['fixture']}",
            "",
            f"* exit {r['before_exit']} -> {r['after_exit']}",
            f"* volume {r['before_vol']} -> {r['after_vol']} mm3",
            f"* area {r['before_area']} -> {r['after_area']} mm2",
            f"* faces {r['before_faces']} -> {r['after_faces']}",
            f"* types: {r['before_types']} -> {r['after_types']}",
            f"* manifold: {r['before_manifold']} -> {r['after_manifold']}",
            f"* hash: {r['before_hash']} -> {r['after_hash']}",
            f"* secs: {r['before_secs']} -> {r['after_secs']}",
            "",
        ]
    md_path = os.path.join(HERE, "per_part_comparison.md")
    with open(md_path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))
    print(f"wrote {csv_path} ({len(rows)} rows) and {md_path}")
    print(f"identical: {sum(1 for r in rows if r['identical'] == 'YES')}/{len(rows)}"
          f" | changed: {len(changed)} | committed-mismatch: {len(mismatched_committed)}"
          f" | before-drift: {len(before_drift)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
