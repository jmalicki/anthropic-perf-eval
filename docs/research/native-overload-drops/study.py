#!/usr/bin/env python3
"""Give an unrestricted native H882 model a graded capacity-drop objective."""

import argparse
from collections import defaultdict
import gzip
import hashlib
import json
import math
import sys
from pathlib import Path

from google.protobuf import text_format
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from scripts.research.solver_budget import budget_stop  # noqa: E402

SHA = "2ba06456f1b1cc7217983e36f183c998bd617aa3e7bc210967681ce3330603a7"
RESOURCES = {"cumul_alu", "cumul_valu"}
WALL_BACKSTOP = 600


def positive_budget(value):
    try:
        value = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("budget must be finite and positive") from exc
    if not math.isfinite(value) or value <= 0:
        raise argparse.ArgumentTypeError("budget must be finite and positive")
    return value


def active(lits, vals):
    return all(vals[x if x >= 0 else ~x] == int(x >= 0) for x in lits)


def expr(e, vals):
    return e.offset + sum(vals[i] * k for i, k in zip(e.vars, e.coeffs, strict=True))


def select_overloads(p, vals):
    result = []
    for resource in p.constraints:
        if resource.name not in RESOURCES:
            continue
        if not resource.HasField("cumulative") or resource.enforcement_literal or resource.cumulative.capacity.vars:
            raise ValueError("unsupported engine cumulative")
        cap = resource.cumulative.capacity.offset
        ticks = defaultdict(list)
        for pos, (idx, demand) in enumerate(
            zip(resource.cumulative.intervals, resource.cumulative.demands, strict=True)
        ):
            ct = p.constraints[idx]
            if not ct.HasField("interval"):
                raise ValueError("non-interval resource member")
            if not active(ct.enforcement_literal, vals):
                continue
            start, end = expr(ct.interval.start, vals), expr(ct.interval.end, vals)
            if expr(ct.interval.size, vals) != 1 or end != start + 1 or demand.vars or demand.offset != 1:
                raise ValueError("active witness issue is not a unit task")
            ticks[start].append((pos, idx))
        for tick, members in sorted(ticks.items()):
            excess = len(members) - cap
            if excess > 0:
                for pos, idx in sorted(members)[:excess]:
                    result.append({"resource": resource.name, "tick": tick, "position": pos, "interval": idx})
    if {r["resource"] for r in result} != RESOURCES:
        raise ValueError("expected overloads on both arithmetic resources")
    return result


