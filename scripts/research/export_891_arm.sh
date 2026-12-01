#!/bin/sh
# Four model-only exports of the 891 arm (stagger 9 = 932 point, stagger 10 = 891 point),
# each with the production ALAP cap (15) and with the cap off. Declared symmetry rows (default)
# are kept; scripts/research/cpsat_proto_ops.drop_named_constraints removes them offline.
# Needs a build slot. Usage: export_891_arm.sh SRC_CHECKOUT PYTHONPATH_DIR OUT
set -e
SRC=$1; PP=$2; OUT=$3
PY=${PY:-$HOME/src/ape-wt/w2-int2/.venv/bin/python}
HERE=$(cd "$(dirname "$0")" && pwd)
OPTS=$HOME/.cache/anthropic-perf-eval/frontier/891/options.json
mkdir -p "$OUT"
cd "$SRC"
for point in s9 s10; do
  STAG=""; [ $point = s10 ] && STAG="greedy_stagger_cycles=10"
  for cap in cap15 open; do
    CAP=""; [ $cap = open ] && CAP='cpsat_greedy_alap_slack="none"'
    tag=${point}_${cap}
    echo "=== $tag $(date)"
    CPSAT_EXPORT_MODEL=$OUT/$tag.pb PYTHONPATH=$PP $PY "$HERE/export_point_model.py" \
      --options "$OPTS" --out "$OUT" --tag $tag --set $STAG $CAP > "$OUT/$tag.log" 2>&1 || echo "FAILED $tag"
    grep -E "greedy point|exported|address sites|build ended" "$OUT/$tag.log"
  done
done
