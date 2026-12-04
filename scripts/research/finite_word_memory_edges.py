"""Build conservative memory dependences for tapes with finite physical word addresses."""

import argparse
from collections import defaultdict
import gzip
from itertools import groupby
import json
from pathlib import Path

from problem import VLEN
from scripts.research.affine_select_repack import layouts, read_json
from scripts.research.constant_issue_repair import checked_ops, instruction_digest
from scripts.research.dead_packet_store_lanes import address_word, state
from verification.memory_alias import AliasTerms
from verification.packet_layout_frame import validate_straight_line_tape


def memory_edges(ops, layout):
    terms = AliasTerms()
    header = layout.header()
    memory, events = state(ops, terms, header)
    memory_ops = (op for op in ops if address_word(op) is not None)
    writes, readers = defaultdict(set), defaultdict(set)
    edges = {}
    end = header[6] + header[2]
    for _, bundle in groupby(zip(memory_ops, events, strict=True), key=lambda pair: pair[0].cycle):
        # Reads observe pre-bundle memory. Aliased stores commit in original slot order.
        for op, (tick, engine, opcode, base) in sorted(bundle, key=lambda pair: pair[0].engine == "store"):
            if (op.cycle, op.engine, op.slot[0]) != (tick, engine, opcode):
                raise ValueError("symbolic events and original instruction identities disagree")
            width = VLEN if opcode in ("vload", "vstore") else 1
            starts = memory.destinations(base) if engine == "store" else memory.possible.get(base)
            if not starts or min(starts) < 0 or max(starts) + width > end:
                raise ValueError(f"operation {op.index} lacks a finite in-bounds {width}-word footprint")
            if engine == "load":
                touched = {start + lane for start in starts for lane in range(width)}
                for word in touched & memory.written:
                    for writer in writes[word]:
                        edges[writer, op.index] = 1
                    readers[word].add(op.index)
            else:
                for lane in range(width):
                    for start in starts:
                        word = start + lane
                        for earlier in writes[word] | readers[word]:
                            if earlier != op.index:
                                edges.setdefault((earlier, op.index), 0)
                        # A conditional write can miss the word, leaving every prior version live.
                        if len(starts) == 1:
                            writes[word].clear()
                            readers[word].clear()
                        writes[word].add(op.index)
    return edges


def receipt(tape):
    validate_straight_line_tape(tape["instrs"])
    ops = checked_ops(tape)
    headers = layouts(tape, require_complete=True)
    if "n_nodes" in tape and (type(tape["n_nodes"]) is not int or tape["n_nodes"] != headers[0].n_nodes):
        raise ValueError("node count disagrees with forest height")
    combined = {}
    counts = []
    for header in headers:
        edges = memory_edges(ops, header)
        counts.append(len(edges))
        for edge, lag in edges.items():
            combined[edge] = max(lag, combined.get(edge, 0))
    return dict(
        source_sha256=instruction_digest(tape["instrs"]),
        source_shape={key: tape[key] for key in ("forest_height", "batch_size", "rounds")},
        layouts=[header.forest_p for header in headers],
        layout_edge_counts=counts,
        memory=[[src, dst, lag] for (src, dst), lag in sorted(combined.items())],
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    result = receipt(read_json(args.source))
    with gzip.open(args.output, "xt") as stream:
        json.dump(result, stream, separators=(",", ":"))
    print(
        json.dumps({key: value for key, value in result.items() if key != "memory"} | {"edges": len(result["memory"])})
    )


if __name__ == "__main__":
    main()
