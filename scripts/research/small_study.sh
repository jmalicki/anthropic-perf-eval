#!/bin/sh
# Proof-difficulty ablation on one small instance (solver slot S).
# Usage: small_study.sh INST LB [DTIME] [OUTDIR]   (INST under cpsat-bench, LB a certified bound)
# Runs, each at DTIME with the prod portfolio (LP workers carry the bound), 4 workers:
#   base (open + lb), sorted-lanes (D), no-scratch (relaxation), fix-enc (encodings of base's best).
set -u
INST=$1; LB=$2; DT=${3:-60}; OUT=${4:-runs/small_study}
B=$HOME/.cache/anthropic-perf-eval/frontier/cpsat-bench/$INST
HERE=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$OUT"
run() { # tag model
  echo "=== $INST $1 $(date +%T)"
  uv run python "$HERE/cpsat_plain.py" "$2" --preset prod --dtime $DT --workers 4 --wall 3600 \
    --report "$OUT/$INST.$1.json" --save-solution "$OUT/$INST.$1.sol.json" 2>&1 | tail -2 | \
    sed 's/"model": "[^"]*", //' | cut -c1-400
}
uv run python "$HERE/make_variant.py" "$B/open.pb" "$OUT/$INST.base.pb" --lb $LB | tail -1
run base "$OUT/$INST.base.pb"
uv run python "$HERE/make_variant.py" "$B/open.pb" "$OUT/$INST.sorted.pb" --variants sorted-lanes --lb $LB | tail -1
run sorted "$OUT/$INST.sorted.pb"
uv run python "$HERE/make_variant.py" "$B/open.pb" "$OUT/$INST.noscratch.pb" --variants no-scratch --lb $LB | tail -1
run noscratch "$OUT/$INST.noscratch.pb"
if [ -f "$OUT/$INST.base.sol.json" ]; then
  uv run python "$HERE/make_variant.py" "$B/open.pb" "$OUT/$INST.fixenc.pb" --variants fix-enc \
    --solution "$OUT/$INST.base.sol.json" --lb $LB | tail -1
  run fixenc "$OUT/$INST.fixenc.pb"
fi
echo "=== done $(date +%T)"
