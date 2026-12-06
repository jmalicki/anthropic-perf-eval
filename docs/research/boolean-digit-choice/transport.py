"""Transport checked donor SSA timing into explicit high-FLOW native choices."""

import argparse
from collections import Counter, defaultdict
from functools import cache
from hashlib import sha256
import json
from pathlib import Path
import re
import sys

from cpsat_lab._model import load_model
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model


PORTS = {"cumul_alu", "cumul_valu", "cumul_store", "cumul_load", "cumul_flow"}
CYCLE = re.compile(r"c(\d+)")
sys.setrecursionlimit(10000)


def verify_snapshot(s, data, name_idx, *, base, op_indices, solution):
    if (data / "model.pb").read_bytes() != base:
        raise ValueError("snapshot belongs to another native model")
    shifted = {int(i): dates for i, dates in s["shifted_alu_cycles"].items()}
    for op in s["ssa_ops"]:
        op_id = op["id"]
        i = op_indices[op_id]
        if op_id in shifted:
            model = [solution[name_idx[f"alu_c{i}_{lane}"]] for lane in range(8)]
            if model != shifted[op_id]:
                raise ValueError(("snapshot shifted op index", op_id, i, model, shifted[op_id]))
        elif solution[name_idx[f"c{i}"]] != op["cycle"]:
            raise ValueError(("snapshot issue index", op_id, i, op["cycle"], solution[name_idx[f"c{i}"]]))


def choice_resources(proto):
    groups = []
    for row in proto.constraints:
        if not row.name.startswith("alt_one_"):
            continue
        group = len(groups)
        pair = list(row.exactly_one.literals)
        if (
            row.name != f"alt_one_{group}"
            or row.enforcement_literal
            or [proto.variables[i].name for i in pair] != [f"alt_{group}_0", f"alt_{group}_1"]
        ):
            raise ValueError("unexpected native choice row")
        groups.append(pair)
    if not groups:
        raise ValueError("no native implementation choices were admitted")
    roles = {literal: (g, arm) for g, pair in enumerate(groups) for arm, literal in enumerate(pair)}
    op_roles = {}
    flows = Counter()
    for row in proto.constraints:
        if row.name not in PORTS:
            continue
        for member in row.cumulative.intervals:
            interval = proto.constraints[member]
            start = interval.interval.start
            if len(start.vars) != 1 or list(start.coeffs) != [1] or start.offset:
                raise ValueError("unexpected resource clock form")
            clock = proto.variables[start.vars[0]].name
            guards = list(interval.enforcement_literal)
            if len(guards) == 1 and guards[0] in roles and (match := CYCLE.fullmatch(clock)):
                role = roles[guards[0]]
                i = int(match[1])
                if op_roles.setdefault(i, role) != role:
                    raise ValueError("conflicting option ownership")
                if row.name == "cumul_flow":
                    flows[role] += 1
    return groups, op_roles, flows


def choice_program(proto, originals, alternates):
    names = {v.name: i for i, v in enumerate(proto.variables)}
    groups, op_roles, flows = choice_resources(proto)
    roles = {literal: (g, arm) for g, pair in enumerate(groups) for arm, literal in enumerate(pair)}
    choices = [int(flows[g, 1] > flows[g, 0]) for g in range(len(groups))]
    original = originals["ssa_ops"]
    root_ids = {op["id"] for op in original}
    appendix = sorted((op for op in alternates["ssa_ops"] if op["id"] not in root_ids), key=lambda op: op["id"])
    expanded = original + appendix
    if len(expanded) != sum(CYCLE.fullmatch(op.name) is not None for op in proto.variables):
        raise ValueError("materialized projection does not cover the expanded model op list")
    enabled = [
        (i, op) for i, op in enumerate(expanded) if i not in op_roles or choices[op_roles[i][0]] == op_roles[i][1]
    ]
    selected = {literal: int(arm == choices[g]) for literal, (g, arm) in roles.items()}
    return expanded, enabled, selected, choices, names, groups, op_roles


