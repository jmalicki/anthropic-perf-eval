# Interval buckets for fixed-tape retiming

The bucket model tests whether a compiled kernel can be retimed into a specified horizon while preserving its instruction encodings, scratch addresses, and lifted minimum-lag edges. The CLI lifts scratch and memory dependencies from the physical tape under both the seven-word and eight-word header layouts. Optional advance and delay limits apply relative to each operation's original issue tick. An omitted limit leaves movement in that direction bounded only by the horizon and implied dependencies.

```sh
uv run python -m scripts.research.retiming_buckets guarded.kernel.json \
  --horizon 883 --advance 2 --delay 1 --endpoints 4 2 \
  --deterministic-time 4 --report bucket-result.json
```

`--endpoints HEAD TAIL` makes the first and last requested ticks individual buckets. The interior is one bucket by default. Use `--interior-width` to limit the size of each interior bucket or set it to 1 for per-tick capacities. Additional cuts strengthen the relaxation when they refine the existing partition.

The report names the source tape and file digests, movement limits, inclusive bucket ends, CP-SAT status, and consumed deterministic time. `infeasible_in_scoped_window` rules out a schedule for that fixed tape, horizon, and movement scope. `feasible_coarse_assignment` includes a zero-based bucket index for each condensed issue group in group order. A multi-tick bucket can fit the pooled total while overrunning an engine at an individual tick. The CLI emits `incomplete` and exits 2 when the solver produces neither an assignment nor an infeasibility result. The wall-clock backstop limits a run when deterministic work alone is insufficient to bound elapsed time.

The optional `--project-valu-shift` mode allows the same-tick scalar encoding of valid binary VALU slots. See the [shift-aware capacity and certificate examples](shift-aware-retiming-proofs.md).

## Formulation

Zero-lag strongly connected components must issue together. The model combines their demands and intersects their time windows. It propagates lower and upper bounds through the condensed dependence DAG. An empty propagated domain rules out the scope before the capacity model is built.

For each group, retain a Boolean `Y(j,t)` for each inclusive end `t` where the group's issue window admits values both at or before and after that end. Earlier and later comparisons are constants. Adjacent retained comparisons are monotone. Projected precedence adds implications between retained comparisons by following the minimum lags through the graph, including paths whose intermediate comparisons were omitted. For a fixed source cutoff and target group, the earliest implied retained target suffices because monotonicity forces all later comparisons for that group.

The indicator that group `j` issues in bucket `(s,t]` is exactly `Y(j,t) - Y(j,s)`. Each resource row sums these indicators weighted by per-group demand and caps the total at the bucket width times the engine's issue capacity. Every legal retiming satisfies the projected implications and pooled rows. With unit buckets, the retained comparisons and propagated bounds enforce every original minimum lag, and each capacity row counts a single tick. The tests compare all unit-bucket assignments with exhaustive enumeration on each of the 64 four-operation DAGs, check that all legal schedules project to a coarse solution, and cover zero-lag co-issue and a coarse solution whose exact windows admit no schedule.

## Guard-4 tape at horizon 883

Generate the 884-tick guarded tape using the [scratch reuse study's reproduction recipe](../studies/retiming-scratch-gap.md). The measured CLI input was `guard-cli.json` with file SHA-256 `3d477fdb30eeb31ef6255573f79376c2900e00b661b7ade0670797236abc424c`. Its 18,320 operations form 18,320 issue groups. The CLI reports the instruction hash with engine keys sorted, `40b1973a29f32c5132eee4af435f1f8cb5012add41dd48304fa3aa806ee22b56`. Compact instruction JSON preserving engine key order gives the scratch study's `18897091f4f9b8635d88543d237dddd11188e4d1e6003ae65ddbd54d003953f9`.

Both runs use OR-Tools 9.15.6755, one worker, a budget of 4 deterministic units, and inclusive bucket ends `[0, 1, 2, 3, 880, 881, 882]`. Repeat the command above with the corresponding advance and delay values.

| Advance | Delay | Scoped bucket result | Booleans | Constraints | Capacity rows | Branches | Deterministic units |
| ---: | ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 2 | 1 | Infeasible | 95 | 121 | 13 | 139 | 0.0002205668 |
| 4 | 2 | Feasible coarse assignment | 191 | 410 | 16 | 1,975 | 0.0054686728 |

The tighter window agrees with the [separately checkable integer price certificate](retiming-price-certificate.md). The wider-window result leaves exact retiming feasibility open at 883. Both runs test the fixed original tape and preserve its issue engines.

## Stopping at an exact retained cutoff

An example explains which implications the calendar emits. Suppose an issue at or before tick 12 requires its producer by tick 10. If the producer has a retained cutoff at 10, the calendar emits that implication. The producer's own cutoff already imposes all earlier dependencies. If the next retained cutoff is 11, the calendar emits the implication to 11 and continues walking the producer's predecessors using the required tick 10. Stopping at 11 could silently admit a later predecessor.

Inductively, every implication in the full projection is either emitted or follows through a retained cutoff that carries the exact bound. Moving along a dependency visits an earlier group in the condensed DAG. The same-group cutoffs form a monotone chain. This preserves the entire Boolean feasible set. It also preserves the LP relaxation because every omitted inequality is implied by a chain of inequalities of the form $x_i \le x_j$. The price checker still builds its own implication graph.

The following matched runs used the physical guarded 884 tape identified above, OR-Tools 9.15.6755, one worker, and a budget of four deterministic units per CP-SAT solve. The baseline was commit `26c3fa32`. Counts include both implications and capacity constraints. A feasible coarse assignment can still violate capacity inside a pooled interval.

| Target | Maximum movement | Unit buckets at head/tail | Constraints, baseline → new | Deterministic units, baseline → new | CP-SAT result for both |
| ---: | --- | --- | ---: | ---: | --- |
| 883 | 2 earlier, 1 later | 7 / 4 | 789 → 580 | 0.003848 → 0.004418 | Infeasible |
| 883 | Unrestricted | 7 / 4 | 6,934 → 3,268 | 0.471428 → 0.109949 | Feasible coarse assignment |
| 883 | Unrestricted | 12 / 8 | 44,774 → 12,677 | 4.001025 → 4.001009 | Unknown |
| 882 | Unrestricted | 12 / 8 | 44,774 → 12,677 | 3.373055 → 0.552661 | Infeasible |
| 883 | Unrestricted | 20 / 16 | 376,556 → 57,540 | 4.195853 → 4.389856 | Unknown, zero branches |

For the unrestricted 20 / 16 model, GLOP reached zero optimal capacity slack with the new implications at a budget of 32 deterministic units. At the same budget the baseline ended with a positive feasible slack and no proof of optimality. Zero slack concerns the continuous relaxation. At target 882 with 12 / 8 buckets, both formulations independently produced the same checked certificate of 5,273 required versus 5,268 available.

To reproduce a row on either revision, run the command at the top of this page with its target and endpoint counts. Omit both movement flags for unrestricted runs. For the LP result, use `scripts.research.discover_retiming_prices` with the same input and scope and `--deterministic-time 32`.
