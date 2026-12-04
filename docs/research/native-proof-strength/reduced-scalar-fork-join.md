# Conditional scalar fork/join on a reduced compiler export

The native three-round, batch-16 compiler export contains the same two-packet scalar fork/join as the full native model. With both scalar modes selected and a two-tick lag imposed, the added row proves infeasibility at the solver root without an extra makespan cap. The original root leaves the query open. Continuing the original solve proves infeasibility in 0.053291464 deterministic units. At a shared makespan cap of 53, both formulations prove infeasibility at the root. [Full native comparison](https://github.com/jmalicki/anthropic-perf-eval/pull/610)

## Source row

The [archived export](../cpsat-lab-lane-channel/sorted-3r-b16.pb.gz) has 1,488 variables and 5,805 rows. It uses sorted scalar lanes, a 12-slot ALU, and the original compiler's selectable VALU-to-ALU shifts. The [prior reduced study](../cpsat-lab-lane-channel/README.md) measured a different capacity deduction on the same export. The source's complete 63-cycle hint replays with the new row, and the reduced emission's optimum is 53.

The common producer is `c165`. The two options are `shift_167` and `shift_168`, each with eight source unit-demand ALU intervals under its original positive literal. The common consumer boundary is `completion_c169`. The checker follows unconditional source precedences from `c165` to each lane and follows original precedences, enabled by that lane's shift literal where required, through the consumer's lane clocks to its completion. The sorted lane rows can supply a zero-lag link in these paths. The [receipt](reduced-scalar-fork-join.jsonl) identifies every source row used.

Each selected lane occupies one integer tick in `[c165 + 1, completion_c169 − 1]`. One selected packet needs at least one tick. Two selected packets need at least two ticks because 16 issues exceed the capacity of 12. An unconditional original path already implies a lag of two, covering the case with both options off. This proves the following row for every original assignment:

```text
completion_c169 − c165 − shift_167 − shift_168 ≥ 1
```

## Matched decisions

Every query sets both shift selectors to one and keeps every other mode free. The two arms differ by the single certified row. All decision probes use one worker, random seed zero and a requested budget of two deterministic units per arm. The permitted control drops the lag challenge and checks the solver's whole assignment against the source model.

| Query | Original result | Original deterministic units | With row result | With row deterministic units |
| --- | --- | ---: | --- | ---: |
| Lag ≤2, root only, no extra makespan cap | UNKNOWN | 0.001373899 | INFEASIBLE | 0.000000120 |
| Lag ≤2, complete decision, no extra makespan cap | INFEASIBLE | 0.053291464 | INFEASIBLE | 0.000000120 |
| Lag ≤2, root only, makespan ≤53 | INFEASIBLE | 0.000295828 | INFEASIBLE | 0.000000120 |
| Both packets selected, makespan ≤53 | Feasible | 0.004565784 | Feasible | 0.004400657 |

The original complete unrestricted-horizon challenge used 7,130 branches, 84 conflicts, and 118 LP iterations. The added row used zero of each. Both allowed controls replay full 53-cycle assignments with a lag of three. They used 3,113 and 3,150 branches, respectively. The isolated contradiction becomes visible to root processing, while the allowed branch has similar work. The measurement concerns this conditional decision on one export. The compiler experiment in #609 covers mandatory unit jobs. The two-packet row here is checked and applied to the archived native proto. [Mandatory-job compiler lowering](https://github.com/jmalicki/anthropic-perf-eval/pull/609)

## Reproduce

Run from the repository root with OR-Tools 9.15.6755. Omit `--budget` to replay the source proof and hint without invoking CP-SAT.

```sh
PYTHONPATH=.:packages/cpsat_lab python -m scripts.build_slot run --slot S \
  --who reduced-conditional-alu-fork-join --purpose 'Match native scalar fork/join' --minutes 3 -- \
  python docs/research/native-proof-strength/reduced_scalar_fork_join.py --budget 2
```
