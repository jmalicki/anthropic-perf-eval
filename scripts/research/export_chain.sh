#!/bin/sh
# Model-only exports of W5/W3's CHAINC graph (frontier/chain/; graph-row bound 871, greedy 961):
# open (ALAP cap off, symmetry rows none) and restricted (production). No address forms.
# Needs a build slot. Usage: [OPTS=options.json] export_chain.sh SRC_CHECKOUT PYTHONPATH_DIR BENCH_DIR [ARM]
set -e
SRC=$1; PP=$2; BENCH=$3; ARM=${4:-CHAINC}
PY=${PY:-$SRC/.venv/bin/python}
HERE=$(cd "$(dirname "$0")" && pwd)
D=$HOME/.cache/anthropic-perf-eval/frontier/chain
OPTS=${OPTS:-$D/$ARM.options.json}
OUT=$BENCH/r16-$(echo $ARM | tr 'A-Z' 'a-z'); mkdir -p "$OUT"
cd "$SRC"
for v in open restricted; do
  SET=""; [ $v = open ] && SET='cpsat_greedy_alap_slack="none" cpsat_symmetry_rows="none"'
  echo "=== $ARM $v $(date +%T)"
  SCHEDULER_EXPORT_ON_ERROR_PATH=$OUT/$v.error.json CPSAT_EXPORT_MODEL=$OUT/$v.pb PYTHONPATH=$PP $PY \
    "$HERE/export_point_model.py" --options "$OPTS" --plan "$D/stage1-portable-address-902-plan.json" \
    --encoding "" --out "$OUT" --tag $v --set $SET > "$OUT/$v.log" 2>&1 || echo "FAILED $v"
  grep -E "greedy point|^exported|SSA Greedy hint|hint is|Error|error" "$OUT/$v.log" | head -8 || true
done
mv "$OUT/open.greedy.ssa.json" "$OUT/greedy.ssa.json"; rm -f "$OUT/restricted.greedy.ssa.json" "$OUT"/*.error.json