def structural_keys(ops, groups):
    def operand_id(src):
        v = src["VReg"]
        return f"v{v['id']}_{v['width'][0]}"

    defs = {}
    for op in ops:
        if dest := op.get("dest"):
            if dest in defs:
                raise ValueError(f"multiple writes to {dest}")
            defs[dest] = op
    lane_owner = defaultdict(list)
    for group, lanes in groups.items():
        name = f"v{group}_v"
        if name not in defs:
            continue
        for lane, scalar in enumerate(lanes):
            lane_owner[f"v{scalar}_s"].append((name, lane))

    def digest(value):
        return sha256(json.dumps(value, separators=(",", ":"), sort_keys=True).encode()).hexdigest()

    def opcode(op):
        return {"select_choice": "vselect", "const_choice": "const"}.get(op["opcode"], op["opcode"])

    @cache
    def val(reg):
        if reg in defs:
            return expression(defs[reg])
        if reg.endswith("_v") and reg[1:-2] in groups:
            return digest(("collect", [val(f"v{i}_s") for i in groups[reg[1:-2]]]))
        owners = lane_owner.get(reg, [])
        if len(owners) == 1:
            group, idx = owners[0]
            return digest(("lane", idx, val(group)))
        return digest(("input", reg))

    def expression(op):
        sem = opcode(op)
        operands = [val(operand_id(s)) if "VReg" in s else digest(s) for s in op["srcs"]]
        if sem in ("+", "*", "^", "&", "|", "=="):
            operands.sort()
        if sem == "multiply_add":
            operands[:2] = sorted(operands[:2])
        # Include the memory observation ownership for loads to distinguish equal
        # addresses used in different epochs.
        scope = op["source_info"] if sem in ("load", "load_offset", "vload", "store", "vstore") else None
        return digest((sem, operands, scope))

    return {
        op["id"]: (
            expression(op),
            op.get("dest", "").split("_")[-1] if op.get("dest") else None,
            tuple(op["source_info"].get(k) for k in ("phase", "round", "group", "tree_depth")),
        )
        for op in ops
    }


def physical_lanes(donor):
    vectors = {
        op["id"]: op for op in donor["ssa_ops"] if op["engine"] == "valu" and (op.get("dest") or "").endswith("_v")
    }
    lanes = defaultdict(dict)
    for op in donor["ops"]:
        owner, lane = divmod(op["id"], 1000)
        if op["engine"] == "alu" and lane < 8 and owner in vectors and op["opcode"] == vectors[owner]["opcode"]:
            if lane in lanes[owner]:
                raise ValueError("duplicate physical shift lane")
            lanes[owner][lane] = op["cycle"]
    if len(lanes) != donor["valu_shifted"] or any(len(one) != 8 for one in lanes.values()):
        raise ValueError("physical shift census differs from the typed output")
    result = {i: [one[lane] for lane in range(8)] for i, one in lanes.items()}
    if any(result[int(i)] != dates for i, dates in donor["shifted_alu_cycles"].items()):
        raise ValueError("physical shift lane clocks differ from the explicit spread dates")
    return result


def transported_pins(proto, snapshots, donor, base):
    sources = [json.loads((d / "schedule.json").read_bytes()) for d in snapshots]
    a, b = sources
    expanded, active, selected, choices, names, groups, op_roles = choice_program(proto, a, b)
    indices = {op["id"]: i for i, op in enumerate(expanded)}
    for source, directory in zip(sources, snapshots, strict=True):
        solution = json.loads((directory / "solution.json").read_bytes())
        verify_snapshot(source, directory, names, base=base, op_indices=indices, solution=solution)
    target_lanes = a["vector_group_lanes"] | b["vector_group_lanes"]
    left_ops = [op for _, op in active]
    target_keys = structural_keys(left_ops, target_lanes)
    donor_keys = structural_keys(donor["ssa_ops"], donor["vector_group_lanes"])
    seen, seen_target = defaultdict(list), Counter(target_keys.values())
    for op in donor["ssa_ops"]:
        seen[donor_keys[op["id"]]].append(op)
    shifted = physical_lanes(donor)
    const_phys = {op["from_const_choice"]: op for op in donor["ops"] if "from_const_choice" in op}
    select_phys = defaultdict(list)
    for op in donor["ops"]:
        if "from_select_choice" in op:
            select_phys[op["from_select_choice"]].append(op)
    pins = dict(selected)
    matches, misses, kinds = Counter(), Counter(), Counter()

    def pin(name, value):
        if name not in names:
            return
        j = names[name]
        pairs = iter(proto.variables[j].domain)
        if not any(lo <= value <= hi for lo, hi in zip(pairs, pairs)):
            kinds["outside_domain"] += 1
            return
        pins[j] = value
        kinds[re.sub(r"\d+", "", name)] += 1

    for i, target in active:
        key = target_keys[target["id"]]
        candidates = seen[key]
        if len(candidates) != 1 or seen_target[key] != 1:
            misses[target["opcode"]] += 1
            continue
        donor_op = candidates[0]
        matches[target["opcode"]] += 1
        donor_id = donor_op["id"]
        lane_dates = shifted.get(donor_id)
        if f"shift_{i}" in names:
            pin(f"shift_{i}", int(lane_dates is not None))
            if lane_dates:
                for lane, date in enumerate(lane_dates):
                    pin(f"alu_c{i}_{lane}", date)
        if not lane_dates:
            pin(f"c{i}", donor_op["cycle"])
        if target["opcode"] == "select_choice" and donor_id in select_phys:
            pin(f"select_choice_{i}", int(any(op["opcode"] == "multiply_add" for op in select_phys[donor_id])))
        if target["opcode"] == "const_choice" and donor_id in const_phys:
            engine = const_phys[donor_id]["engine"]
            if engine in ("load", "flow"):
                choice = int(engine == "flow")
                pin(f"const_choice_{i}", choice)
                for k in range(len(target.get("const_encodings", ()))):
                    pin(f"const_choice_enc_{i}_{k}", int(k == choice))
    report = {
        "active_ops": len(active),
        "matched_ops": sum(matches.values()),
        "matches": dict(matches),
        "misses": dict(misses),
        "chosen_by_option": choices,
        "pins": dict(kinds),
    }
    return pins, report, names, groups, op_roles


