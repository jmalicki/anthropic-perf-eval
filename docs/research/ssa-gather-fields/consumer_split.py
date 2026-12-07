"""Price both modes of a shared consumer against an all-horizon native endpoint bound."""

import argparse
from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from digit_service import WIDTH, add_choice_lags, certify, load_model, relative_bounds, replay, source_floor


def case_projection(source, literal):
    """Retain the source and add linear consequences of this one literal.

    Every full assignment taking the case satisfies the added rows. The
    projection can also accept assignments that do not take the case.
    """
    case = cp_model_pb2.CpModelProto()
    case.CopyFrom(source)
    rows = []
    for index, row in enumerate(source.constraints):
        if list(row.enforcement_literal) == [literal] and row.HasField("linear"):
            case.constraints.add().linear.CopyFrom(row.linear)
            rows.append(index)
    return case, rows


def shared_consumer(source, goal, costs):
    """Screen for a charged choice whose two modes pull distinct producers out of the drain."""
    p = cp_model_pb2.CpModelProto()
    p.CopyFrom(source)
    n = len(p.variables)
    add_choice_lags(p, {i for i, v in enumerate(p.variables) if list(v.domain) == [0, 1]})
    horizon, bounds, _, guarded, _ = relative_bounds(p, goal)
    boundary = horizon - WIDTH
    charged = {max(g, ~g) for g in costs}
    uses = defaultdict(set)
    producers = defaultdict(set)
    for target, arms in guarded.items():
        if target >= n or -bounds[n + target] >= boundary:
            continue
        for literal, predecessors in arms.items():
            if max(literal, ~literal) not in charged:
                continue
            for pred, delay in predecessors:
                if delay > 0 and -bounds[n + pred] >= boundary:
                    uses[pred].add(literal)
                    producers[literal].add(pred)
    candidates = []
    for guard, positive in producers.items():
        if guard < 0:
            continue
        for a in positive:
            for b in producers.get(~guard, ()):
                if a != b:
                    support = min(len(uses[a]), len(uses[b]))
                    candidates.append((-support, guard, a, b))
    if not candidates:
        raise ValueError("no charged choice with two distinct producer boundaries")
    score, guard, a, b = min(candidates)
    return guard, dict(
        candidate_guards=len({row[1] for row in candidates}),
        minimum_shared_uses=-score,
        producers=[p.variables[x].name for x in (a, b)],
    )


def derive(raw):
    source = cp_model_pb2.CpModelProto.FromString(raw)
    goal, base, interior = certify(raw)
    index, screen = shared_consumer(source, goal, interior)
    cases = []
    for literal in (index, ~index):
        projection, rows = case_projection(source, literal)
        proof = source_floor(
            projection.SerializeToString(), "shared consumer", source.variables[goal].domain[-1], allow_unowned=True
        )
        # Both analyses count the same guaranteed core. The original optional
        # service is disjoint from that core and from the endpoint windows.
        if proof["core_mass"] != base["core_mass"] or proof["balanced_intervals"] != base["balanced_intervals"]:
            raise ValueError("case changed the charged arithmetic core")
        rhs = proof["capacity_rhs"] + interior[literal]
        cases.append(
            dict(
                value=int(literal >= 0),
                activated_linear_rows=rows,
                endpoint=proof,
                interior_lanes=interior[literal],
                required_lane_slots=rhs,
                cycle_floor=(rhs + 59) // 60,
            )
        )
    return goal, dict(
        source_sha256=sha256(raw).hexdigest(),
        decision=source.variables[index].name,
        screen=screen,
        base=base,
        cases=cases,
        makespan_floor=min(case["cycle_floor"] for case in cases),
    )


def measure(raw, goal, floor, budget, witness, target=None):
    model = cp_model_pb2.CpModelProto.FromString(raw)
    domain = model.variables[goal].domain
    if floor is not None:
        row = model.constraints.add().linear
        row.vars.append(goal)
        row.coeffs.append(1)
        row.domain.extend([floor, domain[-1]])
    if target is not None:
        row = model.constraints.add().linear
        row.vars.append(goal)
        row.coeffs.append(1)
        row.domain.extend([domain[0], target])
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.linearization_level = 2
    solver.parameters.interleave_search = True
    solver.parameters.max_deterministic_time = budget
    status = solver.solve(load_model(model))
    if status == cp_model.MODEL_INVALID:
        raise ValueError(solver.response_proto.solution_info)
    result = dict(
        added_floor=floor,
        objective_cap=target,
        status=solver.status_name(status),
        deterministic_budget=budget,
        deterministic_time=solver.response_proto.deterministic_time,
        branches=solver.num_branches,
        bound=solver.best_objective_bound if status != cp_model.INFEASIBLE else None,
    )
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        solution = list(solver.response_proto.solution)
        if replay(model, solution)["violations"]:
            raise ValueError("assignment failed native row replay")
        result.update(cycles=solution[goal], same_as_physical_witness=solution == witness)
    return result


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("model", type=Path)
    ap.add_argument("physical_solution", type=Path, help="original, independently replayed full assignment")
    ap.add_argument("out", type=Path)
    ap.add_argument("--budget", type=float, default=2)
    args = ap.parse_args()
    raw = args.model.read_bytes()
    goal, proof = derive(raw)
    witness = json.loads(args.physical_solution.read_bytes())
    source = cp_model_pb2.CpModelProto.FromString(raw)
    if replay(source, witness)["violations"] or witness[goal] < proof["makespan_floor"]:
        raise ValueError("inconsistent source witness")
    proof["witness_sha256"] = sha256(args.physical_solution.read_bytes()).hexdigest()
    proof["witness_cycles"] = witness[goal]
    proof["probes"] = [
        measure(raw, goal, floor, args.budget, witness, cap)
        for cap in (None, proof["makespan_floor"] - 1)
        for floor in (None, proof["base"]["unconditional_floor"], proof["makespan_floor"])
    ]
    args.out.write_text(json.dumps(proof, indent=2) + "\n")


if __name__ == "__main__":
    main()
