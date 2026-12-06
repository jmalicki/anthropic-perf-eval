"""Compare fixed scalar, forced vector and optional reaching groups in the full finite-alias model."""

import argparse
import json
from pathlib import Path
import sys
from types import SimpleNamespace

from fuse import coalesce
from scripts.kernel_lift import Graph, check_schedule, scratch_edges
from scripts.research.constant_issue_repair import (
    checked_layouts,
    checked_ops,
    instruction_digest,
    read_json,
    verify_reference,
)
from scripts.research.retiming_revectorization import reaching_octets
from scripts.reschedule_kernel import cpsat, emit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ssa-gather-fields"))
from alias_retime import audit_graph, footprints, memory_edges


def physical(tape):
    ops = checked_ops(tape)
    traces = [footprints(tape["instrs"], SimpleNamespace(ops=ops), h) for h in (7, 8)]
    mem = memory_edges(ops, traces, stable_store_slots=True, frontier=True)
    edges, raw = scratch_edges(ops)
    for pair, distance in mem.items():
        edges[pair] = max(edges.get(pair, 0), distance)
    g = Graph(ops, edges, len(mem), raw, mem, checked_layouts(tape)[0])
    audit = audit_graph(g, traces, stable_store_slots=True, frontier=True)
    if err := check_schedule(g, [o.cycle for o in ops]):
        raise ValueError(err[:4])
    return g, audit


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("out", type=Path)
    p.add_argument("--budget", type=float, default=2)
    p.add_argument("--limit", type=int, default=20)
    p.add_argument("--arms", nargs="+", choices=("original", "forced", "open"), default=("original", "forced", "open"))
    a = p.parse_args()
    a.out.mkdir()
    source = read_json(a.source)
    if isinstance(source, list):
        source = dict(instrs=source, forest_height=10, batch_size=256, rounds=16, values_only=True, seed=123)
    if [source[k] for k in ("forest_height", "batch_size", "rounds")] != [10, 256, 16]:
        raise ValueError("full benchmark with both standard header layouts required")
    for mode in a.arms:
        tape, selection = coalesce(source, a.limit) if mode == "forced" else (source, None)
        g, audit = physical(tape)
        options = reaching_octets(g.ops) if mode == "open" else None
        hint = [o.cycle for o in g.ops]
        times, shifted, info = cpsat(
            g,
            hint,
            a.budget,
            600,
            workers=1,
            seed=0,
            log=False,
            optional_octets=options,
            use_mandatory_window_floor=True,
            record_first_incumbent=True,
        )
        summary = {
            k: info.get(k)
            for k in (
                "status",
                "objective",
                "bound",
                "stop",
                "deterministic_time",
                "branches",
                "first_incumbent",
                "critical_path",
            )
        }
        summary.update(
            mode=mode,
            source_sha256=instruction_digest(tape["instrs"]),
            hint_cycles=len(tape["instrs"]),
            budget=a.budget,
            optional_candidates=len(options or ()),
            forced_groups=selection if mode == "forced" else None,
            overlap_audits=audit,
        )
        if times is not None:
            if shifted:
                raise ValueError("this control only permits packing scalar operations")
            selected = info.get("revectorized", ())
            result = emit(g, times, revectorized=selected)
            verify_reference(source | dict(instrs=result), source)
            summary.update(
                fused=len(selected), cycles=len(result), symbolic=True, candidate_sha256=instruction_digest(result)
            )
            if len(result) < len(tape["instrs"]):
                (a.out / f"{mode}-witness.json").write_text(json.dumps(result, separators=(",", ":")))
        (a.out / f"{mode}.json").write_text(json.dumps(summary, indent=2) + "\n")
        print(json.dumps(summary), flush=True)


if __name__ == "__main__":
    main()
