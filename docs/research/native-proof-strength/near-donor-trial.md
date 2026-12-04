# Matched partial hints on the full native 882-cycle decision

Both arms returned UNKNOWN after 12 requested deterministic units on the same [13-row composite](composite-decision.md). The near-882 S907 hint reduced LP iterations by 13.5%. Neither arm produced an 882-cycle assignment or ruled one out. [Solver receipt](near-donor-receipt.jsonl)

| Soft hint | Consumed deterministic units | Branches | Conflicts | Restarts | Integer propagations | LP iterations | LP cuts |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Replayed S905 at 883 cycles | 12.002372 | 9,424 | 7 | 0 | 8,179,930 | 35,300 | 76 |
| Retimed S907 at 882 cycles | 12.001906 | 9,109 | 7 | 0 | 8,145,358 | 30,538 | 108 |

Both native logs show entry into hint search and regular search. The main task reports 10.81 deterministic units in each run across its phases. These counters show different LP activity under the two hints. The logs do not separate deterministic work by search phase.

The common mask contains 18,351 source clock coordinates active under both donors and 4,434 original Boolean coordinates. It excludes makespan, the aggregate shift counter, and scratch and completion auxiliaries. The values differ at 12,373 coordinates. The driver checks source variable names and domains, verifies that the hints clear back to the same proto, and leaves every original mode, date, and shift decision free. Both runs use OR-Tools 9.15.6755, one worker, seed zero, linearization level 1, and hint conflict limit 1.

The S905 donor passes full original replay. The S907 guide preserves the starting alignment fixture's modes and endpoint clocks, passes the original per-tick capacities of all five engines, and has 221 direct timing conflicts with largest deficit three. It also contains stale completion and scratch auxiliaries. The soft hint uses only named issue clocks and modes from the selected mask. The guide's radius and endpoint choices impose no restrictions on the full decision. [S905 replay](../native-middle-shifts/README.md) · [Alignment fixture and scope](https://github.com/jmalicki/anthropic-perf-eval/pull/594) · [Archived S907 guide](near-donor-s907.json.gz)

## Reproduce

From the repository root in the project's OR-Tools environment, obtain the [source-bound alignment fixture](https://github.com/jmalicki/anthropic-perf-eval/blob/f3d75ad2981bd18ca69166c9e8baf23dca21aff6/docs/research/native-proof-strength/unconditioned-startup-point.json.gz) as `unconditioned-startup-point.json.gz`. Pass its path as `fixture`. The driver reads it to check the S907 guide's modes and endpoint clocks.

```sh
study=docs/research/native-proof-strength
out=$(mktemp -d)
PYTHONPATH=packages/cpsat_lab:. python -m scripts.build_slot run --slot S \
  --who native-near-donor --purpose 'Compare partial hints at 882' --minutes 9 -- \
  python "$study/near_donor_trial.py" "$study/native-control.pb.gz" \
  "$study/composite-rows.json" docs/research/native-middle-shifts/donor-905.json.gz \
  "$study/near-donor-s907.json.gz" "$fixture" "$out"
```
