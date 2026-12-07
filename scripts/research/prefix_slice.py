"""Round-prefix slices of a public tape with the state stored back: a reference for k-round kernels.

The compiler builds a k-round kernel (``--rounds k``) whose observable is the values array after
round k-1: ``f(tree, values[0:8G]) -> values'[0:8G]`` for the first G groups. A public tape is a
16-round b256 kernel, so it never stores that state. This module cuts the public tape to rounds
0..k-1 for groups 0..G-1 and appends the stores, so both sides compute the same function under
the same contract ("slice+stores"). Based on w1-ladder's prefix_slice.py (salvaged, uncommitted);
the live-out is now the stored state, not the next round's hash input.

1. Run the tape on a few inputs, recording every written scratch word. For each item find the
   first written (slot, word) whose value equals ``ref[k, item, "val"] ^ d`` on every input, for
   one restore constant d shared by all items (d = 0, or a hash constant the tape defers: the
   880 keeps ``hashed ^ 0xB55A4F09``, the last stage's XOR constant, and folds it into its node
   tables). These are the live-outs.
2. Keep the word-level backward closure of the live-outs (public_batch_slice's tracer, sampled
   over inputs until stable): the slice.
3. Append the stores: the values pointer (header word 6), per group ``values + 8g``, the restore
   constant broadcast once, then per group one XOR and one VSTORE (the pointer is read before the
   slice: the 880 overwrites header words) when the group's live-outs are
   an 8-word vector (scalar XOR + STORE per item otherwise). Fresh scratch words are taken from
   words the slice never touches.
4. Check every program on fresh inputs (values[0:8G] after the run equal the reference after k
   rounds; nothing else is compared), and report the original-order program and a greedy
   reschedule over kernel_lift's graph (exact scratch edges, Z3 memory edges).

    uv run python -m scripts.research.prefix_slice TAPE --groups 1 --rounds 3 4
"""

from __future__ import annotations

import argparse
import dataclasses
import itertools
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
RESTORE_CANDIDATES = (0,) + tuple(dict.fromkeys(c for stage in frozen.HASH_STAGES for c in (stage[1], stage[4])))


def _image(tape: dict, seed: int):
    random.seed(seed)
    forest = frozen.Tree.generate(tape["forest_height"])
    inputs = frozen.Input.generate(forest, tape["batch_size"], tape["rounds"])
    memory = frozen.build_mem_image(forest, inputs)
    ref = {}
    for _ in frozen.reference_kernel2(memory.copy(), ref):
        pass
    return memory, ref


def trace(tape: dict, seed: int):
    """Execute; return (producers per (slot, word) node, value per scratch node, nodes in order, ref)."""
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


def find_live_outs(tape: dict, groups: int, rounds: int, seeds=(1, 2, 3)) -> tuple[dict, int]:
    """(item -> first scratch node holding ref[rounds, item, "val"] ^ d on every seed, d)."""
    items = range(groups * VLEN)
    common = None
    for seed in seeds:
        _, values, order, ref = trace(tape, seed)
        targets = {d: {ref[rounds, i, "val"] ^ d: i for i in items} for d in RESTORE_CANDIDATES}
        hits = {}
        for node in order:
            for d, table in targets.items():
                item = table.get(values[node])
                if item is not None:
                    hits.setdefault((d, item), []).append(node)
        if common is None:
            common = hits
        else:
            common = {key: [n for n in nodes if n in set(hits.get(key, ()))] for key, nodes in common.items()}
    for d in RESTORE_CANDIDATES:
        found = {i: common.get((d, i)) for i in items}
        if all(found.values()):
            return {i: node for g in range(groups) for i, node in _group_live_outs(found, g).items()}, d
    raise ValueError(f"round {rounds}: no restore constant gives a live-out for every item of {groups} groups")


def _group_live_outs(found: dict, group: int) -> dict:
    """One group's live-outs. Prefer one slot that writes all 8 lanes in order (the tape's own
    vector for the group): picking each lane's first holder separately can take lanes from
    different vectors, and a later op of the same group then overwrites an earlier pick before
    the group's store (865, 8 groups, 4 rounds). Otherwise each lane's first holder."""
    lanes = [VLEN * group + lane for lane in range(VLEN)]
    by_slot: dict = {}
    for lane, item in enumerate(lanes):
        for node in found[item]:
            by_slot.setdefault(node[0], {})[lane] = node
    whole = [
        (slot, nodes)
        for slot, nodes in by_slot.items()
        if len(nodes) == VLEN
        and [nodes[lane][1][1] for lane in range(VLEN)] == list(range(nodes[0][1][1], nodes[0][1][1] + VLEN))
    ]
    if whole:
        _, nodes = min(whole, key=lambda entry: min(found[lanes[0]].index(entry[1][0]), 1 << 30))
        return {item: nodes[lane] for lane, item in enumerate(lanes)}
    return {item: found[item][0] for item in lanes}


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


