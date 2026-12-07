"""Price the protected-memory obligation on straight-line full benchmark tapes."""

import argparse
from collections import Counter
from importlib.metadata import version
import json
from pathlib import Path
import random
import sys
from types import SimpleNamespace

import problem
from problem import SCRATCH_SIZE
from upstream.tests import frozen_problem
from scripts.inspect_schedule import slot_effects
from scripts.kernel_lift import Graph, check_schedule, scratch_edges
from scripts.research.affine_select_repack import issue, phased_slots
from scripts.research.constant_issue_repair import checked_layouts, checked_ops, instruction_digest, read_json
from scripts.research.fixed_instruction_control import solve_fixed
from scripts.reschedule_kernel import emit
from verification.kernel_dataflow import _WrittenMemory
from verification.memory_alias import AliasTerms

RESEARCH = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(RESEARCH / "scatter-alias-retiming"), str(RESEARCH / "ssa-gather-fields")]
from alias_retime import audit_graph, footprints, memory_edges  # noqa: E402
from source_frame import prove  # noqa: E402


def address_domains(code, header):
    domains = {}

    def observe(t, scratch, memory):
        for engine in ("load", "store"):
            for i, op in enumerate(code[t].get(engine, ())):
                if op[0] == "const":
                    continue
                ptr = op[2] if engine == "load" else op[1]
                if op[0] == "load_offset":
                    ptr += op[3]
                addrs = scratch[ptr].values
                width = 8 if op[0] in ("vload", "vstore") else 1
                if not addrs or min(addrs) < 0 or max(addrs) + width > len(memory):
                    raise ValueError(f"unproved access at {t} {engine} {i}")
                domains[t, engine, i] = addrs

    prove(code, header, observe=observe)
    return domains


def observed(header, preserve):
    slab = header + 2047
    return set(range(slab + 256, slab + 512)) | (set(range(slab)) if preserve else set())


def slice_code(code, profiles, preserve):
    live = set()
    memory = {h: observed(h, preserve) for h in profiles}
    out = [{} for _ in code]
    removed = []
    for t in reversed(range(len(code))):
        reads, killed = set(), set()
        memory_reads = {h: set() for h in profiles}
        memory_kills = {h: set() for h in profiles}
        for e, slots in code[t].items():
            for i, op in enumerate(slots):
                dst, src = slot_effects(e, op)
                if e == "store":
                    width = src[1][1]
                    lanes = set()
                    for h, domains in profiles.items():
                        bases = domains[t, e, i]
                        lanes.update(j for j in range(width) if any(a + j in memory[h] for a in bases))
                        # Only words shared by every possible destination are definitely overwritten.
                        memory_kills[h].update(range(max(bases), min(bases) + width))
                    if not lanes:
                        removed.append((t, e, i, op))
                        continue
                    reads.add(op[1])
                    reads.update(op[2] + j for j in lanes)
                else:
                    [(base, width)] = dst
                    lanes = {j for j in range(width) if base + j in live}
                    killed.update(range(base, base + width))
                    if op[0] in ("//", "cdiv", "%", "<<"):
                        lanes = set(range(width))
                    if not lanes:
                        removed.append((t, e, i, op))
                        continue
                    for base_reg, reg_width in src:
                        reads.update(base_reg + (j if reg_width == width else 0) for j in lanes)
                    if e == "load" and op[0] != "const":
                        for h, domains in profiles.items():
                            memory_reads[h].update(a + j for a in domains[t, e, i] for j in lanes)
                out[t].setdefault(e, []).append(op)
        live.difference_update(killed)
        live.update(reads)
        for h in profiles:
            memory[h].difference_update(memory_kills[h])
            memory[h].update(memory_reads[h])
    return [b for b in out if b], sorted(removed)


def symbolic(tape, source, preserve):
    ops = [checked_ops(k) for k in (source, tape)]
    for layout in checked_layouts(tape):
        terms = AliasTerms()
        finals = []
        for branch in ops:
            mem = _WrittenMemory(terms, layout.header())
            regs = [terms.const(0)] * SCRATCH_SIZE
            for _, group in phased_slots(branch, [o.cycle for o in branch]):
                issue(terms, mem, regs, group)
            finals.append(mem)
        a, b = finals
        if any(a.load(terms.const(i)) != b.load(terms.const(i)) for i in observed(layout.forest_p, preserve)):
            raise ValueError("observable memory terms differ")


def replay(tape, preserve):
    results = []
    for layout in checked_layouts(tape):
        simulator = frozen_problem if layout.forest_p == 7 else problem
        for seed in (123, 9241):
            random.seed(seed)
            tree = simulator.Tree.generate(layout.forest_height)
            inputs = simulator.Input.generate(tree, layout.batch_size, layout.rounds)
            entry = simulator.build_mem_image(tree, inputs)
            expected = list(simulator.reference_kernel2(entry.copy()))[-1]
            machine = simulator.Machine(
                entry.copy(), tape["instrs"], simulator.DebugInfo({}), n_cores=simulator.N_CORES
            )
            machine.enable_pause = machine.enable_debug = False
            machine.run()
            indices, values = entry[5:7]
            end = values + layout.batch_size
            changed = sum(a != b for a, b in zip(entry[:indices], machine.mem[:indices], strict=True))
            if machine.mem[values:end] != expected[values:end] or machine.mem[end:] != entry[end:]:
                raise ValueError(f"output or trailing allocation changed on header {layout.forest_p}, seed {seed}")
            if preserve and changed:
                raise ValueError(f"{changed} protected words changed on header {layout.forest_p}, seed {seed}")
            results.append(dict(header=layout.forest_p, seed=seed, cycles=machine.cycle, changed_protected=changed))
    return results


