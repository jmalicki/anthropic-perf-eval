"""Round-prefix slices of a straight-line tape: groups 0..G-1, rounds 0..k, live-out in scratch.

The interface of a prefix rung is f(tree, values[0:8G]) -> mix_{k+1}[0:8G], where
``mix_r[i] = hashed_{r-1}[i] ^ tree[idx_r[i]]`` is the hash input of round r (for r = k + 1,
the value after round k combined with the next node). The hash input is the observable
because tapes that defer the hash's final XOR constant into their node tables hold it
exactly, while they never hold the hashed value itself (the same observable as
scripts/research/public_reference_reducer.py).

The tape is executed on a few inputs with every written scratch word recorded; for each item
the first written (slot, word) whose value equals the reference mix on every input is its
live-out. The slice is the word-level backward closure of those live-outs (as in
public_batch_slice.py), unioned over inputs until stable, then thinned and rescheduled the
same two ways: greedy at the inherited addresses, and greedy over value edges with fresh
addresses that keep the live-outs live to the end. Every program is executed and the live-out
words compared with the reference on fresh inputs.

    uv run python -m scripts.research.prefix_slice TAPE --groups 1 --rounds 3
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.research.public_batch_slice import counts, thinned_program, word_effects  # noqa: E402
from upstream.tests import frozen_problem as frozen  # noqa: E402

VLEN = frozen.VLEN


def _image(tape: dict, seed: int):
    random.seed(seed)
    forest = frozen.Tree.generate(tape["forest_height"])
    inputs = frozen.Input.generate(forest, tape["batch_size"], tape["rounds"])
    memory = frozen.build_mem_image(forest, inputs)
    ref = {}
    for _ in frozen.reference_kernel2(memory.copy(), ref):
        pass
    return memory, ref


def mix(ref: dict, rnd: int, item: int) -> int:
    return ref[rnd, item, "val"] ^ ref[rnd, item, "node_val"]


def trace(tape: dict, seed: int):
    """Execute; return (producers per (slot, word) node, value per scratch node, nodes in order)."""
    memory, ref = _image(tape, seed)
    machine = frozen.Machine(memory, [], frozen.DebugInfo({}))
    machine.enable_pause = machine.enable_debug = False
    core = machine.cores[0]
    last, producers, values, order = {}, {}, {}, []
    for b, bundle in enumerate(tape["instrs"]):
        live = {e: [tuple(s) for s in slots] for e, slots in bundle.items() if e != "debug"}
        if not any(live.values()):
            continue
        written = []
        for engine, slots in live.items():
            for k, slot in enumerate(slots):
                if engine == "flow" and slot[0] not in ("select", "vselect", "add_imm"):
                    if slot[0] in ("pause", "halt"):
                        continue
                    raise ValueError(f"control flow at bundle {b}: only straight-line tapes can be sliced")
                for target, deps in word_effects(engine, slot, core.scratch):
                    node = ((b, engine, k), target)
                    producers[node] = {last[w] for w in deps if w in last}
                    written.append((target, node))
        machine.step(live, core)
        for target, node in written:
            last[target] = node
            if target[0] == "scratch":
                values[node] = core.scratch[target[1]]
                order.append(node)
    return producers, values, order, ref


def find_live_outs(tape: dict, groups: int, rnd: int, seeds=(1, 2, 3)) -> dict:
    """item -> the first scratch node holding mix_rnd[item] on every input."""
    candidates = None
    order = None
    for seed in seeds:
        _, values, seen, ref = trace(tape, seed)
        targets = {mix(ref, rnd, i): i for i in range(groups * VLEN)}
        found = {}
        for node in seen:
            item = targets.get(values[node])
            if item is not None:
                found.setdefault(item, []).append(node)
        candidates = ({i: nodes for i, nodes in found.items()} if candidates is None else
                      {i: [n for n in candidates[i] if n in set(found.get(i, ()))] for i in candidates})
        order = order or seen
    missing = [i for i in range(groups * VLEN) if not candidates.get(i)]
    if missing:
        raise ValueError(f"round {rnd}: no scratch word holds the hash input of items {missing[:8]}")
    return {i: nodes[0] for i, nodes in candidates.items()}


def slice_prefix(tape: dict, live_outs: dict, *, stable: int = 8, max_seeds: int = 128):
    kept, unchanged, seed = set(), 0, 100
    roots = set(live_outs.values())
    while unchanged < stable:
        if seed - 100 >= max_seeds:
            raise ValueError("prefix slice did not stabilise")
        producers, _, _, _ = trace(tape, seed)
        before = len(kept)
        closure, stack = set(), list(roots)
        while stack:
            node = stack.pop()
            if node in closure:
                continue
            closure.add(node)
            stack.extend(producers.get(node, set()) - closure)
        kept |= {node[0] for node in closure}
        unchanged = unchanged + 1 if len(kept) == before else 0
        seed += 1
    return kept, seed - 100


def check(tape: dict, bundles: list[dict], rnd: int, where: dict, seeds) -> int:
    """Run; item i's live-out must be at scratch address where[i][1] right after bundle
    where[i][0] executes (None: at the end). Several groups' live-outs can share an address
    later in a program, so each is observed when it is produced."""
    program = [{e: [tuple(s) for s in slots] for e, slots in b.items()} for b in bundles]
    due = {}
    for item, (step, address) in where.items():
        due.setdefault(len(program) - 1 if step is None else step, []).append((item, address))
    for seed in seeds:
        memory, ref = _image(tape, seed)
        machine = frozen.Machine(memory, [], frozen.DebugInfo({}))
        machine.enable_pause = machine.enable_debug = False
        core = machine.cores[0]
        for step, bundle in enumerate(program):
            machine.step(bundle, core)
            bad = [i for i, address in due.get(step, ()) if core.scratch[address] != mix(ref, rnd, i)]
            if bad:
                raise ValueError(f"seed {seed}: live-out of items {bad[:8]} differs from the reference")
    return len(program)


def measure(tape: dict, groups: int, rounds: int, *, check_seeds=tuple(range(20_000, 20_064))) -> dict:
    """Prefix of `rounds` rounds (0..rounds-1): live-out = hash input of round `rounds`."""
    from scripts.kernel_lift import asap, lift, value_dependency_graph
    from scripts.reschedule_kernel import emit, greedy
    from scripts.research.slice_realloc import AllocationError, reallocate
    from verification.memory_alias import MemLayout

    live_outs = find_live_outs(tape, groups, rounds)
    kept, traced = slice_prefix(tape, live_outs)
    thinned = thinned_program(tape, kept)
    # Live-out slots: their thinned-program op index (the order thinned_program and lift use)
    # and thinned bundle index.
    index, step_of, step = {}, {}, 0
    for b, bundle in enumerate(tape["instrs"]):
        any_kept = False
        for engine, slots in bundle.items():
            for k, _ in enumerate(slots):
                if (b, engine, k) in kept:
                    index[(b, engine, k)] = len(index)
                    step_of[(b, engine, k)] = step
                    any_kept = True
        step += any_kept
    where = {i: (step_of[node[0]], node[1][1]) for i, node in live_outs.items()}
    thinned_cycles = check(tape, thinned, rounds, where, check_seeds)
    graph = lift(thinned, MemLayout.from_metadata(tape))
    start = greedy(graph, "height")
    rescheduled = emit(graph, start)
    rank = {c: r for r, c in enumerate(sorted(set(start)))}
    where_rescheduled = {i: (rank[start[index[node[0]]]], node[1][1]) for i, node in live_outs.items()}
    row = {"groups": groups, "rounds": rounds, "kept_slots": len(kept), "traced_inputs": traced,
           "check_seeds": [check_seeds[0], check_seeds[-1], len(check_seeds)],
           "thinned": {"cycles": thinned_cycles, "issues": counts(thinned)},
           "graph_critical_path": max(asap(graph)) + 1,
           "value_critical_path": max(asap(value_dependency_graph(graph))) + 1}
    try:
        row["rescheduled"] = {"cycles": check(tape, rescheduled, rounds, where_rescheduled, check_seeds),
                              "issues": counts(rescheduled)}
    except ValueError as exc:  # a live-out word overwritten after its last ancestor
        row["rescheduled"] = {"error": str(exc)}
    for priority in ("height", "original"):  # "original" keeps the tape's order: its scratch pressure
        try:
            row["reallocated"] = _reallocated(tape, thinned, rounds, live_outs, index, check_seeds, priority)
            break
        except (AllocationError, ValueError, IndexError) as exc:  # best effort: inherited stays checked
            row["reallocated"] = {"error": f"{type(exc).__name__}: {exc}", "priority": priority}
    return row


def _reallocated(tape, thinned, rounds, live_outs, index, check_seeds, priority) -> dict:
    from scripts.research.slice_realloc import reallocate
    from verification.memory_alias import MemLayout

    fresh = reallocate(thinned, MemLayout.from_metadata(tape), priority=priority,
                       live_out={(index[node[0]], node[1][1]) for node in live_outs.values()})
    new_where = {i: (None, fresh["placed"][(index[node[0]], node[1][1])]) for i, node in live_outs.items()}
    return {"cycles": check(tape, fresh["bundles"], rounds, new_where, check_seeds),
            "issues": counts(fresh["bundles"]), "words_used": fresh["words_used"], "priority": priority}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("tape", type=Path)
    parser.add_argument("--groups", type=int, default=1)
    parser.add_argument("--rounds", type=int, nargs="+", default=[3])
    args = parser.parse_args(argv)
    tape = json.loads(args.tape.read_text())
    for rounds in args.rounds:
        print(json.dumps(measure(tape, args.groups, rounds)), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
