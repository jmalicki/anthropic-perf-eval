# Five-tick issue clocks in the full native CP-SAT model

`startup_clock_lowering.py` adds exact events for the first five issue ticks to the full native emission. It accepts the uncompressed SHA-256 `2ba06456f1b1cc7217983e36f183c998bd617aa3e7bc210967681ce3330603a7` of `native-control.pb.gz`. The lowering is opt-in and can export a binary model with the original makespan objective. The source constraints, intervals, store choices, execution modes, and hint values all carry through. The full 883-cycle incumbent, including the seven fixed values omitted from the source hint, independently replays against the original and extended constraints.

At 882 with the first LOAD delayed to tick three or later, the full solver reported the same LOAD domain with and without the 165 shared-clock rows. The default-probing arms exhausted their two-unit deterministic budgets and recorded zero LP iterations. With probing disabled, the matched local and shared arms reached the LP and consumed four deterministic units per arm. Both left the branch open.

## Source clocks and service

A date threshold `d[c,t]` is equivalent to `c ≤ t` on the original integer clock `c`. A resource issue event at tick `t` equals its original interval presence literal conjoined with `d[c,t]` and `¬d[c,t−1]`. The checker reads the original cumulative intervals and demands. Every retained issue is a unit interval with end `c+1`. A difference-bound closure from original precedences proves bounds for constant thresholds and permits the same backward implication clauses used in `prefix.py`. Per-engine capacity at each retained tick follows from the corresponding cumulative. The existing positive and negative mode literals retain their original indices.

The local variant adds the per-tick date upper side and the per-arm total upper and lower sides from the [local issue study](https://github.com/jmalicki/anthropic-perf-eval/pull/590). An issue consumes at most `d[c,t]−d[c,t−1]` of date mass. Over a consecutive block of ticks, the arm's total is at most its presence. When the arm is present, its total is also at least the difference of the block's endpoint thresholds.

The shared variant audits every source arm of each retained multi-mode clock. Thirty families have complementary guards. Three have unguarded one-hot source rows covering all three guards. All arms share the native clock and are included over the same five dates. For each date, exactly one mode can issue at that clock, and the sum of its mode events equals `d[c,t]−d[c,t−1]`. This adds the 165 equalities studied in the [five-tick LP](https://github.com/jmalicki/anthropic-perf-eval/pull/591), using the full model's original clock and modes.

The three channel variants share an independent transfer row. Write `M` for makespan and `K` for the number of selected extra VALU issues among 323 audited selectors. The compulsory arithmetic demand is 52,655 weighted lanes. Each selected extra VALU adds eight lanes and is proved to issue either in the first five ticks or in the middle. The last three ticks can serve at most 64 compulsory lanes by the checked makespan-relative drain bound, and the middle can serve at most `60(M−8)`. Thus if `P` is the prefix service of compulsory and selected extra arithmetic, then

```text
P − 8K + 60M ≥ 52655 − 64 + 60·8 = 53071.
```

At `M=882` this requires `P − 8K ≥ 151`. Both `P` and `K` are expressions over model variables. The row uses workload, the per-tick capacity, and the drain proof. It contains no five-tick LP or CP-SAT optimum, no previously derived LOAD inequality, and no fixed execution mode. Every original schedule extends to the exact event assignments and satisfies each added row.

## Size and root experiment

The 71,133-variable, 345,127-constraint native source receives 1,263 threshold and 1,386 issue Booleans in all three lifted arms. The channel reuses 65 source presence variables, alongside the 323 original selectors used directly in the transfer row.

| Arm | Added variables | Added rows |
| --- | ---: | ---: |
| Native | 0 | 0 |
| Clause channels and service transfer | 2,649 | 11,254 |
| Clause channels, service transfer and local rows | 2,649 | 12,540 |
| Clause channels, service transfer, local rows and shared mass | 2,649 | 12,705 |

The matched full-model query fixes `M=882` and gives the first mandatory LOAD `c1` release 3. All mode and owner choices remain free. The clause, local, and shared variants have identical transfer rows, so local versus shared isolates the 165 conservation rows. The native arm supplies a full-model control. The fixed-makespan query measures whether root processing rules out this branch. The [model census](startup-clock-lowering-census.jsonl) and incumbent replay run without CP-SAT. The solver comparison uses one worker, seed 0, linearization level 2, and two deterministic units per arm.

| Default probing arm | Status | Requested deterministic units | Consumed deterministic units | LP iterations | `c1` domain |
| --- | --- | ---: | ---: | ---: | --- |
| Native | UNKNOWN | 2 | 2.107801 | 0 | [3, 678] |
| Clauses and transfer | UNKNOWN | 2 | 2.001128 | 0 | [3, 678] |
| Local | UNKNOWN | 2 | 2.001471 | 0 | [3, 678] |
| Shared | UNKNOWN | 2 | 2.001386 | 0 | [3, 678] |

All four default-probing runs exhausted the deterministic cap and recorded zero LP iterations. Each reported the same bounds for the first LOAD. [Default-probing receipts](startup-clock-lowering-root.jsonl)

A second matched comparison set `cp_model_probing_level=0` and recorded LP iterations in both arms.

| Probing disabled arm | Status | Requested deterministic units | Consumed deterministic units | LP iterations | `c1` domain |
| --- | --- | ---: | ---: | ---: | --- |
| Local | UNKNOWN | 4 | 4.000981 | 14,687 | [3, 678] |
| Shared | UNKNOWN | 4 | 4.001012 | 14,687 | [3, 678] |

Both arms returned 1,549 branches and four conflicts. The explicit five-tick LP bound of 150 applies to the standalone projection. The full solver's presolve, LP construction, and cuts differ, and the capped full-model comparison shows no consequence from the shared rows at this budget. [Probing-disabled receipts](startup-clock-lowering-root-lp.jsonl)

The size increase comes mostly from representing exact issue dates and the early ancestors that can constrain them. For future native experiments, an exact per-clock formulation could use mandatory date differences directly in capacity rows and eliminate one mode/date event per clock using the conservation equality. This keeps the first-five-tick relaxation while reducing the number of explicitly named events and may lengthen some capacity rows. The smaller alternative would still need a matched full CP-SAT measurement.

## Reproduce

Run from the repository root with the project Python environment and OR-Tools 9.15.6755.

```bash
PYTHONPATH=.:packages/cpsat_lab python docs/research/native-proof-strength/startup_clock_lowering.py
PYTHONPATH=.:packages/cpsat_lab python -m scripts.build_slot run --slot S \
  --who native-startup-clock-lowering --purpose 'Matched full native H882 startup root' --minutes 12 -- \
  python docs/research/native-proof-strength/startup_clock_lowering.py --budget 2
PYTHONPATH=.:packages/cpsat_lab python -m scripts.build_slot run --slot S \
  --who native-startup-clock-root-lp --purpose 'Matched H882 native root LP' --minutes 12 -- \
  python docs/research/native-proof-strength/startup_clock_lowering.py \
  --arm local --arm shared --budget 4 --probing-level 0
PYTHONPATH=.:packages/cpsat_lab python docs/research/native-proof-strength/startup_clock_lowering.py \
  --arm shared --export /tmp/native-clock-shared.pb
```
