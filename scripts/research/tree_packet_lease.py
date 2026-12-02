"""Build and measure whole-kernel native packet records with a tree-word lease."""

import argparse
from collections import Counter
from dataclasses import asdict
import json
from pathlib import Path
import random

from generate_ssa_kernel import save_kernel_to_json
from kernel_build_args import build_kernel_with_args
from scripts.study_bank_pointer import simulator_check
from scripts.verify_address_execution_contracts import PLAN
from solver.count_bounds.providers import Port, Problem, Provider, Work
from solver.count_bounds.record_layouts import choose, unplaced_schedule
from solver.count_bounds.replay import memory_matches
from solver.emission_plan import expand_plan
from verification.temporary_memory import _evacuate_and_restore


def records(first_parent, offset, *, four_pointers=False, tree_first=False, forward_d7=False):
    shallow = {"depth": 3, "fields": [0, 1, 2], "offset": 0}
    first = {"depth": 5, "fields": [0, 1, 2], "offset": 24}
    second = {"depth": 7, "fields": [0, 1, 2], "lease_values": True, "lookbehind": True, "offset": 120}
    if forward_d7:
        if first_parent is None or not tree_first:
            raise ValueError("forward D7 requires the contiguous tree-first table")
        second.update(fields=[2, 0, 1], lookbehind=False)
    if first_parent is not None:
        first["anchor"] = {"field": 3, "target_depth": 7}
        if four_pointers:
            first["anchor"]["per_descendant"] = True
        if tree_first:
            shallow.update(offset=264, lease_values=True)
            first.update(offset=288, lease_values=True, lookbehind=True)
            second.update(
                offset=0,
                lookup="anchor",
                tree_lease={"offset": 2047 - 3 * first_parent, "first_parent": first_parent, "tree_first": True},
            )
        else:
            second.update(
                offset=512 - 3 * first_parent,
                lookup="anchor",
                tree_lease={"offset": offset, "first_parent": first_parent},
            )
    return [shallow, first, second]


def options(optimized=False):
    seed = json.loads(PLAN.read_bytes())
    build = seed["build_options"] | {
        "forest_height": 10,
        "batch_size": 256,
        "execution_contract": "graded",
        "packet_groups": 0,
        "shallow_packet_groups": None,
        "packet_levels": 2,
        "packet_third_level_groups": None,
        "packet_grandchild_bank_limit": None,
        "packet_address_flow_bias": False,
        "deep_pointer_mode": "off",
        "deep_pointer_prefix": None,
        "packet_address_reuse_prefix": None,
        "raw_root_groups": 0,
        "transform": [],
        "pack_xor_prefix": None,
        "affine_packet_limit": None,
        "two_bit_path_prefix": None,
        "emission_plan": expand_plan(seed, 16, 32, 10),
    }
    if optimized:
        build.update(
            raw_root_groups=32,
            transform=["coalesce-loads", "pure-cse", "affine-packet-address", "two-bit-path", "pack-xor"],
        )
        for option in ("pack_xor_prefix", "affine_packet_limit", "two_bit_path_prefix"):
            build[option] = seed["build_options"][option]
    return build


def system_work(graph):
    slots = Counter(op["engine"] for op in graph["ssa_ops"])
    return Work(**{engine: slots[engine] for engine in ("load", "store", "alu", "valu", "flow")})


