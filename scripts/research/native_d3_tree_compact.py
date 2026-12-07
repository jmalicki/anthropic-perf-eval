"""Audit compact D3/D5/D7 staging against the archived h10/b256/r16 tape."""

import argparse
import hashlib
import heapq
import json
from collections import defaultdict
from pathlib import Path
from random import Random

import problem
from problem import Input, Tree, build_mem_image
from scripts.inspect_schedule import Schedule
from scripts.research.frame_provenance import N, Word, bundle_effect, commit, constant
from scripts.research.parent_field_liveness import Calendar
from upstream.tests import frozen_problem as isa

if not __debug__:
    raise RuntimeError("The compact staging audit requires assertions to be enabled")


KERNEL_SHA = "d282b6b6b705427dfad2ebf1f29a06e04421fc46de2663552d84b884ebb41213"
SSA_SHA = "84b67184f2f5983588e585be863c43c7d9969cec7283f91088943a5c341cf43b"


def read_pinned(path, sha):
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != sha:
        raise ValueError(f"Unexpected archive digest for {path}")
    return json.loads(data)


def stage_destination(word):
    if word < 24:
        return "tree", 7 + word
    if word < 120:
        row, lane = divmod(word - 24, 3)
        return "slab", 4 * row + lane
    row, lane = divmod(word - 120, 3)
    return "slab", 128 + 3 * row + (lane + 1) % 3


def packet_start(round_id, old):
    if round_id in (3, 14):
        return "tree", 7 + old
    if round_id == 5:
        row, remainder = divmod(old - 24, 3)
        assert remainder == 0 and 0 <= row < 32
        return "slab", 4 * row
    assert round_id == 7 and old >= 120 and (old - 120) % 3 == 0
    return "slab", old + 3


def provenance(code, owners, calendar, header):
    raw = build_mem_image(Tree(10, [0] * 2047), Input([0] * 256, [0] * 256, 16))
    if header == 7:
        raw = [16, 2047, 256, 10, 7, 2054, 2310] + [0] * (2047 + 512)
    tree, slab = raw[4:6]
    memory = [constant(v) for v in raw[:header]] + [
        constant(0) if slab <= word < slab + 256 else Word(origin=word) for word in range(header, len(raw))
    ]
    scratch = [constant(0)] * N
    inputs = {}
    input_loads = {}
    finals = {}
    original = {}
    packets = defaultdict(list)
    raw_packs = {}
    tree_reads = {}
    for tick, bundle in enumerate(code):
        for engine in ("load", "store"):
            for slot in bundle.get(engine, []):
                if slot[0] == "const":
                    continue
                key = tick, engine, tuple(slot)
                addresses = scratch[slot[2] if engine == "load" else slot[1]].values
                if addresses is None:
                    raise ValueError(f"Unproved memory address at {key}")
                owner = owners[key]
                source = owner["source_info"] or {}
                phase, round_id = source.get("phase"), source.get("round")
                width = 8 if slot[0] in ("vload", "vstore") else 1
                if phase == "tree_access" and round_id in (3, 5, 7, 14):
                    assert engine == "load" and width == 8
                    packets[round_id].append((key, sorted(a - slab for a in addresses)))
                if engine == "load":
                    for a in addresses:
                        for word in range(a, a + width):
                            if tree + 7 <= word < tree + 31:
                                tree_reads[word - tree] = tick
                    if width == 8 and len(addresses) == 1:
                        [a] = addresses
                        if a - tree in (7, 15, 23):
                            assert memory[a : a + 8] == [Word(origin=i) for i in range(a, a + 8)]
                            raw_packs[a - tree] = key
                if phase not in ("load_data", "store_data") or width != 8:
                    continue
                [addr] = addresses
                if not slab <= addr < slab + 512:
                    continue
                dest = range(addr - slab, addr - slab + 8)
                if engine == "load":
                    assert phase == "load_data" and min(dest) >= 256
                    assert memory[addr : addr + 8] == [Word(origin=i) for i in range(addr, addr + 8)]
                    inputs.update(dict.fromkeys(dest, tick))
                    input_loads[addr - slab] = key
                elif phase == "store_data":
                    finals.update(dict.fromkeys(dest, tick))
                else:
                    assert not set(dest).intersection(original)
                    payload = calendar.effects[key][1][1][1]
                    for word, token in zip(dest, payload, strict=True):
                        original[word] = (key, token)
        effect = bundle_effect(bundle, scratch, memory, tick=tick)
        commit(effect, scratch, memory)
    assert set(inputs) == set(finals) == set(range(256, 512))
    assert set(original) == set(range(504)) and len(set(x[0] for x in original.values())) == 63
    assert len(tree_reads) == 24 and tuple(raw_packs) == (7, 15, 23)
    assert {r: len(sites) for r, sites in packets.items()} == dict.fromkeys((3, 5, 7, 14), 256)
    return inputs, input_loads, finals, original, dict(packets), raw_packs, tree_reads


