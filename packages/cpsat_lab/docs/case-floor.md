# One makespan floor for a choice of programs

Use this projection for a scheduler with a single unconditional exactly-one program choice, guarded precedence arcs and cumulative issue resources. Each case may have its own optional intervals on several resources. The certificate establishes a lower bound for the supplied model's direct integer makespan objective.

```python
from cpsat_lab import apply_case_issue_floor, case_issue_floor

proof = case_issue_floor(source, end=end_index, exactly_one=route_row, cumulatives=port_rows)
candidate_bytes = apply_case_issue_floor(source, proof)
```

The inputs are original protobuf indices. The proof is JSON-serializable and includes the source digest, each signed choice literal, the counted interval indices, start clocks, forward and reverse dates, and the per-case floor. Applying it reloads the source and recomputes the complete certificate. The returned protobuf appends one unconditional linear row and preserves all variables, objective, hints and existing constraints.

## Derivation and scope

For each arm of the exactly-one row, its literal holds and every other listed literal is false. Only precedences and interval guards established by that assignment are available. The issue resources must be unconditional cumulatives with positive constant capacity. The extractor counts guaranteed unit-demand, unshifted, unit-duration intervals whose starts have direct source evidence that the end comes at least one tick later. Multiple demands sharing a start clock contribute at most one job. Other intervals and unsupported timing facts can be omitted safely. The retained nonnegative precedence arcs must form a DAG. Clock domains may start below zero. The case shifts all clocks by a common domain lower bound before computing elapsed times.

In topological order, an operation inherits the release bound of each predecessor plus its lag. For each resource, count ancestors required to issue no earlier than a release threshold and at least a chosen lag before the operation. A capacity of *c* needs at least ⌈*n* / *c*⌉ issue dates for *n* such ancestors. Treat the case end as the successor of each counted operation by one tick. Reverse the DAG to obtain the minimum trailing ticks for each operation. Its forward release plus one tick plus its reverse bound is another makespan floor. These computations use the same recurrence as fixed instruction schedules. Every arm supplies its own bound and the unconditional row uses the smallest one. An arm with no proved jobs contributes the end's source-domain lower bound.

The bound applies to the supplied program menu, resource capacities, and model constraints. The companion accepts no user-provided numerical case floors. Replaying a proof against different bytes or changing its reported floor fails verification.

## Controls and measurement

The independent test enumerates calendars for two serial resource stages with negative clock origins and signed choice literals. It also removes one arm's completion evidence and adds an unrelated optional interval. The candidate preserves every original protobuf field and adds exactly one row. [Executable cases](../tests/case_floor_cases.py)

On six exported scheduling models with 39 or 40 program choices, the companion reproduced the independently constructed floor of 22 and exactly the same candidate protobuf in each case. The paid 39-arm model has 3,826 variables and 18,887 source constraints. With OR-Tools 9.15.6755, one worker, seed zero, zero gap limits and one deterministic unit per solve, the source reached incumbent 22 and bound 21 in 1.00000014 deterministic units and 1,016,887 branches. The single additional row proved 22 in 0.00857532 deterministic units with zero branches. The source SHA-256 is `51a36ef26e0210f7d5ff3231729496fa7931b07b1f7c55cdaf6e979d1e6e6d01`. The candidate SHA-256 is `1f6d89f6c48c505eefcdc7ea2a6e09ba9f9d158b8b6041c76d7b017aede6c21f`. These are measurements of the exported models.
