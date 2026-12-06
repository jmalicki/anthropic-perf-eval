"""Physically relocate the native D7 table into a reversible protected lease."""

from collections import Counter, defaultdict
from hashlib import sha256
import json
import random

from retain import rebuild_components, scratch_sources
from scripts.research.frozen_region import straight_line_slot_effects
from scripts.research.frame_provenance import Word, bundle_effect, commit, constant
from scripts.research.scratch_version_layout import Component, ScratchLayout, allocate
from upstream.tests import frozen_problem as isa

HOME = 119
BAND_END = 511
OLD = 120
WORDS = 384


def require(ok, message):
    if not ok:
        raise ValueError(message)


def identify(tape, layout, entry):
    words, indices, values = entry(7)
    memory = list(map(constant, words)) + [Word(origin=i) for i in range(7, values + 256)]
    scratch = [constant(0)] * isa.SCRATCH_SIZE
    starts = frozenset(range(indices + OLD, indices + OLD + WORDS, 3))
    slots = defaultdict(list)
    for index, slot in enumerate(layout.slots):
        slots[slot[0]].append((index, slot))
    stages, uses, pad, writers = {}, {}, None, {}
    for tick, bundle in enumerate(tape):
        for index, (_, engine, op, operands) in slots[tick]:
            if operands and layout.born[operands[0][1]] == 2 * tick + 1:
                version = operands[0][1]
                if engine == "valu":
                    for lane in range(8):
                        writers[version + lane] = (index, version, lane)
            if engine == "load" and op[0] == "vload":
                points = scratch[op[2]].values
                if points == starts:
                    uses[index] = writers[operands[1][1]]
                if points == {values + 248}:
                    pad = operands[0][1]
            if engine == "store" and op[0] == "vstore":
                base = scratch[op[1]].const - indices
                if OLD <= base < OLD + WORDS and all(
                    atom.origin is not None and 7 + 127 <= atom.origin < 7 + 511 for atom in scratch[op[2] : op[2] + 8]
                ):
                    stages[base - OLD] = index
        commit(bundle_effect(bundle, scratch, memory, tick=tick), scratch, memory)
    require(len(stages) == 48 and len(uses) == 256 and pad is not None, "source emission changed")
    require(len({row[0] for row in uses.values()}) == 32, "unexpected R7 producer grouping")
    return stages, uses, pad, values, indices


def operand_versions(slots):
    active = list(range(isa.SCRATCH_SIZE))
    batches = defaultdict(list)
    for index, row in enumerate(slots):
        batches[row[0]].append((index, row))
    values = {}
    for rows in batches.values():
        commit_versions = {}
        for idx, (_, engine, operation, operands) in rows:
            writes, reads = straight_line_slot_effects(engine, operation)
            groups = []
            for ordinal, ((base, width), (_, first, _)) in enumerate(zip(writes + reads, operands, strict=True)):
                if ordinal < len(writes):
                    members = tuple(range(first, first + width))
                    commit_versions.update(zip(range(base, base + width), members))
                else:
                    members = tuple(active[base : base + width])
                groups.append(members)
            values[idx] = groups
        for word, version in commit_versions.items():
            active[word] = version
    return values


