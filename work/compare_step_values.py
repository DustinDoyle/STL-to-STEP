"""Compare output STEP values between two tracker runs in work/runs.csv.
Dustin 2026-12-28: 'let me know if any output step files change their
values from before.' Baseline = the last run before this script is run
with a new one appended; defaults to comparing the two most recent
distinct run_ids in file order."""
import csv
import sys

PATH = "work/runs.csv"
# columns: run_id, input, exit, ... index5=out_volume, index6=rel, index7=dev
# (verified against previous session analysis)

rows = list(csv.reader(open(PATH)))[1:]
runs = list(dict.fromkeys(r[0] for r in rows))  # file order = chronological
if len(sys.argv) == 3:
    prev, cur = sys.argv[1], sys.argv[2]
else:
    prev, cur = runs[-2], runs[-1]

by = {}
for r in rows:
    by.setdefault(r[0], {})[r[1]] = r

p, c = by[prev], by[cur]
print(f"prev run: {prev} ({len(p)} parts)")
print(f"cur  run: {cur} ({len(c)} parts)")
print()

hdr = f"{'fixture':42s} {'exit':5s} {'out_volume_mm3 (prev -> cur)':38s} {'delta mm3':>12s} {'delta %':>9s}"
print(hdr)
print("-" * len(hdr))

vol_changes, exit_changes, added, removed = [], [], [], []
for name in sorted(set(p) | set(c)):
    if name not in c:
        removed.append(name)
        continue
    if name not in p:
        added.append(name)
        continue
    pr, cr = p[name], c[name]
    pe, ce = pr[2], cr[2]
    if pe != ce:
        exit_changes.append((name, pe, ce))
    try:
        pv, cv = float(pr[5]), float(cr[5])
    except (ValueError, IndexError):
        continue
    if pv != cv:
        pct = (cv - pv) / pv * 100 if pv else float("inf")
        vol_changes.append((name, pv, cv, cv - pv, pct))

if not vol_changes:
    print("  (no output volume changes at all)")
for name, pv, cv, d, pct in sorted(vol_changes, key=lambda t: -abs(t[3])):
    print(f"{name.split('/')[-1]:42s} {'':5s} {pv:>17.4f} -> {cv:>17.4f} {d:>+12.4f} {pct:>+8.4f}%")

print()
if exit_changes:
    print("exit-code changes:")
    for name, pe, ce in exit_changes:
        print(f"  {name.split('/')[-1]:42s} {pe} -> {ce}")
else:
    print("exit-code changes: (none)")
if added:
    print(f"new fixtures: {[n.split('/')[-1] for n in added]}")
if removed:
    print(f"removed fixtures: {[n.split('/')[-1] for n in removed]}")

# also report rel/dev drift on parts whose exit stayed the same but volume
# changed (Tent_Frame expected: dev should drop)
print()
print("rel/dev drift on changed parts:")
for name, *_ in vol_changes:
    pr, cr = p[name], c[name]
    print(f"  {name.split('/')[-1]}: rel {pr[6]} -> {cr[6]} | dev {pr[7]} -> {cr[7]}")
