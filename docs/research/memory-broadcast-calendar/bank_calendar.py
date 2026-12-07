"""Strict fixed-calendar store plus VLOAD uniform materialization on two native tapes."""

from bisect import bisect_left, bisect_right
from collections import defaultdict
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
import gzip
import json

from problem import SLOT_LIMITS
from scripts.research.frame_provenance import N, Word, bundle_effect, commit, constant
from scripts.research.frozen_region import FrozenRegion
from verification.scratch_lane_demand import load_demand

SOURCES = {
    "887": "docs/research/interleaved-pooled-retiming/dual16-887.json.gz",
    "889": "docs/research/dual16-anchor-supply/pooled-889.json.gz",
}


def wire(tape):
    return json.dumps(tape, separators=(",", ":")).encode()


@dataclass
class Trace:
    addresses: list
    demanded: dict
    writes: dict
    restores: dict
    protected: int


def trace(tape, header, events=None):
    tree_end = header + 2047
    fields = [16, 2047, 256, 10, header, tree_end, tree_end + 256, tree_end + 512][:header]
    before = [constant(x) for x in fields] + [Word(origin=i) for i in range(header, tree_end + 512)]
    memory = before.copy()
    memory[tree_end : tree_end + 256] = [constant(0)] * 256
    scratch = [constant(0)] * N
    addresses = []
    demands, writes, restores = defaultdict(list), defaultdict(list), defaultdict(list)
    masks = load_demand(tape)
    events = events or {}
    for tick, bundle in enumerate(tape):
        available = defaultdict(set)
        for r, word in enumerate(scratch):
            c = word.const
            if c is not None and header <= c < tree_end:
                available[c - header].add(r)
        addresses.append(available)
        for kind, register, relative in events.get(tick, ()):
            assert scratch[register].const == header + relative, (header, tick, kind, register, relative)
        for slot in bundle.get("load", ()):
            code, dst, src, *offset = slot
            if code == "const":
                continue
            off = offset[0] if offset else 0
            mask = masks[tick, dst + off]
            bases = scratch[src + off].values
            assert bases is not None, (header, tick, slot)
            width = 8 if code == "vload" else 1
            for rel in {a + lane - header for a in bases for lane in range(width) if mask >> lane & 1}:
                demands[rel].append(tick)
        effect = bundle_effect(bundle, scratch, memory, tick=tick)
        for w in effect.stores:
            writes[w - header].append(tick)
        for w in effect.definite:
            restores[w - header].append(tick)
        commit(effect, scratch, memory)
    assert memory[:tree_end] == before[:tree_end], header
    return Trace(addresses, dict(demands), dict(writes), dict(restores), tree_end)


def legal_store(traces, relative, tick, reload):
    for t in traces:
        writes = t.writes.get(relative, ())
        nxt = bisect_left(writes, tick)
        if nxt < len(writes) and writes[nxt] < reload:
            return False
        restore = t.restores.get(relative, ())
        nxt = bisect_left(restore, reload)
        if nxt == len(restore):
            return False
        demands = t.demanded.get(relative, ())
        nxt = bisect_right(demands, tick)
        if nxt < len(demands) and demands[nxt] <= restore[bisect_left(restore, reload)]:
            return False
    return True


def matching(by_lane, free):
    """Maximum bipartite lane-to-store-slot matching; one address per selected edge."""
    jobs = {}

    def insert(lane, seen):
        for tick, reg in by_lane[lane]:
            for ordinal in range(free[tick]):
                seat = (tick, ordinal)
                if seat in seen:
                    continue
                seen.add(seat)
                prior = jobs.get(seat)
                if prior is None or insert(prior[0], seen):
                    jobs[seat] = (lane, reg)
                    return True
        return False

    for lane in sorted(range(len(by_lane)), key=lambda i: (len(by_lane[i]), i)):
        insert(lane, set())
    return tuple(sorted((lane, tick, reg) for (tick, _), (lane, reg) in jobs.items()))


def find(tape, traces, *, ignore_load=False):
    graph = FrozenRegion(tape, (), start=0, stop=len(tape))
    ptr = [
        {r: min(a[r] & b[r]) for r in a.keys() & b.keys() if a[r] & b[r]}
        for a, b in zip(*(tr.addresses for tr in traces), strict=True)
    ]
    restorable = set(traces[0].restores) & set(traces[1].restores)
    starts = {r for r in restorable if 0 <= r <= 2039 and all(r + i in restorable for i in range(8))}
    free = [SLOT_LIMITS["store"] - len(b.get("store", ())) for b in tape]
    sites = []
    for t, b in enumerate(tape):
        for index, op in enumerate(b.get("valu", ())):
            if op[0] != "vbroadcast":
                continue
            _, out, src = op
            ref = t, "valu", index
            source = graph.source(src, t)
            ready = 0 if source is None else source[0] + 1
            earliest_reader = min(
                (r[0] for w in range(out, out + 8) for r in graph.versions.get((w, ref), ())), default=len(tape)
            )
            # Delay the replacement only until the original destination's first
            # read or unrelated write. Same-cycle reads still see the old value.
            next_write = min(
                (r[0] for w in range(out, out + 8) for r in graph.writers[w] if r[0] > t), default=len(tape)
            )
            latest = min(earliest_reader, next_write) - 1
            earliest = max(
                ready,
                max((r[0] + 1 for w in range(out, out + 8) for r in graph.writers[w] if r[0] < t), default=0),
                max((r[0] for w in range(out, out + 8) for r in graph.readers[w] if r[0] <= t), default=0),
            )
            avail = sum(free[ready:t])
            reloads = 0
            banks_seen = set()
            maximum = 0
            available_without_frame = 0
            possible = []
            for reload in range(earliest, latest + 1):
                if not ignore_load and len(tape[reload].get("load", ())) >= SLOT_LIMITS["load"]:
                    continue
                reloads += 1
                banks_seen.update(starts & ptr[reload].keys())
                for base in sorted(starts & ptr[reload].keys()):
                    possible_by_lane, by_lane = [], []
                    for lane in range(8):
                        addr = base + lane
                        offered = [
                            (tick, ptr[tick][addr])
                            for tick in range(ready, min(reload, t + 1))
                            if free[tick] and addr in ptr[tick]
                        ]
                        possible_by_lane.append(offered)
                        by_lane.append(
                            [(tick, reg) for tick, reg in offered if legal_store(traces, addr, tick, reload)]
                        )
                    unguarded = len(matching(possible_by_lane, free))
                    available_without_frame = max(available_without_frame, unguarded)
                    jobs = matching(by_lane, free)
                    maximum = max(maximum, len(jobs))
                    if len(jobs) == 8:
                        possible.append((reload, base, ptr[reload][base], jobs))
            sites.append(
                dict(
                    ref=ref,
                    source=source,
                    ready=ready,
                    reader=earliest_reader,
                    latest=latest,
                    earliest=earliest,
                    free_before=avail,
                    reload_slots=reloads,
                    banks=len(banks_seen),
                    max_lanes_without_frame=available_without_frame,
                    max_lanes=maximum,
                    possible=possible,
                )
            )
    return sites
