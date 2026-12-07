"""Audit the native producer groups and expose the parity of their optional vector cost."""

from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from endpoint import objective_cap, read_model, require
from global_service import geometry
from joint_flow import hint_values, replay
from optimizer import MAX, MIN, linear
from prefix import task_list
from scripts.research.cpsat_proto_ops import to_solver_model

HERE = Path(__file__).parent
SOURCE = "2ba06456f1b1cc7217983e36f183c998bd617aa3e7bc210967681ce3330603a7"


def producer_groups(model):
    jobs = [lit for engine, _, lit in task_list(model) if engine == "cumul_valu" and lit is not None and lit >= 0]
    consumers = {i for i in jobs if model.variables[i].name.startswith("select_choice_")}
    producers = set(jobs) - consumers
    require(len(jobs) == 323 and len(consumers) == 256 and len(producers) == 67, "unexpected optional issue set")
    require(all(list(model.variables[i].domain) == [0, 1] for i in jobs), "expected Boolean optional choices")
    arms = {}
    for row in model.constraints:
        if len(row.enforcement_literal) != 1 or not row.HasField("linear"):
            continue
        g = row.enforcement_literal[0]
        if max(g, ~g) not in producers:
            continue
        expr = row.linear
        if not expr.vars or not set(expr.vars) <= consumers:
            continue
        require(
            g not in arms and set(expr.coeffs) == {1} and len(set(expr.vars)) == len(expr.vars),
            "unexpected producer sum",
        )
        require(list(expr.domain) == ([1, MAX] if g >= 0 else [0, 0]), "unexpected active/inactive producer definition")
        arms[g] = tuple(sorted(expr.vars))
    require(all(arms[g] == arms[~g] for g in producers), "unmatched producer arms")
    require(
        Counter(v for g in producers for v in arms[g]) == Counter(consumers), "groups must partition the FMA choices"
    )
    require(Counter(len(arms[g]) for g in producers) == {64: 3, 1: 64}, "unexpected producer fanouts")
    return {g: arms[g] for g in sorted(producers)}


def variable(model, name, upper, value):
    index = len(model.variables)
    model.variables.add(name=name, domain=[0, upper])
    model.solution_hint.vars.append(index)
    model.solution_hint.values.append(value)
    return index


def build(raw):
    require(sha256(raw).hexdigest() == SOURCE, "unexpected source")
    base = cp_model_pb2.CpModelProto.FromString(raw)
    values = hint_values(base)
    groups = producer_groups(base)
    big = [g for g, vs in groups.items() if len(vs) > 1]
    single = [g for g, vs in groups.items() if len(vs) == 1]
    cost = sorted(set(groups) | {v for vs in groups.values() for v in vs})
    goal, _, optional, _, _ = geometry(raw)
    require(set(optional) == set(cost), "cost coordinates differ from certified resource geometry")
    counted = []
    for name, ids in (("K", cost), ("large_producers", big), ("singleton_producers", single)):
        index = variable(base, name, len(ids), sum(values[i] for i in ids))
        linear(base, f"count_{name}", [(index, 1), *((v, -1) for v in ids)], 0, 0)
        counted.append(index)
    k, b, t = counted
    active = variable(base, "all_producer_count", len(groups), sum(values[i] for i in groups))
    linear(base, "count_all_producers", [(active, 1), (b, -1), (t, -1)], 0, 0)
    counted.append(active)
    # Restate the source-certified all-horizon service row using its exact cost coordinate.
    certificate = json.loads((HERE / "global-service-certificate.json").read_bytes())
    require(
        certificate["source_sha256"] == SOURCE and certificate["arithmetic_rhs"] == 52877,
        "unexpected service certificate",
    )
    linear(base, "certified_weighted_service", [(goal, 60), (k, -8)], 52877, MAX)
    lifted = cp_model_pb2.CpModelProto()
    lifted.CopyFrom(base)
    value = sum(values[i] for i in cost)
    q = variable(lifted, "optional_cost_pairs", len(cost) // 2, value // 2)
    odd = variable(lifted, "optional_cost_odd", 1, value % 2)
    linear(lifted, "optional_cost_divmod", [(k, 1), (q, -2), (odd, -1)], 0, 0)
    linear(lifted, "one_pair_per_producer", [(active, 1), (q, -1)], MIN, 0)
    linear(lifted, "odd_cost_needs_large_group", [(odd, 1), (b, -1)], MIN, 0)
    linear(lifted, "odd_cost_reserves_a_pair", [(t, 1), (odd, 1), (q, -1)], MIN, 0)
    linear(lifted, "large_group_supply", [(k, 1), (b, -65), (t, -2)], MIN, 0)
    for model in (base, lifted):
        require(not replay(model, hint_values(model))["violations"], "native incumbent fails new rows")
    return (base, lifted), counted, single, [groups[g][0] for g in single]


def measure():
    raw = read_model(HERE / "native-control.pb.gz")
    models, (k, b, t, active), producers, consumers = build(raw)
    for cost in (None, 3, 5):
        for arm, template in zip(("base", "parity"), models, strict=True):
            model = cp_model_pb2.CpModelProto()
            model.CopyFrom(template)
            objective_cap(model, 882)
            model.ClearField("objective")
            model.ClearField("solution_hint")
            if cost is not None:
                linear(model, "optional_cost_query", [(k, 1)], cost, cost)
            solver = cp_model.CpSolver()
            p = solver.parameters
            p.num_workers = 1
            p.random_seed = 0
            p.max_deterministic_time = 4
            p.keep_all_feasible_solutions_in_presolve = True
            p.fill_tightened_domains_in_response = True
            p.stop_after_root_propagation = True
            result = solver.solve(to_solver_model(model))
            r = solver.response_proto
            require(result != cp_model.MODEL_INVALID, r.solution_info)
            variables = r.tightened_variables
            require(len(variables) == len(model.variables), "original tightened domains missing")
            print(
                json.dumps(
                    {
                        "source_sha256": SOURCE,
                        "query_sha256": sha256(model.SerializeToString(deterministic=True)).hexdigest(),
                        "K": cost,
                        "arm": arm,
                        "status": solver.status_name(result),
                        "large_domain": list(variables[b].domain),
                        "singleton_domain": list(variables[t].domain),
                        "all_producer_domain": list(variables[active].domain),
                        "fixed_zero_producers": sum(list(variables[i].domain) == [0, 0] for i in producers),
                        "fixed_zero_consumers": sum(list(variables[i].domain) == [0, 0] for i in consumers),
                        "budget": 4,
                        "deterministic_time": r.deterministic_time,
                        "branches": r.num_branches,
                    }
                ),
                flush=True,
            )


if __name__ == "__main__":
    measure()
