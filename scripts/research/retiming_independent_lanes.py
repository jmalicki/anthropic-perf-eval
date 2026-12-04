"""Select an original vector issue or eight independently timed scalar lanes."""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

from scripts.kernel_lift import Graph, simulator_cycles
from scripts.research.affine_select_repack import read_json
from scripts.research.constant_issue_repair import instruction_digest, lift_source, verify_reference
from scripts.research.retiming_price_certificate import expand_binary_lanes
from scripts.reschedule_kernel import cpsat, emit


def expand(source):
    ops, edges, raw, memory, groups = expand_binary_lanes(source)
    octets = tuple(lanes for lanes in groups if len(lanes) > 1)
    return Graph(ops, edges, len(memory), raw, memory, source.layout), octets


def measure(tape, budget, *, target=None):
    _, source = lift_source(tape)
    graph, octets = expand(source)
    code = tape["instrs"]
    source_clocks = [op.cycle for op in source.ops]
    lane_clocks = [op.cycle for op in graph.ops]
    warm = emit(graph, lane_clocks, revectorized=octets, preserve_empty_ticks=True)
    if len(warm) > len(code) or any(
        {engine: [tuple(slot) for slot in slots] for engine, slots in before.items() if slots}
        != {engine: [tuple(slot) for slot in slots] for engine, slots in after.items() if slots}
        for before, after in zip(code[: len(warm)], warm, strict=True)
    ):
        raise ValueError("all-vector warm hint failed to reconstruct source instruction rows")

    report = {
        "source_sha256": instruction_digest(code),
        "source_cycles": simulator_cycles(code),
        "source_issues": source.n,
        "all_vector_hint_checked": True,
        "expanded_issues": graph.n,
        "optional_vectors": len(octets),
        "deterministic_budget_per_model": budget,
    }
    best = tape
    for name, issue_graph, hint, independent in (
        ("synchronous", source, source_clocks, False),
        ("independent", graph, lane_clocks, True),
    ):
        clocks, shifted, info = cpsat(
            issue_graph,
            hint,
            budget,
            180.0,
            workers=1,
            seed=0,
            log=False,
            target_horizon=target,
            valu_shift=not independent,
            project_valu_shift=not independent,
            source_octets=octets if independent else None,
            record_first_incumbent=True,
            retry_without_hint=True,
        )
        report[name] = info
        if clocks is None:
            continue
        if any(clocks[b] < clocks[a] + lag for (a, b), lag in issue_graph.edges.items()):
            raise ValueError("selected clocks violate a checked source dependency")
        vectors = info.pop("revectorized", ())
        output = tape | {"instrs": emit(issue_graph, clocks, shifted, vectors)}
        verify_reference(output, tape)
        cycles = simulator_cycles(output["instrs"])
        info["cycles"] = cycles
        info["checked_sha256"] = instruction_digest(output["instrs"])
        info["scalarized_vectors"] = len(shifted) + (len(octets) - len(vectors) if name == "independent" else 0)
        if name == "independent":
            info["asynchronous_vectors"] = sum(len({clocks[i] for i in lanes}) > 1 for lanes in octets)
        if cycles < simulator_cycles(best["instrs"]):
            best = output
    if best is not tape and "physical_postpass" in best:
        best["parent_physical_postpass"] = best.pop("physical_postpass")
    report["best_verified_cycles"] = simulator_cycles(best["instrs"])
    if target is not None:
        report["target"] = target
        report["target_met"] = report["best_verified_cycles"] <= target
    return report, best


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--deterministic-time", required=True, type=float)
    parser.add_argument("--target", type=int, help="require a verified tape at or below this cycle count")
    parser.add_argument("--out", type=Path, help="save the verified result if the requested target is met")
    args = parser.parse_args()
    if not math.isfinite(args.deterministic_time) or args.deterministic_time <= 0:
        parser.error("deterministic time must be finite and positive")
    if args.target is not None and args.target < 1:
        parser.error("target must be positive")
    report, best = measure(read_json(args.source), args.deterministic_time, target=args.target)
    missed_target = report.get("target_met") is False
    if args.out:
        report["output_written"] = not missed_target
        if not missed_target:
            with args.out.open("x") as stream:
                json.dump(best, stream, separators=(",", ":"))
    print(json.dumps(report, indent=2))
    return int(missed_target)


if __name__ == "__main__":
    raise SystemExit(main())