def touched_words(bundles: list[dict]) -> set[int]:
    from scripts.inspect_schedule import slot_effects

    words = {0}
    for bundle in bundles:
        for engine, slots in bundle.items():
            for slot in slots:
                writes, reads = slot_effects(engine, list(slot))
                for address, width in (*writes, *reads):
                    words.update(range(address, address + width))
    return words


def retired_capture_registers(thinned, timeline, live_outs, groups, used):
    """Allocate captures only after the donor and every inserted capture finish reading a block."""
    from scripts.inspect_schedule import slot_effects

    last = [-1] * frozen.SCRATCH_SIZE
    for tick, bundle in zip(timeline, thinned, strict=True):
        for engine, slots in bundle.items():
            for slot in slots:
                writes, reads = slot_effects(engine, list(slot))
                for base, width in (*writes, *reads):
                    for word in range(base, base + width):
                        last[word] = tick
    for token, (_, word) in live_outs.values():
        last[word] = max(last[word], token[0])

    blocks = range(VLEN, frozen.SCRATCH_SIZE - VLEN + 1, VLEN)
    deadlines = {base: max(last[base : base + VLEN]) for base in blocks}
    restore = next((base for base in blocks if deadlines[base] < 0), None)
    if restore is None:
        raise ValueError("UNAVAILABLE: no untouched restore vector")
    reserved = {0, *range(restore, restore + VLEN)}
    occupied = used | reserved
    head = [word for word in range(1, frozen.SCRATCH_SIZE) if word not in occupied][:3]
    if len(head) != 3:
        raise ValueError("UNAVAILABLE: no untouched store header registers")
    reserved.update(head)
    starts = {g: min(live_outs[VLEN * g + lane][0][0] for lane in range(VLEN)) for g in range(groups)}
    captures = {}
    for g in sorted(starts, key=starts.get):
        legal = [
            base for base in blocks if deadlines[base] < starts[g] and reserved.isdisjoint(range(base, base + VLEN))
        ]
        if not legal:
            raise ValueError(f"UNAVAILABLE: no retired capture vector for group {g}")
        base = max(legal, key=deadlines.get)
        captures[g] = base
        reserved.update(range(base, base + VLEN))
    tail = [w for w in range(1, frozen.SCRATCH_SIZE) if w not in reserved]
    if len(tail) < 2 * groups:
        raise ValueError("UNAVAILABLE: no store address registers")
    return restore, captures, iter(head + tail)


def store_ops(
    live_addr: dict[int, int],
    groups: int,
    restore: int,
    used: set[int],
    one_slot: dict[int, bool] | None = None,
    *,
    retired=None,
) -> tuple[list[dict], dict[int, list], dict[int, list[dict]]]:
    """(head, captures, stores), one op per bundle. The head reads the values pointer before the
    slice runs (public tapes may overwrite the header: the 880 stores into header words) and
    broadcasts the restore constant. captures[g]: (lane or None, bundle) copying the group's
    live-outs, restore constant XORed in, into a fresh vector (None: one vector op after the
    group's last live-out, when one slot writes all 8 lanes contiguously; else one ALU op per lane
    right after that lane's live-out). stores[g]: the address and the VSTORE of that vector."""
    one_slot = one_slot if one_slot is not None else {}
    vectors = (w for w in range(VLEN, frozen.SCRATCH_SIZE - VLEN, VLEN) if not used & set(range(w, w + VLEN)))
    found = list(itertools.islice(vectors, groups + 1))
    if len(found) == groups + 1:
        k_vector = found[0]
        group_vectors = dict(enumerate(found[1:]))
        for w in found:
            used = used | set(range(w, w + VLEN))
        free = (w for w in range(1, frozen.SCRATCH_SIZE) if w not in used)
    elif retired is not None:
        k_vector, group_vectors, free = retired(used)
    else:
        raise ValueError(f"UNAVAILABLE: {len(found)} free capture blocks, need {groups + 1}")
    six, pointer, k_scalar = next(free), next(free), next(free)
    head = [("load", ("const", six, 6)), ("load", ("load", pointer, six))]
    if restore:
        head += [("load", ("const", k_scalar, restore)), ("valu", ("vbroadcast", k_vector, k_scalar))]
    captures, stores = {}, {}
    for g in group_vectors:
        lanes = [live_addr[VLEN * g + lane] for lane in range(VLEN)]
        offset, address, out = next(free), next(free), group_vectors[g]
        if one_slot.get(g, True) and restore and lanes == list(range(lanes[0], lanes[0] + VLEN)):
            captures[g] = [(None, {"valu": [["^", out, lanes[0], k_vector]]})]
        else:  # per lane, right after that lane's live-out (scratch word 0 is always 0)
            captures[g] = [
                (lane, {"alu": [list(("^", out + lane, word, k_scalar) if restore else ("+", out + lane, word, 0))]})
                for lane, word in enumerate(lanes)
            ]
        stores[g] = [
            {"load": [["const", offset, VLEN * g]]},
            {"alu": [["+", address, pointer, offset]]},
            {"store": [["vstore", address, out]]},
        ]
    return [{engine: [list(slot)]} for engine, slot in head], captures, stores


