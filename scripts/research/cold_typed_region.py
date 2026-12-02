"""Emit and replay a cold, frame-preserving typed D5–D10 region for 2, 4 or 32 groups."""

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import random

import problem
from scripts.inspect_schedule import slot_effects
from scripts.public_hash_trace import C0, C1, C2, C3, C4, C5, MASK
from upstream.tests import frozen_problem


VLEN = problem.VLEN
CAPACITY = {e: n for e, n in problem.SLOT_LIMITS.items() if e != "debug"}


@dataclass(frozen=True)
class Word:
    address: int
    version: tuple[int, str, int]


@dataclass(frozen=True)
class Value:
    words: tuple[Word, ...]

    @property
    def address(self):
        return self.words[0].address


class Emitter:
    """Lower contiguous SSA views with one explicit reaching writer per word."""

    def __init__(self):
        self.program = []
        self.declared = {}
        self.owners = {}
        self.taps = defaultdict(list)
        self.records = {}
        self.leaves = {}
        self.branches = {}
        self.joins = {}
        self.fence = False
        self.top = 1
        self.peak = 1
        self.reads, self.writes = set(), set()
        self.constants = {}

    def allocate(self, width=VLEN):
        base = self.top
        self.top += width
        self.peak = max(self.peak, self.top)
        if self.top > problem.SCRATCH_SIZE:
            raise ValueError("typed region exceeds physical scratch")
        return base

    def operation(self, engine, slot, inputs=()):
        writes, reads = slot_effects(engine, slot)
        if engine == "flow" and slot[0] == "jump_indirect":
            reads = [(slot[1], 1)]
        read_words = [base + lane for base, width in reads for lane in range(width)]
        write_words = [base + lane for base, width in writes for lane in range(width)]
        if tuple(read_words) != tuple(word.address for word in inputs):
            raise ValueError(f"unbound physical operands for {slot}")
        if any(self.owners.get(word.address) != word.version for word in inputs):
            raise ValueError(f"construction tried to read an overwritten SSA word in {slot}")
        if (
            not self.program
            or self.fence
            or len(self.program[-1].get(engine, ())) >= CAPACITY[engine]
            or self.writes.intersection(read_words)
            or (self.writes | self.reads).intersection(write_words)
            or (engine in ("load", "store") and self.program[-1].get("store"))
            or (engine == "store" and self.program[-1].get("load"))
        ):
            self.program.append({})
            self.reads.clear()
            self.writes.clear()
            self.fence = False
        slots = self.program[-1].setdefault(engine, [])
        physical = (len(self.program) - 1, engine, len(slots))
        slots.append(slot)
        self.last_site = physical
        self.declared[physical] = tuple(inputs)
        self.reads.update(read_words)
        self.writes.update(write_words)
        for address in write_words:
            self.owners[address] = physical
        return Value(tuple(Word(word, physical) for word in write_words))

    def scalar(self, immediate):
        return self.operation("load", ("const", self.allocate(1), immediate & MASK)).words[0]

    def constant(self, immediate):
        if immediate not in self.constants:
            source = self.scalar(immediate)
            self.constants[immediate] = self.operation(
                "valu", ("vbroadcast", self.allocate(), source.address), (source,)
            )
        return self.constants[immediate]

    def scalar_op(self, opcode, a, b):
        return self.operation("alu", (opcode, self.allocate(1), a.address, b.address), (a, b)).words[0]

    def vector(self, opcode, *args, dest=None):
        base = self.allocate() if dest is None else dest
        return self.operation(
            "valu", (opcode, base, *(v.address for v in args)), tuple(word for v in args for word in v.words)
        )

    def fma(self, x, coefficient, bias):
        return self.vector("multiply_add", x, self.constant(coefficient), self.constant(bias))

    def choose(self, predicate, yes, no):
        return self.operation(
            "flow",
            ("vselect", self.allocate(), predicate.address, yes.address, no.address),
            predicate.words + yes.words + no.words,
        )

    def pointer(self, header_index):
        address = self.scalar(header_index)
        return self.operation("load", ("load", self.allocate(1), address.address), (address,)).words[0]

    def broadcast(self, word):
        return self.operation("valu", ("vbroadcast", self.allocate(), word.address), (word,))

    def word_copy(self, destination, word):
        zero = self.constants[0].words[0]
        return self.operation("alu", ("+", destination, word.address, zero.address), (word, zero)).words[0]

    def copy(self, dest, value):
        return self.vector("+", value, self.constants[0], dest=dest)

    def gather(self, addresses, *, selected_lane=None, leaf_port=None):
        dest = self.allocate()
        buffer = self.allocate() if selected_lane is not None else None
        words = []
        for lane, address in enumerate(addresses.words):
            if buffer is None:
                word = self.operation("load", ("load", dest + lane, address.address), (address,)).words[0]
                if leaf_port:
                    self.leaves[self.last_site] = (*leaf_port, lane, 0)
            else:
                packet = self.operation("load", ("vload", buffer, address.address), (address,))
                if leaf_port:
                    self.leaves[self.last_site] = (*leaf_port, lane, selected_lane)
                word = self.word_copy(dest + lane, packet.words[selected_lane])
            words.append(word)
        return Value(tuple(words))

    def packet_roundtrip(self, pointers, fields, group, epoch):
        """Build, store and reload actual eight-word packets in disposable Indices."""
        width = len(fields)
        buffer = self.allocate()
        output = [self.allocate() for _ in fields]
        words = [[] for _ in fields]
        for lane, address in enumerate(pointers.words):
            packet = tuple(self.word_copy(buffer + i, field.words[lane]) for i, field in enumerate(fields))
            pad = self.constants[0].words[0]
            packet += tuple(self.word_copy(buffer + i, pad) for i in range(width, VLEN))
            self.operation("store", ("vstore", address.address, buffer), (address, *packet))
            self.records[self.last_site] = (group, epoch, lane)
        for lane, address in enumerate(pointers.words):
            packet = self.operation("load", ("vload", buffer, address.address), (address,))
            self.records[self.last_site] = (group, epoch, lane)
            for i, base in enumerate(output):
                words[i].append(self.word_copy(base + lane, packet.words[i]))
        return [Value(tuple(field)) for field in words]

    def dispatch_fields(self, tree, index, group):
        """Emit 64 concrete operand cases per two lanes and bind their typed join."""

        def load_table(first):
            address = self.vector("+", tree, self.constants[first]).words[0]
            return self.operation("load", ("vload", self.allocate(), address.address), (address,)).words

        roots = load_table(7)
        children = load_table(15) + load_table(23)
        records = [(roots[i], children[2 * i], children[2 * i + 1]) for i in range(8)]
        digits = self.vector("-", index, self.constants[7])
        fields = [self.allocate() for _ in range(3)]
        selected = [[] for _ in fields]
        for lane in range(0, VLEN, 2):
            a, b = digits.words[lane : lane + 2]
            key = self.scalar_op("+", self.scalar_op("*", a, self.constants[8].words[0]), b)
            doubled = self.scalar_op("+", key, key)
            base = self.scalar(0)
            base_site = base.version
            target = self.scalar_op("+", base, doubled)
            self.operation("flow", ("jump_indirect", target.address), (target,))
            jump = self.last_site
            first = len(self.program)
            end = first + 2 * 64
            tick, engine, slot_index = base_site
            self.program[tick][engine][slot_index] = ("const", base.address, first)
            self.branches[jump] = (group, lane, first)
            destinations = [field + i for i in (lane, lane + 1) for field in fields]
            zero = self.constants[0].words[0]
            writers = [set() for _ in destinations]
            for x in range(8):
                for y in range(8):
                    sources = records[x] + records[y]
                    case = len(self.program)
                    slots = []
                    for i, (dest, source) in enumerate(zip(destinations, sources, strict=True)):
                        slots.append(("+", dest, source.address, zero.address))
                        writer = case, "alu", i
                        writers[i].add(writer)
                        self.declared[writer] = (source, zero)
                    self.program.append({"alu": slots})
                    self.declared[(case + 1, "flow", 0)] = ()
                    self.program.append({"flow": [("jump", end)]})
            if len(self.program) != end:
                raise ValueError("case offsets changed during emission")
            merged = []
            for i, (address, origins) in enumerate(zip(destinations, writers, strict=True)):
                value = Word(address, (end, "phi", i))
                self.owners[address] = value.version
                merged.append((value, origins))
                selected[i % 3].append(value)
            self.joins[end] = merged
            self.fence = True
        return tuple(Value(tuple(values)) for values in selected)

    def observe(self, role, round_, group, value):
        # This observation precedes the next counted bundle, even if the next
        # scheduled operation would otherwise coissue. It names exact versions.
        self.taps[len(self.program)].append((role, round_, group, value))
        self.fence = True


