# Shared D7 displacement and D9 pointer

The D7 read and D9 raw pointer can consume the same two-bit digit. In a row of odd pitch P, let A be the physical D5 window, f and b its next two mirrored branch bits, and q = 2f+b. The descriptor supplies an odd signed stride t and d, the displacement of the RR window relative to A. Every D7 start must equal A+d+tq on its path. Rust verifies all four starts, the 15 distinct fields, read widths and the physical extent.

For d ≠ 0 the emitter saves x = d+tq and reads at A+x. The D9 rebase needs −4q, so its coefficient of x is −4/t modulo 2³² and its base includes 4d/t. With d = 0 it saves q and forms the D7 address directly with a single FMA. Either D9 form consumes the saved value from the same group and traversal. Two additional mirrored bits select the D9 suffix. The narrow form uses one FLOW bias select and a final FMA. The wide form precomputes four biases, selects the correct one with three FLOW instructions and eliminates that final FMA. All descriptor bounds and coefficients are recomputed by the native compiler.

The proposal stage prices the two real readouts, both packet transposes, D7 and D9 arithmetic, memory ports and FLOW against the measured 894 fused reference. A schedule-informed option also places the two additional FLOW instructions per chosen group against free slots in a narrow control, after their predicate producers. It allows deadline displacement and uses its cost in ranking. Actual replay reschedules every instruction. The proposal's cycle estimate is an objective for ranking layouts. Startup constants and exact scheduling are determined by replay.

| Full-kernel experiment | Cycles | Arithmetic lanes | LOAD | STORE | FLOW | Scratch |
|---|---:|---:|---:|---:|---:|---:|
| Preceding signed layout | 894 | 53,255 | 1,658 | 95 | 844 | 1,237 |
| Joint narrow control, parent at 12 | 890 | 53,008 | 1,659 | 95 | 844 | 1,288 |
| Joint narrow, parent at 0 | 889 | 53,000 | 1,658 | 95 | 844 | 1,296 |
| Eight early-first suffixes, parent at 0 | 889 | 52,956 | 1,660 | 95 | 860 | 1,288 |
| Timing-ranked group 4, parent at 12 | 890 | 53,020 | 1,661 | 95 | 846 | 1,256 |
| All 32 suffixes, parent at 0 | 948 | 52,756 | 1,659 | 95 | 908 | 1,210 |
| Separate D5/D7 884 incumbent | 884 | 52,674 | 1,656 | 95 | 860 | 1,235 |

The aggregate CP model favored 18 paired suffixes, estimating 881 cycles and 880 FLOW. Actual late-first schedules ranged from 898 to 900 cycles across four distinct descriptors. For the first layout, putting the early bit first gave 897. The timing model instead selected group 4, and the two returned layouts measured 890. The 884 incumbent remains faster. The best fused joint row saves 299 arithmetic lanes and five cycles relative to the preceding 894 implementation.

Under a build slot, run `python -m scripts.research.signed_packet_layouts measure --input docs/studies/joint-packet-layout-replay.json --directory runs` to reproduce the narrow control, eight-site witness and timing-selected witness. Verify the chosen tape independently with `sh scripts/check_upstream.sh --strict --kernel runs/layout-1.kernel.json`. Each measured native tape passed two-layout sample replay and the physical dataflow check.

Under slot S, run `python -m scripts.research.signed_packet_layouts propose --joint --limit 4 --dtime 10 --output aggregate.json`. To select individual groups using predicate readiness, add `--timing-seed runs/layout-0.ssa.json`. An eight-deterministic-unit budget was sufficient for both stages in this study. The normal compiler and default plan are unaffected.

Strict frozen grading and its independent informational frame check passed for the eight-site 889 tape. The Boolean-coordinate verifier subsequently proved the 889 output values and all protected memory equal to the 884 incumbent for every valid input, on both header layouts. Both proofs used zero SMT queries. [Verifier and regression](https://github.com/jmalicki/anthropic-perf-eval/pull/376)
