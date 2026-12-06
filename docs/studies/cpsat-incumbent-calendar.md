# Incumbent compression on the complete native CP-SAT model

The search takes a complete feasible solver hint and reads its active interval
occupancy. It ranks cuts by available issue slots in several window widths.
For each cut it translates the fixed suffix by one cycle, releases operations
near the cut, and releases operations whose translated bounds or inter-window
precedences conflict. The solver rederives scratch, liveness and other auxiliary
values on the original constraints. Any improved assignment uses the original
variable numbering for replay.

A second arm coalesces cumulative resource occupancy. An interval is folded
only when its presence and the necessary timing and demand expressions have
singleton values in the temporary model. Its known demand can be combined with
other fixed intervals into one interval per constant occupancy segment.
Unknown intervals and original interval relationships stay in the model. The
folded and unfolded repairs have the same feasible assignments. The first
32-cycle full-size trial folded 41,360 entries into 102 segments while keeping
364 native operations movable.

The compression scopes are search proposals. An infeasible result certifies
only the temporary domains. The driver can reserve deterministic time for the
whole model with the best available hint. Every full hinted comparison retains
the source objective, graph and variable domains. The fixed-shape benchmark
uses the exact native 884 graph with the complete incumbent assignment and the
verified 880 static lower bound.

## Matched deterministic results

The three resource-calendar fixtures have known optima of 28, 64 and 128.
Each arm used one worker and seed 1. All folded and unfolded runs reached the
known optimum even at the smallest 0.002 deterministic-time checkpoint.
The full hinted runs returned no nonhint witness at the 0.002, 0.02 and 0.12
checkpoints. The planted-interval method described below independently
certifies these three target scores.

| Known target | Initial hint | Unfolded time to target | Folded time to target | Full hinted result at 0.12 |
| ---: | ---: | ---: | ---: | --- |
| 28 | 29 | 0.00000876 | 0.00001293 | UNKNOWN |
| 64 | 66 | 0.00002976 | 0.00003411 | UNKNOWN |
| 128 | 131 | 0.00013772 | 0.00014695 | UNKNOWN |

The extended full hinted runs measured finite times to the same three targets
and their unrestricted proofs. These runs used larger budgets to observe
those endpoints.

| Known target | Full first nonhint score and time | Full time to known target | Full proof time |
| ---: | --- | ---: | ---: |
| 28 | 28 at 0.130739 | 0.130739 | 0.178002 |
| 64 | 65 at 2.611162 | 3.530393 | 4.448569 |
| 128 | 130 at 3.574045 | 6.724609 | 8.182371 |

The native input SHA-256 was
`84c16069832efd2e34dfc0c8e56b6665492ff102740574e724b9f8911061b3a9`.
This is the exact 884 compiler export with 57 static rows and a complete
native hint. Both repair arms used widths 32, 64 and 128 and at most 0.2
configured deterministic units per attempt. The unrestricted control kept
the full hinted makespan optimization. The temporary repairs sought 883.

| Configured dtime | Arm | Consumed dtime | Branches across returned attempts | First branch-bearing checkpoint |
| ---: | --- | ---: | ---: | ---: |
| 0.6 | Full hinted | 0.602660 | 0 | — |
| 0.6 | Unfolded repair | 0.633956 | 5,317 | 0.401415 |
| 0.6 | Folded repair | 0.718447 | 5,317 | 0.401423 |
| 2.0 | Full hinted | 2.052161 | 0 | — |
| 2.0 | Unfolded repair | 2.129955 | 20,491 | 0.401415 |
| 2.0 | Folded repair | 2.000120 | 19,885 | 0.401423 |

OR-Tools can overshoot a deterministic slice. The table lists consumed work
as well as the requested budgets. At the first branch-bearing checkpoint both
repair arms explored 2,320 branches in the same restricted model. Folding
shrunk the interval lists and reached this checkpoint at nearly the same
deterministic time. It took slightly more deterministic work on the three
known-optimum cases. Folding is an opt-in ablation.

All native runs retained the independently verified 884 incumbent. The
counter includes probing and search branches. The reduced cases provide the
measured time to nonhint solutions and known optima on the planted-gap
fixtures. A deeper pair of repairs around the branch-bearing cut at 852
consumed 1.600377 deterministic units and returned UNKNOWN for 883. The
certified full-size range remains 880–884.

The decision record includes all attempts, solver statuses, branch counts,
deterministic stopping points and improved witness events. All 22 retained
reduced assignments were checked against their original model's domains,
precedences and issue capacities. [Decision record](cpsat-incumbent-calendar-results.json)

## Reproduce

Use the complete-hint `static.pb` from the full 884 CP-SAT export. The
published fingerprint identifies the exact input. Run each benchmark
invocation under solver slot S. [Export instructions](https://github.com/jmalicki/anthropic-perf-eval/pull/370)

```sh
uv run python -m scripts.research.cpsat_incumbent_cases artifacts/cases
uv run python scripts/build_slot.py run --slot S --who incumbent-calendar \
  --purpose "native 884 compressed search" --minutes 15 -- \
  uv run python -m scripts.research.cpsat_incumbent_neighborhood "$model" \
    --strategy compress --deterministic-time 2 --slice-time 0.2 --span 32 \
    --full-fraction 0 --target 883 --out artifacts/compress
```

Use `--fold-calendar` for the paired repair ablation and
`--strategy hinted` for the unrestricted control. The native checkpoints are
0.6 and 2 deterministic units. The reduced checkpoints are 0.002, 0.02 and 0.12. The reduced fixtures plant a
saturated feasible schedule and spread its hint with one or more idle cycles.
Their optima equal the capacity floor because the planted schedule satisfies
every precedence and fills each issue resource. The extended full hinted
budgets were 1, 6 and 12 for the 28, 64 and 128 targets respectively. The
deeper native diagnostic used `--seam 852 --span 32 --deterministic-time 1.6
--slice-time 0.8 --full-fraction 0`. Reduced arms use span 8,
one-third of the configured budget per repair and the known optimum as target.

The report preserves each requested and consumed deterministic budget.
Time to a nonhint witness comes from the solver's callback. When a checkpoint
contains branches, its consumed time is an upper bound on when branching began.
A wall-clock backstop leaves the run incomplete at its recorded deterministic
time. Neighborhood infeasibility, search branches and bounds are scoped to each
temporary model.