class Placement:
    def __init__(self, tape, layout, new_clock, end):
        self.old = layout.slots[:]
        self.original_members = operand_versions(self.old)
        self.members = {}
        self.layout = layout
        layout.born = [new_clock[t // 2] * 2 + t % 2 if i >= isa.SCRATCH_SIZE else 0 for i, t in enumerate(layout.born)]
        layout.last_read = [new_clock[t // 2] * 2 + t % 2 for t in layout.last_read]
        self.claimed = defaultdict(Counter)
        self.kept = {}
        self.inserted = []
        self.end = end
        self.next_word = isa.SCRATCH_SIZE
        self.clock = new_clock
        layout.tape = [{} for _ in range(end)]

    def ready(self, version):
        return (self.layout.born[version] + 1) // 2

    def value(self, tick, width):
        layout = self.layout
        origin = self.next_word
        self.next_word += width
        versions = [layout._new(origin + i, 2 * tick + 1) for i in range(width)]
        for i, version in enumerate(versions):
            layout.offsets[version] = i
            layout._join(versions[0], version)
        layout.components[layout.root(versions[0])] = Component(origin, width, {})
        return versions[0]

    def reserve(self, engine, earliest, latest):
        for tick in range(earliest, latest + 1):
            if self.claimed[tick][engine] < isa.SLOT_LIMITS[engine]:
                return tick
        raise ValueError(f"no {engine} slot in [{earliest}, {latest}]")

    def issue(self, tick, engine, slot, operands, *, reads=(), old_id=None, members=None):
        require(0 <= tick < self.end, "issue outside counted calendar")
        row = (tick, engine, slot, operands)
        self.claimed[tick][engine] += 1
        require(self.claimed[tick][engine] <= isa.SLOT_LIMITS[engine], f"{engine} overflow at tick {tick}")
        for first, width in reads:
            for version in range(first, first + width):
                require(tick >= self.ready(version), "producer not ready")
                self.layout.last_read[version] = max(self.layout.last_read[version], 2 * tick)
        writes, read_areas = straight_line_slot_effects(engine, slot)
        if members is None:
            members = (
                self.original_members[old_id]
                if old_id is not None
                else [
                    tuple(range(v, v + width))
                    for (_, v, _), (_, width) in zip(operands, writes + read_areas, strict=True)
                ]
            )
        self.members[id(row)] = members
        if old_id is None:
            self.inserted.append(row)
        else:
            self.kept[old_id] = row

    def transfer_store(self, tick, ptr, data, old_id=None):
        payload = tuple(range(data, data + 8)) if old_id is None else self.original_members[old_id][1]
        self.issue(
            tick,
            "store",
            ("vstore", 0, 0),
            [(1, ptr, 0), (2, data, 0)],
            reads=[(ptr, 1), *((v, 1) for v in payload)],
            members=[(ptr,), payload],
            old_id=old_id,
        )

    def finish(self):
        last = {}
        for tick, engine, *_ in self.claimed_slots():
            last.setdefault(tick, {})[engine] = []
        self.layout.tape = [last.get(tick, {}) for tick in range(self.end)]
        self.layout.slots = list(self.claimed_slots())
        peak = rebuild_components(self.layout)
        return self.layout.lower(allocate(self.layout, isa.SCRATCH_SIZE, repack_one=True)), peak

    def claimed_slots(self):
        yield from self.kept.values()
        yield from self.inserted


def affine_biases(slots, uses, delta, entry, tape):
    members = operand_versions(slots)
    definitions, users = {}, defaultdict(set)
    for idx, (_, engine, opcode, _) in enumerate(slots):
        writes, _ = straight_line_slot_effects(engine, opcode)
        for k, words in enumerate(members[idx]):
            for version in words:
                if k < len(writes):
                    definitions[version] = idx
                else:
                    users[version].add((idx, k))
    selected = {}
    scales = {}
    for producer in sorted({d[0] for d in uses.values()}):
        consumers = {k for v in members[producer][0] for k, _ in users[v]}
        r9 = [k for k in consumers if slots[k][2][0] == "multiply_add"]
        require(len(r9) == 1 and len(consumers) == 9, "R7 pointer has other observers")
        (continued,) = r9
        require(members[continued][1] == members[producer][0], "unexpected R9 addressing expression")
        prior = definitions[members[producer][3][0]]
        require(
            set.union(*(users[v] for v in members[prior][0])) == {(producer, 3)},
            "changed first R7 affine result has another reader",
        )
        for ptr, change in ((prior, delta), (continued, -2863311532 * delta)):
            require(slots[ptr][2][0] == "multiply_add", "unexpected affine address update")
            incoming = definitions[members[ptr][3][0]]
            require(slots[incoming][2][0] == "vselect", "unexpected affine bias producer")
            require(
                set.union(*(users[v] for v in members[incoming][0])) == {(ptr, 3)},
                "changed bias has an independent reader",
            )
            for field in (2, 3):
                broadcast = definitions[members[incoming][field][0]]
                require(slots[broadcast][2][0] == "vbroadcast", "expected broadcasted bias arm")
                selected[incoming, field] = (broadcast, change)
        scales[continued] = 2863311532

    for header in (7, 8):
        words, _, values = entry(header)
        memory = list(map(constant, words)) + [Word(origin=i) for i in range(header, values + 256)]
        scratch = [constant(0)] * isa.SCRATCH_SIZE
        checks = defaultdict(list)
        for idx, coefficient in scales.items():
            tick, _, opcode, _ = slots[idx]
            checks[tick].append((opcode[3], coefficient))
        for tick, bundle in enumerate(tape):
            for addr, coefficient in checks[tick]:
                require(all(scratch[a].const == coefficient for a in range(addr, addr + 8)), "unexpected R9 scale")
            commit(bundle_effect(bundle, scratch, memory, tick=tick), scratch, memory)
    return selected, users, members


def drop_dead_stage_address_setup(plan, stages):
    definitions, counts = {}, Counter()
    for idx, groups in plan.original_members.items():
        _, engine, opcode, _ = plan.old[idx]
        writes, _ = straight_line_slot_effects(engine, opcode)
        for group in groups[: len(writes)]:
            definitions.update((v, idx) for v in group)
    for row in plan.claimed_slots():
        _, engine, opcode, _ = row
        writes, _ = straight_line_slot_effects(engine, opcode)
        for group in plan.members[id(row)][len(writes) :]:
            counts.update(group)
    backlog = [plan.original_members[idx][0][0] for idx in stages.values()]
    retired = Counter()
    while backlog:
        version = backlog.pop()
        idx = definitions.get(version)
        if idx is None or idx not in plan.kept:
            continue
        row = plan.kept[idx]
        tick, engine, opcode, _ = row
        if engine == "store" or (engine == "load" and opcode[0] != "const"):
            continue
        writes, _ = straight_line_slot_effects(engine, opcode)
        groups = plan.members[id(row)]
        outputs = [v for group in groups[: len(writes)] for v in group]
        if not outputs or any(counts[v] for v in outputs):
            continue
        del plan.kept[idx]
        plan.claimed[tick][engine] -= 1
        retired[engine] += 1
        for group in groups[len(writes) :]:
            counts.subtract(group)
            backlog.extend(group)
    return dict(retired)


def capture_clocks(tape, layout, entry, home_reads, *, affine, spills, spill_offset, keep_fringe):
    stages, uses, pad, values, indices = identify(tape, layout, entry)
    words, _, _ = entry(7)
    raw = scratch_sources(tape, layout, words, 7, values + 256, start=HOME)
    producer_ids = sorted({x[0] for x in uses.values()})
    # A port for the saved last Values vector is needed after tick 103
    # before any first D7 read. The direct arm coissues it with its first translation.
    copy_ticks = {11, 12, 14, 15, 103} if affine else {layout.slots[x][0] for x in producer_ids}
    added = 0 if affine else 2
    new_clock = []
    for tick in range(len(tape)):
        new_clock.append(tick + added)
        if tick in copy_ticks:
            added += 1
    p = Placement(tape, layout, new_clock, len(tape) + added)
    delta = 7 + HOME - (indices + OLD)
    shifted = {}
    if not affine:
        delta = p.value(0, 1)
        p.issue(0, "load", ("const", 0, (7 + HOME - (indices + OLD)) % 2**32), [(1, delta, 0)])
        uniform = p.value(1, 8)
        p.issue(1, "valu", ("vbroadcast", 0, 0), [(1, uniform, 0), (2, delta, 0)], reads=[(delta, 1)])
        for idx in producer_ids:
            src_tick, _, _, operands = p.old[idx]
            tick = new_clock[src_tick] + 1
            old = operands[0][1]
            addr = p.value(tick, 8)
            p.issue(
                tick,
                "valu",
                ("+", 0, 0, 0),
                [(1, addr, 0), (2, old, 0), (3, uniform, 0)],
                reads=[(old, 8), (uniform, 8)],
            )
            shifted[idx] = addr

    stage_slots = set(stages.values()) - ({stages[0]} if keep_fringe else set())
    for i, (old_tick, engine, opcode, operands) in enumerate(p.old):
        if i in stage_slots:
            continue
        tick = new_clock[old_tick]
        if i in uses and not affine:
            producer, _, lane = uses[i]
            address = shifted[producer] + lane
            operands = [operands[0], (2, address, 0)]
            p.issue(
                tick,
                engine,
                opcode,
                operands,
                reads=[(address, 1)],
                old_id=i,
                members=[p.original_members[i][0], (address,)],
            )
        else:
            p.issue(tick, engine, opcode, operands, old_id=i)

    if affine:
        replacements, users, members = affine_biases(p.old, uses, delta, entry, tape)
        by_vec = defaultdict(set)
        for (owner, field), record in replacements.items():
            by_vec[record].add((owner, field))
        for (broadcast, change), consumers in sorted(by_vec.items()):
            old_scalar = members[broadcast][1][0]
            old_t = p.old[broadcast][0]
            old_time = new_clock[old_t]
            next_use = min(new_clock[p.old[idx][0]] for idx, _ in consumers)
            exclusive = set.union(*(users[v] for v in members[broadcast][0])) == consumers
            # Adjust unsigned by adding the modular constant. Python and Rust
            # simulators both wrap this instruction to 32 bits.
            shift_tick = p.reserve("flow", p.ready(old_scalar), (old_time if exclusive else next_use) - 1)
            shifted_scalar = p.value(shift_tick, 1)
            p.issue(
                shift_tick,
                "flow",
                ("add_imm", 0, 0, change % 2**32),
                [(1, shifted_scalar, 0), (2, old_scalar, 0)],
                reads=[(old_scalar, 1)],
            )
            if exclusive:
                tick, engine, opcode, operands = p.kept[broadcast]
                p.claimed[tick][engine] -= 1
                p.issue(
                    tick,
                    engine,
                    opcode,
                    [operands[0], (2, shifted_scalar, 0)],
                    old_id=broadcast,
                    members=[members[broadcast][0], (shifted_scalar,)],
                    reads=[(shifted_scalar, 1)],
                )
            else:
                tick = p.reserve("valu", shift_tick + 1, next_use - 1)
                new_bias = p.value(tick, 8)
                p.issue(
                    tick,
                    "valu",
                    ("vbroadcast", 0, 0),
                    [(1, new_bias, 0), (2, shifted_scalar, 0)],
                    reads=[(shifted_scalar, 1)],
                )
                for idx, field in sorted(consumers):
                    t, engine, opcode, operands = p.kept[idx]
                    operands = list(operands)
                    local_members = list(p.members[id(p.kept[idx])])
                    p.claimed[t][engine] -= 1
                    operands[field] = (field + 1, new_bias, 0)
                    local_members[field] = tuple(range(new_bias, new_bias + 8))
                    p.issue(t, engine, opcode, operands, old_id=idx, members=local_members, reads=[(new_bias, 8)])

    # Move the actual 48 existing table VSTOREs. The next temporary tick
    # after the first R7 FMA is also free for the last padding block.
    first, last = min(p.old[u][0] for u in uses), max(p.old[u][0] for u in uses)
    for offset, idx in sorted(stages.items(), key=lambda pair: p.old[pair[1]][0]):
        t, _, _, operands = p.old[idx]
        data = operands[1][1]
        ptr = raw[HOME + offset][1]
        old_reader = max(
            (d for w in range(HOME + offset, HOME + offset + 8) for d in home_reads[w] if d < first), default=0
        )
        earliest = max(new_clock[t], new_clock[old_reader], p.ready(ptr), p.ready(data))
        tick = p.reserve("store", earliest, new_clock[first] - 1)
        if offset == 0 and keep_fringe:
            payload = p.original_members[idx][1]
            p.issue(
                tick,
                "store",
                ("vstore", 0, 0),
                [(1, ptr, 0), (2, data, 0)],
                members=[(ptr,), payload],
                reads=[(ptr, 1), *((v, 1) for v in payload)],
            )
        else:
            p.transfer_store(tick, ptr, data, idx)
    pad_tick = p.reserve("store", p.ready(pad), new_clock[first] - 1)
    p.transfer_store(pad_tick, raw[503][1], pad)

    spilled = {}
    for k, offset in enumerate(spills):
        old_pointer = p.old[stages[spill_offset + 8 * k]][3][0][1]
        data = raw[offset][0]
        tick = p.reserve("store", max(p.ready(old_pointer), p.ready(data)), new_clock[first] - 1)
        p.transfer_store(tick, old_pointer, data)
        spilled[offset] = old_pointer

    restores = {}
    for offset in (503, *sorted(raw.keys() - {503})):
        data, ptr = raw[offset]
        earliest = new_clock[last] + 1
        if offset in spilled:
            backing = spilled[offset]
            load_tick = p.reserve("load", earliest, new_clock[859] - 1)
            data = p.value(load_tick, 8)
            p.issue(load_tick, "load", ("vload", 0, 0), [(1, data, 0), (2, backing, 0)], reads=[(backing, 1)])
            earliest = load_tick + 1
        deadline = new_clock[784] - 1 if offset == 503 else new_clock[859]
        tick = p.reserve("store", earliest, deadline)
        p.transfer_store(tick, ptr, data)
        restores[offset] = tick

    return p, stages, uses, restores


def semantic_load_ports(slots, members):
    # Preserve every old store and every address, even a dead LOAD's address.
    # Arithmetic ports follow wordwise operands and both arms of any select.
    demand = set()
    ports = {}
    for idx in reversed(range(len(slots))):
        _, engine, operation, _ = slots[idx]
        writes, reads = straight_line_slot_effects(engine, operation)
        operands = members[idx][len(writes) :]
        if engine == "store":
            demand.update(v for group in operands for v in group)
        elif engine == "load":
            demand.update(v for group in operands for v in group)
            ports[idx] = {lane for lane, v in enumerate(members[idx][0]) if v in demand}
        elif writes:
            for lane, vertex in enumerate(members[idx][0]):
                if vertex in demand:
                    demand.update(group[lane] if len(group) > 1 else group[0] for group in operands)
    return ports


def verify_scratch(plan, result):
    slots = defaultdict(list)
    for row in plan.layout.slots:
        slots[row[0]].append(row)
    scratch = [None] * isa.SCRATCH_SIZE
    for tick, rows in sorted(slots.items()):
        position = Counter()
        pending = {}
        for row in rows:
            _, engine, _, operands = row
            slot = result[tick][engine][position[engine]]
            position[engine] += 1
            writes, reads = straight_line_slot_effects(engine, slot)
            for ordinal, ((base, width), members) in enumerate(zip(writes + reads, plan.members[id(row)], strict=True)):
                require(len(members) == width, "unexpected operand member width")
                for offset, expected in enumerate(members):
                    if ordinal < len(writes):
                        require(base + offset not in pending, "simultaneous scratch writers")
                        pending[base + offset] = expected
                    else:
                        got = scratch[base + offset]
                        require(
                            got == (None if expected < isa.SCRATCH_SIZE else expected),
                            f"bad reaching scratch {tick=} {engine=} {slot=} {base=} {width=} {offset=} {got=} {expected=}",
                        )
        for word, version in pending.items():
            scratch[word] = version


def verify(original, result, plan, stages, uses, entry, after, *, keep_fringe):
    # Pair original slots at their preserved or retimed ticks. Added instructions
    # are checked separately through their actual memory state and full replay.
    semantic = semantic_load_ports(plan.old, plan.original_members)
    output_slots = {}
    c = defaultdict(Counter)
    for idx, (tick, engine, _, _) in plan.kept.items():
        output_slots[idx] = (tick, result[tick][engine][c[tick][engine]])
        c[tick][engine] += 1
    for header in (7, 8):
        words, indices, values = entry(header)
        size = values + 256
        memory = list(map(constant, words)) + [Word(origin=i) for i in range(header, size)]
        baseline = memory[:]
        reference, moved = [constant(0)] * isa.SCRATCH_SIZE, [constant(0)] * isa.SCRATCH_SIZE
        original_reads = defaultdict(list)
        for idx, (tick, engine, slot, _) in enumerate(plan.old):
            if engine == "load" and slot[0] != "const":
                original_reads[tick].append((idx, slot))
        check_stage = defaultdict(list)
        for offset, idx in stages.items():
            if offset == 0 and keep_fringe:
                continue
            moved_tick, _ = plan.kept[idx][:2]
            _, physical = output_slots[idx]
            check_stage[moved_tick].append((offset, physical))
        reverse = {tick: old for old, tick in enumerate(plan.clock)}
        relocated = set(range(header + HOME, header + BAND_END))
        old_band = set(range(indices + OLD, indices + OLD + WORDS))
        delta = header + HOME - (indices + OLD)
        for new_tick, bundle in enumerate(result):
            for offset, (_, ptr, src) in check_stage[new_tick]:
                require(
                    moved[ptr].const == header + HOME + offset,
                    f"wrong stage pointer {new_tick=} {offset=} {moved[ptr]=}",
                )
                require(
                    all(w.origin is not None and w.mask == 0xB55A4F09 for w in moved[src : src + 8]),
                    f"wrong staged payload {new_tick=} {offset=} {moved[src:src+8]=}",
                )
            if new_tick in reverse:
                old_tick = reverse[new_tick]
                for idx, slot in original_reads[old_tick]:
                    _, physical = output_slots[idx]
                    off = slot[3] if slot[0] == "load_offset" else 0
                    old_bases = reference[slot[2] + off].values
                    new_bases = moved[physical[2] + off].values
                    shift = delta if idx in uses else 0
                    require(
                        old_bases is not None and new_bases == {a + shift for a in old_bases},
                        f"changed native read domain at {header=}, {old_tick=}, {slot=}",
                    )
                    for lane in range(8 if slot[0] == "vload" else 1):
                        if (
                            lane not in semantic[idx]
                            if not keep_fringe
                            else slot[1] + off + lane not in after[old_tick]
                        ):
                            continue
                        for base in old_bases:
                            word = base + lane
                            if shift or word in relocated or word in old_band:
                                old_atom, new_atom = baseline[word], memory[word + shift]
                                require(
                                    old_atom == new_atom
                                    and (old_atom.origin is not None or old_atom.const is not None),
                                    f"changed live load data at {header=}, {old_tick=}, {slot=}, {lane=}, {word=} {old_atom=} {new_atom=}",
                                )
                commit(bundle_effect(original[old_tick], reference, baseline, tick=old_tick), reference, baseline)
            commit(bundle_effect(bundle, moved, memory, tick=new_tick), moved, memory)
        require(memory[:indices] == baseline[:indices], "protected frame did not restore")
        for seed in (123, 9241):
            rng = random.Random(seed)
            tree = isa.Tree(10, [rng.getrandbits(32) for _ in range(2047)])
            inputs = isa.Input([0] * 256, [rng.getrandbits(32) for _ in range(256)], 16)
            image = [*words, *tree.values, *inputs.indices, *inputs.values]
            machine = isa.Machine(image, result, isa.DebugInfo({}), n_cores=1)
            machine.enable_debug = machine.enable_pause = False
            machine.run()
            isa.reference_kernel(tree, inputs)
            require(
                machine.mem[values : values + 256] == inputs.values and machine.mem[:indices] == image[:indices],
                f"full-width replay or frame failed for {header=}, {seed=}",
            )


def run(tape, entry, after, home_reads, *, affine, spill_count, spill_offset=8, keep_fringe=True, emit=None):
    layout = ScratchLayout(tape, isa.SCRATCH_SIZE)
    spills = tuple(range(503 - 8 * spill_count, 503, 8))
    plan, stages, uses, restores = capture_clocks(
        tape,
        layout,
        entry,
        home_reads,
        affine=affine,
        spills=spills,
        spill_offset=spill_offset,
        keep_fringe=keep_fringe,
    )
    retired = drop_dead_stage_address_setup(plan, stages)
    result, peak = plan.finish()
    verify_scratch(plan, result)
    verify(tape, result, plan, stages, uses, entry, after, keep_fringe=keep_fringe)
    if emit is not None:
        emit.write_text(json.dumps(result, separators=(",", ":")) + "\n")
    old_counts = Counter(e for bundle in tape for e, slots in bundle.items() for _ in slots)
    now_counts = Counter(e for bundle in result for e, slots in bundle.items() for _ in slots)
    return {
        "cycles": len(result),
        "issue_counts": dict(now_counts),
        "net_arithmetic_lanes": now_counts["alu"] + 8 * now_counts["valu"] - old_counts["alu"] - 8 * old_counts["valu"],
        "peak_live_scratch_words": peak,
        "restores": len(restores),
        "retained_Index_fringe_words": 8 * keep_fringe,
        "spill_blocks": list(spills),
        "Index_spill_offsets": [OLD + spill_offset, OLD + spill_offset + 8 * len(spills)],
        "released_resident_slab_words": WORDS - 8 * (len(spills) + keep_fringe),
        "released_resident_Index_words": 136 - 8 * (len(spills) + keep_fringe),
        "retired_old_stage_address_slots": retired,
        "extra_slots": dict(Counter(engine for _, engine, *_ in plan.inserted)),
        "ordered_program_sha256": sha256(json.dumps(result, separators=(",", ":")).encode()).hexdigest(),
    }
