# How CP-SAT moves away from a native schedule

Four native greedy schedules take 922, 886, 885 and 884 cycles on the same full
compiler graph. They give CP-SAT a known-reachable improvement from each of the
first three starts. This lets us measure the cost to accept a starting schedule,
begin branching, and improve it. A better starting hint alone says little about
search after the first solution.

## Controlled inputs

At compiler commit `188b1f3e`, use the graded 884 plan and change only the
number of greedy justification passes (0, 1, 3, 10 respectively). The four raw
exports each have 71,148 variables and 376,355 constraints. Removing the hint
produces byte-identical protos with SHA-256
`113506e511db9dcf31e2acb30387295a9c3c86fd2cc114890bb5113eed60ebef`.
Singletons supply the seven values omitted from the hints. All four complete
assignments fit their original model.

These measurements use OR-Tools 9.15.6755 with one interleaved worker and seed 1.
All budgets and first-incumbent times below use solver-reported deterministic time.
CP-SAT can go slightly over budget finishing its current operation.

| 922-cycle start | Probing level | Budget | First 922 | Consumed | Branches | Final objective / bound |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| Original model | 2 | 2 | 1.381764 | 2.016866 | 8,234 | 922 / 878 |
| Original model | 0 | 2 | 0.363004 | 2.001076 | 1,006 | 922 / 878 |
| Fix issue modes, keep capacities | 2 | 2 | 0.902786 | 2.000295 | 981 | 922 / 891 |
| Fix modes and incumbent issue orders | 2 | 2 | none | 2.007994 | 0 | UNKNOWN |
| Same ordered model | 0 | 2 | 0.030595 | 0.030595 | 0 | OPTIMAL 922 within these orders |
| Restore capacities and release one critical order | 0 | 2 | 0.030766 | 0.066221 | 0 | OPTIMAL 922 in this neighborhood |
| Restore capacities and release all 16,741 critical orders | 0 | 3 | 0.029096 | 3.000617 | 1,839 | 922 / 891 |

On the unrestricted model, disabling probing accepts the hint earlier. Default
probing reaches more branches by the same budget. Both finish with the same
incumbent and bound. Changing selected implementations is essential to reach
884 from the 922 start because its fixed-mode lower bound is already 891.

## What a change of issue order buys

The temporary neighborhood fixes the presence of issuing intervals to their
incumbent modes. Within each engine it assigns issues to tracks in issue-time
order, taking the earliest free track and breaking ties by track index. Each
track supplies consecutive end-before-start constraints. Absolute times remain
free. With all orders enforced these constraints imply engine capacity. Every
experiment that releases orders retains the original cumulative constraints.

A one-cycle target picks out paths whose implied times exceed the target. Give
each extra order edge on those paths unit cut capacity. Give original temporal
edges and lower bounds a capacity larger than the total number of extra edges.
A minimum cut then identifies the smallest number of removable orders that
interrupt every critical timing path. Actual capacities, optional modes,
and the rest of the native constraints still determine feasibility.

| Start | Ordered temporal floor | Released edges in one minimum cut | New temporal floor | CP-SAT exact neighborhood decision |
| ---: | ---: | ---: | ---: | --- |
| 922 | 922 | 1 | 921 | 921 infeasible |
| 886 | 886 | 1 | 885 | Timing relaxation only |
| 885 | 885 | 13 | 884 | Timing relaxation only |
| 884 | 884 | 14 | 883 | 883 infeasible |

At 922 the construction adds 17,854 order edges. Of those, 16,741 lie on a
critical path. The one-edge cut releases two successive FLOW issues at cycles
910 and 911. For the 922 and 884 starts CP-SAT closes the target decision in
presolve at 0 reported deterministic units after domain propagation. Both
proofs apply only with the remaining orders and issue modes fixed.

The propagated domains expose the physical conflicts directly. The 921
decision forces two mandatory FLOW operations (`c11638`, `c11643`) to cycle
910 on a one-slot engine. In the 883 decision those same operations collide at
872. The six-slot VALU engine has eight forced issues at cycle 869 and seven
at 871. Three stores need two slots at cycle 882. Breaking a longest timing path can simply move its
operations into an already full cycle. A repair needs to free the operations
that force those times, or change an available implementation elsewhere.

