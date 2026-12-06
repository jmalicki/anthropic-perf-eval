# Discovering and replaying resource bounds across native program choices

This study derives the makespan bound on a native scheduling model by finding resource bottlenecks between ordinary issue clocks. It recovers the existing **123-cycle lower bound** and the higher price of using five or more alternate instructions. The discovery starts from the compiler export and its seven implementation selectors. It does not take the previously identified FLOW pairs, issue IDs, threshold dates or lower bound as inputs. The previous proof provides an independent point of comparison. [Earlier LOAD bound](../late-bit-load-precedence/README.md) · [Earlier FLOW price](../late-bit-flow-mode-price/README.md)

## Why an intermediate bound matters

For an anchor clock `a` and a later clock `b`, suppose `n` distinct compulsory unit issues must execute at or after `a + r` and at or before `b − d`. A resource with capacity `c` needs at least `ceil(n/c)` dates. Therefore `b − a >= r + d + floor((n−1)/c)`. The release and finishing lags can come from program dependencies or from earlier resource proofs.

The generator builds source path distances in each implementation case. For each engine it sweeps pairs of release and finishing thresholds to derive lags between the start or end of the program and candidate issue clocks. It propagates the results over the dependency graph until stable, then extracts only the steps needed for the final bound. All 128 cases stabilize in four passes on this input. [Discovery](discover.py)

The compact proof contains **23 intermediate lags** involving the capacity-one FLOW engine. Independent replay proves all 23 with the seven selectors left open. It then checks one of four terminal windows in each assignment of the seven exactly-one groups. For example, in the all-original case, a qualifying cohort of 127 compulsory LOADs must execute at or after tick 37 and at least 23 ticks before makespan. A two-slot LOAD engine needs at least 64 dates, giving `37 + 63 + 23 = 123`. The full prior proof counted 128 LOADs. Either count requires the same 64 dates. [Certificate](proof.json) · [Source verifier and matched comparison](study.py)

| Alternate implementations selected | Assignments | Certified floor |
| ---: | ---: | ---: |
| 0–4 | 99 | 123 |
| 5 | 21 | 124 |
| 6 | 7 | 126 |
| 7 | 1 | 128 |

The table is represented exactly by two inequalities, `M >= 123` and `M >= 114 + 2k`, where `k` is the number of selected alternates. The driver checks both the Boolean case coverage and the resulting price for every assignment. These bounds cover the seven-choice reduced export with all native issue clocks and implementation decisions free. A feasible 123-cycle calendar remains open. [Replayed 127-cycle incumbent](../native-load-order-repair/README.md)

## Proving the same prices one choice at a time

The two endpoint implementations, all original and all alternate, suffice to *propose* the windows on this input. The checker then drops both assignments, replays all 23 intermediate lags without assumptions, and proves each window on the open source plus each arm of each individual choice. This costs one baseline and 14 single-arm path analyses per window. The six other groups remain free whenever one group is examined. The 128-case table serves as a separate cross-check.

| Window of issue dates | Resource slots | Common issues | Additional issues for selecting one alternate | Implied makespan |
| --- | ---: | ---: | ---: | --- |
| 37 through M − 23 | LOAD, 2 | 127 | 0 | M ≥ 123 |
| 13 through M − 28 | FLOW, 1 | 74 | 2 | M ≥ 114 + 2k |

For FLOW the open-source proof identifies 74 common intervals. Each of the seven alternatives adds two distinct FLOW intervals to that window. Counting the active issues gives `M − 28 − 13 + 1 ≥ 74 + 2k`. This directly proves the coefficient on each program choice. Per-arm support sets are disjoint across groups after assigning ownership. The independent case checker agrees on every mask. Writing the inequalities directly from the per-choice job counts and restoring the comparison hint reproduces the exact model digest used in the price-only solver arm. Other models can have bottlenecks visible only under joint choices, so this cheaper method may recover a weaker bound. [Two-seed proposal](single-proof.json) · [Checked job IDs](single-prices.json) · [Price checker](single_choices.py) · [Library usage](../../../packages/cpsat_lab/docs/resource-lags.md)

## Which facts CP-SAT propagates

All arms use the same verified 127-cycle hint, seed zero, one worker, and linearization level two. Root measurements set OR-Tools' `stop_after_root_propagation`. Its reported branch count includes solver probing. Full measurements allow three deterministic-time units. Every added inequality has been independently replayed against the unmodified export.

| Rows added | Root incumbent / bound | Full incumbent / bound | Branches in full run |
| --- | --- | --- | ---: |
| None | 127 / 116 | 127 / 116 | 7,508 |
| Intermediate lags only | 127 / 116 | 127 / 116 | 6,083 |
| Two makespan inequalities | 127 / 123 | 127 / 123 | 7,580 |
| Both | 127 / 123 | 127 / 123 | 7,617 |

The intermediate lags change search behavior. At the matched budget, CP-SAT still misses the final deduction that requires combining those lags with counts on another engine across a complete implementation choice. Giving it the two checked inequalities reduces its reported gap from eleven to four cycles. The independently justified interval remains [123, 127]. [Model hashes, consumed deterministic work and solver responses](benchmark.json)

## Reproduction

From the repository root with the project Python environment, the first command checks the compact proof using source constraints and CP-SAT Lab. It does not run the solver or load the discovery engine. To regenerate the discovery input for every binary mask, use a shell supporting brace expansion. The final command performs the matched solver measurements.

```sh
study=docs/research/resource-lag-closure
export PYTHONPATH=.:packages/cpsat_lab
python "$study/study.py"
python "$study/single_choices.py" --discover
python "$study/single_choices.py" --crosscheck --export-model /tmp/native-with-choice-prices.pb
python "$study/discover.py" {0..127} > /tmp/resource-lag-cases.jsonl
python "$study/study.py" --compress /tmp/resource-lag-cases.jsonl
python scripts/build_slot.py run --slot S --who resource-lag-study --minutes 5 \
  --purpose 'Compare verified resource bounds in native search' -- \
  python "$study/study.py" --solve --budget 3
```
