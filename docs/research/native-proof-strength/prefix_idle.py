"""Find and replay projected prefix calendars under specified idle-lane thresholds."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from endpoint import WEIGHT, WEIGHTED_CAPACITY, objective_cap, read_model, require, tighten
from prefix import CAPACITY, project, task_list

SOURCE = "2ba06456f1b1cc7217983e36f183c998bd617aa3e7bc210967681ce3330603a7"
EARLIER = {1: 8, 2: 40, 3: 84, 4: 144, 5: 204}


def setup(raw, horizon):
    require(sha256(raw).hexdigest() == SOURCE and horizon == 882, "expected the H882 native control")
    proto = cp_model_pb2.CpModelProto.FromString(raw)
    objective_cap(proto, horizon)
    _, _, bounds, ordinary, guarded, _ = tighten(proto)
    return proto, bounds, ordinary, guarded, task_list(proto)


def build(source, width, idle):
    metadata = {}
    model = project(*source, width, {w: b for w, b in EARLIER.items() if w < width}, artifacts=metadata)
    model.clear_objective()
    model.add(sum(term for row in metadata["work"].values() for term in row) >= WEIGHTED_CAPACITY * width - idle)
    return model, metadata


def add_hints(model, metadata, previous):
    for name in ("thresholds", "guards", "issues"):
        for key, symbol in metadata[name].items():
            if key in previous[name]:
                model.add_hint(symbol, previous[name][key])


def check_assignment(model, values):
    """Check each projected row before accepting a solver response or replayed witness."""
    require(len(values) == len(model.proto.variables) and set(values) <= {0, 1}, "invalid Boolean assignment")
    for var, value in zip(model.proto.variables, values, strict=True):
        require(list(var.domain) == [0, 1] or list(var.domain) == [value, value], "variable domain violated")

    def lit(literal):
        return values[literal] if literal >= 0 else 1 - values[~literal]

    for constraint in model.proto.constraints:
        if not all(lit(i) for i in constraint.enforcement_literal):
            continue
        if constraint.has_bool_or():
            require(any(lit(i) for i in constraint.bool_or.literals), "projected clause violated")
        elif constraint.has_linear():
            row = constraint.linear
            total = sum(k * values[i] for i, k in zip(row.vars, row.coeffs, strict=True))
            domain = list(row.domain)
            require(any(lo <= total <= hi for lo, hi in zip(domain[::2], domain[1::2])), "linear row violated")
        elif constraint.has_bool_and():
            require(all(lit(i) for i in constraint.bool_and.literals), "projected conjunction violated")
        else:
            raise ValueError("unexpected projected constraint")


def calendar(source, metadata, width, values):
    tasks = source[-1]
    charge = {}
    for resource, _, literal in tasks:
        if literal is not None:
            charge[literal] = charge.get(literal, 0) + WEIGHT.get(resource, 0)
    rows = [dict.fromkeys(CAPACITY, 0) for _ in range(width)]
    lanes = [0] * width
    for (task, tick), symbol in metadata["issues"].items():
        if values[symbol.index]:
            resource, _, literal = tasks[task]
            rows[tick][resource] += 1
            if literal is None or charge[literal] == charge.get(~literal, 0):
                lanes[tick] += WEIGHT.get(resource, 0)
    return rows, lanes


def add_deficits(model, source, metadata, width, idle):
    tasks = source[-1]
    charge = Counter()
    for resource, _, literal in tasks:
        if literal is not None:
            charge[literal] += WEIGHT.get(resource, 0)
    core = defaultdict(list)
    for (index, tick), symbol in metadata["issues"].items():
        resource, _, literal = tasks[index]
        if resource in WEIGHT and (literal is None or charge[literal] == charge[~literal]):
            core[resource, tick].append(symbol)
    deficits = []
    for tick in range(width):
        for resource, weight in WEIGHT.items():
            capacity = CAPACITY[resource]
            missing = model.new_int_var(0, capacity, f"{resource}_idle_{tick}")
            model.add(sum(core[resource, tick]) + missing == capacity)
            deficits.append(weight * missing)
    model.add(sum(deficits) <= idle)


def solve(source, width, idle, budget, previous, wall_seconds, deficits):
    model, metadata = build(source, width, idle)
    if deficits:
        add_deficits(model, source, metadata, width, idle)
    add_hints(model, metadata, previous)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.linearization_level = 2
    if deficits:
        solver.parameters.cp_model_probing_level = 0
        solver.parameters.symmetry_level = 0
        solver.parameters.max_presolve_iterations = 1
        solver.parameters.linearization_level = 1
    solver.parameters.max_deterministic_time = budget
    solver.parameters.max_time_in_seconds = wall_seconds
    status = solver.solve(model)
    result = {
        "source_sha256": SOURCE,
        "horizon": 882,
        "width": width,
        "idle_threshold": idle,
        "status": solver.status_name(status),
        "deterministic_budget": budget,
        "explicit_deficits": deficits,
        "deterministic_time": solver.response_proto.deterministic_time,
        "branches": solver.num_branches,
        "conflicts": solver.num_conflicts,
        "variables": len(model.proto.variables),
        "constraints": len(model.proto.constraints),
    }
    require(status != cp_model.MODEL_INVALID, solver.response_proto.solution_info)
    if status == cp_model.UNKNOWN and solver.wall_time >= wall_seconds:
        result["status"] = "INCOMPLETE_WALL_BACKSTOP"
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        values = list(solver.response_proto.solution)
        original, _ = build(source, width, idle) if deficits else (model, metadata)
        values = values[: len(original.proto.variables)]
        check_assignment(original, values)
        resources, lanes = calendar(source, metadata, width, values)
        realized_idle = WEIGHTED_CAPACITY * width - sum(lanes)
        require(realized_idle <= idle, "witness exceeds requested idle")
        result.update(idle=realized_idle, resources_by_tick=resources, core_lanes_by_tick=lanes)
        bits = sum(value << i for i, value in enumerate(values))
        result["assignment_hex"] = bits.to_bytes((len(values) + 7) // 8, "little").hex()
        previous = {
            name: {key: values[symbol.index] for key, symbol in metadata[name].items()}
            for name in ("thresholds", "guards", "issues")
        }
    return result, previous


def contradicted_choices(source, guard_symbols, values):
    """Return original exactly-one rows whose entire assignment is exposed."""
    failures = {}
    for i, row in enumerate(source.constraints):
        if row.enforcement_literal or not row.HasField("linear"):
            continue
        terms = row.linear
        if (
            list(terms.domain) == [1, 1]
            and terms.vars
            and all(k == 1 for k in terms.coeffs)
            and all(j in guard_symbols for j in terms.vars)
        ):
            assigned = [values[guard_symbols[j].index] for j in terms.vars]
            if sum(assigned) != 1:
                failures[i] = assigned
    return failures


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", type=Path)
    parser.add_argument("--widths", type=int, nargs="+", default=[6, 7, 8])
    parser.add_argument("--idles", type=int, nargs="+", default=[149])
    parser.add_argument("--budget", type=float, default=2)
    parser.add_argument("--wall-seconds", type=float, default=240)
    parser.add_argument("--replay", type=Path)
    parser.add_argument("--warm-start", type=Path)
    parser.add_argument("--deficits", action="store_true")
    args = parser.parse_args()
    source = setup(read_model(args.model), 882)
    if args.replay:
        for line in args.replay.read_text().splitlines():
            record = json.loads(line)
            if "assignment_hex" not in record:
                continue
            require(record["source_sha256"] == SOURCE and record["horizon"] == 882, "different witness source")
            model, metadata = build(source, record["width"], record["idle_threshold"])
            bits = int.from_bytes(bytes.fromhex(record["assignment_hex"]), "little")
            values = [(bits >> i) & 1 for i in range(len(model.proto.variables))]
            check_assignment(model, values)
            resources, lanes = calendar(source, metadata, record["width"], values)
            require(
                resources == record["resources_by_tick"] and lanes == record["core_lanes_by_tick"],
                "calendar differs",
            )
            require(WEIGHTED_CAPACITY * record["width"] - sum(lanes) == record["idle"], "idle count differs")
            print(
                json.dumps(
                    {
                        "width": record["width"],
                        "idle": record["idle"],
                        "verified": True,
                        "violated_native_exact_one_rows": contradicted_choices(source[0], metadata["guards"], values),
                    }
                ),
                flush=True,
            )
        return
    previous = dict.fromkeys(("thresholds", "guards", "issues"), {})
    if args.warm_start:
        valid = [r for line in args.warm_start.read_text().splitlines() if "assignment_hex" in (r := json.loads(line))]
        hint = valid[-1]
        require(hint["source_sha256"] == SOURCE and hint["horizon"] == 882, "different hint source")
        model, metadata = build(source, hint["width"], hint["idle_threshold"])
        bits = int.from_bytes(bytes.fromhex(hint["assignment_hex"]), "little")
        values = [(bits >> i) & 1 for i in range(len(model.proto.variables))]
        check_assignment(model, values)
        previous = {
            name: {key: values[symbol.index] for key, symbol in metadata[name].items()}
            for name in ("thresholds", "guards", "issues")
        }
    for width in args.widths:
        for idle in args.idles:
            result, previous = solve(source, width, idle, args.budget, previous, args.wall_seconds, args.deficits)
            print(json.dumps(result), flush=True)


if __name__ == "__main__":
    main()
