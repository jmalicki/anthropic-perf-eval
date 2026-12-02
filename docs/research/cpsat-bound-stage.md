# Bound stage: a certified time-indexed bound as the CP-SAT makespan floor

**What.** `generate_ssa_kernel.py --cpsat-bound-stage` (off by default) builds the greedy schedule of the
same options, computes the time-indexed LP bound L of its op graph
([`scripts/research/time_indexed_bound.py`](../../scripts/research/time_indexed_bound.py)), checks it
exactly, and starts the full-kernel CP-SAT model's makespan domain at L (`CpsatTuning::makespan_lower_bound`,
recorded in `run_options.cpsat_tuning` with the certificate's sha256 and the op-graph digest).
`--cpsat-makespan-lower-bound CERT` passes a certificate computed earlier without `--scratch-budget`.

**Why.** CP-SAT's own bound on these models is the capacity floor (its LP has one energy row per
cumulative); the time-indexed relaxation sees ramp-up and drain. Measured on the reduced benchmark set
(docs/research/cpsat-bound-diagnosis.md): r3b64 47 -> 53, r4b64 66 -> 71, and at 16 rounds W2's all64
graph 887 (bucketed GLOP value, not certified). With the floor at 53, r3b64 also found a better schedule (54
against 55 at the same budget, a single run each):
search no longer spends effort below the floor. CP-SAT does not find this bound itself even when the
time-indexed rows are in the model (the pure time-indexed integer program at r3b64, H = 52, is
LP-infeasible and CP-SAT still returns UNKNOWN after 120 deterministic time), so the bound is computed
outside and injected.

## What is proved and what is measured

- **Proved (exact check):** the time-indexed LP at H = L - 1 is infeasible. `farkas_certificate` takes
  the row duals of an elastic LP, rounds them to integers, and checks in exact integer arithmetic that
  `sum_j min(g_j l_j, g_j u_j) > sum_r (y_r hi_r or y_r lo_r)` for `g = y^T A`: no point of the box
  satisfies the rows. Only the multipliers come from the float solve; a wrong multiplier makes the check
  fail, never pass. Nothing else of GLOP's answer is used for the value.
- **Argued (not machine-proved), stated in the script's docstring:** every schedule of the CP-SAT model is a point
  of the relaxation at its makespan (encodings as alternatives, lanes of a shifted op split over cycles
  with lane-wise precedence, minimum latencies except the multiply-add path of a select without a
  precomputed delta (2 cycles, `--fma-latency`, which the bound stage passes), scratch ignored).
  The scheduler exports each select's multiply-add slot offset independently of the result latency.
  The bound charges VALU when the multiply-add executes, which allows for shared subtracts that
  can issue earlier. The schedule-point diagnostic checks precedence and
  the horizon for each recorded issue time and chosen encoding. It reports zero violations
  on the benchmark schedules. The projection has no machine proof for the model as a whole.
- **Checked at run time:** the certificate is for the op graph this build scheduled (digest of ops,
  dependencies with latencies and alternatives, including the slot offset); otherwise the generator stops.
- **Measured:** GLOP's LP bound values and times. All bounds are for the emitted ops (an emission), never
  for the problem.

## Cost

Exact per-cycle LP up to 3,000 ops (r3b64 9 s, r4b64 40 s, r6b64 about 10 minutes for the LP plus the
certificate); above that the first and last 24 cycles are exact and the middle is one bucket (16 rounds:
7 to 10 minutes per horizon, about 20 minutes with the certificate). Single-threaded and deterministic.

## Test

`tests/test_cpsat_bound_stage.py`: certificate parsing and the op-graph digest (shallow); r3b64 end to end
(deep): bound 53 certified at 52, recorded in `run_options`, `lb_cycles >= 53`.
