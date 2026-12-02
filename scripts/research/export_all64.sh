#!/bin/sh
# Model-only exports of W2's Stage 1 all64 graph (frontier/stage1/all64.*; bound 883, greedy 953):
# open (ALAP cap off, symmetry rows none) and restricted (production cap 15, declared rows).
# Needs a build slot. Usage: export_all64.sh SRC_CHECKOUT PYTHONPATH_DIR BENCH_DIR
set -e
SRC=$1; PP=$2; BENCH=$3
PY=${PY:-$HOME/src/ape-wt/w2-int2/.venv/bin/python}
HERE=$(cd "$(dirname "$0")" && pwd)
OPTS=$HOME/.cache/anthropic-perf-eval/frontier/stage1/all64.options.json
OUT=$BENCH/r16-all64; mkdir -p "$OUT"
cd "$SRC"
for v in open restricted; do
  SET=""; [ $v = open ] && SET='cpsat_greedy_alap_slack="none" cpsat_symmetry_rows="none"'
  echo "=== $v $(date +%T)"
  SCHEDULER_EXPORT_ON_ERROR_PATH=$OUT/$v.error.json CPSAT_EXPORT_MODEL=$OUT/$v.pb PYTHONPATH=$PP $PY \
    "$HERE/export_point_model.py" --options "$OPTS" --out "$OUT" --tag $v --set $SET > "$OUT/$v.log" 2>&1 || echo "FAILED $v"
  grep -E "greedy point|^exported|address sites|SSA Greedy hint|hint is" "$OUT/$v.log" || true
done
mv "$OUT/open.greedy.ssa.json" "$OUT/greedy.ssa.json"; rm -f "$OUT/restricted.greedy.ssa.json" "$OUT"/*.error.json
