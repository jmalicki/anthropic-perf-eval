# Native scratch replay around the S907 guide

A source-coordinate replay at makespan 882 with 907 scalar shifts fits the original scratch cumulative at **1,479 of 1,535 words**. It keeps the guide's original mode values and startup and drain issue dates, and moves each middle issue date by at most three ticks. Every original row outside the engine issue capacities and FLOW disjunction replays. The surviving violations concern ALU, VALU, LOAD, and FLOW issue slots. The three-tick diagnostic does not establish an 882-cycle schedule.

The [source model](native-control.pb.gz) is the archived native emission from the [shallow address compiler study](../factored-shallow-addresses.md). The [S907 guide](scratch-s907-guide.json.gz) is the improved, endpoint-preserving middle calendar developed from the [native startup service point](https://github.com/jmalicki/anthropic-perf-eval/pull/594). The replay binds both input digests. The scratch cumulative contains 11,932 mandatory intervals and 67 guarded intervals. The guarded intervals are inactive in both the 883 incumbent and the tested S907 modes.

## Reconstructing native lifetime coordinates

The [compiler's scratch construction](../../../scheduler_rs/src/cpsat_scheduler/model.rs) emits the actual half-open endpoints used by the cumulative. In this export an ordinary lifetime ends at the last read's cycle on the compressed read/write timeline. The expression offsets in the proto give the exact endpoint convention. The [operation timing definitions](../../../scheduler_rs/src/cpsat_scheduler/op_times.rs) specify the source constraints for first writes, completion, and conditional reads.

The replay evaluates the earliest completion allowed by the issue clock and all lane clocks, including inactive coordinates that the source still references. A shifted destination begins at the latest allowed first write, the earliest scalar lane date. For an unshifted destination the original equality pins the first write to its issue clock. Active guarded equalities determine conditional read ends. Each original maximum gives its value's last read. The interval's own affine expressions then determine its size. The independently replayed 883 incumbent provides an exact control for these definitions.

For the S907 neighborhood the checker substitutes source modes, constants, and the exact shift count into the original linear rows. It propagates signed difference bounds over source variable domains and valid maximum inequalities. It fixes the startup dates before tick 14 and the drain dates from tick 879 on. A radius-two constraint on the remaining issue dates makes that relaxation inconsistent. At radius three the lower-bound assignment supplies issue and auxiliary clock coordinates. After lifetime reconstruction, the checker replays the entire original model against that concrete assignment.

| Point | Malformed scratch intervals | Swept peak | Word-ticks |
| --- | ---: | ---: | ---: |
| Source 883 incumbent | 0 | 1,469 | 1,011,544 |
| Reconstructed 883 incumbent | 0 | 1,469 | 1,011,544 |
| S907 guide with archived auxiliary dates | 6,143 | 1,485 | 1,012,171 |
| S907 guide with reconstructed scratch dates | 11 | 1,503 | 1,029,905 |
| Radius-three lower-bound coordinates before reconstruction | 11,932 | 8,125 | 4,395,337 |
| Reconstructed radius-three point | 0 | 1,479 | 1,003,153 |

Rows with malformed intervals show only the result of sweeping the indicated endpoints. In particular, the raw guide has inconsistent issue precedences, and reconstructing its scratch fields still leaves 11 invalid lifetimes. The radius-three witness satisfies all native interval identities and scratch capacity after reconstruction. The [receipt](scratch-coordinate-replay.json) records every remaining issue-resource violation and the complete witness digest.

## Unavoidable overlap in this neighborhood

For an interval with earliest possible end `L(end)` and latest possible start `U(start)`, every supported assignment holds its demand on `[U(start), L(end))` when the interval is present and the range is nonempty. Summing these parts gives a source-valid lower bound on scratch use at each tick for the fixed S907 modes and radius-three issue box. The peak of this compulsory profile is 1,227 words at tick 462, below the 1,535-word limit. The reconstructed point reaches 1,479 words at that tick. It shows that scratch can coexist with the fixed modes, fixed endpoints, and original timing rows. Repairing the remaining issue overloads still has to preserve scratch feasibility. These measurements support prioritizing that engine repair over adding a new scratch cut for this guide.

## Reproduce

Run from the repository root with the project Python environment. The checker does not invoke a solver.

```sh
PYTHONPATH=.:packages/cpsat_lab python docs/research/native-proof-strength/scratch_coordinate_replay.py
PYTHONPATH=.:packages/cpsat_lab python docs/research/native-proof-strength/scratch_coordinate_replay.py \
  --export /tmp/native-s907-radius-three.json
```
