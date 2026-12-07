"""Check and solve source-derived whole-calendar service rows for #518."""

import argparse
from collections import Counter, defaultdict
from heapq import heappop, heappush
from hashlib import sha256
import json
import math
from pathlib import Path

from choice_lags import consumer_disjunctions
from cpsat_lab._model import load_model
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model
from endpoint import tighten
from joint_flow import hint_values, replay
from prefix import CAPACITY, task_list
from service import boolean_projection

POOLED_WEIGHT = {"cumul_alu": 1, "cumul_valu": 8, "cumul_flow": 4}
WEIGHTS = (*({engine: 1} for engine in CAPACITY), {"cumul_alu": 1, "cumul_valu": 8}, POOLED_WEIGHT)


def tail_bounds(n, objective, ordinary, witness):
    """Infer makespan-relative tails through unconditional original arcs.

    Reweight the path problem with a checked feasible assignment. The
    potential only makes arc lengths nonnegative. It cancels from the
    converted path bound and imposes no issue dates on the model.
    """
    origin = n + objective
    succ = defaultdict(list)
    for x, edges in ordinary.items():
        if x < n:
            continue
        for y, lag in sorted(edges):
            if y < n:
                continue
            slack = witness[y - n] - witness[x - n] - lag
            assert slack >= 0, (x, y, lag)
            succ[y].append((x, slack))
    distance = {origin: 0}
    queue = [(0, origin)]
    while queue:
        cost, y = heappop(queue)
        if cost != distance[y]:
            continue
        for x, slack in succ[y]:
            new_cost = cost + slack
            if x not in distance or new_cost < distance[x]:
                distance[x] = new_cost
                heappush(queue, (new_cost, x))
    return {x: witness[objective] - witness[x - n] - cost for x, cost in distance.items()}


def literal_value(guard, witness):
    return 1 if guard is None else witness[guard] if guard >= 0 else 1 - witness[~guard]


def actual_intervals(source, witness, *, cover_consumers=False):
    obj = source.objective
    assert list(obj.coeffs) == [1] and obj.scaling_factor == 1 and obj.offset == 0 and len(obj.vars) == 1
    makespan = obj.vars[0]
    assert source.variables[makespan].name == "makespan"
    n = len(source.variables)
    _, _, bounds, ordinary, guarded, conditional = tighten(source)
    relative = tail_bounds(n, makespan, ordinary, witness)
    tasks = task_list(source)
    booleans = {i for i, var in enumerate(source.variables) if list(var.domain) == [0, 1]}
    covers = consumer_disjunctions(source, booleans) if cover_consumers else {}
    priced = []
    absent = Counter()
    for engine, clock, guard in tasks:
        if guard is not None and not (
            0 <= max(guard, ~guard) < n and all(v in (0, 1) for v in source.variables[max(guard, ~guard)].domain)
        ):
            raise ValueError(f"invalid original cumulative presence control: {guard}")
        first = max(bounds[clock], conditional.get(guard, {}).get(clock, bounds[clock]))
        if first < 0:
            raise ValueError("a charged unit issue may start before tick 0")
        tails_under = {
            lit: max([relative[y] + lag for y, lag in edges if y in relative], default=0)
            for lit, edges in guarded.get(n + clock, {}).items()
        }
        # If an optional supplier is present, at least one of its actual
        # Boolean consumers must be selected in each authenticated cover.
        last_lag = max(
            relative.get(n + clock, 0),
            tails_under.get(guard, 0),
            max(
                (min(tails_under.get(reader, 0) for reader in options) for options in covers.get(guard, ())), default=0
            ),
        )
        if last_lag < 1:
            absent[engine] += 1
            continue
        if literal_value(guard, witness):
            assert first <= witness[clock] <= witness[makespan] - last_lag, (clock, first, last_lag)
        priced.append((engine, clock, guard, first, last_lag - 1))
    return makespan, priced, absent


def normalized(counts):
    base = counts.pop(None, 0)
    terms = Counter()
    for guard, coefficient in counts.items():
        if guard >= 0:
            terms[guard] += coefficient
        else:
            base += coefficient
            terms[~guard] -= coefficient
    return base, tuple((i, n) for i, n in sorted(terms.items()) if n)


def whole_row(intervals, price):
    name = "+".join(f"{weight}{engine.removeprefix('cumul_')}" for engine, weight in price.items())
    capacity = sum(CAPACITY[engine] * weight for engine, weight in price.items())
    counts = Counter()
    for engine, _, guard, _, _ in intervals:
        counts[guard] += price.get(engine, 0)
    base, terms = normalized(counts)
    return name, capacity, 0, 0, base, terms


def whole_rows(source, makespan, intervals):
    floor = source.variables[makespan].domain[0]
    rows = []
    for price in WEIGHTS:
        row = whole_row(intervals, price)
        _, capacity, _, _, base, terms = row
        if base + sum(max(fee, 0) for _, fee in terms) > capacity * floor:
            rows.append(row)
    return rows


