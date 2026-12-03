"""Synthesize signed packet records and replay their complete native schedules.

Run 'propose' under solver slot S and 'measure' under a build slot.
"""

import argparse
import json
from pathlib import Path


def propose(depth, capacity, reserved, limit, budget):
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
    model.maximize(parent_direct + child_direct)
    # Removing each returned assignment includes both field orders and both signed steps.
    keys = [block, pitch, window, *steps, *parent, *child]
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
            "signed_steps": list(map(value, steps)),
            "starts": list(map(value, starts)),
            "parent_fields": words[:3],
            "descendant_fields": [words[i : i + 3] for i in range(3, 15, 3)],
        }
        records.append(dict(depth=depth, offset=value(offset), lease_values=True, fields=words[:3], shared=layout))
        model.add_forbidden_assignments(keys, [list(map(value, keys))])
    return dict(records=records, deterministic_time=consumed, final_status=status, exhausted=status == "INFEASIBLE")


def measure(record, plan, directory, tag):
    """Replay a proposed D5 record on the full graded seed with D3 triples and D9 carry."""
    from scripts.research.greedy_neighbourhood import build_one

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
        report = propose(args.depth, args.capacity, args.reserved, args.limit, args.dtime)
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
