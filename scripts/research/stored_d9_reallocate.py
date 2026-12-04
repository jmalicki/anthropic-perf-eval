"""Compact archived D9 issue clocks and allocate the original reaching values."""

from __future__ import annotations

import argparse
from dataclasses import replace
from hashlib import sha256
from itertools import chain
import json
from pathlib import Path
from types import SimpleNamespace

from problem import SCRATCH_SIZE
from scripts.kernel_lift import NON_SHIFTABLE, value_dependency_graph
from scripts.research.constant_issue_repair import checked_ops, instruction_digest
from scripts.research.core_guided_retiming import ExtendedHeader, check_frame
from scripts.research.scratch_version_layout import ScratchLayout, allocate
from scripts.research.scratch_window_release import required_edges
from scripts.research.shadow_scratch import _alternate_lifetimes, _logical_operands, check_edges
from scripts.research.stored_d9_schedule_comparison import fixed_graph
from scripts.reschedule_kernel import _recover_shifted, emit, greedy


def scratch_peak(layout, ops, clocks) -> int:
    births, lasts = _alternate_lifetimes(layout, ops, clocks, SCRATCH_SIZE)
    pressure = [0] * (2 * max(clocks) + 3)
    for version in layout.offsets:
        pressure[births[version]] += 1
        pressure[lasts[version] + 1] -= 1
    peak = live = 0
    for change in pressure:
        live += change
        peak = max(peak, live)
    return peak


def propose(graph, initial=None, *, pooled=False):
    if initial is None:
        yield "original", greedy(graph, "original")
        initial = [op.cycle for op in graph.ops]
    forward = graph
    backward = replace(graph, edges={(dst, src): lag for (src, dst), lag in graph.edges.items()})
    clocks = initial
    for step in range(1, 7):
        end = max(clocks)
        reverse_ops = [replace(op, cycle=end - clock) for op, clock in zip(backward.ops, clocks, strict=True)]
        reverse_clocks = greedy(replace(backward, ops=reverse_ops), "original", project_valu_shift=pooled)
        reverse_end = max(reverse_clocks)
        clocks = [reverse_end - clock for clock in reverse_clocks]
        yield f"backward-{step}", clocks
        forward_ops = [replace(op, cycle=clock) for op, clock in zip(forward.ops, clocks, strict=True)]
        clocks = greedy(replace(forward, ops=forward_ops), "original", project_valu_shift=pooled)
        yield f"forward-{step}", clocks


def rank_proposals(graph, layout, proposals):
    ranked = []
    for label, clocks in proposals:
        peak = scratch_peak(layout, graph.ops, clocks)
        if peak <= SCRATCH_SIZE:
            ranked.append((max(clocks) + 1, peak, label, clocks))
    return sorted(ranked)


def materialize(graph, layout, clocks, shifted=()):
    """Place scratch at the proposed clocks and verify every reaching scratch word."""
    check_edges(graph.edges, clocks)
    if any(graph.ops[i].engine != "valu" or graph.ops[i].slot[0] in NON_SHIFTABLE for i in shifted):
        raise ValueError("requested shift needs an eligible binary vector issue")
    births, lasts = _alternate_lifetimes(layout, graph.ops, clocks, SCRATCH_SIZE)
    components = {root: replace(value, spans={}) for root, value in layout.components.items()}
    for version, offset in layout.offsets.items():
        spans = components[layout.root(version)].spans
        mask = (1 << (lasts[version] + 1)) - (1 << births[version])
        old = spans.get(offset, 0)
        if old & mask:
            raise ValueError("tied scratch versions overlap at the proposed clocks")
        spans[offset] = old | mask
    bases = allocate(SimpleNamespace(components=components), SCRATCH_SIZE, repack_one=True)
    ops = checked_ops({"instrs": layout.lower(bases)})
    reordered = sorted((replace(op, cycle=clocks[op.index]) for op in ops), key=lambda op: (op.cycle, op.index))
    expected = _logical_operands(graph.ops, SCRATCH_SIZE)
    if _logical_operands(reordered, SCRATCH_SIZE) != expected:
        raise ValueError("a reaching scratch operand changed")
    result = emit(replace(graph, ops=ops), clocks, frozenset(shifted))
    checked_ops({"instrs": result})
    return result, {
        "components": len(components),
        "checked_word_reads": sum(map(len, expected.values())),
    }


