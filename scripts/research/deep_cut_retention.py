"""Price the all-six cut's original-word retention at its observed donor epochs."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import cache
from itertools import groupby
import gzip
import json
from pathlib import Path

from scripts.research.cut_frame_effects import scratch_effects, site_sets, validate_ownership, width_cover
from scripts.research.frame_provenance import entry_state, isa, span
from scripts.research.public_d5_d9_cone import PINS
from scripts.research.public_861_frame_effects import analyze, get_products
from scripts.research.two_region_dispatch import public_run, variants
from scripts.research.whole_tape_ownership import EXTERIOR, deep_entry, donor_demand, observe


@dataclass(frozen=True)
class Carrier:
    ready: int
    full_live_to: int
    selected_live_to: int
    scratch: int
    mask: int
    version: tuple
    raw_read: bool
    closed: bool

    def interval(self, first_restore, full):
        natural = self.full_live_to if full else self.selected_live_to
        return max(natural + 1, self.ready), max(first_restore, self.ready)


def intervals(rows, count):
    """Pre-bundle occupancy, inclusive of the last pre-commit read."""
    diff = [0] * (count + 2)
    for start, end in rows:
        if start <= end:
            diff[start] += 1
            diff[end + 1] -= 1
    current, out = 0, []
    for delta in diff[: count + 1]:
        current += delta
        out.append(current)
    return out


def identify(capture, selected, events, dirty):
    """Bind proved representations to signed issues, with exact scratch versions."""
    register = {j: (-1, j) for j in range(isa.SCRATCH_SIZE)}
    last = {}, {}
    origins = {}
    pointers = {}
    abstract_scratch, _ = entry_state()
    slots = defaultdict(list)
    for site, op in capture["slots"].items():
        slots[site[0]].append((site, op))

    @cache
    def closed(token):
        return token is None or (
            token[:3] in selected and all(closed(parent) for parent in capture["parents"].get(token, ()))
        )

    for tick, event in enumerate(events):
        pending = {}
        for site, op in slots[tick]:
            if site[1] == "load" and op[0] == "vload":
                pointers[site] = abstract_scratch[op[2]].const
            writes, reads = scratch_effects(site[1], op)
            for addr, width in reads:
                for p in range(addr, addr + width):
                    version = register[p]
                    last[0][version] = tick
                    if site in selected:
                        last[1][version] = tick
            for addr, width in writes:
                for lane in range(width):
                    p = addr + lane
                    version = (*site, lane)
                    pending[p] = version
                    tag = event.scratch_writes[p]
                    if site not in selected:
                        continue
                    load = capture["load_address"].get(version)
                    origin = tag.origin
                    if load is not None and load[0] < 7 and load[4] is None:
                        address = load[0]
                        if tag.const == capture["memory"][address]:
                            origin = address
                    if origin not in dirty:
                        continue
                    raw = load is not None and load[4] is None and load[0] == origin and tag.mask == 0
                    origins[version] = (origin, p, tag.mask, raw)
        register.update(pending)
        for address, value in event.scratch_writes.items():
            abstract_scratch[address] = value
    carriers = defaultdict(list)
    for version, (word, p, mask, raw) in origins.items():
        birth = version[0] + 1
        carriers[word].append(
            Carrier(
                birth,
                last[0].get(version, birth - 1),
                last[1].get(version, birth - 1),
                p,
                mask,
                version,
                raw,
                closed(version),
            )
        )
    base = tuple(intervals([(max(0, v[0] + 1), end) for v, end in life.items()], len(events)) for life in last)
    return carriers, base, last, pointers


def choose_intervals(carriers, releases, *, full, raw_only=False, closed_only=False):
    chosen, missing = {}, []
    for word, first in releases.items():
        options = [c for c in carriers[word] if (not raw_only or c.raw_read) and (not closed_only or c.closed)]
        if not options:
            missing.append(word)
            continue
        # All nonempty intervals end at release. A source produced at or after
        # release can be restored as soon as it is available.
        c = min(
            options,
            key=lambda c: (
                max(0, c.interval(first, full)[1] - c.interval(first, full)[0] + 1),
                not c.closed,
                c.mask != 0,
                c.version,
            ),
        )
        chosen[word] = (c, c.interval(first, full))
    return chosen, missing


def release_maps(capture, events, dirty, selected, deep, semantic):
    last_write = defaultdict(lambda: -1)
    physical_last = defaultdict(lambda: -1)
    semantic_last = defaultdict(lambda: -1)
    for token, (address, _, _) in capture["stores"].items():
        if token[:3] in deep and address in dirty:
            last_write[address] = max(last_write[address], token[0])
    for token, (address, *_) in capture["load_address"].items():
        if token[:3] in selected and address in dirty:
            physical_last[address] = max(physical_last[address], token[0])
            if token in semantic:
                semantic_last[address] = max(semantic_last[address], token[0])
    all_writes, all_reads = {}, {}
    for tick, e in enumerate(events):
        all_writes.update((a, tick) for a in e.stores & dirty)
        all_reads.update((a, tick) for a in e.reads & dirty)
    return {
        "selected_physical": {a: max(last_write[a] + 1, physical_last[a]) for a in dirty},
        "observed_demand": {a: max(last_write[a] + 1, semantic_last[a]) for a in dirty},
        "donor_envelope": {a: max(all_writes.get(a, -1) + 1, all_reads.get(a, -1)) for a in dirty},
        "restore_at_exit": dict.fromkeys(dirty, len(events)),
    }


def score(chosen, missing, base, capacity, n):
    live = intervals([row for _, row in chosen.values()], n)
    over = [max(0, extra + old - capacity) for old, extra in zip(base, live, strict=True)]
    peak = max(over)
    backup = max(live)
    return {
        "missing_sources": missing,
        "backup_peak": backup,
        "backup_peak_epoch": live.index(backup),
        "overflow_words": peak,
        "overflow_epoch": over.index(peak),
        "ideal_width8_load_bound": (peak + 7) // 8,
        "headroom_at_backup_peak": capacity - base[live.index(backup)],
        "natural_or_late": sum(start > end for _, (start, end) in chosen.values()),
        "retained_xor_versions": sum(c.mask != 0 for c, _ in chosen.values()),
    }


def physical_store_slots(capture, selected, full, count):
    uses = Counter(site[0] for site in capture["slots"] if site[1] == "store" and (full or site in selected))
    return [uses[t] for t in range(count)]


def raw_cohorts(capture, carriers, targets):
    """Same-issue width-eight raw carriers, including original padded lanes."""
    candidates = defaultdict(list)
    for word, options in carriers.items():
        for option in options:
            if option.raw_read and option.closed:
                site = option.version[:3]
                if capture["slots"][site][0] == "vload":
                    candidates[site].append((word, option))
    spans = {}
    for site, entries in candidates.items():
        addrs = [capture["load_address"][(*site, i)] for i in range(8)]
        if any(row[4] is not None for row in addrs):
            continue
        begin = addrs[0][0]
        if not all(row[0] == begin + i for i, row in enumerate(addrs)):
            continue
        spans[site] = begin
    available = set().union(*(span(begin) for begin in spans.values()))
    # Equal-width cover: the furthest right legal span covering the first
    # outstanding word dominates other spans at that word.
    todo = set(targets) & available
    chosen = []
    while todo:
        word = min(todo)
        site = max((s for s, b in spans.items() if word in span(b)), key=lambda s: (spans[s], s))
        chosen.append((site, spans[site]))
        todo -= span(spans[site])
    return {
        "available_words": len(available & targets),
        "missing": sorted(targets - available),
        "raw_cohort_stores_for_covered_words": len(chosen),
        "same_issue_carriers": len(spans),
    }


def raw_group_options(capture, carriers, groups, selected_last, pointers):
    """Find exact full-width original readers and retain their address versions."""
    by_site = defaultdict(dict)
    for word, choices in carriers.items():
        for c in choices:
            if c.raw_read and c.closed:
                by_site[c.version[:3]][word] = c
    groups = set(groups)
    result = defaultdict(list)
    for site, words in by_site.items():
        op = capture["slots"][site]
        if op[0] != "vload":
            continue
        addr, ptr, _, _, raw_memory, _ = capture["load_address"][(*site, 0)]
        if addr not in groups or not span(addr) <= words.keys() or raw_memory is not None or pointers.get(site) != addr:
            continue
        # All eight component results are proved exact origins. The loaded
        # addresses in this signed path follow the contiguous ISA footprint.
        lane_carriers = [words[w] for w in range(addr, addr + 8)]
        if not all(c.version[-1] == i for i, c in enumerate(lane_carriers)):
            continue
        pointer_ready = 0 if ptr is None else ptr[0] + 1
        pointer_release = site[0] + 1 if ptr is None else max(pointer_ready, selected_last.get(ptr, -1) + 1)
        result[addr].append((site, op[1], op[2], pointer_release, lane_carriers))
    return result


def cohort_restore(
    capture, selected, carriers, releases, base, selected_last, pointers, *, seconds=9, pointer_remats=0
):
    """Choose closed raw vectors and restore times, with one mixed prefix gather."""
    from ortools.sat.python import cp_model

    n = len(base) - 1
    protected = set(releases)
    starts = width_cover(protected)
    if set().union(*(span(a) for a in starts)) != protected:
        return {"status": "UNSUPPORTED", "reason": "not a disjoint exact eight-word cover"}
    direct = raw_group_options(capture, carriers, starts, selected_last, pointers)
    mixed = sorted(protected - set().union(*(span(a) for a in direct)))
    if not mixed or mixed != list(range(mixed[0], mixed[0] + 8)):
        return {"status": "UNSUPPORTED", "reason": "expected exactly one non-cohort window"}
    start = mixed[0]
    model = cp_model.CpModel()
    scratch = []
    slots = defaultdict(list)
    native = lambda eng: Counter(k for k, e, _ in selected if e == eng)
    records = {}
    times = {}
    remats = {}
    remat_ticks = {}
    for t, length, demand in compressed(base[:-1]):
        scratch.append((model.new_fixed_size_interval_var(t, length, f"background_{t}"), demand))
    for eng in ("store", "alu", "flow"):
        used = native(eng)
        for t, length, demand in compressed([used[k] for k in range(n)]):
            slots[eng].append((model.new_fixed_size_interval_var(t, length, f"existing_{eng}_{t}"), demand))

    def keep(interval_start, read, chosen, name):
        if interval_start >= n:
            return
        duration = model.new_int_var(0, n - interval_start, f"len_{name}")
        model.add_max_equality(duration, [0, read + 1 - interval_start])
        scratch.append(
            (model.new_optional_interval_var(interval_start, duration, interval_start + duration, chosen, name), 1)
        )

    scratch.append((model.new_fixed_size_interval_var(0, n, "zero_for_literal"), 1))
    for a in starts:
        first = max(releases[w] for w in span(a))
        if first >= n:
            return {"status": "INFEASIBLE", "reason": "store release after original calendar"}
        tick = model.new_int_var(first, n - 1, f"restore_{a}")
        times[a] = tick
        slots["store"].append((model.new_fixed_size_interval_var(tick, 1, f"store_{a}"), 1))
        if a in direct:
            opts = []
            rebuild = model.new_bool_var(f"rebuild_address_{a}")
            remats[a] = rebuild
            if not pointer_remats:
                model.add(rebuild == 0)
            else:
                at = model.new_int_var(0, n - 2, f"address_{a}")
                model.add(at < tick).only_enforce_if(rebuild)
                remat_ticks[a] = at
                slots["flow"].append(
                    (model.new_optional_fixed_size_interval_var(at, 1, rebuild, f"address_issue_{a}"), 1)
                )
                duration = model.new_int_var(1, n, f"address_lifetime_{a}")
                model.add(duration == tick - at).only_enforce_if(rebuild)
                scratch.append(
                    (model.new_optional_interval_var(at + 1, duration, tick + 1, rebuild, f"address_register_{a}"), 1)
                )
            for i, (site, data, ptr, ptr_start, values) in enumerate(direct[a]):
                on = model.new_bool_var(f"cohort_{a}_{i}")
                opts.append((on, site, data, ptr))
                model.add(tick >= site[0] + 1).only_enforce_if(on)
                for lane, c in enumerate(values):
                    first_word = c.interval(first, False)[0]
                    keep(first_word, tick, on, f"orig_{a}_{lane}_{i}")
                held = model.new_bool_var(f"kept_address_{a}_{i}")
                model.add(held <= on)
                model.add(held + rebuild <= 1)
                model.add(held >= on - rebuild)
                keep(ptr_start, tick, held, f"ptr_{a}_{i}")
            model.add_exactly_one([on for on, *_ in opts])
            records[a] = opts

    finish = times[start]
    gather = model.new_int_var(0, n - 2, "mixed_gather")
    model.add(gather < finish)
    # Charge eight scalar arithmetic slots in the same bundle. Its contiguous
    # output exists from the next bundle through the STORE's pre-state read.
    slots["alu"].append((model.new_fixed_size_interval_var(gather, 1, "gather_ops"), 8))
    mixed_len = model.new_int_var(1, n, "mixed_payload_life")
    model.add(mixed_len == finish - gather)
    scratch.append((model.new_interval_var(gather + 1, mixed_len, finish + 1, "mixed_payload"), 8))
    for word in mixed:
        picks = []
        best = -1
        for c in sorted(
            (x for x in carriers[word] if x.raw_read and x.closed),
            key=lambda x: (x.ready, -x.interval(0, False)[0], x.version),
        ):
            birth = c.interval(0, False)[0]
            if birth <= best:
                continue
            best = birth
            on = model.new_bool_var(f"mixed_word_{word}_{len(picks)}")
            model.add(gather >= c.ready).only_enforce_if(on)
            keep(birth, gather, on, f"mixed_saved_{word}_{len(picks)}")
            picks.append(on)
        model.add_exactly_one(picks)
    ptrtick = model.new_int_var(0, n - 2, "mixed_address")
    model.add(ptrtick < finish)
    slots["flow"].append((model.new_fixed_size_interval_var(ptrtick, 1, "mixed_literal"), 1))
    address_duration = model.new_int_var(1, n, "mixed_address_life")
    model.add(address_duration == finish - ptrtick)
    scratch.append((model.new_interval_var(ptrtick + 1, address_duration, finish + 1, "mixed_address_value"), 1))
    for eng, rows in slots.items():
        model.add_cumulative([q for q, _ in rows], [d for _, d in rows], isa.SLOT_LIMITS[eng])
    peak = model.new_int_var(0, isa.SCRATCH_SIZE, "combined_word_peak")
    model.add_cumulative([q for q, _ in scratch], [d for _, d in scratch], peak)
    model.add(sum(remats.values()) <= pointer_remats)
    model.minimize(2048 * sum(remats.values()) + peak)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_time_in_seconds = seconds
    state = solver.solve(model)
    out = {"status": solver.status_name(state), "pointer_remat_limit": pointer_remats}
    if state not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return out
    rematerialized = {a: solver.value(remat_ticks[a]) for a, lit in remats.items() if solver.value(lit)}
    out.update(
        word_peak=solver.value(peak),
        direct_vstores=len(records),
        mixed_gather=solver.value(gather),
        mixed_address=solver.value(ptrtick),
        rematerialized=rematerialized,
        add={"load": 0, "store": len(starts), "flow": 1 + len(rematerialized), "alu": 8},
        plan=[
            (addr, solver.value(times[addr]), next((site, ds, ptr) for lit, site, ds, ptr in opts if solver.value(lit)))
            for addr, opts in sorted(records.items())
        ],
    )
    out["plan"].append((start, solver.value(finish), "mixed"))
    return out


def compressed(values):
    """Nonzero constant intervals for machinery occupying a capacity."""
    offset = 0
    for demand, block in groupby(values):
        length = sum(1 for _ in block)
        if demand:
            yield offset, length, demand
        offset += length


def cp_restore(carriers, releases, base, store_slots, *, full, headers=(), scratch_size=1536, seconds=8):
    """Choose real paid carrier versions and restore epochs in a word-slot relaxation.

    VSTORE uses an eight-word address cover, but pressure is a count of
    individual scratch words. Packed payload construction, address issues,
    and actual placement of scratch addresses are separate obligations.
    """
    from ortools.sat.python import cp_model

    count = len(store_slots)
    stores = width_cover(releases)
    model = cp_model.CpModel()
    used = {}
    fallback = []
    active = []
    timings = []
    records = {}
    capacity = scratch_size
    for start, n, demand in compressed(base):
        active.append((model.new_fixed_size_interval_var(start, n, f"signed_scratch_{start}"), demand))
    for start, n, demand in compressed(store_slots):
        timings.append((model.new_fixed_size_interval_var(start, n, f"signed_store_{start}"), demand))
    for start in stores:
        covered = sorted(span(start) & releases.keys())
        ready = max(releases[w] for w in covered)
        if ready >= count:
            return {"status": "INFEASIBLE", "why": "store release after final permitted epoch"}
        tick = model.new_int_var(ready, count - 1, f"restore_{start}")
        used[start] = tick
        timings.append((model.new_fixed_size_interval_var(tick, 1, f"write_{start}"), 1))
        for word in covered:
            if word in headers:
                continue
            nondominated = []
            best = -1
            eligible = [c for c in carriers[word] if c.closed and c.ready < count]
            for c in sorted(eligible, key=lambda c: (c.ready, -c.interval(ready, full)[0], c.mask != 0, c.version)):
                birth = c.interval(ready, full)[0]
                if birth > best:
                    nondominated.append((c, birth))
                    best = birth
            choices = []
            for i, (c, birth) in enumerate(nondominated):
                pick = model.new_bool_var(f"word_{word}_{i}")
                model.add(tick >= c.ready).only_enforce_if(pick)
                if birth < count:
                    duration = model.new_int_var(0, count - birth, f"duration_{word}_{i}")
                    model.add_max_equality(duration, [0, tick + 1 - birth])
                    # A variable duration ends when the VSTORE has sampled the restored word.
                    effect = model.new_optional_interval_var(
                        birth, duration, birth + duration, pick, f"retained_{word}_{i}"
                    )
                    active.append((effect, 1))
                choices.append((pick, c))
            # Ideal memory offload/rematerialization can remove the whole
            # interval. Count it at eight independent words per extra LOAD.
            outside = model.new_bool_var(f"offload_{word}")
            fallback.append(outside)
            model.add_exactly_one([outside, *[p for p, _ in choices]])
            records[word] = (start, outside, choices)
    model.add_cumulative([interval for interval, _ in timings], [demand for _, demand in timings], 2)
    model.add_cumulative([interval for interval, _ in active], [demand for _, demand in active], capacity)
    missing = model.new_int_var(0, len(fallback), "external_words")
    model.add(missing == sum(fallback))
    model.minimize(missing)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_time_in_seconds = seconds
    status = solver.solve(model)
    name = solver.status_name(status)
    result = {"status": name, "store_issues": len(stores)}
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return result
    assumed = solver.value(missing)
    external = [word for word, (_, out, _) in records.items() if solver.value(out)]
    assert len(external) == assumed
    selected = {}
    for word, (start, out, options) in records.items():
        if solver.value(out):
            continue
        (c,) = (c for choice, c in options if solver.value(choice))
        selected[word] = (c, c.interval(solver.value(used[start]), full))
    peak = score(selected, external, base, capacity, count - 1)
    assert peak["overflow_words"] == 0
    result.update(
        peak,
        external_words=assumed,
        ideal_load_cost=(assumed + 7) // 8,
        lower_bound_external_words=max(0, int(solver.best_objective_bound)),
        restore_ticks=[min(solver.value(t) for t in used.values()), max(solver.value(t) for t in used.values())],
        raw_paid_taps=sum(c.raw_read for c, _ in selected.values()),
        word_receipt=[(w, c.version, c.scratch, c.mask, s, e) for w, (c, (s, e)) in sorted(selected.items())],
        stores=[(start, solver.value(t)) for start, t in sorted(used.items())],
    )
    return result


def inspect(code, events, receipt, seed, exact, extra_reads, frame=None):
    ledger = observe(code, 861, seed)
    capture = ledger.capture
    marginal, deep = site_sets(receipt, seed, set(EXTERIOR))
    selected = marginal | deep
    ownership = {}
    public_run(code, seed, exact, extra_reads, ownership=ownership)
    if ownership["deep"] != deep:
        raise ValueError("ownership deep digest does not match")
    semantic, _ = donor_demand(ledger, set(EXTERIOR), deep_entry(ledger, deep))
    demanded = ownership["deep_nodes"] | ownership["late_nodes"] | semantic
    full_dirty = {a for token, (a, _, _) in capture["stores"].items() if token[:3] in deep and a < capture["memory"][5]}
    dirty = full_dirty - set(range(capture["memory"][4]))
    if frame is not None and full_dirty != set(frame["cases"][str(seed)]["paid_deep"]["addresses"]):
        raise ValueError("deep destination receipt disagrees with signed sites")
    carriers, base, last, pointers = identify(capture, selected, events, full_dirty)
    releases = release_maps(capture, events, dirty, selected, deep, demanded)
    header = full_dirty - dirty
    header_ends = release_maps(capture, events, header, selected, deep, demanded)
    out = {
        "raw_cohorts": raw_cohorts(capture, carriers, dirty),
        "dirty": len(full_dirty),
        "known_header": len(full_dirty - dirty),
        "raw_roots": sum(any(c.raw_read for c in carriers[w]) for w in dirty),
        "closed_raw_roots": sum(any(c.raw_read and c.closed for c in carriers[w]) for w in dirty),
        "closed_any_carriers": sum(any(c.closed for c in carriers[w]) for w in dirty),
        "models": {},
    }
    for name, ends in releases.items():
        for full in (True, False):
            headroom = base[not full]
            for raw in (True, False):
                choices, missing = choose_intervals(carriers, ends, full=full, raw_only=raw, closed_only=True)
                key = f"{name}/{'all_donor_scratch' if full else 'selected_scratch'}/{'raw_tap' if raw else 'paid_carrier'}"
                row = score(choices, missing, headroom, isa.SCRATCH_SIZE, len(events))
                occupancy = intervals([bounds for _, bounds in choices.values()], len(events))
                row["uniform_extra_scratch_headroom"] = min(
                    isa.SCRATCH_SIZE - a - b for a, b in zip(headroom, occupancy, strict=True)
                )
                best24 = score(
                    {w: v for w, v in choices.items() if not 14 <= w < 38},
                    missing,
                    headroom,
                    isa.SCRATCH_SIZE,
                    len(events),
                )
                row["ideal_load_bound_granting_known_24_for_free"] = best24["ideal_width8_load_bound"]
                out["models"][key] = row
    return out, (capture, selected, dirty, carriers, base, releases, header_ends, last, pointers)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("public", type=Path)
    parser.add_argument("ownership", type=Path)
    parser.add_argument("--seed", type=int, action="append")
    parser.add_argument("--frame-receipt", type=Path)
    parser.add_argument("--cp", action="store_true")
    parser.add_argument("--cohorts", action="store_true")
    parser.add_argument("--pointer-remats", type=int, default=16)
    parser.add_argument(
        "--release", choices=("selected_physical", "observed_demand", "donor_envelope"), default="selected_physical"
    )
    parser.add_argument("--full", action="store_true", help="retain all public donor scratch in the CP control")
    args = parser.parse_args()
    code, layers = get_products(args.public)
    with gzip.open(args.ownership, "rt") as handle:
        receipt = json.load(handle)
    validate_ownership(receipt, PINS[861])
    frame = json.loads(args.frame_receipt.read_bytes()) if args.frame_receipt else None
    if frame is not None and (
        frame["public_sha256"] != receipt["public_sha256"] or set(frame["sections"]) != set(EXTERIOR)
    ):
        raise ValueError("expected the all-six frame receipt for the certified donor")
    events, _, _ = analyze(code, layers)
    exact = variants(code)
    reads = {
        pc: {addr + lane for regs in slots.values() for addr in regs for lane in range(8)}
        for pc, slots in exact.items()
    }
    result = {}
    for seed in args.seed or receipt["seeds"]:
        result[seed], detail = inspect(code, events, receipt, seed, exact, reads, frame=frame)
        if args.cp or args.cohorts:
            capture, selected, _, carriers, base, releases, head, last, pointers = detail
            ends = releases[args.release] | head[args.release]
            slots = physical_store_slots(capture, selected, args.full, len(events))
            if args.cp:
                result[seed]["cp_projection"] = cp_restore(
                    carriers, ends, base[not args.full][:-1], slots, full=args.full, headers=head[args.release]
                )
            if args.cohorts:
                result[seed]["cohort_projection"] = cohort_restore(
                    capture, selected, carriers, ends, base[1], last[1], pointers, pointer_remats=args.pointer_remats
                )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
