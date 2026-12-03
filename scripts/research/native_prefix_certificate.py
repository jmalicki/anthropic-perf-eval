"""Bound counted startup work on a native scheduling model with a small CP-SAT relaxation."""

from __future__ import annotations

import argparse
from collections import defaultdict
import gzip
import hashlib
import json
import math
from pathlib import Path
import re

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from scripts.research.cpsat_endpoint_certificate import (
    W,
    counted_work,
    differences,
    inventory,
    lit_index,
    min_start,
    require,
    terminal_caps,
)
from scripts.research.solver_budget import budget_stop

_START = re.compile(r"(?:c|alu_c)(\d+)(?:_\d+)?")


def counted_intervals(work):
    """Identify the exact unit intervals charged by the existing endpoint theorem."""
    charged = set()
    for group in work:
        if group.shift is None:
            (var,) = group.starts
            charged.add(("alu" if group.weight == 1 else "valu", var, ()))
        else:
            vector, *lanes = group.starts
            charged.add(("valu", vector, (~group.shift,)))
            charged.update(("alu", lane, (group.shift,)) for lane in lanes)
    return charged


def prefix_events(parent, resources, names, last_tick):
    events = defaultdict(list)
    used = set()
    for engine, (_, intervals) in resources.items():
        for index, demand in intervals:
            row = parent.constraints[index]
            if min_start(parent, row.interval.start) > last_tick:
                continue
            events[engine].append((index, demand))
            used.update(row.interval.start.vars)
            used.update(lit_index(ref) for ref in row.enforcement_literal)
    # These additional variables pull in existing readiness rows of the candidate
    # issues; omitting any of them would only weaken the projection.
    for i in list(used):
        match = _START.fullmatch(parent.variables[i].name)
        if match:
            for name in (f"c{match[1]}", f"shift_{match[1]}", f"completion_c{match[1]}"):
                if name in names:
                    used.add(names[name])
    return events, used


def prefix_projection(parent, resources, names, charged, last_tick):
    events, used = prefix_events(parent, resources, names, last_tick)
    model = cp_model.CpModel()
    variables = {
        i: model.new_int_var_from_domain(
            cp_model.Domain.from_flat_intervals(list(parent.variables[i].domain)), parent.variables[i].name
        )
        for i in sorted(used)
    }

    def literal(ref):
        return variables[ref] if ref >= 0 else ~variables[~ref]

    for row in parent.constraints:
        if any(lit_index(ref) not in used for ref in row.enforcement_literal):
            continue
        kind = row.WhichOneof("constraint")
        if kind == "linear":
            expr = row.linear
            if any(i not in used for i in expr.vars):
                continue
            value = sum(c * variables[i] for i, c in zip(expr.vars, expr.coeffs, strict=True))
            restriction = model.add_linear_expression_in_domain(
                value, cp_model.Domain.from_flat_intervals(list(expr.domain))
            )
        elif kind in ("bool_or", "bool_and", "exactly_one", "at_most_one"):
            refs = getattr(row, kind).literals
            if any(lit_index(ref) not in used for ref in refs):
                continue
            restriction = getattr(model, "add_" + kind)([literal(ref) for ref in refs])
        else:
            continue
        if row.enforcement_literal:
            restriction.only_enforce_if([literal(ref) for ref in row.enforcement_literal])

    clocks = {}
    arithmetic = []
    for engine, candidates in events.items():
        for tick in range(last_tick + 1):
            issued = []
            for index, demand in candidates:
                row = parent.constraints[index]
                start = row.interval.start
                if min_start(parent, start) > tick:
                    continue
                key = (start.SerializeToString(), tick)
                if key not in clocks:
                    at = model.new_bool_var("at")
                    time = start.offset + sum(c * variables[i] for i, c in zip(start.vars, start.coeffs, strict=True))
                    model.add(time == tick).only_enforce_if(at)
                    model.add(time != tick).only_enforce_if(~at)
                    clocks[key] = at
                guards = [clocks[key], *(literal(ref) for ref in row.enforcement_literal)]
                occurs = guards[0]
                if len(guards) > 1:
                    occurs = model.new_bool_var("event")
                    model.add_bool_and(guards).only_enforce_if(occurs)
                    model.add_bool_or([~guard for guard in guards] + [occurs])
                issued.append(demand * occurs)
                if (
                    tick > 0
                    and demand == 1
                    and list(start.coeffs) == [1]
                    and start.offset == 0
                    and (engine, start.vars[0], tuple(row.enforcement_literal)) in charged
                ):
                    arithmetic.append(W[engine] * demand * occurs)
            if issued:
                model.add(sum(issued) <= resources[engine][0])
    return model, sum(arithmetic), len(used)


