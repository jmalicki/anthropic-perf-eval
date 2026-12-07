"""Probe fresh scratch colors while retaining issue encodings and audited memory effects."""

import argparse
from dataclasses import replace
import gzip
import json
from pathlib import Path
from types import SimpleNamespace

from alias_retime import audit_graph, footprints, memory_edges
from prove import SOURCE
from scripts.kernel_lift import Graph, check_schedule, scratch_edges
from scripts.research.constant_issue_repair import checked_layouts, checked_ops, instruction_digest, verify_reference
from scripts.research.core_guided_retiming import check_frame
from scripts.research.scratch_version_layout import ScratchLayout
from scripts.research.scratch_window_release import required_edges
from scripts.research.stored_d9_reallocate import materialize, scratch_peak
from scripts.reschedule_kernel import cpsat


def solve(tape, out, horizon, budget):
    code = tape["instrs"]
    assert instruction_digest(code) == SOURCE
    ops = checked_ops(tape)
    traces = [footprints(code, SimpleNamespace(ops=ops), h) for h in (7, 8)]
    memory = memory_edges(ops, traces, stable_store_slots=True, frontier=True)
    edges, raw = scratch_edges(ops)
    for k, gap in memory.items():
        edges[k] = max(edges.get(k, 0), gap)
    graph = Graph(ops, edges, len(memory), raw, memory, checked_layouts(tape)[0])
    audit = audit_graph(graph, traces, stable_store_slots=True, frontier=True)
    value_edges = {k: lag for k, lag in edges.items() if k in graph.raw or k in memory}
    layout = ScratchLayout(code, 1536)
    graph = replace(graph, edges=value_edges)
    graph = replace(graph, edges=required_edges(graph, layout))
    source = [op.cycle for op in ops]
    assert not check_schedule(graph, source)
    dates, shifts, info = cpsat(
        graph,
        source,
        budget,
        240,
        workers=1,
        seed=0,
        log=True,
        use_mandatory_window_floor=True,
        propagate_mandatory_windows=True,
        target_horizon=horizon,
        use_hint=True,
    )
    assert not shifts
    info.pop("wall_seconds", None)
    if "mandatory_window_floor" in info:
        info["mandatory_window_floor"].pop("operations", None)
    info.update(edges=len(graph.edges), memory_overlap_audit=audit, requested_deterministic_units=budget)
    if dates is not None:
        assert not check_schedule(graph, dates)
        info["peak"] = scratch_peak(layout, graph.ops, dates)
        try:
            placed, meta = materialize(graph, layout, dates)
            candidate = tape | {"instrs": placed}
            verify_reference(candidate, tape)
            samples = [
                row for header in checked_layouts(tape) for row in check_frame(placed, header, [1, 67, 123, 9241])
            ]
        except ValueError as error:
            info["physical_error"] = str(error)
        else:
            info.update(physical_cycles=len(placed), sha256=instruction_digest(placed), replays=samples, **meta)
            (out / "candidate.json").write_text(json.dumps(candidate) + "\n")
    return info


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("out", type=Path)
    p.add_argument("--horizon", type=int, default=887)
    p.add_argument("--budget", type=float, default=4)
    args = p.parse_args()
    args.out.mkdir()
    src = Path(__file__).with_name("two-record-888.json.gz")
    tape = json.loads(gzip.decompress(src.read_bytes()))
    report = solve(tape, args.out, args.horizon, args.budget)
    (args.out / "receipt.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