def with_stores(tape: dict, kept: set, live_outs: dict, groups: int, restore: int) -> list[dict]:
    """The thinned slice in original order. Each group's live-outs are copied (restore constant
    XORed in) into a fresh vector right after they are written: a later slice op may reuse the
    live-out words. The stores to values[0:8G] come after the whole slice: a public tape may stage
    data through the values array and read it back later (the 865 does)."""
    thinned = thinned_program(tape, kept)
    index, n = {}, 0
    for b, bundle in enumerate(tape["instrs"]):
        if any((b, e, k) in kept for e, slots in bundle.items() for k in range(len(slots))):
            index[b] = n
            n += 1
    one_slot = {g: len({live_outs[VLEN * g + lane][0] for lane in range(VLEN)}) == 1 for g in range(groups)}
    head, captures, stores = store_ops(
        {i: node[1][1] for i, node in live_outs.items()},
        groups,
        restore,
        touched_words(thinned),
        one_slot,
        retired=lambda used: retired_capture_registers(thinned, index, live_outs, groups, used),
    )
    after = {}
    for g in captures:
        last = max(index[live_outs[VLEN * g + lane][0][0]] for lane in range(VLEN))
        for lane, bundle in captures[g]:
            at = last if lane is None else index[live_outs[VLEN * g + lane][0][0]]
            after.setdefault(at, []).append(bundle)
    program = list(head)
    for t, bundle in enumerate(thinned):
        program.append(bundle)
        program.extend(after.get(t, []))
    return program + [bundle for tail in stores.values() for bundle in tail]


def check(tape: dict, bundles: list[dict], groups: int, rounds: int, seeds) -> int:
    """Run on the full frozen image; values[0:8G] must equal the reference after `rounds` rounds."""
    program = [{e: [tuple(s) for s in slots] for e, slots in b.items()} for b in bundles]
    cycles = None
    for seed in seeds:
        memory, ref = _image(tape, seed)
        machine = frozen.Machine(memory, program, frozen.DebugInfo({}))
        machine.enable_pause = machine.enable_debug = False
        machine.run()
        values = memory[6]
        got = machine.mem[values : values + groups * VLEN]
        want = [ref[rounds, i, "val"] for i in range(groups * VLEN)]
        if got != want:
            raise ValueError(f"seed {seed}: stored values after {rounds} rounds differ from the reference")
        cycles = machine.cycle
    return cycles


