"""Compare exact scratch RAW with several projections of the abstract memory graph."""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
from types import SimpleNamespace
import sys

from scripts.kernel_lift import Graph, asap, condense, heights, scratch_edges, NON_SHIFTABLE
from scripts.reschedule_kernel import capacity_window_floor
from scripts.research.constant_issue_repair import checked_ops, instruction_digest
from scripts.research.frame_provenance import N, Word, bundle_effect, commit, constant

sys.path.insert(0, str(Path.cwd() / "docs/research/ssa-gather-fields"))
from alias_retime import footprints, memory_edges


def observations(ops):
    last = {}
    readers = defaultdict(lambda: defaultdict(set))
    rows = defaultdict(list)
    for op in ops:
        rows[op.cycle].append(op)
    for _, row in sorted(rows.items()):
        for op in row:
            for addr in op.reads:
                if addr in last:
                    producer = last[addr]
                    readers[producer.index][addr].add(op.index)
        for op in row:
            for addr in op.writes:
                last[addr] = op
    return readers, rows


def lane_trace(code, rows, base):
    index = base + 2047
    value = index + 256
    header = [16, 2047, 256, 10, base, index, value]
    if base == 8:
        header.append(value + 256)
    memory = list(map(constant, header)) + [
        constant(0) if index <= a < value else Word(origin=a) for a in range(base, value + 256)
    ]
    scratch = [constant(0)] * N
    result = {}
    for tick, bundle in enumerate(code):
        for op in rows[tick]:
            if op.engine not in ("load", "store") or op.slot[0] == "const":
                continue
            kind, *args = op.slot
            shift = args[2] if kind == "load_offset" else 0
            addr = scratch[(args[1] if op.engine == "load" else args[0]) + shift].values
            assert addr is not None
            width = 8 if kind in ("vload", "vstore") else 1
            result[op.index] = tuple(frozenset(a + lane for a in addr) for lane in range(width))
        commit(bundle_effect(bundle, scratch, memory, tick=tick), scratch, memory)
    return result


def project(ops, lanes, readers, mask="observed"):
    out = {}
    for idx, groups in lanes.items():
        op = ops[idx]
        if op.engine == "store":
            out[idx] = (set(), set().union(*groups))
            continue
        offset = op.slot[3] if op.slot[0] == "load_offset" else 0
        start = op.slot[1] + offset
        kept = [g for slot, g in enumerate(groups) if mask == "all" or readers[idx].get(start + slot)]
        out[idx] = (set().union(*kept), set())
    return out


def tag(ops, edge):
    a, b = edge
    if ops[a].engine == "store":
        return "waw" if ops[b].engine == "store" else "raw"
    return "war"


def prof(ops, scratch, mem, elig):
    edges = dict(scratch)
    for pair, lat in mem.items():
        edges[pair] = max(edges.get(pair, 0), lat)
    graph = Graph(ops, edges, len(mem), set(scratch), mem)
    c = condense(graph)
    heads, tails = asap(graph, c), heights(graph, c)
    return graph, heads, tails, capacity_window_floor(graph, heads, tails, elig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tape", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    raw = json.loads(args.tape.read_bytes())
    code = [bundle for bundle in (raw if isinstance(raw, list) else raw["instrs"]) if bundle]
    ops = checked_ops(dict(instrs=code))
    readers, rows = observations(ops)
    _, raw_s = scratch_edges(ops)
    scratch = dict.fromkeys(raw_s, 1)
    elig = {o.index for o in ops if o.engine == "valu" and o.slot[0] not in NON_SHIFTABLE}
    pure = prof(ops, scratch, {}, elig)
    lanes = {base: lane_trace(code, rows, base) for base in (7, 8)}
    all_mem = [project(ops, lanes[h], readers, "all") for h in (7, 8)]
    assert all_mem == [footprints(code, SimpleNamespace(ops=ops), h) for h in (7, 8)]
    demand_mem = [project(ops, lanes[h], readers) for h in (7, 8)]
    full = [memory_edges(ops, [tr], stable_store_slots=True, frontier=True) for tr in all_mem]
    base = prof(ops, scratch, full[0] | full[1], elig)
    target = [o.index for o in ops if o.slot[0] == "vload" and pure[2][o.index] == 3 and base[2][o.index] >= 22]
    print("sha", instruction_digest(code), "target", len(target), "pure", pure[3], flush=True)
    result = {}
    for scope in ("abi7", "abi8", "union"):
        sl = {"abi7": slice(0, 1), "abi8": slice(1, 2), "union": slice(None)}[scope]
        for name, traces in (("all", all_mem), ("demand", demand_mem)):
            mem = memory_edges(ops, traces[sl], stable_store_slots=True, frontier=True)
            for variant, types in [
                ("all", {"raw", "war", "waw"}),
                ("raw", {"raw"}),
                ("minus_war", {"raw", "waw"}),
                ("minus_waw", {"raw", "war"}),
                ("anti", {"war", "waw"}),
            ]:
                reduced = {e: v for e, v in mem.items() if tag(ops, e) in types}
                g, h, t, k = prof(ops, scratch, reduced, elig)
                row = dict(
                    edges=len(reduced),
                    edge_types=dict(Counter(tag(ops, e) for e in reduced)),
                    bound=k,
                    target_survivors=sum(t[i] >= 22 for i in target),
                    target_tail_distribution=sorted(Counter(t[i] - 1 for i in target).items()),
                )
                if variant == "all" or (scope == "union" and name == "demand"):
                    print(scope, name, variant, row, flush=True)
                result[f"{scope}.{name}.{variant}"] = row
    details = []
    for idx in target:
        o = ops[idx]
        details.append(
            dict(
                id=idx,
                tick=o.cycle,
                slot=o.slot,
                scratch_tail=pure[2][idx] - 1,
                full_tail=base[2][idx] - 1,
                lanes=[
                    dict(
                        lane=l,
                        scratch=o.slot[1] + l,
                        users=sorted(readers[idx][o.slot[1] + l]),
                        addresses={h: sorted(lanes[h][idx][l]) for h in (7, 8)},
                    )
                    for l in range(8)
                ],
            )
        )
    with args.out.open("x") as output:
        json.dump(
            dict(source_sha256=instruction_digest(code), graphs=result, target=details), output, separators=(",", ":")
        )


if __name__ == "__main__":
    main()
