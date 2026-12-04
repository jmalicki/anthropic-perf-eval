# Optional scalar work between movable clocks

When two vector instructions sharing a producer and consumer both select their scalar alternatives, their sixteen scalar lanes compete for twelve ALU slots. Even with all absolute issue dates free, the two alternatives can require an extra tick between the producer and consumer. CP-SAT Lab looks for this condition using the original optional intervals, cumulative membership and guarded clock differences. The package API requires no compiler-specific names. [Proof and API](../../../packages/cpsat_lab/docs/optional-windows.md)

The five-round, batch-32 compiler instance now has a proved optimum of **79 cycles**. Twenty implied constraints exposed a 79-cycle schedule at seed zero. The compiler emitted and checked the physical tape, and the original uncapped CP-SAT model proved it optimal with that schedule as a hint. The full-size instance remains between 882 and 883 cycles. [Reduced decision and optimization proofs](optional_pair_optimum_receipt.jsonl) · [Physical replay](optional-pair-native-witness/native-79.replay.json)

## How often does it matter?

| Compiler export | Windows with a pair conflict | Pair constraints before screening | Pair constraints left after screening |
| --- | ---: | ---: | ---: |
| Full native | 1,570 | 132,880 | 544 |
| Three rounds, sorted batch 16 | 53 | 155 | 28 |

Each surviving full-size window contains exactly two eight-lane groups. The unguarded source difference graph alone proves at least two ticks between its endpoints, so the extra tick when both groups are selected can be expressed by one affine constraint over original variables. At the 883-cycle source hint, 11 of those rows bind with one group selected and a span of two. Another 10 bind with both selected and a span of three. These counts identify local constraints that could influence search near the incumbent. They do not establish a makespan lower bound. [Four-export census](optional-pair-census.jsonl) · [Unconditional path screen](optional-pair-screen.jsonl)

