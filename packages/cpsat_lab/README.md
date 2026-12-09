# CP-SAT Lab

CP-SAT Lab compares what two OR-Tools CP-SAT formulations can deduce about the same named decisions. Give it a pair of models, a shared partial assignment, and variables you care about. It reports which values survive presolve or root propagation, where the two formulations differ, and the deterministic effort each arm consumed.

## Try it

With Python 3.10 or newer, run these commands from the directory containing this README. The example provisions its own models. The two output paths should be fresh.

```sh
python -m venv .venv
. .venv/bin/activate
python -m pip install .
python examples/service_capacity.py --export models
cpsat-lab models/baseline.pb models/candidate.pb --project served --details served.json.gz
```

Four jobs each take two hours. Each of two teams has three hours, so each team can serve at most one job. The baseline expresses hours per team. The candidate also states the implied upper bound on the number served. Both admit zero, one, or two jobs. With OR-Tools 9.15.6755 the baseline reports `served ∈ [0, 4]` after presolve. The candidate reports `[0, 2]`. The two removed values identify precisely which deduction the aggregate constraint made visible. [Example model](examples/service_capacity.py)

## Use it from Python

```python
from cpsat_lab import compare_models

result = compare_models(
    "models/baseline.pb",
    "models/candidate.pb",
    project=["served", r"accepted_\d+"],
    fix={"accepted_0": 1},
    stage="root",
    deterministic_budget=8,
)
print(result.report["baseline"]["status"], result.report["candidate"]["status"])
print(result.report.get("between_arms", {}).get("served"))
```

Either input can also be a live `CpModel`, a protobuf `cp_model_pb2.CpModelProto`, or serialized protobuf bytes. `upper={"makespan": 882}`, for example, adds an inclusive cutoff to both inputs if they have a shared variable named `makespan`. Add `retain_domains=True` to inspect the complete intervals or save them with `result.write_details(path)`. The CLI accepts repeated `--project`, `--fix NAME=VALUE` and `--upper NAME=VALUE` options. Run `cpsat-lab --help` for the full list.

Start with an implication you expect the model to discover. Establish that it holds, choose a probe where it matters, and compare the resulting domains. To learn whether the extra deduction speeds up a proof, run a separate matched solve. The [research guide](docs/research.md) walks through that experiment. The [design and report contract](docs/design.md) describes inputs, controls, status handling, and the package boundary.

### Bounds conditioned on a choice count

If a relaxation proves an objective floor at every count of selected alternatives, `count_bound_envelope(floors)` turns those floors into integer linear inequalities. Entry `k` must cover every permitted selection of `k` alternatives. For each returned row add `objective_weight * objective + count_weight * count >= minimum`. The original model can then propagate the prices as choices change. A single row can rule out a whole family of assignments. [Compiler application](../../docs/research/boolean-digit-choice/choice-service.md)

## Diagnose a missing deduction

| Question | Tool | What to inspect |
| --- | --- | --- |
| Do mutually exclusive producers repeat the same guarded edges to many readers? | [Shared result readiness](docs/choice-readiness.md) | Equivalent clock formulations and the active row saving for each complete choice. |
| Does the same deduction appear on both sides of an encoding choice? | [Named probe suites](docs/suites.md) | Per-probe reports, including infeasible and unresolved arms. |
| Did the compiler rename or reorder the decisions I care about? | [Semantic alignment](docs/alignment.md) | An explicit map per model and a digest of each original export. |
| Which timing consequences are hidden inside linear constraints with extra variables? | [Clock lag projection](docs/clock-lags.md) | Original row, signed guards, clock pair and implied minimum delay. |
| Can a suspicious surviving value occur in a complete solution? | [Single-value probe](docs/witness.md) | A projected witness, a proof of infeasibility, or an unresolved result at the budget. |
| What bound follows by canceling terms across linear constraints? | [Weighted linear aggregation](docs/linear-aggregation.md) | The selected row sides, exact sum, combined guards, and rounded integer inequality. |
| Can a fractional point explain a gap in a Boolean projection? | [Explicit Boolean LP](docs/boolean-lp.md) | A static set of LP rows, an exactly checked rational point, and an exact directional bound. |
| Can a hidden group of Booleans be expressed through a small boundary? | [Boolean separator projection](docs/boolean-separator.md) | Touching constraints, outside references, exact boundary masks, and checked hidden extensions. |
| Can two optional groups fit between movable issue dates? | [Optional resource windows](docs/optional-windows.md) | Source resource members and guarded precedence paths proving an extra issue tick. |
| Can all implementations imply a common resource bottleneck through different precedence paths? | [Choice-conditioned timing windows](docs/choice-windows.md) | A source-bound lower bound on the end clock, with the qualifying resource members and choice rows. |
| Which delays on one resource constrain jobs on a second, and what does each implementation choice cost? | [Resource lag discovery and pricing](docs/resource-lags.md) | An ordered proof from source intervals, followed by a disjoint count of jobs per choice. |
| Which mandatory issue clocks can a fixed-arm DAG rule out at a given horizon? | [Endpoint windows](docs/endpoint-windows.md) | Independently replayable endpoint cuts, named overload witnesses, and bounded work counts. |
| Can a window overload be exposed as one capacity row? | [Unit-window cover](docs/window-cover.md) | The selected cumulative members, their presence and window indicators, and the implied capacity row. |
| Which unit-job assignments can reach maximum service under port capacities? | [Capacity matching](docs/capacity-matching.md) | A Hall-deficient job cohort and the choices supported at maximum cardinality. |
| Does exposing the deduction help CP-SAT close the gap? | [Paired proof effort](docs/proof.md) | Equal-budget solves with the original objectives, incumbents, bounds and deterministic effort. |

