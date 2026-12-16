# Searching directly at a certified scheduling floor

On the five-round batch-32 compiler export, CP-SAT reached the proved optimum from the ordinary 134-cycle hint at *both* predeclared seeds within eight deterministic units. The two physically executed schedules each take 79 cycles. On the three-round control, the solver proved 53 issue ticks with and without the extra search objective. The current graded replay executes in 53 cycles. The historical tape took 55 cycles including two pause bundles. [Solver and physical receipts](floor-decision-results.json)

## Method

Compute the strongest mandatory-issue window over all engines in the unchanged source. Use the previously checked optional-instruction span rows to search for a schedule at that makespan. Leave all source issue clocks, scratch constraints and implementation choices in place. The first search objective minimizes the number of physical instruction-presence bits that differ from the compiler hint. Stop at the first feasible schedule. The matched control uses the same cutoff, rows, source hint and stopping condition, with a pure feasibility objective. A changed categorical instruction can flip two bits, and a shared setup can add another. The distance guides search; the recorded distances are feasible values. [Mode guard audit](fixed-implementation-retiming.md) · [Optional spans](optional-windows.md)

An infeasibility proof for a target raises the makespan floor by one, since every source schedule at or below the target would satisfy the query. An unresolved query leaves the floor intact. When a schedule meets the current floor, validate every original constraint, restore the original makespan objective, and send the discovered assignment and certified floor to CP-SAT for verification. Both seeds and both search objectives share the same total allowance of eight deterministic units **per arm**, including all target queries and final verification. The input program, seed, ordinary hint, and CP-SAT parameters match within each comparison. Static proof construction and physical replay are recorded separately from the optimization budget.

| Graph and seed | Pure feasibility, incumbent / bound | Prefer original encodings, incumbent / bound | Deterministic units with preference |
| --- | ---: | ---: | ---: |
| Five rounds, batch 32, seed 0 | 134 / 79 | **79 / 79** | 5.313976 |
| Five rounds, batch 32, seed 1 | 134 / 79 | **79 / 79** | 7.127777 |
| Three rounds, batch 16, seed 0 | 53 / 53 | 53 / 53 | 0.281702 |
| Three rounds, batch 16, seed 1 | 53 / 53 | 53 / 53 | 0.281719 |

The five-round floor comes from 32 mandatory LOADs, two ports, an earliest issue of 51 and a minimum lag of 13 to completion. The distance-guided runs changed 33 and 39 mode bits, respectively. CP-SAT reported 8.000023 and 8.000680 deterministic units consumed at the configured eight-unit limit. Both pure feasibility queries returned UNKNOWN, leaving the original 134-cycle schedule as incumbent. Earlier unrestricted staged search proved 79 at seed zero in 3.092584 deterministic units but finished at 134/79 at seed one. The new method trades some work at seed zero for closure at seed one. On the three-round export, every arm ruled out the static floor of 52 before finding a 53-tick schedule. The earlier makespan optimizer solved that graph in about 0.02 deterministic units, substantially less work. [Earlier staged comparison](staged-compiler-proof.md)

The search results above use the archived source protobufs. Physical replay checks the current compiler export against each source. Both five-round exports add only the 79-cycle floor and retain the original kernel hashes. The sorted control adds the 52-cycle floor and relaxes 971 clock domains because the current default drops the greedy + 15 cutoff. All original constraints and assignments survive. The two-cycle change in executed length comes from removing the pause wrappers under graded execution.

The original proof used the restricted domains. On the current sorted export, zero-gap CP-SAT proved **53** both with and without the floor. Both modes took 0.24700124 deterministic units and 2,866 branches with the ordinary hint, or 0.00281823 units and 268 branches with the archived 53-cycle assignment. These checks used OR-Tools 9.15.6755, one worker, seed 0, interleaved randomized search, linearization level 2 and a 16-unit deterministic limit.

Each lowered tape passed the symbolic kernel-to-SSA stored-value check, the reference calculation, and the sampled frame check under two headers and two input seeds. The proof applies to the original compiler graph with its modeled instruction choices; the source floor has to be recomputed when the graph changes. [Exact source-indexed assignments](floor-decision-assignments.json.gz)

## Reproduce

Run from the repository root with OR-Tools 9.15.6755. The replay step requires the matching project native extension. Both output directories must be new.

```sh
export PYTHONPATH=packages/cpsat_lab:.
study=docs/research/native-proof-strength
python -m scripts.build_slot run --slot S --who floor-search --purpose "Matched target searches" --minutes 4 -- \
  python "$study/floor_decision_search.py" new-search
python -m scripts.build_slot run --slot any-build --who floor-lowering --purpose "Physically replay new witnesses" --minutes 2 -- \
  python "$study/floor_decision_replay.py" new-search new-lowering
```

To replay the committed assignments directly, omit the search directory. This compares the complete regenerated physical receipt with the archived one.

```sh
python -m scripts.build_slot run --slot any-build --who archive-replay --purpose "Replay three archived programs" --minutes 2 -- \
  python "$study/floor_decision_replay.py" new-archive-lowering
```
