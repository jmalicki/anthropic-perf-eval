# A mandatory LOAD window proves the five-round compiler bound

The archived height-4, batch-32, five-round compiler model requires **79 cycles** because 32 mandatory loads share a window with two LOAD slots per tick. The [independently emitted and checked 79-cycle tape](optional-windows.md) attains that bound. The new certificate uses the original export's clock domains, unguarded precedences and LOAD capacity. [Source export and compiler configuration](../cpsat-lab-reduced/README.md)

## Capacity proof

The source cumulative has 53 distinct mandatory LOAD clocks. Of these, `c383`–`c390`, `c393`–`c400`, `c403`–`c410`, and `c413`–`c420` each have a source release of 51. Their successors require each load to start by `M − 13`, where `M` is makespan. For example, the chain from `c383` follows `c391 → c422 → c426 → c430 → c432 → c442 → c444 → c454 → c458 → c459 → c466 → c471 → makespan`, with zero-lag completion clocks between some steps. The checker derives the releases and finish lags from the protobuf, verifies the unconditional capacity-two cumulative and counts distinct mandatory unit intervals. The hint contributes no facts to these deductions.

The inclusive window `[51, M − 13]` must supply 16 issue ticks. At `M = 78` only ticks 51–65 are available, supplying 30 of the 32 necessary slots. The inequality `32 ≤ 2 × (M − 63)` gives `M ≥ 79` directly for the uncapped model. The archived 79-cycle assignment passes exact replay against the original constraints and fills both LOAD slots on each tick from 51 through 66. [Checked cohort and replay histogram](mandatory-issue-window-reduced.json)

The verifier closes the same unguarded source difference graph twice, first in absolute clocks and then in clocks shifted by `M`. Shifting every clock by the same amount preserves differences. The second closure gives a lower bound on `M − clock`. For each candidate pair of release and finish lag, the checker counts the mandatory intervals that fit entirely inside the resulting window and computes the associated makespan floor.

## Unrestricted optimization

Both arms keep the original 3,338 variables, makespan domain 42–478, minimization objective and 134-cycle hint. The candidate appends the single implied constraint `M ≥ 79`. Removing it produces a protobuf equal to the source, including all original domains and constraints. [Matched receipt](mandatory-issue-window-reduced.json)

Both runs used OR-Tools 9.15.6755, one worker, seed zero and eight deterministic units. The untouched source reproduced the [previous baseline counters](optional-pair-reduced-native.json).

| Formulation | Status | Incumbent | Lower bound | Deterministic units | Branches | Conflicts |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Original export | FEASIBLE | 134 | 67 | 8.000095 | 136,748 | 3,846 |
| Original plus mandatory LOAD floor | FEASIBLE | 134 | 79 | 8.000255 | 122,934 | 3,228 |

The constraint raises the reported unrestricted lower bound by 12 cycles. Both runs return the original 134-cycle incumbent. The 79-cycle assignment is used separately to check the certificate and is excluded from both solve hints.

## Reproduce

Run from the repository root in the project's Python environment with OR-Tools 9.15.6755. The first command checks the certificate and archived assignment without a solver. The second repeats the two optimization runs. The default source and assignment digests are pinned by the checker.

```sh
study=docs/research/native-proof-strength
PYTHONPATH=packages/cpsat_lab:. python "$study/mandatory_issue_window.py"
PYTHONPATH=packages/cpsat_lab:. python -m scripts.build_slot run --slot S \
  --who reduced-mandatory-load-window --minutes 4 --purpose 'Compare the implied LOAD floor' -- \
  python "$study/mandatory_issue_window.py" --budget 8
```