def geometry_witness(recipe):
    """Enumerate every two-bit pointer and its full VLOAD footprint."""
    third, source, target = recipe
    lease = target.get("tree_lease")
    if lease is None:
        return {}
    boundary = lease["first_parent"]
    tree_first = lease.get("tree_first", False)
    four_pointers = source["anchor"].get("per_descendant", False)
    half_anchors = source["anchor"].get("half_anchors", False)
    input_base = 2047
    prefix = 5 if target.get("lookbehind") else 0

    def storage(parent):
        if tree_first:
            return lease["offset"] + 3 * parent if parent < boundary else input_base + 3 * (parent - boundary)
        return (
            input_base + target["offset"] + 3 * parent
            if parent < boundary
            else lease["offset"] + 3 * (parent - boundary)
        )

    windows = {}
    for source_parent in range(32):
        anchor = storage(4 * source_parent + 3) - prefix
        for digit in range(4):
            parent = 4 * source_parent + 3 - digit
            if four_pointers:
                pointer = storage(parent) - prefix
            elif half_anchors:
                half = storage(4 * source_parent + (1 if digit & 2 else 3)) - prefix
                pointer = half - 3 * (digit & 1)
            else:
                pointer = anchor - 3 * digit
            if pointer + prefix != storage(parent) or not 0 <= pointer < pointer + 8 <= 2047 + 512:
                raise ValueError(f"invalid D7 VLOAD for parent {parent}")
            if tree_first and pointer != input_base - 3 * boundary - prefix + 3 * parent:
                raise ValueError(f"D7 carry lost the affine address at parent {parent}")
            windows[parent] = range(pointer, pointer + 8)
    read = set().union(*windows.values())
    widths = [3, 7 if four_pointers else 5 if half_anchors else 4]
    writes = [(third["offset"], third["offset"] + 8 * widths[0]), (source["offset"], source["offset"] + 32 * widths[1])]
    input_read = [word - input_base for word in read if word >= input_base]
    tree_read = [word for word in read if word < input_base]
    borrowed = (boundary if tree_first else 128 - boundary) * 3
    return {
        "input_table_writes": writes,
        "d7_input_read_words": [min(input_read), max(input_read) + 1],
        "d7_tree_read_words": [min(tree_read), max(tree_read) + 1],
        "d7_tree_write_words": [lease["offset"], lease["offset"] + borrowed],
        "metadata_words": sum(last - first for first, last in writes) + 384,
        "enumerated_d7_windows": len(windows),
        "d7_affine_across_banks": tree_first,
    }


def cover_original_words(tape, offset, width):
    """Find inputs that exercise every restored heap word on both benchmark layouts."""
    import problem
    from upstream.tests import frozen_problem

    rng = random.Random(128340)
    tree_words = [rng.getrandbits(32) for _ in range(2047)]
    remaining = set(range(offset, offset + width))
    witnesses = []
    for _ in range(32_768):
        initial = value = rng.getrandbits(32)
        node = 0
        for depth in range(10):
            value = problem.myhash(value ^ tree_words[node])
            node = 2 * node + 1 + (value & 1)
        if node in remaining:
            remaining.remove(node)
            witnesses.append(initial)
        if not remaining:
            break
    if remaining:
        raise ValueError(f"no test input reached {len(remaining)} leased words")
    values = witnesses + [rng.getrandbits(32) for _ in range(256 - len(witnesses))]
    for isa in (problem, frozen_problem):
        image = isa.build_mem_image(isa.Tree(10, tree_words), isa.Input([0] * 256, values, 16))
        expected = list(isa.reference_kernel2(image.copy(), {}))[-1]
        machine = isa.Machine(image, tape, isa.DebugInfo({}))
        machine.enable_debug = machine.enable_pause = False
        machine.run()
        if not memory_matches(machine.mem, expected, image[5], image[6], True):
            raise ValueError(f"D10 covering replay failed on {isa.__name__}")
    return len(witnesses)


