"""Recover expiring copies from proven donor scratch and memory lifetimes."""

from __future__ import annotations

import argparse
from collections import defaultdict
import json
from pathlib import Path

from scripts.research.frame_provenance import (
    HEADER,
    INDEX_START,
    N,
    RAM_END,
    TREE_START,
    V,
    VALUES_START,
    Word,
    constant,
    evaluate,
    read_tape,
    runs,
    span,
    summarize,
)
from scripts.research.frame_restore import (
    Job,
    Scratch,
    add,
    calendar,
    footprint,
    issued,
    isa,
    replay,
    verify,
)


def latest(choices):
    return min(choices, key=lambda choice: (-choice[2], choice[0], choice[1]))


def select_sources(tape, events, dirty, source_m):
    first_slot = next(i for i, b in enumerate(tape) if len(b.get("load", ())) < 2)
    missing = dirty - span(0, TREE_START) - source_m.keys()
    mem = [constant(x) for x in HEADER] + [Word(origin=i) for i in range(TREE_START, RAM_END)]
    deadlines = {}
    for event in events[:first_slot]:
        for p, value in event.memory_writes.items():
            mem[p] = value
    for pc, event in enumerate(events[first_slot:], first_slot):
        for p in event.stores:
            deadlines.setdefault(p, pc)
    temporary = defaultdict(list)
    for p, value in enumerate(mem):
        if value.origin in missing:
            temporary[value.origin].append((p, value.mask, deadlines.get(p, len(tape))))
    # Prefer a late-clobbered source for each expiring original.
    selected_temp = {origin: latest(candidates) for origin, candidates in temporary.items()}
    # Cover all surviving originals using as few aligned windows as this greedy choice can find.
    cover = defaultdict(set)
    for origin, sources in source_m.items():
        for p, mask in sources:
            cover[p // V * V].add(origin)
    selected_final = {}
    while len(selected_final) < len(source_m):
        p = min(cover, key=lambda addr: (-len(cover[addr] - selected_final.keys()), addr))
        for origin in sorted(cover.pop(p) - selected_final.keys()):
            addr, mask = min((addr, mask) for addr, mask in source_m[origin] if addr // V * V == p)
            selected_final[origin] = (addr, mask, None)
    return first_slot, selected_temp, selected_final, missing - selected_temp.keys()


def make_prefix(low, high, tail, zero, scalar_mask, vector_mask, headers, shift):
    """Construct two strided address banks from lane offsets and ABI bases."""
    prefix = [{} for _ in range(6)]
    for v in (8, 16):
        add(prefix[0], "load", "const", low[v], v)
    add(prefix[0], "flow", "add_imm", low[24], zero, 24)
    for v, left, right in ((32, 16, 16), (40, 16, 24), (48, 24, 24)):
        add(prefix[1], "alu", "+", low[v], low[left], low[right])
    add(prefix[1], "flow", "add_imm", low[56], zero, 56)
    for v in (64, 128):
        add(prefix[1], "load", "const", low[v], v)
        add(prefix[2], "valu", "vbroadcast", shift[v], low[v])
    for v in (256, 512):
        add(prefix[2], "load", "const", low[v], v)
        add(prefix[3], "valu", "vbroadcast", shift[v], low[v])
    add(prefix[2], "flow", "add_imm", headers[VALUES_START], zero, VALUES_START)
    add(prefix[3], "valu", "vbroadcast", shift[VALUES_START], headers[VALUES_START])
    for v in (64, 128):
        add(prefix[3], "valu", "+", low[v], low[0], shift[v])
    add(prefix[3], "flow", "add_imm", tail[1], zero, tail[0])
    add(prefix[3], "load", "const", scalar_mask, shift["mask"])
    for v, previous in ((192, 128), (256, 0), (512, 0)):
        add(prefix[4], "valu", "+", low[v], low[previous], shift[v - previous])
    for delta in (0, 64, 128):
        add(prefix[4], "valu", "+", high[VALUES_START + delta], low[delta], shift[VALUES_START])
    for v, previous in ((320, 256), (384, 256), (448, 192)):
        add(prefix[5], "valu", "+", low[v], low[previous], shift[v - previous])
    add(prefix[5], "valu", "+", high[VALUES_START + 192], low[192], shift[VALUES_START])
    add(prefix[5], "valu", "vbroadcast", vector_mask, scalar_mask)
    reserved = {16, 256, VALUES_START}
    blanks = [
        (k, e)
        for k in range(len(prefix))
        for e in ("load", "flow")
        for _ in range(isa.SLOT_LIMITS[e] - len(prefix[k].get(e, ())))
    ]
    for value, (k, e) in zip(sorted(headers.keys() - reserved), blanks):
        if e == "load":
            add(prefix[k], e, "const", headers[value], value)
        else:
            add(prefix[k], e, "add_imm", headers[value], zero, value)
    return prefix


def cache_scratch(tape, events, need, limit, scratch_pool, zero):
    scratch = [constant(0)] * N
    picked = {}
    for pc, bundle in enumerate(tape[:limit]):
        free = [(e, isa.SLOT_LIMITS[e] - len(bundle.get(e, ()))) for e in ("alu", "flow")]
        for eng, count in free:
            for _ in range(count):
                spot = next(
                    ((p, v) for p, v in enumerate(scratch) if v.origin in need and v.origin not in picked), None
                )
                if spot is None:
                    continue
                src, v = spot
                dst = scratch_pool.take()
                slot = ("+", dst, src, zero) if eng == "alu" else ("add_imm", dst, src, 0)
                picked[v.origin] = (dst, v.mask, Job(eng, slot, pc, deadline=pc))
        if need <= picked.keys():
            break
        for p, v in events[pc].scratch_writes.items():
            scratch[p] = v
    assert set(picked) == need, (need, picked)
    return picked


def plan(tape, events, last, dirty, source_m, num_vector, scalar_groups):
    r, w, live = calendar(tape)
    never = set(range(N)) - set.union(*r, *w)
    start, temp, survivors, needs_scratch = select_sources(tape, events, dirty, source_m)
    keep = Scratch(never)
    zero = keep.take()
    low_words = (max(dirty) // (V * V) + 1) * V
    low_base = keep.take(low_words)
    low = {a * V: low_base + a for a in range(low_words)}
    value_base = keep.take(HEADER[2] // V)
    high = {VALUES_START + a * V: value_base + a for a in range(HEADER[2] // V)}
    tail = max(dirty) + 1 - V
    tail_ptr = keep.take()
    (mask,) = {m for _, m, _ in [*temp.values(), *survivors.values()] if m}
    scalar_mask, vector_mask = keep.take(), keep.take(V)
    zero_vector = keep.take(V)
    headers = {v: (low[v] if v in low else keep.take()) for v in HEADER}
    # These literal construction temporaries die before the donor starts.
    entry = Scratch(set(range(N)) - never - live[0])
    shift = {delta: entry.take(V) for delta in (64, 128, 256, 512, VALUES_START)}
    shift["mask"] = mask
    prefix = make_prefix(low, high, (tail, tail_ptr), zero, scalar_mask, vector_mask, headers, shift)
    captured = cache_scratch(tape, events, needs_scratch, start, keep, zero)
    jobs = [read for _, _, read in captured.values()]
    aligned = low | high
    windows = defaultdict(list)
    for origin, (addr, key, tick) in (temp | survivors).items():
        base = addr // V * V if addr < VALUES_START else VALUES_START + (addr - VALUES_START) // V * V
        windows[base].append((origin, addr, key, tick))
    # Reserve full intervals for words that coexist until restoration.
    stable = set(range(N)) - set.union(live[start], *w[start:])
    usable = set(range(N)) - (never - keep.words)
    fast = Scratch(stable & usable)
    slow = Scratch(usable - stable)
    chosen = dict(captured)
    selected_loads = []
    for base, items in sorted(
        windows.items(), key=lambda entry: min((x[3] for x in entry[1] if x[3] is not None), default=len(tape) + 1)
    ):
        due = min((deadline for _, _, _, deadline in items if deadline is not None), default=None)
        if due is not None:
            release = start
        else:
            release = 1 + max((i for i, x in enumerate(events) if x.stores & span(base)), default=-1)
        try:
            dst = fast.take(V)
        except ValueError:
            assert due is None
            dst, release = slow.take(V), len(tape)
        read = Job("load", ("vload", dst, aligned[base]), release, memory=base, deadline=due)
        jobs.append(read)
        selected_loads.append(read)
        for origin, addr, key, _ in items:
            chosen[origin] = (dst + addr - base, key, read)

    groups = list(range(0, tail + 1, V))
    if groups[-1] != tail:
        groups.append(tail)
    pointers = low | {tail: tail_ptr}
    buffers = Scratch(fast.words | slow.words)
    safe_from = [0] * N
    for i, (reads, writes) in enumerate(zip(r, w, strict=True)):
        for word in reads | writes:
            safe_from[word] = i + 1
    for group, base in enumerate(groups):
        lanes = 0 if group < scalar_groups else num_vector
        width = V + max(0, lanes - 1)
        sites = [
            a
            for a in sorted(buffers.words)
            if span(a, width) <= buffers.words and (a - 1 not in buffers.words or a + width not in buffers.words)
        ]
        dst = min(sites, key=lambda a: (max(safe_from[a : a + width]), -(a + width not in buffers.words), a))
        buffers.words -= span(dst, width)
        release = max(safe_from[dst : dst + width])
        work = []
        last_vector = None
        for lane in range(V):
            a = base + lane
            if a < TREE_START:
                src, key, read = headers[HEADER[a]], 0, None
            else:
                src, key, read = chosen[a]
            deps = {read} if read else set()
            if last_vector:
                deps.add(last_vector)
            if lane < lanes and src + V <= N:
                op = Job("valu", ("^", dst + lane, src, vector_mask if key else zero_vector), release, deps)
                last_vector = op
            else:
                op = Job("alu", ("^", dst + lane, src, scalar_mask if key else zero), release, deps)
            work.append(op)
        jobs.extend(work)
        anti = {chosen[o][2] for o, (src, _, _) in (temp | survivors).items() if src in span(base)}
        jobs.append(
            Job(
                "store",
                ("vstore", pointers[base], dst),
                1 + max(last[i] for i in span(base)),
                set(work),
                anti,
                -base,
                memory=base,
            )
        )
    print(
        "temporal recovery",
        json.dumps(
            {
                "scratch_taps": len(captured),
                "expiring_memory": len(temp),
                "tail_words": len(survivors),
                "expiring_windows": sum(x.deadline is not None for x in selected_loads),
                "tail_windows": sum(x.deadline is None for x in selected_loads),
            },
            sort_keys=True,
        ),
    )
    return prefix, jobs, (r, w, live)


def schedule(tape, jobs, load_policy="deadline"):
    additions = []
    pending = list(jobs)
    parent = {op: store for store in jobs if store.engine == "store" for op in store.dependencies}
    group_loads = {
        store: store.before_store
        | {child for op in store.dependencies for child in op.dependencies if child.engine == "load"}
        for store in parent.values()
    }
    load_groups = defaultdict(list)
    for store, prereqs in group_loads.items():
        for job in prereqs:
            load_groups[job].append(store)
    reserved = {}
    if load_policy.startswith("late"):
        ticks = [pc for pc, b in enumerate(tape) for _ in range(isa.SLOT_LIMITS["load"] - len(b.get("load", ())))]
        for job in sorted(
            (j for j in pending if j.engine == "load" and j.deadline is not None),
            key=lambda j: (j.deadline, j.memory),
            reverse=True,
        ):
            tick = max(t for t in ticks if job.release <= t <= job.deadline)
            ticks.remove(tick)
            reserved[job] = tick
    for tick in range(len(tape) + len(jobs)):
        if not pending:
            break
        expired = [job for job in pending if job.deadline is not None and job.deadline < tick]
        if expired:
            raise ValueError(("missed deadline", tick, expired[0].memory, expired[0].slot))
        occupied = tape[tick] if tick < len(tape) else {}
        b, stored = {}, set()
        for engine in ("load", "flow", "valu", "alu", "store"):
            ready = [
                job
                for job in pending
                if job.engine == engine
                and job.release <= tick
                and all(d.scheduled is not None and d.scheduled < tick for d in job.dependencies)
                and all(d.scheduled is not None for d in job.before_store)
            ]
            if engine == "load":
                ready = [j for j in ready if j not in reserved or reserved[j] == tick]

                def load_rank(j):
                    deadline = j.deadline if j.deadline is not None else len(tape) + 1
                    if load_policy in ("deadline", "late"):
                        return deadline, j.memory
                    if load_policy == "reverse":
                        return deadline, -j.memory
                    groups = load_groups[j]
                    outstanding = [sum(dep.scheduled is None for dep in group_loads[g]) for g in groups]
                    return deadline, min(outstanding, default=99), -len(groups), j.memory

                ready.sort(key=load_rank)
            elif engine in ("alu", "valu"):
                ready.sort(
                    key=lambda j: (
                        j.deadline if j.deadline is not None else len(tape) + 1,
                        sum(d.scheduled is None for d in parent[j].dependencies) if j in parent else 0,
                    )
                )
            else:
                ready.sort(key=lambda j: j.priority)
            slots = isa.SLOT_LIMITS[engine] - len(occupied.get(engine, ()))
            for job in ready:
                if not slots:
                    break
                if engine == "store":
                    bounds = span(job.memory)
                    if stored & bounds:
                        continue
                    stored |= bounds
                add(b, engine, *job.slot)
                job.scheduled = tick
                pending.remove(job)
                slots -= 1
        additions.append(b)
    assert not pending
    while len(additions) < len(tape):
        additions.append({})
    wrapped = [{e: list(ops) for e, ops in b.items()} for b in tape]
    wrapped.extend({} for _ in range(len(additions) - len(tape)))
    for b, a in zip(wrapped, additions, strict=True):
        for e, ops in a.items():
            for s in ops:
                add(b, e, *s)
    return additions, wrapped


def solve(tape, jobs, horizon, seconds):
    """Optimize only repair issues while the donor calendar stays fixed."""
    from scripts.research.frame_placement import Edge, Encoding, FrameCalendar, place

    names = {job: f"repair_{i}" for i, job in enumerate(jobs)}
    edges, encodings = [], {}
    for job, name in names.items():
        rd, wd = footprint(job.engine, job.slot)
        encodings[name] = [
            Encoding(
                job.engine,
                job.slot,
                job.release,
                job.deadline if job.deadline is not None else horizon - 1,
                frozenset(wd),
                frozenset(span(job.memory) if job.engine == "store" else ()),
                scratch_reads=frozenset(rd),
            )
        ]
        edges.extend(Edge(names[prior], name) for prior in job.dependencies)
        edges.extend(Edge(names[prior], name, 0) for prior in job.before_store)
    occupied = [{e: len(slots) for e, slots in b.items()} for b in tape]
    status, placement = place(
        FrameCalendar(isa.SLOT_LIMITS, occupied),
        encodings,
        edges,
        0,
        horizon - 1,
        seconds=seconds,
        hints={name: job.scheduled for job, name in names.items()},
    )
    print("solver", status, "horizon", horizon)
    if not placement:
        return None
    # Compact idle suffix ticks. The frozen simulator counts issued bundles.
    suffix_ticks = sorted({t for t, _ in placement.values() if t >= len(tape)})
    packed = {tick: len(tape) + i for i, tick in enumerate(suffix_ticks)}
    end = len(tape) + len(suffix_ticks)
    additions = [{} for _ in range(end)]
    wrapped = [{e: list(slots) for e, slots in b.items()} for b in tape] + [{} for _ in range(end - len(tape))]
    for job, name in names.items():
        tick, op = placement[name]
        job.scheduled = packed.get(tick, tick)
        add(additions[job.scheduled], op.engine, *op.slot)
        add(wrapped[job.scheduled], op.engine, *op.slot)
    return additions, wrapped


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture", type=Path)
    parser.add_argument("--vector-lanes", type=int, default=3, choices=range(4))
    parser.add_argument("--emit", type=Path)
    parser.add_argument("--seeds", type=int, default=64)
    parser.add_argument("--target-suffix", type=int)
    parser.add_argument("--solve-seconds", type=float, default=20)
    parser.add_argument("--scalar-groups", type=int, default=10)
    parser.add_argument(
        "--load-policy", choices=("deadline", "reverse", "focus", "late", "late-focus"), default="focus"
    )
    args = parser.parse_args()
    tape = read_tape(args.capture, "864")
    events, scratch, memory = evaluate(tape)
    _, last, dirty, _, sources, idx = summarize(events, scratch, memory)
    assert not idx
    prefix, jobs, c = plan(tape, events, last, dirty, sources, args.vector_lanes, args.scalar_groups)
    additions, wrapped = schedule(tape, jobs, args.load_policy)
    if args.target_suffix is not None:
        found = solve(tape, jobs, len(tape) + args.target_suffix, args.solve_seconds)
        if found:
            additions, wrapped = found
    verify(tape, prefix, additions, wrapped, jobs, c, events, dirty)
    patched = prefix + wrapped
    cases = replay(patched, dirty, [123, 9241, *range(args.seeds)])
    if args.emit:
        args.emit.parent.mkdir(parents=True, exist_ok=True)
        args.emit.write_text(
            json.dumps(
                {
                    "forest_height": HEADER[3],
                    "batch_size": HEADER[2],
                    "rounds": HEADER[0],
                    "values_only": True,
                    "instrs": patched,
                },
                separators=(",", ":"),
            )
        )
    print(
        json.dumps(
            {
                "cycles": len(patched),
                "prefix": len(prefix),
                "suffix": len(wrapped) - len(tape),
                "cases": cases,
                "prefix_issued": issued(prefix),
                "coissued": issued(additions[: len(tape)]),
                "suffix_issued": issued(additions[len(tape) :]),
                "scratch_tap_pcs": sorted(j.scheduled for j in jobs if j.deadline is not None and j.engine != "load"),
                "first_expiring_load_pc": min(
                    j.scheduled for j in jobs if j.engine == "load" and j.deadline is not None
                ),
                "last_expiring_load_pc": max(
                    j.scheduled for j in jobs if j.engine == "load" and j.deadline is not None
                ),
                "first_restore_pc": min(j.scheduled for j in jobs if j.engine == "store"),
                "maximum_added_scratch_address": max(
                    max(reads | writes)
                    for b in prefix + additions
                    for e, slots in b.items()
                    for s in slots
                    for reads, writes in [footprint(e, s)]
                    if reads or writes
                ),
            },
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