def load_pass(e, tree, logical_index):
    return e.gather(e.vector("+", tree, logical_index))


def tail(e, mixed):
    # This is the native lazy tail surface. The true state can be supplied by
    # one C5 XOR even when both an address and a payload consume it.
    head = e.fma(mixed, 4097, C0)
    head = e.vector("^", e.vector("^", head, e.vector(">>", head, e.constant(19))), e.constant(C1))
    left = e.fma(head, 33, (C2 + C3) & MASK)
    right = e.fma(head, 16896, (C2 << 9) & MASK)
    end = e.fma(e.vector("^", left, right), 9, C4)
    return e.vector("^", end, e.vector(">>", end, e.constant(16)))


def bit_after_lazy(e, lazy):
    # The low bit of C5 is one.
    return e.vector("^", e.vector("&", lazy, e.constant(1)), e.constant(1))


def next_index(e, index, true_bit):
    return e.vector("+", e.fma(index, 2, 1), true_bit)


def compile_region(groups, header):
    if groups not in (2, 4, 32) or header not in (7, 8):
        raise ValueError("expected two, four or 32 groups and a fixed header layout")
    e = Emitter()
    constants = {
        0,
        1,
        2,
        4,
        5,
        7,
        8,
        9,
        15,
        19,
        16,
        23,
        33,
        4097,
        16896,
        1022,
        998,
        -16,
        MASK - 1,
        C0,
        C1,
        (C2 + C3) & MASK,
        (C2 << 9) & MASK,
        C4,
        C5,
        *(1022 - 4 * n for n in (4, 6, 3, 5)),
        *range(0, 256, VLEN),
    }
    for value in sorted(constants):
        e.constant(value)
    tree_p, indices_p, values_p = (e.pointer(word) for word in (4, 5, 6))
    tree, indices, values = (e.broadcast(word) for word in (tree_p, indices_p, values_p))

    # The per-stage allocator may reuse only scratch above these word views.
    index_reg, state_reg, left_reg, right_reg, anchor_reg, address_reg = (e.allocate() for _ in range(6))
    floor = e.top
    for group in range(groups):
        # Sequential groups reuse a statically disjoint four-tile Index ring.
        # Each record's reaching version is checked against its logical group.
        tile = group % 4
        e.top = floor
        values_base = e.vector("+", values, e.constant(group * VLEN)).words[0]
        state = e.operation("load", ("vload", state_reg, values_base.address), (values_base,))
        index = e.copy(index_reg, e.constant(0))
        left = right = anchor = start = None
        for round_ in range(16):
            e.top = floor
            if round_ == 5:
                # D5 owns roots, child values and the four exact D7 addresses.
                # The cold implementation materializes per-item records in the
                # disposable Index window instead of writing protected tree memory.
                left_index = e.fma(index, 2, 1)
                right_index = e.vector("+", left_index, e.constant(1))
                raw = [load_pass(e, tree, where) for where in (left_index, right_index, index)]
                encoded = [e.vector("^", node, e.constant(C5)) for node in raw]
                bases = [e.fma(index, -16, 1022 - 4 * n) for n in (4, 6, 3, 5)]
                pointers = Value(
                    tuple(
                        e.vector("+", indices, e.constant((tile * VLEN + lane) * VLEN)).words[0] for lane in range(VLEN)
                    )
                )
                left, right, root, _, anchor, _, _ = e.packet_roundtrip(pointers, [*encoded, *bases], group, 5)
                left, right, anchor = e.copy(left_reg, left), e.copy(right_reg, right), e.copy(anchor_reg, anchor)
                mixed = e.vector("^", state, root)
            elif round_ == 6:
                chosen = e.choose(bit_after_lazy(e, state), right, left)
                mixed = e.vector("^", state, chosen)
            elif round_ == 7:
                # Column 4 is 1022 - 4*(4*p+6); the two lazy parity
                # bits add 8 and 4 to get the selected donor D7 base.
                e.observe("d7-base", round_, group, anchor)
                index = e.copy(index_reg, e.vector(">>", e.vector("-", e.constant(1022), anchor), e.constant(2)))
                left_index = e.fma(index, 2, 1)
                right_index = e.vector("+", left_index, e.constant(1))
                raw = [load_pass(e, tree, where) for where in (left_index, right_index, index)]
                encoded = [e.vector("^", node, e.constant(C5)) for node in raw]
                pointers = Value(
                    tuple(
                        e.vector("+", indices, e.constant((tile * VLEN + lane) * VLEN)).words[0] for lane in range(VLEN)
                    )
                )
                left, right, root = e.packet_roundtrip(pointers, encoded, group, 7)
                left, right = e.copy(left_reg, left), e.copy(right_reg, right)
                mixed = e.vector("^", state, root)
            elif round_ == 8:
                chosen = e.choose(bit_after_lazy(e, state), right, left)
                mixed = e.vector("^", state, chosen)
            elif round_ == 9:
                e.observe("d9-start", round_, group, start)
                node = e.gather(start, selected_lane=header - 4, leaf_port=(round_, group))
                mixed = e.vector("^", state, node)
            elif round_ == 10:
                e.observe("d10-raw", round_, group, start)
                node = e.gather(start, selected_lane=1 if header == 8 else None, leaf_port=(round_, group))
                mixed = e.vector("^", state, node)
            elif round_ == 14:
                root, left, right = e.dispatch_fields(tree, index, group)
                e.observe("r14-raw", round_, group, root)
                e.observe("r14-left", round_, group, left)
                e.observe("r14-right", round_, group, right)
                left, right = e.copy(left_reg, left), e.copy(right_reg, right)
                mixed = e.vector("^", state, root)
            elif round_ == 15:
                node = e.choose(e.vector("&", state, e.constant(1)), right, left)
                mixed = e.vector("^", state, node)
            else:
                node = load_pass(e, tree, index)
                mixed = e.vector("^", state, node)
            e.observe("prehash", round_, group, mixed)
            lazy = tail(e, mixed)

            if round_ == 5:
                # The next stage selects the packed child before it updates
                # the partially formed D7 pointer.
                lazy_bit = e.vector("&", lazy, e.constant(1))
                anchor = e.copy(anchor_reg, e.vector("multiply_add", lazy_bit, e.constant(8), anchor))
            elif round_ == 6:
                lazy_bit = e.vector("&", lazy, e.constant(1))
                anchor = e.copy(anchor_reg, e.vector("multiply_add", lazy_bit, e.constant(4), anchor))
            elif round_ == 8:
                restored = e.vector("^", lazy, e.constant(C5))
                e.observe("true-state", round_, group, restored)
                b = e.vector("&", restored, e.constant(1))
                start = e.copy(address_reg, e.vector("+", e.fma(index, 2, 5), b))
                state = e.copy(state_reg, restored)
                continue
            elif round_ == 9:
                restored = e.vector("^", lazy, e.constant(C5))
                e.observe("true-state", round_, group, restored)
                start = e.copy(
                    address_reg, e.vector("multiply_add", start, e.constant(2), e.vector("&", restored, e.constant(1)))
                )
                state = e.copy(state_reg, restored)
                continue
            elif round_ == 10:
                restored = e.vector("^", lazy, e.constant(C5))
                e.observe("d10-output", round_, group, restored)
                index = e.copy(index_reg, e.constant(0))
                state = e.copy(state_reg, restored)
                continue
            elif round_ == 4:
                signed = e.vector("|", lazy, e.constant(MASK - 1))
                e.observe("r4-signed-offset", round_, group, signed)
                index = e.copy(index_reg, e.vector("-", e.fma(index, 2, 0), signed))
            elif round_ < 4 or round_ == 7 or 10 < round_ < 15:
                index = e.copy(index_reg, next_index(e, index, bit_after_lazy(e, lazy)))

            state = e.copy(state_reg, lazy if 4 <= round_ <= 7 else e.vector("^", lazy, e.constant(C5)))
        values_base = e.vector("+", values, e.constant(group * VLEN)).words[0]
        e.operation("store", ("vstore", values_base.address, state.address), (values_base, *state.words))
    return e


