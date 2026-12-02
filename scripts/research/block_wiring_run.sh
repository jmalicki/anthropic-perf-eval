#!/bin/bash
# Solver slot S: block wiring prototype (docs/BLOCK_WIRING_SYMMETRY.md) against cpsat-search's
# H-chain table (study/cpsat-search, scripts/research/symh_main.sh): same base models
# (gsweep-main open-dom.pb for G <= 7, levels/r3b64 for G = 8), same certified LP bound,
# preset prod, budget 30, 4 workers. Arms per G: wired + body chain; wired without chain.
# Needs a checkout of study/cpsat-search at $CS for make_variant.py / cpsat_plain.py and the
# cached LP bounds (runs/symh_main/G*.ti_lp.json).
set -u
HERE=$(cd "$(dirname "$0")/../.." && pwd)
CS=${CS:-$HOME/src/ape-wt/cpsat-search}
BM=$HOME/.cache/anthropic-perf-eval/frontier/cpsat-bench
O=${OUT:-$HERE/runs/block_wiring}; mkdir -p "$O"
dir() { [ "$1" = 8 ] && echo $BM/levels/r3b64 || echo $BM/gsweep-main/r3b$((8*$1)); }
for g in ${GS:-5 6 7 8}; do
  d=$(dir $g)
  # Floors as in the symh table: G=8 uses rowfix's certified 53; G<=7 use the cached float LP
  # bounds, which are NOT certified (no --certify): an OPTIMAL whose makespan equals such a
  # floor is not a proof (report it as such; recertify with time_indexed_bound.py --certify).
  # FLOORS="6:44,7:49" overrides with certified floors (e.g. cpsat-bounds' time-indexed sweep).
  L=$(python3 -c "import os;d=dict(x.split(':') for x in os.environ.get('FLOORS','').split(',') if x);print(d.get('$g',''))")
  if [ -z "$L" ]; then if [ "$g" = 8 ]; then L=53; else
  L=$(python3 -c "import json;print(json.load(open('$CS/runs/symh_main/G$g.ti_lp.json'))['lp_bound'])"); fi; fi
  for arm in ${ARMS:-chain nochain}; do
    extra=(); [ $arm = nochain ] && extra=(--no-chain)
    (cd "$HERE" && uv run --quiet python -m scripts.research.block_wiring_proto $d/open-dom.pb $d/greedy.json $O/G$g.$arm.raw.pb ${extra[@]+"${extra[@]}"})
    (cd "$CS" && uv run --quiet python scripts/research/make_variant.py $O/G$g.$arm.raw.pb $O/G$g.$arm.pb --lb $L | tail -1)
    echo "=== G=$g $arm lb $L $(date +%T)"
    (cd "$CS" && uv run --quiet python scripts/research/cpsat_plain.py $O/G$g.$arm.pb --preset prod --dtime 30 --workers 4 --wall 3600 \
      --report $O/G$g.$arm.json 2>&1 | tail -2 | sed 's/"model": "[^"]*", //' | cut -c1-420)
  done
done
echo "=== done $(date +%T)"
