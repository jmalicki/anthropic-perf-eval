# Mandatory LOADs strengthen native producer-to-join lags

Sixty-four producer/join pairs in the native compiler export have a three-tick longest path in the audited unconditional difference graph and require at least six ticks once LOAD capacity is included. The checker adds one linear row per pair to the original optimization model. All makespans and instruction choices retain the same feasible schedules. The 883-cycle hint satisfies the augmented source, with twelve of the new rows tight.

## Derivation from original intervals and arcs

For each producer clock P and join clock Q, the scanner searches unguarded original raw-data precedence paths of the shape P → L → X → Q, each edge with lag one. It counts distinct L clocks only when each controls an unconditional interval on the original LOAD cumulative. It checks the original unit demands, the one-tick geometry, and the constant capacity. If the group has N loads, all must issue in the inclusive interval [P+1,Q−2]. At capacity C this interval needs at least ceil(N/C) ticks. Hence Q−P ≥ 2+ceil(N/C). The intermediary clocks may be different for every path.

For the primary pair c7130 and c7771 the complete 883-cycle donor has dates 135 and 141, attaining the inferred lag. Eight mandatory LOAD clocks c7135, c7137, c7139, c7141, c7143, c7145, c7147 and c7149 each lead through the immediately following clock to c7771. For example, source rows 10810, 10811 and 11572 give c7130 → c7135 → c7136 → c7771. The first LOAD is interval 252189 on the source cumulative. The [source certificate](fork-join-source.json) lists the original interval and three original arc row indices for all eight LOADs. If the join were only five ticks after the producer, three LOAD ticks would be available for eight issues, a capacity of six.

There also exists an integer clock assignment at H882 with c7130 = 135 and c7771 = 138, with all 4,434 binary coordinates set to their values in the checked donor. The checker replays every activated signed difference edge and every propagated hull at those dates. All eight LOADs then issue at 136. Thus three ticks suffice for this concrete guarded precedence system, while they overload the actual LOAD engine.

The scanner finds 192 groups containing more than two mandatory LOADs. For each pair it measures the longest existing path between its two clocks using the full unconditional signed-difference graph produced by the native timing extractor, including the unconditional edges from its checked choice-lag extraction. It emits a row only if the group bound exceeds that path. All 64 retained rows increase the lag from three to six. The other 128 pairs already have an equal or stronger path. This graph comparison is a metric of clock propagation; the original resource constraints already imply every emitted row.

The independently regenerated reserve-plan export has the same 192 qualifying groups and 64 strict improvements. Its complete 884-cycle hint passes every augmented row, with thirteen of the new inequalities binding. The three smaller tracked compiler exports have no qualifying groups in this path family. [Reserve certificate](fork-join-reserve.json)

## Propagation with free instruction choices

Signed clock closure on the uncapped source raises earliest dates on 17,696 distinct native issue clocks after adding the 64 inequalities. Capping the original makespan at 882 also lowers 27,321 latest issue dates. These counts cover every original potential issue start, including alternative issue arms. Among the 128 clocks named by the new rows, 96 lower bounds improve without a cutoff and 96 upper bounds improve at H882. No modes, producer dates, or join dates are fixed. [Signed-domain receipt](fork-join-hulls.json)

| Clock closure | Issue lower bounds tightened | Issue upper bounds tightened | Largest lower / upper improvement | Makespan lower bound |
| --- | ---: | ---: | ---: | --- |
| Original makespan domain | 17,696 | 0 | 3 / 0 | 880 → 880 |
| Makespan ≤882 | 17,696 | 27,321 | 3 / 6 | 880 → 880 |

## Native CP-SAT comparison

At the H882 root with all original choices and dates free, the solver reported tighter domains on all 128 affected clocks. Lower limits rose for 96 and upper limits fell for 96. For example, c7130 changed from [117,799] to [117,793]. Both feasibility probes stopped at root with zero branches. [Raw reports, per-clock domains and optimization counters](fork-join-probes.jsonl)

| Common root assumption at makespan ≤882 | Original result | With 64 rows | Original / strengthened deterministic time |
| --- | --- | --- | ---: |
| No further restrictions | UNKNOWN | UNKNOWN, 128 clock domains narrowed | 0.195497 / 0.195516 |
| c7130 = 135 | c7771 ∈ [138,802] | c7771 ∈ [141,799] | 0.190396 / 0.190416 |
| c7771 − c7130 ≤ 5, both dates free | UNKNOWN | INFEASIBLE | 0.195497 / 0.00000013 |

With the original makespan objective, complete native hint, and no cutoff or pair restrictions, both four-deterministic-unit arms returned a feasible 883 schedule and a solver lower bound of 880. Consumption was 4.000378 and 4.001217 deterministic units, respectively. Branches changed from 8,936 to 8,858, LP iterations from 18,437 to 17,693, and integer propagations from 8,056,699 to 6,886,138. Neither arm reported a conflict. The stronger local clock propagation preserved the incumbent and reported objective bound at this budget.

## Reproduce

From the repository root use the project OR-Tools environment.

```sh
study=docs/research/native-proof-strength
PYTHONPATH=packages/cpsat_lab:. python "$study/fork_join.py" | diff - "$study/fork-join-source.json"
PYTHONPATH=packages/cpsat_lab:. python "$study/fork_join.py" --reserve "$reserve" | diff - "$study/fork-join-reserve.json"
```

Adding `--hulls` prints the two signed-domain comparisons after the static source record. The reserve command uses the independently authenticated [compiler export recipe](transfer-service.md). To reproduce the root and uncapped original-objective comparisons, run the primary command with `--measure` under the shared solver slot. Both arms use one worker, seed zero, and four deterministic units per probe. Root probes clear the objective and hint. The final optimization arm retains the complete native hint and original makespan objective.
