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
from scripts.kernel_lift import Graph, NON_SHIFTABLE, scratch_edges, value_dependency_graph
from scripts.research.constant_issue_repair import checked_ops, instruction_digest
from scripts.research.core_guided_retiming import ExtendedHeader, check_frame
from scripts.research.scratch_version_layout import VIEW_LANES, ScratchLayout, allocate
from scripts.research.scratch_window_release import required_edges
from scripts.research.shadow_scratch import _alternate_lifetimes, _logical_operands, check_edges
from scripts.research.stored_d9_schedule_comparison import fixed_graph, load_receipt
from scripts.research.store_view_proof import StoreViewProof, digest
from solver.memory_contract import MemoryContract, run_and_check
from solver.memory_contract.benchmark import observe_indices, shape
from verification.memory_alias import MemLayout
from scripts.reschedule_kernel import _recover_shifted, emit, greedy


def scratch_peak(layout, ops, clocks) -> int:
    births, lasts = _alternate_lifetimes(layout, ops, clocks, layout.size)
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
        if peak <= layout.size:
            ranked.append((max(clocks) + 1, peak, label, clocks))
    return sorted(ranked)


def materialize(graph, layout, clocks, shifted=(), *, store_views=None):
    """Place scratch at the proposed clocks and verify every reaching scratch word."""
    if len(clocks) != len(graph.ops) or any(type(clock) is not int or clock < 0 for clock in clocks):
        raise ValueError("expected a nonnegative integer clock for each physical issue")
    check_edges(graph.edges, clocks)
    if layout.store_view_locations and store_views is None:
        raise ValueError("scratch views require a validated SSA proof")
    if store_views is not None:
        if (
            digest(layout.tape) != store_views.source
            or layout.store_view_locations not in ((), store_views.views)
            or store_views.size != layout.size
        ):
            raise ValueError("store-view proof belongs to a different physical source")
        source = checked_ops({"instrs": layout.tape})
        if [(op.index, op.cycle, op.engine, op.slot) for op in graph.ops] != [
            (op.index, op.cycle, op.engine, op.slot) for op in source
        ]:
            raise ValueError("store-view retiming requires original physical issue identities")
        check_edges(chronological_memory(source), clocks)
    if any(graph.ops[i].engine != "valu" or graph.ops[i].slot[0] in NON_SHIFTABLE for i in shifted):
        raise ValueError("requested shift needs an eligible binary vector issue")
    births, lasts = _alternate_lifetimes(layout, graph.ops, clocks, layout.size)
    components = {root: replace(value, spans={}) for root, value in layout.components.items()}
    for version, offset in layout.offsets.items():
        spans = components[layout.root(version)].spans
        mask = (1 << (lasts[version] + 1)) - (1 << births[version])
        old = spans.get(offset, 0)
        if old & mask:
            raise ValueError("tied scratch versions overlap at the proposed clocks")
        spans[offset] = old | mask
    bases = allocate(SimpleNamespace(components=components), layout.size, repack_one=True)
    ops = checked_ops({"instrs": layout.lower(bases)})
    reordered = sorted((replace(op, cycle=clocks[op.index]) for op in ops), key=lambda op: (op.cycle, op.index))
    demanded = layout.demanded_store_indices
    expected = _logical_operands(graph.ops, layout.size, demanded)
    if _logical_operands(reordered, layout.size, demanded) != expected:
        raise ValueError("a reaching scratch operand changed")
    result = emit(replace(graph, ops=ops), clocks, frozenset(shifted), preserve_empty_ticks=store_views is not None)
    checked_ops({"instrs": result})
    if store_views is not None:
        store_views.recheck(result, ops, clocks)
    return result, {
        "components": len(components),
        "checked_word_reads": sum(map(len, expected.values())),
    }


def chronological_memory(ops):
    """Preserve the order of effects, including reads of pre-bundle memory."""
    ordered = sorted(
        (op for op in ops if op.engine == "store" or op.engine == "load" and op.slot[0] != "const"),
        key=lambda op: (op.cycle, op.engine == "store", op.index),
    )
    return {
        (left.index, right.index): int(left.engine == "store" and left.cycle != right.cycle)
        for left, right in zip(ordered, ordered[1:])
    }


