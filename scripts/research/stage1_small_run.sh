#!/usr/bin/env bash
# Slot session for Stage 1 at small shapes (needs a BUILD SLOT; run in the background).
#
#   scripts/research/stage1_small_run.sh OUT_ROOT [SHAPE ...]     (default shapes: r16-b32 r4-b64)
#
# Per shape, in order: reduced plan, calibrate (greedy probes, PROVED/PASSED), solve (Stage 1
# pick, child process), cpsat (pick built with the greedy and with CP-SAT on the open model,
# then the exported model re-solved in Python for the cost record). Each step logs to
# OUT_ROOT/SHAPE/STEP.log and the script stops at the first failure, so a crash or a failed
# step never leaves a later step running on a partial input.
set -euo pipefail
cd "$(dirname "$0")/../.."
OUT_ROOT=${1:?usage: stage1_small_run.sh OUT_ROOT [SHAPE ...]}
shift
SHAPES=("$@")
[ ${#SHAPES[@]} -eq 0 ] && SHAPES=(r16-b32 r4-b64)
export CARGO_TARGET_DIR=${CARGO_TARGET_DIR:-$HOME/.cache/anthropic-perf-eval/cargo-target}

echo "== $(date '+%F %T') rebuild scheduler_rs (release) at $(git rev-parse --short HEAD)"
./scripts/build_scheduler_rs.sh --release

for shape in "${SHAPES[@]}"; do
    out="$OUT_ROOT/$shape"
    mkdir -p "$out"
    for step in plan calibrate solve cpsat; do
        echo "== $(date '+%F %T') $shape $step (uptime: $(uptime | sed 's/.*load/load/'))"
        uv run python -m scripts.research.stage1_small "$step" --shape "$shape" --out "$out" \
            >"$out/$step.log" 2>&1 || { echo "FAILED: $shape $step (see $out/$step.log)"; exit 1; }
        grep -E '^\{' "$out/$step.log" | tail -n 5 || true
    done
    echo "== $(date '+%F %T') $shape cpsat control (base plan, same settings)"
    uv run python -m scripts.research.stage1_small cpsat --arm base --shape "$shape" --out "$out" \
        >"$out/cpsat_base.log" 2>&1 || { echo "FAILED: $shape cpsat control (see $out/cpsat_base.log)"; exit 1; }
    grep -E '^\{' "$out/cpsat_base.log" | tail -n 5 || true
done
echo "== $(date '+%F %T') done"
