# Native vector service in the first four ticks

At makespan at most 882, across all source modes, at most 14 compulsory vector issues fit in ticks 0 through 3. Ten later startup ticks have six vector slots each, so ticks 0 through 13 admit at most 74. The native vector service identity from vector_service.py requires the startup vector count plus shifted operations to reach at least 979, plus one for each optional vector issue certified inside the middle. The source has 323 distinct optional vector guards. Their earliest possible release is tick 4 and their latest active deadline is tick 846, so all 256 FMA and all 67 CSE choices fall between the four-tick startup and the three-tick drain. Counting every such issue against this wider middle yields a guarded minimum of 905 shifts plus the total number of FMA and CSE choices. The implication leaves the complete 883 incumbent feasible.

The short-prefix model retains signed precedence projections, recovered choice-dependent clock lags, the complete native Boolean encoding rows and one issue-capacity row per engine per tick. Its objective counts balanced or unconditional vector instructions. Dropping later contention, scratch and other unrepresented rows produces a necessary condition for native feasibility. The recorded maximizing assignment is replayed against every row of this projection. These local assignments need not extend to whole native schedules.

| Width | Best vector count | Solver upper | Deterministic work |
|---:|---:|---:|---:|
| 1 | 1 | 1 | 0.000242 |
| 2 | 5 | 5 | 0.000760 |
| 3 | 9 | 9 | 0.005055 |
| 4 | 14 | 14 | 0.143306 |
| 5 | 20 | 20 | 0.281908 |
| 6 | 26 | 26 | 2.771999 |
| 7 | 31 | 35 | 3.002893 |

Widths 5 and 6 reproduce the width-4 consequence. Width 7 reached its three-unit budget. The width-6 ceiling and the additional six slots independently bound width 7 by 32.

Run vector_startup_bound.py with the pinned native-control.pb.gz, the requested --widths and a deterministic --budget. To compile the single full-model row, pass that source and the pinned width-14 service export to vector_startup_cut.py. It verifies the source digest, recomputes the local optimum, imports the source-checked native vector service row, checks the complete extended 883 assignment, and retains the original makespan objective.

An independent clipped-clock model rejects a minimum of 15 compulsory vector issues at width four. It uses integer issue clocks, optional unit cumulative intervals, tick-bin capacities and three original ternary exact-one constraints. It omits the additional select-lag extraction. CP-SAT proves infeasibility at 0.550494 deterministic units, after 34,747 branches and 381 conflicts. Reproduce this check with startup_clipped.py and flags --horizon 882 --width 4 --target 15 --vector-only --budget 4.

In paired root feasibility probes of the full model with its objective and hint cleared and makespan at most 882, the shift interval narrows from [885, 918] to [905, 918]. Both arms used 0.658840 deterministic units and zero branches. With at most 904 shifts imposed as well, the baseline stopped at the root with status UNKNOWN after 0.658840 units, while the new row proved INFEASIBLE after 0.00000013 units and zero branches. Both probes used a two-unit deterministic budget per arm. The complete 883 assignment replayed on candidate wire 9e8d507e6a06cb30dd68aa58319e07d90bd218199877fe38938c36349ce7a317.
