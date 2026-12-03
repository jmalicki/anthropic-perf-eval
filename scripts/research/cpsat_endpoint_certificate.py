"""Check endpoint arithmetic limits using an exported CP-SAT model."""

from __future__ import annotations

import argparse
import json
from collections import defaultdict, deque
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

import z3
from ortools.sat import cp_model_pb2 as pb

from scripts.research.solver_budget import budget_stop

VEC_LANES = 8
W = {"alu": 1, "valu": VEC_LANES}
ENGINES = ("alu", "valu", "load", "flow", "store")
LIMIT = 4


def require(condition, message):
    if not condition:
        raise ValueError(message)


def lit_index(ref):
    return ref if ref >= 0 else -ref - 1


def expr_items(expr):
    return zip(expr.vars, expr.coeffs, strict=True)


def min_start(model, expr):
    return expr.offset + sum(
        coefficient * model.variables[i].domain[0 if coefficient >= 0 else -1] for i, coefficient in expr_items(expr)
    )


def domain_expr(x, domain):
    return z3.Or(*(z3.And(x >= lo, x <= hi) for lo, hi in zip(domain[::2], domain[1::2], strict=True)))


def scoped_solver(model, used, rlimit):
    """Relax by dropping every relation not represented in this projection."""
    variables = {i: z3.Int(f"v{i}") for i in sorted(used)}
    solver = z3.SolverFor("QF_LIA")
    solver.set(rlimit=rlimit, random_seed=1)
    for i, var in variables.items():
        solver.add(domain_expr(var, model.variables[i].domain))

    def expr(e):
        return e.offset + sum(coefficient * variables[i] for i, coefficient in expr_items(e))

    def literal(ref):
        return variables[lit_index(ref)] == int(ref >= 0)

    for c in model.constraints:
        guards = c.enforcement_literal
        if any(lit_index(i) not in used for i in guards):
            continue
        kind = c.WhichOneof("constraint")
        if kind == "linear":
            if any(i not in used for i in c.linear.vars):
                continue
            value = sum(coefficient * variables[i] for i, coefficient in expr_items(c.linear))
            condition = domain_expr(value, c.linear.domain)
        elif kind == "lin_max":
            target = c.lin_max.target
            sources = c.lin_max.exprs
            if any(i not in used for e in [target, *sources] for i in e.vars):
                continue
            target_value = expr(target)
            source_values = [expr(e) for e in sources]
            condition = z3.And(
                *(target_value >= value for value in source_values),
                z3.Or(*(target_value == value for value in source_values)),
            )
        elif kind in ("bool_or", "bool_and", "at_most_one", "exactly_one"):
            refs = getattr(c, kind).literals
            if any(lit_index(i) not in used for i in refs):
                continue
            terms = [literal(i) for i in refs]
            match kind:
                case "bool_or":
                    condition = z3.Or(*terms)
                case "bool_and":
                    condition = z3.And(*terms)
                case "at_most_one":
                    condition = z3.Sum(*(z3.If(term, 1, 0) for term in terms)) <= 1
                case "exactly_one":
                    condition = z3.Sum(*(z3.If(term, 1, 0) for term in terms)) == 1
        else:
            continue
        solver.add(z3.Implies(z3.And(*(literal(i) for i in guards)), condition))
    return solver, variables, expr, literal


def certify_startup(model, resources, upper, rlimit):
    selected = {}
    used = set()
    for engine, (_, intervals) in resources.items():
        selected[engine] = []
        for i, demand in intervals:
            c = model.constraints[i]
            start = c.interval.start
            if min_start(model, start) > 1:
                continue
            selected[engine].append((c, demand))
            used.update(start.vars)
            used.update(map(lit_index, c.enforcement_literal))
    solver, _, expr, literal = scoped_solver(model, used, rlimit)
    arithmetic = []
    for engine, (cap, _) in resources.items():
        for tick in (0, 1):
            terms = []
            for c, demand in selected[engine]:
                start = c.interval.start
                if min_start(model, start) > tick:
                    continue
                occurs = z3.And(expr(start) == tick, *(literal(i) for i in c.enforcement_literal))
                terms.append(z3.If(occurs, demand, 0))
            if terms:
                total = z3.Sum(*terms)
                solver.add(total <= cap)
                if tick == 1 and engine in W:
                    arithmetic.append(W[engine] * total)
    solver.add(z3.Sum(*arithmetic) > upper)
    result = solver.check()
    detail = solver.reason_unknown() if result == z3.unknown else str(result)
    require(result == z3.unsat, f"startup projection: {detail}")
    return len(used)


