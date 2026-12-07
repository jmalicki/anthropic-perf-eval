# Closing the gap on the R5–R10 implementation choice

An eight-lane compiler region admits two implementations. CP-SAT found a 99-cycle schedule and proved a lower bound of 70 when both were available. Accounting for resource contention at intermediate joins gave CP-SAT enough information to find and prove 97 from scratch. The original implementation wins. The bounds apply to the two physical graphs, fixed scratch assignment and live-ins in this cut. [Physical model and forced-arm optima](ancestor-packet.md)

| Open model | Best cycles | Proven lower bound | Gap | Consumed deterministic time |
| --- | ---: | ---: | ---: | ---: |
| Original constraints | 99 | 70 | 29 | 0.400000 |
| Conditional bounds from the terminal window alone | 99 | 79 | 20 | 0.400019 |
| One checked, unconditional bound of 97 | 99 | 97 | 2 | 0.400026 |
| Checked conditional bounds of 97 and 99 | 97 | 97 | 0 | 0.089854 |

Every row starts cold with both implementations available, one worker, seed zero and a requested 0.4 deterministic units. The experiment changes only redundant lower-bound constraints. The final row adds two guarded inequalities. Each feasible result was replayed against both machine ABIs on four seeds, checking the entire memory image and the R9 and R10 addresses. The OR-Tools version, consumed work, issue counts, trace digests and replay results are in the [receipt](proof-gap-receipt.json).

## Where the lower bound was lost

A vector consumer waits for every input lane. Eight scalar loads on a two-slot engine require at least four issue dates. Eight scalar selections on a one-slot engine require eight. The last lane's earliest finish constrains the next vector consumer, whose result may release another group of scalar issues. A single dependency path misses the time spent serving the other lanes. Counting one cohort at the final makespan captures only part of the delay.

For each selector, take the common tasks and the selected implementation's tasks. Shortlist every task with at least four immediate predecessors as a possible join, and also the end of the program. Use CP-SAT Lab to discover resource windows between time zero and those clocks. Replay every proposed delay on the original open model under its selector. Propagate the proved delays over ordinary dependencies to the makespan. This yields the following independent bounds before any solve.

| Implementation | Dependencies | Terminal window | Chained joins | Cumulative windows examined for chained joins |
| --- | ---: | ---: | ---: | ---: |
| Original address | 70 | 77 | 97 | 170 |
| Shared ancestor | 72 | 79 | 99 | 290 |

Each proof contains seven intermediate LOAD or FLOW deductions. The address proof includes a LOAD cohort that forces a late join to tick 96. Its final store puts the makespan at 97 or later. The corresponding join on the ancestor path reaches 98. The separate terminal-only control cost another ten resource checks per implementation. These counts measure static analysis outside CP-SAT. The check for a join's fan-in guides discovery. All feasible schedules remain valid regardless of that threshold. [Library algorithm](../../../packages/cpsat_lab/docs/resource-lags.md)

The common floor already proves that a 96-cycle schedule is impossible. The solver still spent its budget with a 99-cycle incumbent. With the two guarded floors, any solution improving on 99 must select the original address implementation. This deduction explains what the stronger formulation makes available. The experiment measures the resulting incumbent and proof without inferring the solver's exact internal decisions.

## Splitting the same budget

An alternative cold strategy gave the original graph up to 0.2 units first. It found and proved 97 in 0.161625. The remaining 0.238375 was requested for the ancestor graph under the strict cutoff of 97. CP-SAT returned UNKNOWN with a bound of 84 and no improving witness. The two calls consumed 0.402122 in total because CP-SAT checks its stop limit periodically. This experiment leaves the combined proof open. The independently established 99-cycle optimum for the ancestor graph required 0.320581 units in its unrestricted forced solve. No forced solution was used to hint any of the open comparisons above.

## Reproduction

Run from the repository root with the project Python environment.

```sh
PYTHONPATH=.:packages/cpsat_lab python -m scripts.build_slot run --slot S \
  --who ancestor-proof-gap --minutes 3 --purpose 'Compare cold choice bounds' -- \
  python docs/research/r7-sibling-carrier/proof_gap.py \
  docs/research/interleaved-pooled-retiming/dual16-887.json.gz
```

The independent two-station workload tests that an ordinary final dependency carries a resource-derived bound through to delivery, that the guard changes the delivery bound, and that an inflated resource claim fails replay. [Independent control](../../../packages/cpsat_lab/tests/resource_lag_cases.py)
