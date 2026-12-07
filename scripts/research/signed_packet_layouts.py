"""Synthesize signed packet records and replay their complete native schedules.

Run 'propose' under solver slot S and 'measure' under a build slot.
"""

import argparse
import json
from pathlib import Path


def suffix_timing(cp_model, model, schedule, paired):
    """Price optional extra FLOW in a measured narrow seed without freezing emitted code."""
    ops = schedule["ssa_ops"]
    by_reg = {op["dest"]: op for op in ops if op.get("dest")}

    def ready(op):
        reg = op["srcs"][0]["VReg"]["id"]
        return by_reg[f"v{reg}_v"]["cycle"] + 1

    occupied = {op["cycle"] for op in schedule["ops"] if op["engine"] == "flow"}
    seed_cycles = max(op["cycle"] for op in schedule["ops"]) + 1
    # Beyond the seed, even all 64 extra unit jobs have room.
    horizon = seed_cycles + 2 * 32 + 1
    free_slots = sorted(set(range(horizon)) - occupied)
    flags = []
    starts = []
    delay = model.new_int_var(0, horizon, "suffix_max_delay")
    for group in range(32):
        region = [
            op
            for op in ops
            if (op.get("region") or {}).get("group") == group
            and op["region"]["round"] == 9
            and op["region"]["kind"] == "tree_access:gather"
        ]
        (high,) = [op for op in region if op["opcode"] == "vselect"]
        (pointer,) = [op for op in region if op["opcode"] == "multiply_add" and op.get("var_type") == "address"]
        deadline = min(op["cycle"] for op in region if op["opcode"] == "vload") - 3
        selected = model.new_bool_var(f"paired_group_{group}")
        flags.append(selected)
        slots = []
        for name, earliest in (("early", ready(high)), ("late", ready(pointer))):
            # Optional intervals use the domain of free slots in the seed. A late
            # readout can delay the seed's loads, so every subset remains feasible.
            domain = [x for x in free_slots if x >= earliest]
            t = model.new_int_var_from_domain(cp_model.Domain.from_values(domain), f"{name}_{group}")
            starts.append(model.new_optional_fixed_size_interval_var(t, 1, selected, f"{name}_job_{group}"))
            slots.append(t)
        model.add(slots[1] > slots[0]).only_enforce_if(selected)
        model.add(delay >= slots[1] - deadline).only_enforce_if(selected)
    model.add_no_overlap(starts)
    model.add(paired == sum(flags))
    # A delayed local read can shift successor work. Treat the worst displacement
    # as a ranking penalty; the full scheduler reassigns all original operations.
    return flags, delay


