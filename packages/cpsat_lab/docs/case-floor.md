# One makespan floor for a choice of programs

Use this projection for a scheduler with a single unconditional exactly-one program choice, guarded precedence arcs and cumulative issue resources. Each case may have its own optional intervals on several resources. The certificate establishes a lower bound for the supplied model's direct integer makespan objective.

```python
from cpsat_lab import apply_case_issue_floor, case_issue_floor

proof = case_issue_floor(source, end=end_index, exactly_one=route_row, cumulatives=port_rows)
candidate_bytes = apply_case_issue_floor(source, proof)
```

The inputs are original protobuf indices. The proof is JSON-serializable and includes the source digest, each signed choice literal, the counted interval indices, start clocks, forward and reverse dates, and the per-case floor. Applying it reloads the source and recomputes the complete certificate. The returned protobuf appends one unconditional linear row and preserves all variables, objective, hints and existing constraints.

## Derivation and scope

For each arm of the exactly-one row, its literal holds and every other listed literal is false. Only precedences and interval guards established by that assignment are available. The issue resources must be unconditional cumulatives with positive constant capacity. The extractor counts guaranteed unit-demand, unshifted, unit-duration intervals whose starts have direct source evidence that the end comes at least one tick later. Multiple demands sharing a start clock contribute at most one job. Other intervals and unsupported timing facts can be omitted safely. The retained nonnegative precedence arcs need not form a DAG. A strongly connected set of counted clocks whose internal arcs all have zero lag (for example `x == y`) has one value under the arm: every arc into or out of one member is applied to all members, and the members are ordered by one chain of zero-lag arcs. Dropping the reverse direction of the chain is a relaxation (the bounds see every member but not that they share one tick). A component with a positive-lag arc inside closes a positive cycle, so that arm has no solution: it is recorded with `positive_cycle` (a closed clock walk) and `floor: null`, and contributes no floor. If every arm has a positive cycle, the projection raises `ValueError`. Clock domains may start below zero. The case shifts all clocks by a common domain lower bound before computing elapsed times.

In topological order, an operation inherits the release bound of each predecessor plus its lag. For each resource, count ancestors required to issue no earlier than a release threshold and at least a chosen lag before the operation. A capacity of *c* needs at least ⌈*n* / *c*⌉ issue dates for *n* such ancestors. Treat the case end as the successor of each counted operation by one tick. Reverse the DAG to obtain the minimum trailing ticks for each operation. Its forward release plus one tick plus its reverse bound is another makespan floor. These computations use the same recurrence as fixed instruction schedules. Every arm supplies its own bound and the unconditional row uses the smallest one. An arm with no proved jobs contributes the end's source-domain lower bound.

The bound applies to the supplied program menu, resource capacities, and model constraints. The companion accepts no user-provided numerical case floors. Replaying a proof against different bytes or changing its reported floor fails verification.

## Controls and measurement

The independent test enumerates calendars for two serial resource stages with negative clock origins and signed choice literals. It also removes one arm's completion evidence and adds an unrelated optional interval. The candidate preserves every original protobuf field and adds exactly one row. [Executable cases](../tests/case_floor_cases.py)

On six exported scheduling models with 39 or 40 program choices, the companion reproduced the independently constructed floor of 22 and exactly the same candidate protobuf in each case. The paid 39-arm model has 3,826 variables and 18,887 source constraints. With OR-Tools 9.15.6755, one worker, seed zero, zero gap limits and one deterministic unit per solve, the source reached incumbent 22 and bound 21 in 1.00000014 deterministic units and 1,016,887 branches. The single additional row proved 22 in 0.00857532 deterministic units with zero branches. The source SHA-256 is `51a36ef26e0210f7d5ff3231729496fa7931b07b1f7c55cdaf6e979d1e6e6d01`. The candidate SHA-256 is `1f6d89f6c48c505eefcdc7ea2a6e09ba9f9d158b8b6041c76d7b017aede6c21f`. These are measurements of the exported models.

## Native packet models with indirect presence and completion

