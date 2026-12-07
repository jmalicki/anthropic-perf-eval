"""Measure legal issue dates in a frozen calendar and build a fully costed witness."""

from bisect import bisect_left, bisect_right
from collections import Counter
from copy import deepcopy
import gzip
from collections import defaultdict
from dataclasses import dataclass
import json
from pathlib import Path

from problem import SLOT_LIMITS
from scripts.research.scratch_order_cut import tape_key
from scripts.research.core_guided_retiming import ExtendedHeader, MemLayout, check_frame
import packed
from sites import memory_facts, word_versions
from source_frame import prove

HERE = Path(__file__).resolve().parent
SOURCE = HERE.parent / "interleaved-pooled-retiming" / "dual16-887.json.gz"


def lifetime_masks(ops, readers, ticks):
    # Read half-ticks precede writes, permitting legal same-bundle word reuse.
    masks = [0] * (2 * ticks + 1)
    for op in ops:
        for w in op.writes:
            start = 2 * op.cycle + 1
            use = readers.get((w, op.index), ())
            stop = 2 * ops[use[-1]].cycle if use else start
            for j in range(start, stop + 1):
                masks[j] |= 1 << w
    for (w, parent), use in readers.items():
        if parent == -1:
            for j in range(2 * ops[use[-1]].cycle + 1):
                masks[j] |= 1 << w
    return masks


def interval_after_def(word, parent, ops, writes, ticks):
    birth = ops[parent].cycle if parent >= 0 else -1
    idx = bisect_right(writes[word], birth)
    last = writes[word][idx] if idx < len(writes[word]) else ticks - 1
    return birth + 1, last


def assign_selects(site, early, ops, writes, readers, reads_by_tick, tape):
    load = ops[site.load]
    bit_lo, bit_hi = interval_after_def(site.bit, site.bit_def, ops, writes, len(tape))
    if site.bit in load.writes:
        return None
    dates = {}
    for lane in site.lanes:
        w = load.writes[lane]
        index = bisect_left(writes[w], load.cycle)
        prev = writes[w][index - 1] if index else -1
        prior = reads_by_tick.get((w, prev), ())
        lo = max(early + 1, bit_lo, prev + 1, prior[-1] if prior else 0)
        first = ops[readers[w, site.load][0]].cycle
        hi = min(bit_hi, first - 1)
        dates[lane] = [s for s in range(lo, hi + 1) if len(tape[s].get("flow", [])) < SLOT_LIMITS["flow"]]
    # On the common list of free FLOW dates, each lane has an interval.
    # Earliest deadline first gives a maximum matching.
    assigned = {}
    for lane in sorted(dates, key=lambda k: dates[k][-1] if dates[k] else -1):
        date = next((v for v in dates[lane] if v not in assigned), None)
        if date is not None:
            assigned[date] = lane
    return assigned


def movable_to(donor, dest, site, ops, writes, readers, accesses):
    e = donor.cycle
    reserved = set(ops[site.load].writes) | {site.bit, site.high}
    if reserved.intersection(donor.reads + donor.writes):
        return False
    for word in donor.reads:
        if bisect_left(writes[word], e) != bisect_left(writes[word], dest):
            return False
    for word in donor.writes:
        if bisect_right(writes[word], e) != bisect_right(writes[word], dest):
            return False
        users = readers.get((word, donor.index), ())
        if users and ops[users[0]].cycle <= dest:
            return False
    if donor.slot[0] != "const":
        for evidence in accesses:
            # Union of reads in the donor bundle safely includes this LOAD's footprint.
            words = evidence[e][0]
            if any(not words.isdisjoint(evidence[t][1]) for t in range(e, dest)):
                return False
    return True


@dataclass
class Move:
    cost: int
    load: int
    early: int
    temporary: int
    selects: dict
    extra: tuple
    donor: int | None
    insert_load: bool
    packed_mux: packed.PackedSelect | None = None


