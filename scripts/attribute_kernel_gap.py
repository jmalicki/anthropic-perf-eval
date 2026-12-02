"""Compare a lowered schedule with the pinned public 880 builder and its capture.

Run as python -m scripts.attribute_kernel_gap --help. The public source is
parsed as data. Slot counts are checked against each final machine program.
"""

import argparse
import ast
import hashlib
import json
import math
import random
import re
from collections import Counter, defaultdict
from itertools import product
from pathlib import Path

REFERENCE_HASH = "c955068f8ea8c6180e4c55aea32549137228ec37364d04907370731d0431f710"


def machine_slots(kernel):
    return Counter(
        (cycle, engine, slot[0])
        for cycle, bundle in enumerate(kernel["instrs"])
        for engine, slots in bundle.items()
        for slot in slots
    )


def check_counts(observed, expected, label):
    if observed != expected:
        raise ValueError(
            f"{label} mismatch: extra {sum((observed - expected).values())}, "
            f"missing {sum((expected - observed).values())}"
        )


def arithmetic(engine):
    # Units of one scalar ALU slot, so counts sum with no rounding.
    return {"alu": 1, "valu": 8}.get(engine, 0)


def reference_rows(path, machine):
    source = path.read_bytes()
    if hashlib.sha256(source).hexdigest() != REFERENCE_HASH:
        raise ValueError("reference annotation reader requires the documented 880 source")
    module = ast.parse(source)
    assignments = {node.targets[0].id: node.value for node in module.body if isinstance(node, ast.Assign)}
    plan = ast.literal_eval(assignments["_ISSUE_PLAN"])
    seen = Counter()
    tagged = Counter()
    for fn in module.body:
        if not isinstance(fn, ast.FunctionDef) or not fn.name.startswith("_emit_"):
            continue
        for loop in (node for node in fn.body if isinstance(node, ast.For)):
            key = ast.literal_eval(loop.iter.args[0])
            axes, issues = plan[key]
            fields = [node.id for node in loop.target.elts]
            put = loop.body[0].value
            engine, opcode = map(ast.literal_eval, put.args[1:3])
            dest_round = None
            if arithmetic(engine) and fn.name in {"_emit_traversal", "_emit_hash"}:
                (dest_reg,) = (
                    node
                    for node in ast.walk(put.args[3])
                    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "R"
                )
                dest_round = dest_reg.args[1]
            for coordinates, cycle in zip(product(*axes), issues, strict=True):
                if cycle is None:
                    continue
                seen[cycle, engine, opcode] += 1
                if dest_round is None:
                    group = "setup/banks/output"
                elif isinstance(dest_round, ast.Constant):
                    group = dest_round.value
                else:
                    group = coordinates[fields.index(dest_round.id)]
                tagged[fn.name, group, engine, opcode, key] += 1
    check_counts(seen, machine, "public annotations vs capture by cycle/engine/opcode")
    return tagged