def observable_words(calendar):
    """Include all store lanes, memory addresses and any possible select arm."""
    edges = {}
    roots = []
    births = {}
    for key, (written, read) in calendar.effects.items():
        _, engine, slot = key
        operands = [tokens for _, tokens in read]
        if engine in ("load", "store") or slot[0] in ("%", "//", "cdiv"):
            roots.extend(token for tokens in operands for token in tokens)
        if engine not in ("load", "store"):
            assert engine in ("alu", "valu", "flow")
            for lane, token in enumerate(written):
                edges[token] = [src[lane if len(src) > 1 else 0] for src in operands]
        for token in written:
            births[token] = key
    observed = set()
    while roots:
        token = roots.pop()
        if token not in observed:
            observed.add(token)
            roots.extend(edges.get(token, ()))
    return observed, births


def store_schedule(jobs, capacity):
    """Assign unit-duration interval jobs to identical issue slots by deadline."""
    future = sorted((release, deadline, job) for job, (release, deadline) in jobs.items())
    ready = []
    assigned = {}
    next_job = 0
    for tick, slots in enumerate(capacity):
        while next_job < len(future) and future[next_job][0] <= tick:
            _, deadline, job = future[next_job]
            heapq.heappush(ready, (deadline, job))
            next_job += 1
        for _ in range(slots):
            if not ready:
                break
            deadline, job = heapq.heappop(ready)
            if tick > deadline:
                return None, {"job": job, "missed_tick": tick, "deadline": deadline}
            assigned[job] = tick
    unfinished = sorted(jobs.keys() - assigned.keys())
    return (None, {"unfinished": unfinished}) if unfinished else (assigned, None)