For the service example, try the following after exporting the models.

```python
from cpsat_lab import compare_proof_effort, probe_value

baseline, candidate = "models/baseline.pb", "models/candidate.pb"
print(probe_value(baseline, "served", 3, deterministic_budget=1)["outcome"])
pair = compare_proof_effort(baseline, candidate, deterministic_budget=1)
for arm in ("baseline", "candidate"):
    print(arm, pair[arm]["status"], pair[arm]["incumbent"], pair[arm]["best_objective_bound"])
```

The baseline left three jobs in its reported domain. The single-value probe proves three jobs impossible, and both original optimization models prove a maximum of two. These measurements answer three different questions about the same formulation.

## Choose among witnessed unit schedules

Each alternative supplies a private unit-resource graph and an executable calendar. The builder checks every witness against the same resource capacities and that arm's start-to-start lags.

```python
from cpsat_lab import UnitAlternative, build_unit_alternatives

sequential = UnitAlternative(("wash", "wash"), ((0, 1, 1),), (0, 1))
parallel = UnitAlternative(("wash", "inspect"), (), (0, 0))
placement = build_unit_alternatives((sequential, parallel), {"wash": 1, "inspect": 1})
# Solve placement.model and read only the selected arm's issue clocks.
```

In the separate-block formulation, each arm's unit capacity and precedence rows stay active on private clocks. Only the selected block's end is constrained by the shared end. An unused arm can use its checked witness, so the same selected calendars and objective values are available as in the guarded interval formulation (`separate_blocks=False`). The common upper horizon is the latest witness end. Precedence-only earliest and trailing lengths provide safe date domains and a common objective floor. Zero-lag ties are supported. Use `precedence_domains=False` to isolate the impact of the precomputed issue domains under the same precedence rows and objective floor.

This builds a model from an independent alternative family. Unlike `case_issue_floor` and `prepare_issue_hint`, it changes the underlying formulation. Callers supply all schedule constraints as resource and lag inputs, establish that the arms implement the same external problem, and must keep extra cross-arm restrictions outside this contract. Both formulations expose the same selected issue clocks for calibration.

## Develop independently

This directory contains the package, build configuration, example, documentation and tests. From a source checkout with the package installed, run `python -m unittest discover -s tests -p '*_cases.py'`. The initial compatibility target is OR-Tools 9.15. The distribution name and version are provisional.

## Prepare a complete scheduling hint

For a single makespan minimization, `prepare_issue_hint(source, objective_limit=target, projection_budget=p, completion_budget=c)` schedules compulsory unit issues first and checks the proposed dates on a private copy of the full model. Optimize the returned `model` with the remaining deterministic budget after subtracting `deterministic_time`. The preparation statuses describe its private models. [Experiment and failure controls](../../docs/research/issue-hint-preparation/README.md)

`prepare_priority_hint(source, cumulatives=resource_row_indices, assume=signed_literals, completion_budget=c)` uses the source hint for relative priority and projects precedence paths through timing variables that consume no selected resource. The selected cumulatives must have constant positive capacities and unit-duration issues on unshifted clocks. Supply any unresolved issue-presence literals through `assume`. The routine completes one proposed calendar against the original constraints. The returned optimizer preserves the input model and only replaces its hint if a complete assignment was found. Charge `report["completion_deterministic_time"]` to the caller's optimizer budget. [Native priority-hint study](../../docs/research/native-calendar-hints/README.md)

The [conditional program floor](docs/case-floor.md) combines guarded per-program issue DAGs across resources and exports one verified makespan row.
