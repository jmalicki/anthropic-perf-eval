"""Coalesce mutually exclusive, same-domain issue coordinates of native alternative outputs."""

from argparse import ArgumentParser
from collections import Counter, defaultdict
from dataclasses import dataclass
import gzip
from hashlib import sha256
import json
from pathlib import Path
import re

import ortools
from cpsat_lab._model import load_model, validate_budget
from ortools.sat import cp_model_pb2 as pb
from ortools.sat.python import cp_model

SOURCE = Path(__file__).resolve().parents[1]
ARCHIVES = {
    "reduced": (
        "late-bit-affine-join/open.pb.gz",
        "1aa1e9182d565dd1fcab712c06bdfb73f177169c1d4c13b29c92fd68923f315c",
        7,
    ),
    "full": (
        "native-affine-expanded/model.pb.gz",
        "befbf7937d193dfe39320970f157440fdcd6308e884c62c48e2da91e6a7574e0",
        124,
    ),
}
MAX = 2**63 - 1


@dataclass(frozen=True)
class Merge:
    model: pb.CpModelProto
    copied_variables: tuple
    pairs: tuple
    original_size: int
    removed_rows: dict

    def project(self, values):
        if len(values) != self.original_size:
            raise ValueError("incomplete source assignment")
        return self.project_hint(dict(enumerate(values)))

    def project_hint(self, hint):
        result = {new: hint[old] for new, old in enumerate(self.copied_variables) if old in hint}
        for left, right, modes, target, _ in self.pairs:
            chosen = [clock for clock, mode in zip((left, right), modes, strict=True) if hint.get(mode) == 1]
            if len(chosen) > 1 or (all(mode in hint for mode in modes) and len(chosen) != 1):
                raise ValueError("invalid hinted native choice")
            result.pop(target, None)
            if chosen and chosen[0] in hint:
                result[target] = hint[chosen[0]]
        return result

    def lift(self, values):
        if len(values) != len(self.copied_variables):
            raise ValueError("incomplete merged assignment")
        result = [None] * self.original_size
        for old, value in zip(self.copied_variables, values, strict=True):
            result[old] = value
        for left, right, modes, target, floor in self.pairs:
            if tuple(result[m] for m in modes) not in ((1, 0), (0, 1)):
                raise ValueError("merged model did not choose exactly one implementation")
            for clock, mode in zip((left, right), modes, strict=True):
                result[clock] = values[target] if result[mode] else floor
        if None in result:
            raise ValueError("could not lift every original variable")
        return result


def relation(row):
    """Return source, target, lag for a unit difference lower bound."""
    if not row.HasField("linear") or len(row.linear.vars) != 2 or len(row.linear.domain) != 2:
        return None
    if row.linear.domain[1] != MAX:
        return None
    first, second = row.linear.vars
    coeffs = tuple(row.linear.coeffs)
    if coeffs == (-1, 1):
        return first, second, row.linear.domain[0]
    if coeffs == (1, -1):
        return second, first, row.linear.domain[0]
    return None


def matching_pairs(model):
    groups = {}
    group_of = {}
    for row in model.constraints:
        if not row.name.startswith("alt_one_"):
            continue
        match = re.fullmatch(r"alt_one_(\d+)", row.name)
        modes = tuple(row.exactly_one.literals)
        if (
            match is None
            or not row.HasField("exactly_one")
            or row.enforcement_literal
            or len(modes) != 2
            or any(not 0 <= m < len(model.variables) or m in group_of for m in modes)
            or [model.variables[m].name for m in modes] != [f"alt_{match[1]}_{k}" for k in range(2)]
            or any(tuple(model.variables[m].domain) != (0, 1) for m in modes)
        ):
            raise ValueError(f"unsupported choice row {row.name}")
        groups[row.name] = modes
        group_of.update(dict.fromkeys(modes, row.name))

    incoming = defaultdict(lambda: defaultdict(list))
    for index, row in enumerate(model.constraints):
        guards = tuple(row.enforcement_literal)
        if not row.name.startswith("prec_raw_") or len(guards) != 1 or guards[0] not in group_of:
            continue
        edge = relation(row)
        if edge is None:
            continue
        producer, reader, lag = edge
        if all(re.fullmatch(r"c\d+", model.variables[v].name) for v in (producer, reader)):
            incoming[group_of[guards[0]], reader, lag][guards[0]].append((producer, index))

    outputs = defaultdict(lambda: defaultdict(list))
    for (group, reader, lag), per_mode in incoming.items():
        modes = groups[group]
        if all(len(per_mode[mode]) == 1 for mode in modes):
            (p, first), (q, second) = (per_mode[mode][0] for mode in modes)
            if p != q and model.variables[p].domain == model.variables[q].domain:
                outputs[group][p, q].append((first, second))
    # This archived schema has exactly one output clock pair per native choice.
    # Refuse anything ambiguous instead of guessing at correspondence.
    if not groups or set(outputs) != set(groups) or any(len(pairs) != 1 for pairs in outputs.values()):
        raise ValueError("expected a unique equal-domain output pair per native choice")
    pairs = []
    for group, outputs_per_group in outputs.items():
        (left, right), edges = next(iter(outputs_per_group.items()))
        pairs.append((left, right, groups[group], edges))
    merged = {clock for left, right, *_ in pairs for clock in (left, right)}
    if len(merged) != 2 * len(pairs):
        raise ValueError("a clock is merged by multiple choices")
    return pairs