def audit(e, groups, header, seed):
    model = {7: frozen_problem, 8: problem}[header]
    rng = random.Random(seed)
    tree = model.Tree(10, [rng.getrandbits(32) for _ in range(2047)])
    values = [rng.getrandbits(32) for _ in range(256)]
    memory = model.build_mem_image(tree, model.Input([0] * 256, values, 16))
    for i in range(memory[6] + 256, len(memory)):
        memory[i] = rng.getrandbits(32)
    first = memory.copy()
    expected = model.Input([0] * 256, values.copy(), 16)
    model.reference_kernel(tree, expected)
    oracle = {}
    indices, states = [0] * 256, values.copy()
    for round_ in range(16):
        for item, state in enumerate(states):
            index = indices[item]
            mixed = state ^ tree.values[index]
            output = frozen_problem.myhash(mixed)
            oracle[round_, item] = index, mixed, output
            indices[item] = 0 if round_ == 10 else 2 * index + 1 + (output & 1)
            states[item] = output
    if states != expected.values:
        raise ValueError("independent reference traversals disagree")

    scratch, written, epochs = {}, {}, {}
    taps, seen = Counter(), set()
    effects = Counter()
    case_keys = set()

    class Check(model.Machine):
        def step(self, bundle, core):
            pc = core.pc - 1
            spans, stores = {}, {}
            for word, origins in e.joins.get(pc, ()):
                if scratch.get(word.address) not in origins:
                    raise ValueError("late join lacks the selected case writer")
                scratch[word.address] = word.version
            for label, round_, group, value in e.taps[pc]:
                words = []
                for word in value.words:
                    if scratch.get(word.address) != word.version:
                        raise ValueError(f"physical {label} tap did not see its SSA version")
                    words.append(core.scratch[word.address])
                want = []
                for lane in range(VLEN):
                    item = group * VLEN + lane
                    index, mixed, output = oracle[round_, item]
                    want.append(
                        {
                            "prehash": mixed,
                            "true-state": output,
                            "d7-base": 1022 - 4 * index,
                            "d9-start": 4 + index,
                            "d10-raw": 7 + index,
                            "d10-output": output,
                            "r4-signed-offset": (output ^ C5) | (MASK - 1),
                            **(
                                {
                                    "r14-raw": tree.values[index],
                                    "r14-left": tree.values[2 * index + 1],
                                    "r14-right": tree.values[2 * index + 2],
                                }
                                if round_ == 14
                                else {}
                            ),
                        }[label]
                    )
                if words != want:
                    raise ValueError(f"wrong {label} port in group {group}, round {round_} ({words}, {want})")
                taps[label] += len(words)
            for engine, slots in bundle.items():
                for i, slot in enumerate(slots):
                    site = pc, engine, i
                    if any(scratch.get(word.address) != word.version for word in e.declared[site]):
                        raise ValueError(f"scratch RAW mismatch at {site}")
                    if site in e.branches:
                        group, lane, base = e.branches[site]
                        key_a, key_b = (oracle[14, group * VLEN + i][0] - 7 for i in (lane, lane + 1))
                        key = key_a * 8 + key_b
                        if core.scratch[slot[1]] != base + 2 * key:
                            raise ValueError("indirect flow selected a different canonical pair")
                        effects["indirect_targets_checked"] += 1
                        case_keys.add(key)
                    writes, _ = slot_effects(engine, slot)
                    for base, width in writes:
                        for address in range(base, base + width):
                            if address in spans:
                                raise ValueError("simultaneous scratch writers")
                            spans[address] = site
                    if engine == "load" and slot[0] != "const":
                        addr = core.scratch[slot[2]]
                        top = addr + (VLEN if slot[0] == "vload" else 1)
                        if not (0 <= addr < top <= memory[6] + groups * VLEN):
                            raise ValueError("read outside the protected and selected input frame")
                        if site in e.leaves:
                            round_, group, lane, offset = e.leaves[site]
                            index, _, _ = oracle[round_, group * VLEN + lane]
                            selected = addr + offset
                            if (
                                selected != memory[4] + index
                                or selected in written
                                or self.mem[selected] != tree.values[index]
                            ):
                                raise ValueError("D9/D10 selected lane did not read its original raw tree version")
                            effects[f"raw_d{round_}_loads"] += 1
                        if site in e.records:
                            group, epoch, lane = e.records[site]
                            want = memory[5] + ((group % 4) * VLEN + lane) * VLEN
                            versions = {written.get(word) for word in range(addr, top)}
                            if addr != want or None in versions or len(versions) != 1:
                                raise ValueError("packet reload lacks one exact reaching memory version")
                            (version,) = versions
                            if epochs[version] != (group, epoch, lane):
                                raise ValueError("packet reload read a record from the wrong epoch")
                            seen.add(version)
                            effects["versioned_packet_reloads"] += 1
                    if engine == "store":
                        addr = core.scratch[slot[1]]
                        touched = range(addr, addr + VLEN)
                        if addr < memory[6]:
                            group, epoch, lane = e.records[site]
                            want = memory[5] + ((group % 4) * VLEN + lane) * VLEN
                            if addr != want or not memory[5] <= addr < addr + VLEN <= memory[6]:
                                raise ValueError("temporary write outside the disposable Index frame")
                            prev = written.get(addr)
                            if prev is not None and prev not in seen:
                                raise ValueError("packet overwritten before its first reload")
                            epochs[site] = group, epoch, lane
                        elif not memory[6] <= addr < addr + VLEN <= memory[6] + groups * VLEN:
                            raise ValueError("write outside selected Values")
                        stores.update((word, site) for word in touched)
                        effects["stored_words"] += VLEN
            super().step(bundle, core)
            scratch.update(spans)
            written.update(stores)

    sim = Check(memory, e.program, model.DebugInfo({}))
    sim.enable_pause = sim.enable_debug = False
    sim.run()
    selected = groups * VLEN
    if (
        sim.mem[: first[5]] != first[: first[5]]
        or sim.mem[first[6] : first[6] + selected] != expected.values[:selected]
        or sim.mem[first[6] + selected :] != first[first[6] + selected :]
    ):
        raise ValueError("final Values or protected frame differs")
    if (
        taps["prehash"] != 16 * selected
        or effects["versioned_packet_reloads"] != 2 * selected
        or effects["raw_d9_loads"] != selected
        or effects["raw_d10_loads"] != selected
        or effects["indirect_targets_checked"] != selected // 2
    ):
        raise ValueError("incomplete observed deep-region path")
    return {
        "seed": seed,
        "header": header,
        "cycles": sim.cycle,
        "ports": dict(taps),
        "effects": dict(effects),
        "case_keys": sorted(case_keys),
    }


