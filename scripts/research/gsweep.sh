#!/bin/bash
# Group-count sweep at 3 rounds (coordinator, 2026-12-01): batch 8G for G=1..7, open-dom exports.
# Phase "export" needs a build slot (generator runs, no Rust build) in the cpsat-rowfix worktree;
# phase "solve" runs on solver slot S: certified time-indexed LP bound per shape, then open-dom
# with makespan >= lb, prod portfolio, 4 workers, budget DT (default 30).
# Usage: gsweep.sh export|solve [G...]
set -u
PHASE=$1; shift
GS=${*:-1 2 3 4 5 6 7}
OUT=$HOME/.cache/anthropic-perf-eval/frontier/cpsat-bench/gsweep
ME=$HOME/src/ape-wt/cpsat-search
DT=${DT:-30}
if [ "$PHASE" = export ]; then
  cd $HOME/src/ape-wt/cpsat-search-export15ab; export PY=$HOME/src/ape-wt/cpsat-rowfix/.venv/bin/python
  inst=""; for g in $GS; do inst="$inst r3b$((8*g)):3:$((8*g))"; done
  VARIANTS=open-dom SMALL_ONLY=1 INSTANCES="$inst" bash scripts/research/cpsat_bench_export.sh "$OUT"
  git rev-parse HEAD > "$OUT/GIT_SHA.export"; echo "python source = extension source; .so from cpsat-rowfix venv" >> "$OUT/GIT_SHA.export"; ls -la $HOME/src/ape-wt/cpsat-rowfix/.venv/lib/python3.11/site-packages/scheduler_rs/*.so >> "$OUT/GIT_SHA.export"
  exit 0
fi
for g in $GS; do
  n=r3b$((8*g)); d=$OUT/$n
  echo "=== $n LP $(date +%T)"
  (cd $HOME/src/ape-wt/cpsat-bounds && uv run python -m scripts.research.time_indexed_bound $d/greedy.json --json $d/ti_lp.json > $d/ti_lp.log 2>&1)
  lb=$(python3 -c "import json;print(json.load(open('$d/ti_lp.json'))['lp_bound'])")
  echo "lb $lb"
  cd $ME
  uv run python scripts/research/make_variant.py $d/open-dom.pb $d/dom.lb.pb --variants ${VARIANTS:-no-capacity-load} --lb $lb | tail -1
  uv run python scripts/research/cpsat_plain.py $d/dom.lb.pb --preset prod --dtime $DT --workers 4 --wall 3600 \
    --report $d/dom.json --save-solution $d/dom.sol.json 2>&1 | tail -2 | sed 's/"model": "[^"]*", //' | cut -c1-420
done
echo "=== gsweep done $(date +%T)"