def expressions(row):
    """All arithmetic expression holders whose variable ids may need remapping."""
    kind = row.WhichOneof("constraint")
    if kind == "linear":
        return (row.linear,)
    if kind == "interval":
        return (row.interval.start, row.interval.size, row.interval.end)
    if kind == "lin_max":
        return (row.lin_max.target, *row.lin_max.exprs)
    if kind == "cumulative":
        return (row.cumulative.capacity, *row.cumulative.demands)
    if kind in ("no_overlap", "exactly_one", "bool_or"):
        return ()
    raise ValueError(f"unrecognized archived constraint {row.name!r} ({kind})")


def objective_clock(model):
    objective = model.objective
    if (
        model.HasField("floating_point_objective")
        or model.HasField("symmetry")
        or model.assumptions
        or len(objective.vars) != 1
        or list(objective.coeffs) != [1]
    ):
        raise ValueError("expected a single native makespan objective and no assumptions or symmetry proto")
    return objective.vars[0]


def relevant_rows(model, pairs):
    makespan = objective_clock(model)
    guarded_by = {v: mode for a, b, modes, _ in pairs for v, mode in zip((a, b), modes, strict=True)}
    cap = {}
    for index, row in enumerate(model.constraints):
        used = {v for expr in expressions(row) for v in expr.vars} & guarded_by.keys()
        literal_coords = [v if v >= 0 else ~v for v in row.enforcement_literal]
        for field in ("exactly_one", "bool_or"):
            if row.HasField(field):
                literal_coords += [v if v >= 0 else ~v for v in getattr(row, field).literals]
        if set(literal_coords) & guarded_by.keys() or makespan in guarded_by:
            raise ValueError("an output clock is used as a literal or objective coordinate")
        for clock in used:
            if guarded_by[clock] in row.enforcement_literal:
                continue
            if row.enforcement_literal or len(used) != 1 or relation(row) != (clock, makespan, 1) or clock in cap:
                raise ValueError(f"an inactive coordinate remains observable at row {index} ({row.name})")
            cap[clock] = index
    if set(cap) != set(guarded_by):
        raise ValueError("missing unconditional makespan bound")
    return cap


