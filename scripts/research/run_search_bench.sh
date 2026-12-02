#!/bin/sh
# Primal-search comparison on the shared benchmark (solver slot S; <= 4 workers, dtime budgets).
# Usage: run_search_bench.sh OUTDIR INSTANCE... (instances under cpsat-bench, e.g. r4b64 r6b64)
# Per instance, at budget DT (default 20): plain prod / no-lp / lns-only on restricted.pb and on
# open.pb, and the external LNS (window,suffix,group) on open.pb at the same total budget.
set -u
OUT=$1; shift
B=$HOME/.cache/anthropic-perf-eval/frontier/cpsat-bench
HERE=$(cd "$(dirname "$0")" && pwd)
DT=${DT:-20}; W=${W:-4}
mkdir -p "$OUT"
for inst in "$@"; do
  G=$B/$inst/greedy.json; [ -f "$G" ] || G=$B/$inst/greedy.ssa.json
  for v in restricted open; do
    [ -f "$B/$inst/$v.pb" ] || continue
    for pr in prod no-lp lns-only; do
      echo "=== $inst $v $pr $(date +%T)"
      uv run python "$HERE/cpsat_plain.py" "$B/$inst/$v.pb" --preset $pr --dtime $DT --workers $W \
        --report "$OUT/$inst.$v.$pr.json" 2>&1 | tail -2
    done
  done
  echo "=== $inst open lns $(date +%T)"
  uv run python "$HERE/cpsat_lns.py" "$B/$inst/open.pb" --budget $DT --step-dtime ${STEP:-2} --workers $W \
    --kinds window,suffix,group --window ${WIN:-20} --ops-json "$G" --group-k 2 \
    --report "$OUT/$inst.open.lns.json" 2>&1 | tail -1
done
echo "=== done $(date +%T)"
