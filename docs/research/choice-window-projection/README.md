# Which timing facts survive instruction selection?

The native seven-round compiler export offers seven independent affine address rewrites. The original solver returned a 134-cycle schedule with a bound of 117 on the raw graph and 116 on the open graph. Both graphs require at least **122 cycles** from the same load-port argument. Exposing the span between the first and last of those loads let CP-SAT raise the open bound to **123** in a matched solve. The [original compiler study](../late-bit-affine-join/) supplies the models and physically replayed assignments.

## The lost deduction

The LOAD cumulative contains 175 compulsory unit jobs at capacity two. In the raw export, ordinary clock differences show that 128 of them start in the inclusive window `[37, M−22]`, where M denotes the original makespan. At M=121 the window has 63 ticks and only 126 slots. The argument therefore gives M ≥ 122.

In the open export, traversing only unconditional edges recovers a resource-window floor of 115. The objective domain already starts at 116. Each of the seven exactly-one rows activates different paths through the affected code. We evaluate the two arms of each row separately, with the other six choices open. For each load, take the weaker release and trailing bound across the arms, then the strongest such facts across rows. The same 128-job window is now visible. Each single-row split alone yields a case floor of 116. The 122 proof comes from joining facts **per load** before counting them on their shared port. This uses 14 cases and preserves every combination of the seven choices. [Projection, proof and independent fixture](../../../packages/cpsat_lab/docs/choice-windows.md)

## Matched native objectives

| Native arm | Baseline incumbent / bound | One implied floor | Actual deterministic units, baseline / floor |
| --- | ---: | ---: | ---: |
| Raw export | 134 / 117 | 134 / 122 | 3.000489 / 3.000293 |
| Offered, original forced | 134 / 116 | 134 / 122 | 3.000691 / 3.000457 |
| Offered, all rewrites forced | none / 116 | none / 122 | 3.008810 / 3.000602 |
| Offered, free choice | 134 / 116 | 134 / 122 | 3.000626 / 3.000553 |

Three deterministic units, one worker, seed zero, and linearization level two apply throughout. Only the floor row changes within each pair. In every arm returning an incumbent, both original-variable assignments match the corresponding archived and replayed assignment exactly. All seven original implementations remain selected in open search. The forced arm reached its budget without an incumbent in either run. The separately recompiled eager arm in [#686](https://github.com/jmalicki/anthropic-perf-eval/pull/686) reached 131 physical cycles on its own export.

## Expose more of the proof to the solver

| Open formulation | Incumbent / bound | Branches | Actual deterministic units |
| --- | ---: | ---: | ---: |
| Baseline | 134 / 116 | 7,484 | 3.000626 |
| Floor alone | 134 / 122 | 8,059 | 3.000553 |
| Floor and individual load windows | 134 / 122 | 7,888 | 3.000512 |
| Individual windows and exact first/last load times, with the span constraint | 134 / 123 | 8,542 | 3.001319 |

The windows arm exposes both endpoint inequalities for each member. The final arm also defines the first and last clocks via the minimum and maximum, then requires `last − first ≥ 63`. Any schedule issuing 128 loads on two ports already satisfies this inequality. The two new clock variables have a unique extension for any fixed input schedule. The analytic floor encoded in every strengthened formulation is still 122. CP-SAT's extra tick in the final arm is a search result. All open assignments on original variables have the same digest. The retained gap is 11 cycles on this reduced export.

## Reproduction

The receipts identify both source models, all chosen rows, the intervals in the certified window, branch counts, assignment hashes and consumed deterministic time. The source models ship in the repository. [Numerical receipts](results.json) · [Physically replayed source assignments](../late-bit-affine-join/assignments.json.gz)

```sh
study=docs/research/choice-window-projection
export PYTHONPATH=packages/cpsat_lab:.
uv run python scripts/build_slot.py run --slot S --who choice-window --minutes 5 \
  --purpose 'Compare projected load-window floors' -- python "$study/compare.py"
uv run python scripts/build_slot.py run --slot S --who choice-span --minutes 3 \
  --purpose 'Compare individual load windows and their span' -- \
  python "$study/compare.py" --arm open --encoding windows --encoding span
```
