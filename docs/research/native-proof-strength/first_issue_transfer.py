"""Check the first arithmetic mode's effect on native all-horizon resource rows."""

import argparse
from collections import Counter
from hashlib import sha256
import json
import math
from pathlib import Path
import re

from cpsat_lab import compare_models
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from choice_lags import add_choice_lags, issues_with_consumer_deadlines
from drain import drain_bound
from endpoint import WEIGHT, objective_cap, read_model, require, tighten
from global_service import relative_bounds
from optimizer import MAX, linear
from prefix import CAPACITY, project, task_list
from prefix_idle import check_assignment
from prefix_compare import check_hint
from startup_choices import encoding_rows
from transfer_service import affine_work, build as build_baseline, row_terms

ALU = "cumul_alu"
VALU = "cumul_valu"
PRICES = ((1, 0), (1, 4), (0, 1))
HEAD = 4
TAIL = 3


def initial_core_group(source, tasks, symbols):
    """Identify the only balanced arithmetic group admitted at tick zero."""
    charges = Counter()
    for engine, _, guard in tasks:
        if guard is not None:
            charges[guard] += WEIGHT.get(engine, 0)
    early = Counter((tasks[i][0], tasks[i][2]) for i, tick in symbols["issues"] if tick == 0 and tasks[i][0] in WEIGHT)
    core = {
        (engine, guard): count
        for (engine, guard), count in early.items()
        if guard is None or charges[guard] == charges[~guard]
    }
    scalars = [guard for engine, guard in core if engine == ALU]
    require(len(scalars) == 1 and scalars[0] is not None and scalars[0] >= 0, "expected one initial scalar guard")
    bit = scalars[0]
    require(
        core == {(ALU, bit): WEIGHT[VALU], (VALU, ~bit): 1} and list(source.variables[bit].domain) == [0, 1],
        "expected one complementary first arithmetic group",
    )
    return bit, charges, sum(early.values()) - sum(core.values())


def startup_bounds(model, terms, selector, budget):
    results = {}
    for state in (0, 1):
        mode = model.clone()
        mode.add(selector == state)
        for prices in PRICES:
            scalar, vector = prices
            mode.maximize(scalar * sum(terms[ALU]) + vector * sum(terms[VALU]))
            solver = cp_model.CpSolver()
            solver.parameters.num_workers = 1
            solver.parameters.random_seed = 0
            solver.parameters.linearization_level = 2
            solver.parameters.max_deterministic_time = budget
            status = solver.solve(mode)
            require(status == cp_model.OPTIMAL, f"incomplete conditional proof for {prices}, mode {state}")
            values = list(solver.response_proto.solution)
            check_assignment(mode, values)
            require(values[selector.index] == state, "projected selector value differs")
            weighted = sum(
                price * sum(values[e.index] for e in terms[name])
                for price, name in zip(prices, (ALU, VALU), strict=True)
            )
            require(weighted == solver.objective_value == solver.best_objective_bound, "invalid endpoint optimum")
            results.setdefault(prices, []).append(
                {"mode": state, "upper": weighted, "deterministic_time": solver.response_proto.deterministic_time}
            )
    return results


