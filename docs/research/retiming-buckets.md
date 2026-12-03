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

## Counting interchangeable issue cutoffs

With `--count-interchangeable`, CP-SAT uses one integer count for a set of Boolean cutoffs that have identical coefficients in every resource row and identical incoming and outgoing implication neighbors. The option applies after dependence projection. A feasible solution expands into named issue groups in the ordinary output format.

Let a class of size $n$ have $k$ true cutoffs. Its contribution to a resource row with coefficient $a$ is exactly $ak$. If one member of class $C$ implies one member of $D$, equality of the source and target neighborhoods makes every member of $C$ imply every member of $D$. The count model therefore requires $k_D=|D|$ whenever $k_C>0$. Conversely, choose any $k_C$ members of each class. The resulting assignment satisfies every original implication and resource row. This also covers monotone implications between successive cutoffs. The CLI selects the first members in the original enumeration. Additional constraints on named cutoffs would need to enter the equivalence check before grouping.

### Matched full-size measurements

These whole-tape decisions allow each issue to advance one tick or stay at its source tick. Each unit bucket has the original machine capacity, including synchronous binary VALU-to-ALU encoding. Both runs used OR-Tools 9.15.6755, one worker, and the same deterministic budget within each row. The 880 infeasibility proofs apply only to these movement limits. Expanded 881 witnesses were checked against the original group domains, dependencies and resource rows.

| Input instruction digest prefix | Target cycles | Individual variables / constraints | Counted variables / constraints | Individual result and deterministic work | Counted result and deterministic work |
| --- | ---: | ---: | ---: | --- | --- |
| `91a10e39` | 880 | 18,214 / 13,825 | 10,841 / 11,352 | UNKNOWN, 4.000263 | INFEASIBLE, 0.129431 |
| `dbb19d41` | 880 | 18,212 / 13,824 | 10,841 / 11,351 | INFEASIBLE, 3.834834 | INFEASIBLE, 0.129393 |
| `dbb19d41` | 881 | 18,247 / 13,866 | 10,868 / 11,383 | feasible, 1.767487 | feasible, 0.180471 |
| `b7a87c94` (versioned 881 tape) | 880 | 18,223 / 13,827 | 10,852 / 11,353 | INFEASIBLE, 4.063920 | INFEASIBLE, 0.071365 |
| `b7a87c94` (versioned 881 tape) | 881 | 18,258 / 13,869 | 10,879 / 11,385 | feasible, 1.847667 | feasible, 0.136922 |

