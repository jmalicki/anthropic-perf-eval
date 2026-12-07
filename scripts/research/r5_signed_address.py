"""Price a compact signed descendant layout against the ordinary native plan."""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path

from scripts.research.solver_budget import budget_stop

PLAN = Path("docs/studies/stage1-graded-883-plan.json")
BASE_ARMS = (
    "pinned",
    "linear",
    "linear-without-r7-carry",
    "signed",
    "signed-select",
    "ancestor-carry",
    "ancestor-carry-pinned",
)


def place(*, limit=120, parents=8, width=3, dtime=1.0, source_offset=None, steps=None):
    """Place five bands and require each setup store to own a full vector block."""
    from ortools.sat.python import cp_model

    band_words = parents * width
    if limit < band_words or band_words % 8:
        raise ValueError("expected full aligned bands within the available storage")
    model = cp_model.CpModel()
    base = 8 * model.new_int_var(0, (limit - band_words) // 8, "base_block")
    scale = [model.new_int_var(-limit, limit, f"step_{high}") for high in range(2)]
    bands = [model.new_fixed_size_interval_var(base, band_words, "parent")]
    for high in range(2):
        for low in range(2):
            start = 8 * model.new_int_var(0, (limit - band_words) // 8, f"child_block_{high}_{low}")
            model.add(start == base + scale[high] * (low - 2))
            bands.append(model.new_fixed_size_interval_var(start, band_words, f"child_{high}_{low}"))
    model.add_no_overlap(bands)
    if source_offset is not None:
        model.add(base == source_offset)
    if steps is None:
        model.add(scale[0] > scale[1])
    else:
        for var, fixed in zip(scale, steps, strict=True):
            model.add(var == fixed)
    model.minimize(base)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = dtime
    status = solver.solve(model)
    name = solver.status_name(status)
    response = solver.response_proto
    result = {
        "status": name,
        "deterministic_time": response.deterministic_time,
        "dtime_cap": dtime,
        "stop": budget_stop(name, response.deterministic_time, dtime, response.wall_time, float("inf")),
    }
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        start = solver.value(base)
        signed = [solver.value(var) for var in scale]
        offsets = [start + step * (low - 2) for step in signed for low in range(2)]
        result.update(source_offset=start, steps=signed, child_offsets=offsets, setup_stores=5 * band_words // 8)
    return result


def build_options(plan, arm, layout):
    options = dict(plan["build_options"])
    palette = arm.startswith("ancestor-palette-")
    if arm in ("pinned", "ancestor-carry-pinned") or (palette and "default" not in arm):
        options["address_forms"] = {
            f"r3.g{group}": form for group, form in enumerate(plan["incumbent"]["address_encoding"])
        }
    if arm in ("pinned", "linear"):
        return options
    reuse = list(options["packet_address_reuse_prefix"])
    reuse[7] = 0
    if arm.startswith(("signed", "ancestor")):
        source, child, later = [dict(record) for record in options["packet_records"]]
        source["offset"] = layout["source_offset"]
        child["offset"] = min(layout["child_offsets"])
        child["bilinear"] = {
            "strides": layout["steps"],
            "source_offset": source["offset"],
            "source_stride": 3,
        }
        child["digit_flow"] = arm != "signed"
        options["packet_records"] = [source, child, later]
        options["packet_address_full_bias_sites"] = []
        reuse[5] = 0
        if arm.startswith("ancestor"):
            reuse[7] = plan["build_options"]["packet_address_reuse_prefix"][7]
        if palette:
            prefix = int(arm.rsplit("-", 1)[1])
            options["packet_address_full_bias_sites"] = [[7, group] for group in range(prefix)]
    options["packet_address_reuse_prefix"] = reuse
    return options


def region(op):
    source = op.get("region") or {}
    return source.get("round"), source.get("group"), source.get("kind")


def census(schedule):
    ops = {op["id"]: op for op in schedule["ssa_ops"]}
    readers = defaultdict(set)
    alternative_readers = defaultdict(set)
    physical = {
        (op["cycle"], op["writes"][0]): op["opcode"]
        for op in schedule["ops"]
        if op["opcode"] in ("vselect", "multiply_add") and op["writes"]
    }
    for op in ops.values():
        for predecessor in op.get("dep_ids", ()):
            readers[predecessor].add(op["id"])
        for key in ("vselect_only_deps", "fma_only_deps"):
            for predecessor in op.get(key, ()):
                alternative_readers[predecessor].add(op["id"])
    for use in schedule.get("auxiliary_uses", ()):
        for reg in use["reads"]:
            readers[reg].add(use["op"])
    results = {}
    for round_index in (5, 7, 9):
        packets = defaultdict(list)
        for op in ops.values():
            rnd, group, kind = region(op)
            if rnd == round_index and kind == "tree_access:gather" and op["opcode"] == "vload":
                packets[group].append(op)
        groups = []
        for group, loads in sorted(packets.items()):
            deps = {p for op in loads for p in op.get("dep_ids", ()) if ops[p]["engine"] != "load"}
            assert len(loads) == 8 and len(deps) == 1
            (root,) = deps
            pending = [root]
            address = set()
            while pending:
                current = pending.pop()
                op = ops[current]
                if current in address or region(op) != (round_index, group, "tree_access:gather"):
                    continue
                address.add(current)
                pending.extend(op.get("dep_ids", ()))
            external = defaultdict(set)
            outside_reads = Counter()
            chosen_selects = Counter()
            for current in address:
                op = ops[current]
                if op["opcode"] == "select_choice":
                    vreg = int(op["dest"][1:-2])
                    dest = schedule["vreg_to_addr"][f"VReg {{ id: {vreg}, width: Vector }}"]
                    end = op["cycle"] + op.get("select_result_latency", 1) - 1
                    modes = {
                        physical[cycle, dest] for cycle in range(op["cycle"], end + 1) if (cycle, dest) in physical
                    }
                    assert len(modes) == 1
                    chosen_selects[next(iter(modes))] += 1
                for dependency in op.get("dep_ids", ()):
                    if dependency not in address:
                        external[ops[dependency]["opcode"]].add(dependency)
                users = readers[current] | readers.get(op.get("dest"), set()) | alternative_readers[current]
                for user in users - address - {load["id"] for load in loads}:
                    if user in ops:
                        outside_reads[str(region(ops[user]))] += 1
            groups.append(
                {
                    "group": group,
                    "address_ops": dict(Counter(ops[current]["opcode"] for current in address)),
                    "chosen_selects": dict(chosen_selects),
                    "input_producers": {kind: sorted(ids) for kind, ids in sorted(external.items())},
                    "other_address_users": dict(outside_reads),
                }
            )
        results[round_index] = groups
    # Use canonical index-step tags to count actual live R4 parity producers,
    # and expose their other ordinary/auxiliary consumers.
    results["r4_parity"] = [
        {
            "group": region(op)[1],
            "op": current,
            "users": [
                {"op": user, "region": region(ops[user]), "opcode": ops[user]["opcode"]}
                for user in sorted(readers[current] | readers.get(op["dest"], set()) | alternative_readers[current])
            ],
        }
        for current, op in ops.items()
        if region(op)[::2] == (4, "index_step") and op["opcode"] == "&"
    ]
    return results


def measure(plan, layout, output, arms=BASE_ARMS):
    from scripts.research.greedy_neighbourhood import build_one

    output.mkdir()
    failed = []
    for arm in arms:
        options = build_options(plan, arm, layout)
        result = build_one(plan | options | {"build_options": options}, options, 16, output, arm, None)
        if tape := result.pop("instrs", None):
            result["ports"] = dict(Counter(engine for bundle in tape for engine in bundle for _ in bundle[engine]))
        if schedule := result.get("scheduler_json"):
            result["census"] = census(json.loads(Path(schedule).read_bytes()))
        if "address_forms" in options:
            result.setdefault("options", {})["address_forms"] = options["address_forms"]
        if result.get("error") or not result.get("passed") or not result.get("proved"):
            failed.append(arm)
        result.pop("build_s", None)
        (output / f"{arm}.receipt.json").write_text(json.dumps(result, indent=2) + "\n")
        print(json.dumps({k: v for k, v in result.items() if k not in ("census", "options")}), flush=True)
    if failed:
        raise SystemExit(f"Native controls failed: {', '.join(failed)}")


def trace_public(directory):
    from ast import literal_eval

    from scripts.public_kernel_archive import MANIFEST, verify_program, verify_source
    from scripts.research.trace_packet_address_fmas import trace

    manifest = json.loads(MANIFEST.read_bytes())["kernels"]
    verify_source((directory / "865.source.py").read_bytes(), manifest["865"])
    for name in ("861", "864", "865"):
        tape = verify_program(json.loads((directory / f"{name}.kernel.json").read_bytes()), manifest[name])
        for seed in (123, 9241):
            row = trace(tape, seed)
            parent = row["physical_record_offsets"][3]
            child = row["physical_record_offsets"][5]
            assert set(child) == set(range(31, 63))
            scales = defaultdict(set)
            for node, offsets in child.items():
                prefix, suffix = divmod(node - 31, 4)
                high, low = 1 - (suffix >> 1), 1 - (suffix & 1)
                (start,) = parent[7 + prefix]
                (end,) = offsets
                scale, remainder = divmod(end - start, low - 2)
                assert remainder == 0
                scales[high].add(scale)
            assert all(len(values) == 1 for values in scales.values())
            print(
                json.dumps(
                    {
                        "program": name,
                        "seed": seed,
                        "cycles": row["cycles"],
                        "records": len(child),
                        "steps": [next(iter(scales[bit])) for bit in (0, 1)],
                        "r5_fma_lanes": sum(
                            count
                            for rounds, count in row["lookup_rounds_by_fma_count"].items()
                            if 5 in literal_eval(rounds)
                        ),
                    }
                ),
                flush=True,
            )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    propose = commands.add_parser("propose")
    propose.add_argument("--dtime", type=float, default=1)
    propose.add_argument("--limit", type=int, default=120)
    propose.add_argument("--source-offset", type=int)
    propose.add_argument("--steps", type=int, nargs=2)
    replay = commands.add_parser("measure")
    replay.add_argument("layout", type=Path)
    replay.add_argument("output", type=Path)
    replay.add_argument("--plan", type=Path, default=PLAN)
    replay.add_argument("--palette", action="store_true", help="Run the fixed R7 early-bit palette controls")
    donor = commands.add_parser("trace-public")
    donor.add_argument("archive", type=Path)
    args = parser.parse_args()
    if args.command == "propose":
        result = place(limit=args.limit, dtime=args.dtime, source_offset=args.source_offset, steps=args.steps)
        print(json.dumps(result, indent=2))
    elif args.command == "measure":
        arms = (
            ("ancestor-palette-3", "ancestor-palette-8", "ancestor-palette-16", "ancestor-palette-default-16")
            if args.palette
            else BASE_ARMS
        )
        measure(json.loads(args.plan.read_bytes()), json.loads(args.layout.read_bytes()), args.output, arms)
    else:
        trace_public(args.archive)


if __name__ == "__main__":
    main()
