"""Verify an engine's near-tight issue window against its common predecessor service."""

import argparse
import json
from pathlib import Path
import sys
from types import SimpleNamespace

from scripts.kernel_lift import Graph, asap, check_schedule, condense, heights, scratch_edges, value_dependency_graph
from scripts.research.constant_issue_repair import checked_layouts, checked_ops, instruction_digest
from scripts.research.window_escape import verify_window_escape
from scripts.research.retiming_windows import mandatory_window_floor, verify_mandatory_window_proof

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ssa-gather-fields"))
from alias_retime import audit_graph, footprints, memory_edges


def physical(tape):
    ops = checked_ops(tape)
    traces = [footprints(tape["instrs"], SimpleNamespace(ops=ops), header) for header in (7, 8)]
    memory = memory_edges(ops, traces, stable_store_slots=True, frontier=True)
    edges, raw = scratch_edges(ops)
    for edge, delay in memory.items():
        edges[edge] = max(edges.get(edge, 0), delay)
    graph = Graph(ops, edges, len(memory), raw, memory, checked_layouts(tape)[0])
    audited = audit_graph(graph, traces, stable_store_slots=True, frontier=True)
    if violations := check_schedule(graph, [op.cycle for op in ops]):
        raise ValueError(f"source clocks violate the mandatory graph: {violations[:4]}")
    return graph, audited


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tape", type=Path)
    parser.add_argument("proof", type=Path)
    args = parser.parse_args()
    raw = json.loads(args.tape.read_bytes())
    tape = dict(instrs=raw, forest_height=10, batch_size=256, rounds=16, values_only=True, seed=123)
    proof = json.loads(args.proof.read_bytes())
    if instruction_digest(raw) != proof["source_sha256"]:
        raise ValueError("the ordered instruction digest differs")
    fixed, audits = physical(tape)
    fixed_result = verify_window_escape(fixed, proof)
    free = value_dependency_graph(fixed)
    groups = condense(free)
    free_floor = mandatory_window_floor(
        free, groups, asap(free, groups), heights(free, groups), (), (), lower=0, horizon=proof["horizon"]
    )
    if free_floor is None:
        raise ValueError("no free-scratch window floor found")
    free_bound = verify_mandatory_window_proof(free, free_floor)
    print(
        json.dumps(
            dict(
                source_sha256=proof["source_sha256"], audits=audits, fixed=fixed_result, free_scratch_bound=free_bound
            ),
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
