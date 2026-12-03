"""Batch slices of straight-line public tapes: a public reference at a reduced batch.

The public builders assert their shape (h10/b256/r16), so they cannot be captured at a
reduced size. This keeps the public emission instead: it slices out of the full tape the
slots that the final values of the first G lane groups (items 0 .. 8G-1) depend on,
including the shared setup those groups use, and drops everything else.

Slicing is dynamic: the tape is executed on random inputs; each slot's
read-after-write producers are recorded per scratch word and per memory word (concrete
addresses), and the slice is the union over the inputs of the backward closure from the last
writers of the selected output words, traced until 16 consecutive inputs add no slot. The kept slots, in their original bundles with empty
bundles dropped, form the "thinned" program. It is checked on 128 further
inputs (values of items 0 .. 8G-1 vs the frozen reference); this is a sampled check, not a
proof that the slice is closed for every input.

The thinned program is then rescheduled with ``scripts.reschedule_kernel.greedy`` (height
priority) over the graph ``scripts.kernel_lift.lift`` builds for it: exact scratch edges at the
kept addresses and memory edges only where Z3 finds two addresses can be equal (Assumption A;
``--memory program`` instead keeps every pair with a store in program order), and the
rescheduled program is checked the same way. Both programs run on the full b256 frozen image and read only what
the kept slots read; the interface is f(tree, values[0:8G]) -> values[0:8G] with zero
initial indices, i.e. the cold h10/r16 kernel at batch 8G, values only, on the public
tape's own fixed addresses (its ABI, not the native one).

With ``--cpsat-deterministic-time``, the same lifted graph is also scheduled by CP-SAT,
using the shorter calendar as a hint. Engines, instructions and addresses stay fixed.
The CP-SAT result is checked on the same seeds and its bound applies to that graph.

    uv run python -m scripts.research.public_batch_slice artifacts/public-kernels/880.kernel.json \
        --groups 4 --cpsat-deterministic-time 10 [--out directory]
"""

from __future__ import annotations

import argparse
import collections
import json
import math
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.research.public_reference_reducer import accesses  # noqa: E402
from upstream.tests import frozen_problem as frozen  # noqa: E402

ENGINES = ("alu", "valu", "load", "store", "flow")
VLEN = frozen.VLEN


def _image(tape: dict, seed: int):
    random.seed(seed)
    forest = frozen.Tree.generate(tape["forest_height"])
    inputs = frozen.Input.generate(forest, tape["batch_size"], tape["rounds"])
    memory = frozen.build_mem_image(forest, inputs)
    expected = list(frozen.reference_kernel2(memory.copy()))[-1]
    return memory, expected


def _slots(bundles):
    for b, bundle in enumerate(bundles):
        for engine in bundle:
            if engine == "debug":
                continue
            for k, slot in enumerate(bundle[engine]):
                yield (b, engine, k), engine, slot


NO_EFFECT_FLOW = ("pause", "halt")


def word_effects(engine: str, slot, scratch) -> list:
    """Per written word, the words it is computed from (lane-exact; operands of width 1
    feed every lane). Memory addresses are resolved against the entering scratch state."""
    from scripts.inspect_schedule import slot_effects

    name = slot[0]
    writes, reads = slot_effects(engine, list(slot))
    sources = [[("scratch", a + i) for i in range(w)] for a, w in reads]
    targets = [("scratch", a + i) for a, w in writes for i in range(w)]
    if engine == "load" and name != "const":
        pointer = slot[2] + (slot[3] if name == "load_offset" else 0)
        sources.append([("memory", scratch[pointer] + i) for i in range(len(targets))])
    if engine == "store":
        width = VLEN if name == "vstore" else 1
        targets = [("memory", scratch[slot[1]] + i) for i in range(width)]
    out = []
    for lane, target in enumerate(targets):
        deps = []
        for words in sources:
            if len(targets) > 1 and len(words) == len(targets):
                deps.append(words[lane])  # lane-wise operand
            else:
                deps.extend(words)  # scalar operand or address: feeds every lane
        out.append((target, deps))
    return out


