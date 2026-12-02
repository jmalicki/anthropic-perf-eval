"""Check a finite arithmetic-issue cut on a physical straight-line calendar."""

from __future__ import annotations

import argparse
import hashlib
import itertools
import json
from collections import defaultdict
from pathlib import Path

from problem import SLOT_LIMITS, VLEN
from scripts.inspect_schedule import slot_effects
from scripts.kernel_lift import Graph, asap, condense, heights, scratch_edges
from scripts.static_bounds import SHIFTABLE_OPCODES
from verification.memory_alias import KOp

WAR = Path(__file__).with_name("woven_scratch_war.json")


def tape_key(code):
    # Slot order within an engine is retained. Engine order is immaterial after
    # rejecting simultaneous writes to the same scratch word.
    return hashlib.sha256(json.dumps(code, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def decode(code, split_fma=False, *, split_binary=True):
    ops = []
    for t, bundle in enumerate(code):
        written = set()
        for engine, slots in sorted(bundle.items()):
            if engine not in SLOT_LIMITS or engine == "debug" or len(slots) > SLOT_LIMITS[engine]:
                raise ValueError("invalid issue engine or capacity")
            for slot in slots:
                if (
                    engine == "alu"
                    and slot[0] not in SHIFTABLE_OPCODES
                    or engine == "valu"
                    and slot[0] not in SHIFTABLE_OPCODES | {"vbroadcast", "multiply_add"}
                ):
                    raise ValueError("unrecognized arithmetic opcode")
                if engine == "flow" and slot[0] not in {"vselect", "select", "add_imm"}:
                    raise ValueError("only straight-line data operations are supported")
                if engine == "load" and slot[0] not in {"load", "vload", "load_offset", "const"}:
                    raise ValueError("unrecognized load")
                if engine == "store" and slot[0] not in {"store", "vstore"}:
                    raise ValueError("unrecognized store")
                wr, rd = slot_effects(engine, slot)
                writes = [x for a, n in wr for x in range(a, a + n)]
                if written.intersection(writes):
                    raise ValueError(f"ambiguous simultaneous scratch writers at {t}")
                written.update(writes)
                split = split_binary and slot[0] in SHIFTABLE_OPCODES or split_fma and slot[0] == "multiply_add"
                if engine == "valu" and split:
                    if len(writes) != VLEN or not all(n == VLEN for _, n in rd):
                        raise ValueError("unexpected lane geometry")
                    for lane, dest in enumerate(writes):
                        reads = [a + lane for a, _ in rd]
                        ops.append(KOp(len(ops), t, "alu", [slot[0], dest, *reads], reads, [dest]))
                else:
                    reads = [x for a, n in rd for x in range(a, a + n)]
                    ops.append(KOp(len(ops), t, engine, slot, reads, writes))
    return ops


def omit_unread_writes(ops):
    latest = {}
    live = defaultdict(set)
    for _, group in itertools.groupby(ops, key=lambda op: op.cycle):
        bundle = list(group)
        for op in bundle:
            for w in op.reads:
                if w in latest:
                    live[latest[w]].add(w)
        for op in bundle:
            latest.update(dict.fromkeys(op.writes, op.index))
    return [
        KOp(op.index, op.cycle, op.engine, op.slot, op.reads, [w for w in op.writes if w in live[op.index]])
        for op in ops
    ]


def demand(ops, edges, raw, horizon, start, end):
    graph = Graph(ops, edges, 0, raw, {})
    reduced = condense(graph)
    heads, tails = asap(graph, reduced), heights(graph, reduced)
    return sum(
        VLEN if o.engine == "valu" else int(o.engine == "alu")
        for o, head, tail in zip(ops, heads, tails, strict=True)
        if head >= start and horizon - tail < end
    )


def check(code, horizon, start, end, *, support=None, omit_dead=False, split_fma=False, verify_minimal=False):
    if not 0 <= start < end <= horizon:
        raise ValueError("expected [start, end) inside the proposed makespan")
    ops = decode(code, split_fma)
    original_words = sum(len(o.writes) for o in ops)
    if omit_dead:
        ops = omit_unread_writes(ops)
    edges, raw = scratch_edges(ops)
    if any(ops[a].cycle + gap > ops[b].cycle for (a, b), gap in edges.items()):
        raise ValueError("reconstructed order excludes the source calendar")
    checked = None
    if support is not None:
        if split_fma or support["tape_sha256"] != tape_key(code):
            raise ValueError("support references a different atom enumeration or calendar")
        checked = {tuple(edge) for edge in support["war"]}
        if any(edges.get(edge) != 0 or edge in raw for edge in checked):
            raise ValueError("listed edge is not an actual zero-lag scratch anti-dependency")
        edges = {edge: gap for edge, gap in edges.items() if gap or edge in raw or edge in checked}
    cap = (SLOT_LIMITS["alu"] + VLEN * SLOT_LIMITS["valu"]) * (end - start)
    work = demand(ops, edges, raw, horizon, start, end)
    if verify_minimal:
        if not checked or work <= cap:
            raise ValueError("minimality requires a supplied overflowing support")
        for edge in checked:
            gap = edges.pop(edge)
            smaller = demand(ops, edges, raw, horizon, start, end)
            edges[edge] = gap
            if smaller > cap:
                raise ValueError(f"support still overflows this interval without {edge}")
    return {
        "horizon": horizon,
        "interval": [start, end],
        "atoms": len(ops),
        "lane_demand": work,
        "lane_capacity": cap,
        "excess": work - cap,
        "war_edges": len(checked) if checked is not None else sum(d == 0 for d in edges.values()),
        "omitted_writes": original_words - sum(len(o.writes) for o in ops),
    }


def packed_store_cut(code, horizon, start, end):
    """Propagate indivisible arithmetic issue past one interval, then check final STORE capacity."""
    if not 0 <= start < end <= horizon:
        raise ValueError("expected [start, end) inside the proposed makespan")
    ops = decode(code)
    edges, raw = scratch_edges(ops)
    # Without WAR, every retained edge crosses a source bundle with positive lag.
    # This gives a topological order directly from the witnessed issue order.
    edges = {edge: gap for edge, gap in edges.items() if gap or edge in raw}
    if any(not 0 < gap <= ops[b].cycle - ops[a].cycle for (a, b), gap in edges.items()):
        raise ValueError("expected forward RAW/WAW edges")
    graph = Graph(ops, edges, 0, raw, {})
    reduced = condense(graph)
    heads, tails = asap(graph, reduced), heights(graph, reduced)
    weight = [VLEN if op.engine == "valu" else int(op.engine == "alu") for op in ops]
    work = sum(w for w, head, tail in zip(weight, heads, tails, strict=True) if head >= start and horizon - tail < end)
    cap = (SLOT_LIMITS["alu"] + VLEN * SLOT_LIMITS["valu"]) * (end - start)
    # This second step is needed only when the first interval still has room.
    deferred = []
    if work <= cap:
        for op, head, tail, w in zip(ops, heads, tails, weight, strict=True):
            if start <= head < end <= horizon - tail and w > cap - work:
                heads[op.index] = end
                deferred.append(op.index)
    preds = defaultdict(list)
    for (a, b), gap in edges.items():
        preds[b].append((a, gap))
    for op in ops:
        for a, gap in preds[op.index]:
            heads[op.index] = max(heads[op.index], heads[a] + gap)
    final = [op.index for op in ops if op.engine == "store" and heads[op.index] >= horizon - 1]
    return {
        "horizon": horizon,
        "interval": [start, end],
        "lane_demand": work,
        "lane_capacity": cap,
        "deferred_arithmetic": deferred,
        "final_store_atoms": final,
        "store_capacity": SLOT_LIMITS["store"],
        "excluded": work > cap or len(final) > SLOT_LIMITS["store"],
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("kernel", type=Path)
    p.add_argument("--horizon", type=int, required=True)
    p.add_argument("--interval", type=int, nargs=2, required=True, metavar=("START", "END"))
    p.add_argument(
        "--packed-store-cut",
        action="store_true",
        help="drop every WAR and propagate indivisible issue to a final STORE cut",
    )
    p.add_argument("--woven-support", action="store_true")
    p.add_argument("--omit-unread-writes", action="store_true")
    p.add_argument("--verify-minimal", action="store_true", help="verify every single edge deletion from support")
    p.add_argument("--split-fma", action="store_true", help="also relax packed FMAs to eight independent lane MACs")
    args = p.parse_args()
    code = json.loads(args.kernel.read_bytes())["instrs"]
    if args.packed_store_cut:
        if args.woven_support or args.omit_unread_writes or args.verify_minimal or args.split_fma:
            p.error("--packed-store-cut uses packed VALU and only RAW/WAW")
        print(json.dumps(packed_store_cut(code, args.horizon, *args.interval)))
        return
    print(
        json.dumps(
            check(
                code,
                args.horizon,
                *args.interval,
                support=json.loads(WAR.read_bytes()) if args.woven_support else None,
                omit_dead=args.omit_unread_writes,
                split_fma=args.split_fma,
                verify_minimal=args.verify_minimal,
            )
        )
    )


if __name__ == "__main__":
    main()