def inventory(model):
    resources = {}
    for engine in ENGINES:
        rows = [c for c in model.constraints if c.name == f"cumul_{engine}" and c.HasField("cumulative")]
        require(len(rows) == 1, f"missing or ambiguous {engine} cumulative")
        c = rows[0]
        require(not c.enforcement_literal and not c.cumulative.capacity.vars, f"variable {engine} capacity")
        intervals = []
        for i, demand in zip(c.cumulative.intervals, c.cumulative.demands, strict=True):
            interval = model.constraints[i]
            require(
                interval.HasField("interval")
                and not interval.interval.size.vars
                and interval.interval.size.offset == 1
                and not demand.vars
                and demand.offset >= 0,
                f"{engine} has a non-unit interval or unsupported demand",
            )
            intervals.append((i, demand.offset))
        require(len({i for i, _ in intervals}) == len(intervals), f"duplicate {engine} slots")
        resources[engine] = c.cumulative.capacity.offset, intervals
    return resources


def differences(model, horizon):
    rows = {}
    unconditional = defaultdict(list)
    conditional = defaultdict(list)
    for c in model.constraints:
        lin = c.linear
        if len(lin.vars) not in (2, 3) or len(set(lin.vars)) != len(lin.vars):
            continue
        if list(lin.coeffs).count(1) != 1 or list(lin.coeffs).count(-1) != len(lin.vars) - 1:
            continue
        guards = tuple(c.enforcement_literal)
        succ = lin.vars[list(lin.coeffs).index(1)]
        preds = [i for i, coefficient in expr_items(lin) if coefficient == -1]
        for pred in preds:
            # Each other negative term can use its domain minimum. This also
            # covers optional select latency addends without fixing their mode.
            lo = lin.domain[0] + sum(model.variables[i].domain[0] for i in preds if i != pred)
            key = succ, pred, guards
            rows[key] = max(lo, rows.get(key, lo))
            if lo < 0:
                continue
            if not guards:
                unconditional[succ].append((pred, lo))
            elif len(guards) == 1:
                conditional[succ].append((pred, lo, guards[0]))

    lag = {horizon: 0}
    queue = deque(lag)
    polar = {}

    def give(var, distance):
        distance = min(distance, LIMIT)
        if lag.get(var, -1) < distance:
            lag[var] = distance
            queue.append(var)

    while queue:
        var = queue.popleft()
        for pred, lo in unconditional[var]:
            give(pred, lag[var] + lo)
        for pred, lo, guard in conditional[var]:
            polar[pred, guard] = max(polar.get((pred, guard), -1), lag[var] + lo)
            if (pred, -guard - 1) in polar:
                give(pred, min(polar[pred, guard], polar[pred, -guard - 1]))
    return rows, lag


@dataclass(frozen=True)
class Work:
    starts: tuple[int, ...]
    weight: int
    lag: int
    op: int | None = None
    shift: int | None = None


def counted_work(model, resources, names, lag):
    arithmetic = []
    slots = defaultdict(list)
    for engine in W:
        for i, demand in resources[engine][1]:
            c = model.constraints[i]
            start = c.interval.start
            if demand == 1 and list(start.coeffs) == [1] and start.offset == 0:
                slots[engine, start.vars[0]].append((i, tuple(c.enforcement_literal)))

    charged = set()
    for (engine, var), intervals in slots.items():
        for i, guard in intervals:
            if not guard and model.variables[var].domain[0] >= 1 and lag.get(var, 0) >= 2:
                arithmetic.append(Work((var,), W[engine], lag[var]))
                charged.add((engine, i))

    for name, shift in names.items():
        if not (name.startswith("shift_") and name[6:].isdigit()):
            continue
        if list(model.variables[shift].domain) != [0, 1]:
            continue
        op = int(name[6:])
        vector = names.get(f"c{op}", -1)
        lanes = [names.get(f"alu_c{op}_{k}", -1) for k in range(VEC_LANES)]
        starts = (vector, *lanes)
        if len(set(starts)) != len(starts) or -1 in starts:
            continue
        if any(model.variables[i].domain[0] < 1 or lag.get(i, 0) < 2 for i in starts):
            continue
        holes = [("valu", vector, -shift - 1), *(("alu", i, shift) for i in lanes)]
        found = [[(engine, i) for i, guard in slots[engine, var] if guard == (flag,)] for engine, var, flag in holes]
        if any(len(matches) != 1 for matches in found):
            continue
        chosen = {matches[0] for matches in found}
        require(len(chosen) == len(found) and not chosen & charged, "arithmetic counted twice")
        charged.update(chosen)
        arithmetic.append(Work(starts, VEC_LANES, min(lag[i] for i in starts), op, shift))
    return arithmetic


