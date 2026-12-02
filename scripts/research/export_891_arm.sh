#!/bin/sh
# Model-only exports of the 891 arm, VC9 recipe (W2, study/integration2 325799d6): the plan point
# (stagger 9, 891 cycles) and the collapsed stagger-8 point (929 in the model), each with the production ALAP
# cap (15) and with the cap off. Declared symmetry rows (default) are kept;
# scripts/research/cpsat_proto_ops.drop_named_constraints removes them offline.
# Needs a build slot. Usage: export_891_arm.sh SRC_CHECKOUT PYTHONPATH_DIR BENCH_DIR
# Writes BENCH_DIR/r16-vc9-<point>/{cap15,open}.pb, greedy.ssa.json, *.log
set -e
SRC=$1; PP=$2; BENCH=$3
PY=${PY:-python3}
HERE=$(cd "$(dirname "$0")" && pwd)
OPTS=${OPTS:-$HOME/.cache/anthropic-perf-eval/frontier/891/VC9_options.json}
cd "$SRC"
for point in s9 s8; do
  STAG=""; [ $point = s8 ] && STAG="greedy_stagger_cycles=8"
  OUT=$BENCH/r16-vc9-$point; mkdir -p "$OUT"
  for cap in cap15 open; do
    CAP=""; [ $cap = open ] && CAP='cpsat_greedy_alap_slack="none"'
    echo "=== $point $cap $(date)"
    SCHEDULER_EXPORT_ON_ERROR_PATH=$OUT/$cap.error.json CPSAT_EXPORT_MODEL=$OUT/$cap.pb PYTHONPATH=$PP "$PY" "$HERE/export_point_model.py" \
      --options "$OPTS" --out "$OUT" --tag $cap --set $STAG $CAP > "$OUT/$cap.log" 2>&1
    test -s "$OUT/$cap.pb" || { echo "Missing model export: $OUT/$cap.pb" >&2; exit 1; }
    grep -E "greedy point|exported|address sites|build ended" "$OUT/$cap.log" || true
  done
  mv "$OUT/cap15.greedy.ssa.json" "$OUT/greedy.ssa.json"; rm -f "$OUT/open.greedy.ssa.json"
done