def transform(p, vals, selected, *, served=False):
    n = len(p.variables)
    if len(vals) != n:
        raise ValueError("incomplete original assignment")
    resources = {c.name: c.cumulative for c in p.constraints if c.name in RESOURCES and c.HasField("cumulative")}
    if set(resources) != RESOURCES:
        raise ValueError("missing arithmetic resources")
    seen = set()
    drops = []
    added_hints = []
    for item in selected:
        name, pos, idx = item["resource"], item["position"], item["interval"]
        if (name, pos) in seen or resources[name].intervals[pos] != idx:
            raise ValueError("duplicate or mismatched resource member")
        seen.add((name, pos))
        original = p.constraints[idx]
        if not original.HasField("interval") or not active(original.enforcement_literal, vals):
            raise ValueError("selected interval not active in witness")
        drop = len(p.variables)
        p.variables.add(name=f"capacity_drop_{name}_{pos}").domain.extend([0, 1])
        added_hints.append(1)
        clone = p.constraints.add()
        clone.CopyFrom(original)
        clone.name = f"capacity_clone_{name}_{pos}"
        if served and original.enforcement_literal:
            if len(original.enforcement_literal) != 1:
                raise ValueError("served encoding requires a single original literal")
            literal = original.enforcement_literal[0]
            var = literal if literal >= 0 else ~literal
            if list(p.variables[var].domain) != [0, 1]:
                raise ValueError("presence literal is not Boolean")
            served_var = len(p.variables)
            p.variables.add(name=f"capacity_served_{name}_{pos}").domain.extend([0, 1])
            added_hints.append(0)
            del clone.enforcement_literal[:]
            clone.enforcement_literal.append(served_var)
            resources[name].intervals[pos] = len(p.constraints) - 1
            # served + drop = literal; for a negative literal use 1 - base.
            equality = p.constraints.add(name="served_plus_drop_equals_presence")
            equality.linear.vars.extend([served_var, drop, var])
            equality.linear.coeffs.extend([1, 1, -1 if literal >= 0 else 1])
            value = 0 if literal >= 0 else 1
            equality.linear.domain.extend([value, value])
        else:
            clone.enforcement_literal.append(~drop)
            resources[name].intervals[pos] = len(p.constraints) - 1
            for literal in original.enforcement_literal:
                implication = p.constraints.add(name="drop_requires_original_presence")
                implication.bool_or.literals.extend([~drop, literal])
        drops.append(drop)
    obj = p.objective
    if len(obj.vars) != 1 or list(obj.coeffs) != [1] or obj.scaling_factor != 1 or obj.offset != 0:
        raise ValueError("unexpected original objective")
    makespan = obj.vars[0]
    if p.variables[makespan].name != "makespan" or vals[makespan] > 882:
        raise ValueError("witness does not satisfy target")
    cap = p.constraints.add(name="decision_makespan_le_882")
    cap.linear.vars.append(makespan)
    cap.linear.coeffs.append(1)
    cap.linear.domain.extend([-(1 << 63), 882])
    p.ClearField("objective")
    p.objective.vars.extend(drops)
    p.objective.coeffs.extend([1] * len(drops))
    p.objective.scaling_factor = 1
    p.ClearField("solution_hint")
    p.solution_hint.vars.extend(range(len(p.variables)))
    p.solution_hint.values.extend([*vals, *added_hints])
    return drops


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("model", type=Path)
    ap.add_argument("witness", type=Path)
    ap.add_argument("output", type=Path)
    ap.add_argument("--verify", action="store_true")
    ap.add_argument("--served", action="store_true")
    ap.add_argument("--budget", type=positive_budget, default=8)
    args = ap.parse_args()
    raw = gzip.decompress(args.model.read_bytes())
    if hashlib.sha256(raw).hexdigest() != SHA:
        raise ValueError("unexpected source model")
    witness_bytes = args.witness.read_bytes()
    archive = json.loads(gzip.decompress(witness_bytes))
    if archive["source_sha256"] != SHA or archive["target"] != 882:
        raise ValueError("witness source or target mismatch")
    source = cp_model_pb2.CpModelProto.FromString(raw)
    witness = next(w for w in archive["witnesses"] if w["label"] == "advance-542")
    vals = witness["assignment"][: len(source.variables)]
    selected = select_overloads(source, vals)
    if len(selected) != 20:
        raise ValueError("unexpected witness overload count")
    drops = transform(source, vals, selected, served=args.served)
    args.output.mkdir()
    (args.output / "selected.json").write_text(json.dumps(selected, indent=2) + "\n")
    serialized = source.SerializeToString(deterministic=True)
    (args.output / "model.pb").write_bytes(serialized)
    model = cp_model.CpModel()
    model.proto.parse_text_format(text_format.MessageToString(source))
    if error := model.validate():
        raise ValueError(error)
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = args.budget
    solver.parameters.max_time_in_seconds = WALL_BACKSTOP
    solver.parameters.fix_variables_to_their_hinted_value = args.verify
    solver.parameters.log_search_progress = True
    observed = []
    solver.log_callback = observed.append
    status = solver.solve(model)
    r = solver.response_proto
    status_name = solver.status_name(status)
    stop = budget_stop(status_name, r.deterministic_time, args.budget, r.wall_time, WALL_BACKSTOP)
    report = dict(
        source_sha256=SHA,
        witness_gzip_sha256=hashlib.sha256(witness_bytes).hexdigest(),
        workers=1,
        random_seed=0,
        wall_backstop_seconds=WALL_BACKSTOP,
        wall_time_seconds=r.wall_time,
        stop=stop,
        model_sha256=hashlib.sha256(serialized).hexdigest(),
        mode="fixed_hint_check" if args.verify else "optimization",
        encoding="served" if args.served else "multi_guard",
        budget=args.budget,
        status=status_name,
        objective=solver.objective_value if status in (cp_model.OPTIMAL, cp_model.FEASIBLE) else None,
        bound=(
            solver.best_objective_bound
            if status in (cp_model.FEASIBLE, cp_model.OPTIMAL) or any(line.startswith("#Bound") for line in observed)
            else None
        ),
        initial_bound_observed=any(line.startswith("#Bound") for line in observed),
        complete_hint_accepted=any("hint is complete and is feasible" in line for line in observed),
        presolved_hint_incomplete=any("hint is incomplete" in line for line in observed),
        deterministic_time=r.deterministic_time,
        branches=r.num_branches,
        conflicts=r.num_conflicts,
        integer_propagations=r.num_integer_propagations,
        lp_iterations=r.num_lp_iterations,
        selected_intervals=len(drops),
    )
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        (args.output / "solution.json").write_text(json.dumps(list(r.solution)))
    (args.output / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report), flush=True)


if __name__ == "__main__":
    main()
