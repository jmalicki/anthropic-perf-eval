"""Assemble a seven-field D5 stage from the native archive."""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path

from scripts.research import native_d3_tree_compact as base

RAW_HOME = 1302
WIDTH = 2048
POINTER_HOME = 1664
FIRST = 47
SECOND = 271
TABLES = ((7, 23), (31, 47), (FIRST, FIRST + 112), (SECOND, SECOND + 112))
BANK = (159, 175)
HELPERS = range(1826, 1836)
STEP4, STEP8, STEP32, STEP64, STEP128, C5, M, C7, C14, C21 = HELPERS
C24, NEG7, PROD = 1836, 1837, 1838
V4, V5, VNEG7 = 1840, 1848, 1856


def d3_start(row):
    return 7 + 3 * row + (12 if row >= 4 else 0)


def d5_start(row):
    return FIRST + 7 * row + (SECOND - FIRST - 112 if row >= 16 else 0)


def destination(word, aligned=False, d3_start=d3_start, d5_start=d5_start):
    if word < 24:
        row, lane = divmod(word, 3)
        return "tree", d3_start(row) + lane
    if word < 120:
        row, lane = divmod(word - 24, 3)
        return "tree", d5_start(row) + lane
    row, lane = divmod(word - 120, 3)
    return "slab", 4 * row + (lane + 1) % 3 + int(aligned)


