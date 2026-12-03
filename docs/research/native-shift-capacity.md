# How many encoding decisions must change to improve a native schedule?

In the full 16-round CP-SAT model, the 901-cycle hint runs 801 vector instructions as eight scalar ALU operations each. An 883-cycle schedule needs **at least 879** of these shifts. Reordering every issue from the 901-cycle schedule still leaves too many instructions on VALU. The verified 883-cycle hint uses 904 shifts. CP-SAT reported a lower bound of 878. Replaying the endpoint certificate on these exact exports raises the floor to **881**, leaving a two-cycle gap.

The same diagnostic applies to both reduced nine-round kernels. Each pair uses the same native SSA and CP-SAT model with different complete, feasible starting hints. The three models have different instruction graphs. [Native packet exports and reproduction CLI](https://github.com/jmalicki/anthropic-perf-eval/pull/475)

| Model | Slower hint, cycles / shifts | Faster hint, cycles / shifts | Necessary count at faster time | Minimum net new shifts | Solver lower bound, cycles | Necessary count at lower bound |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| R9 linear | 779 / 332 | 530 / 430 | 401–519 | 69 | 515 | 491–496 |
| R9 two-hop | 617 / 275 | 504 / 464 | 436–480 | 161 | 499 | 466–472 |
| R16 reserve | 901 / 801 | 883 / 904 | 879–919 | 78 | 878 | 909–912 |

## Derivation

Let H be the target makespan and S the sum of all vector-to-scalar shift decision bits. The native model already contains a total VALU capacity constraint with coefficient +S and a scalar ALU capacity constraint with coefficient −8S. The diagnostic reads these coefficients from the export. For every other term, it grants the value in the declared domain that maximizes the available capacity in that row. This yields necessary conditions even when the other decisions interact. Each weaker hint uses the minimum VALU cost for its select choices.

For the full model these conditions are `6H + S ≥ 6177` and `12H − 8S ≥ 3239`. At H = 883, the minimum count follows from `6177 − 6×883 = 879`. The maximum is `floor((12×883 − 3239)/8) = 919`. The counts allow every choice of which operations move. Finding a schedule still requires satisfying the original issue, dependency, memory, and scratch constraints.

## Certificate for the full model

On each of the two full exports, the existing endpoint checker counts 52,647 mandatory arithmetic lanes whose issue times exclude the first and last ticks. The last two ticks of that interior can issue at most 48 and 16 of those lanes. At H = 880, this leaves `(880 − 2) × 60 − (60 − 48) − (60 − 16) = 52,624` available. The deficit of 23 proves **H ≥ 881**. At H = 881 the two global capacity rows require 891–916 shifts. The 883 schedule remains the feasible upper bound on this native SSA model. The separately repaired physical 881 tape has different instructions. [Endpoint certificate method](native-884-endpoint-certificate.md)

For replay, decompress the model and run `python -m scripts.research.cpsat_endpoint_certificate model.pb --startup 60`. The raw model SHA-256 values are `06579f74de0a9d618d840e91d5cf0391db8b0032ba657c9d4380ee77d22023e7` (901) and `5dbc36d7b940f1a62d1f2742e6d7c84c1073cd41186875243282dc2cfd5063d0` (883).

## Formulations that preserve the original schedules

The shift-count form allocates one integer equal to the sum of the shift bits, then uses that integer in both capacity constraints. The original assignments each have exactly one extension. This gives CP-SAT an explicit variable for the count being diagnosed.

The joint arithmetic form adds the VALU inequality multiplied by eight to the ALU inequality. Every shift term cancels. Substituting fixed variables and dividing by the coefficients' greatest common divisor leaves a short integer constraint on makespan and arithmetic select costs. For the full export this gives `15H − 2E ≥ 13164`, where E counts FMA select issues and active shared subtracts. At H = 878, at most **three** such issues fit across the whole kernel. The linear and two-hop R9 limits at their reported lower bounds are five and six. These are global resource limits for the exported graphs, independent of which shift bits CP-SAT assigns.

The consumer-minimum form applies to a common producer bound imposed on all eight clocks of one consumer. Given the same guard, eight inequalities `lane[i] ≥ producer + 1` are equivalent to `min(lanes) ≥ producer + 1`. One minimum per consumer can serve multiple guarded and unconditional producer bounds. Lane-specific precedences, incomplete groups, and the clocks in the cumulative resource constraints retain their original meaning. This differs from [sharing the readiness of a producer across consumers](shared-lane-readiness.md).

| Model | Introduced consumer minima | Complete groups of eight constraints | Net constraints removed |
| --- | ---: | ---: | ---: |
| R9 linear | 2,121 | 4,240 | 27,559 |
| R9 two-hop | 2,124 | 4,246 | 27,598 |
| R16 reserve | 3,815 | 7,628 | 49,581 |

At a configured 12 deterministic units on the 779-cycle R9 linear hint, all four forms returned 779 with bound 515 after 17,489 branches. The original consumed 18.127651 deterministic units, consumer-minimum consumed 17.837036, shift-count consumed 17.437258, and joint arithmetic consumed 18.136932. The single-worker interleaved runs crossed the configured budget during a search batch. The smallest model by constraint count and the fastest model by deterministic work were different. None improved its initial schedule.

Stopping immediately after presolve isolates part of the cost of the long capacity constraints. These runs used the weaker-hint exports `r9-linear-wavefront-cpsat.pb.gz`, `r9-two-hop-wavefront-cpsat.pb.gz`, and `r16-reserve-synchronous-cpsat.pb.gz`. OR-Tools' presolve logs show that shift-count adds one variable and one constraint to each presolved model and removes 2,119, 2,122 and 3,813 terms respectively. The CLI emits the deterministic time and search statistics as JSON. OR-Tools' `log_search_progress` output supplies the presolved term counts.

| Presolve, deterministic units | Original | Shift-count | Reduction |
| --- | ---: | ---: | ---: |
| R9 linear | 0.704761 | 0.656181 | 6.9% |
| R9 two-hop | 0.772740 | 0.719885 | 6.8% |
| R16 reserve | 1.554661 | 1.381704 | 11.1% |

## Reproduction

Use a compressed model from the native packet export. Printing the intervals takes no solver work. The optional solves use Python OR-Tools 9.15.6755 and one worker. The horizon arguments request diagnostics and do not add makespan cutoffs.

To repeat the presolve comparison, add `--presolve-only` to the timed original and shift-count commands below.

```sh
python -m scripts.research.native_shift_capacity "$MODEL" --horizon 530 515
for form in original shift-count consumer-minimum joint-arithmetic; do
  python scripts/build_slot.py run --slot S --who "native-$form" --minutes 7 \
    --purpose "Compare native shift formulations" -- \
    python -m scripts.research.native_shift_capacity "$MODEL" --horizon 530 515 --form "$form" --dtime 12
done
```
