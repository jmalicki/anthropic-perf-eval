"""Extract timed live-out collisions from a pinned physical provider recipe."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path

from scripts.research.frame_provenance import Word, bundle_effect, commit, constant
from scripts.research.frozen_region import straight_line_slot_effects


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def source_words(tape, layout, writes, entry, horizon, size):
    result = {}
    for header in (7, 8):
        fixed_words, _, values = entry(header)
        memory = list(map(constant, fixed_words)) + [Word(origin=i) for i in range(header, values + 256)]
        scratch = [constant(0)] * size
        cursor = 0
        for tick, bundle in enumerate(tape[:horizon]):
            event = bundle_effect(bundle, scratch, memory, tick=tick)
            for engine, slots in bundle.items():
                for op in slots:
                    slot = layout.slots[cursor]
                    require(slot[:3] == (tick, engine, op), "source scratch slot order changed")
                    cursor += 1
            for version in writes[tick]:
                physical = layout.words[version]
                result.setdefault(version, []).append(event.scratch_writes[physical])
            commit(event, scratch, memory)
    return result


def expected_lane(block, lane, header, mask):
    row, role = divmod(8 * block + lane, 5)
    if role < 3:
        start = (63 + 2 * row, 64 + 2 * row, 31 + row)[role]
        return Word(origin=header + start, mask=mask)
    return constant(header + 119 + 12 * row + 6 * (role - 3))


def project_jobs(dates, dependencies, subset, horizon):
    """Eliminate clocks through longest paths in the strict native RAW graph."""
    order = sorted(range(len(dates)), key=lambda i: (dates[i], i))
    earliest = [0] * len(dates)
    latest = [horizon - 1] * len(dates)
    for target in order:
        for src in dependencies[target]:
            require(dates[src] < dates[target], "source is not a strict RAW DAG")
            earliest[target] = max(earliest[target], earliest[src] + 1)
    for target in reversed(order):
        for src in dependencies[target]:
            latest[src] = min(latest[src], latest[target] - 1)
    edges = []
    for target in subset:
        distances = {target: 0}
        for clock in reversed(order):
            if clock not in distances:
                continue
            for parent in dependencies[clock]:
                distances[parent] = max(distances.get(parent, 0), distances[clock] + 1)
        edges.extend((src, target, distances[src]) for src in subset if src != target and src in distances)
    return [[job, dates[job], earliest[job], latest[job]] for job in subset], sorted(edges)


def extract(tape, pack):
    horizon, size = pack.DEADLINE, pack.isa.SCRATCH_SIZE
    prefix = tape[:horizon]
    full = pack.ScratchLayout(tape, size)
    pins = {v: full.words[v] for v in full.offsets if full.born[v] < 2 * horizon <= full.last_read[v]}
    require(len(pins) == len(set(pins.values())) == 1136, "native live-out boundary differs")
    writes = defaultdict(list)
    for v, born in enumerate(full.born):
        if 0 < born < 2 * horizon:
            writes[born // 2].append(v)
    symbols = source_words(tape, full, writes, pack.entry, horizon, size)
    inverse = {addr: v for v, addr in pins.items()}
    plan, schedule, copies = pack.setup(prefix, copies=())
    require(copies == 0 and all(plan.layout.words[v] == a for v, a in pins.items()), "source versions differ")
    jobs = list(plan.claimed_slots())
    job_index = {id(row): i for i, row in enumerate(jobs)}
    produced, reads = {}, []
    for i, row in enumerate(jobs):
        _, engine, op, _ = row
        writes, _ = straight_line_slot_effects(engine, op)
        members = plan.members[id(row)]
        for group in members[: len(writes)]:
            for v in group:
                require(v not in produced, "a reaching version has two writers")
                produced[v] = i
        reads.append(set().union(*members[len(writes) :]))
    dependencies = [sorted({produced[v] for v in members if v in produced}) for members in reads]
    stores = [row for row in plan.inserted if row[1] == "store"]
    require(len(stores) == len(schedule) == 20, "unexpected layout block count")
    blocks, subset = [], set()
    for (block, tick), store in zip(schedule.items(), stores, strict=True):
        require(tick == store[0], "inserted STORE ordering changed")
        clock = job_index[id(store)]
        _, packed = plan.members[id(store)]
        anchors = [(lane, v, pins[v]) for lane, v in enumerate(packed) if v in pins]
        if not anchors:
            continue
        require(len(anchors) == 1, "unsupported multiple anchors")
        lane, version, pin = anchors[0]
        require(
            all(
                symbol == expected_lane(block, lane, header, pack.XOR_MASK)
                for symbol, header in zip(symbols[version], (7, 8), strict=True)
            ),
            "pinned anchor payload differs",
        )
        base = pin - lane
        require(0 <= base <= size - len(packed), "pinned block does not fit scratch")
        blocked = []
        for neighbor, value in enumerate(packed):
            blocker = inverse.get(base + neighbor)
            if blocker is None or blocker == value:
                continue
            # Cite only blockers proved to be distinct across the source's
            # independent memory inputs on both ABIs. Other neighbors only
            # strengthen the obstruction and may be ignored.
            observed = symbols.get(blocker, [])
            expected = [expected_lane(block, neighbor, header, pack.XOR_MASK) for header in (7, 8)]
            if len(observed) != 2 or not all(
                a.const is not None and (b.origin is not None or a.const != b.const)
                for a, b in zip(observed, expected, strict=True)
            ):
                continue
            writer = produced[blocker]
            blocked.append(
                {
                    "word": base + neighbor,
                    "packed_lane": neighbor,
                    "version": blocker,
                    "definition": writer,
                    "native_birth_tick": jobs[writer][0],
                    "native_last_read_tick": full.last_read[blocker] // 2,
                    "source_values": [w.const for w in observed],
                    "payload_values": [[w.const, w.origin, w.mask] for w in expected],
                }
            )
            subset.add(writer)
        subset.add(clock)
        subset.add(produced[version])
        blocks.append(
            {
                "block": block,
                "store": clock,
                "width": len(packed),
                "native_store_tick": tick,
                "anchor_lane": lane,
                "anchor_version": version,
                "anchor_pin": pin,
                "anchor_definition": produced[version],
                "blockers": blocked,
            }
        )
    require(len(blocks) == 16 and all(b["blockers"] for b in blocks), "incomplete live-out obstruction")
    bounds, paths = project_jobs([r[0] for r in jobs], dependencies, sorted(subset), horizon)
    return {
        "source": pack.PIN,
        "horizon": horizon,
        "scratch_words": size,
        "liveouts": len(pins),
        "issue_counts": dict(Counter(r[1] for r in jobs)),
        "clock_windows": bounds,
        "full_jobs": [[job[0], job[1], deps] for job, deps in zip(jobs, dependencies, strict=True)],
        "issue_capacity": dict(pack.isa.SLOT_LIMITS),
        "raw_lags": paths,
        "blocks": sorted(blocks, key=lambda b: b["block"]),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    args = parser.parse_args()
    import pack

    source = json.loads(args.input.read_text())
    require(sha256(json.dumps(source, separators=(",", ":")).encode()).hexdigest() == pack.PIN, "wrong source tape")
    print(json.dumps(extract(source, pack), separators=(",", ":"), sort_keys=True))


if __name__ == "__main__":
    main()