def export_graph(emission, groups, header):
    """Expose the concrete word-version, memory-epoch and branch interface."""

    def word(value):
        return {"address": value.address, "writer": value.version}

    return {
        "schema": "cold-typed-region/v1",
        "header": header,
        "groups": groups,
        "scratch_words": emission.peak,
        "frame": {
            "owned_index_tiles": min(4, groups),
            "index_tile_words": VLEN * VLEN,
            "selected_values": groups * VLEN,
            "other_words": "preserved",
        },
        "reads": [
            {"issue": site, "operands": [word(value) for value in values]}
            for site, values in sorted(emission.declared.items())
        ],
        "packet_epochs": [
            {"issue": site, "group": group, "epoch": epoch, "lane": lane}
            for site, (group, epoch, lane) in sorted(emission.records.items())
        ],
        "raw_reads": [
            {"issue": site, "round": rnd, "group": group, "lane": lane, "offset": offset}
            for site, (rnd, group, lane, offset) in sorted(emission.leaves.items())
        ],
        "indexed_branches": [
            {
                "issue": site,
                "group": group,
                "first_lane": lane,
                "first_case": start,
                "case_count": 64,
                "bundles_per_case": 2,
            }
            for site, (group, lane, start) in sorted(emission.branches.items())
        ],
        "join_outputs": [
            {"pc": pc, "ports": [{"output": word(value), "case_writers": sorted(writers)} for value, writers in ports]}
            for pc, ports in sorted(emission.joins.items())
        ],
        "canonical_observations": [
            {"pc": pc, "role": role, "round": rnd, "group": group, "words": [word(w) for w in value.words]}
            for pc, taps in sorted(emission.taps.items())
            for role, rnd, group, value in taps
        ],
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--groups", type=int, choices=(2, 4, 32), required=True)
    p.add_argument("--header", type=int, choices=(7, 8), default=8)
    p.add_argument("--seeds", type=int, nargs="+", default=[1, 7, 123, 9241])
    p.add_argument("--kernel", type=Path)
    p.add_argument("--graph", type=Path)
    args = p.parse_args()
    e = compile_region(args.groups, args.header)
    cases = [audit(e, args.groups, args.header, seed) for seed in args.seeds]
    canonical = json.dumps(e.program, separators=(",", ":"))
    if args.kernel:
        args.kernel.write_text(
            json.dumps(
                {
                    "instrs": e.program,
                    "forest_height": 10,
                    "batch_size": 256,
                    "rounds": 16,
                    "values_only": True,
                    "selected_items": args.groups * VLEN,
                    "header": args.header,
                }
            )
        )
    if args.graph:
        args.graph.write_text(json.dumps(export_graph(e, args.groups, args.header)))
    print(
        json.dumps(
            {
                "instruction_sha256": hashlib.sha256(canonical.encode()).hexdigest(),
                "groups": args.groups,
                "scratch_words": e.peak,
                "static_bundles": len(e.program),
                "covered_pair_keys": len({key for case in cases for key in case["case_keys"]}),
                "cases": cases,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