def lease_witness(graph, vectors, restore_round):
    """Check all stages and report actual lifetimes of the saved scratch blocks."""
    ops = {op["id"]: op for op in graph["ssa_ops"]}

    def in_phase(op, round, phase):
        source = op.get("source_info") or {}
        return source.get("round") == round and source.get("phase") == phase

    def deps(op, kind):
        return {edge["source"] for edge in op.get("mem_deps", ()) if edge["kind"] == kind}

    restores = [op for op in ops.values() if op["opcode"] == "vstore" and in_phase(op, restore_round, "load_data")]
    stage_ids = set().union(*(deps(restore, "waw") for restore in restores))
    readers = [
        op
        for op in ops.values()
        if op["opcode"] == "vload" and in_phase(op, 7, "tree_access") and stage_ids <= deps(op, "raw")
    ]
    original_reads = [
        op for op in ops.values() if op["opcode"] in ("load", "vload") and in_phase(op, restore_round, "tree_access")
    ]
    if (len(restores), len(readers), len(original_reads)) != (vectors, 256, 256):
        raise ValueError("wrong observer counts in the placed SSA")

    def span(operations):
        return [min(op["cycle"] for op in operations), max(op["cycle"] for op in operations)]

    saves, stages = [], []
    for restore in restores:
        saved = restore["srcs"][1]["VReg"]["id"]
        (save,) = [ops[i] for i in restore["dep_ids"] if ops[i].get("dest") == f"v{saved}_v"]
        (stage,) = [ops[i] for i in deps(restore, "waw") if ops[i]["opcode"] == "vstore"]
        if (
            save["opcode"] != "vload"
            or stage["srcs"][0] != restore["srcs"][0]
            or save["srcs"][0] != restore["srcs"][0]
            or save["id"] not in deps(stage, "war")
        ):
            raise ValueError("restore does not use the save from before its covering write")
        if not all(stage["id"] in deps(reader, "raw") and reader["id"] in deps(restore, "war") for reader in readers):
            raise ValueError("a metadata reader lacks both ordering bounds")
        if not all(restore["id"] in deps(reader, "raw") for reader in original_reads):
            raise ValueError("an original read lacks restoration ordering")
        if not (
            save["cycle"]
            <= stage["cycle"]
            < span(readers)[0]
            <= span(readers)[1]
            <= restore["cycle"]
            < span(original_reads)[0]
        ):
            raise ValueError("placed SSA violates tree-lease order")
        saves.append(save)
        stages.append(stage)

    intervals = [(save["cycle"], restore["cycle"]) for save, restore in zip(saves, restores)]
    return {
        "saved_vector_loads": len(saves),
        "stage_vector_stores": len(stages),
        "restore_vector_stores": len(restores),
        "save_cycles": span(saves),
        "stage_cycles": span(stages),
        "metadata_read_cycles": span(readers),
        "restore_cycles": span(restores),
        "original_read_cycles": span(original_reads),
        "scratch_vector_cycle_intervals": intervals,
        "peak_saved_scratch_words": 8
        * max(sum(lo < cycle <= hi for lo, hi in intervals) for cycle in range(span(restores)[1] + 1)),
        "same_cycle_save_stage_blocks": sum(a["cycle"] == b["cycle"] for a, b in zip(saves, stages)),
        "same_cycle_last_read_restore_blocks": sum(op["cycle"] == span(readers)[1] for op in restores),
    }


