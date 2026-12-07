"""Compare stock pooled placement with an ordinal-only calendar portfolio."""

import argparse
from dataclasses import replace
import gzip
from hashlib import sha256
from itertools import chain
import json
from pathlib import Path

from retime import read_tape, source_graph
from problem import SCRATCH_SIZE
from scripts.kernel_lift import NON_SHIFTABLE, value_dependency_graph
from scripts.research.constant_issue_repair import checked_layouts, instruction_digest, verify_reference
from scripts.research.core_guided_retiming import check_frame
from scripts.research.pooled_physical_record import issue_counts, physical_graph
from scripts.research.scratch_version_layout import ScratchLayout
from scripts.research.scratch_window_release import required_edges
from scripts.research.stored_d9_reallocate import materialize, propose, reallocate, scratch_peak
from scripts.reschedule_kernel import _recover_shifted, greedy


def lift(tape):
    source = tape["instrs"]
    graph, _, _, audit = source_graph(source, compact_store_frontier=True)
    receipt = {
        "layouts": [7, 8],
        "source_sha256": instruction_digest(source),
        "memory": [[a, b, lag] for (a, b), lag in sorted(graph.memory.items())],
    }
    # The exact frontier was audited on both headers by source_graph. The
    # alternate stock lift uses a different definition for its memory rows.
    fixed = physical_graph(tape, receipt, audit=False)
    if fixed.edges != graph.edges or fixed.raw != graph.raw:
        raise ValueError("pooling adapter changed the source graph")
    return fixed, audit, sha256(json.dumps(receipt, separators=(",", ":")).encode()).hexdigest()


def ordinal_place(tape, fixed, out, *, replay_header=None):
    layout = ScratchLayout(tape["instrs"], SCRATCH_SIZE)
    graph = value_dependency_graph(fixed)
    timed = replace(graph, edges=required_edges(graph, layout))
    neutral = replace(timed, ops=[replace(op, cycle=0) for op in timed.ops])
    order = [op.index for op in timed.ops]
    seeds = []
    for pooled in (False, True):
        seeds.append((f"ordinal-{pooled}", greedy(neutral, "original", project_valu_shift=pooled)))
        seeds.extend(
            (f"rank-{pooled}-{name}", candidate)
            for name, candidate in propose(timed, order, pooled=pooled)
            if name in {"backward-6", "forward-6"}
        )
    ranked = []
    seen = set()
    for tag, seed in seeds:
        alternatives = chain([(tag, seed)], ((f"{tag}-{name}", c) for name, c in propose(timed, seed, pooled=True)))
        for name, clocks in alternatives:
            identity = tuple(clocks)
            if identity not in seen:
                seen.add(identity)
                ranked.append((max(clocks) + 1, scratch_peak(layout, timed.ops, clocks), name, clocks))
    eligible = {op.index for op in timed.ops if op.engine == "valu" and op.slot[0] not in NON_SHIFTABLE}
    refused = 0
    for _, peak, name, clocks in sorted(ranked):
        if peak > SCRATCH_SIZE:
            continue
        try:
            shifted = _recover_shifted(timed, clocks, eligible)
            result, accounting = materialize(timed, layout, clocks, shifted)
            for abi in checked_layouts(tape):
                if replay_header is None or replay_header == abi.forest_p:
                    check_frame(result, abi, [3, 7, 123, 8931])
            verify_reference(tape | {"instrs": result}, tape)
        except ValueError:
            refused += 1
            continue
        out.mkdir()
        (out / "kernel.json").write_text(json.dumps(tape | {"instrs": result}, separators=(",", ":")))
        (out / "clocks.json").write_text(json.dumps(clocks, separators=(",", ":")) + "\n")
        return accounting | {
            "cycles": len(result),
            "peak_live_words": peak,
            "synchronous_shifts": len(shifted),
            "priority": name,
            "distinct_proposals": len(ranked),
            "rejected_materializations": refused,
        }
    raise ValueError(f"No ordinal candidate allocated, from {len(ranked)} distinct proposals")


def run(source, digest, output, mode):
    code = read_tape(source, digest)
    tape = {"forest_height": 10, "batch_size": 256, "rounds": 16, "instrs": code}
    graph, audit, memory_sha = lift(tape)
    print(
        json.dumps({"source": digest, "mode": mode, "memory_rows": len(graph.memory), "memory_audit": audit}),
        flush=True,
    )
    if mode == "stock":
        result = reallocate(tape, graph, output, pooled=True, memory_source="audited two-ABI compact frontier")
    else:
        result = ordinal_place(tape, graph, output)
    candidate = json.loads((output / "kernel.json").read_bytes())
    verify_reference(candidate, tape)
    seeds = [1, 67, 123, 9241]
    cases = [sample for abi in checked_layouts(candidate) for sample in check_frame(candidate["instrs"], abi, seeds)]
    normalized = json.dumps(candidate["instrs"], sort_keys=True, separators=(",", ":")).encode()
    ordered = json.dumps(candidate["instrs"], separators=(",", ":")).encode()
    receipt = result | {
        "policy": mode,
        "source_sha256": digest,
        "source_cycles": len(code),
        "source_issues": issue_counts(tape),
        "emitted_issues": issue_counts(candidate),
        "emitted_ordered_sha256": instruction_digest(candidate["instrs"]),
        "emitted_canonical_sha256": sha256(normalized).hexdigest(),
        "clock_vector_sha256": sha256((output / "clocks.json").read_bytes()).hexdigest(),
        "memory_rows": len(graph.memory),
        "memory_receipt_sha256": memory_sha,
        "memory_audit": audit,
        "symbolic_memory_equal": True,
        "physical_replay": cases,
    }
    (output / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
    (output / "instructions.json.gz").write_bytes(gzip.compress(ordered, mtime=0))
    print(json.dumps(receipt), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("digest")
    parser.add_argument("output", type=Path)
    parser.add_argument("--policy", choices=("stock", "ordinal"), default="ordinal")
    options = parser.parse_args()
    run(options.source, options.digest, options.output, options.policy)