def trace_dependencies(tape: dict, seed: int, outputs: range):
    """Execute the tape at word granularity; return (producers per (slot, written word) node,
    the nodes that last wrote the selected output words)."""
    memory, expected = _image(tape, seed)
    bundles = [{e: [tuple(s) for s in slots] for e, slots in b.items()} for b in tape["instrs"]]
    machine = frozen.Machine(memory, [], frozen.DebugInfo({}))
    machine.enable_pause = machine.enable_debug = False
    core = machine.cores[0]
    last = {}  # ("scratch"|"memory", address) -> (slot id, word)
    producers = {}
    for b, bundle in enumerate(bundles):
        live = {e: slots for e, slots in bundle.items() if e != "debug"}
        if not any(live.values()):
            continue
        written = []
        for engine, slots in live.items():
            for k, slot in enumerate(slots):
                if engine == "flow" and slot[0] not in ("select", "vselect", "add_imm"):
                    if slot[0] == "halt" and b == len(bundles) - 1:
                        continue
                    if slot[0] == "pause":
                        continue
                    raise ValueError(f"control flow at bundle {b}: only straight-line tapes can be sliced")
                for target, deps in word_effects(engine, slot, core.scratch):
                    node = ((b, engine, k), target)
                    producers[node] = {last[w] for w in deps if w in last}
                    written.append((target, node))
        machine.step(bundle, core)
        for target, node in written:  # slot order: a later slot's write wins
            last[target] = node
    values = memory[6]
    if machine.mem[values : values + tape["batch_size"]] != expected[values : values + tape["batch_size"]]:
        raise ValueError(f"seed {seed}: the full tape differs from the frozen reference")
    roots = {last[("memory", values + i)] for i in outputs}
    return producers, roots


def slice_tape(tape: dict, groups: int, *, stable: int = 16, max_seeds: int = 256, first_seed: int = 1):
    """Slots owning a word in the union of the per-input word-level backward closures,
    traced until `stable` consecutive inputs add no slot. Returns (kept slot ids, inputs traced). Sampled: not a closure proof."""
    outputs = range(groups * VLEN)
    kept, unchanged, seed = set(), 0, first_seed
    while unchanged < stable:
        if seed - first_seed >= max_seeds:
            raise ValueError(f"slice did not stabilise within {max_seeds} inputs")
        producers, roots = trace_dependencies(tape, seed, outputs)
        before = len(kept)
        closure, stack = set(), list(roots)  # per input: a kept node may have new producers
        while stack:
            sid = stack.pop()
            if sid in closure:
                continue
            closure.add(sid)
            stack.extend(producers[sid] - closure)
        kept |= {node[0] for node in closure}
        unchanged = unchanged + 1 if len(kept) == before else 0
        seed += 1
    return kept, seed - first_seed


def thinned_program(tape: dict, kept: set) -> list[dict]:
    out = []
    for b, bundle in enumerate(tape["instrs"]):
        new = {}
        for engine, slots in bundle.items():
            chosen = [list(s) for k, s in enumerate(slots) if (b, engine, k) in kept]
            if chosen:
                new[engine] = chosen
        if new:
            out.append(new)
    return out


def check(tape: dict, bundles: list[dict], groups: int, seeds) -> int:
    """Run on the full frozen image; compare values of items 0 .. 8G-1. Returns the cycle count."""
    program = [{e: [tuple(s) for s in slots] for e, slots in b.items()} for b in bundles]
    cycles = None
    for seed in seeds:
        memory, expected = _image(tape, seed)
        machine = frozen.Machine(memory, program, frozen.DebugInfo({}))
        machine.enable_pause = machine.enable_debug = False
        machine.run()
        values = memory[6]
        n = groups * VLEN
        if machine.mem[values : values + n] != expected[values : values + n]:
            raise ValueError(f"seed {seed}: sliced program values differ from the reference")
        if cycles is not None and machine.cycle != cycles:
            raise ValueError("straight-line program changed length between inputs")
        cycles = machine.cycle
    if cycles is None:
        raise ValueError("checking a slice requires at least one replay seed")
    return cycles