def anchor_schedule(code, home, *, direct_d5=False):
    """Derive 32 absolute D7 anchors in otherwise idle native ALU slots."""
    extra = defaultdict(list)
    temp = home + 32

    def add(tick, opcode, dest, left, right):
        assert len(code[tick].get("alu", ())) + len(extra[tick]) < isa.SLOT_LIMITS["alu"]
        extra[tick].append([opcode, dest, left, right])

    # Header lanes provide rounds=16, length=256, height=10 and both base
    # pointers. The original tick-zero equality produces scalar one at 9.
    six, step32, half, *delta = range(temp, temp + 11)
    add(1, "-", six, 1, 4)
    add(1, "+", step32, 1, 1)
    add(1, ">>", half, 3, 9)
    for dest, op, left, right in (
        (delta[0], "+", six, six),
        (delta[1], "<<", six, 33),
        (delta[2], "*", six, six),
        (delta[3], "+", step32, 1),
        (delta[4], "*", six, 4),
        (delta[5], "*", six, step32),
        (delta[6], "+", half, 3),
        (delta[7], "-", 3, step32),
    ):
        add(2, op, dest, left, right)
    anchors = {}
    for block, (base, displacement) in enumerate(((6, delta[5]), (7, step32), (6, delta[6]), (7, delta[7]))):
        row = 8 * block + 5
        add(3, "+", home + row, base, displacement)
        anchors[row] = 3
    if direct_d5:
        # Expand 0xAAAAAAB0 from the pre-existing scalar 4097. The original
        # shift/load/flow choices stay fixed; only unused ALU slots are used.
        # Keep these sites ahead of the flexible anchor additions.
        a, b, c, high, repeat, multiplier, product, four = range(home + 47, home + 55)
        for tick, op, dest, left, right in (
            (1, "+", a, 3, 18),
            (2, "+", b, a, 1),
            (3, "*", c, b, 4),
            (4, "<<", high, c, 1),
            (5, "+", repeat, c, high),
            (6, "+", multiplier, repeat, six),
            (7, "*", product, multiplier, home + 43),
            (2, "-", four, 33, six),
            (8, "+", four, 33, 33),
        ):
            add(tick, op, dest, left, right)
    for row in range(32):
        if row in anchors:
            continue
        center = 8 * (row // 8) + 5
        tick = next(t for t in range(4, 14) if len(code[t].get("alu", ())) + len(extra[t]) < isa.SLOT_LIMITS["alu"])
        stride = row - center
        add(tick, "+" if stride > 0 else "-", home + row, home + center, delta[abs(stride) - 1])
        anchors[row] = tick
    for header in (7, 8):
        slab = header + 2047
        values = (16, 2047, 256, 10, header, slab, slab + 256, slab + 512)
        memory = [constant(v) for v in values[:header]] + [
            constant(0) if slab <= i < slab + 256 else Word(origin=i) for i in range(header, slab + 512)
        ]
        scratch = [constant(0)] * N
        for tick, source in enumerate(code[:14]):
            bundle = dict(source)
            bundle["alu"] = [*source.get("alu", ()), *extra.get(tick, ())]
            if direct_d5 and tick == 1:
                bundle["flow"] = [["add_imm", home + 43, 5, 7]]
            commit(bundle_effect(bundle, scratch, memory, tick=tick), scratch, memory)
        for row in range(32):
            assert scratch[home + row].const == slab + 132 + 12 * row
            for x in (0, 1):
                for y in (0, 1):
                    child = 4 * row + 3 - (2 * x + y)
                    start = scratch[home + row].const - 3 * (2 * x + y)
                    assert start + 5 == slab + 128 + 3 * child
                    assert slab <= start and start + 8 <= slab + 512
    return anchors, dict(extra)


def physical_producer(
    code,
    calendar,
    original,
    addresses,
    raw_packs,
    raw_edits,
    anchor_ops,
    home,
    schedule,
    *,
    destination=stage_destination,
    extra_locations=(),
    extra_definitions=None,
    share_store_addresses=False,
    packing_limit=None,
):
    """Check fixed-cycle producer token placements, before any consumer change."""
    stage_keys = {key for key, _ in original.values()}
    prefix = []
    remapped = {}
    for tick, bundle in enumerate(code):
        row = {}
        for engine, slots in bundle.items():
            row[engine] = []
            for index, instr in enumerate(slots):
                key = tick, engine, tuple(instr)
                if key in stage_keys:
                    continue
                replacement = raw_edits.get((tick, engine, index), instr)
                remapped[key] = (tick, engine, tuple(replacement))
                row[engine].append(replacement)
        if tick in anchor_ops:
            row.setdefault("alu", []).extend(anchor_ops[tick])
        prefix.append(row)

    relocated = Calendar(prefix, calendar.scratch_size)
    _, old_births = observable_words(calendar)
    _, births = observable_words(relocated)
    layout = {}
    for word, (_, token) in original.items():
        [new_token] = relocated.effects[remapped[old_births[token]]][0]
        assert not relocated.uses[new_token]
        layout[destination(word)] = new_token
    for tick, slots in anchor_ops.items():
        for slot in slots:
            row = slot[1] - home - 24
            if 0 <= row < 32 and ("slab", 4 * row + 3) in extra_locations:
                [new_token] = relocated.effects[tick, "alu", tuple(slot)][0]
                layout["slab", 4 * row + 3] = new_token

    for cell, key in (extra_definitions or {}).items():
        [token] = relocated.effects[remapped[key]][0]
        layout[cell] = token

    def address_for(kind, start):
        _, (token,) = calendar.effects[addresses[kind, start]][1][0]
        old_birth = old_births[token]
        lane = calendar.effects[old_birth][0].index(token)
        birth = remapped[old_birth]
        return birth[2][1] + lane, relocated.effects[birth][0][lane]

    keep_address_until = {}
    for (kind, start), issue_tick in schedule.items():
        _, token = address_for(kind, start)
        keep_address_until[token] = max(keep_address_until.get(token, 0), issue_tick)
        if share_store_addresses and kind == "restore":
            for payload in relocated.effects[remapped[raw_packs[start]]][0]:
                keep_address_until[payload] = issue_tick
    movable = set(layout.values())
    last_store = max(tick for (kind, _), tick in schedule.items() if kind != "restore")
    if share_store_addresses:
        last_store = max(
            last_store,
            *(site[0] for token in movable for site, _ in relocated.uses[token]),
        )
    occupied = [set() for _ in range(last_store + 1)]
    for bundle in relocated.rows:
        for key, _, _, reads, tokens, writes in bundle:
            for addr, inputs in reads:
                for word, token in enumerate(inputs, addr):
                    if token == 0:
                        for tick in range(min(key[0], last_store) + 1):
                            occupied[tick].add(word)
            if not tokens:
                continue
            [(addr, _)] = writes
            for word, token in enumerate(tokens, addr):
                if token in movable:
                    continue
                end = max((use[0] for use, _ in relocated.uses[token]), default=key[0])
                end = max(end, keep_address_until.get(token, key[0]))
                for tick in range(key[0], min(end, last_store) + 1):
                    occupied[tick].add(word)
    groups = []
    for (kind, start), tick in schedule.items():
        if kind == "restore":
            continue
        tokens = [layout.get((kind, w)) for w in range(start, start + 8)]
        ranges = [
            (
                births[token][0],
                max(
                    tick,
                    keep_address_until.get(token, tick),
                    *(site[0] for site, _ in relocated.uses[token]),
                ),
            )
            if token is not None
            else None
            for token in tokens
        ]
        groups.append((min(r[0] for r in ranges if r is not None), tick, kind, start, tokens, ranges))
    moves = {}
    group_homes = {}
    for first, tick, kind, start, tokens, ranges in sorted(groups):
        # A shared pointer can outlive the staged VSTORE that reads it.
        # Reserve exactly each demanded lane's full interval.
        if share_store_addresses:
            blocked = [set().union(*occupied[span[0] : span[1] + 1]) if span else set() for span in ranges]
        else:
            blocked = [set().union(*occupied[first : tick + 1])] * 8
        base = next(
            (
                addr
                for addr in range((packing_limit if packing_limit is not None else home) - 7)
                if all(addr + lane not in bank for lane, bank in enumerate(blocked))
            ),
            None,
        )
        if base is None:
            return {"packing_failure": [kind, start, first, tick]}
        group_homes[kind, start] = base
        for lane, (token, span) in enumerate(zip(tokens, ranges, strict=True)):
            if token is None:
                continue
            moves[token] = base + lane
            for moment in range(span[0], (span[1] if share_store_addresses else tick) + 1):
                occupied[moment].add(base + lane)
    edits, error = relocated.rehome(moves)
    if error:
        return {"packing_failure": error}
    patches = []
    for tick, bundle in enumerate(prefix):
        for engine, slots in bundle.items():
            for ix, slot in enumerate(slots):
                replacement = edits.get((tick, engine, ix))
                if replacement is not None:
                    patches.append([tick, engine, ix, replacement])
                    slots[ix] = replacement
    stores = []
    for (kind, start), tick in schedule.items():
        addr, address_token = address_for(kind, start)
        addr = moves.get(address_token, addr)
        payload = home + 8 * tuple(raw_packs).index(start) if kind == "restore" else group_homes[kind, start]
        store = ["vstore", addr, payload]
        prefix[tick].setdefault("store", []).append(store)
        assert len(prefix[tick]["store"]) <= isa.SLOT_LIMITS["store"]
        stores.append([kind, start, tick, store])
    # Physical machine token identities survive operand/def relocation. They
    # only change when adding or removing a scratch-writing instruction.
    checked = Calendar(prefix, calendar.scratch_size)
    for kind, start, tick, store in stores:
        _, operands = checked.effects[tick, "store", tuple(store)]
        _, token = address_for(kind, start)
        assert operands[0][1] == (token,)
        expected = (
            relocated.effects[remapped[raw_packs[start]]][0]
            if kind == "restore"
            else [layout.get((kind, w)) for w in range(start, start + 8)]
        )
        assert all(want is None or want == got for want, got in zip(expected, operands[1][1], strict=True))
    return {
        "packing_failure": None,
        "packing_max_scratch_word": max(group_homes.values()) + 7,
        "original_store_removals": sorted(stage_keys),
        "retained_definition_edits": [[*key, slot] for key, slot in sorted(raw_edits.items())],
        "producer_lane_edits_on_staged_prefix": patches,
        "store_inserts": stores,
    }


def assemble_producer(code, report):
    """Apply token-checked staging and restoration edits to the original tape."""
    physical = report["physical_producer"]
    if physical["packing_failure"] is not None:
        raise ValueError(f"Producer packing failed: {physical['packing_failure']}")
    removals = {(tick, engine, tuple(slot)) for tick, engine, slot in physical["original_store_removals"]}
    retain = {(tick, engine, index): slot for tick, engine, index, slot in physical["retained_definition_edits"]}
    packed = {
        (tick, engine, index): slot for tick, engine, index, slot in physical["producer_lane_edits_on_staged_prefix"]
    }
    anchors = {int(tick): slots for tick, slots in report["anchor_alu"].items()}
    assembled = []
    for tick, bundle in enumerate(code):
        row = {
            engine: [
                list(retain.get((tick, engine, index), slot))
                for index, slot in enumerate(slots)
                if (tick, engine, tuple(slot)) not in removals
            ]
            for engine, slots in bundle.items()
        }
        if tick in anchors:
            row.setdefault("alu", []).extend(list(slot) for slot in anchors[tick])
        for engine, slots in row.items():
            for index, slot in enumerate(slots):
                slots[index] = list(packed.get((tick, engine, index), slot))
        assembled.append(row)
    for _, _, tick, store in physical["store_inserts"]:
        assembled[tick].setdefault("store", []).append(list(store))
    return assembled


def build_producer(code, report):
    """Apply producer and D3/D14 address edits to the exact original tape."""
    assembled = assemble_producer(code, report)
    apply_d3_route(assembled, report["retained_address_scratch"][0])
    if report.get("direct_d5"):
        apply_direct_d5(assembled, report["anchor_scratch"][0], report["direct_d5_fold_sites"])
    return assembled


def apply_d3_route(code, tree_plus_7):
    """Route shared R3/R14 packet addresses through the held tree pointer."""
    seed = ["+", 242, 6, 173]
    index = code[6]["alu"].index(seed)
    code[6]["alu"][index] = ["+", 242, tree_plus_7, 173]


def apply_direct_d5(code, anchor_home, fold_sites):
    """Retarget the shared R5 biases and multiplier after direct-prefix placement."""

    def replace(tick, engine, old, new):
        index = code[tick][engine].index(old)
        code[tick][engine][index] = new

    replace(9, "alu", ["*", 332, 6, 259], ["-", 332, anchor_home + 53, 6])
    for dest, old, displacement in (
        (369, 329, anchor_home + 35),
        (370, 333, anchor_home + 54),
        (417, 331, 633),
        (449, 330, 0),
    ):
        replace(11, "alu", ["-", dest, old, 332], ["-", dest, displacement, 332])
    replace(11, "flow", ["add_imm", 489, 0, 4], ["add_imm", 489, 0, 0xAAAAAAB0])
    negative4 = anchor_home + 55
    assert len(code[3]["valu"]) < isa.SLOT_LIMITS["valu"]
    code[3]["valu"].append(["vbroadcast", negative4, anchor_home + 54])
    for tick, slot in fold_sites:
        replace(tick, "valu", list(slot), [*slot[:3], negative4, slot[4]])


def verify_d3_prefix(original, staged, report):
    """Prove redirected pointer origins and D3 payloads before either packet table is read."""
    for header in (7, 8):
        slab = header + 2047
        values = (16, 2047, 256, 10, header, slab, slab + 256, slab + 512)
        entry = [constant(v) for v in values[:header]] + [
            constant(0) if slab <= word < slab + 256 else Word(origin=word) for word in range(header, slab + 512)
        ]
        memories = [list(entry), list(entry)]
        scratches = [[constant(0)] * N for _ in range(2)]
        for cycle in range(38):
            for code, scratch, memory in zip((original, staged), scratches, memories, strict=True):
                effect = bundle_effect(code[cycle], scratch, memory, tick=cycle)
                commit(effect, scratch, memory)
            if cycle in (7, 9, 10):
                for addr, old in {7: ((233, 21),), 9: ((241, 15), (257, 9)), 10: ((321, 3),)}[cycle]:
                    assert scratches[0][addr : addr + 8] == [constant(slab + old)] * 8
                    assert scratches[1][addr : addr + 8] == [constant(header + old + 7)] * 8
        assert memories[0][slab : slab + 24] == memories[1][header + 7 : header + 31]
        raw = report["raw_restore_scratch"][0]
        assert scratches[1][raw : raw + 24] == entry[header + 7 : header + 31]


def verify_direct_d5_addresses(original, staged, owners):
    """Check the three direct routes with fixed original logical load results."""
    for head in (7, 8):
        slab = head + 2047
        header = (16, 2047, 256, 10, head, slab, slab + 256, slab + 512)
        memory = [constant(x) for x in header[:head]] + [
            constant(0) if slab <= i < slab + 256 else Word(origin=i) for i in range(head, slab + 512)
        ]
        scratch = [constant(0)] * N
        modified = list(scratch)
        count = defaultdict(int)
        for tick, (source, change) in enumerate(zip(original, staged, strict=True)):
            effect = bundle_effect(source, scratch, memory, tick=tick)
            loads = zip(source.get("load", ()), change.get("load", ()), strict=True)
            next_words = {}
            for old, new in loads:
                assert old[0] == new[0]
                if old[0] == "vload":
                    phase = owners[tick, "load", tuple(old)]["source_info"] or {}
                    r = phase.get("round")
                    if r in (3, 5, 14):
                        source_starts = scratch[old[2]].values
                        target_starts = modified[new[2]].values
                        expected = {
                            (slab if space == "slab" else head) + base
                            for word in source_starts
                            for space, base in [packet_start(r, word - slab)]
                        }
                        assert expected == target_starts, (head, tick, r, target_starts, expected)
                        count[r] += 1
                for lane in range(8 if old[0] == "vload" else 1):
                    next_words[new[1] + lane] = effect.scratch_writes[old[1] + lane]
            arithmetic = {key: slots for key, slots in change.items() if key in ("flow", "alu", "valu")}
            numeric = bundle_effect(arithmetic, modified, memory, tick=tick)
            assert not next_words.keys() & numeric.scratch_writes.keys()
            for addr, value in next_words.items():
                modified[addr] = value
            for addr, value in numeric.scratch_writes.items():
                modified[addr] = value
            commit(effect, scratch, memory)
        assert dict(count) == {3: 256, 5: 256, 14: 256}


def verify_tail_read_witness(code):
    """Show that the first native R7 tick can really request the last row."""
    seed = 67
    starts_by_header = {}
    for abi in (isa, problem):
        rng = Random(seed)
        tree = abi.Tree(10, [rng.randint(0, 2**30 - 1) for _ in range(2047)])
        inputs = abi.Input([0] * 256, [rng.randint(0, 2**30 - 1) for _ in range(256)], 16)
        memory = abi.build_mem_image(tree, inputs)
        machine = abi.Machine(memory, code, abi.DebugInfo({}))
        [core] = machine.cores
        for bundle in code[:104]:
            machine.step(bundle, core)
        starts = [core.scratch[slot[2]] - memory[5] for slot in code[104]["load"]]
        assert starts == [426, 501]
        assert packet_start(7, starts[1]) == ("slab", 504)
        starts_by_header[memory[4]] = starts
    return {"seed": seed, "tick": 104, "original_starts_by_header": starts_by_header}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--direct-d5", action="store_true")
    args = parser.parse_args()
    code = read_pinned(args.archive / "native.kernel.json", KERNEL_SHA)["instrs"]
    ssa = Schedule(read_pinned(args.archive / "native.ssa.json", SSA_SHA))
    owners = {}
    for i, op in enumerate(ssa.lowered):
        key = op["cycle"], op["engine"], (op["slot"][0], *map(int, op["slot"][1:]))
        sid, _ = ssa.owner[i]
        owners[key] = ssa.ssa[sid] if sid is not None else None
    calendar = Calendar(code)
    result = provenance(code, owners, calendar, 7)
    assert provenance(code, owners, calendar, 8) == result
    inputs, input_loads, finals, original, packets, raw_packs, tree_reads = result
    observed, births = observable_words(calendar)
    demands = defaultdict(list)
    whole = defaultdict(list)
    packet_report = {}
    for r, sites in sorted(packets.items()):
        consumed = range(5, 8) if r == 7 else range(4 if r == 5 else 3)
        padding = set(range(3, 8))
        physically_used = 0
        observable = 0
        observed_sites = []
        ranges = set()
        for key, starts in sites:
            tick = key[0]
            old_output = calendar.effects[key][0]
            if any(calendar.uses[old_output[lane]] for lane in padding):
                physically_used += 1
            if any(old_output[lane] in observed for lane in padding):
                observable += 1
                observed_sites.append(owners[key]["id"])
            for start in starts:
                space, base = packet_start(r, start)
                for lane in range(8):
                    address = (space, base + lane)
                    whole[address].append(tick)
                    ranges.add(base + lane)
                    if lane in consumed:
                        demands[address].append(tick)
        packet_report[r] = dict(
            first=min(k[0] for k, _ in sites),
            last=max(k[0] for k, _ in sites),
            reads=len(sites),
            span=[min(ranges), max(ranges) + 1],
            used_padding_packets=physically_used,
            observable_padding_packets=observable,
            observable_sites=observed_sites,
        )

    release = {}
    lane_report = []
    for word, (store, token) in sorted(original.items()):
        producer = births[token]
        assert producer[1] == "alu" and producer[2][0] == "^"
        destination = stage_destination(word)
        release[destination] = producer[0] + 1
        lane_report.append([word, destination, owners[store]["id"], store[0], owners[producer]["id"], producer[0]])
    groups = [("tree", i) for i in (7, 15, 23)] + [("slab", i) for i in range(0, 512, 8)]
    fixed = [len(b.get("store", ())) for b in code]
    for key in {item[0] for item in original.values()}:
        fixed[key[0]] -= 1
    capacity = [isa.SLOT_LIMITS["store"] - count for count in fixed]
    all_fixed_writes_avoid_reads = [word for word, tick in finals.items() if max(whole["slab", word]) >= tick]
    assert not all_fixed_writes_avoid_reads
    home = calendar.free_block(23, len(code) - 1, 24)
    assert home is not None
    retarget = {
        token: home + 8 * pack + lane
        for pack, key in enumerate(raw_packs.values())
        for lane, token in enumerate(calendar.effects[key][0])
    }

    last_tree_record_read = max(t for word in range(7, 31) for t in demands["tree", word])
    address_source = {("slab", w): original[w][0] for w in range(0, 504, 8)}
    address_source["slab", 504] = input_loads[504]
    for w, key in raw_packs.items():
        address_source["tree", w] = address_source["restore", w] = key
    address_lifetime = {}
    for job, key in address_source.items():
        address, (token,) = calendar.effects[key][1][0]
        birth = births[token][0]
        expire = next(
            (tick for tick in range(birth + 1, len(code)) if "W" in calendar.events[tick].get(address, set())),
            len(code) - 1,
        )
        address_lifetime[job] = (address, birth + 1, expire)
    keep_addresses = (*raw_packs.values(), address_source["slab", 320])
    for index, key in enumerate(keep_addresses):
        _, (token,) = calendar.effects[key][1][0]
        retarget[token] = home + 67 + index
    assert not any(set(row).intersection(range(home + 24, home + 71)) for row in calendar.events)
    edits, error = calendar.rehome(retarget)
    assert error is None
    report = dict(
        tape_sha=KERNEL_SHA,
        ssa_sha=SSA_SHA,
        cycles=len(code),
        headers=[7, 8],
        input_values_read_ticks=[min(inputs.values()), max(inputs.values())],
        output_values_write_ticks=[min(finals.values()), max(finals.values())],
        packet_rounds=packet_report,
        safe_final_values_overwrites=len(finals),
        raw_packs=[[i, key[0], owners[key]["id"], key[2][1]] for i, key in raw_packs.items()],
        latest_raw_tree_read=max(tree_reads.values()),
        raw_restore_scratch=[home, home + 24],
        raw_restore_retarget_slots=len(edits),
        retained_address_scratch=[home + 67, home + 71],
        last_d3_record_read=last_tree_record_read,
        lanes=lane_report,
        arms={},
    )
    report["direct_d5"] = args.direct_d5
    if args.direct_d5:
        assert not any(set(row).intersection(range(home + 71, home + 87)) for row in calendar.events)
        report["direct_d5_fold_sites"] = [
            [tick, slot]
            for (tick, engine, slot), owner in owners.items()
            if owner is not None
            and (owner["source_info"] or {}).get("round") == 5
            and engine == "valu"
            and slot[0] == "multiply_add"
            and slot[3] == 137
        ]
        assert len(report["direct_d5_fold_sites"]) == 24
    anchors, anchor_ops = anchor_schedule(code, home + 24, direct_d5=args.direct_d5)
    report["anchor_alu"] = anchor_ops
    report["anchor_scratch"] = [home + 24, home + 67]
    for strict in (0, 1):
        for include_padding in (False, True):
            reads = whole if include_padding else demands
            jobs = {}
            for space, start in groups:
                cells = [(space, w) for w in range(start, start + 8)]
                ready = max(release[cell] if cell in release else anchors[(cell[1] - 3) // 4] + 1 for cell in cells)
                if space == "tree":
                    ready = max(ready, *(tree_reads[cell[1]] + strict for cell in cells))
                else:
                    ready = max(ready, *(inputs.get(cell[1], -1) + strict for cell in cells))
                _, addr_ready, addr_expire = address_lifetime[space, start]
                ready = max(ready, addr_ready)
                deadline = min(t for cell in cells for t in reads[cell]) - 1
                jobs[space, start] = (
                    ready,
                    min(deadline, addr_expire) if space == "slab" and start != 320 else deadline,
                )
            for start in raw_packs:
                jobs["restore", start] = last_tree_record_read + 1, len(code) - 1
            scheduled, miss = store_schedule(jobs, capacity)
            tag = f"{strict}_war_{'whole' if include_padding else 'fields'}"
            report["arms"][tag] = dict(
                miss=miss,
                jobs=[
                    [space, word, *window, scheduled.get((space, word)) if scheduled else None]
                    for (space, word), window in jobs.items()
                ],
            )
            if not strict and include_padding and scheduled is not None:
                report["physical_producer"] = physical_producer(
                    code,
                    calendar,
                    original,
                    address_source,
                    raw_packs,
                    edits,
                    anchor_ops,
                    home,
                    scheduled,
                    extra_locations={("slab", 4 * row + 3) for row in range(32)},
                )
    staged = build_producer(code, report)
    verify_d3_prefix(code, staged, report)
    report["d3_prefix_both_abis"] = "passed"
    report["tail_read_witness"] = verify_tail_read_witness(code)
    if args.direct_d5:
        verify_direct_d5_addresses(code, staged, owners)
        report["direct_d5_both_abis_fixed_loads"] = "passed"
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
