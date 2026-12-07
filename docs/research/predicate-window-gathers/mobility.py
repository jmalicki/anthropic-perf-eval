"""Bound early candidate LOADs by matching whole-port dates at fixed horizon."""

from bisect import bisect_left
from collections import Counter, defaultdict
import gzip
from hashlib import sha256
import json

from ortools.graph.python import min_cost_flow

from experiment import SOURCE, interval_after_def
from problem import SLOT_LIMITS
from scripts.kernel_lift import scratch_edges
from scripts.research.frame_provenance import bundle_effect
from scripts.research.scratch_order_cut import tape_key
from sites import memory_facts, word_versions
from source_frame import prove


def read_footprints(tape, ops, header, expected_stores):
    at_tick = defaultdict(list)
    for op in ops:
        if op.engine == "load":
            at_tick[op.cycle].append(op)
    reads = {}

    def observe(tick, scratch, memory):
        for op in at_tick[tick]:
            event = bundle_effect({"load": [op.slot]}, scratch, memory, tick=tick)
            reads[op.index] = event.reads

    accesses = []
    prove(tape, header, accesses, observe)
    stores = [writes for _, writes in accesses]
    if stores != expected_stores:
        raise ValueError("store footprints differ between source proofs")
    for tick, (seen, _) in enumerate(accesses):
        if seen != set().union(*(reads[op.index] for op in at_tick[tick])):
            raise ValueError("per-LOAD footprint union differs from the source bundle")
    store_ticks = defaultdict(list)
    for tick, words in enumerate(stores):
        for word in words:
            store_ticks[word].append(tick)
    return reads, store_ticks


def order_to_stores(words, at, store_ticks, horizon):
    """Preserve all source possible-alias orders against fixed STOREs."""
    lo, hi = 0, horizon - 1
    for word in words:
        times = store_ticks.get(word, ())
        split = bisect_left(times, at)
        if split:
            lo = max(lo, times[split - 1] + 1)
        if split < len(times):
            # A LOAD reads before same-bundle writes commit.
            hi = min(hi, times[split])
    return lo, hi


def normal_windows(ops, horizon, reads, store_ticks):
    movable = {op.index for op in ops if op.engine == "load"}
    base = {i: [0, horizon - 1] for i in movable}
    for i in base:
        for footprint, stores in zip(reads, store_ticks, strict=True):
            start, stop = order_to_stores(footprint[i], ops[i].cycle, stores, horizon)
            base[i][0] = max(base[i][0], start)
            base[i][1] = min(base[i][1], stop)
    edges, raw = scratch_edges(ops)

    def with_scratch(selected):
        windows = {i: bounds.copy() for i, bounds in base.items()}
        for (before, after), lag in selected:
            if before in movable and after not in movable:
                windows[before][1] = min(windows[before][1], ops[after].cycle - lag)
            if after in movable and before not in movable:
                windows[after][0] = max(windows[after][0], ops[before].cycle + lag)
        if any(not lo <= ops[i].cycle <= hi for i, (lo, hi) in windows.items()):
            raise ValueError("normal windows lost the original LOAD calendar")
        return {i: range(lo, hi + 1) for i, (lo, hi) in sorted(windows.items())}

    return {
        "raw_memory": with_scratch((pair, 1) for pair in raw),
        "scratch_order_memory": with_scratch(edges.items()),
    }


def early_windows(sites, facts, ops, writes, store_ticks, horizon):
    variants = {"frozen": {}, "raw_memory": {}, "scratch_order_memory": {}}
    fixed_overwrites = defaultdict(list)
    for op in ops:
        if op.engine != "load":
            for word in op.writes:
                fixed_overwrites[word].append(op.cycle)
    for site in sorted(sites, key=lambda s: s.load):
        at = ops[site.load].cycle
        # On this source the address high and the predicate are both produced
        # by fixed non-LOADs. A movable definition needs different bounds.
        if min(site.high_def, site.bit_def) < 0 or "load" in (ops[site.high_def].engine, ops[site.bit_def].engine):
            raise ValueError("expected fixed high and predicate producers")
        birth = ops[site.high_def].cycle
        lower, upper = birth + 1, min(ops[site.bit_def].cycle, at - 1)
        for (domains, _, _), stores in zip(facts, store_ticks, strict=True):
            words = {h + lane + delta for h in domains[site] for lane in site.lanes for delta in (0, site.stride)}
            lo, hi = order_to_stores(words, at, stores, horizon)
            lower, upper = max(lower, lo), min(upper, hi)
        _, frozen_high = interval_after_def(site.high, site.high_def, ops, writes, horizon)
        next_fixed = next((t for t in fixed_overwrites[site.high] if t > birth), horizon - 1)
        variants["frozen"][site.load] = range(lower, min(upper, frozen_high) + 1)
        variants["raw_memory"][site.load] = range(lower, upper + 1)
        variants["scratch_order_memory"][site.load] = range(lower, min(upper, next_fixed) + 1)
    return variants


