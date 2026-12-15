#!/usr/bin/env sh
# Run a kernel from this repository against the unmodified upstream take-home tests
# (upstream/tests/, vendored from the commit in upstream/UPSTREAM_COMMIT).
#
#   ./scripts/check_upstream.sh                       # build 16-round greedy kernel, then test
#   ./scripts/check_upstream.sh --cpsat-time-limit 3600   # any generate_ssa_kernel.py build options
#   ./scripts/check_upstream.sh --kernel kernel.json  # test an already saved kernel, no build
#   ./scripts/check_upstream.sh --strict ...          # also fail if any upstream speed threshold fails
#
# Steps: (1) verify the vendored files against upstream/SHA256SUMS, (2) build and save the
# kernel unless --kernel is given, (3) run upstream's CorrectnessTests (gating), (4) run
# upstream's SpeedTests (reported; gating only with --strict). Between them, a report of whether the
# kernel also preserves the strong memory frame (scripts/memory_contract_report.py; never gating).
#
# The kernel is built for forest_height=10, batch_size=256, rounds=16, the only
# configuration upstream tests. With no build options the greedy scheduler is used, which
# is a smoke check only; pass CP-SAT options for a recorded result.
set -e
cd "$(dirname "$0")/.."

kernel=""
strict=0
while [ $# -gt 0 ]; do
  case "$1" in
    --kernel) kernel="$2"; shift 2 ;;
    --strict) strict=1; shift ;;
    *) break ;;
  esac
done

echo "== Vendored upstream files =="
(cd upstream && shasum -a 256 -c SHA256SUMS)

if [ -z "$kernel" ]; then
  kernel="kernel_upstream_check.json"
  [ $# -eq 0 ] && set -- --use-greedy
  # uv run does not install scheduler_rs; fail here with the fix rather than in an import.
  if ! uv run python -c "import scheduler_rs" 2>/dev/null; then
    echo "scheduler_rs is not installed in the project venv; run ./scripts/build_scheduler_rs.sh first" >&2
    exit 1
  fi
  # The test below must run the kernel this build writes: refuse options that redirect or
  # skip the save or change the problem size, and remove any kernel left by an earlier run.
  for arg in "$@"; do
    case "$arg" in
      --save-kernel|--save-kernel=*|--validate-only|--validate-only=*|--output-json|--output-json=*)
        echo "check_upstream.sh sets ${arg%%=*} itself; use --kernel PATH to test a kernel built elsewhere" >&2
        exit 2 ;;
      --scratch-budget-override|--scratch-budget-override=*|--no-scratch-constraint)
        echo "check_upstream.sh: ${arg%%=*} changes the scratch budget; use --kernel PATH to test a kernel built elsewhere" >&2
        exit 2 ;;
      --forest-height|--forest-height=*|--batch-size|--batch-size=*|--rounds|--rounds=*|--n-nodes|--n-nodes=*)
        echo "check_upstream.sh sets ${arg%%=*} itself; use --kernel PATH to test a kernel built elsewhere" >&2
        exit 2 ;;
    esac
  done
  rm -f "$kernel"
  echo "== Building kernel: generate_ssa_kernel.py --rounds 16 $* =="
  uv run generate_ssa_kernel.py --forest-height 10 --batch-size 256 --rounds 16 -q \
    --execution-contract graded --memory-contract frame-preserving --validate \
    --output-json scheduler_output_upstream_check.json --save-kernel "$kernel" "$@"
fi
case "$kernel" in
  /*) ;;
  *) kernel="$(pwd)/$kernel" ;;
esac
export UPSTREAM_KERNEL_JSON="$kernel"

# A relaxed-scratch kernel (--scratch-budget-override above 1536, --no-scratch-constraint) is an
# analysis reference that does not fit the machine; it is never an upstream result.
if grep -q '"relaxed_scratch"' "$kernel"; then
  echo "check_upstream.sh: $kernel is a relaxed-scratch analysis kernel (not valid on the machine); refusing" >&2
  exit 2
fi

# -E -S: no site-packages and no PYTHON* environment, so only the standard library and
# upstream/ are importable; this repository's problem.py cannot be picked up.
py=python3
[ -x .venv/bin/python ] && py=.venv/bin/python

echo "== Upstream CorrectnessTests (kernel: $kernel) =="
"$py" -E -S upstream/tests/submission_tests.py CorrectnessTests

# Not graded: whether the kernel also preserves the strong frame (header and tree intact) on the
# frozen layout. Informational only; it never changes this script's verdict.
echo "== Memory frame (informational, not graded) =="
PYTHONPATH=. "$py" -m scripts.memory_contract_report --kernel "$kernel" --contract frame-preserving \
  --layouts frozen7 || echo "memory frame report unavailable"

echo "== Upstream SpeedTests =="
if "$py" -E -S upstream/tests/submission_tests.py -v SpeedTests; then
  echo "All upstream speed thresholds pass."
elif [ "$strict" -eq 1 ]; then
  echo "Some upstream speed thresholds fail (--strict)." >&2
  exit 1
else
  echo "Correct on the upstream simulator; some speed thresholds fail (see above)."
fi
