"""Build and measure whole-kernel native packet records with a tree-word lease."""

import argparse
from collections import Counter
from dataclasses import asdict
import json
from pathlib import Path

from generate_ssa_kernel import save_kernel_to_json
from kernel_build_args import build_kernel_with_args
from scripts.study_bank_pointer import simulator_check
from scripts.verify_address_execution_contracts import PLAN
from solver.count_bounds.providers import Port, Problem, Provider, Work
from solver.count_bounds.record_layouts import choose, unplaced_schedule
from solver.emission_plan import expand_plan


def records(first_parent, offset):
    shallow = {"depth": 3, "fields": [0, 1, 2], "offset": 0}
    first = {"depth": 5, "fields": [0, 1, 2], "offset": 24}
    second = {"depth": 7, "fields": [0, 1, 2], "lease_values": True,
              "lookbehind": True, "offset": 120}
    if first_parent is not None:
        first["anchor"] = {"field": 3, "target_depth": 7}
        second.update(offset=512 - 3 * first_parent, lookup="anchor",
                      tree_lease={"offset": offset, "first_parent": first_parent})
    return [shallow, first, second]


def options():
    seed = json.loads(PLAN.read_bytes())
    build = seed["build_options"] | {
        "forest_height": 10, "batch_size": 256, "execution_contract": "graded",
        "packet_groups": 0, "shallow_packet_groups": None, "packet_levels": 2,
        "packet_third_level_groups": None, "packet_grandchild_bank_limit": None,
        "packet_address_flow_bias": False, "deep_pointer_mode": "off",
        "deep_pointer_prefix": None, "packet_address_reuse_prefix": None,
        "raw_root_groups": 0, "transform": [], "pack_xor_prefix": None,
        "affine_packet_limit": None, "two_bit_path_prefix": None,
        "emission_plan": expand_plan(seed, 16, 32, 10),
    }
    return build


def system_work(graph):
    slots = Counter(op["engine"] for op in graph["ssa_ops"])
    return Work(**{engine: slots[engine] for engine in ("load", "store", "alu", "valu", "flow")})


def lease_witness(graph, vectors, restore_round):
    """Check all stages and report actual lifetimes of the saved scratch blocks."""
    ops = {op["id"]: op for op in graph["ssa_ops"]}
    round_at = lambda op: op["source_info"]["round"]
    phase_at = lambda op: op["source_info"]["phase"]

    restores = [op for op in ops.values() if op["opcode"] == "vstore"
                and round_at(op) == restore_round and phase_at(op) == "load_data"]
    readers = [op for op in ops.values() if op["opcode"] == "vload"
               and round_at(op) == 7 and phase_at(op) == "tree_access"]
    original_reads = [op for op in ops.values() if op["opcode"] == "load"
                      and round_at(op) == restore_round and phase_at(op) == "tree_access"]
    if (len(restores), len(readers), len(original_reads)) != (vectors, 256, 256):
        raise ValueError("wrong observer counts in the placed SSA")

    def deps(op, kind):
        return {edge["source"] for edge in op.get("mem_deps", ()) if edge["kind"] == kind}

    def span(operations):
        return [min(op["cycle"] for op in operations), max(op["cycle"] for op in operations)]

    saves, stages = [], []
    for restore in restores:
        saved = restore["srcs"][1]["VReg"]["id"]
        save, = [ops[i] for i in restore["dep_ids"] if ops[i].get("dest") == f"v{saved}_v"]
        stage, = [ops[i] for i in deps(restore, "waw") if ops[i]["opcode"] == "vstore"]
        if (save["opcode"] != "vload" or stage["srcs"][0] != restore["srcs"][0]
                or save["srcs"][0] != restore["srcs"][0] or save["id"] not in deps(stage, "war")):
            raise ValueError("restore does not use the save from before its covering write")
        if not all(stage["id"] in deps(reader, "raw") and reader["id"] in deps(restore, "war")
                   for reader in readers):
            raise ValueError("a metadata reader lacks both ordering bounds")
        if not all(restore["id"] in deps(reader, "raw") for reader in original_reads):
            raise ValueError("an original read lacks restoration ordering")
        if not (save["cycle"] <= stage["cycle"] < span(readers)[0]
                <= span(readers)[1] <= restore["cycle"] < span(original_reads)[0]):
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
        "peak_saved_scratch_words": 8 * max(
            sum(lo < cycle <= hi for lo, hi in intervals)
            for cycle in range(span(restores)[1] + 1)
        ),
        "same_cycle_save_stage_blocks": sum(a["cycle"] == b["cycle"] for a, b in zip(saves, stages)),
        "same_cycle_last_read_restore_blocks": sum(op["cycle"] == span(readers)[1] for op in restores),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--tree-offset", type=int, default=1040)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    base = options()
    cases = {"input-packed": None, "tree-24": 120, "tree-120": 88}
    report = {"variants": {}}
    demanded = (Port("frame", "original-tree-and-output-values"),)
    candidates = []
    for name, first_parent in cases.items():
        recipe = records(first_parent, args.tree_offset)
        spec = base | {"packet_records": recipe}
        graph = unplaced_schedule(spec, recipe, args.out / f"{name}.unplaced.json")
        work = system_work(graph)
        candidates.append(Provider(name, (), demanded, work))
        row = {"records": recipe, "unplaced_work": asdict(work)}
        report["variants"][name] = row
        ssa = args.out / f"{name}.ssa.json"
        tape, stats = build_kernel_with_args(output_json=str(ssa), use_git_sha=False, verbose=False, **spec)
        placed = json.loads(ssa.read_bytes())
        save_kernel_to_json(tape, str(args.out / f"{name}.kernel.json"), 10, 256, 16, 123)
        row.update(simulator_check(tape), peak=stats["peak_live"], scheduled_cycles=stats["cycles"],
                   slots=dict(Counter(op["engine"] for op in placed["ops"])))
        if first_parent is not None:
            row["lease"] = lease_witness(placed, (128 - first_parent) * 3 // 8, 10)
        print(name, row["cycles"], row["peak"], flush=True)
        (args.out / "summary.json").write_text(json.dumps(report, indent=2) + "\n")
    report["stage1"] = choose(Problem((), demanded, tuple(candidates), ("input-packed",)))
    (args.out / "summary.json").write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
