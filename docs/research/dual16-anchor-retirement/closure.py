"""Physical scratch and memory word liveness for a counterfactual exact R7 supplier."""

from pathlib import Path
import sys
from collections import defaultdict, Counter

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [
    str(ROOT / "docs/research" / d) for d in ("r7-setup-closure", "scatter-alias-retiming", "r7-sibling-carrier")
]
import study_setup as src
from source_frame import prove
from study import source_sites
from verification.scratch_lane_demand import load_demand
from scripts.inspect_schedule import slot_effects

tape = src.read_tape(
    ROOT / "docs/research/dual16-anchor-supply/pooled-889.json.gz",
    "ff4f57c1c88cbadee419d838be1406b5d1322ed1a4e75625c4da38294c7971ae",
)
graph = src.Scratch(tape)
lo, bank, pred = src.r7_cover(graph)
replaced = set(source_sites(tape))
assert len(lo) == 64 and len(replaced) == 32
closed = src.retire(graph, lo, pred, remove_local_loads=True)


def totals(refs):
    c = Counter(ref[1] for ref in refs)
    return {"issues": dict(sorted(c.items())), "arithmetic": c["alu"] + 8 * c["valu"]}


def sym(header):
    addrs = {}

    def record(t, scratch, mem):
        for e in ("load", "store"):
            for j, op in enumerate(tape[t].get(e, ())):
                if op[0] == "const":
                    continue
                assert op[0] in ("load", "vload", "store", "vstore")
                vals = scratch[op[1 if e == "store" else 2]].values
                assert vals
                addrs[t, e, j] = set(vals)

    prove(tape, header, observe=record)
    return addrs


def versions(addresses):
    last = defaultdict(set)
    deps = defaultdict(set)
    for t, b in enumerate(tape):
        for i, op in enumerate(b.get("load", ())):
            ref = (t, "load", i)
            if op[0] == "const":
                continue
            for lane in range(8 if op[0] == "vload" else 1):
                for a in addresses[ref]:
                    deps[ref, lane].update(last[a + lane])
        for i, op in enumerate(b.get("store", ())):
            ref = t, "store", i
            bases = addresses[ref]
            width = 8 if op[0] == "vstore" else 1
            for a in {p + k for p in bases for k in range(width)}:
                new = {(ref, a - p) for p in bases if 0 <= a - p < width}
                if len(new) != len(bases):
                    new.update(last[a])
                last[a] = new
    return deps, {a: set(v) for a, v in last.items()}


def merge_profiles(profiles):
    data = defaultdict(set)
    final = defaultdict(set)
    footprints = defaultdict(set)
    for h, addresses in profiles:
        deps, last = versions(addresses)
        for cell, edges in deps.items():
            data[cell].update(edges)
        for addr, edges in last.items():
            final[h, addr].update(edges)
        for ref, bases in addresses.items():
            if ref[1] != "store":
                continue
            for base in bases:
                for i in range(8 if graph.slots[ref][0] == "vstore" else 1):
                    if base + i < h + 2047:
                        footprints[ref].add((h, base + i))
    return data, final, footprints


def whole(data, final, observed=True):
    demand = load_demand(tape)
    candidate = set()
    others = set()
    for (load, lane), versions_ in data.items():
        if load in bank:
            candidate.update(ref for ref, k in versions_)
        if load not in closed and (not observed or demand[load[0], graph.write[load][0]] & (1 << lane)):
            others.update(ref for ref, k in versions_)
    eligible = candidate - others - {ref for ref, k in final}
    left = src.retire(graph, lo | eligible, pred, remove_local_loads=True)
    return dict(
        candidates=totals(candidate),
        blocked=totals(candidate - eligible),
        removed=totals(eligible),
        increment=totals(left - closed),
        net=totals(left),
    )


def live_cover(data, final, cuts):
    pending = list(final)
    for ref in pred:
        pending.extend((ref, i) for i in range(len(graph.write[ref])))
    reached = set()
    while pending:
        key = pending.pop()
        if key in reached:
            continue
        reached.add(key)
        ref, lane = key
        if ref in cuts:
            continue
        op = graph.slots[ref]
        engine = ref[1]
        deps = []
        if engine == "load":
            if op[0] == "const":
                continue
            assert op[0] in ("load", "vload")
            deps = [op[2]]
            pending.extend(data.get(key, ()))
        elif engine == "store":
            deps = [op[1], op[2] + lane]
        else:
            [(_, width)], read = slot_effects(engine, op)
            deps = [a + (lane if n == width else 0) for a, n in read]
        for w in deps:
            parent = graph.source(w, ref[0])
            if parent is not None:
                pending.append((parent, w - graph.write[parent][0]))
    return reached - {key for key in reached if key[0] in cuts}


def frame_cover(data, original_final, footprint, cuts):
    roots = set()
    for (h, a), edges in original_final.items():
        if a >= h + 2047:
            roots.update(edges)
    oldfinal = original_final
    passes = []
    while True:
        live = live_cover(data, roots, cuts)
        ops = {r for r, _ in live}
        required = set().union(*(oldfinal[key] for ref in ops for key in footprint[ref]))
        more = required - roots
        passes.append([len(ops), len(required), len(more)])
        if not more:
            return live, passes
        roots.update(more)
