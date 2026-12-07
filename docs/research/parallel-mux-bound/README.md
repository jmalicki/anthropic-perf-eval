# Pricing shared suppliers in an open scheduling model

The repaired 32-site native mux model has a checked 887-cycle assignment. Its unconditional arithmetic and FLOW bounds give **883 cycles**, including every mixed choice of original VSELECT and replacement FMA. Selecting every FMA gives a conditional bound of 885; selecting every original VSELECT gives 884.

| Exact number of replacement FMAs | Proved minimum cycles |
| --- | ---: |
| 0–6 | 884 |
| 7–18 | 883 |
| 19–26 | 884 |
| 27–32 | 885 |

The source has 52,595 lanes of compulsory arithmetic including complementary engine choices. In the first three ticks the compiler can issue at most 75 of those lanes. A separate store-owner calculation bounds retirement at the other end. The resulting capacity inequality is `60M ≥ 52,816 + W`, where `W` counts additional, conditionally present lanes proved to issue in ticks 3 through `M−4`. Prefix and suffix service apply separately to this model and capacity. The proof checks horizons through 887 and clips any derived floor at 888, covering larger horizons by the case split.

The first projection charges conditionally present middle-window issues and enforces source-derived FLOW windows on the same Boolean assignment. It allows 882 only for 12 or 13 replacement FMAs. A shared broadcast may provide inputs for up to 32 original arms. For each possible activating arm, the driver follows original Boolean implications and guarded clock inequalities in both directions. Every original arm implies that both shared upper broadcasts execute after startup and before drain. The model charges each broadcast once if any such reader executes. These two issues contribute 16 lanes in both previously unresolved count cases. The lower bound of 883 is exact for this relaxation. A four-cycle gap to the checked assignment remains. Across the source, at most 44 lanes from unbalanced literal costs lie outside the first middle-window test. Every 883 witness mixes implementations and pays 16 of those lanes already. Adding all remaining 28 arithmetic lanes to that projected witness would leave the capacity floor at most 884. Higher certificates therefore need stronger timing or resource interactions.

All alternative and producer literals come from the input protobuf. The search for guarded paths stops after seven edges. Missing paths or partial guard evidence omit that charge. The count labels identify the second alternative of each binary native group. Existing endpoint, FLOW-window and Boolean projection tools retain the other native choices. The reduced control checks all sixteen assignments of a separate four-site, two-resource example against its exact calendar and rejects an interior charge when a required guard is unknown.

The archived model and checked complete assignment can be regenerated with the parallel-mux-full study in PR #879 at commit `d1d10631`. With those files, run from the repository root using its Python environment and solver slot.

```sh
study=docs/research/parallel-mux-bound
python "$study/control.py"
python "$study/profile.py" "$MODEL" profile.json --cap 887
python "$study/compare.py" "$MODEL" "$ASSIGNMENT" comparison.json --budget 2
```

The comparison retains the full checked assignment as a hint, the original pure makespan objective, one worker and seed zero. Its strengthened arm adds one scalar floor row. Both emitted solver assignments are checked independently against every original constraint. The original arm returned 887/879 and the strengthened arm returned 887/883, with 9,206 branches and 2.083958046310225 deterministic time in each arm.
