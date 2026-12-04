# Exact projection of four native FLOW select pairs

The [source-checked certificate](../cpsat-lab-three-round-core/README.md) identifies four pairs of select clocks in the native three-round, batch-32 model. Each pair has Boolean modes `(x, y)`, issue clocks `a, b`, and the checked implications

```text
a >= 37,  b >= 38,  b >= a + 1 + x
M >= a + 15 + x + y,  M >= b + 14 + y.
```

A zero mode activates its unit FLOW issue; FLOW capacity is one. Here we project exactly this *relaxed four-pair scheduling problem*, retaining the above constraints and FLOW capacity while dropping all other native constraints. Exact projection of this relaxation does not imply an exact projection of the full native model.

## Exact minima

[`projection.py`](projection.py) exhaustively enumerates legal clock choices and non-overlapping FLOW issues for all 256 labeled mode patterns, with horizons from 52 through 58. Every pattern has a witness by 58; any witness remains valid at larger makespans. The 256 minima are distributed as follows. Up to permutation of the four pairs there are 35 pair-type histograms; their minima are recorded in the [receipt](receipt.json).

| Projected minimum | Number of labeled patterns |
| ---: | ---: |
| 54 | 145 |
| 55 | 72 |
| 56 | 30 |
| 57 | 8 |
| 58 | 1 |

Let `n01` and `n10` count pairs of modes `(0,1)` and `(1,0)`, respectively. All 256 exact minima equal

```text
max(52 + max_i(x_i + y_i), 58 - sum_i(x_i + y_i), 52 + n01, 52 + n10).
```

The first two terms are the four pair bounds and aggregate FLOW bound from the prior certificate. The new bounds follow from narrower windows: each `(0,1)` pair requires a FLOW issue in `[37, M-16]`, and each `(1,0)` pair requires one in `[39, M-14]`. Each inclusive window has `M-52` ticks, and the source-checked capacity is one. Thus `M >= 52+n01` and `M >= 52+n10` hold for every original native schedule. The old five inequalities understate the projected minimum for 18 patterns: 16 by one cycle and two by two cycles. No single total mode count distinguishes every case.

[`formulation.py`](formulation.py) preserves the complete native model and adds those seven inequalities. Eight new Booleans uniquely represent the two relevant pair types, with exact Boolean linking rows; where the original hint supplies both modes their unique implied values are appended to the hint. Every original assignment extends uniquely to these indicators. There is no makespan cap; the bounds also allow schedules of 883 cycles and longer. Tests check all 256 mode patterns, the Boolean definitions, and extension of the independently validated 54-cycle assignment.

## Native solver results

CP-SAT Lab used OR-Tools 9.15.6755, one worker, original hints/objectives, a budget of four deterministic units per arm and matched seeds. The `five` and `scalar` model bytes exactly match the earlier relative FLOW study at commit `5d00e105`; their measurements below are carried forward from that receipt. Seven-row and original arms were newly paired. Each reports OPTIMAL 54 unless marked otherwise. [Complete receipt](receipt.json)

| Seed | Original dtime | Five rows dtime | Seven rows dtime | Summed scalar row dtime |
| ---: | ---: | ---: | ---: | ---: |
| 0 | 1.578333 | 4.000025† | 2.540104 | 1.593052 |
| 1 | 1.198168 | 2.368432 | 2.377724 | 3.636695 |
| 2 | 0.610877 | 1.614519 | 1.192954 | 1.981654 |
| 3 | 0.601261 | 1.500739 | 0.991116 | 0.591667 |

† Five rows returned FEASIBLE 55 / bound 54 at its budget. All seven-row runs proved 54 but consumed more deterministic work than their original controls. The new formulation is more informative about the relaxed mode-pattern projection; these results do not establish a general proof-speed benefit.

In root-domain probes, original, five-row and seven-row formulations all reported makespan `[52,322]`; the summed scalar row reported `[54,322]`. These are reported marginal domains under the selected root probe, not exact solution sets. The relational rows' exact projection does not guarantee CP-SAT will infer the same bound at the root.

## Reproduce

The native source SHA-256 is `fcbf5951f3ed721bade7d1a87326ff0f8c95ccbf9fefdb123a0da33dbd24ba34`. Run under the shared solver slot:

```sh
python scripts/build_slot.py run --slot S --who reduced-flow-pattern \
  --purpose 'matched native FLOW projection optimization' --minutes 4 -- \
  env PYTHONPATH=packages/cpsat_lab:. python docs/research/cpsat-lab-flow-pattern/experiment.py --seed 0
```

Repeat for seeds 1, 2 and 3; use `--root` for the paired root-domain probes. The exhaustive projection and structural tests require no solver search: `python -m pytest tests/test_flow_pattern_projection.py -q`.