def match(ops, normal, early, horizon):
    """Maximize early issues and then minimize other LOAD moves."""
    indices = sorted(normal)
    solver = min_cost_flow.SimpleMinCostFlow()
    arcs = []
    tick_offset = len(indices)
    sink = tick_offset + horizon
    normal_cost = len(indices) + 1
    for u, i in enumerate(indices):
        solver.set_node_supply(u, 1)
        for selected, dates in ((False, normal[i]), (True, early.get(i, ()))):
            for tick in dates:
                if not 0 <= tick < horizon:
                    raise ValueError("issue date outside makespan")
                cost = 0 if selected else normal_cost + int(tick != ops[i].cycle)
                solver.add_arc_with_capacity_and_unit_cost(u, tick_offset + tick, 1, cost)
                arcs.append((i, tick, selected))
    for tick in range(horizon):
        solver.add_arc_with_capacity_and_unit_cost(tick_offset + tick, sink, SLOT_LIMITS["load"], 0)
    solver.set_node_supply(sink, -len(indices))
    if solver.solve() != solver.OPTIMAL:
        raise ValueError("original LOAD dates should admit a complete matching")
    chosen = sorted(item for j, item in enumerate(arcs) if solver.flow(j))
    if [i for i, _, _ in chosen] != indices:
        raise ValueError("matching does not assign each original LOAD exactly once")
    if max(Counter(tick for _, tick, _ in chosen).values()) > SLOT_LIMITS["load"]:
        raise ValueError("matching overfills a LOAD tick")
    early_count = sum(selected for _, _, selected in chosen)
    moved = sum(tick != ops[i].cycle and not selected for i, tick, selected in chosen)
    if (len(indices) - early_count) * normal_cost + moved != solver.optimal_cost():
        raise ValueError("matching cost does not reproduce early issue and movement counts")
    return {
        "site_count_with_early_window": sum(bool(dates) for dates in early.values()),
        "maximum_early_issues": early_count,
        "normal_windows_wider_than_original_tick": sum(len(dates) > 1 for dates in normal.values()),
        "fewest_normal_moves_at_maximum_early": moved,
        "early_choices": [[i, ops[i].cycle, tick] for i, tick, selected in chosen if selected],
        "matching_sha256": sha256(json.dumps(chosen, separators=(",", ":")).encode()).hexdigest(),
    }


def analyze(tape):
    horizon = len(tape)
    if horizon != 887:
        raise ValueError("expected the 887-bundle physical source")
    ops, definitions, readers, writes = word_versions(tape)
    facts = [memory_facts(tape, ops, definitions, readers, header) for header in (7, 8)]
    sites = set(facts[0][0]) & set(facts[1][0])
    traces = [read_footprints(tape, ops, header, fact[1]) for header, fact in zip((7, 8), facts, strict=True)]
    reads, store_ticks = zip(*traces, strict=True)
    normal = normal_windows(ops, horizon, reads, store_ticks)
    early = early_windows(sites, facts, ops, writes, store_ticks, horizon)
    frozen = {i: (ops[i].cycle,) for i in normal["raw_memory"]}
    source_usage = Counter(ops[i].cycle for i in frozen)
    individually_free = sum(
        any(source_usage[t] < SLOT_LIMITS["load"] for t in dates) for dates in early["frozen"].values()
    )
    modes = {"frozen": frozen, **normal}
    results = {name: match(ops, dates, early[name], horizon) for name, dates in modes.items()}
    return {
        "source_sha256": tape_key(tape),
        "horizon": horizon,
        "load_capacity": SLOT_LIMITS["load"],
        "loads": len(frozen),
        "sites_on_both_layouts": len(sites),
        "frozen_sites_with_an_individually_free_early_slot": individually_free,
        "scratch_scope": {
            "frozen": "other LOADs use their source dates; early options preserve frozen high and protected-memory windows",
            "raw_memory": "pin non-LOAD dates, retain LOAD-to-fixed scratch RAW plus source possible-alias STORE order",
            "scratch_order_memory": "as raw_memory with all LOAD-to-fixed source scratch reuse edges for normal options",
        },
        "limits": [
            "Drop all direct LOAD-to-LOAD scratch ordering constraints.",
            "Hold non-LOAD issues at source dates.",
            "Early alternatives use the original high version and preserve possible-alias STORE order for demanded words.",
            "Ignore staging scratch, mux dates and all new issues; matching optima are upper bounds under the stated contracts.",
        ],
        "matches": results,
    }


if __name__ == "__main__":
    tape = json.loads(gzip.decompress(SOURCE.read_bytes()))
    print(json.dumps(analyze(tape), indent=2, sort_keys=True))
