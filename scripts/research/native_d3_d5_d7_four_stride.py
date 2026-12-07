"""Build the width-four staging side of the pinned native packet diagnostic."""

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path

from scripts.research import native_d3_tree_compact as compact

HOME = 1302
RAW_END = 159
POSITIVE_FOUR = 1511
NEGATIVE_FOUR = 1473
TEMP = 1519
RAW_ADDRESS_HOME = HOME + RAW_END - 7


def destination(word):
    if word < 24:
        return "tree", 7 + word
    if word < 120:
        row, lane = divmod(word - 24, 3)
        return "tree", 31 + 4 * row + lane
    row, lane = divmod(word - 120, 3)
    return "slab", 4 * row + (lane + 1) % 3


def start(round_id, original):
    if round_id in (3, 14):
        return "tree", 7 + original
    if round_id == 5:
        return "tree", 31 + 4 * ((original - 24) // 3)
    assert round_id == 7
    return "slab", 4 * ((original - 120) // 3) - 5


def raw_packs(code, header):
    slab = header + 2047
    initial = (16, 2047, 256, 10, header, slab, slab + 256, slab + 512)
    scratch = [compact.constant(0)] * compact.N
    memory = [compact.constant(value) for value in initial[:header]] + [
        compact.constant(0) if slab <= word < slab + 256 else compact.Word(origin=word)
        for word in range(header, slab + 512)
    ]
    packs = {}
    last_reads = {}
    for tick, bundle in enumerate(code):
        effect = compact.bundle_effect(bundle, scratch, memory, tick=tick)
        for word in effect.reads:
            if header + 7 <= word < header + RAW_END:
                last_reads[word - header] = tick
        for slot in bundle.get("load", ()):
            if slot[0] != "vload":
                continue
            address = scratch[slot[2]].const
            if address is None or not header + 7 <= address < header + RAW_END:
                continue
            offset = address - header
            if (offset - 7) % 8:
                continue
            assert offset not in packs
            assert all(effect.scratch_writes[slot[1] + i] == compact.Word(origin=address + i) for i in range(8))
            packs[offset] = tick, "load", tuple(slot)
        compact.commit(effect, scratch, memory)
    assert set(packs) == set(range(7, RAW_END, 8))
    assert set(last_reads) == set(range(7, RAW_END))
    return dict(sorted(packs.items())), last_reads


def d5_setup():
    # M = 16/3 modulo 2^32. 4097 is the original setup load at t0 and
    # must be read at t1 before its scratch home gets reused.
    a, b, c, high, repeat, multiplier, product, four = range(TEMP, TEMP + 8)
    six, minus_four = 1527, 1528
    return {
        1: [["+", a, 3, 18], ["-", six, 1, 4]],
        2: [["+", b, a, 1], ["-", minus_four, 33, six], ["+", four, 33, 33]],
        3: [["*", c, b, 4]],
        4: [["<<", high, c, 1]],
        5: [["+", repeat, c, high]],
        6: [["+", multiplier, repeat, six]],
        7: [["*", product, multiplier, RAW_ADDRESS_HOME]],
        8: [["+", six, six, six]],
    }


def apply_d5(code, fold_sites):
    def replace(tick, engine, old, new):
        index = code[tick][engine].index(old)
        code[tick][engine][index] = new

    compact.apply_d3_route(code, RAW_ADDRESS_HOME)
    replace(9, "alu", ["*", 332, 6, 259], ["-", 332, TEMP + 6, RAW_ADDRESS_HOME + 3])
    for target, old, offset in ((369, 329, 1527), (370, 333, TEMP + 7), (417, 331, 633), (449, 330, 0)):
        replace(11, "alu", ["-", target, old, 332], ["-", target, offset, 332])
    replace(11, "flow", ["add_imm", 489, 0, 4], ["add_imm", 489, 0, 0xAAAAAAB0])
    code[3]["valu"].append(["vbroadcast", NEGATIVE_FOUR, 1528])
    code[4]["valu"].append(["vbroadcast", POSITIVE_FOUR, TEMP + 7])
    for tick, slot in fold_sites:
        replace(tick, "valu", list(slot), [*slot[:3], NEGATIVE_FOUR, slot[4]])
    return code


def build(code, report):
    result = apply_d5(compact.assemble_producer(code, report), report["d5_fold_sites"])
    assert all(len(slots) <= compact.isa.SLOT_LIMITS[engine] for bundle in result for engine, slots in bundle.items())
    return result


def audit(archive):
    code = compact.read_pinned(archive / "native.kernel.json", compact.KERNEL_SHA)["instrs"]
    ssa = compact.Schedule(compact.read_pinned(archive / "native.ssa.json", compact.SSA_SHA))
    owners = {}
    for i, operation in enumerate(ssa.lowered):
        key = operation["cycle"], operation["engine"], (operation["slot"][0], *map(int, operation["slot"][1:]))
        sid, _ = ssa.owner[i]
        owners[key] = ssa.ssa[sid] if sid is not None else None
    calendar = compact.Calendar(code)
    first = compact.provenance(code, owners, calendar, 7)
    assert compact.provenance(code, owners, calendar, 8) == first
    inputs, input_loads, finals, original, packets, _, _ = first
    raw, initial_tree = raw_packs(code, 7)
    assert raw_packs(code, 8) == (raw, initial_tree)
    observed, births = compact.observable_words(calendar)
    assert not any(
        tok in observed for sites in packets.values() for key, _ in sites for tok in calendar.effects[key][0][3:]
    )

    addresses = {("slab", word): original[word][0] for word in range(0, 504, 8)}
    addresses["slab", 504] = input_loads[504]
    for w, key in raw.items():
        addresses["tree", w] = addresses["restore", w] = key
    memory_users = defaultdict(list)
    for r, sites in packets.items():
        for key, starts in sites:
            for old in starts:
                kind, base = start(r, old)
                for lane in range(8):
                    memory_users[kind, base + lane].append((key[0], r, lane))
    assert all(max((t for t, _, _ in memory_users["slab", w]), default=-1) < tick for w, tick in finals.items())
    release = defaultdict(int)
    for old, (_, token) in original.items():
        kind, dest = destination(old)
        base = (dest // 8 * 8) if kind == "slab" else (7 + (dest - 7) // 8 * 8)
        release[kind, base] = max(release[kind, base], births[token][0] + 1)
    capacity = [compact.isa.SLOT_LIMITS["store"] - len(b.get("store", ())) for b in code]
    for key in {key for key, _ in original.values()}:
        capacity[key[0]] += 1
    windows = {}
    for (kind, base), tick in release.items():
        cells = range(base, base + 8)
        source = initial_tree if kind == "tree" else inputs
        deadline = min(t for w in cells for t, _, _ in memory_users[kind, w]) - 1
        windows[kind, base] = max(tick, *(source.get(w, 0) for w in cells)), deadline
        if kind == "tree":
            # D3 and D14 may overread the start of the D5 table. These lanes
            # are dead, as proven separately on the original tape.
            last = max(t for w in cells for t, r, _ in memory_users[kind, w] if (r == 5) == (base >= 31))
            windows["restore", base] = last + 1, len(code) - 1

    address_tokens = {job: calendar.effects[key][1][0][1][0] for job, key in addresses.items()}
    moves = {
        token: HOME + (offset - 7) + lane
        for offset, key in raw.items()
        for lane, token in enumerate(calendar.effects[key][0])
    }
    moves.update({address_tokens["tree", offset]: RAW_ADDRESS_HOME + i for i, offset in enumerate(raw)})
    assert not any(set(bundle).intersection(range(HOME, compact.N)) for bundle in calendar.events)
    end = {}
    for job, key in addresses.items():
        address, (token,) = calendar.effects[key][1][0]
        issue = births[token][0]
        end[job] = next(
            (t for t in range(issue + 1, len(code)) if "W" in calendar.events[t].get(address, set())),
            len(code) - 1,
        )
        release, deadline = windows[job]
        windows[job] = max(release, issue + 1), deadline
    provision = []
    while True:
        constrained = {
            k: (a, min(b, end[k]) if k[0] == "slab" and address_tokens[k] not in moves else b)
            for k, (a, b) in windows.items()
        }
        assigned, refusal = compact.store_schedule(constrained, capacity)
        if refusal is None:
            break
        job = tuple(refusal["job"])
        if job[0] != "slab" or end[job] >= windows[job][1]:
            raise ValueError(refusal)
        provision.append(job)
        moves[address_tokens[job]] = 0  # Determine compatible temporary homes after all windows are known.

    intervals = defaultdict(list)
    for job in provision:
        token = address_tokens[job]
        first = births[token][0]
        last = max(assigned[job], *(site[0] for site, _ in calendar.uses[token]))
        forbidden = set().union(*(row for row in calendar.events[first : last + 1]))
        for word in range(HOME):
            if word in forbidden or any(a <= last and first <= b for a, b in intervals[word]):
                continue
            next_uses = next((row[word] for row in calendar.events[last + 1 :] if word in row), set())
            if "R" not in next_uses:
                moves[token] = word
                intervals[word].append((first, last))
                break
        else:
            raise ValueError(f"No low scratch home for retained stage address {job}")

    edits, refusal = calendar.rehome(moves)
    if refusal:
        raise ValueError(refusal)
    setup = d5_setup()
    for tick, slots in setup.items():
        assert len(slots) + len(code[tick].get("alu", ())) <= compact.isa.SLOT_LIMITS["alu"]
    physical = compact.physical_producer(
        code,
        calendar,
        original,
        addresses,
        raw,
        edits,
        setup,
        HOME,
        assigned,
        destination=destination,
    )
    if physical["packing_failure"] is not None:
        raise ValueError(physical["packing_failure"])

    report = dict(
        raw_addresses=list(raw),
        address_provision=[(*job, end[job], assigned[job], moves[address_tokens[job]]) for job in provision],
        anchor_alu=setup,
        physical_producer=physical,
        d5_fold_sites=[
            (tick, slot)
            for (tick, engine, slot), owner in owners.items()
            if owner is not None
            and (owner["source_info"] or {}).get("round") == 5
            and engine == "valu"
            and slot[0] == "multiply_add"
            and slot[3] == 137
        ],
    )
    assert len(report["d5_fold_sites"]) == 24

    report["source_issues"] = dict(
        Counter(engine for bundle in code for engine, slots in bundle.items() for _ in slots)
    )
    report["staged_issues"] = dict(
        Counter(engine for bundle in build(code, report) for engine, slots in bundle.items() for _ in slots)
    )
    report["last_original_raw_access"] = max(initial_tree.values())
    report["raw_pointer_scratch"] = [RAW_ADDRESS_HOME, RAW_ADDRESS_HOME + len(raw)]
    report["raw_data_scratch"] = [HOME, RAW_ADDRESS_HOME]
    report["issued_restores"] = {offset: tick for (kind, offset), tick in assigned.items() if kind == "restore"}
    report["staged_store_windows"] = [[*job, *constrained[job], tick] for job, tick in assigned.items()]
    return code, report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    _, report = audit(args.archive)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