def assert_witness(source, assignment):
    report = replay(source, assignment)
    if report["violations"]:
        raise ValueError(report["violations"][:3])


def append(model, rows, makespan, witness, var):
    # Each selected issue costs one engine slot between head and M - tail.
    # Multiplying by the price gives the corresponding pooled calendar service row.
    for name, capacity, head, tail, base, terms in rows:
        lhs = base + sum(fee * witness[g] for g, fee in terms)
        if lhs > capacity * (witness[makespan] - head - tail):
            raise ValueError(f"service row {name} rejects the checked native witness")
        if terms:
            model.add(sum(fee * var(g) for g, fee in terms) <= capacity * (var(makespan) - head - tail) - base)
        else:
            model.add(capacity * (var(makespan) - head - tail) >= base)


def group_info(source):
    groups = []
    for row in source.constraints:
        if row.name.startswith("alt_one_"):
            ids = list(row.exactly_one.literals)
            assert row.HasField("exactly_one") and not row.enforcement_literal and all(i >= 0 for i in ids)
            assert row.name == f"alt_one_{len(groups)}" and [source.variables[x].name for x in ids] == [
                f"alt_{len(groups)}_{i}" for i in range(len(ids))
            ]
            groups.append(ids)
    return groups


def parameters(solver, budget):
    p = solver.parameters
    p.num_workers = 1
    p.random_seed = 0
    p.randomize_search = True
    p.interleave_search = True
    p.linearization_level = 2
    p.cp_model_probing_level = 2
    p.max_deterministic_time = budget
    p.max_time_in_seconds = 480


def solve(model, budget):
    solver = cp_model.CpSolver()
    parameters(solver, budget)
    status = solver.solve(model)
    result = {
        "status": solver.status_name(status),
        "dt": solver.response_proto.deterministic_time,
        "budget": budget,
        "bound": solver.best_objective_bound,
        "branches": solver.num_branches,
        "wall_backstop_uncertain": status != cp_model.OPTIMAL and solver.wall_time >= 479,
    }
    if result["wall_backstop_uncertain"] and status not in (cp_model.OPTIMAL, cp_model.INFEASIBLE):
        result["completion"] = "incomplete-wall-backstop-possible"
    assignment = None
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        result["cycles"] = solver.objective_value
        assignment = list(solver.response_proto.solution)
    return result, assignment


def ownership_projection(source, fixed):
    model, _, literal = boolean_projection(source)
    for guard in fixed:
        model.add(literal(guard) == 1)
    return model, literal


def raw_minimum(source, pooled_row, fixed, budget):
    model, literal = ownership_projection(source, fixed)
    _, capacity, _, _, base, terms = pooled_row
    work = base + sum(amount * literal(guard) for guard, amount in terms)
    model.minimize(work)
    result, _ = solve(model, budget)
    if result["status"] != "OPTIMAL":
        raise ValueError(f"raw work optimum not certified: {result}")
    minimum = int(result.pop("cycles"))
    if minimum != result["bound"]:
        raise ValueError(f"raw work bound differs from integer optimum: {result}")
    model.add(work <= minimum - 1)
    model.clear_objective()
    cutoff, _ = solve(model, budget)
    if cutoff["status"] != "INFEASIBLE":
        raise ValueError(f"raw work cutoff not certified: {cutoff}")
    return result | {
        "min_weighted_work": minimum,
        "resource_capacity": capacity,
        "weighted_constant": base,
        "signed_coefficients": len(terms),
        "minimum_minus_1_feasibility": cutoff,
    }


def compare_pooled(source, pooled, makespan, witness, budget):
    # All comparisons use an identical checked full hint. Changing the
    # hint supplies search information without restricting a choice.
    source.solution_hint.Clear()
    source.solution_hint.vars.extend(range(len(source.variables)))
    source.solution_hint.values.extend(witness)
    controls = {}
    for name in ("stock", "pooled"):
        model = load_model(source)
        if name == "pooled":
            append(model, [pooled], makespan, witness, model.get_int_var_from_proto_index)
        validity = model.validate()
        if validity:
            raise ValueError(validity)
        row, solution = solve(model, budget)
        if solution is not None:
            assert_witness(source, solution)
            row["matches_ordinary_assignment"] = solution == witness
        controls[name] = row
    return controls


