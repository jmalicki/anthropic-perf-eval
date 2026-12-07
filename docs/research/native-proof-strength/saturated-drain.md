# How early vector work controls instruction choices at the last stores

The all-horizon vector inequality defines a nonnegative integer `Q = 6M + S − K − 6197`, where `M` is makespan, `S` is the source shift count, and `K` counts selected optional FMA and subtract instructions. At 882 cycles with 905 shifts and no optional work, `Q = 0`. The more general identity for a complete schedule is

```text
Q = (14 − vectors in the first four ticks)
  + (6(M−7) − vectors in the intervening ticks)
  + (8 − vectors in the last three ticks).
```

Every term is nonnegative. The middle includes every selected optional vector instruction. Original source bounds exclude optional vector issues from both endpoints. A vector opportunity missed at either end consumes one unit of the same budget. [All-horizon proof](global-service.md)

## Which late modes matter

Source-relative release and precedence checks find 96 possible vector intervals in the drain, each with exactly one mandatory store as its latest consumer for this proof. There are 32 eligible store owners. A store at tick `M−1` can receive vector work from three of its own operations. At tick `M−2` it can receive such work from just one of those three. An earlier store receives none. Each vector interval is present precisely when its distinct original shift bit is zero. The two stores per tick allow eight potential vector issues across the drain.

For owner `j`, let `d = M−1−store_tick`, `L` be the sum of the three shift bits, and `B` the bit on the operation with the shortest proved delay. Introduce an integer `lost_j` in [0,3] and impose

```text
lost_j + 3d ≥ L
2 lost_j + d ≥ 2B
```

The least feasible `lost_j` equals `L` for a final store, `B` for a penultimate store, and zero otherwise. Choosing this value extends every original schedule. If a terminal store shifts one of the needed vector issues onto ALU, one of the eight potential vector slots becomes unavailable. The two useful constraints on these auxiliary variables are

```text
sum(lost_j) ≤ Q
sum(lost_j) + 14 − actual_vector_starts_in_first_four_ticks ≤ Q
```

The second form counts startup with 42 source-clock indicators. For comparison, the individual form adds one inequality per potential vector operation. A shift on a final-only operation requires `d + Q ≥ shift`. For the operation that can serve both terminal ticks, `d + 2Q ≥ 2 × shift`. These individual rows can all charge the same loss to the same unit of slack. Summing the owner losses accounts for distinct missed opportunities.

On the reference schedule the last four stores are `c12023`, `c12024`, `c12025`, and `c12026`. All eight of their relevant shift bits are zero. If the same stores occupy the corresponding two ticks on an 882-cycle schedule with `Q = 0`, all eight bits must again be zero. One is `shift_11929`. Shifting that operation from vector to scalar while preserving its owner's terminal placement consumes one unit of vector service slack. The unrestricted formulation lets the compiler choose different terminal stores and different shifts.

## Decisions CP-SAT infers at the root

The four store clocks take the dates above in all three probes. All eight terminal modes start free except for the one explicit shift in the second probe. All arms stop at the root, before branching, and below their budget of two deterministic units each.

| Condition at 882 cycles | Reference formulation | Modes newly fixed by candidate | Reference / candidate deterministic units |
| --- | --- | ---: | ---: |
| No spare vector slots | Definition of `Q` | 8 of 8 | 0.282550 / 0.281621 |
| One spare slot and `shift_11988 = 1` | 96 individual bounds | 7 of the remaining 7 | 0.282435 / 0.281622 |
| One spare slot and 13 startup vector issues | Pooled terminal losses and exact startup count | 8 of 8 | 0.286447 / 0.284510 |

Each newly fixed bit becomes zero, so the corresponding operation must issue on the vector unit. The individual constraints in the second probe allow each other mode to spend the same spare slot. In the third probe a single added inequality charges an early vacancy to the same budget as a late shift. With 13 of 14 opportunities used at startup, a change near tick zero fixes the mode of eight operations feeding the last stores. All root queries returned `UNKNOWN` as expected for this stopping stage. Neither result decides whether these store placements extend to a full schedule. [Paired reports](saturated-drain-root.json)

## Full search with free store dates

At 882 cycles and zero vector slack, the control and coupled formulations both exhausted their 16-unit deterministic budgets with status `UNKNOWN`. Both arms kept the original 32 eligible store identities, their issue dates, every instruction choice and the complete scratch constraints. The two equalities used for this decision imply `S = 905 + K`. A full feasible assignment here would settle the original optimum. Infeasibility would eliminate only this shift count for each `K`.

| Formulation | Deterministic time | Branches | Conflicts | LP iterations |
| --- | ---: | ---: | ---: | ---: |
| Two original-variable service rows and definition of `Q` | 16.068052 | 37,857 | 119 | 45,018 |
| With terminal losses, exact startup count and their shared limit | 16.018022 | 40,052 | 134 | 39,344 |

Both runs reached search. The coupled model fixed additional modes in the preceding root probes under specified store dates. In the free-store search it performed fewer LP iterations and more branches. Neither run decided this case, and the native makespan remains in [882,883]. [Paired decision receipt](saturated-drain-decision.json)

## Reproduce

Use the original native export and the two-row model generated by the [all-horizon study](global-service.md). All formulations retain the original variables and objective. The diagnostic builds two feasibility queries with the same four terminal stores fixed in both arms. The zero-slack probe compares the pooled model against the definition of `Q` alone. At `Q = 1`, one terminal mode is also shifted; the comparison tests the pooled constraint against the 96 individual bounds. The separate cross-endpoint query fixes 13 actual startup vector issues at `Q = 1` and compares against a model with identical counters.

```sh
study=docs/research/native-proof-strength
export PYTHONPATH=packages/cpsat_lab:.
python -m scripts.build_slot run --slot S --who drain-choices --minutes 6 \
  --purpose 'compare original terminal shift domains' -- \
  python "$study/saturated_drain.py" "$study/native-control.pb.gz" "$scratch/model.pb" --probe --cross --budget 2
python -m pytest -q tests/test_native_saturated_drain.py
```

For the commands above, set `scratch` to the directory containing the generated two-row `model.pb`. A separate paired decision run keeps all original store dates, mode choices, and startup counts free. Both arms fix only the original makespan to 882 and the derived slack to zero. They solve feasibility with one worker, seed zero, and the same deterministic budget. Supply a fresh output directory for any complete original assignment found.

```sh
python -m scripts.build_slot run --slot S --who drain-decision --minutes 25 \
  --purpose 'decide the full 882 zero-slack stratum' -- \
  python "$study/saturated_decision.py" "$study/native-control.pb.gz" "$scratch/model.pb" "$scratch/decision" --budget 16
```