def conservative_graph(bundles: list[dict]):
    """Graph for reschedule_kernel: exact scratch edges, memory ops kept in program order
    whenever at least one of the pair is a store (no alias analysis: sound, over-constrained)."""
    from scripts.inspect_schedule import slot_effects
    from scripts.kernel_lift import Graph, scratch_edges
    from verification.memory_alias import KOp

    ops = []
    for b, bundle in enumerate(bundles):
        for engine in ENGINES:
            for slot in bundle.get(engine, ()):
                writes, reads = slot_effects(engine, slot)
                ops.append(
                    KOp(
                        len(ops),
                        b,
                        engine,
                        list(slot),
                        [a + i for a, w in reads for i in range(w)],
                        [a + i for a, w in writes for i in range(w)],
                        mem="load"
                        if engine == "load" and slot[0] != "const"
                        else "store"
                        if engine == "store"
                        else None,
                    )
                )
    edges, raw = scratch_edges(ops)
    memory = {}
    mem_ops = [op for op in ops if op.mem]
    last_store = None
    loads_since = []
    for op in mem_ops:  # program order (bundle, then engine order: loads before stores)
        if op.mem == "load":
            if last_store is not None:
                memory[(last_store.index, op.index)] = 1
            loads_since.append(op)
        else:  # same-cycle stores commit in slot order, and emit() keeps program order
            if last_store is not None:
                memory[(last_store.index, op.index)] = 0
            for load in loads_since:  # a load reads before a same-cycle store writes
                memory.setdefault((load.index, op.index), 0)
            loads_since = []
            last_store = op
    for (s, d), lat in memory.items():
        if edges.get((s, d), -1) < lat:
            edges[(s, d)] = lat
    return Graph(ops, edges, len(memory), raw, memory)


def counts(bundles) -> dict:
    c = collections.Counter()
    for bundle in bundles:
        for engine, slots in bundle.items():
            c[engine] += len(slots)
    return {e: c[e] for e in ENGINES}


MEMORY_ORDERS = ("alias", "program")


def measure(
    tape: dict,
    groups: int,
    *,
    check_seeds=tuple(range(10_000, 10_128)),
    memory: str = "alias",
    try_reallocation: bool = False,
    cpsat_dtime: float | None = None,
    cpsat_workers: int = 1,
) -> dict:
    """memory="alias": scratch and memory edges from scripts.kernel_lift.lift on the thinned
    program (memory edges only where Z3 finds the addresses can be equal, Assumption A).
    memory="program": exact scratch edges, memory ops in program order wherever a store is
    involved (no alias analysis)."""
    from scripts.kernel_lift import asap, lift, value_dependency_graph
    from scripts.reschedule_kernel import emit, greedy
    from verification.memory_alias import MemLayout

    if cpsat_dtime is not None and (not math.isfinite(cpsat_dtime) or cpsat_dtime <= 0 or cpsat_workers < 1):
        raise ValueError("fixed-instruction CP-SAT requires a positive deterministic budget and worker count")
    if try_reallocation and memory != "alias":
        raise ValueError("scratch reallocation requires alias-based memory dependencies")
    kept, traced = slice_tape(tape, groups)
    thinned = thinned_program(tape, kept)
    thinned_cycles = check(tape, thinned, groups, check_seeds)
    if memory == "alias":
        graph = lift(thinned, MemLayout.from_metadata(tape))
    elif memory == "program":
        graph = conservative_graph(thinned)
    else:
        raise ValueError(f"memory must be one of {MEMORY_ORDERS}")
    start = greedy(graph, "height")
    rescheduled = emit(graph, start)
    rescheduled_cycles = check(tape, rescheduled, groups, check_seeds)
    solved = None
    if cpsat_dtime is not None:
        from scripts.kernel_lift import check_schedule
        from scripts.research.fixed_instruction_control import solve_fixed

        original = [op.cycle for op in graph.ops]
        for name, calendar in (("thinned", original), ("greedy", start)):
            bad = check_schedule(graph, calendar)
            if bad:
                raise ValueError(f"{name} calendar violates the fixed graph: {bad[0]}")
        hint, hint_kind = (original, "thinned") if max(original) <= max(start) else (start, "rescheduled")
        solved = solve_fixed(graph, hint, thinned, cpsat_dtime, workers=cpsat_workers)
        solved["hint"] = hint_kind
        if solved["status"] not in ("OPTIMAL", "FEASIBLE", "UNKNOWN"):
            raise ValueError(f"fixed-instruction CP-SAT rejected a graph with a checked hint: {solved['status']}")
        if "bundles" in solved:
            bundles = solved["bundles"]
            solved["cycles"] = check(tape, bundles, groups, check_seeds)
            solved["issues"] = counts(bundles)
            if solved["bound"] > solved["cycles"] or (
                solved["status"] == "OPTIMAL" and solved["bound"] != solved["cycles"]
            ):
                raise ValueError("fixed-instruction CP-SAT bound disagrees with the executed calendar")
    reallocated = None
    if try_reallocation:
        from scripts.research.slice_realloc import AllocationError, reallocate

        try:
            fresh = reallocate(graph)
            bundles = fresh["bundles"]
            reallocated = {
                "cycles": check(tape, bundles, groups, check_seeds),
                "issues": counts(bundles),
                "words_used": fresh["words_used"],
                "kept_orderings": fresh["kept_orderings"],
            }
        except (AllocationError, ValueError, IndexError) as exc:
            reallocated = {"error": f"{type(exc).__name__}: {exc}"}
    return {
        "groups": groups,
        "kept_slots": len(kept),
        "traced_inputs": traced,
        "memory_order": memory,
        "check_seeds": [check_seeds[0], check_seeds[-1], len(check_seeds)],
        "thinned": {"cycles": thinned_cycles, "issues": counts(thinned)},
        "rescheduled": {"cycles": rescheduled_cycles, "issues": counts(rescheduled)},
        # Longest latency path of the rescheduled graph (scratch edges at the kept addresses and
        # the chosen memory edges): a lower bound for that graph only.
        "graph_critical_path": max(asap(graph)) + 1,
        # Longest path over value edges only (read-after-write plus memory edges): drops the
        # write-after-read/write ordering that the inherited scratch addresses impose, so it
        # bounds every re-allocation of the same ops (the scratch limit is not enforced).
        "value_critical_path": max(asap(value_dependency_graph(graph))) + 1,
        "rescheduled_bundles": rescheduled,
        "thinned_bundles": thinned,
        **({"cpsat": solved} if cpsat_dtime is not None else {}),
        **({"reallocated": reallocated} if try_reallocation else {}),
    }