def choice_summary(menus, assignment, old_count):
    selected = []
    for group in menus:
        active = [arm for arm, g in enumerate(group) if assignment[g]]
        if len(active) != 1:
            raise ValueError("projected witness must choose exactly one arm in each native menu")
        selected.append(active[0])
    return {
        "selected": selected,
        "nonoriginal_arms": sum(arm != 0 for arm in selected),
        "nonoriginal_new_arms": sum(arm != 0 for arm in selected[old_count:]),
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("model", type=Path)
    p.add_argument("out", type=Path)
    p.add_argument("--expected-sha", required=True)
    p.add_argument("--witness", type=Path, help="checked full assignment for --compare-pooled or --raw-work")
    p.add_argument("--expected-witness-sha")
    p.add_argument("--old-count", type=int, required=True)
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--full", action="store_true")
    mode.add_argument("--check-only", action="store_true")
    mode.add_argument("--raw-work", action="store_true")
    mode.add_argument("--compare-pooled", action="store_true")
    p.add_argument("--cover-consumers", action="store_true")
    p.add_argument("--budget", type=float, default=4)
    if not __debug__:
        raise SystemExit("conditional window verification requires Python assertions")
    a = p.parse_args()
    if not math.isfinite(a.budget) or a.budget <= 0:
        p.error("the deterministic budget must be positive and finite")
    raw = a.model.read_bytes()
    assert sha256(raw).hexdigest() == a.expected_sha
    source = cp_model_pb2.CpModelProto.FromString(raw)
    external_witness = a.witness is not None or a.expected_witness_sha is not None
    if external_witness and not (a.compare_pooled or a.raw_work):
        p.error("a supplied witness is only used for --compare-pooled or --raw-work")
    if a.compare_pooled or external_witness:
        if a.witness is None or a.expected_witness_sha is None:
            p.error("an external witness requires --witness and --expected-witness-sha")
        assignment_data = a.witness.read_bytes()
        if sha256(assignment_data).hexdigest() != a.expected_witness_sha:
            raise ValueError("witness file does not match the expected SHA256")
        witness = json.loads(assignment_data)
    else:
        witness = hint_values(source)
    assert_witness(source, witness)
    makespan, intervals, omitted = actual_intervals(source, witness, cover_consumers=a.cover_consumers)
    if a.raw_work and omitted:
        raise ValueError("the raw-work certificate requires all native issue intervals to be covered")
    all_rows = whole_rows(source, makespan, intervals)
    menu = group_info(source)
    if not 0 <= a.old_count <= len(menu):
        p.error("old group count must be within the source group range")
    fixed = [group[0] for group in menu[a.old_count :]]
    report = {
        "source_sha": a.expected_sha,
        "groups": len(menu),
        "previous_groups": a.old_count,
        "rows": dict(Counter(name for name, *_ in all_rows)),
        "priced": dict(Counter(engine for engine, *_ in intervals)),
        "omitted": dict(omitted),
        "proof_rows_sha": sha256(json.dumps(all_rows).encode()).hexdigest(),
        "witness": witness[makespan],
        "consumer_cover": a.cover_consumers,
    }
    if external_witness:
        report["witness_sha256"] = a.expected_witness_sha
    a.out.mkdir()
    if a.check_only:
        full = load_model(source)
        append(full, all_rows, makespan, witness, full.get_int_var_from_proto_index)
    elif a.full:
        modes = [("open", False)] + ([("all-new-original", True)] if fixed else [])
        for name, freeze in modes:
            full = load_model(source)
            append(full, all_rows, makespan, witness, full.get_int_var_from_proto_index)
            if freeze:
                for g in fixed:
                    full.add(full.get_bool_var_from_proto_index(g) == 1)
            assert not full.validate(), full.validate()
            row, assigned = solve(full, a.budget)
            if assigned is not None:
                assert_witness(source, assigned)
                row["selected"] = [sum(assigned[g] * i for i, g in enumerate(group)) for group in menu]
                (a.out / f"{name}.solution.json").write_text(json.dumps(assigned) + "\n")
            report[name] = row
            print(name, row, flush=True)
    elif a.compare_pooled:
        pooled_row = whole_row(intervals, POOLED_WEIGHT)
        report["pooled_row_sha256"] = sha256(json.dumps(pooled_row).encode()).hexdigest()
        report["transfer"] = compare_pooled(source, pooled_row, makespan, witness, a.budget)
    elif a.raw_work:
        pooled_row = whole_row(intervals, POOLED_WEIGHT)
        report["raw-open"] = raw_minimum(source, pooled_row, (), a.budget)
        if fixed:
            report["raw-fixed"] = raw_minimum(source, pooled_row, fixed, a.budget)
    else:
        for price_label, prices in (
            ("weighted-whole", [row for row in all_rows if row[0] == "1alu+8valu+4flow"]),
            ("joint-whole", all_rows),
        ):
            for freeze in (False, True) if fixed else (False,):
                proj, lit = ownership_projection(source, fixed if freeze else ())
                m = proj.new_int_var(source.variables[makespan].domain[0], witness[makespan], "makespan")

                def var(i):
                    return m if i == makespan else lit(i)

                append(proj, prices, makespan, witness, var)
                proj.minimize(m)
                projected_menus = [[lit(g).index for g in group] for group in menu]
                row, assignment = solve(proj, a.budget)
                label = f"{price_label}-{'fixed' if freeze else 'open'}"
                if assignment is not None:
                    row.update(choice_summary(projected_menus, assignment, a.old_count))
                    assignment_text = json.dumps(assignment) + "\n"
                    row["assignment_sha256"] = sha256(assignment_text.encode()).hexdigest()
                    (a.out / f"{label}.solution.json").write_text(assignment_text)
                report[label] = row
                print(label, row, flush=True)
    (a.out / "receipt.json").write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