def propose(depth, capacity, reserved, limit, budget, joint=False, timing=None):
    """Enumerate physical layouts, preferring records with direct child selects."""
    from ortools.sat.python import cp_model

    model = cp_model.CpModel()
    parents = 1 << depth
    pitch = model.new_int_var(15, 32, "row_words")
    block = model.new_int_var((reserved + 7) // 8, capacity // 8, "offset_vectors")
    offset = 8 * block
    model.add(offset + parents * pitch <= capacity)
    window = model.new_int_var(0, 31, "parent_window")
    steps = [model.new_int_var(-31, 31, side) for side in ("right_step", "left_step")]
    starts = [model.new_int_var(0, 31, path) for path in ("LL", "LR", "RL", "RR")]
    if joint:
        # The auxiliary D7 displacement is inverted modulo 2^32 at D9.
        stride = model.new_int_var_from_domain(cp_model.Domain.from_values(list(range(-31, 32, 2))), "digit_stride")
        for i, start in enumerate(starts):
            model.add(start == starts[3] + (3 - i) * stride)
        zero = model.new_bool_var("zero_displacement")
        model.add(starts[3] == window).only_enforce_if(zero)
        model.add(starts[3] != window).only_enforce_if(zero.Not())
        paired = model.new_int_var(0, 32, "fully_selected_low_digit_groups")
    else:
        for i, start in enumerate(starts):
            model.add(start == window + steps[int(i < 2)] * (int(i % 2 == 0) - 2))

    def roles(name):
        fields = [model.new_int_var(0, 7, f"{name}_{role}") for role in ("node", "left", "right")]
        direct = model.new_bool_var(f"{name}_direct")
        model.add_allowed_assignments(
            [*fields[1:], direct],
            [(l, r, int((l, r) in ((0, 1), (6, 7)))) for l in range(8) for r in range(8) if l != r],
        )
        return fields, direct

    parent, parent_direct = roles("parent")
    child, child_direct = roles("child")
    slots = []
    for start, fields in [(window, parent), *((s, child) for s in starts)]:
        model.add(start < pitch)
        model.add(offset + (parents - 1) * pitch + start + 8 <= capacity)
        for field in fields:
            slot = model.new_int_var(0, 31, f"word_{len(slots)}")
            model.add(slot == start + field)
            model.add(slot < pitch)
            slots.append(slot)
    model.add_all_different(slots)
    if joint:
        if depth != 5 or capacity != 512 or reserved != 24:
            raise ValueError("paid model calibrated for D3/D5, 32 groups and 512 memory words")
        # Common exterior and all setup are calibrated from the emitted 894 direct seed.
        # Ordinary readout pays 16 lanes and frees one FLOW per group. Reusing the
        # D7 digit saves one D9 FMA, plus one per paired group at a cost of two FLOW.
        nondirect = 2 - parent_direct - child_direct
        lanes = 53255 + 512 * nondirect - 256 - 8 * paired
        flow = 844 - 32 * nondirect - 32 * zero + 2 * paired
        cycles = model.new_int_var(0, 2048, "estimated_issue_cycles")
        model.add(60 * cycles >= lanes)
        model.add(cycles >= flow)
        model.add(2 * cycles >= 1658)
        model.add(2 * cycles >= 95)
        flags = []
        if timing:
            flags, delay = suffix_timing(cp_model, model, timing, paired)
            model.minimize(100000 * (cycles + delay) + lanes)
        else:
            model.minimize(100000 * cycles + lanes)
    else:
        model.maximize(parent_direct + child_direct)
    # Exclude the complete physical and site assignment, preserving other assignments.
    keys = [block, pitch, window, *parent, *child, *([stride, starts[3], paired] if joint else steps)]
    if joint and timing:
        keys.extend(flags)
    records = []
    consumed = 0.0
    status = "UNKNOWN"
    while len(records) < limit and consumed < budget:
        solver = cp_model.CpSolver()
        solver.parameters.num_workers = 1
        solver.parameters.max_deterministic_time = budget - consumed
        code = solver.solve(model)
        status = solver.status_name(code)
        consumed += solver.response_proto.deterministic_time
        if code not in (cp_model.FEASIBLE, cp_model.OPTIMAL):
            break
        value = solver.value
        words = list(map(value, slots))
        layout = {
            "row_words": value(pitch),
            "legacy_start": value(window),
            "starts": list(map(value, starts)),
            "parent_fields": words[:3],
            "descendant_fields": [words[i : i + 3] for i in range(3, 15, 3)],
        }
        if joint:
            layout["joint_digit_stride"] = value(stride)
        else:
            layout["signed_steps"] = list(map(value, steps))
        record = dict(depth=depth, offset=value(offset), lease_values=True, fields=words[:3], shared=layout)
        if joint:
            record = {
                "record": record,
                "pair_groups": value(paired),
                "estimated_lanes": value(lanes),
                "estimated_flow": value(flow),
                "estimated_issue_cycles": value(cycles),
            }
        if joint and timing:
            record["pair_sites"] = [i for i, flag in enumerate(flags) if value(flag)]
            record["estimated_suffix_delay"] = value(delay)
        records.append(record)
        model.add_forbidden_assignments(keys, [list(map(value, keys))])
    return dict(records=records, deterministic_time=consumed, final_status=status, exhausted=status == "INFEASIBLE")


def measure(record, plan, directory, tag):
    """Replay a proposed D5 record on the full graded seed with D3 triples and D9 carry."""
    from scripts.research.greedy_neighbourhood import build_one

    pair_groups = record.get("pair_groups", 0)
    pair_sites = record.get("pair_sites", range(pair_groups))
    record = record.get("record", record)
    if (record["depth"], plan["rounds"], plan["groups"], plan["forest_height"]) != (5, 16, 32, 10):
        raise ValueError("full replay requires D5, 16 rounds, 32 groups, height 10")
    layout = record["shared"]
    direct_rounds = set()
    for rnd, (base, fields) in enumerate(
        [(layout["legacy_start"], layout["parent_fields"]), (layout["starts"][0], layout["descendant_fields"][0])],
    ):
        if (fields[1] - base, fields[2] - base) in ((0, 1), (6, 7)):
            direct_rounds.add(6 + 2 * rnd)
    seed = plan["build_options"]
    settings = seed | {
        "packet_records": [dict(depth=3, offset=0, fields=[2, 0, 1]), record],
        "packet_address_reuse_prefix": [32 if i in (5, 9) else 0 for i in range(16)],
        "packet_strided_selects": [
            site for site in seed["packet_strided_selects"] if site[0] not in (6, 8) or site[0] in direct_rounds
        ],
    }
    if pair_groups:
        settings["packet_address_full_bias_sites"] = list(seed.get("packet_address_full_bias_sites", [])) + [
            [9, g] for g in pair_sites
        ]
    row = build_one(
        plan | settings | {"build_options": settings},
        settings,
        16,
        directory,
        tag,
        plan["incumbent"]["address_encoding"],
    )
    tape = row.pop("instrs", [])
    row.pop("options", None)
    row.pop("build_s", None)
    row["ports"] = {
        engine: sum(len(cycle.get(engine, [])) for cycle in tape) for engine in ("alu", "valu", "load", "store", "flow")
    }
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="action", required=True)
    generate = subs.add_parser("propose")
    generate.add_argument("--joint", action="store_true")
    generate.add_argument("--timing-seed", type=Path)
    generate.add_argument("--depth", type=int, default=5)
    generate.add_argument("--capacity", type=int, default=512)
    generate.add_argument("--reserved", type=int, default=24)
    generate.add_argument("--limit", type=int, default=4)
    generate.add_argument("--dtime", type=float, default=10)
    generate.add_argument("--output", type=Path, required=True)
    replay = subs.add_parser("measure")
    replay.add_argument("--input", type=Path, required=True)
    replay.add_argument("--plan", type=Path, default=Path("docs/studies/stage1-graded-885-plan.json"))
    replay.add_argument("--directory", type=Path, required=True)
    args = parser.parse_args()
    if args.action == "propose":
        if not (0 <= args.depth <= 10 and 0 <= args.reserved <= args.capacity and args.limit > 0 and args.dtime > 0):
            parser.error("invalid geometry, limit or deterministic budget")
        report = propose(
            args.depth,
            args.capacity,
            args.reserved,
            args.limit,
            args.dtime,
            args.joint,
            json.loads(args.timing_seed.read_text()) if args.timing_seed else None,
        )
        args.output.write_text(json.dumps(report, indent=2) + "\n")
    else:
        records = json.loads(args.input.read_text())["records"]
        plan = json.loads(args.plan.read_text())
        args.directory.mkdir(parents=True, exist_ok=True)
        rows = []
        for i, record in enumerate(records):
            row = measure(record, plan, args.directory, f"layout-{i}")
            rows.append({"record": record, "run": row})
            print(i, row, flush=True)
        (args.directory / "results.json").write_text(json.dumps(rows, indent=2) + "\n")


if __name__ == "__main__":
    main()
