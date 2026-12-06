"""Repack the interleaved tape's scratch and retime both verified bindings."""

from argparse import ArgumentParser
import gzip
import json
from pathlib import Path

from retime import compact, digest, read_tape, replay, source_graph
from scripts.kernel_lift import asap, check_schedule, condense, heights
from scripts.reschedule_kernel import capacity_window_floor, emit, greedy
from scripts.research.retiming_windows import mandatory_window_floor, verify_mandatory_window_proof
from scripts.research.scratch_version_layout import ScratchLayout, allocate, verify_versions


SOURCE_SHA = "90e4f435e8d74d5f51360a2e0e0227317daf93acd5a12ab4eb931c5e258841ce"
NATIVE_SHA = "4e516339101725ec6fa7b4a3c2cc04078d66dafed8fa561fd97e6b31813f612b"
SCRATCH = 1536


def analyze(graph):
    groups = condense(graph)
    heads = asap(graph, groups)
    tails = heights(graph, groups)
    path = max(head + tail for head, tail in zip(heads, tails, strict=True))
    one_sided = capacity_window_floor(graph, heads, tails, set())
    candidates = {policy: greedy(graph, policy) for policy in ("height", "original")}
    clocks = min(candidates.values(), key=max)
    horizon = max(clocks) + 1
    if check_schedule(graph, clocks):
        raise ValueError("retiming violates fixed physical precedence")
    proof = mandatory_window_floor(
        graph,
        groups,
        heads,
        tails,
        set(),
        set(),
        lower=max(path, one_sided["bound"]),
        horizon=horizon,
        propagate=True,
    )
    if proof is not None and verify_mandatory_window_proof(graph, proof) != proof["bound"]:
        raise ValueError("invalid two-sided window proof")
    tape = emit(graph, clocks, preserve_empty_ticks=True)
    return tape, {
        "critical_path": path,
        "one_sided": one_sided,
        "window_proof": proof,
        "heuristics": {policy: max(ticks) + 1 for policy, ticks in candidates.items()},
        "schedule_sha256": digest(tape),
    }


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("native", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--local-control", action="store_true")
    args = parser.parse_args()
    source = read_tape(args.source, SOURCE_SHA)
    native = read_tape(args.native, NATIVE_SHA)
    layout = ScratchLayout(source, SCRATCH)
    if args.local_control:
        assignment = {root: component.origin for root, component in layout.components.items()}
        for index, word in ((6, 83), (180, 618)):
            _, engine, slot, operands = layout.slots[index]
            field, version, offset = operands[0]
            root = layout.root(version)
            if (engine, slot[0], field, offset, layout.offsets[version], layout.components[root].width) != (
                "flow",
                "add_imm",
                1,
                0,
                0,
                1,
            ):
                raise ValueError("source ADD_IMM component changed")
            assignment[root] = word
        examples = ((1, 6), (154, 180))
    else:
        assignment = allocate(layout, SCRATCH, reuse_gap=1, repack_one=True)
        examples = ((0, 4), (154, 180))
    rebound = layout.lower(assignment)
    checked = verify_versions(source, rebound, SCRATCH, SCRATCH)

    old, old_memory, _, old_audit = source_graph(source, compact_store_frontier=True)
    new, new_memory, _, new_audit = source_graph(rebound, compact_store_frontier=True)
    if old_memory != new_memory or old.raw != new.raw or old.memory != new.memory:
        raise ValueError("binding changed a value dependency or a proved address footprint")
    reuse_examples = []
    for before, after in examples:
        pair = before, after
        overlap = set(old.ops[before].writes) & set(old.ops[after].writes)
        if old.edges.get(pair) != 1 or not overlap or pair in old.raw or pair in old.memory:
            raise ValueError("expected a scratch-only write ordering edge")
        if pair in new.edges:
            raise ValueError("illustrative reuse edge remains after placement")
        reuse_examples.append(
            {
                "issues": pair,
                "original_ticks": [old.ops[i].cycle for i in pair],
                "original_operands": [old.ops[i].slot for i in pair],
                "rebound_operands": [new.ops[i].slot for i in pair],
                "original_shared_words": sorted(overlap),
            }
        )
    old_tape, fixed = analyze(old)
    new_tape, changed = analyze(new)
    fixed["physical_replay"] = replay(native, source, old_tape)
    changed["physical_replay"] = replay(native, rebound, new_tape)
    evidence = {
        "source_sha256": digest(source),
        "binding_sha256": digest(rebound),
        "native_sha256": digest(native),
        "components": len(layout.components),
        "relocated_components": sum(layout.components[r].origin != base for r, base in assignment.items()),
        "initial_read_words": len(layout.initial_reads),
        "checked_read_lanes": checked,
        "removed_reuse_examples": reuse_examples,
        "scratch_extent": max(word for op in new.ops for word in (*op.reads, *op.writes)) + 1,
        "memory_edge_count": len(new.memory),
        "original_alias_audit": old_audit,
        "rebound_alias_audit": new_audit,
        "fixed": fixed,
        "rebound": changed,
    }
    args.output.mkdir()
    for name, tape in (("binding", rebound), ("schedule", new_tape), ("receipt", evidence)):
        (args.output / f"{name}.json.gz").write_bytes(gzip.compress(compact(tape), mtime=0))
    print(
        json.dumps(
            {
                "replayed": [len(old_tape), len(new_tape)],
                "bounds": [fixed["window_proof"]["bound"], changed["window_proof"]["bound"]],
                "schedule_sha256": changed["schedule_sha256"],
            }
        )
    )


if __name__ == "__main__":
    main()
