#!/bin/bash
# Solver slot S: H ordering chain (first vload of every group; checked group rows removed) on the
# main exports (gsweep-main, #297 + #317: no neutralised rows), G=5 first (known optimum 42), then
# 6, 7, 8 (levels/r3b64); then the plain open-dom confirmation of G=1..5. Budget 30, prod, 4 workers.
set -u
cd ~/src/ape-wt/cpsat-search
BM=$HOME/.cache/anthropic-perf-eval/frontier/cpsat-bench
O=runs/symh_main; mkdir -p $O
dir() { [ "$1" = 8 ] && echo $BM/levels/r3b64 || echo $BM/gsweep-main/r3b$((8*$1)); }
lb() { # G -> certified LP bound (cached)
  local d; d=$(dir $1)
  [ -f $O/G$1.ti_lp.json ] || (cd ~/src/ape-wt/cpsat-bounds && uv run python -m scripts.research.time_indexed_bound $d/greedy.json --json ~/src/ape-wt/cpsat-search/$O/G$1.ti_lp.json > ~/src/ape-wt/cpsat-search/$O/G$1.ti_lp.log 2>&1)
  python3 -c "import json;print(json.load(open('$O/G$1.ti_lp.json'))['lp_bound'])"
}
solve() { # tag model
  echo "=== $1 $(date +%T)"
  uv run python scripts/research/cpsat_plain.py $2 --preset prod --dtime 30 --workers 4 --wall 3600 \
    --report $O/$1.json --save-solution $O/$1.sol.json 2>&1 | tail -2 | sed 's/"model": "[^"]*", //' | cut -c1-420
}
for g in 5 6 7 8; do
  d=$(dir $g); L=$(lb $g); echo "G=$g lb $L"
  ord=$(python3 -c "import json; s=json.load(open('$d/greedy.json'))['ssa_ops']; print(','.join('c%d'%i for i,o in enumerate(s) if o['opcode']=='vload'))")
  uv run python scripts/research/make_variant.py $d/open-dom.pb $O/G$g.h.pb --variants no-group-sym --order $ord --lb $L | tail -1
  solve G$g.h $O/G$g.h.pb
done
for g in 1 2 3 4 5; do
  d=$(dir $g); L=$(lb $g); echo "G=$g lb $L"
  uv run python scripts/research/make_variant.py $d/open-dom.pb $O/G$g.dom.pb --lb $L | tail -1
  solve G$g.dom $O/G$g.dom.pb
done
echo "=== done $(date +%T)"