@dataclass(frozen=True)
class TerminalChain:
    completion: int
    store: int
    parent_completions: tuple[int, ...]


def terminal_chains(model, resources, names, horizon, rows, work):
    """Recover the distinct mandatory stores and checked producer chains."""
    last_groups = [group for group in work if group.lag == 2]
    parent_groups = [group for group in work if group.lag == 3]
    require(last_groups, "no eligible terminal arithmetic")

    def after(succ, pred, delay, guards=()):
        return rows.get((succ, pred, guards), -1) >= delay

    def completion(group):
        require(group.op is not None, "expected terminal VALU or scalar-lane alternatives")
        result = names.get(f"completion_c{group.op}", -1)
        require(
            all(after(result, var, 0) for var in group.starts),
            f"missing checked completion after {group.op}",
        )
        return result

    _, stores = resources["store"]
    valid_store_starts = set()
    for i, demand in stores:
        c = model.constraints[i]
        start = c.interval.start
        if (
            demand == 1
            and not c.enforcement_literal
            and list(start.coeffs) == [1]
            and start.offset == 0
            and after(horizon, start.vars[0], 1)
        ):
            valid_store_starts.add(start.vars[0])

    last_by_op = {}
    store_by_op = {}
    used_stores = set()
    for group in last_groups:
        end = completion(group)
        linked = [store for store in valid_store_starts if after(store, end, 1)]
        require(len(linked) == 1 and linked[0] not in used_stores, "no distinct store for terminal op")
        used_stores.add(linked[0])
        require(group.op not in last_by_op, "duplicate terminal operation")
        last_by_op[group.op] = group
        store_by_op[group.op] = end, linked[0]

    parents = {op: [] for op in last_by_op}
    for parent in parent_groups:
        end = completion(parent)
        linked = [child for child in last_by_op.values() if after(child.starts[0], end, 1)]
        require(len(linked) == 1, f"no unique terminal consumer of {parent.op}")
        [child] = linked
        require(parent.shift is not None, "missing parent mode")
        vector, *lanes = parent.starts
        require(
            all(
                after(dst, src, 1, (parent.shift,)) and after(dst, vector, 1, (-parent.shift - 1,))
                for dst, src in zip(child.starts[1:], lanes, strict=True)
            ),
            f"missing mode-aware lane link {parent.op} -> {child.op}",
        )
        parents[child.op].append(end)

    return tuple(TerminalChain(*store_by_op[op], tuple(parents[op])) for op in last_by_op)


def terminal_caps(model, resources, names, horizon, rows, work, capacity):
    """Cap counted work in the last two arithmetic cycles."""
    chains = terminal_chains(model, resources, names, horizon, rows, work)
    store_cap, _ = resources["store"]
    parent_counts = [len(chain.parent_completions) for chain in chains]
    last = min(capacity, store_cap * VEC_LANES)
    # Stores at H-2 contribute at most one terminal group each. Stores also
    # at H-1 contribute at most max(1, fanin) issues per lane: a lane of their
    # terminal group at H-3 forbids the corresponding lane of every parent.
    penultimate = min(capacity, store_cap * VEC_LANES * (1 + max(1, *parent_counts)))
    return len(chains), sum(parent_counts), last, penultimate


