# Bound stage: a certified time-indexed bound as the CP-SAT makespan floor

**What.** `generate_ssa_kernel.py --cpsat-bound-stage` (off by default) builds the greedy schedule of the
same options, computes the time-indexed LP bound L of its op graph
([`scripts/research/time_indexed_bound.py`](../../scripts/research/time_indexed_bound.py)), checks it
exactly, and starts the full-kernel CP-SAT model's makespan domain at L (`CpsatTuning::makespan_lower_bound`,
recorded in `run_options.cpsat_tuning` with the certificate's sha256 and the op-graph digest).
`--cpsat-makespan-lower-bound CERT` passes a certificate computed earlier without `--scratch-budget`.

**Why.** CP-SAT's own bound on these models is the capacity floor (its LP has one energy row per
cumulative); the time-indexed relaxation sees ramp-up and drain. Measured on the reduced benchmark set
(docs/research/cpsat-bound-diagnosis.md) yielded r3b64 47 → 53 and r4b64 66 → 71.
The 16-round all64 graph yielded a bucketed GLOP value of 887 without a certificate.
In the [matched r3b64 runs](levels/r3b64_table.md), the bucketed model reached a 54-cycle
incumbent with a solver bound of 49. Giving that model the certified 53-cycle floor retained
the 54-cycle incumbent within the 30-unit deterministic budget. It took 27.013 deterministic
units to reach 54 with the floor, versus 11.234 without the floor, for seed 0.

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
- **Measured:** GLOP's LP bound values. All bounds are for the emitted ops (an emission), never
  for the problem.

## Cost

The LP uses exact per-cycle rows for instances up to 3,000 ops. For larger instances it uses
exact rows for the first and last 24 cycles, with one bucket for the middle cycles.

## Test

`tests/test_cpsat_bound_stage.py`: certificate parsing and the op-graph digest (shallow); r3b64 end to end
(deep): bound 53 certified at 52, recorded in `run_options`, `lb_cycles >= 53`.