def combined_floor(total, capacity, ticks, prefix_cap, last, penultimate):
    require(0 < ticks and 0 <= prefix_cap <= ticks * capacity, "invalid prefix length or cap")
    # There must be at least ticks + 2 interior cycles to count the two caps
    # disjointly, including when total is exactly divisible by capacity.
    require(total > (ticks + 1) * capacity, "prefix and terminal windows may overlap")
    lost = (ticks + 2) * capacity - prefix_cap - last - penultimate
    return 2 + (total + lost + capacity - 1) // capacity


def check(data, *, ticks, prefix_cap, dtime, backstop=180.0):
    require(ticks > 0 and prefix_cap >= 0, "invalid prefix length or cap")
    require(math.isfinite(dtime) and dtime > 0, "expected a positive deterministic budget")
    parent = cp_model_pb2.CpModelProto.FromString(data)
    resources = inventory(parent)
    capacity = sum(weight * resources[engine][0] for engine, weight in W.items())
    names = {v.name: i for i, v in enumerate(parent.variables)}
    require(sum(v.name == "makespan" for v in parent.variables) == 1, "expected one makespan")
    rows, lag = differences(parent, names["makespan"])
    work = counted_work(parent, resources, names, lag)
    total = sum(g.weight for g in work)
    _, _, last, penultimate = terminal_caps(parent, resources, names, names["makespan"], rows, work, capacity)
    proposed = combined_floor(total, capacity, ticks, prefix_cap, last, penultimate)
    model, service, used = prefix_projection(parent, resources, names, counted_intervals(work), ticks)
    model.add(service > prefix_cap)
    if error := model.validate():
        raise ValueError(error)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_deterministic_time = dtime
    solver.parameters.max_time_in_seconds = backstop
    status = solver.solve(model)
    name = solver.status_name(status)
    response = solver.response_proto
    result = dict(
        input_sha256=hashlib.sha256(data).hexdigest(),
        prefix_ticks=ticks,
        tested_cap=prefix_cap,
        source_variables=used,
        projection_constraints=len(model.proto.constraints),
        status=name,
        branches=solver.num_branches,
        deterministic_time=response.deterministic_time,
        stop=budget_stop(name, response.deterministic_time, dtime, response.wall_time, backstop),
        mandatory_work=total,
        capacity=capacity,
        last_interior_cap=last,
        penultimate_interior_cap=penultimate,
    )
    if status == cp_model.INFEASIBLE:
        result["makespan_floor"] = proposed
    elif status in (cp_model.FEASIBLE, cp_model.OPTIMAL):
        result["prefix_relaxation_witness"] = solver.value(service)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", type=Path)
    parser.add_argument("--ticks", type=int, required=True)
    parser.add_argument("--cap", type=int, required=True)
    parser.add_argument("--dtime", type=float, default=5)
    args = parser.parse_args()
    data = args.model.read_bytes()
    if args.model.suffix == ".gz":
        data = gzip.decompress(data)
    print(json.dumps(check(data, ticks=args.ticks, prefix_cap=args.cap, dtime=args.dtime)))


if __name__ == "__main__":
    main()
