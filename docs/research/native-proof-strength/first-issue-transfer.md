# First-issue accounting on the alternate reserve export

At 882 cycles, the three original service rows leave the shift count at [904,915] in either first-instruction mode. Three source-derived conditional rows reduce that interval to [904,914] for the vector arm and [905,915] for the scalar arm. The mode-free interval stays [904,915]. Every other instruction choice and store date remains free in each root comparison. All six probes returned UNKNOWN with zero branches. The alternate source's complete 884-cycle hint satisfies all six service rows. [Matched root receipts and source hashes](first-issue-transfer-receipt.json)

| Root condition | Three-row control | Three additional rows | Deterministic units, control / candidate |
| --- | --- | --- | --- |
| M = 882, first mode free | [904,915] | [904,915] | 0.196496 / 0.198336 |
| M = 882, first mode vector | [904,915] | [904,914] | 0.195711 / 0.195713 |
| M = 882, first mode scalar | [904,915] | [905,915] | 0.195711 / 0.195714 |

With `B` the first mode, `S` the original shift count, and `K` the selected optional vector count, the checker derives

```text
3 M − 2 S     + 2 B ≥   817
9 M −   S − K +   B ≥ 7,018
6 M +   S − K −   B ≥ 6,196
```

At 882 cycles these require `S ≤ 914 + B`, `S + K ≤ 920 + B` and `S ≥ 904 + K + B`. The root comparison measures propagation in the original scheduling model.

## Source structure and service proof

The normal 16-round, batch-256 compiler export for shallow address form `b` at `r3.g0` has SHA-256 `c1914ff723e6f5fee4d7458cd0f09577a02e7b16927b4e0cc3b05238b8fcb78a`. The source-derived startup projection discovers the first mode by counting issue events at clock zero. Exactly one balanced group has eight unit ALU issues under the positive literal and one unit VALU issue under its complement. The checker rejects other compulsory arithmetic groups in that clock hull. On this export the discovered selector is variable 12,027, named `shift_10`. Its actual issue may occur later. [Compiler variant and replay](transfer-service.md)

Three other scalar events occur in the loose tick-zero hull. Their guards do not carry balanced arithmetic demand. The three-row control charges their exact work. The additional conditional rows exclude those operations from both the counted startup service and the counted total demand. The projection still gives them their original guard and charges them to the ALU cumulative capacity when they issue. All optional vector issues remain in the counted work.

The checker proves active counted arithmetic lies within the original makespan, that optional counted work cannot enter the three-tick drain, and that ALU cannot issue in the last tick. It uses the source-relative store-owner proof to cap combined drain work at 64 weighted lanes. Across the two possible ALU ticks, at most 24 scalar issues can contribute. Both conditions apply to the same drain, so taking the maximum of each tested price over these integer counts gives an upper bound on its drain service.

The counted startup maxima are 34 and 42 scalar issues, 82 and 86 units of scalar-plus-four-times-vector work, and 14 and 13 vector issues in the two modes. The corresponding drain maxima from the simpler capacity relaxation are 24, 44 and 8. The separate #581 terminal ancestry checker also accepted this alternate source, finding 32 store owners and 1,024 verified positive paths. [Original first-issue study](https://github.com/jmalicki/anthropic-perf-eval/pull/581)

The startup proof copies the original Boolean encoding into the four-tick threshold projection. It maximizes each price in both values of the discovered selector and checks the maximizing assignment. For each price, all counted work fits in the optimized startup, the proved drain, and the remaining `M−7` ticks. Two branch-specific integer right-hand sides become one affine right-hand side on the existing mode literal. This appends rows to the original optimizer with no new variables.

## Reproduce

Use the [normal compiler export command](transfer-service.md) to produce the alternate source. The study derives both models in memory and writes only a receipt.

```sh
study=docs/research/native-proof-strength
PYTHONPATH=packages/cpsat_lab:. python -m scripts.build_slot run --slot S \
  --who compiler-first-issue-transfer --purpose 'Compare first-instruction service' --minutes 6 -- \
  python "$study/first_issue_transfer.py" "$scratch/model.pb" --budget 2 --root-budget 0.2
```