def first_linear_conflicts(proto, pins):
    known = {
        i: var.domain[0]
        for i, var in enumerate(proto.variables)
        if len(var.domain) == 2 and var.domain[0] == var.domain[1]
    }
    known.update(pins)

    def literal(j):
        if j >= 0:
            return known.get(j)
        if ~j not in known:
            return None
        return 1 - known[~j]

    failures = []
    for row in proto.constraints:
        if not row.HasField("linear") or not all(literal(j) == 1 for j in row.enforcement_literal):
            continue
        terms = row.linear
        if not all(j in known for j in terms.vars):
            continue
        value = sum(known[j] * coefficient for j, coefficient in zip(terms.vars, terms.coeffs, strict=True))
        pairs = iter(terms.domain)
        if not any(lo <= value <= hi for lo, hi in zip(pairs, pairs)):
            failures.append(
                (row.name, value, list(terms.domain), [(proto.variables[j].name, known[j]) for j in terms.vars])
            )
    return failures


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("export", type=Path)
    parser.add_argument("donor", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--budget", type=float, default=2.0)
    parser.add_argument("--radius", type=int, default=0)
    parser.add_argument("--cap", type=int)
    parser.add_argument("--mix", nargs=2, type=int, metavar=("MIN", "MAX"))
    args = parser.parse_args()
    raw = (args.export / "model.pb").read_bytes()
    model = cp_model_pb2.CpModelProto.FromString(raw)
    if args.budget <= 0 or args.radius < 0 or (args.cap is not None and args.cap <= 0):
        parser.error("budget and cap must be positive, and the clock radius nonnegative")
    donor_raw = args.donor.read_bytes()
    donor = json.loads(donor_raw)
    pins, report, names, groups, op_roles = transported_pins(
        model, (args.export / "original", args.export / "placed"), donor, raw
    )
    eligible = {g for g, arm in enumerate(report["chosen_by_option"]) if arm}
    flex = {j for g in eligible for j in groups[g]} if args.mix else set()
    if args.mix:
        if not 0 <= args.mix[0] <= args.mix[1] <= len(eligible):
            parser.error("mixed count leaves the open choice menu")
        count = model.constraints.add().linear
        count.vars.extend(groups[g][1] for g in sorted(eligible))
        count.coeffs.extend(1 for g in eligible)
        count.domain.extend(args.mix)
        pins = {j: value for j, value in pins.items() if j not in flex}
        report["mixed_flow_range"] = args.mix
    report["donor_sha256"] = sha256(donor_raw).hexdigest()
    report["budget"] = args.budget
    report["cap"] = args.cap or donor["total_cycles"]
    report["radius"] = args.radius
    conflicts = first_linear_conflicts(model, pins)
    report["linear_conflict_count"] = len(conflicts)
    report["linear_conflict_examples"] = conflicts[:8]
    print(json.dumps(report), flush=True)
    model.ClearField("objective")
    model.ClearField("solution_hint")
    for j, value in pins.items():
        row = model.constraints.add()
        clock = CYCLE.fullmatch(model.variables[j].name)
        if clock and (role := op_roles.get(int(clock[1]))) and groups[role[0]][role[1]] in flex:
            row.enforcement_literal.append(groups[role[0]][role[1]])
        row.linear.vars.append(j)
        row.linear.coeffs.append(1)
        delta = args.radius if re.fullmatch(r"c\d+|alu_c\d+_\d+", model.variables[j].name) else 0
        row.linear.domain.extend((value - delta, value + delta))
        model.solution_hint.vars.append(j)
        model.solution_hint.values.append(value)
    obj = model.constraints.add().linear
    obj.vars.append(names["makespan"])
    obj.coeffs.append(1)
    obj.domain.extend((0, report["cap"]))

    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = args.budget
    solver.parameters.max_time_in_seconds = 120
    status = solver.solve(load_model(model))
    if status == cp_model.MODEL_INVALID:
        raise ValueError(solver.response_proto.solution_info)
    values = list(solver.response_proto.solution)
    report.update(
        status=solver.status_name(status),
        deterministic=solver.response_proto.deterministic_time,
        branches=solver.num_branches,
        info=solver.response_proto.solution_info,
        model_sha256=sha256(raw).hexdigest(),
        cycles=values[names["makespan"]] if values else None,
    )
    if values:
        report["selected"] = [int(values[pair[1]]) for pair in groups]
    args.out.mkdir(exist_ok=False)
    (args.out / "receipt.json").write_text(json.dumps(report, indent=2) + "\n")
    if values:
        (args.out / "model.pb").write_bytes(raw)
        (args.out / "solution.json").write_text(json.dumps(values))
    print(json.dumps(report), flush=True)


if __name__ == "__main__":
    main()
