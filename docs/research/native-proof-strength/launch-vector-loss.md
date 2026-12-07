# Three scalar choices cancel their own vector savings at startup

In the full native model the first three vector operations, `c10`, `c11` and `c12`, each have a scalar alternative. Write their shift bits as `B10`, `B11` and `B12`. With every other instruction choice free, the maximum number of compulsory vector issues in ticks 0–3 is exactly `14 − B10 − B11 − B12` in the source startup projection. Switching one of those operations to scalar removes one vector instruction across the kernel and costs one slot of available vector service at launch.

This produces an unconditional constraint on the original optimizer:

```text
6 M + S − K − B10 − B11 − B12 ≥ 6197
```

Here `M` is makespan, `S` is the number of vector instructions shifted onto scalar lanes, and `K` counts selected FMA instructions and their optional shared subtract producers. At 882 cycles at least **905 + K of the other 3,813 operations** must shift. For example, exactly two optional issues and 907 shifts force all three launch operations to stay vector. All 256 FMA choices and all clocks remain free in that test.

## Proof

The [experiment](launch_vector_loss.py) builds the four-tick projection with the upper endpoint of the original makespan domain, 12,027. It fixes the three indicated original guard values and maximizes the number of compulsory vector issues, keeping all other choices open. Each row below has a checked attaining assignment on the projection and an `OPTIMAL` solver result. These maxima hold as upper bounds on complete native schedules.

| Scalar alternatives selected | Individual masks in B10, B11, B12 order | Maximum four-tick vector issues |
| --- | --- | ---: |
| None | 000 | 14 |
| One | 001, 010, 100 | 13 |
| Two | 011, 101, 110 | 12 |
| Three | 111 | 11 |

The original engine intervals and the shift-count equality give `6177 − S + K` vector issues. All optional vector issues occur in the middle. The final three ticks admit at most eight vector issues. The middle offers six slots per tick for `M − 7` ticks. Thus `6177 − S + K ≤ 14 − B10 − B11 − B12 + 6(M − 7) + 8`. The checker binds the source and comparator by digest, audits the resource geometry and shift definitions, and replays the 883-cycle incumbent. The all-horizon argument uses the existing [vector service proof](global-service.md).

### Scalar and mixed prices

As a separate check, three optimizations left even the first three bits free. Writing `A4` and `V4` for compulsory scalar and vector issues during the first four ticks, CP-SAT proved the following maxima.

| Priced startup work | Maximum |
| --- | ---: |
| `V4 + B10 + B11 + B12` | 14 |
| `A4 − 8 B10 − 8 B11` | 26 |
| `A4 + 4 V4 − 4 B10 − 4 B11 + 4 B12` | 82 |

The scalar and mixed prices also yield all-horizon inequalities. There are `3239 + 8 S` compulsory scalar issues. Scalar capacity is 12 per middle tick, with at most 24 in the drain. At a vector price of four, required service is `27947 + 4 S + 4 K`, middle capacity is 36 per tick and the drain upper bound is 40. Substitution and integer rounding give the following rows. The root comparisons below isolate the vector price alone. [Source counts and drain bounds](priced-service.md)

```text
3 M − 2 S + 2 B10 + 2 B11 ≥ 819
9 M − S − K + B10 + B11 − B12 ≥ 7020
```

## Comparing representations

The control includes the certified weighted and vector service rows and the previously known price for `B10`. Every arm defines the same two diagnostic counts, `K` and `R = S − B10 − B11 − B12`. One candidate writes the new inequality directly over the original bits. The other writes the identical inequality as `6 M + R − K ≥ 6197`. Both preserve all original decisions. Each original assignment uniquely determines both counts.

The root probes cap makespan at 882, clear the objective and hint, preserve feasible solutions during presolve and request tightened original domains. One query leaves all modes and counts free. The other fixes only `S = 907` and `K = 2`. Budgets are four deterministic units per root probe, two per fixed-mask maximization and three per all-mode price maximization, with one worker and seed zero.

| Formulation | Other shifts with counts free | Launch shifts at K=2, S=907 | Deterministic units, free / conditioned |
| --- | --- | --- | ---: |
| Existing price for B10 | 903–918 | B10 off, B11 and B12 open | 2.310152 / 2.550555 |
| Three-bit price on original variables | 903–918 | All three off | 2.311720 / 2.551765 |
| Same price on the two counts | **905–918** | All three off | 2.311415 / 2.316423 |

With every native choice free at 882, explicitly pricing the two counts exposes the lower bound of 905 on shifts outside the launch group. The equivalent direct row leaves 903 and 904 in the reported interval. On the conditioned probe both new forms fix all three original bits. All six root probes returned UNKNOWN. These are differences in propagation on the full model. Neither a new makespan nor an unrestricted proof-time improvement follows from the measurements. [Model digests, exact startup maxima and root receipts](launch-vector-loss-results/)

From the repository root with the project environment active, run the following command. Adding `--export direct` or `--export counts` also saves the corresponding uncapped native optimization model with its original objective and incumbent hint.

```sh
export PYTHONPATH=packages/cpsat_lab:.
python -m scripts.build_slot run --slot S --who launch-vector-loss --purpose 'Prove launch prices and compare root deductions' --minutes 10 -- python docs/research/native-proof-strength/launch_vector_loss.py /tmp/launch-vector-loss-results
```
