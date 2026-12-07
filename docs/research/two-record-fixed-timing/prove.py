"""Authenticate the memory-independent fixed-scratch bound on the paid two-record tape."""

import argparse
from collections import Counter
import gzip
import hashlib
import json
from pathlib import Path

from scripts.kernel_lift import CAP, Graph, asap, check_schedule, condense, heights, scratch_edges
from scripts.research.constant_issue_repair import checked_layouts, checked_ops, instruction_digest
from scripts.research.core_guided_retiming import check_frame
from scripts.research.near_tight_windows import verify_near_tight_proof

SOURCE = "8418d02ad72eade4d8203e8cab75be3894920a1c7e95f22dd614b27c82fbae09"
HORIZON = 887
FIRST, LAST = 227, 706


def run(source):
    data = source.read_bytes()
    tape = json.loads(gzip.decompress(data) if source.suffix == ".gz" else data)
    code = tape["instrs"]
    assert instruction_digest(code) == SOURCE and len(code) == HORIZON + 1
    ops = checked_ops(tape)
    edges, raw = scratch_edges(ops)
    graph = Graph(ops, edges, 0, raw, {})
    assert not check_schedule(graph, [op.cycle for op in ops])
    groups = condense(graph)
    low = asap(graph, groups)
    high = [HORIZON - d for d in heights(graph, groups)]
    issues = [o.index for o in ops if o.engine == "valu" and FIRST <= low[o.index] <= high[o.index] <= LAST]
    slots = CAP["valu"] * (LAST - FIRST + 1)
    assert len(issues) == len(set(issues)) == 2881 and slots == 2880
    proof = dict(horizon=HORIZON, rounds=[], overload=["valu", FIRST, LAST, issues])
    verdict = verify_near_tight_proof(graph, proof)
    samples = [row for layout in checked_layouts(tape) for row in check_frame(code, layout, [1, 67, 123, 9241])]
    assert len(samples) == 8 and all(row["cycles"] == 888 for row in samples)
    return dict(
        ordered_instruction_sha256=SOURCE,
        scratch_edge_sha256=hashlib.sha256(
            json.dumps(sorted((u, v, lag) for (u, v), lag in edges.items()), separators=(",", ":")).encode()
        ).hexdigest(),
        window_issue_sha256=hashlib.sha256(json.dumps(issues, separators=(",", ":")).encode()).hexdigest(),
        issue_counts=dict(Counter(o.engine for o in ops)),
        precedences=len(edges),
        strongest_scope="source physical scratch order and fixed encodings; no main-memory edges in lower bound",
        checked_overload=verdict,
        physical_replays=samples,
        cp_sat_deterministic_units=0,
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path, nargs="?", default=Path(__file__).with_name("two-record-888.json.gz"))
    args = p.parse_args()
    print(json.dumps(run(args.source), indent=2, sort_keys=True))