def calendar(tape):
    ops, defs, readers, writes = word_versions(tape)
    accesses = [[], []]
    facts = [memory_facts(tape, ops, defs, readers, h, events) for h, events in zip((7, 8), accesses, strict=True)]
    sites = set(facts[0][0]) & set(facts[1][0])
    masks = lifetime_masks(ops, readers, len(tape))
    by_tick = {
        (w, ops[parent].cycle if parent >= 0 else -1): [ops[i].cycle for i in ids]
        for (w, parent), ids in readers.items()
    }
    loads_at = defaultdict(list)
    for op in ops:
        if op.engine == "load":
            loads_at[op.cycle].append(op)
    counts = Counter()
    candidates = []
    for site in sorted(sites, key=lambda s: s.load):
        load = ops[site.load]
        tick = load.cycle
        high_lo, high_hi = interval_after_def(site.high, site.high_def, ops, writes, len(tape))
        bit_lo, bit_hi = interval_after_def(site.bit, site.bit_def, ops, writes, len(tape))
        lo = high_lo
        for domain, stores, _ in facts:
            words = {h + lane + delta for h in domain[site] for lane in site.lanes for delta in (0, site.stride)}
            for s in reversed(range(lo, tick)):
                if not words.isdisjoint(stores[s]):
                    lo = s + 1
                    break
        ds = range(lo, min(high_hi, bit_lo - 1, tick - 1) + 1)
        if not ds:
            continue
        counts["can_issue_before_predicate_available"] += 1
        free = [e for e in ds if len(tape[e].get("load", ())) < SLOT_LIMITS["load"]]
        counts["also_has_free_load_slot"] += bool(free)
        has_donor = False
        best = None
        best_scalar = None
        for e in ds:
            donor = (
                None
                if e in free
                else next((d for d in loads_at[e] if movable_to(d, tick, site, ops, writes, readers, accesses)), None)
            )
            has_donor |= donor is not None
            insert = e not in free and donor is None
            option = packed.price(site, e, donor, insert, tape, ops, readers, by_tick, writes, masks, bit_lo, bit_hi)
            if option is not None and (best is None or option[0] < best.cost):
                cost, details = option
                best = Move(
                    cost, site.load, e, details.temporary, {}, (), donor.index if donor else None, insert, details
                )
            mux = assign_selects(site, e, ops, writes, readers, by_tick, tape)
            if mux is None:
                continue
            extra = tuple(l for l in site.lanes if l not in mux.values())
            if extra and not bit_lo <= tick < bit_hi:
                continue
            end = max([2 * s for s in mux] + ([2 * tick + 1] if extra else []))
            reserved = set(load.writes) | {site.high, site.bit}
            if donor is not None:
                reserved.update(donor.reads + donor.writes)
            temp = packed.first_span(packed.occupied(masks, 2 * e if insert else 2 * e + 1, end, reserved))
            if temp is None:
                continue
            move = Move(
                len(extra) + int(insert),
                site.load,
                e,
                temp,
                mux,
                extra,
                donor.index if donor is not None else None,
                insert,
            )
            best_scalar = move.cost if best_scalar is None else min(move.cost, best_scalar)
            if best is None or move.cost < best.cost:
                best = move
        if best_scalar is not None:
            counts[f"scalar_mux_best_inserted_bundles_{best_scalar}"] += 1
        counts["also_has_direct_load_exchange"] += has_donor
        if best is not None:
            counts[f"best_inserted_bundles_{best.cost}"] += 1
            candidates.append(best)
    report = {
        "source_sha256": tape_key(tape),
        "input_bundles": len(tape),
        "sites": len(sites),
        "demanded_lanes": dict(Counter(str(s.lanes) for s in sites)),
        "exclusions_by_header": [f[2] for f in facts],
        "calendar": dict(counts),
    }
    if not candidates:
        return report, None
    move = min(candidates, key=lambda m: (m.cost, m.early - ops[m.load].cycle, m.load))
    idx, e, temp = move.load, move.early, move.temporary
    site = next(s for s in sites if s.load == idx)
    load = ops[idx]
    t = load.cycle
    out = deepcopy(tape)
    out[t]["load"].remove(load.slot)
    if not out[t]["load"]:
        del out[t]["load"]
    if move.donor is not None:
        donor = ops[move.donor]
        out[e]["load"].remove(donor.slot)
        out[t].setdefault("load", []).append(donor.slot)
    if move.packed_mux is not None:
        out = packed.materialize(out, site, ops, e, move.insert_load, move.packed_mux)
    else:
        early = ["vload", temp, site.high]

        def select(lane):
            return ["select", load.writes[lane], site.bit, temp + lane + site.stride, temp + lane]

        for s, lane in move.selects.items():
            out[s].setdefault("flow", []).append(select(lane))
        out[t + 1 : t + 1] = [{"flow": [select(l)]} for l in move.extra]
        if move.insert_load:
            out[e:e] = [{"load": [early]}]
        else:
            out[e].setdefault("load", []).append(early)
    assert len(out) == len(tape) + move.cost
    report["witness"] = {
        "source_load_tick": t,
        "early_load_source_tick": e,
        "predicate_write_source_tick": ops[site.bit_def].cycle,
        "lanes": site.lanes,
        "stride": site.stride,
        "temporary": temp,
        "additional_bundles": move.cost,
        "packed_select": move.packed_mux._asdict() if move.packed_mux else None,
        "delayed_load": ops[move.donor].slot if move.donor is not None else None,
        "selects_at_existing_dates": move.selects,
        "inserted_mux_lanes": move.extra,
        "tape_sha256": tape_key(out),
        "frames": [prove(out, h) for h in (7, 8)],
        "replays": [r for layout in (MemLayout(), ExtendedHeader()) for r in check_frame(out, layout, [123, 9241])],
    }
    return report, out


if __name__ == "__main__":
    source = json.loads(gzip.decompress(SOURCE.read_bytes()))
    report, result = calendar(source)
    print(json.dumps(report, indent=2, sort_keys=True))
