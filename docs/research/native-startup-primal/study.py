"""Optimize a fixed-suffix neighborhood of the native 883-cycle hint."""

import argparse
from collections import Counter, defaultdict, deque
import hashlib
import json
from pathlib import Path
import sys

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

HELPERS = Path(__file__).resolve().parents[1] / "native-proof-strength"
sys.path.insert(0, str(HELPERS))
from endpoint import WEIGHT, read_model  # noqa: E402
from optimizer import prefix_core_expression  # noqa: E402
from prefix import task_list  # noqa: E402
from scripts.research.cpsat_incumbent_neighborhood import Operations, enabled, fold_calendar, hint_values
from scripts.research.cpsat_proto_ops import to_solver_model
from scripts.research.cpsat_schedule_crossover import verify_assignment
from scripts.research.solver_budget import budget_stop


def references(row):
    """Small local relations only; resource rows and wide sums are left to the original model."""
    kind = row.WhichOneof("constraint")
    literals = [i if i >= 0 else ~i for i in row.enforcement_literal]
    if kind == "linear":
        refs = list(row.linear.vars)
    elif kind == "interval":
        refs = list(row.interval.start.vars) + list(row.interval.end.vars) + list(row.interval.size.vars)
    elif kind == "lin_max":
        refs = list(row.lin_max.target.vars)
        for expr in row.lin_max.exprs:
            refs.extend(expr.vars)
    elif kind == "bool_or":
        refs = [i if i >= 0 else ~i for i in row.bool_or.literals]
    else:
        return ()
    allrefs = set(refs + literals)
    return tuple(sorted(allrefs)) if len(allrefs) <= 40 else ()


def prefix_counts(source, values, width):
    """Count actual early issues, separately for core and all arithmetic."""
    tasks = task_list(source)
    weights = Counter()
    for engine, _, guard in tasks:
        if guard is not None:
            weights[guard] += WEIGHT.get(engine, 0)
    core, all_arithmetic = Counter(), Counter()
    for engine, clock, guard in tasks:
        if engine not in WEIGHT or values[clock] >= width or (guard is not None and not enabled([guard], values)):
            continue
        all_arithmetic[engine] += 1
        if guard is None or weights[guard] == weights[~guard]:
            core[engine] += 1
    return {
        "core_alu": core["cumul_alu"],
        "core_valu": core["cumul_valu"],
        "core_weighted": core["cumul_alu"] + 8 * core["cumul_valu"],
        "all_alu": all_arithmetic["cumul_alu"],
        "all_valu": all_arithmetic["cumul_valu"],
    }


def build(raw, boundary=34, width=14, release_ops=(7132, 7133)):
    source = cp_model_pb2.CpModelProto.FromString(raw)
    hint = hint_values(source)
    verify_assignment(source, hint)
    index = Operations.inspect(source)
    goal = index.names["makespan"]
    if hint[goal] != 883 or boundary < width:
        raise ValueError("expected the 883 hint and boundary outside prefix")
    early_ops = {op for op, var in index.anchors.items() if hint[var] < boundary}
    if not set(release_ops) <= index.anchors.keys():
        raise ValueError("unknown explicitly released operation")
    early_ops.update(release_ops)
    free = {var for op in early_ops for var in index.members[op]}
    # Global summaries must be free to reflect changes to early encoding choices.
    free.update(i for i, var in enumerate(source.variables) if var.name == "total_shifted_ops")
    # Do not freeze local completion, liveness, encoding channels or other auxiliary
    # variables that occur in small relations attached to the early operations.
    graph = defaultdict(set)
    for c in source.constraints:
        ids = references(c)
        for i in ids:
            graph[i].update(ids)
    pending = deque(sorted(free))
    while pending:
        i = pending.popleft()
        for j in graph[i]:
            if j not in free and j not in index.owner and j != goal:
                free.add(j)
                pending.append(j)
    model = cp_model_pb2.CpModelProto.FromString(raw)
    work, core_stats = prefix_core_expression(model, raw, width)
    for i, v in enumerate(model.variables[: len(source.variables)]):
        if i not in free:
            del v.domain[:]
            v.domain.extend([hint[i], hint[i]])
    # Explicitly extend the source hint over its originally unhinted singletons.
    hinted = set(model.solution_hint.vars)
    for i in range(len(hint)):
        if i not in hinted:
            model.solution_hint.vars.append(i)
            model.solution_hint.values.append(hint[i])
    model.ClearField("objective")
    model.objective.vars.append(work)
    model.objective.coeffs.append(-1)
    model.objective.scaling_factor = -1
    calendar = fold_calendar(model)
    baseline = prefix_counts(source, hint, width)
    if baseline["core_weighted"] != core_stats["hinted_lanes"]:
        raise ValueError("hint prefix counts disagree")
    return (
        source,
        model,
        hint,
        work,
        {
            "boundary": boundary,
            "width": width,
            "early_ops": len(early_ops),
            "extra_released_ops": list(release_ops),
            "free_original_variables": len(free),
            "source_variables": len(hint),
            "prefix": core_stats,
            "hint_counts": baseline,
            "calendar": calendar,
        },
    )


