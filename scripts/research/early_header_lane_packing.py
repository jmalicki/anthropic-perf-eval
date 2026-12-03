"""Replay the pinned early lane-pack edit and audit its H880 clock projection."""

from __future__ import annotations

import argparse
from collections import Counter
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path

from problem import SCRATCH_SIZE, VLEN
from scripts.kernel_lift import CAP
from scripts.output_paths import require_distinct_outputs
from scripts.research.affine_select_repack import issue, layouts, new_operation
from scripts.research.core_guided_retiming import check_frame, lift_tape
from verification.kernel_dataflow import _WrittenMemory
from verification.memory_alias import AliasTerms

RECEIPT = Path(__file__).resolve().parents[2] / "docs/research/early-header-lane-packing/receipt.json"


def digest(code):
    return sha256(json.dumps(code, separators=(",", ":")).encode()).hexdigest()


def reconstruct(source, receipt):
    if digest(source["instrs"]) != receipt["source_instruction_sha256"]:
        raise ValueError("expected the pinned 91a10e39 source instruction digest")
    code = deepcopy(source["instrs"])
    for change in receipt["changed_rows"]:
        row, engine = code[change["tick"]], change["engine"]
        if row.get(engine, []) != change["before"]:
            raise ValueError("receipt does not match a source row")
        row[engine] = change["after"]
    if digest(code) != receipt["result_instruction_sha256"]:
        raise ValueError("reconstructed instruction digest differs from receipt")
    target = source | {"instrs": code}
    if receipt["source_instruction_sha256"] != receipt["result_instruction_sha256"]:
        target.pop("physical_postpass", None)
    return target


def memory_lineage(tape, layout, terms):
    """Record every nonliteral load address before issuing its bundle."""
    memory = _WrittenMemory(terms, layout.header())
    scratch = [terms.const(0)] * SCRATCH_SIZE
    loads = []
    for tick, bundle in enumerate(tape["instrs"]):
        for name, dest, *args in bundle.get("load", ()):
            if name == "const":
                continue
            address = scratch[args[0]]
            if name == "vload":
                addresses = tuple(terms.store_lane_address(address, lane) for lane in range(VLEN))
            elif name == "load_offset":
                addresses = (scratch[args[0] + args[1]],)
            elif name == "load":
                addresses = (address,)
            else:
                raise ValueError(f"unsupported memory load {name}")
            loads.append((tick, name, dest, addresses))
        slots = [new_operation(0, tick, engine, slot) for engine, row in bundle.items() for slot in row]
        issue(terms, memory, scratch, slots)
    written = {word: memory.load(terms.const(word)) for word in memory.written}
    return loads, written


def verify_projection(graph, receipt):
    clocks = [op.cycle for op in graph.ops]
    for slot, tick in receipt["clock_changes"]:
        if not 0 <= slot < len(clocks) or clocks[slot] == tick:
            raise ValueError("invalid sparse clock edit")
        clocks[slot] = tick
    if not all(0 <= tick < 880 for tick in clocks):
        raise ValueError("clock projection escapes the 880-tick horizon")
    if any(clocks[a] + lag > clocks[b] for (a, b), lag in graph.edges.items()):
        raise ValueError("clock projection violates a lifted dependence")

    use = Counter((clocks[op.index], op.engine) for op in graph.ops)
    excess = [(tick, engine, n - CAP[engine]) for (tick, engine), n in use.items() if n > CAP[engine]]
    lane_capacity = CAP["alu"] + VLEN * CAP["valu"]
    lanes = [use[tick, "alu"] + VLEN * use[tick, "valu"] for tick in range(880)]
    positive_slack = [(tick, lane_capacity - lanes[tick]) for tick in range(48, 149) if lanes[tick] < lane_capacity]
    return clocks, {
        "operations": len(graph.ops),
        "edges": len(graph.edges),
        "arithmetic_slack_ticks_48_through_148": positive_slack,
        "arithmetic_slack_ticks_149_through_779": sum(max(0, lane_capacity - n) for n in lanes[149:780]),
        "arithmetic_lanes_at_878": lanes[878],
        "per_engine_overflow": sorted(excess),
        "pooled_arithmetic_overflow": [(tick, n - lane_capacity) for tick, n in enumerate(lanes) if n > lane_capacity],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--clocks", type=Path, required=True)
    args = parser.parse_args()
    outputs = (args.output, args.clocks)
    require_distinct_outputs(outputs, inputs=(args.source, RECEIPT))
    for path in outputs:
        if path.exists() or path.is_symlink():
            raise FileExistsError(f"output already exists: {path}")
    source = json.loads(args.source.read_text())
    receipt = json.loads(RECEIPT.read_text())
    target = reconstruct(source, receipt)
    abis = layouts(target, require_complete=True)
    graph = lift_tape(target["instrs"], list(abis))
    clocks, report = verify_projection(graph, receipt)
    report["source_instruction_sha256"] = receipt["source_instruction_sha256"]
    report["result_instruction_sha256"] = receipt["result_instruction_sha256"]
    if "physical_postpass" in source and "physical_postpass" not in target:
        report["parent_physical_postpass"] = source["physical_postpass"]
    report["symbolic_replay"] = []
    report["sampled_replay"] = []
    for layout in abis:
        terms = AliasTerms()
        original = memory_lineage(source, layout, terms)
        observed = memory_lineage(target, layout, terms)
        if original != observed:
            raise ValueError(f"changed memory lineage under {layout.forest_p}-word header")
        report["symbolic_replay"].append(
            {
                "header_words": layout.forest_p,
                "load_issues": len(observed[0]),
                "words_read": sum(len(addresses) for _, _, _, addresses in observed[0]),
                "written_words": len(observed[1]),
            }
        )
        report["sampled_replay"].extend(check_frame(target["instrs"], layout, [123, 9241]))
    with args.output.open("x") as output, args.clocks.open("x") as clock_file:
        json.dump(target, output, separators=(",", ":"))
        output.write("\n")
        json.dump(clocks, clock_file, separators=(",", ":"))
        clock_file.write("\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