def strengthen(source, candidate, budget):
    proof = cp_model_pb2.CpModelProto()
    proof.CopyFrom(source)
    require(len(proof.objective.vars) == 1, "expected a makespan objective")
    goal = proof.objective.vars[0]
    low, high = proof.variables[goal].domain[0], proof.variables[goal].domain[-1]
    require(low >= HEAD + TAIL, "head and tail windows may overlap")
    objective_cap(proof, high)
    booleans = {i for i, var in enumerate(proof.variables) if list(var.domain) == [0, 1]}
    add_choice_lags(proof, booleans)
    _, _, absolute, ordinary, guarded, arms = tighten(proof)
    absolute_issues = issues_with_consumer_deadlines(proof, booleans, absolute, arms)
    tasks = task_list(proof)
    symbols = {}
    startup = project(proof, absolute, ordinary, guarded, tasks, HEAD, {}, artifacts=symbols)
    encoding_rows(proof, startup, symbols["guards"])
    bit, charges, early_optional = initial_core_group(source, tasks, symbols)

    def counted(engine, guard):
        # Count every vector issue. Retain optional scalar intervals in the
        # projection's capacity and precedences, while excluding their work
        # from both the endpoint score and the global demand.
        return engine in WEIGHT and (engine == VALU or guard is None or charges[guard] == charges[~guard])

    terms = {name: [] for name in (ALU, VALU)}
    for (i, _), event in symbols["issues"].items():
        engine, _, guard = tasks[i]
        if counted(engine, guard):
            terms[engine].append(event)
    counted_issues = [i for i in absolute_issues if counted(i.resource, i.guard)]

    _, relative, ordinary, guarded, arms = relative_bounds(proof, goal)
    relative_issues = issues_with_consumer_deadlines(proof, booleans, relative, arms)
    relative_arithmetic = [i for i in relative_issues if i.resource in WEIGHT]
    require(
        all(i.release >= 0 for i in absolute_issues if i.resource in WEIGHT)
        and all(i.deadline < high for i in relative_arithmetic),
        "arithmetic work may fall outside the makespan",
    )
    extra = [i for i in relative_arithmetic if i.guard is not None and charges[i.guard] != charges[~i.guard]]
    require(
        all(i.deadline < high - TAIL for i in extra if counted(i.resource, i.guard)),
        "counted optional arithmetic may occupy drain service",
    )
    require(
        all(i.deadline < high - 1 for i in relative_arithmetic if i.resource == ALU),
        "scalar work may occupy the last clock",
    )
    drain = drain_bound(proof, high, relative, ordinary, guarded, arms)["three_clock_arithmetic_upper"]
    tail_capacity = CAPACITY[ALU] * (TAIL - 1)
    tail_mix = [
        (a, v)
        for a in range(tail_capacity + 1)
        for v in range(CAPACITY[VALU] * TAIL + 1)
        if a + WEIGHT[VALU] * v <= drain
    ]
    caps = startup_bounds(startup, terms, symbols["guards"][bit], budget)
    records = []
    for (a, v), head in caps.items():
        weights = {ALU: a, VALU: v}
        constant, coefficients = affine_work(counted_issues, weights)
        lhs = dict(row_terms(source, coefficients, weights, goal, allow_nonunit_shift_terms=True))
        divisor = math.gcd(*lhs.values())
        tail = max(a * scalar + v * vector for scalar, vector in tail_mix)
        gross = constant + (HEAD + TAIL) * lhs[goal] - tail
        rhs = [-(-(gross - cap["upper"]) // divisor) for cap in head]
        lhs = {i: coefficient // divisor for i, coefficient in lhs.items()}
        lhs[bit] = lhs.get(bit, 0) + rhs[0] - rhs[1]
        row = [(i, coefficient) for i, coefficient in sorted(lhs.items()) if coefficient]
        linear(candidate, f"transfer_first_issue_{a}_{v}", row, rhs[0], MAX)
        records.append(
            {
                "price": [a, v],
                "head": head,
                "tail": tail,
                "rhs": rhs[0],
                "first_mode_coefficient": lhs[bit],
                "coefficient_histogram": dict(sorted(Counter(coef for _, coef in row).items())),
            }
        )
    return {
        "mode_variable": {"index": bit, "name": source.variables[bit].name},
        "optional_at_tick_zero": early_optional,
        "optional_resource_census": dict(Counter(i.resource for i in extra)),
        "optional_scalar_policy": "kept in original and projected capacity; excluded from new rows on both sides",
        "weighted_drain_bound": drain,
        "scalar_drain_bound": tail_capacity,
        "rows": records,
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("--budget", type=float, default=2)
    p.add_argument("--root-budget", type=float, default=0.2)
    args = p.parse_args()
    require(all(math.isfinite(v) and v > 0 for v in (args.budget, args.root_budget)), "invalid deterministic budget")
    raw = read_model(args.source)
    source = cp_model_pb2.CpModelProto.FromString(raw)
    baseline, cert = build_baseline(raw, args.budget, scalar_row=True)
    candidate = cp_model_pb2.CpModelProto()
    candidate.CopyFrom(baseline)
    receipt = strengthen(source, candidate, args.budget)
    require(
        all(left == right for left, right in zip(candidate.constraints, baseline.constraints))
        and source.variables == candidate.variables
        and source.solution_hint == candidate.solution_hint
        and source.objective == candidate.objective,
        "first issue rows must preserve the source model",
    )
    receipt.update(
        {
            "source_sha256": sha256(raw).hexdigest(),
            "baseline_sha256": cert["candidate_sha256"],
            "candidate_sha256": sha256(candidate.SerializeToString(deterministic=True)).hexdigest(),
            "hint_check": check_hint(candidate, args.budget),
            "original_variables": len(source.variables),
            "added_rows": len(candidate.constraints) - len(baseline.constraints),
            "comparisons": [],
        }
    )
    selector = receipt["mode_variable"]["name"]
    goal = source.variables[source.objective.vars[0]].name
    for mode in (None, 0, 1):
        fixes = {goal: 882}
        if mode is not None:
            fixes[selector] = mode
        result = compare_models(
            baseline,
            candidate,
            stage="root",
            deterministic_budget=args.root_budget,
            fix=fixes,
            project=[f"^{re.escape(selector)}$", "^total_shifted_ops$"],
        )
        receipt["comparisons"].append(result.report)
    print(json.dumps(receipt, indent=2), flush=True)


if __name__ == "__main__":
    main()
