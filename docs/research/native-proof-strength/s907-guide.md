# Capacity-feasible native S907 guides

Two H882 issue calendars use the same 907 shifts, source choices, 18,376 active source clocks, and 253 fixed startup and drain dates as the [unconditioned startup point](unconditioned-startup.md). Both fit the five native issue capacities and every individual source window. The repair changes 4,227 issue dates and reduces the original active two-clock row violations from 2,508 to 221. It leaves 304 violated signed spans, so the repaired dates cannot extend to a native solution with these dates fixed.

| Check | Initial | Repaired |
| --- | ---: | ---: |
| Violated original two-clock rows | 2,508 | 221 |
| Aggregate original-row lag deficit | 5,052 | 231 |
| Violated compressed signed spans | 3,419 | 304 |
| Aggregate compressed-span lag deficit | 6,287 | 316 |
| Largest deficit in either check | 5 | 3 |
| Minimum radius to signed precedence feasibility | 3 | 3 |

The replay counts 63,810 original active difference rows with two active issue endpoints. The separate projection retains the strongest signed lag between each ordered pair reachable without crossing another active issue, including paths through auxiliary clocks. It finds 98,188 such spans. The report includes directed engine-pair counts and sums of squared lag deficits. The issue and signed calendars leave joint scratch lifetime and the remaining native constraints outside this check. [Archived source-clock dates](s907-guide-dates.json.gz) · [Replay report](s907-guide-report.json)

## Construction and signed comparator

The initial calendar takes priorities from the `advance-542` assignment in [the joint-flow archive](joint-flow-witness.json.gz). For each engine, add middle jobs to a ready list at their source release ticks in the order of reference date and source clock ID. For each slot, find the first deadline from the current tick whose cumulative due-job count exhausts cumulative remaining capacity. If one exists, choose the first ready job due by that deadline. Otherwise choose the first ready job if its reference date has arrived, or leave the slot unused. Assigning a job at tick `t` with deadline `d` uses one unit of remaining capacity for the cumulative deadlines in `[t,d)`. Leaving a slot unused uses one unit for all remaining deadlines.

The repair makes four sweeps over the middle jobs. It ranks jobs by descending incident squared deficit across both lag sets at the start of a sweep, breaking ties by issue date and source clock ID. It tests dates within four ticks of each current date in ascending order. At a target date it considers a vacant slot first, then swaps with each same-engine occupant in clock-ID order. Each move must respect both jobs' windows and the fixed endpoints. The accepted move minimizes, in order, the change in squared compressed lag deficit, compressed violation count, and original-row violation count. A tie keeps the first move, and a move must strictly improve that ordered score. The four sweeps accepted 2,680, 104, 7 and 1 moves.

The signed comparator keeps the same endpoint dates, individual source windows and active source modes. The checker intersects each issue window with its guide date plus or minus three ticks, then closes the signed difference graph and reads its earliest coordinates. At radius two the closure proves an empty hull for each guide. Thus three is minimal for the signed projection, even though these particular nearest calendars overload issue capacity.

| Excess slots in the earliest signed comparator | Initial | Repaired |
| --- | ---: | ---: |
| ALU | 1,387 | 341 |
| VALU | 463 | 183 |
| FLOW | 7 | 18 |
| LOAD | 135 | 70 |
| STORE | 0 | 0 |

Run the static replay from the repository root in the project OR-Tools environment.

```sh
study=docs/research/native-proof-strength
PYTHONPATH=packages/cpsat_lab:. python "$study/s907_guide_replay.py" \
  | diff - "$study/s907-guide-report.json"
```

The checker pins the uncompressed source, original startup point and archive digests. The archive stores only the active issue dates. The original-coordinate vectors used to produce it have uncompressed SHA-256 digests `efc7bb46452e9c8e2ae39457e3d70b211fb4338a0d27f8b4e2b91bccf8d05d52` for the initial calendar and `76ff830c7fbf69986a16326d908d2f3cb685b22fa2daac8002e4037bfc16e205` for the repair.
