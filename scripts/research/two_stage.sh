#!/bin/bash
# Two-stage search on one small instance (solver slot S): stage 1 solves the no-scratch relaxation,
# stage 2 checks its schedule in the full model (primaries fixed) and continues the full model from it.
# Usage: two_stage.sh FULL.pb LB DT1 DT2 OUTPREFIX
set -u
FULL=$1; LB=$2; DT1=$3; DT2=$4; O=$5
H=$(cd "$(dirname "$0")" && pwd)
uv run python $H/make_variant.py "$FULL" "$O.s1.pb" --variants no-scratch --lb "$LB" | tail -1
echo "=== stage 1 (no scratch) $(date +%T)"
uv run python $H/cpsat_plain.py "$O.s1.pb" --preset prod --dtime "$DT1" --workers 4 --wall 3600 \
  --report "$O.s1.json" --save-solution "$O.s1.sol.json" 2>&1 | tail -2 | sed 's/"model": "[^"]*", //' | cut -c1-420
echo "=== check stage-1 schedule in the full model $(date +%T)"
uv run python $H/fix_solution_check.py "$FULL" "$O.s1.sol.json" --dtime 10
uv run python $H/make_variant.py "$FULL" "$O.s2.pb" --hint-from "$O.s1.sol.json" --lb "$LB" | tail -1
echo "=== stage 2 (full, hinted) $(date +%T)"
uv run python $H/cpsat_plain.py "$O.s2.pb" --preset prod --dtime "$DT2" --workers 4 --wall 3600 --complete-hint \
  --report "$O.s2.json" --save-solution "$O.s2.sol.json" 2>&1 | tail -2 | sed 's/"model": "[^"]*", //' | cut -c1-420
echo "=== done $(date +%T)"