The native 886-, 885- and 884-cycle schedules independently demonstrate that
921 is reachable on the original graph. The 883 decision remains open there.

## Equivalent temporal propagation

`temporal_domain_closure` can also run on the original unrestricted model.
It folds singleton terms and extracts active unary bounds and two-variable
differences from linear rows. A guard activates a row only if its domain
already forces it true. The hint provides a potential for shortest paths:
for a difference `x[j] ≥ x[i] + lag` and feasible hint `h`, the edge cost
`h[j] - h[i] - lag` is nonnegative. Multi-source Dijkstra propagates the
lower bounds with starting distances `h - lower` and the upper bounds in
reverse with starting distances `upper - h`. Subtracting the former from
the hint and adding the latter recovers implied timestamp bounds, including
in the presence of cycles. Intersecting each original domain interval with
those bounds preserves holes. With an explicit horizon the same reasoning
applies to assignments that satisfy the horizon.

The original 922 model yielded 176,905 temporal edges and tighter domains
for 37,715 variables. Its incumbent time, branches and deterministic work
were identical to the raw model. With track orders, the first presolve
fixpoint fell from 872 passes to 17, again with identical billed work and
search outcome. These measurements support keeping closure as a diagnostic.
The minimum cut gives a small starting neighborhood for testing how to
expand search after CP-SAT detects a resource conflict.

## Reproduce

From a checkout of `188b1f3e` with its matching native extension, choose an
empty scratch directory `OUT` (use an absolute path). Generate the options and
the four model exports under the project's build slot.

```sh
export OUT
python - <<'PY'
import json, os
from pathlib import Path
plan = json.loads(Path("docs/studies/stage1-graded-884-plan.json").read_text())
options = dict(plan["build_options"])
options.update(
    address_forms={f"r3.g{i}": f for i, f in enumerate(plan["incumbent"]["address_encoding"])},
    cpsat_greedy_alap_slack="none", cpsat_symmetry_rows="none", cpsat_lane_model="free",
    asap_alap_tightening="energetic", cpsat_compact_precedence=False, cpsat_makespan_rows="none",
    cpsat_objective="makespan",
)
(Path(os.environ["OUT"]) / "options.json").write_text(json.dumps(options))
PY
for n in 0 1 3 10; do
  CPSAT_EXPORT_MODEL="$OUT/justify-$n.pb" SCHEDULER_EXPORT_ON_ERROR_PATH="$OUT/export-$n.json" \
    python scripts/research/export_point_model.py --options "$OUT/options.json" \
    --plan docs/studies/stage1-graded-884-plan.json --encoding '' \
    --set "greedy_justify=$n" --out "$OUT" --tag "justify-$n"
done
```

From the checkout containing these tools, construct a neighborhood and its
target decision. Run the solver commands under slot S on the shared machine.

```sh
python -m scripts.research.issue_order_repair "$OUT/justify-0.pb" --out "$OUT/ordered.pb"
python -m scripts.research.issue_order_repair "$OUT/justify-0.pb" \
  --release-for 921 --minimum-cut --out "$OUT/cut.pb"
python -m scripts.research.temporal_domain_closure "$OUT/cut.pb" \
  --makespan-limit 921 --out "$OUT/target.pb"
python scripts/research/cpsat_plain.py "$OUT/ordered.pb" --workers 1 --seed 1 \
  --probing-level 0 --dtime 2 --report "$OUT/ordered.json"
python scripts/research/cpsat_plain.py "$OUT/target.pb" --workers 1 --seed 1 \
  --dtime 2 --report "$OUT/target.json"
```

Use `justify-10.pb`, target 883 and a four-unit budget for the incumbent
experiment. Omit `--minimum-cut` to release every over-target order. Use
`--modes-only` for the fixed-mode control. The focused tests include a
three-operation instance where a single release lets CP-SAT improve 3 to 2.