The full-size window from `c11001` to `completion_c11095` survives the screen. Forcing both scalar modes and a span of at most two at H882 leaves the original solver undecided after 2.042399 deterministic units. The affine row proves infeasibility in 0.00000013 units. On the sorted three-round export the corresponding window is `c165` to `completion_c169`. With no new makespan cap, the original solver proves the short span infeasible in 0.053291464 units and 7,130 branches. The affine row proves it in 0.00000012 units with zero branches. Allowing a span of three admits a replayed 53-cycle schedule with both scalar modes selected. [Full branch experiment](https://github.com/jmalicki/anthropic-perf-eval/pull/610) · [Smaller compiler experiment](https://github.com/jmalicki/anthropic-perf-eval/pull/611)

## Full objective

Every arm starts from the compiler's original objective and hint and the two previously proved global service constraints. The comparison adds either a Boolean for each short span and a conditional capacity constraint, or one affine row per screened pair. All original decisions and issue dates remain free. OR-Tools 9.15.6755 uses one worker and seed zero.

| Formulation | Extra variables | Extra constraints | Incumbent / lower bound | Deterministic units | Branches | LP iterations |
| --- | ---: | ---: | --- | ---: | ---: | ---: |
| Two global constraints | 0 | 0 | 883 / 882 | 4.002853 | 8,928 | 18,592 |
| All 1,570 windows, factored | 1,570 | 4,710 | 883 / 882 | 4.001550 | 8,590 | 0 |
| Screened windows, factored | 544 | 1,632 | 883 / 882 | 4.002053 | 9,946 | 18,225 |
| Screened windows, affine | 0 | 544 | 883 / 882 | 4.000524 | 8,895 | 19,056 |

With all 1,570 windows, CP-SAT completed zero LP iterations at this budget. The compact representation of the 544 screened windows restored LP activity. Both the baseline and the affine formulation reached comparable branch counts. These measurements distinguish search behavior from a change in the objective bound. [Full-window receipts](optional-window-full.jsonl) · [Screened formulation receipts](optional-window-screened.jsonl)

At 32 deterministic units per arm, both optimizations again finished with incumbent 883 and lower bound 882. The affine formulation explored 24,185 branches and recorded one conflict, versus 39,596 branches and 349 conflicts in the baseline. LP iterations rose from 30,397 to 40,424. Both reported the 882 bound before the first solution callback. The first 883-cycle solutions arrived at 1.104646 and 1.117396 deterministic units for baseline and affine, respectively. These results support using the rows as targeted diagnostics. They give no full-size objective improvement to justify enabling them by default. [Longer matched comparison](optional-window-32.jsonl)

## Reduced compiler objective

The sorted batch-16 model starts from a 63-cycle hint. The plain path screen proves the base lag needed for an affine row on 14 retained windows. For the other 14, a separate source calculation bounds both polarities of a mode and keeps the weaker of those two consequences. That proof gives an unconditional lag of at least two in each remaining window. All 28 affine rows therefore preserve every source schedule, including assignments in which neither packet is selected.

With the original makespan objective, both models proved the optimum of 53 cycles. Each used 2,640 branches, 45 conflicts and 56 LP iterations. The baseline used 0.019475869 deterministic units and the 28-row candidate used 0.019887744. The 7,130-branch saving on the forced short-span question did not carry over to the unrestricted proof of optimality. [Reduced free-objective receipt](optional-pair-reduced-sorted.json)

On a separate five-round, batch-32 export, all 20 screened pairs admit affine rows. Starting from the original hint and objective, the unchanged model returned its 134-cycle incumbent at eight deterministic units. With the 20 rows CP-SAT returned a 79-cycle incumbent. Both lower bounds were 67. At seed one with the same budget, both returned 134 with lower bound 67. The incumbent improvement depends on the search seed. The historical 97-cycle physical replay on this export is a separate run with a different formulation and search setup. [Seed zero](optional-pair-reduced-native.json) · [Seed one](optional-pair-five-round-seed1.json) · [Earlier physical replay](../cpsat-lab-reduced/README.md)

A second seed-zero run reproduced the 79-cycle assignment and its deterministic counters. The assignment passes every original domain and constraint. The native compiler regenerated the byte-identical model, imported all 3,338 variable values and emitted a physical tape with 79 bundles and zero pauses. The generator's exact dataflow replay checked final stored words for all inputs. Its reference check and frame-preservation checks also passed. [Assignment receipt](optional-pair-native-witness/receipt.json) · [Native replay](optional-pair-native-witness/native-79.replay.json) · [Emitted kernel](optional-pair-native-witness/native-79.kernel.json.gz)

The 79-cycle tape closes the previously recorded 79–97 interval on this exact reduced export. In the earlier run the original model had one extra constraint, makespan ≤ 133. Its feasible incumbent of 110 and lower bound of 79 rule out any source schedule below 79 because every such schedule would also satisfy the 133 cutoff. The new tape supplies the matching upper bound. [Earlier bound, original-model arm](../cpsat-lab-reduced/decision.json)

Two direct CP-SAT queries confirm the optimum without using the extra ALU constraints. Adding only makespan ≤ 78 to the original model returned INFEASIBLE with zero branches in 0.00000022 deterministic units. Giving the original, uncapped optimization model the 79-cycle hint returned OPTIMAL with bound 79 in 0.761782868 units and 1,215 branches. Both used the earlier study's level-two linearization and probing settings. The cold matched experiment measures discovery, and these two queries establish optimality. [Direct proof receipts](optional_pair_optimum_receipt.jsonl)

## Reproduction

From the repository root, use the project's Python environment with OR-Tools 9.15.6755 installed. The first two commands only scan the source. For a model-identity check, the objective driver accepts `--verify-only`.

```sh
export PYTHONPATH=packages/cpsat_lab:.
study=docs/research/native-proof-strength
python "$study/optional_pair_census.py"
python "$study/optional_pair_screen.py"
python -m scripts.build_slot run --slot S --who optional-windows --purpose 'Native objective comparison' --minutes 15 -- python "$study/optional_pair_objective.py" "$study/native-control.pb.gz" "$study/global-service-certificate.json" --baseline-affine --budget 32
```

The four-unit comparisons use the same objective driver, once with its default arguments and once with `--screened-only`. For the smaller compiler export, `optional_pair_reduced_calibration.py --case sorted --budget 8 --output result.json` writes a fresh report using the original makespan objective.

Run `optional_pair_native_witness.py --replay "$study/optional-pair-native-witness/witness.json.gz"` to check every original constraint. Run the following under the same solver-slot convention to repeat the two direct optimality queries.

```sh
python -m scripts.build_slot run --slot S --who optional-optimum --purpose 'Five-round optimum proof' --minutes 5 -- python "$study/optional_pair_optimum.py"
```
