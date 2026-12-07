# One alignment for a child and its continuation

This native packet option uses ordinary full-width tree values and stored descendant pointers. It consumes the two physical fields at different times. The first reload supplies the round's child hash, and the second reload supplies the chosen address two levels below the record. The same first-bit alignment feeds both. The implementation is opt-in and selects bank users per group. [Reference route geometry](https://github.com/jmalicki/anthropic-perf-eval/pull/821) · [Native continuation-only parent](https://github.com/jmalicki/anthropic-perf-eval/pull/823)

## Record and memory effects

Set the existing three payload ports to `[6, 0, 1]` and use a four-word descendant anchor beginning at field 2 with `coupled_child: true`. The first path bit varies fastest in the anchor fields. This lets it select the one-word destination shift for both the child pair and either continuation pair. The second bit gates the alternate continuation view. The register-only fallback reads the same record order with its first and second selectors exchanged.

The child uses the original VLOAD. For each even item, the continuation offers two checked source views at offsets 2 and 4 from that VLOAD. These are distinct physical VLOADs and their entire windows must fit in the Indices lease. Unselected wide lanes still write all eight words. Odd scalar repairs follow those writes. The existing positive WAW effects enforce all overlapping writes, and RAW effects order the reload. The child reload sees its bank before a same-bank continuation can overwrite that bank.

A bank descriptor may also set `child_offset`, a separate restored Values window. With backing separated, a charged vector add translates the first alignment into the continuation bank's address space. This removes the child/continuation memory alias between the two leases. The verifier distributes that constant addition over the two possible addresses with exact 32-bit wrapping. Tests reject partial lease overlap and a record where the child fields do not have the required order. Baseline and forced tapes run with full-width Tree and Values on both header ABIs. Both use the same static packet layout.

## Measured controls

Each solo CP-SAT run got one deterministic unit, one worker and seed zero. The open control is a portfolio across two complete native memory graphs, each with half a deterministic unit. Each portfolio member compiles and solves its own memory-effect graph. Bounds apply only to their respective native graphs. All reported incumbents lower and pass dataflow plus three reference and frame replays per ABI, including inputs chosen to cover all descendant paths.

| Fixture | Original incumbent / bound | Shared bank forced incumbent / bound | Open best incumbent / portfolio bound |
| --- | ---: | ---: | ---: |
| Raw Tree continuation | 373 / 202 | 394 / 201 | 373 / 201 |
| Anchored packet continuation | 621 / 367 | 635 / 366 | 621 / 366 |

The matched native full workload uses explicit D3 and D5 records, 16 rounds, height 10 and batch 256. The fallback uses the same static record as the bank arm. These are greedy compiler outputs with independent child and continuation backing.

| Routed groups | Cycles | Arithmetic lanes | LOAD | FLOW | STORE | Peak scratch |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 0 | 1,018 | 60,771 | 1,941 | 506 | 63 | 1,096 |
| 2 | 1,025 | 60,767 | 1,964 | 533 | 135 | 1,200 |
| 8 | 1,155 | 60,629 | 2,024 | 580 | 351 | 1,197 |

The full-size CP-SAT solo controls requested 0.5 deterministic units each. Both retained their complete model hints and passed the same physical replays.

| Full CP-SAT arm | Incumbent / bound | Deterministic units consumed |
| --- | ---: | ---: |
| Original | 1,030 / 1,013 | 0.501139 |
| Two groups forced | 1,032 / 1,013 | 0.647762 |

The full-size portfolio assigns 0.25 deterministic units to each member. Both graphs reach the deterministic limit during presolve, after 0.275307 and 0.271794 units respectively, before the solver accepts either complete hint. The portfolio returns no incumbent or useful bound.

The all-32 disjoint arm fails this greedy allocation at 3,778 live words against 1,536. With same backing on the simpler full D5 control, two groups are already too large for its tested greedy allocation. Those are measured allocator failures for the specified calendars. The reduced controls retain feasible physical bank schedules.

The views are the first measured bottleneck. Each route adds eight shifted VLOADs and two bank reloads before the next hash. Transplanted onto the exact #828 workload while preserving its 1,632 existing early LOADs and 21-tick tail, this would require 1,952 LOADs through the same deadline. The resulting isolated LOAD floor is 997 cycles, before any other new loads. Even eliminating every shifted view would leave the two-reload deadline studied there. The full controls above are different native graphs, and this calculation does not assign their lower bounds. [LOAD deadline study](https://github.com/jmalicki/anthropic-perf-eval/pull/828)

## Reproduce

Use a native extension built from this branch. Run solver commands in the project solver slot. The directory argument receives the placed SSA and the driver prints engine counts and a tape hash.

```sh
study=docs/research/coupled-child-continuation/measure.py
python "$study" raw original "$OUT/original" --deterministic 1
python "$study" raw forced "$OUT/forced" --deterministic 1
python "$study" raw open "$OUT/open" --deterministic 1
python "$study" anchored open "$OUT/anchored-open" --deterministic 1
python "$study" full-packets original "$OUT/full-original" --separate
python "$study" full-packets forced "$OUT/full-two" --routed 2 --separate
python "$study" full-packets forced "$OUT/full-eight" --routed 8 --separate
python "$study" full-packets original "$OUT/cp-full-original" --separate --deterministic 0.5
python "$study" full-packets forced "$OUT/cp-full-forced" --routed 2 --separate --deterministic 0.5
python "$study" full-packets open "$OUT/cp-full-open" --routed 2 --separate --deterministic 0.5
```
