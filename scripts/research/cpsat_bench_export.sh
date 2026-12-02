#!/usr/bin/env bash
# Export the CP-SAT benchmark models used by docs/research/cpsat-bound-diagnosis.md.
#
# Needs the scheduler_rs extension built in this checkout (a build slot):
#   ./scripts/build_scheduler_rs.sh --release
# Then (seconds per instance; each CP-SAT build stops on a tiny deterministic budget right after
# the model is exported, and the generator may then report "CP-SAT scheduling failed": expected):
#   scripts/research/cpsat_bench_export.sh ~/.cache/anthropic-perf-eval/frontier/cpsat-bench
#
# For every instance it writes
#   <name>/greedy.json          the shaped greedy schedule (the hint; --use-greedy, same options)
#   <name>/greedy.log           its log
#   <name>/<variant>.pb         the whole-program model handed to CP-SAT (last model of the run)
#   <name>/<variant>.log        the CP-SAT build log
# Variants (VARIANTS="open restricted" by default; also open-rows, open-dom, open-all, open-lanes-rows; INSTANCES and
# SMALL_ONLY=1 restrict the run):
#   open        valid model of the problem for these emitted ops: no greedy ALAP cap, no declared
#               symmetry rows (they are not justified by a proven symmetry, BUGS.md), objective
#               makespan only. Its bound is a bound for the emission.
#   restricted  the production defaults (greedy cycle + 15 ALAP cap, declared symmetry rows),
#               objective makespan only. Its bound holds only for the restricted model.
set -euo pipefail
OUT=${1:?usage: cpsat_bench_export.sh OUT_DIR}
mkdir -p "$OUT"
OUT=$(cd "$OUT" && pwd)
cd "$(dirname "$0")/../.."

COMMON=(--values-only --execution-contract graded --merge-hash-stages --index-form mirrored
        --cached-select bits --select-bit-source path
        --greedy-barriers none --greedy-priority wavefront --greedy-split-shift
        --pressure-inflation-threshold 0.95 --greedy-justify 10
        --cpsat-greedy-bounds policy-only --cpsat-split-shift-hint
        --cpsat-objective makespan --no-dataflow-check -q)

export_instance() {
  local name=$1 rounds=$2 batch=$3
  local dir="$OUT/$name"
  mkdir -p "$dir"
  uv run generate_ssa_kernel.py --rounds "$rounds" --batch-size "$batch" "${COMMON[@]}" --use-greedy \
      --output-json "$dir/greedy.json" > "$dir/greedy.log" 2>&1 || echo "greedy $name failed (see log)"
  for variant in ${VARIANTS:-open restricted}; do
    local extra=()
    local OPEN=(--cpsat-greedy-alap-slack none --cpsat-symmetry-rows none)
    case "$variant" in
      open) extra=("${OPEN[@]}") ;;
      restricted) extra=() ;;
      # open + makespan rows (with the select multiply_add charge of df3d7652)
      open-rows) extra=("${OPEN[@]}" --cpsat-makespan-rows bucketed) ;;
      # Historical design arm: sorted/pinned lanes plus checked group symmetry.
      # The checked detector in exports before #342 missed some external readers.
      open-dom) extra=(--cpsat-greedy-alap-slack none --cpsat-symmetry-rows checked --cpsat-lane-model sorted-pinned) ;;
      # Matched steps in levels_table.py: vary ASAP/ALAP, sorted/pinned lanes, and
      # bucketed rows while keeping checked symmetry off.
      open-notight) extra=("${OPEN[@]}" --asap-alap-tightening none) ;;
      open-lanes) extra=("${OPEN[@]}" --cpsat-lane-model sorted-pinned) ;;
      open-lanes-rows) extra=("${OPEN[@]}" --cpsat-lane-model sorted-pinned --cpsat-makespan-rows bucketed) ;;
      open-sym) extra=(--cpsat-greedy-alap-slack none --cpsat-symmetry-rows checked) ;;
      open-all) extra=(--cpsat-greedy-alap-slack none --cpsat-symmetry-rows checked --cpsat-lane-model sorted-pinned
                       --cpsat-makespan-rows bucketed) ;;
      *) echo "unknown variant $variant"; continue ;;
    esac
    CPSAT_EXPORT_MODEL="$dir/$variant.pb" uv run generate_ssa_kernel.py --rounds "$rounds" --batch-size "$batch" \
        "${COMMON[@]}" "${extra[@]}" --cpsat-deterministic-time 0.01 --cpsat-time-limit 120 --cpsat-workers 1 \
        --output-json "$dir/$variant.sched.json" > "$dir/$variant.log" 2>&1 || true
    ls -la "$dir/$variant.pb" || echo "no model for $name/$variant"
  done
}

for inst in ${INSTANCES:-r2b16:2:16 r3b64:3:64 r4b64:4:64 r6b64:6:64 r4b256:4:256}; do
  IFS=: read -r name rounds batch <<< "$inst"
  export_instance "$name" "$rounds" "$batch"
done
if [ -z "${SMALL_ONLY:-}" ]; then
# 16-round contrast: the 895 plan's window W = 50 at cycles [430, 480) (encodings free) and the
# whole-program model, both from the 895 greedy warm start (as in docs/CPSAT_MODEL_SIZES.md).
P=docs/studies/stage1-graded-address-895-plan.json
uv run python -m scripts.cpsat_model_sizes stage2 --plan $P --out "$OUT/r16-895-window50" --window 50 \
    --window-start 430 --set 'cpsat_greedy_bounds="policy-only"' --set cpsat_split_shift_hint=true \
    > "$OUT/r16-895-window50.log" 2>&1 || true
uv run python -m scripts.cpsat_model_sizes stage2 --plan $P --out "$OUT/r16-895-whole" \
    --set 'cpsat_greedy_bounds="policy-only"' --set cpsat_split_shift_hint=true --set 'cpsat_objective="makespan"' \
    > "$OUT/r16-895-whole.log" 2>&1 || true


# Optional: the 891 recipe (16 rounds) from W2's study/integration2 build (w9-tail checkout,
# read-only, pinned scheduler_rs). Set W891_DIR, W891_PY and W891_PYTHONPATH to enable.
if [ -n "${W891_DIR:-}" ]; then
  mkdir -p "$OUT/r16-891"
  ( cd "$W891_DIR" && CPSAT_EXPORT_MODEL="$OUT/r16-891/whole.pb" PYTHONPATH="$W891_PYTHONPATH" "$W891_PY" -c "
import json, sys; sys.path.insert(0, '.')
from pathlib import Path
from scripts.research.greedy_neighbourhood import build_one
o = json.load(open('$HOME/.cache/anthropic-perf-eval/frontier/891/options.json'))
o.update(greedy_stagger_cycles=10, use_greedy=False, cpsat_deterministic_time=0.01, cpsat_workers=1,
         cpsat_greedy_bounds='policy-only', cpsat_split_shift_hint=True, cpsat_objective='makespan')
plan = json.load(open('docs/studies/stage1-portable-address-902-plan.json'))
try:
    print(build_one(plan, o, 16, Path('$OUT/r16-891'), 'r891', 'aa' + 'b' * 30).get('cycles'))
except Exception as e:
    print('build ended:', e)
" ) > "$OUT/r16-891.log" 2>&1 || true
fi

fi

git rev-parse HEAD > "$OUT/GIT_SHA"
( cd "$OUT" && find . -name '*.pb' -print0 | sort -z | xargs -0 shasum -a 256 ) > "$OUT/SHA256SUMS"
cat "$OUT/SHA256SUMS"
