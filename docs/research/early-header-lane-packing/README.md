# Packing two scalar addresses into the startup VALU calendar

The input is the 881-cycle mixed scalar tape with compact instruction SHA-256
`91a10e39293b4acb1d316d52779723e6e232c846e9c69837196f05d73103d085`.
Its generation uses the startup slot exchange, Boolean VSELECT recovery and
then the mixed-header scalar search. [Startup exchange](https://github.com/jmalicki/anthropic-perf-eval/pull/459),
[VSELECT recovery](https://github.com/jmalicki/anthropic-perf-eval/pull/461),
[mixed-header generation](https://github.com/jmalicki/anthropic-perf-eval/pull/462).

The two right shifts at tick 1 have four live lanes in total. Their eight-word
destinations start at scratch 1520 and 1512. The live lanes are 1, 3 and 4 in
the first destination and lane 3 in the second. Four scalar shifts preserve
those values. Two multiply-adds then use the released VALU slots to compute
addresses that previously needed ALU additions at ticks 20 and 49. The first
address goes into the original tick-20 destination at scratch 1012. The
tick-52 store reads the second address directly from scratch 877. All four
existing early scalar address calculations remain.

The result still runs in 881 cycles. It uses 10,494 ALU, 5,267 VALU, 1,651 LOAD,
858 FLOW and 95 STORE slots. Its compact instruction SHA-256 is
`dbb19d418e9c48e12b6397844bbc703a595187b55f8cf63711cb07d9cdf7fee3`.
Strict frozen grading passed. Exact symbolic replay compares each memory-load
clock and lane address, the final written values, and the write footprint under
both the seven- and eight-word headers. Each replay checks 1,634 memory-load
issues covering 13,065 words and 512 written words. Both headers also pass
sampled VM replay at seeds 123 and 9241.

## Horizon 880

On the changed fixed graph the previous 12/8 integer price requires 2,261,112
against capacity 2,261,253. Conditional probing derives 29 clock bounds.
An 8/6 LP-guided minimum-drift search reaches an overfull pooled calendar in
4.010075 deterministic units. Bucket refinement and local repair consume
19.741276 units total and finish with a dependence-legal clock projection.
The projection keeps 17,948 of 18,365 issue clocks and passes all 159,547
dual-header dependence edges. The projected arithmetic, FLOW and STORE
capacities have nine excess resource-tick rows with weighted excess 64.
Counting each VALU as an indivisible physical slot also exposes overflow at
ticks 3 and 874. The projection uses all 60 arithmetic lanes on each tick from
149 through 779 and only 24 at tick 878.

With a fixed prefix through tick 779, synchronous vector issue, radius 40 and
the proved clock bounds, dependence propagation forces 5,882 arithmetic lanes
into ticks 780 through 877. Those 98 ticks have 5,880 lanes. Matching
checks at other fixed prefixes expose the same two-lane shortage.

| First movable tick | Radius | Forced lanes before tick 878 | Capacity |
| --- | ---: | ---: | ---: |
| 850 | 4 | 1,682 | 1,680 |
| 844 | 6 | 2,042 | 2,040 |
| 832 | 8 | 2,762 | 2,760 |
| 806 | 24 | 4,322 | 4,320 |
| 780 | 40 | 5,882 | 5,880 |

## Reproduce

Save the mixed-scalar output of the linked generation pass as
`mixed-scalar.json`. The receipt replays five instruction row edits. It
exports the verified 881-cycle tape and a separate ordered list of 880-tick
issue clocks, and reports symbolic replay, graph checks and clock overflow.
The exported clocks use source tick order, engine insertion order within an
issue bundle, and the slot list order within each engine.

```sh
uv run python -m scripts.research.early_header_lane_packing mixed-scalar.json \
  --output packed-early-881.json --clocks packed-h880-clocks.json
sh scripts/check_upstream.sh --strict --kernel packed-early-881.json
```