def lowered_source(op, definitions):
    for name in ("from_const_choice", "from_select_choice"):
        if name in op:
            return definitions[op[name]]
    # Unshifted ops keep their SSA ID. Scalarized vector lanes use ID*1000+lane.
    direct = definitions.get(op["id"])
    vector = definitions.get(op["id"] // 1000)
    candidates = []
    if direct and (direct["engine"], direct["opcode"]) == (op["engine"], op["opcode"]):
        candidates.append(direct)
    if (
        vector
        and op["engine"] == "alu"
        and op["id"] % 1000 < 8
        and (vector["engine"], vector["opcode"]) == ("valu", op["opcode"])
    ):
        candidates.append(vector)
    if len(candidates) != 1:
        raise ValueError(f"ambiguous or unrecognized lowering for operation {op['id']}")
    return candidates[0]


def local_rows(schedule, kernel):
    definitions = {op["id"]: op for op in schedule["ssa_ops"]}
    expected = Counter()
    # Our saved kernel brackets the schedule with pause-only bundles.
    body = kernel["instrs"]
    if any(bundle != {"flow": [["pause"]]} for bundle in (body[0], body[-1])):
        raise ValueError("expected bracketing pause bundles")
    for cycle, bundle in enumerate(body[1:-1]):
        for engine, slots in bundle.items():
            for opcode, *args in slots:
                expected[(cycle, engine, opcode, *args)] += 1
    seen = Counter()
    tagged = Counter()
    for op in schedule["ops"]:
        source = lowered_source(op, definitions)["source_info"]
        seen[(op["cycle"], op["engine"], op["opcode"], *map(int, op["slot"][1:]))] += 1
        phase = source["phase"]
        group = source["round"] if phase in {"tree_access", "xor", "branch", "hash"} else None
        group = "setup/banks/output" if group is None else group
        tagged[phase, group, op["engine"], op["opcode"], None] += 1
    check_counts(seen, expected, "our schedule vs emitted operands")
    return tagged


def arithmetic_tags(tagged):
    phases, rounds = Counter(), Counter()
    for (phase, group, engine, _, _), count in tagged.items():
        value = count * arithmetic(engine)
        phases[phase] += value
        rounds[group] += value
    return phases, rounds


def detailed_slots(kernel, machine, tagged):
    """Keep whole-kernel counts separate from the source annotations."""
    slots = Counter()
    for (_, engine, opcode), count in machine.items():
        slots[engine, opcode] += count
    annotations = [
        dict(
            phase=phase,
            source_round=group if isinstance(group, int) else None,
            engine=engine,
            opcode=opcode,
            count=count,
            issue_family=family,
        )
        for (phase, group, engine, opcode, family), count in tagged.items()
    ]
    return {
        "cycles": len({cycle for cycle, _, _ in machine}),
        "bundles": len(kernel["instrs"]),
        "engine_opcode": [
            dict(engine=engine, opcode=opcode, count=count) for (engine, opcode), count in sorted(slots.items())
        ],
        "annotations": annotations,
    }


def layout_memory_audit(module, kernel, seed):
    """Run the captured bundles and report temporary writes and final changes by region."""
    writes = Counter()
    fault_load = None

    class StoreRecorder(module.Machine):
        def load(self, core, *slot):
            nonlocal fault_load
            try:
                super().load(core, *slot)
            except IndexError:
                if slot[0] in {"load", "vload"}:
                    fault_load = {"opcode": slot[0], "base": core.scratch[slot[2]]}
                raise

        def store(self, core, opcode, addr, src):
            start = core.scratch[addr]
            super().store(core, opcode, addr, src)
            width = module.VLEN if opcode == "vstore" else 1
            writes.update(range(start, start + width))

    random.seed(seed)
    tree = module.Tree.generate(kernel["forest_height"])
    batch = kernel["batch_size"]
    inputs = module.Input.generate(tree, batch, kernel["rounds"])
    initial = module.build_mem_image(tree, inputs)
    tree_start, indices, values = initial[4:7]
    expected = list(module.reference_kernel2(initial.copy(), {}))[-1]
    machine = StoreRecorder(
        initial.copy(), kernel["instrs"], module.DebugInfo(scratch_map={}), n_cores=module.N_CORES, trace=False
    )
    machine.enable_pause = machine.enable_debug = False
    error = None
    try:
        machine.run()
    except IndexError as exc:
        error = f"{type(exc).__name__}: {exc}"
    regions = {
        "header": (0, tree_start),
        "tree": (tree_start, indices),
        "indices": (indices, values),
        "values": (values, values + batch),
        "extra": (values + batch, len(initial)),
    }
    return {
        "seed": seed,
        "cycles": machine.cycle,
        "error": error,
        "fault_bundle": machine.cores[0].pc - 1 if error else None,
        "fault_load": fault_load,
        "changed_header_addresses": [i for i in range(tree_start) if initial[i] != machine.mem[i]],
        "value_mismatches": sum(expected[i] != machine.mem[i] for i in range(values, values + batch)),
        "regions": {
            name: {
                "start": start,
                "end_exclusive": end,
                "issued_word_writes": sum(writes[i] for i in range(start, end)),
                "distinct_written_words": sum(i in writes for i in range(start, end)),
                "final_changed_words": sum(initial[i] != machine.mem[i] for i in range(start, end)),
            }
            for name, (start, end) in regions.items()
        },
    }


def packet_copy_consumers(schedule, *, include_sites=False):
    """Count identity lane copies whose assembled vector feeds only selects."""
    definitions = {}
    uses = defaultdict(set)
    for op in schedule["ssa_ops"]:
        match = re.fullmatch(r"v(\d+)_[sv]", op["dest"] or "")
        if match:
            definitions[int(match[1])] = op
        for arg in op["srcs"]:
            if "VReg" in arg:
                uses[arg["VReg"]["id"]].add(op["id"])
    lane_parent = {}
    for vector, lanes in schedule["vector_group_lanes"].items():
        for index, lane in enumerate(lanes):
            if lane in lane_parent:
                raise ValueError("ambiguous lane owner")
            lane_parent[lane] = int(vector), index
    by_id = {op["id"]: op for op in schedule["ssa_ops"]}
    issued = Counter(
        lowered_source(op, by_id)["id"] for op in schedule["ops"] if op["engine"] == "alu" and op["opcode"] == "+"
    )
    rounds = Counter()
    positions = Counter()
    pack_inputs = defaultdict(dict)
    for dest, op in definitions.items():
        if op["engine"] != "alu" or op["opcode"] != "+" or op["source_info"]["phase"] != "tree_access":
            continue
        args = [src.get("VReg", {}).get("id") for src in op["srcs"]]
        if 0 not in args or dest not in lane_parent:
            continue
        source = args[1 - args.index(0)]
        if source not in lane_parent:
            continue
        producer, lane = lane_parent[source]
        group, output_lane = lane_parent[dest]
        if (
            definitions.get(producer, {}).get("opcode") != "vload"
            or uses[dest]
            or {by_id[user]["opcode"] for user in uses[group]} != {"select_choice"}
        ):
            continue
        pack_inputs[group][output_lane] = (producer, lane)
        rounds[op["source_info"]["round"]] += issued[op["id"]]
        positions[lane] += issued[op["id"]]
    paired = Counter()
    site_ids = []
    for op in schedule["ssa_ops"]:
        if op["opcode"] != "select_choice":
            continue
        left, right = (pack_inputs.get(src["VReg"]["id"], {}) for src in op["srcs"][1:])
        if left.keys() == right.keys() == set(range(8)) and all(
            left[i][0] == right[i][0] and {left[i][1], right[i][1]} == {1, 2} for i in range(8)
        ):
            paired[op["source_info"]["round"]] += 1
            site_ids.append(op["id"])
    result = {
        "issued_by_round": dict(sorted(rounds.items())),
        "source_lane": dict(positions),
        "paired_selects_by_consumer_round": dict(sorted(paired.items())),
    }
    if include_sites:
        result["site_ids"] = site_ids
    return result


def trace_screen(folder):
    for path in sorted(folder.glob("stage1-*-trace.json")):
        data = []
        for row in json.loads(path.read_text())[-1]["proposals"]:
            demand = row.get("demand")
            if demand and row.get("simulator_cycles"):
                floor = max(
                    math.ceil(demand["compute"] / 60),
                    math.ceil(demand["load"] / 2),
                    math.ceil(demand["store"] / 2),
                    demand["flow"],
                )
                data.append((floor, row["simulator_cycles"]))
        best_floor = min(floor for floor, _ in data)
        tied = [cycles for floor, cycles in data if floor == best_floor]
        print(path.stem, len(data), best_floor, (min(tied), max(tied)), min(y for _, y in data))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("kernel", "schedule", "reference-kernel", "reference-source"):
        parser.add_argument(f"--{arg}", type=Path, required=True)
    parser.add_argument("--trace-dir", type=Path)
    parser.add_argument("--details-json", type=Path, help="export issued slots by engine, opcode and source")
    parser.add_argument(
        "--memory-seed", type=int, help="also audit memory on both simulator layouts (requires --details-json)"
    )
    args = parser.parse_args()
    if args.memory_seed is not None and args.details_json is None:
        parser.error("--memory-seed requires --details-json")
    ours = json.loads(args.kernel.read_text())
    ours_machine = machine_slots(ours)
    reference = json.loads(args.reference_kernel.read_text())
    theirs_machine = machine_slots(reference)
    schedule = json.loads(args.schedule.read_text())
    local_annotations = local_rows(schedule, ours)
    reference_annotations = reference_rows(args.reference_source, theirs_machine)
    ours_phases, ours_rounds = arithmetic_tags(local_annotations)
    reference_phases, theirs_rounds = arithmetic_tags(reference_annotations)
    if args.details_json:
        details = {
            "local": detailed_slots(ours, ours_machine, local_annotations),
            "reference": detailed_slots(reference, theirs_machine, reference_annotations),
        }
        if args.memory_seed is not None:
            import problem
            from upstream.tests import frozen_problem

            for name, kernel in (("local", ours), ("reference", reference)):
                details[name]["memory"] = {
                    module_name: layout_memory_audit(module, kernel, args.memory_seed)
                    for module_name, module in (("frozen", frozen_problem), ("local", problem))
                }
        args.details_json.write_text(json.dumps(details, indent=2) + "\n")
    print("Arithmetic by opcode (ours, reference, difference in vector equivalents)")
    totals = defaultdict(lambda: [0, 0])
    for index, counts in enumerate((ours_machine, theirs_machine)):
        for (_, engine, opcode), n in counts.items():
            if arithmetic(engine):
                totals[opcode][index] += n * arithmetic(engine)
    for label, (left, right) in sorted(totals.items()):
        print(label, left / 8, right / 8, (left - right) / 8)
    print("Our SSA phases", {k: v / 8 for k, v in ours_phases.items()})
    print("Reference emitter sections", {k: v / 8 for k, v in reference_phases.items()})
    print("Packet lane copies", packet_copy_consumers(schedule))
    print(
        "Local SSA opcodes by phase",
        dict(sorted(Counter((op["source_info"]["phase"], op["opcode"]) for op in schedule["ssa_ops"]).items())),
    )
    print("Arithmetic by producer round (ours, reference, difference)")
    for group in [*range(16), "setup/banks/output"]:
        a, b = ours_rounds[group] / 8, theirs_rounds[group] / 8
        print(group, a, b, a - b)
    if args.trace_dir:
        print("Trace, measured rows, lowest floor, cycle range there, best measured cycles")
        trace_screen(args.trace_dir)


if __name__ == "__main__":
    main()