def reallocate(tape, fixed, output: Path, *, pooled: bool, memory_source: str) -> dict:
    output.mkdir(parents=True)
    # Match the graph's issue identities while preserving each engine's slot order.
    code = [{engine: [] for engine, slots in bundle.items() if not slots} for bundle in tape["instrs"]]
    for op in fixed.ops:
        code[op.cycle].setdefault(op.engine, []).append(list(op.slot))
    if code != tape["instrs"]:
        raise ValueError("fixed graph and source tape differ")
    layout = ScratchLayout(code, SCRATCH_SIZE)
    logical = value_dependency_graph(fixed)
    timed = replace(logical, edges=required_edges(logical, layout))
    proposals = rank_proposals(timed, layout, propose(timed))
    eligible = set()
    if pooled:
        original = [op.cycle for op in timed.ops]
        seeds = [("source", original), ("reallocated", proposals[0][3])] if proposals else [("source", original)]
        pooled_proposals = chain(
            [("original", original)],
            (
                (f"{name}-{label}", clocks)
                for name, seed in seeds
                for label, clocks in propose(timed, seed, pooled=True)
            ),
        )
        proposals = rank_proposals(timed, layout, pooled_proposals)
        eligible = {op.index for op in timed.ops if op.engine == "valu" and op.slot[0] not in NON_SHIFTABLE}

    seen = set()
    for _, peak, label, clocks in proposals:
        identity = tuple(clocks)
        if identity in seen:
            continue
        seen.add(identity)
        try:
            shifted = _recover_shifted(timed, clocks, eligible) if eligible else set()
            result, accounting = materialize(timed, layout, clocks, shifted)
            standard = logical.layout
            extended = ExtendedHeader(standard.forest_height, standard.batch_size, standard.rounds)
            for header in (standard, extended):
                check_frame(result, header, [3, 7, 123, 8931])
        except ValueError as error:
            print(json.dumps({"priority": label, "proposal_rejected": str(error)}), flush=True)
            continue
        normalized = json.dumps(result, sort_keys=True, separators=(",", ":")).encode()
        receipt = {
            **accounting,
            "cycles": len(result),
            "peak_live_words": peak,
            "synchronous_shifts": len(shifted),
            "priority": label,
            "memory_source": memory_source,
            "instruction_sha": sha256(normalized).hexdigest(),
        }
        candidate = tape | {"instrs": result}
        if "physical_postpass" in candidate and instruction_digest(result) != instruction_digest(tape["instrs"]):
            receipt["parent_physical_postpass"] = candidate.pop("physical_postpass")
        (output / "kernel.json").write_text(json.dumps(candidate, separators=(",", ":")))
        (output / "result.json").write_text(json.dumps(receipt, indent=2) + "\n")
        (output / "clocks.json").write_text(json.dumps(clocks, separators=(",", ":")) + "\n")
        return receipt
    raise ValueError("no proposed calendar could be allocated")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kernel", type=Path)
    parser.add_argument("receipt", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--model", type=Path, help="production protobuf with explicit memory rows")
    parser.add_argument(
        "--synchronous-valu-shift", action="store_true", help="allow scalar vector encodings before allocation"
    )
    args = parser.parse_args()
    tape, fixed = fixed_graph(args)
    receipt = reallocate(
        tape,
        fixed,
        args.output,
        pooled=args.synchronous_valu_shift,
        memory_source="production proto" if args.model else "archived SSA receipt",
    )
    print(json.dumps(receipt), flush=True)


if __name__ == "__main__":
    main()