def coalesce(model):
    """Return a smaller proto and two-way maps for active native schedules.

    The shared clock takes the selected clock's value. Every semantic use
    is guarded by its own arm except the two identical makespan bounds.
    Lifting assigns the absent clock its original domain minimum, which is
    no later than the selected clock and therefore still fits the makespan.
    """
    pairs = matching_pairs(model)
    cap = relevant_rows(model, pairs)
    remove_vars = {right: left for left, right, _, _ in pairs}
    copied = tuple(i for i in range(len(model.variables)) if i not in remove_vars)
    var_map = {v: i for i, v in enumerate(copied)}
    var_map.update((v, var_map[rep]) for v, rep in remove_vars.items())
    result = pb.CpModelProto()
    result.CopyFrom(model)
    del result.variables[:]
    result.variables.extend(model.variables[i] for i in copied)

    def literal(ref):
        return var_map[ref] if ref >= 0 else ~var_map[~ref]

    unconditional = {first for _, _, _, edges in pairs for first, _ in edges}
    deleted_raw = {second for _, _, _, edges in pairs for _, second in edges}
    deleted_cap = {cap[right] for right in remove_vars}
    removed = deleted_raw | deleted_cap
    del result.constraints[:]
    indices = {}
    for index, source in enumerate(model.constraints):
        if index in removed:
            continue
        indices[index] = len(result.constraints)
        row = result.constraints.add()
        row.CopyFrom(source)
        row.enforcement_literal[:] = [] if index in unconditional else [literal(x) for x in row.enforcement_literal]
        for field in ("exactly_one", "bool_or"):
            if row.HasField(field):
                refs = getattr(row, field).literals
                refs[:] = [literal(x) for x in refs]
        for expression in expressions(row):
            expression.vars[:] = [var_map[x] for x in expression.vars]

    for row in result.constraints:
        if row.HasField("cumulative"):
            holders = (row.cumulative.intervals,)
        elif row.HasField("no_overlap"):
            holders = (row.no_overlap.intervals,)
        else:
            continue
        for refs in holders:
            if any(not 0 <= i < len(model.constraints) or not model.constraints[i].HasField("interval") for i in refs):
                raise ValueError("invalid source interval reference")
            refs[:] = [indices[i] for i in refs]

    result.objective.vars[:] = [var_map[i] for i in model.objective.vars]
    for strategy in result.search_strategy:
        strategy.variables[:] = list(dict.fromkeys(literal(v) for v in strategy.variables))
        seen = set()
        expressions_to_keep = []
        for expr in strategy.exprs:
            expr.vars[:] = [literal(v) for v in expr.vars]
            data = expr.SerializeToString(deterministic=True)
            if data not in seen:
                seen.add(data)
                copy = pb.LinearExpressionProto()
                copy.CopyFrom(expr)
                expressions_to_keep.append(copy)
        del strategy.exprs[:]
        strategy.exprs.extend(expressions_to_keep)

    mapping = Merge(
        result,
        copied,
        tuple((a, b, modes, var_map[a], model.variables[a].domain[0]) for a, b, modes, _ in pairs),
        len(model.variables),
        {"common_raw": len(deleted_raw), "duplicate_makespan": len(deleted_cap)},
    )
    hint = dict(zip(model.solution_hint.vars, model.solution_hint.values, strict=True))
    if len(hint) != len(model.solution_hint.vars):
        raise ValueError("duplicate source hint variable")
    projected = mapping.project_hint(hint)
    result.solution_hint.vars[:] = list(projected)
    result.solution_hint.values[:] = list(projected.values())
    return mapping


def in_domain(value, domain):
    return any(lower <= value <= upper for lower, upper in zip(domain[::2], domain[1::2], strict=True))


def verify_assignment(model, values):
    """Independently evaluate every row of the scoped archived wire schema."""
    if len(values) != len(model.variables) or any(
        not in_domain(v, var.domain) for v, var in zip(values, model.variables, strict=True)
    ):
        raise ValueError("assignment violates a variable domain")

    def literal(ref):
        return bool(values[ref]) if ref >= 0 else not values[~ref]

    def expr(row):
        return sum(values[v] * c for v, c in zip(row.vars, row.coeffs, strict=True)) + getattr(row, "offset", 0)

    active = [all(map(literal, row.enforcement_literal)) for row in model.constraints]
    intervals = {}
    for i, row in enumerate(model.constraints):
        if not active[i]:
            continue
        kind = row.WhichOneof("constraint")
        if kind == "interval":
            start, size, end = map(expr, (row.interval.start, row.interval.size, row.interval.end))
            if size < 0 or start + size != end:
                raise ValueError(f"bad interval at row {i}")
            intervals[i] = start, end
        elif kind == "linear":
            if not in_domain(expr(row.linear), row.linear.domain):
                raise ValueError(f"violated linear row {i} ({row.name})")
        elif kind == "lin_max":
            if expr(row.lin_max.target) != max(map(expr, row.lin_max.exprs)):
                raise ValueError(f"violated maximum row {i} ({row.name})")
        elif kind == "exactly_one":
            if sum(map(literal, row.exactly_one.literals)) != 1:
                raise ValueError(f"violated exactly-one row {i}")
        elif kind == "bool_or":
            if not any(map(literal, row.bool_or.literals)):
                raise ValueError(f"violated Boolean disjunction at row {i}")
        elif kind not in ("cumulative", "no_overlap"):
            raise ValueError(f"unsupported assignment check at row {i}")
    for i, row in enumerate(model.constraints):
        if not active[i]:
            continue
        if row.HasField("no_overlap"):
            spans = sorted(intervals[j] for j in row.no_overlap.intervals if j in intervals)
            if any(next_start < end for (_, end), (next_start, _) in zip(spans, spans[1:])):
                raise ValueError(f"violated no-overlap row {i}")
        elif row.HasField("cumulative"):
            events = Counter()
            for ref, demand_expr in zip(row.cumulative.intervals, row.cumulative.demands, strict=True):
                if ref in intervals:
                    start, end = intervals[ref]
                    demand = expr(demand_expr)
                    events[start] += demand
                    events[end] -= demand
            usage = 0
            capacity = expr(row.cumulative.capacity)
            for moment in sorted(events):
                usage += events[moment]
                if usage > capacity:
                    raise ValueError(f"violated cumulative row {i} at {moment}")
    return values[objective_clock(model)]


