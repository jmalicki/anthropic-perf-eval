#!/bin/sh
# Proof-difficulty ablation on one small instance (solver slot S), on cpsat-bounds' row-fixed
# exports (cpsat-bench/rowfix/<INST>/{open,open-dom}.pb; #317).
# Usage: small_study.sh INST LB [DTIME] [OUTDIR]   (LB a certified bound, e.g. ti_lp.json)
# Each run: prod portfolio (LP workers carry the bound), 4 workers, budget DTIME:
#   base     open + lb
#   dom      open-dom + lb (checked symmetry + sorted-pinned lanes: D)
#   noscr    open-dom + lb, scratch cumulative dropped (relaxation: diagnosis only)
#   fixenc   open-dom + lb, encodings fixed to base's best solution (restriction: diagnosis only)
set -u
INST=$1; LB=$2; DT=${3:-60}; OUT=${4:-runs/small_study}
B=${BENCH:-$HOME/.cache/anthropic-perf-eval/frontier/cpsat-bench/rowfix}/$INST
HERE=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$OUT"
run() { # tag model
  echo "=== $INST $1 $(date +%T)"
  uv run python "$HERE/cpsat_plain.py" "$2" --preset prod --dtime "$DT" --workers 4 --wall 3600 \
    --report "$OUT/$INST.$1.json" --save-solution "$OUT/$INST.$1.sol.json" 2>&1 | tail -2 | \
    sed 's/"model": "[^"]*", //' | cut -c1-420
}
uv run python "$HERE/make_variant.py" "$B/open.pb" "$OUT/$INST.base.pb" --lb "$LB" | tail -1
run base "$OUT/$INST.base.pb"
uv run python "$HERE/make_variant.py" "$B/open-dom.pb" "$OUT/$INST.dom.pb" --lb "$LB" | tail -1
run dom "$OUT/$INST.dom.pb"
uv run python "$HERE/make_variant.py" "$B/open-dom.pb" "$OUT/$INST.noscr.pb" --variants no-scratch --lb "$LB" | tail -1
run noscr "$OUT/$INST.noscr.pb"
if [ -f "$OUT/$INST.base.sol.json" ]; then
  uv run python "$HERE/make_variant.py" "$B/open-dom.pb" "$OUT/$INST.fixenc.pb" --variants fix-enc \
    --solution "$OUT/$INST.base.sol.json" --lb "$LB" | tail -1
  run fixenc "$OUT/$INST.fixenc.pb"
fi
echo "=== done $INST $(date +%T)"
