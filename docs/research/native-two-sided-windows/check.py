"""Separate fixed-tape resource windows from the corresponding open native model."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import re

from google.protobuf import text_format
from ortools.sat import cp_model_pb2 as pb
from ortools.sat.python import cp_model

from scripts.research.choice_window_inventory import inventory
from scripts.research.cpsat_schedule_crossover import verify_assignment

CLOCK = re.compile(r"(?:c\d+|completion_c\d+|alu_c\d+_\d+|fma_cycle_\d+|cse_sub_cycle_\d+|max_cycle|makespan)")
SELECTOR = re.compile(r"(?:shift_\d+|select_choice_\d+)")


def native(path, target, first, last, *, assignment_path=None):
    data = path.read_bytes()
    model = pb.CpModelProto.FromString(data)
    (end,) = (i for i, v in enumerate(model.variables) if v.name == "makespan")
    clocks = [i for i, v in enumerate(model.variables) if CLOCK.fullmatch(v.name)]
    selectors = [i for i, v in enumerate(model.variables) if list(v.domain) == [0, 1] and SELECTOR.fullmatch(v.name)]
    choices = [i for i, row in enumerate(model.constraints) if row.HasField("exactly_one")]
    if choices:
        raise ValueError("expected native shift/select encodings without additional alternative groups")
    resources = {row.name: i for i, row in enumerate(model.constraints) if row.HasField("cumulative")}
    (floor,) = (row.linear.domain[0] for row in model.constraints if row.name == "makespan_ge_static_headtail")

    def priced(release, lag, resources):
        options = dict(end=end, resources=resources, exactly_one=(), binary_groups=selectors, clocks=clocks)
        w = inventory(model, **options, release=release, tails=(lag,))[lag]
        return {
            "release": release,
            "finish_lag": lag,
            "common_work": w.common,
            "capacity_per_tick": w.capacity,
            "conditional_price_counts": dict(sorted(Counter(w.prices.values()).items())),
        }

    hint = dict(zip(model.solution_hint.vars, model.solution_hint.values, strict=True))
    assignment = []
    for i, variable in enumerate(model.variables):
        if i in hint:
            assignment.append(hint[i])
        elif list(variable.domain) == [variable.domain[0]] * 2:
            assignment.append(variable.domain[0])
        else:
            raise ValueError(f"unhinted non-singleton variable: {variable.name}")
    verify_assignment(model, assignment)
    if assignment_path:
        assignment_path.write_text(json.dumps(assignment) + "\n")
    valu = {resources["cumul_valu"]: 1}
    joint = {resources["cumul_valu"]: 8, resources["cumul_alu"]: 1}
    result = {
        "sha256": sha256(data).hexdigest(),
        "variables": len(model.variables),
        "constraints": len(model.constraints),
        "capacity_floor": model.variables[end].domain[0],
        "projected_floor": floor,
        "verified_native_hint": assignment[end],
        "raw_fixed_window_valu": priced(first, target - last, valu),
        "raw_fixed_window_arithmetic": priced(first, target - last, joint),
        "native_arithmetic_window": priced(1, 2, joint),
    }
    w = result["native_arithmetic_window"]
    assert floor == 2 + (w["common_work"] + w["capacity_per_tick"] - 1) // w["capacity_per_tick"]
    return result


def tape_counts(tape):
    ports = Counter(engine for bundle in tape for engine, slots in bundle.items() for _ in slots)
    return {
        "instruction_sha256": sha256(json.dumps(tape, separators=(",", ":")).encode()).hexdigest(),
        "ports": dict(sorted(ports.items())),
        "pooled_arithmetic_lanes": ports["alu"] + 8 * ports["valu"],
    }


def fixed(path):
    from scripts.kernel_lift import asap, condense, heights
    from scripts.research.core_guided_retiming import ExtendedHeader, lift_tape
    from scripts.research.retiming_windows import mandatory_window_floor, verify_mandatory_window_proof
    from scripts.reschedule_kernel import capacity_window_floor
    from verification.memory_alias import load_kernel

    tape, layout = load_kernel(str(path))
    graph = lift_tape(tape, [layout, ExtendedHeader(layout.forest_height, layout.batch_size, layout.rounds)])

    def find():
        group = condense(graph)
        head, tail = asap(graph, group), heights(graph, group)
        lower = capacity_window_floor(graph, head, tail, set())["bound"]
        witness = mandatory_window_floor(graph, group, head, tail, set(), set(), lower=lower, horizon=len(tape))
        return witness, head, tail

    witness, _, _ = find()
    floor = verify_mandatory_window_proof(graph, witness)
    first, last, target = (witness[key] for key in ("first_tick", "last_tick", "target"))
    members = [row["index"] for row in witness["operations"]]
    opcodes = dict(sorted(Counter(graph.ops[i].slot[0] for i in members).items()))
    edges = len(graph.edges)
    graph.edges = {edge: lag for edge, lag in graph.edges.items() if edge in graph.raw or edge in graph.memory}
    relaxed, head, tail = find()
    return {
        "cycles": len(tape),
        **tape_counts(tape),
        "floor": floor,
        "target": target,
        "first": first,
        "last": last,
        "issues": len(members),
        "slots": witness["available_slots"],
        "opcodes": opcodes,
        "removed_scratch_ordering_edges": edges - len(graph.edges),
        "members_still_inside": sum(first <= head[i] and target - tail[i] <= last for i in members),
        "relaxed_fixed_floor": relaxed["bound"],
    }


def physical(directory):
    from scripts.memory_contract_report import report
    from solver.count_bounds.replay import simulate_samples
    from verification.kernel_dataflow import check, format_report

    path = directory / "kernel.json"
    kernel = json.loads(path.read_bytes())
    c = check(kernel, json.loads((directory / "ssa.json").read_bytes()))
    if not c.ok:
        raise ValueError(format_report(c))
    frame = report(path, layouts="all")
    if not frame["ok"]:
        raise ValueError(str(frame["violations"]))
    physical = simulate_samples(kernel, seeds=(123, 9241))
    stats = json.loads((directory / "stats.json").read_bytes())
    tape = kernel["instrs"]
    assert physical["cycles"] == len(tape)
    return {
        "cycles": physical["cycles"],
        "samples": physical["samples"],
        "peak_live": stats["peak_live"],
        "max_addr": stats["max_addr"],
        **tape_counts(tape),
    }


def reduced():
    """A fixed VALU bottleneck disappears when a legal scalar form stays open."""
    model = cp_model.CpModel()
    end = model.new_int_var(3, 5, "makespan")
    a = model.new_int_var(1, 3, "a")
    b = model.new_int_var(1, 3, "b")
    vector, scalar = model.new_bool_var("valu"), model.new_bool_var("alu")
    choice = model.add_exactly_one(vector, scalar)
    model.add(end >= a + 2)
    model.add(end >= b + 2)
    fixed_issue = model.new_fixed_size_interval_var(a, 1, "mandatory-valu")
    optional_valu = model.new_optional_fixed_size_interval_var(b, 1, vector, "optional-valu")
    optional_alu = model.new_optional_fixed_size_interval_var(b, 1, scalar, "optional-8-alu")
    val = model.add_cumulative([fixed_issue, optional_valu], [1, 1], 1)
    model.add_cumulative([optional_alu], [8], 8)
    model.minimize(end)
    src = text_format.Parse(str(model.proto), pb.CpModelProto())
    bound = inventory(
        src,
        end=end.index,
        resources={val.index: 1},
        exactly_one=(choice.index,),
        binary_groups=(),
        release=1,
        tails=(2,),
    )[2]
    assert bound.common == 1 and bound.prices == {vector.index: 1}

    rows = {}
    for name in ("fixed-valu", "open", "open-priced"):
        changed = model.clone()
        if name == "fixed-valu":
            changed.add(changed.get_bool_var_from_proto_index(vector.index) == 1)
        elif name == "open-priced":
            changed.add(
                changed.get_int_var_from_proto_index(end.index)
                >= 3 + changed.get_bool_var_from_proto_index(vector.index)
            )
        solver = cp_model.CpSolver()
        solver.parameters.num_workers = 1
        solver.parameters.random_seed = 0
        solver.parameters.max_deterministic_time = 0.25
        status = solver.solve(changed)
        assert status == cp_model.OPTIMAL
        rows[name] = {
            "cycles": int(solver.objective_value),
            "bound": int(solver.best_objective_bound),
            "scalar": bool(solver.value(changed.get_bool_var_from_proto_index(scalar.index))),
            "deterministic_time": solver.response_proto.deterministic_time,
        }
    assert [row["cycles"] for row in rows.values()] == [4, 3, 3]
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("native", "fixed", "physical", "reduced"))
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--terminal", type=Path)
    parser.add_argument("--terminal-assignment", type=Path)
    parser.add_argument("--lowered", type=Path)
    args = parser.parse_args()
    if args.mode == "reduced":
        evidence = reduced()
    elif args.mode == "physical":
        if args.lowered is None:
            parser.error("the lowered replay directory is needed")
        evidence = physical(args.lowered)
    else:
        if args.baseline is None or args.terminal is None:
            parser.error("both arms are needed")
        if args.mode == "native":
            evidence = {
                "baseline": native(args.baseline, 887, 181, 643),
                "terminal": native(args.terminal, 951, 417, 886, assignment_path=args.terminal_assignment),
            }
        else:
            evidence = {"baseline": fixed(args.baseline), "terminal": fixed(args.terminal)}
    print(json.dumps(evidence, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
