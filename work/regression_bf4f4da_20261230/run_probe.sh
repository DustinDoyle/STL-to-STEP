#!/usr/bin/env bash
# Reproduce the 4-way attribution probe for the bf4f4da regression.
# Usage: bash run_probe.sh [output-dir]
# Requires: /home/dustin/cadrev git repo (any commit >= 7bba6b7), .venv,
#           work/regression_bf4f4da_20261230/probe_edits.patch applied.
set -u
REPO=/home/dustin/cadrev
PY=$REPO/.venv/bin/python
FIX=$REPO/fixtures/3mf/4_Squares_Medium_Difficulty.3mf
OUT=${1:-/tmp/opencode}
WT=/tmp/opencode/probe-rim

git -C "$REPO" worktree add "$WT" HEAD 2>/dev/null || true
cd "$WT" || exit 1
git apply --check "$REPO/work/regression_bf4f4da_20261230/probe_edits.patch" 2>/dev/null \
  || git apply "$REPO/work/regression_bf4f4da_20261230/probe_edits.patch" \
  || { echo "patch apply failed"; exit 1; }

run() { # name, env-assignments...
  local name=$1; shift
  env "$@" CADREV_PROBE_RIM=1 "$PY" main.py "$FIX" "$OUT/probe_${name}.step" \
      > "$OUT/probe_${name}.log" 2>&1
  echo "${name} rc=$?"
}
run e0                                  # default (expect rc=4, red)
run e1 CADREV_PROBE_NO_DEFER=1          # deferral off, rim path on
run e2 CADREV_PROBE_NO_RIM=1            # rim path off, deferral on
run e3 CADREV_PROBE_NO_DEFER=1 CADREV_PROBE_NO_RIM=1   # both off (expect rc=0, green)
run e0c                                 # enhanced: material-fraction in tool bbox (§7.4)
run e0d CADREV_PROBE_FORCE_CUT=1        # enhanced: bypass guard, force the cut (§7.5, expect rc=0 green)

echo "--- component 2 lines ---"
grep -H "component 2:" "$OUT"/probe_e*.log
echo "--- deferred-fillet outcomes (e0c/e0d) ---"
grep -H "deferred fillet\|material in tool-bbox" "$OUT"/probe_e0c.log "$OUT"/probe_e0d.log