def fixed_graph(tape):
    ops = checked_ops(tape)
    layouts = checked_layouts(tape)
    traces = [footprints(tape["instrs"], SimpleNamespace(ops=ops), layout.forest_p) for layout in layouts]
    memory = memory_edges(ops, traces, stable_store_slots=True, frontier=True)
    edges, raw = scratch_edges(ops)
    for edge, lag in memory.items():
        edges[edge] = max(edges.get(edge, 0), lag)
    graph = Graph(ops, edges, len(memory), raw, memory, layouts[0])
    audit = audit_graph(graph, traces, stable_store_slots=True, frontier=True)
    return graph, audit


def retime(tape, budget, preserve):
    graph, audit = fixed_graph(tape)
    clocks = [op.cycle for op in graph.ops]
    if errors := check_schedule(graph, clocks):
        raise ValueError(f"source calendar violates its fixed-instruction graph: {errors[0]}")
    result = solve_fixed(graph, clocks, tape["instrs"], budget, workers=1, seed=0, time_limit=240)
    result.update(operations=graph.n, precedences=len(graph.edges), memory_edges=graph.mem_edges, alias_audit=audit)
    bundles = result.pop("bundles", None)
    if bundles is not None:
        candidate = tape | dict(instrs=bundles)
        symbolic(candidate, tape, preserve)
        if len(bundles) < len(tape["instrs"]):
            result["replay"] = replay(candidate, preserve)
        result["cycles"] = len(bundles)
        result["candidate_sha256"] = instruction_digest(bundles)
        result["returned_source_hint"] = result.pop("returned_hint_clocks") and bundles == emit(graph, clocks)
    return result


def meters(code):
    result = Counter(e for bundle in code for e, slots in bundle.items() for _ in slots)
    return dict(
        cycles=len(code), lanes=result["alu"] + 8 * result["valu"], issues=dict(result), digest=instruction_digest(code)
    )


def verify_retiming_receipt(report, receipt):
    for entry in receipt["arms"]:
        arm = entry["arm"]
        source = report["source" if arm == "original" else arm]
        actual = source["retiming"] | dict(
            source_sha256=source["digest"], source_ticks=source["cycles"], ops=source["retiming"]["operations"]
        )
        for field in (
            "source_sha256",
            "source_ticks",
            "ops",
            "precedences",
            "memory_edges",
            "alias_audit",
            "status",
            "objective",
            "bound",
            "capacity_floor",
            "critical_path",
            "candidate_sha256",
            "returned_source_hint",
            "instruction_identity",
            "graph_checked",
        ):
            if actual.get(field) != entry[field]:
                raise ValueError(
                    f"{arm} retiming receipt mismatch for {field}: {actual.get(field)!r} != {entry[field]!r}"
                )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("--out", type=Path)
    p.add_argument("--verify-retiming-receipt", type=Path, help="check a pinned three-arm retiming receipt")
    p.add_argument(
        "--retime-dtime", type=float, help="also retime each fixed instruction tape at this deterministic budget"
    )
    p.add_argument(
        "--retired", action="store_true", help="include source tick, engine, slot, and operands of each retired issue"
    )
    args = p.parse_args()
    data = read_json(args.source)
    tape = (
        data
        if isinstance(data, dict)
        else dict(instrs=data, forest_height=10, batch_size=256, rounds=16, values_only=True, seed=123)
    )
    if [tape[k] for k in ("forest_height", "batch_size", "rounds")] != [10, 256, 16]:
        raise ValueError("full benchmark required")
    code = tape["instrs"]
    receipt = None
    if args.verify_retiming_receipt is not None:
        receipt = json.loads(args.verify_retiming_receipt.read_text())
        if [entry["arm"] for entry in receipt["arms"]] != ["original", "protected", "values"]:
            p.error("the receipt must contain the original, protected, and Values-only arms")
        if args.retime_dtime != receipt["settings"]["deterministic_time"]:
            p.error("--retime-dtime must match the receipt's deterministic limit")
        if version("ortools") != receipt["ortools_version"]:
            p.error("OR-Tools version does not match the receipt")
        if instruction_digest(code) != receipt["arms"][0]["source_sha256"]:
            p.error("source instruction digest does not match the receipt")
    checked_ops(tape)
    profiles = {h: address_domains(code, h) for h in (7, 8)}
    if args.out:
        args.out.mkdir()
    report = {"source": meters(code) | dict(replay=replay(tape, True))}
    if args.retime_dtime is not None:
        report["source"]["retiming"] = retime(tape, args.retime_dtime, True)
    for name, preserve in (("protected", True), ("values", False)):
        sliced, removed = slice_code(code, profiles, preserve)
        reduced = tape | dict(instrs=sliced)
        symbolic(reduced, tape, preserve)
        report[name] = meters(reduced["instrs"]) | dict(replay=replay(reduced, preserve))
        if args.retime_dtime is not None:
            report[name]["retiming"] = retime(reduced, args.retime_dtime, preserve)
        if args.retired:
            report[name]["retired"] = removed
        if args.out:
            (args.out / (name + ".json")).write_text(json.dumps(reduced, separators=(",", ":")) + "\n")
    if receipt is not None:
        verify_retiming_receipt(report, receipt)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