Pass `implied_clocks=True` to enable two additional source deductions per choice. A Boolean clause with all but one literal false requires its remaining literal. An active Boolean conjunction requires each member. For a guarded row, every enforcement literal must already be proved in the same branch. Deductions iterate to closure. A source path of nonnegative lags proves that a unit issue finishes by the end when at least one edge contributes a full tick. The strict edge can occur anywhere on the path. For example, `end >= local_end` and `local_end >= job + 1` suffice when both rows hold in the same arm. Each sibling starts from its own choice assignment. The certificate records the option so replay performs the same deductions. The default uses the direct interval and completion evidence described above.

Five reduced native packet fixtures each export the original representation forced, the alternative forced, and an open model. All 15 have a direct makespan objective and an exactly-one representation choice. The open multiply control has 110 variables and 338 rows. With the four instruction-issue cumulatives, direct completion counts 20 starts in either branch. Following the proved implications counts 42 and 40. Their floors of 12 and 11 match the corresponding forced native optima. Scratch capacity remains in the solved models. The projection excludes scratch live ranges.

| Open fixture | Direct floor | Implied floor | Proven optimum | Direct incumbent / bound at 0.002 DT | Implied incumbent / bound at 0.002 DT |
| --- | ---: | ---: | ---: | --- | --- |
| Signed | 7 | 10 | 11 | 12 / 9 | 12 / 10 |
| Hot | 7 | 10 | 10 | 10 / 10 | 10 / 10 |
| Cold | 5 | 8 | 9 | 10 / 8 | 10 / 8 |
| Observed | 7 | 10 | 11 | 11 / 10 | 11 / 10 |
| Multiply | 7 | 11 | 11 | 12 / 11 | 12 / 11 |

Both inputs to each comparison append one replayed floor row to the same native source. The paired solves use one worker, seed zero, zero gap limits and OR-Tools 9.15.6755. At one deterministic unit all 15 native controls reach the same respective proven optimum in both encodings. The signed open case improves the short-budget bound by one. The other four short-budget comparisons tie, and search effort can increase on individual controls.

### Reproduce the native comparisons

The native fixtures come from the cursor-mask compiler at commit `ff32ccc6`. In a checkout of that commit with the repository's native test build configured, export all 15 models into a fresh directory. Use the same directory for the Python comparison below.

```sh
export CPSAT_EXPORT_MODEL_DIR="$(mktemp -d)"
cargo test --manifest-path scheduler_rs/Cargo.toml --features cpsat --lib matched_cursor_mask_decisions_allocate_and_replay -- --nocapture
```

From the companion checkout, run the following with the project Python. The indices listed below select the five open models in native fixture order. To check all fixed and open models, iterate over `range(15)` and use one deterministic unit.

```sh
PYTHONPATH=packages/cpsat_lab python - <<'PY'
import os
from pathlib import Path
from ortools.sat import cp_model_pb2
from cpsat_lab import apply_case_issue_floor, case_issue_floor, compare_proof_effort

for index in (2, 5, 8, 11, 14):
    source = (Path(os.environ["CPSAT_EXPORT_MODEL_DIR"]) / f"model_{index:03d}.pb").read_bytes()
    model = cp_model_pb2.CpModelProto.FromString(source)
    choice, = [i for i, row in enumerate(model.constraints) if row.HasField("exactly_one")]
    ports = [i for i, row in enumerate(model.constraints)
             if row.HasField("cumulative") and row.name != "cumul_scratch"]
    projected = []
    for implied in (False, True):
        proof = case_issue_floor(source, end=model.objective.vars[0], exactly_one=choice,
                                 cumulatives=ports, implied_clocks=implied)
        projected.append(apply_case_issue_floor(source, proof))
    report = compare_proof_effort(*projected, deterministic_budget=0.002, random_seed=0)
    print(index, *(tuple(report[arm][k] for k in ("incumbent", "best_objective_bound", "deterministic_time"))
                   for arm in ("baseline", "candidate")))
PY
```