def checked_store_view_graph(tape, ssa, *, scratch_size=SCRATCH_SIZE, keep_padding_live=False):
    """Build a physical graph with authenticated scratch masks and full memory edges."""
    proof = StoreViewProof.validate(tape, ssa, scratch_size=scratch_size)
    ops = checked_ops(tape)
    if not keep_padding_live:
        layout = ScratchLayout(tape["instrs"], proof.size, demanded_vstores=proof.views)
        ops = [
            replace(op, reads=op.reads[: 1 + VIEW_LANES]) if op.index in layout.demanded_store_indices else op
            for op in ops
        ]
    memory = chronological_memory(ops)
    edges, raw = scratch_edges(ops)
    for edge, lag in memory.items():
        edges[edge] = max(edges.get(edge, 0), lag)
    return Graph(ops, edges, len(memory), raw, memory, MemLayout.from_metadata(tape, require_complete=True)), proof


def reallocate(
    tape, fixed, output: Path, *, pooled: bool, memory_source: str, store_views=None, keep_padding_live=False
) -> dict:
    output.mkdir(parents=True)
    # Match the graph's issue identities while preserving each engine's slot order.
    code = [{engine: [] for engine, slots in bundle.items() if not slots} for bundle in tape["instrs"]]
    for op in fixed.ops:
        code[op.cycle].setdefault(op.engine, []).append(list(op.slot))
    if code != tape["instrs"]:
        raise ValueError("fixed graph and source tape differ")
    layout = ScratchLayout(
        code,
        store_views.size if store_views else SCRATCH_SIZE,
        demanded_vstores=store_views.views if store_views and not keep_padding_live else (),
    )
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
            result, accounting = materialize(timed, layout, clocks, shifted, store_views=store_views)
            standard = logical.layout
            if store_views:
                contract = observe_indices(MemoryContract.from_record(tape), bool(tape.get("values_only", True)))
                contract = replace(contract, layouts=("frozen7", "local8"))
                benchmark = shape(standard.forest_height, standard.batch_size, standard.rounds)
                replay = run_and_check(result, contract, shape=benchmark, seeds=(3, 7, 123, 8931))
                if not replay["ok"]:
                    raise ValueError("; ".join(replay["violations"]))
            else:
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
        if store_views is not None:
            receipt["validated_store_views"] = len(store_views.views)
            receipt["projected_store_views"] = len(layout.store_view_locations)
            receipt["source_sha"] = store_views.source
            receipt["physical_replays"] = len(replay["samples"])
            receipt["memory_contract"] = replay["contract"]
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
    parser.add_argument(
        "--checked-store-views",
        action="store_true",
        help="validate lowered SSA views before narrowing their scratch liveness",
    )
    parser.add_argument(
        "--keep-store-padding-live", action="store_true", help="keep all eight source words live as a control"
    )
    args = parser.parse_args()
    if args.keep_store_padding_live and not args.checked_store_views:
        parser.error("--keep-store-padding-live requires --checked-store-views")
    store_views = None
    if args.checked_store_views:
        if args.model is not None:
            parser.error("--checked-store-views uses the original chronological memory order")
        tape = json.loads(args.kernel.read_bytes())
        fixed, store_views = checked_store_view_graph(
            tape, load_receipt(args.receipt), keep_padding_live=args.keep_store_padding_live
        )
    else:
        tape, fixed = fixed_graph(args)
    receipt = reallocate(
        tape,
        fixed,
        args.output,
        pooled=args.synchronous_valu_shift,
        memory_source="chronological" if store_views else "production proto" if args.model else "archived SSA receipt",
        store_views=store_views,
        keep_padding_live=args.keep_store_padding_live,
    )
    print(json.dumps(receipt), flush=True)


if __name__ == "__main__":
    main()
