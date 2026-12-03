# Sharing precedence constraints in the native CP-SAT model

A group of native stores can have precisely the same downstream memory readers. For example, on the 16-round reserve graph, 47 source clocks each have the same 130 unconditional lower-bound edges. These include 6,016 memory read-after-write edges and the makespan and maximum-cycle inequalities. A single clock for the latest source can carry the dependence to all of these readers.

The experimental pass groups source variables by their exact set of (target, minimum lag) pairs. It recognizes two-variable, one-sided, unconditional difference constraints in either orientation. All other constraints retain their force. For a group of sources `S`, it replaces each edge `t >= s + lag[t]` by one of the following formulations.

* Each source constrains `ready >= s`, and each target constrains `t >= ready + lag[t]`.
* A maximum equality defines `ready = max(S)`, followed by the same target constraints.

Every original assignment extends by setting `ready` to the latest source. In the opposite direction, every new assignment satisfies every original edge by transitivity, even when the first formulation assigns a later ready time. The helper's domain contains the maximum of every assignment to the source domains, including domains with holes. Source and target clocks, mode choices and the objective retain their original meanings. A complete source hint supplies the extension. The compactor preserves the indices used by cumulative and no-overlap constraints.

## Size and feasibility

The comparison uses the six native exports in the [paired warm-start study](https://github.com/jmalicki/anthropic-perf-eval/pull/475). The default threshold selects a group if replacing its rectangular set of edges saves at least 128 linear rows in the first formulation. Both formulations choose the same groups. The full original-model assignment checker accepted every native starting schedule extended to each formulation, including its memory, physical capacity and scratch constraints.

| Native graph | Starting schedules in cycles | Extra clocks | Original constraints | Constraints after linear factoring | Constraints after maximum factoring |
| --- | --- | ---: | ---: | ---: | ---: |
| R9 linear | 530, 779 | 5 | 200,371 | 192,316 | 192,256 |
| R9 two-hop | 504, 617 | 4 | 223,290 | 199,871 | 199,808 |
| R16 reserve | 883, 901 | 5 | 345,125 | 336,366 | 336,306 |

At R16 the five groups have source/target counts of 47/130, 11/130, 3/258 and two groups of 2/514. Only constraints already present in the source count toward these sets.

## Deterministic presolve

On OR-Tools 9.15.6755, both formulations reduced the deterministic work through completed presolve. The exact maximum saved 2.55% on the reduced two-hop graph and 0.41% on the full reserve graph. On the full graph, it left 273,400 presolved constraints versus the original 282,159. All nine arms accepted their respective complete hint during presolve. These runs stopped before search.

| Graph and starting cycles | Original | Linear frontier | Maximum frontier |
| --- | ---: | ---: | ---: |
| R9 linear, 779 | 0.704761 | 0.696139 | 0.696125 |
| R9 two-hop, 617 | 0.772740 | 0.753044 | 0.753028 |
| R16 reserve, 901 | 1.554661 | 1.548238 | 1.548224 |

In the separate verified 883-cycle assignment the 47-store frontier has no scheduling slack: its last store issues at 103 and its first load at 104. The remaining groups have slack of 27, 6, 2 and 1 cycles.

## Paired search with shared shift counts

The following search compares the original native exports from the [shared shift-count change](https://github.com/jmalicki/anthropic-perf-eval/pull/487) with those same exports after applying the exact-maximum frontier pass from this study. The native inputs already contain the shared shift count; the pair changes only the frontier pass. Both retain their initial complete hints. The table reports makespan incumbent, lower bound, branch count, deterministic time at the first solution callback, and total consumed deterministic time. Every run ended at the deterministic budget; all returned `FEASIBLE`. No improvement to the incumbent or bound was observed.

| Native graph | Frontier pass | Incumbent | Bound | Branches | First solution dtime | Consumed dtime |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| R16 reserve, 901 hint | Off | 901 | 878 | 8,234 | 1.381704 | 2.096753 |
| R16 reserve, 901 hint | Exact maximum | 901 | 878 | 8,234 | 1.375186 | 2.050505 |
| R9 two-hop, 617 hint | Off | 617 | 499 | 5,847 | 0.719885 | 2.000546 |
| R9 two-hop, 617 hint | Exact maximum | 617 | 499 | 5,850 | 0.700173 | 2.000349 |

OR-Tools 9.15.6755 used one worker, randomized interleaved search, linearization and probing level 2, the default random seed, a 2-unit deterministic budget, and a 300-second wall-clock backstop. Actual consumption can exceed the configured deterministic budget; report the response's consumed value. This short paired experiment does not establish a change in solution quality or a general speedup.

The input gzip files were `r16-reserve-synchronous-cpsat.pb.gz` (SHA-256 `bcb21c7cc407cc7e520bf0baf623a585ae6dd9a1dd6fbd76155cdfa79edb1ae9`) and `r9-two-hop-wavefront-cpsat.pb.gz` (SHA-256 `7aa749fe5f0d99793eac30334eefd33ddbaa57dac141a8183374b5b9a279231e`). They are native shared-count exports of the [paired warm-start fixtures](https://github.com/jmalicki/anthropic-perf-eval/pull/475), with 345,126 and 223,291 input constraints respectively. At the default minimum saving of 128, the exact pass selected five frontiers and removed a net 8,819 constraints on R16, and selected four and removed a net 23,482 on R9.

The native exports were built from commit `57b77a8d4d2ac7ae62f9051c579909f3e9b79e0e` on the shared-count branch. The native scheduler was compiled in release mode with the `pyo3/extension-module,cpsat` features and linked against the installed OR-Tools. The fixture exporter ran `run r16-reserve synchronous --dtime 0.02` and `run r9-two-hop wavefront --dtime 0.02` against the #475 native SSA receipts; its copy of `packet_cpsat_warm_start.py` differed only by removal of a redundant second `baseline.unlink()`, fixed subsequently in #484. The short export solves returned `UNKNOWN` after writing the models; the paired search below is a separate run with a fresh solver. The hashes identify the exact compressed inputs used here.

To reproduce the paired search, use the two native exports above, run under solver slot S, and supply their paths to this script. It copies each model before rewriting, validates each arm and prints the actual solver response and callback values.

```python
import gzip
import sys
from pathlib import Path

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model
from scripts.research.cpsat_proto_ops import to_solver_model
from scripts.research.shared_precedence_frontiers import share_frontiers
from scripts.research.solver_budget import budget_stop

for filename in sys.argv[1:]:
    data = gzip.decompress(Path(filename).read_bytes())
    for use_frontier in (False, True):
        proto = cp_model_pb2.CpModelProto.FromString(data)
        if use_frontier:
            print(share_frontiers(proto, 128, True))
        model = to_solver_model(proto)
        assert not model.validate()
        solver = cp_model.CpSolver()
        p = solver.parameters
        p.max_deterministic_time = 2
        p.max_time_in_seconds = 300
        p.num_workers = 1
        p.randomize_search = p.interleave_search = True
        p.linearization_level = p.cp_model_probing_level = 2
        solutions = []

        class Capture(cp_model.CpSolverSolutionCallback):
            def on_solution_callback(self):
                solutions.append((self.objective_value, self.best_objective_bound, self.deterministic_time))

        status = solver.status_name(solver.solve(model, Capture()))
        r = solver.response_proto
        print(filename, use_frontier, status, r.objective_value, r.best_objective_bound,
              r.num_branches, r.deterministic_time,
              budget_stop(status, r.deterministic_time, 2, r.wall_time, 300), solutions)
```

## Reproduction

The CLI accepts an original protobuf or its gzip representation. It validates the rewritten model before creating a fresh output file. For example, an extra clock can exceed CP-SAT's int64 limit on the sum of variable domains. To get the linear form, omit `--exact`.

```sh
uv run python -m scripts.research.shared_precedence_frontiers \
  r16-reserve-synchronous-cpsat.pb.gz --exact --out r16-ready-max.pb.gz
```

For a presolve comparison, run this probe on the original, linear, and exact-maximum exports under slot S. The comparison above used the Python OR-Tools wheel and the same seed and parameters for each arm. The reported unit is the solver response's deterministic time.

```python
import gzip
from pathlib import Path
import sys

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model
from scripts.research.cpsat_proto_ops import to_solver_model

path = Path(sys.argv[1])
data = gzip.decompress(path.read_bytes()) if path.suffix == ".gz" else path.read_bytes()
model = to_solver_model(cp_model_pb2.CpModelProto.FromString(data))
solver = cp_model.CpSolver()
p = solver.parameters
p.num_workers = 1
p.random_seed = 1
p.interleave_search = p.randomize_search = p.stop_after_presolve = True
p.linearization_level = p.cp_model_probing_level = 2
p.max_deterministic_time = 12
p.max_time_in_seconds = 300
p.log_search_progress = True
solver.solve(model)
print(solver.response_proto.deterministic_time)
```