def measure_path(path: str, groups: int, check_seeds, memory: str, cpsat_dtime: float, cpsat_workers: int) -> dict:
    """Isolate Python OR-Tools from the native extension in ladder rungs."""
    return measure(
        json.loads(Path(path).read_text()),
        groups,
        check_seeds=check_seeds,
        memory=memory,
        cpsat_dtime=cpsat_dtime,
        cpsat_workers=cpsat_workers,
    )


def best_schedule(row: dict) -> str:
    """The shortest replayed program, with the original order winning ties."""
    kinds = ["thinned", "rescheduled"]
    if (row.get("cpsat") or {}).get("bundles") is not None:
        kinds.append("cpsat")
    return min(kinds, key=lambda kind: row[kind]["cycles"])


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("tape", type=Path)
    parser.add_argument("--groups", type=int, nargs="+", default=[4])
    parser.add_argument("--memory", choices=MEMORY_ORDERS, default="alias")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--reallocate", action="store_true", help="also try a new scratch allocation and replay it")
    parser.add_argument("--cpsat-deterministic-time", type=float, help="budget for fixed-instruction CP-SAT")
    parser.add_argument("--cpsat-workers", type=int, default=1)
    args = parser.parse_args(argv)
    if args.cpsat_deterministic_time is not None and (
        not math.isfinite(args.cpsat_deterministic_time) or args.cpsat_deterministic_time <= 0 or args.cpsat_workers < 1
    ):
        parser.error("fixed-instruction CP-SAT requires a positive deterministic budget and worker count")
    if args.reallocate and args.memory != "alias":
        parser.error("--reallocate requires --memory alias")
    tape = json.loads(args.tape.read_text())
    for g in args.groups:
        if not 1 <= g <= tape["batch_size"] // VLEN:
            parser.error("--groups must be between 1 and batch_size/8")
        row = measure(
            tape,
            g,
            memory=args.memory,
            try_reallocation=args.reallocate,
            cpsat_dtime=args.cpsat_deterministic_time,
            cpsat_workers=args.cpsat_workers,
        )
        row["selected"] = best_schedule(row)
        programs = {
            "rescheduled": row.pop("rescheduled_bundles"),
            "thinned": row.pop("thinned_bundles"),
        }
        if row.get("cpsat") and "bundles" in row["cpsat"]:
            programs["cpsat"] = row["cpsat"].pop("bundles")
        bundles = programs[row["selected"]]
        print(json.dumps(row), flush=True)
        if args.out:
            args.out.mkdir(parents=True, exist_ok=True)
            (args.out / f"{args.tape.stem}.g{g}.kernel.json").write_text(
                json.dumps(
                    {
                        "forest_height": tape["forest_height"],
                        "batch_size": tape["batch_size"],
                        "rounds": tape["rounds"],
                        "instrs": bundles,
                    }
                )
            )
    return 0


if __name__ == "__main__":
    sys.exit(main())