On the second input the 880 proof consumed 3.4% of the original deterministic work, and finding a feasible 881 assignment consumed 10.2%. At 880 the 10,841 variables include 9,969 class counts plus 872 indicators for nonempty classes with outgoing implications. With unrestricted movement and only 12 head and 8 tail unit buckets on the first input, grouping reduced 3,457 variables to 3,428. Both models exhausted eight deterministic units. With 8 head and 6 tail buckets their variable and constraint counts were identical. [First input compiler](https://github.com/jmalicki/anthropic-perf-eval/pull/462) · [Second input and checked schedule](https://github.com/jmalicki/anthropic-perf-eval/pull/469)

For unit buckets with `--advance 1 --delay 0`, the standalone decision CLI now chooses counts by default. In other scopes it retains individual cutoffs. Both overrides are available in every scope. Low-level callers building additional constraints on named cutoffs retain the individual Boolean API by default.

For a matched pair, supply `--no-count-interchangeable` and `--count-interchangeable` in turn. The first table row used a four-unit budget. The remaining rows used eight. To reproduce the last two rows, decompress [the versioned 881 tape](881-constant-issue/kernel.json.gz) to `$KERNEL_JSON` and set the target to 880 and 881.

```sh
uv run python -m scripts.research.retiming_buckets "$KERNEL_JSON" \
  --horizon 880 --advance 1 --delay 0 --interior-width 1 \
  --project-valu-shift --deterministic-time 8 --count-interchangeable
```

## Counting whole chains of cutoffs

The alternative `--count-chains` matches an issue group's complete inclusive cutoff sequence. The matching key contains the cutoff ticks, every signed capacity coefficient, and the named incoming and outgoing neighbors at each cutoff. This comparison omits only the job's own monotone links. It is deliberately conservative when two structurally similar chains use different named neighbors.

For a chain class with `n` jobs, let `k(t)` be how many issue by the retained cut `t`. Any original Boolean solution gives integer bounds `0 <= k(t) <= n` and nondecreasing counts. Every capacity row depends on those counts because its coefficients are shared at each cutoff. If an external implication runs from one source member to one target member, equality of named outgoing neighborhoods extends it to every source member. Equality of named incoming neighborhoods extends it to every target member. Thus any positive source count forces the entire target count at that edge's cutoff.

For the reverse direction, take one fixed order of jobs in each class and select its first `k(t)` members at cut `t`. Nondecreasing counts make those sets nested, which satisfies every omitted same-job monotonicity link. For every external implication, a selected source has a positive count, so the entire target class is selected. The capacity sums are unchanged. This constructs a named solution with the same class counts, with no assumptions on the sign of a coefficient.

The tests enumerate all count projections and check decoded solutions on the same 64 four-job DAGs at unit and pooled cutoffs. Further examples cover multicut nesting, complete external implications, distinct named neighbors, and empty domains. The original Boolean and per-cut count modes remain available.

The same exact and coarse scopes used OR-Tools 9.15.6755, one worker, and synchronous VALU shift projection. Entries in the table show status and consumed deterministic units. The exact scoped witnesses were expanded and checked against the original group domains, dependencies, and resource rows.

| Input | Target and scope | Budget | Individual | Per-cut counts | Whole-chain counts |
| --- | --- | ---: | --- | --- | --- |
| `91a10e39` | 880, unrestricted coarse 8 / 6 | 4 | Unknown, 4.000052 | Unknown, 4.000049 | Unknown, 4.000049 |
| `91a10e39` | 880, unrestricted coarse 12 / 8 | 8 | Unknown, 8.000066 | Unknown, 8.000091 | Unknown, 8.000138 |
| `91a10e39` | 880, exact, 1 earlier | 4 | Unknown, 4.000263 | Infeasible, 0.129431 | Infeasible, 0.129434 |
| `91a10e39` | 880, exact, 1 earlier / 1 later | 4 | Infeasible, 2.339081 | Infeasible, 2.271311 | Infeasible, 1.346207 |
| `91a10e39` | 880, exact, 2 earlier | 4 | Unknown, 4.012183 | Unknown, 4.000365 | Unknown, 4.000790 |
| `91a10e39` | 880, exact, 2 earlier / 1 later | 4 | Unknown, 4.264706 | Unknown, 4.263295 | Unknown, 4.000734 |
| `dbb19d41` | 881, exact, 1 earlier | 4 | Feasible, 1.767487 | Feasible, 0.180471 | Feasible, 0.180474 |
| `b7a87c94` | 881, exact, 1 earlier | 4 | Feasible, 1.847667 | Feasible, 0.136922 | Feasible, 0.136925 |

The coarse 8 / 6 model drops from 1,743 variables and 5,572 constraints to 1,543 variables and 4,698 constraints, including the indicators for nonempty classes. At 12 / 8, the change relative to individual cutoffs is 3,457 to 3,084 variables and 13,183 to 11,034 constraints. Both coarse decisions still exhaust the prescribed budgets.

The symmetric exact window permits one tick of advance or delay. Whole-chain counts prove infeasibility using 40.7% less deterministic work than per-cut counts, with 25,375 variables and 37,156 constraints versus 36,489 and 51,123. The asymmetric two-tick-advance window remains unresolved in all three models.

In the widest exact window, 54,681 variables and 92,524 constraints become 40,541 variables and 67,489 constraints. The individual and per-cut models exhaust their budgets during presolve, before any branches. Whole-chain counting reaches search but leaves the decision unresolved. In the narrow exact window the two count models finish essentially the same search. Per-cut counting stays the default for the narrow case.

Use the preceding reproduction command with `--count-chains` in place of `--count-interchangeable`. Add `--delay 1` in place of `--delay 0` for the symmetric exact proof. The unrestricted rows omit both movement flags and use `--endpoints 8 6` or `--endpoints 12 8` without `--interior-width`. Use `--no-count-interchangeable` to select Boolean cutoffs.

The `b7a87c94` public control can be decompressed from [the pinned 881 tape](881-constant-issue/kernel.json.gz) before running the CLI.

### Soft LP hints

On the unrestricted `91a10e39` H880 scopes, single-worker GLOP solved the individual cutoff relaxation under a four-unit deterministic budget. The 8 / 6 and 12 / 8 relaxations had 599 and 1,900 numerically fractional cutoffs after 2,298 and 5,964 iterations. GLOP's Python interface reports the iteration counts here. For the CP-SAT run, round each named LP value to a Boolean and hint each count with the sum over its members. These are hints only. No cutoff is fixed and no capacity row or implication is removed.

| Head / tail unit buckets | Individual | Per-cut counts | Whole-chain counts |
| --- | --- | --- | --- |
| 8 / 6 | Unknown, 4.000339 | Unknown, 4.000340 | Unknown, 4.000000 |
| 12 / 8 | Unknown, 8.000073 | Unknown, 8.000093 | Unknown, 8.000203 |

All three formulations exhaust the matched CP-SAT budgets in these two LP-guided runs.