def carry_witness(graph):
    """Require the placed D9 address FMAs to actually use the D7 pointer vectors."""
    owner = {lane: int(vector) for vector, lanes in graph["vector_group_lanes"].items() for lane in lanes}
    by_round = [
        [op for op in graph["ssa_ops"] if (op.get("source_info") or {}).get("round") == round] for round in (7, 9)
    ]
    d7_lanes = {op["srcs"][0]["VReg"]["id"] for op in by_round[0] if op["opcode"] == "vload"}
    pointers = {owner[lane] for lane in d7_lanes if lane in owner}
    covered = {
        op["srcs"][0]["VReg"]["id"]
        for op in by_round[1]
        if op["opcode"] == "multiply_add" and op["srcs"][0]["VReg"]["id"] in pointers
    }
    if len(pointers) != 32 or covered != pointers:
        raise ValueError("D9 address generation does not carry every D7 pointer")
    return len(covered)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--tree-offset", type=int, default=1040)
    parser.add_argument("--four-pointers", action="store_true")
    parser.add_argument("--groups-in-flight", type=int, default=32)
    parser.add_argument("--optimized", action="store_true")
    parser.add_argument(
        "--one-bank",
        action="store_true",
        help="price only direct and one-site bank routes with the affine layout and D9 carry",
    )
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    base = options(args.optimized) | {"greedy_groups_in_flight": args.groups_in_flight}
    cases = [
        ("input-packed", records(None, args.tree_offset), {}),
        ("tree-24", records(120, args.tree_offset), {}),
        ("tree-120", records(88, args.tree_offset), {}),
    ]
    if args.four_pointers or args.one_bank:
        contig = records(40, args.tree_offset, four_pointers=True, tree_first=True)
        carry = {
            "deep_pointer_mode": "window-flow",
            "deep_pointer_prefix": [32 if round == 9 else 0 for round in range(16)],
            "packet_address_reuse_prefix": [32 if round == 9 else 0 for round in range(16)],
        }
        cases.extend(
            [
                ("tree-120-four", records(88, args.tree_offset, four_pointers=True), {}),
                ("tree-120-tail", records(40, args.tree_offset, tree_first=True), {}),
                ("tree-120-tail-four", contig, {}),
                ("tree-120-tail-four-carry", contig, carry),
            ]
        )
        if args.one_bank:
            single_bank = carry | {
                "transform": base["transform"] + ["packet-grandchild-bank"],
                "packet_grandchild_bank_limit": 1,
            }
            cases = [cases[-1], ("tree-120-tail-four-carry-one-bank", contig, single_bank)]
    _, verdict, _, _ = _evacuate_and_restore(8)
    if verdict != "unsat":
        raise ValueError(f"tree block restoration failed: {verdict}")
    report = {"variants": {}, "restored_block_proof": verdict}
    demanded = (Port("frame", "original-tree-and-output-values"),)
    candidates = []
    import scheduler_rs

    for name, recipe, overrides in cases:
        spec = base | overrides | {"packet_records": recipe}
        graph = unplaced_schedule(spec, recipe, args.out / f"{name}.unplaced.json")
        work = system_work(graph)
        provider = Provider(name, (), demanded, work)
        row = {"records": recipe, "geometry": geometry_witness(recipe), "unplaced_work": asdict(work)}
        report["variants"][name] = row
        ssa = args.out / f"{name}.ssa.json"
        try:
            tape, stats = build_kernel_with_args(output_json=str(ssa), use_git_sha=False, verbose=False, **spec)
        except scheduler_rs.ScratchBudgetExceeded as exc:
            row["refused"] = str(exc)
            print(name, row["refused"], flush=True)
            continue
        placed = json.loads(ssa.read_bytes())
        save_kernel_to_json(tape, str(args.out / f"{name}.kernel.json"), 10, 256, 16, 123)
        row.update(
            simulator_check(tape),
            peak=stats["peak_live"],
            scheduled_cycles=stats["cycles"],
            slots=dict(Counter(op["engine"] for op in placed["ops"])),
            bank_sites=dict(stats["transform_sites"]).get("packet-grandchild-bank", 0),
        )
        if lease := recipe[-1].get("tree_lease"):
            parents = lease["first_parent"]
            if not lease.get("tree_first"):
                parents = 128 - parents
            row["lease"] = lease_witness(placed, parents * 3 // 8, 10)
            row["covering_replay_words"] = cover_original_words(tape, lease["offset"], parents * 3)
        if overrides.get("packet_address_reuse_prefix"):
            row["d9_pointer_carry_groups"] = carry_witness(placed)
        if overrides.get("packet_grandchild_bank_limit") and row["bank_sites"] == 0:
            row["status"] = "no bank materialized"
        else:
            candidates.append(provider)
        print(name, row["cycles"], row["peak"], flush=True)
        (args.out / "summary.json").write_text(json.dumps(report, indent=2) + "\n")
    report["stage1"] = choose(Problem((), demanded, tuple(candidates), (cases[0][0],)))
    (args.out / "summary.json").write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