def measure(
    tape: dict,
    groups: int,
    rounds: int,
    *,
    check_seeds=tuple(range(20_000, 20_064)),
    cpsat_dtime: float | None = None,
    cpsat_workers: int = 4,
) -> dict:
    """Rounds 0..rounds-1 of groups 0..G-1 with the state stored to values[0:8G] ("slice+stores").

    With ``cpsat_dtime``, the lifted graph is also scheduled by CP-SAT (makespan objective, VALU
    ops may run as 8 scalar ALU ops as in the compiler's model, deterministic-time budget, the
    greedy reschedule as hint), so the reference is the reference's best schedule of its own ops
    rather than a greedy one. The lifted graph keeps the tape's scratch allocation (exact RAW/WAR/
    WAW per word): its optimum is optimal for that allocation, not for the ops with renaming."""
    from scripts.kernel_lift import asap, lift
    from scripts.reschedule_kernel import emit, greedy
    from verification.memory_alias import MemLayout

    if not 1 <= rounds < tape["rounds"]:
        raise ValueError(f"rounds must be 1..{tape['rounds'] - 1}")
    live_outs, restore = find_live_outs(tape, groups, rounds)
    kept, traced = slice_prefix(tape, live_outs)
    live_addr = {i: node[1][1] for i, node in live_outs.items()}
    original = with_stores(tape, kept, live_outs, groups, restore)
    original_cycles = check(tape, original, groups, rounds, check_seeds)
    graph = lift(original, MemLayout.from_metadata(tape))
    rescheduled = emit(graph, greedy(graph, "height"))
    rescheduled_cycles = check(tape, rescheduled, groups, rounds, check_seeds)
    # Renamed relaxation: only the edges that carry a value (scratch RAW, memory store -> load), so
    # the tape's register and memory allocation (WAR/WAW) does not count. Its critical path, and its
    # CP-SAT optimum, bound any schedule of these ops under any renaming.
    renamed = dataclasses.replace(graph, edges={e: lat for e, lat in graph.edges.items() if e in graph.raw})
    renamed_bound = {"critical_path": max(asap(renamed)) + 1}
    optimal = None
    if cpsat_dtime is not None:
        from scripts.reschedule_kernel import cpsat

        hint = greedy(graph, "height")
        sched, shifted, info = cpsat(graph, hint, cpsat_dtime, 600.0, workers=cpsat_workers, valu_shift=True, log=False)
        optimal = {k: info[k] for k in ("status", "objective", "bound", "deterministic_time", "wall_seconds")}
        optimal["budget"] = cpsat_dtime
        optimal["workers"] = cpsat_workers
        if sched is not None:
            bundles = emit(graph, sched, shifted)
            optimal["cycles"] = check(tape, bundles, groups, rounds, check_seeds)
            optimal["shifted"] = len(shifted)
            optimal["issues"] = counts(bundles)
            optimal["bundles"] = bundles
        _, _, info = cpsat(
            renamed, greedy(renamed, "height"), cpsat_dtime, 600.0, workers=cpsat_workers, valu_shift=True, log=False
        )
        renamed_bound.update(
            {k: info[k] for k in ("status", "objective", "bound", "deterministic_time")}, budget=cpsat_dtime
        )
    return {
        "groups": groups,
        "rounds": rounds,
        "restore_constant": restore,
        "vector_live_outs": all(
            [live_addr[VLEN * g + lane] for lane in range(VLEN)]
            == list(range(live_addr[VLEN * g], live_addr[VLEN * g] + VLEN))
            for g in range(groups)
        ),
        "kept_slots": len(kept),
        "traced_inputs": traced,
        "check_seeds": [check_seeds[0], check_seeds[-1], len(check_seeds)],
        "original": {"cycles": original_cycles, "issues": counts(original)},
        "rescheduled": {"cycles": rescheduled_cycles, "issues": counts(rescheduled)},
        "graph_critical_path": max(asap(graph)) + 1,
        "cpsat": optimal,
        "renamed": renamed_bound,
        "original_bundles": original,
        "rescheduled_bundles": rescheduled,
    }


def measure_path(path: str, groups: int, rounds: int, cpsat_dtime: float | None = None, cpsat_workers: int = 4):
    """measure() of the tape at `path` (for a fresh interpreter: Python OR-Tools must not share a
    process with the native extension)."""
    return measure(
        json.loads(Path(path).read_text()), groups, rounds, cpsat_dtime=cpsat_dtime, cpsat_workers=cpsat_workers
    )


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("tape", type=Path)
    parser.add_argument("--groups", type=int, default=1)
    parser.add_argument("--rounds", type=int, nargs="+", default=[3])
    parser.add_argument("--cpsat-dtime", type=float, help="also schedule the slice with CP-SAT (budget)")
    parser.add_argument("--cpsat-workers", type=int, default=4)
    args = parser.parse_args(argv)
    tape = json.loads(args.tape.read_text())
    for rounds in args.rounds:
        row = measure(tape, args.groups, rounds, cpsat_dtime=args.cpsat_dtime, cpsat_workers=args.cpsat_workers)
        row.pop("original_bundles")
        row.pop("rescheduled_bundles")
        if row.get("cpsat"):
            row["cpsat"].pop("bundles", None)
        print(json.dumps(row), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