def run(raw, boundary, width, budget, output, release_ops):
    source, model, hint, work, meta = build(raw, boundary, width, release_ops)
    solver = cp_model.CpSolver()
    p = solver.parameters
    p.num_workers = 1
    p.random_seed = 0
    p.max_deterministic_time = budget
    p.max_time_in_seconds = 900
    p.linearization_level = 2
    p.cp_model_probing_level = 2

    class Capture(cp_model.CpSolverSolutionCallback):
        def __init__(self):
            super().__init__()
            self.events = []

        def on_solution_callback(self):
            event = [self.objective_value, self.best_objective_bound, self.deterministic_time]
            self.events.append(event)
            print(json.dumps({"unverified_solver_event": event}), file=sys.stderr, flush=True)

    c = Capture()
    status = solver.status_name(solver.solve(to_solver_model(model), c))
    r = solver.response_proto
    result = {
        "source_sha256": hashlib.sha256(raw).hexdigest(),
        "status": status,
        "budget": budget,
        "deterministic_time": r.deterministic_time,
        "wall_seconds": r.wall_time,
        "backstop_seconds": 900,
        "stop": budget_stop(status, r.deterministic_time, budget, r.wall_time, 900),
        "branches": r.num_branches,
        "conflicts": r.num_conflicts,
        "objective": r.objective_value if status in ("FEASIBLE", "OPTIMAL") else None,
        "bound": r.best_objective_bound if status in ("FEASIBLE", "OPTIMAL") else None,
        "solutions": c.events,
        **meta,
    }
    # Preserve solver metrics even if the independent source check raises.
    print(json.dumps({"unverified_solver_summary": result}), file=sys.stderr, flush=True)
    if status in ("FEASIBLE", "OPTIMAL"):
        values = list(r.solution)[: len(hint)]
        verify_assignment(source, values)
        if values[index_goal := next(i for i, v in enumerate(source.variables) if v.name == "makespan")] != 883:
            raise ValueError("result is not an 883-cycle assignment")
        # Recount from original issue intervals and their original guards.
        counts = prefix_counts(source, values, width)
        count = counts["core_weighted"]
        if count != int(round(r.objective_value)):
            raise ValueError(f"objective {r.objective_value} does not match recounted original work {count}")
        result["candidate_counts"] = counts
        result["source_verified"] = True
        result["recounted_core_work"] = count
        if count > meta["prefix"]["hinted_lanes"]:
            output.write_text(json.dumps({"source_sha256": result["source_sha256"], "values": values}) + "\n")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--boundary", type=int, default=34)
    parser.add_argument(
        "--release-op", type=int, action="append", help="release this additional operation; default 7132 and 7133"
    )
    parser.add_argument("--width", type=int, default=14)
    parser.add_argument("--budget", type=float, default=8)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--build-only", action="store_true")
    args = parser.parse_args()
    raw = read_model(args.source)
    if args.output.exists():
        parser.error("output path must be new")
    release_ops = tuple(args.release_op) if args.release_op is not None else (7132, 7133)
    if args.build_only:
        _, model, _, _, meta = build(raw, args.boundary, args.width, release_ops)
        print(json.dumps({"meta": meta, "variables": len(model.variables), "constraints": len(model.constraints)}))
    else:
        print(json.dumps(run(raw, args.boundary, args.width, args.budget, args.output, release_ops)), flush=True)


if __name__ == "__main__":
    main()