def wire(value):
    return json.dumps(value, separators=(",", ":")).encode()


def run_solver(model, budget):
    solver = cp_model.CpSolver()
    params = solver.parameters
    params.num_workers = 1
    params.random_seed = 0
    params.linearization_level = 2
    params.max_deterministic_time = budget
    status = solver.solve(load_model(model))
    if status == cp_model.MODEL_INVALID:
        raise ValueError(solver.response_proto.solution_info)
    row = {
        "model_sha256": sha256(model.SerializeToString(deterministic=True)).hexdigest(),
        "variables": len(model.variables),
        "constraints": len(model.constraints),
        "status": solver.status_name(status),
        "bound": solver.best_objective_bound,
        "branches": solver.num_branches,
        "conflicts": solver.num_conflicts,
        "deterministic_time": solver.response_proto.deterministic_time,
        "parameters": str(params),
    }
    values = list(solver.response_proto.solution)
    if values:
        row["objective"] = solver.objective_value
    return row, values


def experiment(archive, budget):
    filename, expected, groups = ARCHIVES[archive]
    raw = gzip.decompress((SOURCE / filename).read_bytes())
    if sha256(raw).hexdigest() != expected:
        raise ValueError(f"unexpected archive digest for {filename}")
    source = pb.CpModelProto.FromString(raw)
    merge = coalesce(source)
    if len(merge.pairs) != groups:
        raise ValueError(f"wrong group count in {filename}")
    hint = dict(zip(source.solution_hint.vars, source.solution_hint.values, strict=True))
    # The archived proto omits a few singleton variables from its hint. Fill
    # only their unique values for independent witness validation.
    seed = []
    for i, var in enumerate(source.variables):
        if i in hint:
            seed.append(hint[i])
        elif len(var.domain) == 2 and var.domain[0] == var.domain[1]:
            seed.append(var.domain[0])
        else:
            raise ValueError(f"original hint omits a non-singleton coordinate {i}")
    hint_objective = verify_assignment(source, seed)
    projected = merge.project(seed)
    seed_reduced = [projected[i] for i in range(len(merge.model.variables))]
    if verify_assignment(merge.model, seed_reduced) != hint_objective:
        raise ValueError("original hint projection changed makespan")
    if verify_assignment(source, merge.lift(seed_reduced)) != hint_objective:
        raise ValueError("original hint was lost by lifting")
    arms = []
    for label, proto in (("source", source), ("coalesced", merge.model)):
        row, result = run_solver(proto, budget)
        row["arm"] = label
        if result:
            source_result = result if label == "source" else merge.lift(result)
            projected = merge.project(source_result)
            reduced_result = [projected[i] for i in range(len(merge.model.variables))]
            if any(
                goal != row["objective"]
                for goal in (verify_assignment(source, source_result), verify_assignment(merge.model, reduced_result))
            ):
                raise ValueError(f"{label} changed the scope of the makespan objective")
            if verify_assignment(source, merge.lift(reduced_result)) != row["objective"]:
                raise ValueError(f"{label} could not lift with the inactive clocks at their floors")
            row.update(
                {
                    "source_assignment_sha256": sha256(wire(source_result)).hexdigest(),
                    "merged_assignment_sha256": sha256(wire(reduced_result)).hexdigest(),
                    "selected_templates": sum(source_result[modes[1]] for _, _, modes, _, _ in merge.pairs),
                    "checked_both_models": True,
                }
            )
        arms.append(row)
    return {
        "source_sha256": expected,
        "source_archive": filename,
        "ortools_version": ortools.__version__,
        "deterministic_budget_per_arm": budget,
        "merged_pairs": len(merge.pairs),
        "removed_rows": merge.removed_rows,
        "source_hint_makespan": hint_objective,
        "source_hint_sha256": sha256(wire(seed)).hexdigest(),
        "mapped_hint_sha256": sha256(wire(seed_reduced)).hexdigest(),
        "results": arms,
    }


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("archive", choices=ARCHIVES)
    parser.add_argument("--dtime", type=float, required=True)
    args = parser.parse_args()
    validate_budget(args.dtime)
    print(json.dumps(experiment(args.archive, args.dtime), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