def certificate(data, *, startup, rlimit, expected_sha=None):
    digest = sha256(data).hexdigest()
    require(expected_sha is None or digest == expected_sha, "export SHA-256 mismatch")
    model = pb.CpModelProto.FromString(data)
    resources = inventory(model)
    capacity = sum(weight * resources[engine][0] for engine, weight in W.items())
    require(0 <= startup <= capacity and capacity > 0, "invalid startup bound or issue capacity")
    names = {v.name: i for i, v in enumerate(model.variables)}
    require(sum(v.name == "makespan" for v in model.variables) == 1, "expected a unique makespan")
    horizon = names["makespan"]
    rows, lag = differences(model, horizon)
    work = counted_work(model, resources, names, lag)
    total = sum(group.weight for group in work)
    # The startup and last two issue cycles must be distinct. First use
    # total capacity alone to show there are at least three interior cycles.
    require(total > 2 * capacity, "startup and terminal windows may overlap")
    terminal, parents, last, penultimate = terminal_caps(model, resources, names, horizon, rows, work, capacity)
    startup_size = certify_startup(model, resources, startup, rlimit)
    penalty = 3 * capacity - (startup + last + penultimate)
    return {
        "input_sha256": digest,
        "mandatory_work": total,
        "interior_capacity": capacity,
        "startup_cycle_cap": startup,
        "startup_projection_variables": startup_size,
        "last_cycle_cap": last,
        "penultimate_cycle_cap": penultimate,
        "terminal_groups": terminal,
        "parent_groups": parents,
        "capacity_loss": penalty,
        "makespan_floor": 2 + (total + penalty + capacity - 1) // capacity,
    }


def decision_replay(data, horizon, dtime, floor):
    from ortools.sat.python import cp_model

    proto = pb.CpModelProto.FromString(data)
    makespan = next(i for i, v in enumerate(proto.variables) if v.name == "makespan")
    # The reference makespan-884 hint exceeds the measured decision horizon.
    proto.ClearField("solution_hint")
    row = proto.constraints.add()
    row.name = "decision_horizon"
    row.linear.vars.append(makespan)
    row.linear.coeffs.append(1)
    row.linear.domain.extend([-(2**63), horizon])
    if floor is not None:
        row = proto.constraints.add()
        row.name = "certified_endpoint_arithmetic_floor"
        row.linear.vars.append(makespan)
        row.linear.coeffs.append(1)
        row.linear.domain.extend([floor, 2**63 - 1])
    model = cp_model.CpModel()
    require(model.proto.parse_text_format(str(proto)), "export conversion failed")
    solver = cp_model.CpSolver()
    params = solver.parameters
    params.num_workers = 1
    params.interleave_search = True
    params.random_seed = 1
    params.max_deterministic_time = dtime
    params.max_time_in_seconds = 180
    params.log_search_progress = True
    params.log_to_stdout = False
    status = solver.status_name(solver.solve(model))
    r = solver.response_proto
    stop = budget_stop(status, r.deterministic_time, dtime, r.wall_time, params.max_time_in_seconds)
    return {
        "decision_model_sha256": sha256(proto.SerializeToString()).hexdigest(),
        "status": status,
        "stop": stop,
        "complete": stop in ("proof", "dtime"),
        "deterministic_time": r.deterministic_time,
        "branches": r.num_branches,
        "conflicts": r.num_conflicts,
        "solution_info": r.solution_info,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", type=Path)
    parser.add_argument("--sha256")
    parser.add_argument("--startup", type=int, required=True, help="proposed cycle-1 arithmetic cap")
    parser.add_argument("--rlimit", type=int, default=10_000_000, help="Z3 startup resource limit")
    parser.add_argument("--compare-horizon", type=int, help="replay both decision arms below this cap")
    parser.add_argument("--dtime", type=float, default=2.0)
    args = parser.parse_args()
    try:
        data = args.model.read_bytes()
        result = certificate(data, startup=args.startup, rlimit=args.rlimit, expected_sha=args.sha256)
        if args.compare_horizon is not None:
            require(args.dtime > 0, "expected a positive deterministic budget")
            result["decision_horizon"] = args.compare_horizon
            result["control"] = decision_replay(data, args.compare_horizon, args.dtime, None)
            result["with_floor"] = decision_replay(data, args.compare_horizon, args.dtime, result["makespan_floor"])
    except ValueError as error:
        parser.exit(1, f"certificate failed: {error}\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
