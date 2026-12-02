"""Frame an 861 common calendar using certified two-bundle case joins."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path

from scripts.research.frame_placement import Capture, Edge, Encoding, FrameCalendar, cover, place
from scripts.research.public_861_endpoint_bound import scratch_access
from scripts.research.frame_provenance import (
    HEADER,
    INDEX_START,
    N,
    RAM_END,
    TREE_START,
    VALUES_START,
    V,
    Word,
    commit,
    constant,
    entry_state,
    isa,
    runs,
    span,
    summarize,
)
from scripts.research.frame_restore import Job, Scratch, add, footprint, issued, replay
from scripts.research.public_861_frame_effects import analyze, calendar, get_products


def variant(engine, slot, early, late, memwrite=(), memread=()):
    sr, sw = footprint(engine, slot)
    return Encoding(
        engine,
        tuple(slot),
        early,
        late,
        frozenset(sw),
        frozenset(memwrite),
        scratch_reads=frozenset(sr),
        memory_reads=frozenset(memread),
    )


def prefix_plan(code, missing, untouched, scratch_live):
    """Pack a minimal-width prefix cover into a disjoint disposable interval."""
    spill = next((a for a, b in runs(untouched) if b - a >= ((len(missing) + V - 1) // V) * V), None)
    if spill is None:
        raise ValueError("no contiguous spill interval")
    (glue,) = code[0]["flow"]
    assert glue[0] == "add_imm" and not code[0].get("store")
    taken = set.union(
        *(set(scratch_access(e, tuple(s))[1]) for e, slots in code[0].items() if e != "flow" for s in slots)
    )
    assert glue[2] not in taken
    pool = Scratch(set(range(N)) - scratch_live - {glue[1], glue[2]})
    zero = glue[2]
    inputs, remaining = [], set(missing)
    while remaining:
        base = min(remaining)
        cells = sorted(remaining & span(base))
        inputs.append((base, cells))
        remaining.difference_update(cells)
    chunks = (len(missing) + V - 1) // V
    bank = pool.take(V * chunks)
    pointer, work, edges = {}, {}, []
    bounds = (-16, -1)

    def literal(val):
        if val in pointer:
            return pointer[val]
        reg, name = pool.take(), f"literal_{val}"
        pointer[val] = (reg, name)
        work[name] = [
            variant("load", ("const", reg, val), *bounds),
            variant("flow", ("add_imm", reg, zero, val), *bounds),
        ]
        return reg, name

    def dep(a, b, lag=1):
        edges.append(Edge(a, b, lag))

    backup = {word: spill + i for i, word in enumerate(sorted(missing))}
    moves = defaultdict(list)
    for base, cells in inputs:
        width = 1 if len(cells) == 1 else V
        source = pool.take(width)
        ptr, pjob = literal(base)
        name = f"take_{base}"
        work[name] = [
            variant("load", ("load" if width == 1 else "vload", source, ptr), *bounds, memread=span(base, width))
        ]
        dep(pjob, name)
        for word in cells:
            lane = backup[word] - spill
            scatter = f"pack_{word}"
            work[scatter] = [variant("alu", ("+", bank + lane, source + word - base, zero), *bounds)]
            dep(name, scatter)
            moves[lane // V].append(scatter)
    stores = []
    for i in range(chunks):
        dstaddr = spill + i * V
        ptr, pjob = literal(dstaddr)
        st = f"spill_{i}"
        work[st] = [variant("store", ("vstore", ptr, bank + i * V), *bounds, memwrite=span(dstaddr))]
        stores.append(st)
        dep(pjob, st)
        for scatter in moves[i]:
            dep(scatter, st)
    work["entry_flow"] = [variant("flow", glue, *bounds)]
    work["return"] = [Encoding("flow", ("jump", 1), -1, -1)]
    for name in (*stores, "entry_flow"):
        dep(name, "return", 0)

    attempts = {}
    for n in range(4, 17):
        status, layout = place(FrameCalendar(isa.SLOT_LIMITS, []), work, edges, -n, -1, seconds=2)
        attempts[n] = status
        if layout:
            print("prefix horizons", attempts, flush=True)
            prefix = [{} for _ in range(n)]
            for _, (k, op) in layout.items():
                add(prefix[k + n], op.engine, *op.slot)
            return prefix, backup, status, len(inputs)
    raise ValueError("prefix placement failed")


def source_plan(code, layers, events, scratch, memory, dirty, occupied):
    need = dirty - span(0, TREE_START)
    last_native = {word: tick for tick, event in enumerate(events) for word in event.reads | event.stores}
    start = next(i for i, b in enumerate(occupied) if b.get("load", 0) < 2)
    end_s = {}
    end_m = defaultdict(list)
    for i, value in enumerate(scratch):
        if value.origin in need:
            end_s.setdefault(value.origin, (i, value.mask))
    for i, value in enumerate(memory):
        if value.origin in need:
            end_m[value.origin].append((i, value.mask))
    ps, pm = entry_state()
    for evt in events[:start]:
        commit(evt, ps, pm)
    prefix_missing = need - {w.origin for w in ps + pm}
    temporary = need - prefix_missing - end_s.keys() - end_m.keys()
    cand = {}
    locals_ = defaultdict(list)
    # Same-bundle reads can take the original value before the native VSTORE commits.
    for tick in range(start, len(layers)):
        assert len(layers[tick]) == 1
        for op, ptr, _ in code[layers[tick][0]].get("store", ()):
            base = ps[ptr].const
            if op != "vstore" or base is None:
                continue
            entries = {v.origin: (i, v.mask) for i, v in enumerate(pm[base : base + V]) if v.origin in need}
            if temporary & entries.keys():
                name = f"expiring_{tick}_{ptr}"
                cand[name] = (tick, base, ptr, entries)
        for p, value in enumerate(ps):
            if value.origin in temporary:
                for engine in ("flow", "alu"):
                    if occupied[tick].get(engine, 0) < isa.SLOT_LIMITS[engine]:
                        locals_[engine, p, value.origin, value.mask].append(tick)
        commit(events[tick], ps, pm)
    options = [Capture(k, entries, (tick,), "load") for k, (tick, _, _, entries) in cand.items()]
    local_meta = {
        f"local_{eng}_{p}_{word}_{mask}": (eng, p, word, mask, ticks) for (eng, p, word, mask), ticks in locals_.items()
    }
    options += [
        Capture(name, {word: (0, mask)}, tuple(ticks), eng) for name, (eng, p, word, mask, ticks) in local_meta.items()
    ]
    available = set().union(*(set(option.words) for option in options))
    unavailable = temporary - available
    prefix_missing |= unavailable
    temporary -= unavailable
    status, selection = cover(
        temporary,
        options,
        {
            (eng, i): isa.SLOT_LIMITS[eng] - b.get(eng, 0)
            for i, b in enumerate(occupied)
            for eng in ("load", "flow", "alu")
        },
    )
    if not selection and temporary:
        raise ValueError(("expiring cover failed", status, sorted(temporary)))
    expiring = [cand[name] for name in sorted(selection) if name in cand]
    local_uses = [(tick, *local_meta[name][:-1]) for name, tick in selection.items() if name in local_meta]
    return start, last_native, prefix_missing, end_s, end_m, expiring, local_uses, status


def final_windows(end_m, required, allowed, *, aligned_only=False):
    by_base = defaultdict(dict)
    for a in sorted(required):
        for source, key in end_m[a]:
            bases = [source // V * V] if aligned_only else range(max(0, source - V + 1), min(source, RAM_END - V) + 1)
            for base in bases:
                if span(base) <= allowed:
                    by_base[base, V][a] = (source - base, key)
            if source in allowed:
                by_base[source, 1][a] = (0, key)

    when_equal = {}
    for (base, width), entries in by_base.items():
        # Consecutive aligned bases share a generated pointer bank. Low and
        # index offsets can otherwise be formed by one scalar add.
        shape = frozenset(entries)
        score = (int(base % V != 0 or base >= INDEX_START), width, base)
        if shape not in when_equal or score < when_equal[shape][0]:
            when_equal[shape] = (score, base, width, entries)
    options = [
        Capture(f"{base}_{width}", entries, (), None, 100 + score[0])
        for score, base, width, entries in when_equal.values()
    ]
    status, chosen = cover(required, options, {}, seconds=3)
    if not chosen:
        raise ValueError(("uncovered final sources", status))
    used = set()
    output = []
    for base, width in sorted(tuple(map(int, s.split("_"))) for s in chosen):
        entries = {a: v for a, v in by_base[base, width].items() if a not in used}
        if entries:
            output.append((base, width, entries))
            used.update(entries)
    print("stable cover", status, len(output), flush=True)
    return output


def schedule_suffix(code, layers, events, scratch, memory, dirty, arrays, backup, source, num_vector=2, aligned=False):
    reads, writes, live, occupied = arrays
    first, last, _, end_s, end_m, expiring, local_uses, _ = source
    zero = next(iter(set(range(N)) - set.union(*reads, *writes)))
    need = dirty - span(0, TREE_START)
    (mask,) = {v.mask for v in scratch + memory if v.origin in need and v.mask}
    jobs = []
    protected_ptrs = {p for _, _, p, _ in expiring} | {p for _, _, p, _, _ in local_uses}
    untouched_sources = {
        a: value
        for a, value in end_s.items()
        if a not in backup and a not in {o for _, _, _, entries in expiring for o in entries}
    }
    native = {a: (p, m, None) for a, (p, m) in untouched_sources.items()}
    prohibited = {zero} | protected_ptrs | {p for p, _, _ in native.values()}
    safe = [0] * N
    for tick, (r, w) in enumerate(zip(reads, writes, strict=True)):
        for cell in r | w:
            safe[cell] = tick + 1
    pool = Scratch(set(range(N)) - prohibited)
    tail = len(dirty) - V
    tail_time = len(layers)
    for a in native:
        assert scratch[native[a][0]].origin == a

    def alloc(width, prefer=0, early=False):
        starts = [a for a, b in runs(pool.words) if b - a >= width]
        if not starts:
            raise ValueError(("scratch exhausted", width, len(pool.words)))
        if early:
            # Only use endpoints to avoid fragmenting spans needed by other live vectors.
            edges = {p for a, b in runs(pool.words) if b - a >= width for p in (a, b - width)}
            start = min(edges, key=lambda i: (max(safe[i : i + width]), i))
        else:
            start = min(starts)
        pool.words.difference_update(span(start, width))
        return start, max(prefer, max(safe[start : start + width]))

    def job(engine, slot, release, dependencies=(), *, deadline=None, memory=None, priority=0):
        item = Job(engine, tuple(slot), release, set(dependencies), priority=priority, memory=memory, deadline=deadline)
        jobs.append(item)
        return item

    chosen = dict(native)
    exp_w = {}
    for tick, engine, source_reg, original, mask_ in local_uses:
        dest, release = alloc(1, early=True)
        assert release <= tick
        slot = ("add_imm", dest, source_reg, 0) if engine == "flow" else ("+", dest, source_reg, zero)
        task = job(engine, slot, tick, deadline=tick)
        chosen[original] = (dest, mask_, task)
    for tick, base, ptr, entries in sorted(expiring):
        out, released = alloc(V, early=True)
        if released > tick:
            raise ValueError(("expiring VLOAD has no stable residence", base, tick, released))
        load = job("load", ("vload", out, ptr), tick, deadline=tick, memory=base, priority=-10)
        exp_w[load] = base
        for original, (lane, key) in entries.items():
            if original not in backup:
                chosen[original] = (out + lane, key, load)

    # Main low address grid. Its contiguous ranges are produced by VALU adds.
    low, early = alloc(72, early=True)
    address = {0: (zero, None)}
    immediate = {}

    def imm(val, wanted=None, priority=-5):
        if val in immediate:
            return immediate[val]
        dest, release = alloc(1, early=True) if wanted is None else wanted
        ready = job("literal", ("const", dest, val), release, priority=priority)
        immediate[val] = (dest, ready)
        return immediate[val]

    for i in range(V):
        address[i * V] = (
            imm(i * V, (low + i, early), -9) if i else (low, job("alu", ("+", low, zero, zero), early, priority=-9))
        )
    deltas = {}
    for value in (64, 128, 256, 512):
        dst, rel = alloc(V, early=True)
        ptr, gen = imm(value, priority=-8)
        deltas[value] = (dst, job("valu", ("vbroadcast", dst, ptr), rel, {gen}, priority=-8))
    for base, prev in ((64, 0), (128, 0), (256, 0), (512, 0), (192, 128), (320, 256), (384, 256), (448, 192)):
        rhs, next_v = deltas[base - prev]
        source_v = low + prev // V
        deps = {next_v} | {address[prev + i * V][1] for i in range(V)}
        dst = low + base // V
        ready = job("valu", ("+", dst, source_v, rhs), early, deps, priority=-7)
        for j in range(V):
            address[base + j * V] = (dst + j, ready)

    def pointer(base):
        if base in address:
            return address[base]
        delta = 2048 if base >= INDEX_START else 0
        offset = (base - delta) // V * V
        start = base - offset
        if offset not in address:
            return imm(base)
        a, a_dep = address[offset]
        b, b_dep = imm(start, priority=-6)
        dst, rel = alloc(1, early=True)
        op = job("alu", ("+", dst, a, b), rel, {b_dep} | ({a_dep} if a_dep else set()), priority=-5)
        address[base] = (dst, op)
        return address[base]

    address[tail] = pointer(tail)
    xs, scalar_mask = imm(mask, priority=-7)
    vec_mask, rel = alloc(V, early=True)
    xvec = job("valu", ("vbroadcast", vec_mask, xs), rel, {scalar_mask}, priority=-6)
    zv, zrel = alloc(V, early=True)
    zvec = job("valu", ("vbroadcast", zv, zero), zrel, priority=-6)
    headers = {val: address[val] if val in address else imm(val) for val in HEADER}

    # Backup spill contents were generated before entering the unmodified body.
    all_windows = []
    backups = defaultdict(dict)
    spill = min(backup.values())
    for original, src in backup.items():
        base = spill + (src - spill) // V * V
        backups[base][original] = (src - base, 0)
    all_windows.extend((base, V, entries) for base, entries in backups.items())
    definite = set().union(*(event.definite for event in events))
    allowed = span(0, INDEX_START) | span(VALUES_START, HEADER[2]) | definite
    all_windows += final_windows(end_m, need - chosen.keys() - backup.keys(), allowed, aligned_only=aligned)
    load_words = {task: span(base) for task, base in exp_w.items()}
    print("acquisition window widths", Counter(len(entries) for _, _, entries in all_windows), flush=True)
    last_store = {a: i for i, e in enumerate(events) for a in e.stores}
    for base, width, entries in all_windows:
        if len(entries) == 1:
            [(orig, (offset, key))] = entries.items()
            base += offset
            entries = {orig: (0, key)}
            width = 1
        out, release = alloc(width, early=True)
        ptr, ptrjob = pointer(base)
        prev_store = 1 + max(last_store.get(word, -1) for word in span(base, width))
        td = job(
            "load",
            ("vload" if width == V else "load", out, ptr),
            max(first, release, prev_store),
            [ptrjob] if ptrjob else (),
            memory=base,
            priority=0,
        )
        load_words[td] = span(base, width)
        for orig, (i, key) in entries.items():
            chosen[orig] = (out + i, key, td)

    groups = list(range(0, tail + 1, V)) + [tail]
    groups = list(dict.fromkeys(groups))
    reused = 0
    banks = []
    for i, base in enumerate(groups):
        vector_count = num_vector if i >= 8 else 0
        width = V + max(0, vector_count - 1)
        prior_store = None
        try:
            dst, release = alloc(width, early=True)
        except ValueError:
            if any(b - a >= V for a, b in runs(pool.words)):
                vector_count = 1
                width = V
                dst, release = alloc(width, early=True)
            else:
                dst, release, width, prior_store = banks.pop(0)
                vector_count = min(num_vector, width - V + 1)
                reused += 1
        bits = []
        prev = None
        for lane in range(V):
            word = base + lane
            if word < TREE_START:
                p, origin = headers[HEADER[word]]
                key = 0
            else:
                p, key, origin = chosen[word]
            deps = {prior for prior in (origin, prev, prior_store) if prior is not None}
            if origin is None:
                # A retained native scratch version was validated at donor exit.
                available = max(release, tail_time)
            else:
                available = release
            if lane < vector_count and p + V <= N:
                vec, ready = (vec_mask, xvec) if key else (zv, zvec)
                op = job("valu", ("^", dst + lane, p, vec), available, deps | {ready})
                prev = op
            else:
                op = job(
                    "alu",
                    ("^", dst + lane, p, xs if key else zero),
                    available,
                    deps | ({scalar_mask} if key else set()),
                )
            bits.append(op)
        ptr, ptrjob = address[base]
        restore = job(
            "store",
            ("vstore", ptr, dst),
            1 + max(last[a] for a in span(base)),
            (*bits, ptrjob) if ptrjob else bits,
            memory=base,
            priority=-base,
        )
        restore.before_store = {task for task, word_set in load_words.items() if word_set & span(base)}
        banks.append((dst, release, width, restore))
    print(
        "sources", len(native), len(backup), len(expiring), len(local_uses), len(all_windows), "reused buffers", reused
    )
    return jobs


def schedule(jobs, occupied, *, zero, rank="focus", literals="fallback"):
    pending = list(jobs)
    n = len(occupied)
    parent = {g: s for s in jobs if s.engine == "store" for g in s.dependencies if g.engine in {"alu", "valu"}}
    group_loads = {
        s: s.before_store | {d for g in s.dependencies for d in g.dependencies if d.engine == "load"}
        for s in set(parent.values())
    }
    consumers = defaultdict(list)
    for store, acq in group_loads.items():
        for load in acq:
            consumers[load].append(store)
    result = []
    for tick in range(n + len(jobs)):
        if not pending:
            break
        past = [j for j in pending if j.deadline is not None and j.deadline < tick]
        if past:
            raise ValueError(("missed timing", tick, past[0]))
        now, store_words = {}, set()
        used = occupied[tick] if tick < n else {}
        for eng in ("flow", "load", "valu", "alu", "store"):
            valid = {eng}
            if eng in ("flow", "load"):
                valid.add("literal")
            ready = [
                j
                for j in pending
                if j.engine in valid
                and j.release <= tick
                and all(d.scheduled is not None and d.scheduled < tick for d in j.dependencies)
                and all(d.scheduled is not None for d in j.before_store)
            ]

            def key(j):
                deadline = j.deadline if j.deadline is not None else 10**9
                if eng == "load" and j.engine == "load":
                    groups = consumers[j]
                    wanted = min((sum(d.scheduled is None for d in group_loads[g]) for g in groups), default=99)
                    metric = (wanted, -len(groups), j.memory or 0) if rank == "focus" else (j.memory or 0, 0, 0)
                    return (deadline, j.priority, *metric)
                priority = j.priority
                if eng == "load" and j.engine == "literal" and literals == "fallback":
                    priority = 50
                if eng == "load" and j.engine == "literal" and literals == "seed" and j.priority >= -7:
                    priority = 50
                return (
                    deadline,
                    priority,
                    sum(d.scheduled is None for d in parent[j].dependencies) if j in parent else 0,
                    0,
                    0,
                )

            ready.sort(key=key)
            free = isa.SLOT_LIMITS[eng] - used.get(eng, 0)
            for j in ready:
                if free <= 0:
                    break
                slot = j.slot
                if eng == "store":
                    window = span(j.memory)
                    if window & store_words:
                        continue
                    store_words.update(window)
                if eng == "flow" and j.engine == "literal":
                    _, dest, value = slot
                    slot = ("add_imm", dest, zero, value)
                add(now, eng, *slot)
                j.scheduled = tick
                pending.remove(j)
                free -= 1
        result.append(now)
    assert not pending, pending[0]
    return result + [{} for _ in range(n - len(result))]


def load_release_bound(jobs, occupied):
    """Relax to per-job earliest epochs and cap the mandatory LOAD suffix."""
    n = len(occupied)
    release = {}
    active = set()

    def first(job):
        if job in release:
            return release[job]
        assert job not in active, "cycle in repair dependencies"
        active.add(job)
        earliest = max([job.release] + [first(p) + 1 for p in job.dependencies] + [first(p) for p in job.before_store])
        engines = ("load", "flow") if job.engine == "literal" else (job.engine,)
        while earliest < n and all(occupied[earliest].get(e, 0) == isa.SLOT_LIMITS[e] for e in engines):
            earliest += 1
        active.remove(job)
        release[job] = earliest
        return earliest

    loads = [first(job) for job in jobs if job.engine == "load"]
    statements = [
        ((sum(t >= cut for t in loads) - sum(2 - b.get("load", 0) for b in occupied[cut:]) + 1) // 2, cut)
        for cut in sorted({0, n, *[t for t in loads if t < n]})
    ]
    worst = max(statements)
    return len(loads), worst


def optimize(jobs, arrays, occupied, last, horizon, seconds):
    reads, writes, live, unused = arrays
    (zero,) = set(range(N)) - set.union(*reads, *writes)
    names = {job: f"repair_{i}" for i, job in enumerate(jobs)}
    operations, edges = {}, []
    for job, name in names.items():
        latest = job.deadline if job.deadline is not None else horizon - 1
        target = span(job.memory) if job.engine == "store" else ()
        if job.engine == "literal":
            _, dest, imm = job.slot
            operations[name] = [
                variant("load", job.slot, job.release, latest),
                variant("flow", ("add_imm", dest, zero, imm), job.release, latest),
            ]
        else:
            operations[name] = [variant(job.engine, job.slot, job.release, latest, memwrite=target)]
        edges.extend(Edge(names[d], name) for d in job.dependencies)
        edges.extend(Edge(names[d], name, 0) for d in job.before_store)
    calendar_ = FrameCalendar(isa.SLOT_LIMITS, occupied, live[1:], writes, last)
    status, result = place(
        calendar_,
        operations,
        edges,
        min(j.release for j in jobs),
        horizon - 1,
        seconds=seconds,
        hints={name: j.scheduled for j, name in names.items()},
    )
    print("suffix target", horizon - len(occupied), status, flush=True)
    if not result:
        return None
    length = max(len(occupied), max(tick for tick, _ in result.values()) + 1)
    added = [{} for _ in range(length)]
    for job, name in names.items():
        job.scheduled, enc = result[name]
        add(added[job.scheduled], enc.engine, *enc.slot)
    return added


def inject(code, layers, prefix, added):
    n = len(layers)
    witness = [dict(b) for b in code]
    executed = {pc for layer in layers for pc in layer}
    helper = next(
        pc
        for pc in range(1, len(witness) - len(prefix))
        if all(not witness[k] and k not in executed for k in range(pc, pc + len(prefix)))
    )
    witness[0] = {e: slots for e, slots in witness[0].items() if e != "flow"}
    witness[0]["flow"] = [["jump", helper]]
    for i, b in enumerate(prefix):
        witness[helper + i] = b
    for tick, b in enumerate(added[:n]):
        if not b:
            continue
        pcs = layers[tick]
        assert len(pcs) == 1 and tick != 0
        (p,) = pcs
        row = {e: list(slots) for e, slots in witness[p].items()}
        for e, slots in b.items():
            for s in slots:
                add(row, e, *s)
        witness[p] = row
    witness.extend(added[n:])
    return (
        witness,
        [
            layers[0],
            *([p] for p in range(helper, helper + len(prefix))),
            *layers[1:],
            *([p] for p in range(len(code), len(witness))),
        ],
        helper,
    )


def prove(code, layers, prefix, added, dirty, arrays, backup, source, jobs):
    reads, writes, live, occupied = arrays
    (expected_zero,) = set(range(N)) - set.union(*reads, *writes)
    first, last, *_ = source
    expected_index = set(backup.values())
    for b in prefix:
        for eng, slots in b.items():
            for s in slots:
                rs, ws = (set(), set()) if s == ["jump", 1] else footprint(eng, s)
                if tuple(s) != tuple(code[0]["flow"][0]):
                    assert not ws & live[1]
                assert expected_zero not in ws
    for tick, b in enumerate(added[: len(layers)]):
        for eng, slots in b.items():
            for s in slots:
                rs, ws = footprint(eng, s)
                assert not ws & (live[tick + 1] | writes[tick])
                assert expected_zero not in ws
    for job in jobs:
        assert job.release <= job.scheduled
        assert job.deadline is None or job.scheduled <= job.deadline
        assert all(dep.scheduled < job.scheduled for dep in job.dependencies)
        assert all(dep.scheduled <= job.scheduled for dep in job.before_store)
        if job.engine == "store":
            assert all(job.scheduled > last[a] for a in span(job.memory))
    witness, expanded, helper = inject(code, layers, prefix, added)
    effects, s, m = analyze(witness, expanded)
    entry_set = set.union(*(e.stores for e in effects[1 : 1 + len(prefix)]))
    assert expected_index <= entry_set
    assert not entry_set & last.keys(), (entry_set, last.keys())
    written = set()
    index = span(INDEX_START, HEADER[2])
    for i, effect in enumerate(effects):
        assert not (effect.reads & index - written), ("undeclared initial index read", i)
        written.update(effect.definite)
    for p in range(INDEX_START):
        w = constant(HEADER[p]) if p < TREE_START else Word(origin=p)
        assert m[p] == w, ("unrestored", p, m[p])
    return witness, expanded, helper


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture", type=Path)
    parser.add_argument("--emit", type=Path)
    parser.add_argument("--seeds", type=int, default=64)
    parser.add_argument("--vector-lanes", type=int, default=2)
    parser.add_argument("--target-suffix", type=int)
    parser.add_argument("--seconds", type=float, default=10)
    parser.add_argument("--unaligned", action="store_true", help="also consider unaligned final capture windows")
    parser.add_argument("--literals", choices=("eager", "seed", "fallback"), default="fallback")
    parser.add_argument("--rank", choices=("focus", "physical"), default="focus")
    args = parser.parse_args()
    code, layers = get_products(args.capture)
    events, s, m = analyze(code, layers)
    _, last, d, ss, sm, idx = summarize(events, s, m)
    assert not idx
    arrays = calendar(code, layers)
    source = source_plan(code, layers, events, s, m, d, arrays[-1])
    prefix, backup, ps, pl = prefix_plan(code, source[2], span(INDEX_START, HEADER[2]) - last.keys(), arrays[2][1])
    print("prefix", len(prefix), ps, "capture loads", pl, "expire status", source[-1], flush=True)
    jobs = schedule_suffix(code, layers, events, s, m, d, arrays, backup, source, args.vector_lanes, not args.unaligned)
    placement_calendar = [
        use if len(pcs) == 1 and i else dict(isa.SLOT_LIMITS)
        for i, (pcs, use) in enumerate(zip(layers, arrays[-1], strict=True))
    ]
    print("LOAD release bound", load_release_bound(jobs, placement_calendar), flush=True)
    (zero,) = set(range(N)) - set.union(*arrays[0], *arrays[1])
    added = schedule(jobs, placement_calendar, zero=zero, rank=args.rank, literals=args.literals)
    if args.target_suffix is not None:
        found = optimize(jobs, arrays, placement_calendar, last, len(layers) + args.target_suffix, args.seconds)
        if found:
            added = found
    print("planned suffix", len(added) - len(layers), issued(added[len(layers) :]), flush=True)
    witness, expanded, helper = prove(code, layers, prefix, added, d, arrays, backup, source, jobs)
    cycles = len(expanded)
    print("cycles", cycles, "prefix", len(prefix), "suffix", len(added) - len(layers), flush=True)
    cases = replay(witness, d, [123, 9241, *range(args.seeds)], cycles=cycles, layers=expanded)
    if args.emit:
        args.emit.parent.mkdir(parents=True, exist_ok=True)
        args.emit.write_text(
            json.dumps(
                {
                    "forest_height": HEADER[3],
                    "batch_size": HEADER[2],
                    "rounds": HEADER[0],
                    "values_only": True,
                    "instrs": witness,
                },
                separators=(",", ":"),
            )
        )
    print(
        json.dumps(
            {
                "cycles": cycles,
                "cases": cases,
                "prefix": len(prefix),
                "helper_pc": helper,
                "suffix": len(added) - len(layers),
                "coissued": issued(added[: len(layers)]),
                "prefix_ops": issued(prefix),
                "suffix_ops": issued(added[len(layers) :]),
            },
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