def packet_start(round_id, old, aligned=False, d3_start=d3_start, d5_start=d5_start):
    if round_id in (3, 14):
        return "tree", d3_start(old // 3)
    if round_id == 5:
        return "tree", d5_start((old - 24) // 3)
    return "slab", 4 * ((old - 120) // 3) - 5 + int(aligned)


def pointer_prefix():
    """Produce every absolute D7 record address before any D5 store."""
    rows = [
        {
            "load": [["const", STEP4, 4], ["const", C5, 5]],
            "flow": [["add_imm", POINTER_HOME, 6, -5]],
            "alu": [["+", STEP32, 1, 1], [">>", STEP128, 3, 9]],
        },
        {
            "load": [["const", M, 0xAAAAAAB4], ["const", NEG7, -7]],
            "alu": [["+", STEP8, STEP4, STEP4], ["+", STEP64, STEP32, STEP32]],
            "valu": [["vbroadcast", V4, STEP4], ["vbroadcast", V5, C5]],
        },
    ]
    for exponent, delta in enumerate((STEP4, STEP8, 1, STEP32, STEP64, STEP128, 3)):
        count = 1 << exponent
        for first in range(0, count, 12):
            rows.append(
                {
                    "alu": [
                        ["+", POINTER_HOME + i + count, POINTER_HOME + i, delta]
                        for i in range(first, min(count, first + 12))
                    ]
                }
            )
    rows[2]["load"] = [["const", C7, 7], ["const", C14, 14]]
    rows[2]["valu"] = [["vbroadcast", VNEG7, NEG7]]
    rows[2]["alu"].append(["+", C24, 1, STEP8])
    rows[3]["load"] = [["const", C21, 21]]
    return rows


def aligned_bootstrap():
    """Prepare the scalar/VALU constants shared with the two-band D3/D5 route."""
    return [
        {"load": [["const", STEP4, 4], ["const", C5, 5]]},
        {
            "load": [["const", M, 0xAAAAAAB4], ["const", NEG7, -7]],
            "alu": [["+", STEP8, STEP4, STEP4]],
            "valu": [["vbroadcast", V4, STEP4], ["vbroadcast", V5, C5]],
        },
        {
            "load": [["const", C7, 7], ["const", C14, 14]],
            "alu": [["+", C24, 1, STEP8]],
            "valu": [["vbroadcast", VNEG7, NEG7]],
        },
        {"load": [["const", C21, 21]]},
    ]


def assemble_epochs(original, inject):
    epochs, tape = [], []
    for t, bundle in enumerate(original):
        epochs.append(len(tape))
        tape.append(bundle)
        tape.extend(inject.get(t, ()))
    return epochs, tape


def pointer_fields(tape, epochs, inject, shared, d5_start=d5_start, pointer_home=POINTER_HOME):
    result = {}
    for after, rows in inject.items():
        for tick in range(epochs[after] + 1, epochs[after] + len(rows) + 1):
            for engine, slots in tape[tick].items():
                for slot in slots:
                    idx = slot[1] - pointer_home
                    if 0 <= idx < 128:
                        row, inverse_q = divmod(idx, 4)
                        result["tree", d5_start(row) + 6 - inverse_q] = tick, engine, tuple(slot)
    for k, birth in shared.items():
        row, inverse_q = divmod(2 * k + 1, 4)
        result["tree", d5_start(row) + 6 - inverse_q] = epochs[birth[0]], *birth[1:]
    assert len(result) == 128
    return result


def scan_raw(code, header, offsets):
    slab = header + 2047
    words = (16, 2047, 256, 10, header, slab, slab + 256, slab + 512)
    memory = [base.constant(v) for v in words[:header]] + [
        base.constant(0) if slab <= i < slab + 256 else base.Word(origin=i) for i in range(header, slab + 512)
    ]
    scratch = [base.constant(0)] * base.N
    packed = {}
    last_reads = {}
    protected = {word for start in offsets for word in range(start, start + 8)}
    for tick, bundle in enumerate(code):
        effects = base.bundle_effect(bundle, scratch, memory, tick=tick)
        for word in effects.reads:
            if word - header in protected:
                last_reads[word - header] = tick
        for slot in bundle.get("load", ()):
            if slot[0] != "vload":
                continue
            origin = scratch[slot[2]].const
            if origin is None or origin - header not in offsets:
                continue
            assert origin - header not in packed
            assert all(effects.scratch_writes[slot[1] + lane] == base.Word(origin=origin + lane) for lane in range(8))
            packed[origin - header] = tick, "load", tuple(slot)
        base.commit(effects, scratch, memory)
    assert set(packed) == offsets and set(last_reads) == protected
    return dict(sorted(packed.items())), last_reads


def place_addresses(calendar, births, addresses, windows, capacity, raw, *, shared=()):
    tokens = {job: calendar.effects[key][1][0][1][0] for job, key in addresses.items()}
    moves = {
        token: RAW_HOME + 8 * index + lane
        for index, key in enumerate(raw.values())
        for lane, token in enumerate(calendar.effects[key][0])
    }
    raw_address_home = RAW_HOME + 8 * len(raw)
    raw_ptrs = {offset: raw_address_home + i for i, offset in enumerate(raw)}
    moves.update({tokens["restore", offset]: raw_ptrs[offset] for offset in raw})
    expires = {}
    for job, key in addresses.items():
        addr, (v,) = calendar.effects[key][1][0]
        first = births[v][0]
        expires[job] = next(
            (t for t in range(first + 1, len(capacity)) if "W" in calendar.events[t].get(addr, set())),
            len(capacity) - 1,
        )
        release, deadline = windows[job]
        windows[job] = max(release, first + 1), deadline
    extended = []
    while True:
        constrained = {
            job: (r, min(d, expires[job]) if tokens[job] not in moves and tokens[job] not in shared else d)
            for job, (r, d) in windows.items()
        }
        solution, refusal = base.store_schedule(constrained, capacity)
        if refusal is None:
            break
        job = tuple(refusal["job"])
        if job[0] != "slab" or expires[job] >= windows[job][1]:
            raise ValueError(refusal)
        extended.append(job)
        moves[tokens[job]] = 0
    intervals = defaultdict(list)
    for job in extended:
        token = tokens[job]
        first = births[token][0]
        last = max(solution[job], *(key[0] for key, _ in calendar.uses[token]))
        busy = set().union(*(row for row in calendar.events[first : last + 1]))
        for word in range(RAW_HOME):
            if word in busy or any(a <= last and first <= b for a, b in intervals[word]):
                continue
            next_use = next((event[word] for event in calendar.events[last + 1 :] if word in event), set())
            if "R" not in next_use:
                moves[token] = word
                intervals[word].append((first, last))
                break
        else:
            raise ValueError(f"No free existing scratch word for retained store address {job}")
    edits, refusal = calendar.rehome(moves)
    if refusal:
        raise ValueError(refusal)
    return solution, edits, raw_ptrs, extended


def route_d3_d5(code, raw_pointers, folds):
    def replace(tick, engine, old, new):
        index = code[tick][engine].index(old)
        code[tick][engine][index] = new

    replace(5, "load", ["const", 173, 21], ["const", 173, 33])
    base.apply_d3_route(code, raw_pointers[7])
    replace(7, "alu", ["-", 258, 242, 196], ["-", 258, 242, C24])
    replace(7, "flow", ["add_imm", 243, 0, 18], ["add_imm", 243, 0, 30])
    for tick, out, bit in ((27, 201, 593), (33, 297, 361)):
        replace(tick, "flow", ["vselect", out, bit, 57, 33], ["vselect", out, bit, V5, V4])
    code[8]["alu"].append(["*", PROD, M, raw_pointers[7]])
    replace(9, "alu", ["*", 332, 6, 259], ["-", 332, PROD, raw_pointers[FIRST]])
    for out, old, delta in ((369, 329, C21), (370, 333, C7), (417, 331, C14), (449, 330, 0)):
        replace(11, "alu", ["-", out, old, 332], ["-", out, delta, 332])
    replace(20, "valu", ["vbroadcast", 505, 489], ["vbroadcast", 505, M])
    for tick, slot in folds:
        replace(tick, "valu", list(slot), [*slot[:3], VNEG7, slot[4]])


def build(archive, *, aligned=False, temporal=None):
    if temporal and not aligned:
        raise ValueError("temporal geometry requires aligned pointer fields")
    tables, bank = (temporal.tables, temporal.bank) if temporal else (TABLES, BANK)
    d3, d5 = (temporal.layout.d3.__getitem__, temporal.layout.d5.__getitem__) if temporal else (d3_start, d5_start)
    pointer_home = temporal.pointer_home if temporal else POINTER_HOME
    original = base.read_pinned(archive / "native.kernel.json", base.KERNEL_SHA)["instrs"]
    export = base.read_pinned(archive / "native.ssa.json", base.SSA_SHA)
    ssa = base.Schedule(export)
    owners = {}
    for i, op in enumerate(ssa.lowered):
        key = op["cycle"], op["engine"], (op["slot"][0], *map(int, op["slot"][1:]))
        sid, _ = ssa.owner[i]
        owners[key] = ssa.ssa[sid] if sid is not None else None
    if temporal:
        original, owners = temporal.exchange(original, owners)
    calendar = base.Calendar(original)
    census = base.provenance(original, owners, calendar, 7)
    assert base.provenance(original, owners, calendar, 8) == census
    entry, entry_loads, finals, raw_stage, packets, _, _ = census
    offsets = {start for lo, hi in (*tables, bank) for start in range(lo, hi, 8)}
    raw, last = scan_raw(original, 7, offsets)
    assert scan_raw(original, 8, offsets) == (raw, last)

    shared = {}
    original_slots = {}
    logical = original
    if aligned:
        _, original_births = base.observable_words(calendar)
        retain = {}
        for k in range(64):
            word = 8 * k
            issue = raw_stage[word][0] if word < 504 else entry_loads[word]
            _, (token,) = calendar.effects[issue][1][0]
            birth = original_births[token]
            assert len(calendar.effects[birth][0]) == 1
            shared[k] = birth
            retain[token] = 1880 + k
        # The native allocator reuses original physical homes between births.
        # Extend the logical versions before adding any late midpoint reads.
        logical_calendar = base.Calendar(original, WIDTH)
        edits, refusal = logical_calendar.rehome(retain)
        if refusal:
            raise ValueError(refusal)
        logical = []
        for tick, bundle in enumerate(original):
            row = {}
            for engine, slots in bundle.items():
                row[engine] = []
                for index, slot in enumerate(slots):
                    replacement = edits.get((tick, engine, index), slot)
                    row[engine].append(replacement)
                    original_slots[tick, engine, tuple(slot)] = tick, engine, tuple(replacement)
            logical.append(row)
        shared = {k: original_slots[birth] for k, birth in shared.items()}
        latest = max(birth[0] for birth in shared.values())
        assert latest == 54
        mids = [
            {"alu": [["-", pointer_home + 2 * k, shared[k][2][1], STEP4] for k in range(first, min(first + 12, 64))]}
            for first in range(0, 64, 12)
        ]
        injections = {0: aligned_bootstrap(), latest: mids}
    else:
        injections = {0: pointer_prefix()}
    epochs, taped = assemble_epochs(logical, injections)
    shift = len(taped) - len(original)

    def shifted(key):
        tick, engine, slot = original_slots.get(key, key)
        return epochs[tick], engine, slot

    raw = {word: shifted(key) for word, key in raw.items()}
    calendar = base.Calendar(taped, WIDTH)
    _, births = base.observable_words(calendar)
    addresses = {("slab", word): shifted(raw_stage[word][0]) for word in range(0, 504, 8)}
    addresses["slab", 504] = shifted(entry_loads[504])
    stage = {}
    for word, (site, _) in raw_stage.items():
        # Original VSTORE lane order identifies the existing XOR definition.
        token = calendar.effects[shifted(site)][1][1][1][word % 8]
        stage[word] = shifted(site), token
    fields = pointer_fields(taped, epochs, injections, shared, d5, pointer_home)
    shared_tokens = {calendar.effects[shifted(key)][0][0] for key in shared.values()}

    demand = defaultdict(list)
    for round_id, sites in packets.items():
        width = 7 if round_id == 5 else 3
        for key, options in sites:
            for old in options:
                region, start = packet_start(round_id, old, aligned, d3, d5)
                for lane in range(5, 8) if round_id == 7 else range(width):
                    demand[region, start + lane].append(epochs[key[0]])
    assert all(max(demand["slab", w], default=-1) < epochs[tick] for w, tick in finals.items())
    cells = {destination(w, aligned, d3, d5): births[token][0] + 1 for w, (_, token) in stage.items()}
    cells.update({cell: key[0] + 1 for cell, key in fields.items()})
    capacity = [base.isa.SLOT_LIMITS["store"] - len(bundle.get("store", ())) for bundle in taped]
    for key in {site for site, _ in stage.values()}:
        capacity[key[0]] += 1
    windows = {}
    for region, offset in [("tree", w) for lo, hi in tables for w in range(lo, hi, 8)] + [
        ("slab", w) for w in range(0, 512, 8)
    ]:
        if region == "tree":
            addresses["tree", offset] = raw[offset]
        source = last if region == "tree" else entry
        pack = range(offset, offset + 8)
        release = max(cells.get((region, word), 0) for word in pack)
        deadline = min(t for word in pack for t in demand[region, word]) - 1
        windows[region, offset] = (
            max(release, *(epochs[source[word]] if word in source else 0 for word in pack)),
            deadline,
        )
    for offset, key in raw.items():
        addresses["restore", offset] = key
        release = max((t + 1 for word in range(offset, offset + 8) for t in demand["tree", word]), default=epochs[860])
        windows["restore", offset] = release, len(taped) - 1

    if temporal:
        temporal.later_pass(windows, epochs, demand)
    solution, raw_edits, raw_pointers, extended = place_addresses(
        calendar, births, addresses, windows, capacity, raw, shared=shared_tokens
    )
    physical = base.physical_producer(
        taped,
        calendar,
        stage,
        addresses,
        raw,
        raw_edits,
        {},
        RAW_HOME,
        solution,
        destination=lambda w: destination(w, aligned, d3, d5),
        extra_definitions=fields,
        share_store_addresses=aligned,
        packing_limit=HELPERS.start if aligned else None,
    )
    if physical["packing_failure"] is not None:
        raise ValueError(physical["packing_failure"])
    assembled = base.assemble_producer(taped, {"anchor_alu": {}, "physical_producer": physical})
    body = [assembled[i] for i in epochs]
    folds = [
        (tick, slot)
        for (tick, engine, slot), owner in owners.items()
        if owner is not None
        and (owner["source_info"] or {}).get("round") == 5
        and engine == "valu"
        and slot[0] == "multiply_add"
        and slot[3] == 137
    ]
    assert len(folds) == 24
    if temporal is None:
        route_d3_d5(body, raw_pointers, folds)
    shifted_injections = {
        tick: assembled[epochs[tick] + 1 : epochs[tick] + 1 + len(rows)] for tick, rows in injections.items()
    }
    if temporal:
        temporal.early_pass(body, shifted_injections, physical, solution)
    prefix = [bundle for rows in shifted_injections.values() for bundle in rows]
    assert all(
        len(slots) <= base.isa.SLOT_LIMITS[engine] for bundle in [*body, *prefix] for engine, slots in bundle.items()
    )
    report = {
        "source_words": WIDTH,
        "prefix_bundles": shift,
        "prefix_issues": dict(Counter(engine for bundle in prefix for engine, slots in bundle.items() for _ in slots)),
        "stores": [(kind, offset, tick - shift) for (kind, offset), tick in solution.items()],
        "last_raw_read_by_region": [[lo, hi, max(last[w] for w in range(lo, hi))] for lo, hi in (*tables, bank)],
        "extended_slab_pointers": len(extended),
        "packed_max_word": physical["packing_max_scratch_word"],
    }
    if temporal:
        report["bank_pointers"] = {k: raw_pointers[k] for k in (bank[0], bank[0] + 8)}
    if aligned:
        report["shared_slab_bases"] = len(shared)
        return original, export, body, shifted_injections, report
    return original, export, body, prefix, report


def verify_prefix(archive, *, aligned=False):
    """Run original and recolored producers up to the first R7 gather."""
    from random import Random

    import problem

    from scripts.research.scratch_repack import repack

    original, export, body, extra, _ = build(archive, aligned=aligned)
    injections = extra if aligned else {0: extra}
    epochs, complete = assemble_epochs(body, injections)
    packed, certificate = repack(complete, source_words=WIDTH)
    schedule = base.Schedule(export)
    round_at = {}
    for i, op in enumerate(schedule.lowered):
        sid, _ = schedule.owner[i]
        if sid is not None and op["engine"] == "load":
            source = schedule.ssa[sid]["source_info"] or {}
            key = op["cycle"], (op["slot"][0], *map(int, op["slot"][1:]))
            round_at[key] = source.get("round")
    samples = []
    for model in (base.isa, problem):
        for seed in (0, 67, 123, 9241):
            random = Random(seed)
            tree = model.Tree(10, [random.randint(0, 2**30 - 1) for _ in range(2047)])
            data = model.Input([0] * 256, [random.randint(0, 2**30 - 1) for _ in range(256)], 16)
            memory = model.build_mem_image(tree, data)
            original_machine = model.Machine(memory, original, model.DebugInfo({}))
            staged_machine = model.Machine(memory, packed, model.DebugInfo({}))
            [old_core] = original_machine.cores
            [new_core] = staged_machine.cores
            original_machine.step(original[0], old_core)
            for bundle in packed[: epochs[1]]:
                staged_machine.step(bundle, new_core)
            tested = Counter()
            for tick in range(1, 104):
                if tick == 38:
                    for row in range(8):
                        old_start = memory[5] + 3 * row
                        new_start = memory[4] + d3_start(row)
                        assert (
                            staged_machine.mem[new_start : new_start + 3]
                            == original_machine.mem[old_start : old_start + 3]
                        )
                if tick == 71:
                    for row in range(32):
                        old_start = memory[5] + 24 + 3 * row
                        new_start = memory[4] + d5_start(row)
                        assert (
                            staged_machine.mem[new_start : new_start + 3]
                            == original_machine.mem[old_start : old_start + 3]
                        )
                        want = [memory[5] + 16 * row + 7 + int(aligned) - 4 * q for q in range(4)]
                        got = staged_machine.mem[new_start + 3 : new_start + 7]
                        assert got == want, (memory[4], seed, row, got, want)

                previous, changed = original[tick], packed[epochs[tick]]
                for old, new in zip(previous.get("load", ()), changed.get("load", ()), strict=True):
                    phase = round_at[tick, tuple(old)]
                    if old[0] != "vload" or phase not in (3, 5):
                        continue
                    address = old_core.scratch[old[2]]
                    _, offset = packet_start(phase, address - memory[5])
                    target = memory[4] + offset
                    if new_core.scratch[new[2]] != target:
                        raise ValueError(f"Incorrect D{phase} address on seed {seed} at {tick}")
                    if phase == 5:
                        row = (address - memory[5] - 24) // 3
                        assert staged_machine.mem[target : target + 3] == original_machine.mem[address : address + 3]
                        assert staged_machine.mem[target + 3 : target + 7] == [
                            memory[5] + 16 * row + 7 + int(aligned) - 4 * q for q in range(4)
                        ]
                    tested[phase] += 1
                original_machine.step(previous, old_core)
                for staged in packed[epochs[tick] : epochs[tick + 1]]:
                    staged_machine.step(staged, new_core)
            for row in range(128):
                old_start = memory[5] + 120 + 3 * row
                new_start = memory[5] + 4 * row + int(aligned)
                left, right, root = original_machine.mem[old_start : old_start + 3]
                assert staged_machine.mem[new_start : new_start + 3] == [root, left, right]
            assert tested == {3: 56, 5: 32}
            samples.append({"header": memory[4], "seed": seed, "checked_loads": dict(tested)})
    return {"scratch": certificate, "samples": samples}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--verify-prefix", action="store_true")
    parser.add_argument("--aligned", action="store_true")
    args = parser.parse_args()
    if args.verify_prefix:
        receipt = verify_prefix(args.archive, aligned=args.aligned)
    else:
        _, _, _, _, receipt = build(args.archive, aligned=args.aligned)
    print(json.dumps(receipt, indent=2))


if __name__ == "__main__":
    main()
