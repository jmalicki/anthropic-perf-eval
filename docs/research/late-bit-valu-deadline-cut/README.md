# A VALU deadline clause for the 123-cycle LOAD calendar

At makespan at most 123, the eight LOAD deadlines below cannot all hold
in the open late-bit export.

| LOAD clock | Latest proposed tick |
| --- | ---: |
| `c592` | 37 |
| `c609` | 41 |
| `c626` | 45 |
| `c643` | 49 |
| `c660` | 53 |
| `c677` | 57 |
| `c694` | 60 |
| `c711` | 63 |

Ordinary source clock differences and the makespan cap place 42 compulsory
VALU issues in ticks 3–43. Under all eight deadlines, reverse source paths
place 205 more distinct mandatory VALU issues in that interval. The native
six-issue port offers 246 slots for 247 issues. The checker derives the
obstruction without fixing any alternate or terminal order. The
[receipt](receipt.json.gz) identifies the source intervals and records which
deadlines entail their latest clocks.

The 128 late LOADs in the replayed 129-cycle calendar use ticks 41–106.
Ticks 45 and 50 are empty. The makespan lies 23 ticks after the last late
LOAD. The [123-cycle LOAD window](../late-bit-load-precedence/README.md)
would instead have to use every slot in ticks 37–100. Compacting the
existing LOAD order into that window produces the eight deadlines above.
So a 123-cycle schedule must delay at least one of these LOADs relative to
that compacted order. This disjunction gives a priority conflict for hint
construction. Delaying one of the listed LOADs alone gives no feasibility
guarantee.

## Matched VALU ablation

The [terminal LOAD and FLOW query](../late-bit-flow-mode-price/README.md) was
compared with the same projection plus the native VALU cumulative. Both
used the original 129-cycle hint, one worker, seed zero, linearization level
two, and 1.5 configured deterministic units. Both returned UNKNOWN at the
123-cycle cutoff.

| Retained engine capacities | Deterministic units | Branches | Conflicts |
| --- | ---: | ---: | ---: |
| LOAD and FLOW | 1.501532 | 5,506 | 425 |
| LOAD, FLOW and VALU | 1.500710 | 5,492 | 425 |

The VALU contradiction is for the eight deadlines together. The unrestricted
open lower bound remains 123, and the replayed upper bound remains 129.

## Reproduction

Run from the repository root. The checker verifies the clause without
using a solver. For the optional ablation use a fresh output directory
`OUT`, OR-Tools 9.15.6755, and the
[archived native hint at revision 8a2e7f49](https://github.com/jmalicki/anthropic-perf-eval/commit/8a2e7f49c5735106bbaf949d5627507c6416c9af).
The exported ablation is checked against the measured model hash.

```sh
study=docs/research/late-bit-valu-deadline-cut
python "$study/check.py"
mkdir "$OUT"
git show 8a2e7f49c5735106bbaf949d5627507c6416c9af:docs/research/native-calendar-hints/assignments.json.gz \
  > "$OUT/hints.json.gz"
python "$study/check.py" --hint-archive "$OUT/hints.json.gz" \
  --export-valu-ablation "$OUT/terminal-with-valu.pb"
PYTHONPATH=packages/cpsat_lab:. python -m scripts.build_slot run --slot S \
  --who late-bit-valu-cutoff --minutes 3 --purpose 'Matched VALU ablation' -- \
  python "$study/solve.py" "$OUT/terminal-with-valu.pb"
```
