"""Materialize the product-layout consumer on the exact joined #809 source tape."""

import argparse
from collections import Counter, defaultdict
from itertools import product
import json
from pathlib import Path
import sys

import problem
from scripts.research.constant_issue_repair import instruction_digest
from scripts.research.frame_provenance import Word, bundle_effect, commit, constant
from scripts.research.frozen_region import straight_line_slot_effects
from scripts.research.product_record_layout import Layout

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pure_replay import replay  # noqa: E402
from signed_parent import tagged_child, tagged_layouts  # noqa: E402
from versions import BindingConflict, VersionProgram  # noqa: E402

WIDTH = 8


def rank(bits):
    h, m, low = bits[:3]
    return 7 - 4 * h - 2 * m - (1 - low)


def old_row(bits):
    r = rank(bits)
    if len(bits) == 3:
        return 2048 + next(tagged_layouts()).row(r)
    return 2048 + tagged_child(r, bits[3], 1 - bits[4])


def p7_offset(bits, arm):
    _, _, _, b3, low = bits
    b5, b6 = divmod(arm, 2)
    return 55 + 64 * rank(bits) - 32 * b3 - 16 * (1 - low) - 8 * b5 - 4 * b6


def field(op, index):
    [operand] = [value for value in op.operands if value.field == index]
    return operand.words


def bind(op, index, words):
    [operand] = [value for value in op.operands if value.field == index]
    operand.words = tuple(words)


def payload_sources(source, stage, header):
    slab = header + 2047
    values = slab + 256
    fields = [16, 2047, 256, 10, header, slab, values, values + 256][:header]
    memory = [constant(x) for x in fields] + [Word(origin=i) for i in range(header, slab + 512)]
    memory[slab:values] = [constant(0)] * 256
    scratch = [constant(0)] * 1536
    needed = {old_row(bits) + lane for bits in stage for lane in range(3)}
    saved = {}
    stores = set()
    for tick, bundle in enumerate(source):
        for index, (op, ptr, _) in enumerate(bundle.get("store", ())):
            [addr] = scratch[ptr].values
            if not slab <= addr < values:
                continue
            ref = tick, "store", index
            stores.add(ref)
            width = WIDTH if op == "vstore" else 1
            for lane in range(width):
                if addr + lane in needed:
                    assert addr + lane not in saved
                    saved[addr + lane] = ref, lane
        commit(bundle_effect(bundle, scratch, memory, tick=tick), scratch, memory)
    assert saved.keys() == needed
    return saved, stores


class Consumer:
    def __init__(self, source, roles):
        self.vm = VersionProgram(source, 1536)
        self.roles = roles
        self.original = dict(self.vm.instructions)
        self.writer = {
            word: key
            for key, op in self.original.items()
            for operand in op.operands
            if operand.write
            for word in operand.words
        }
        self.readers = defaultdict(set)
        self.clobber = {}
        previous = {}
        for key, op in self.original.items():
            for operand in op.operands:
                if operand.write:
                    for word in operand.words:
                        address = self.vm.origins[word]
                        if address in previous:
                            self.clobber[previous[address]] = key[0]
                        previous[address] = word
                else:
                    for word in operand.words:
                        self.readers[word].add(key)
        self.ids = {id(op): key for key, op in self.original.items()}
        self.before = defaultdict(list)
        self.after = defaultdict(list)
        self.constants = {}
        self.stages = []
        self.p7_groups = []
        self.header = self.original[0, "load", 1]
        assert self.header.slot[0] == "vload"
        self.start = self.header.tick + 1
        self.zero = self.constant(0)[0]
        for attr, lane in (("tree", 4), ("indices", 5)):
            detached = self.alu("+", (self.header.word(1, lane),), (self.header.word(2),))
            self.before[self.start].append(detached)
            setattr(self, attr, detached.word(1))

    def producer(self, op, operand):
        [key] = {self.writer[word] for word in field(op, operand)}
        return self.original[key]

    def add(self, engine, opcode, *, outputs, inputs, literals=()):
        slot = [opcode, *([0] * (len(outputs) + len(inputs))), *literals]
        key = self.vm.add(0, engine, slot, outputs, inputs)
        return self.vm.instructions[key]

    def allocate(self, width):
        return tuple(self.vm.new_word(i) for i in range(width))

    def constant(self, value):
        if value not in self.constants:
            out = self.allocate(1)
            self.before[self.start].append(
                self.add("load", "const", outputs=[out], inputs=[], literals=[value & 0xFFFFFFFF])
            )
            self.constants[value] = out
        return self.constants[value]

    def alu(self, opcode, a, b, outputs=None):
        return self.add("alu", opcode, outputs=[outputs or self.allocate(1)], inputs=[a, b])

    def splat(self, words):
        op = self.add("valu", "vbroadcast", outputs=[self.allocate(WIDTH)], inputs=[words])
        self.before[self.start].append(op)
        return field(op, 1)

    def read_groups(self, kind):
        groups = defaultdict(list)
        for ref, label in self.roles.items():
            if label == kind:
                load = self.original[ref]
                owner = self.producer(load, 2)
                lane = field(owner, 1).index(load.word(2))
                groups[self.ids[id(owner)]].append((lane, ref))
        ordered = {key: [ref for _, ref in sorted(choices)] for key, choices in groups.items()}
        assert all(sorted(lane for lane, _ in choices) == list(range(WIDTH)) for choices in groups.values())
        return ordered

    def wire(self, layout, *, mode):
        p3_keys = self.read_groups("d3")
        p5_keys = self.read_groups("d5")
        p7_keys = self.read_groups("d7")
        assert (len(p3_keys), len(p5_keys), len(p7_keys)) == (64, 32, 32)
        d3_bias = []
        for delta in (0, layout.first_addend_difference):
            op = self.alu("+", (self.indices,), self.constant(layout.origin + delta))
            self.before[self.start].append(op)
            d3_bias.append(self.splat(field(op, 1)))
        factors = [self.splat(self.constant(-k)) for k in layout.first_factors]
        child_factors = [self.splat(self.constant(-k)) for k in layout.second_factors]
        low_mask = self.splat(self.constant(-2))
        low_mask_scalar = self.constant(-2)
        for key in p3_keys:
            address = self.original[key]
            assert address.slot[0] == "multiply_add"
            step = self.producer(address, 3)
            bias = self.producer(address, 4)
            assert step.slot[0] == bias.slot[0] == "vselect"
            bind(step, 3, factors[1])
            bind(step, 4, factors[0])
            bind(bias, 3, d3_bias[1])
            bind(bias, 4, d3_bias[0])
        seen_digit = set()
        for key in p5_keys:
            address = self.original[key]
            normalized = self.producer(address, 4)
            assert address.slot[0] == "multiply_add" and normalized.slot[0] == "|"
            mask = self.producer(normalized, 3)
            assert mask.slot[0] == "vselect"
            ancestor = self.producer(normalized, 2)
            assert self.ids[id(ancestor)] in p3_keys
            b4 = field(mask, 2)
            b3 = field(address, 2)
            for digit_key in {self.writer[word] for word in b4}:
                if digit_key in seen_digit:
                    continue
                seen_digit.add(digit_key)
                digit = self.original[digit_key]
                assert digit.slot[0] == "&" and digit.engine in ("alu", "valu")
                assert all(self.readers[word] == {self.ids[id(mask)]} for word in field(digit, 1))
                digit.slot[0] = "|"
                bind(digit, 3, low_mask if digit.engine == "valu" else low_mask_scalar)
            bind(mask, 2, b3)
            bind(mask, 3, child_factors[1])
            bind(mask, 4, child_factors[0])
            bind(address, 2, b4)
            bind(address, 3, field(mask, 1))
            bind(address, 4, field(ancestor, 1))

        seen_child = set()
        for key, d7_loads in p7_keys.items():
            out = self.original[key]
            early = {self.writer[word] for word in field(out, 2)}
            if len(early) == 1 and next(iter(early)) in p5_keys:
                # Complete bias palette selects b6 last from two b5 selects.
                late_select = self.producer(out, 4)
                high_yes = self.producer(late_select, 3)
                high_no = self.producer(late_select, 4)
                assert late_select.slot[0] == high_yes.slot[0] == high_no.slot[0] == "vselect"
                assert field(high_yes, 2) == field(high_no, 2)
                high, low = field(high_yes, 2), field(late_select, 2)
                child = next(iter(early))
            else:
                # Partial palette leaves the b6 correction in the last FMA.
                inner = self.producer(out, 4)
                high_select = self.producer(inner, 4)
                assert inner.slot[0] == "multiply_add" and high_select.slot[0] == "vselect"
                high, low = field(high_select, 2), field(out, 2)
                child = self.ids[id(self.producer(inner, 2))]
            assert child in p5_keys and child not in seen_child
            seen_child.add(child)
            loads = p5_keys[child]
            out_words = field(out, 1)
            # Reuse the existing P7 result versions. Every D7 load and the untouched
            # R9 vector address consumer continues to read those exact versions.
            assert all(load[0] > key[0] for load in d7_loads)
            self.vm.instructions.pop(key)
            captures = self.select_pointers(key[0], loads, high, low, out_words, mode)
            self.p7_groups.append({"d5_loads": loads, "d7_loads": d7_loads, "original_p7": key, "captures": captures})
        assert seen_child == set(p5_keys)

    def select_pointers(self, end, loads, high, low, output, mode):
        packets = [field(self.original[key], 1)[3:7] for key in loads]
        start = [max(key[0] + 1, self.writer[bit][0] + 1) for key, bit in zip(loads, high, strict=True)]
        assert max(start) <= end
        no, yes = self.allocate(WIDTH), self.allocate(WIDTH)
        captures = 0
        if mode == "vector":
            columns = [self.allocate(WIDTH) for _ in range(4)]
            for lane, (key, packet) in enumerate(zip(loads, packets, strict=True)):
                for column, value in zip(columns, packet, strict=True):
                    self.before[key[0] + 1].append(self.alu("+", (value,), (self.zero,), outputs=(column[lane],)))
                    captures += 1
            self.before[max(start)].append(
                self.add("flow", "vselect", outputs=[no], inputs=[high, columns[2], columns[0]])
            )
            self.before[max(start)].append(
                self.add("flow", "vselect", outputs=[yes], inputs=[high, columns[3], columns[1]])
            )
        else:
            for lane, (release, packet) in enumerate(zip(start, packets, strict=True)):
                # Later loads can overwrite previously unused outgoing fields.
                # Capture only fields that the seed binding would clobber.
                row = list(packet)
                for arm, pointer in enumerate(row):
                    if self.clobber.get(pointer, release) < release:
                        copy = self.alu("+", (pointer,), (self.zero,))
                        self.after[loads[lane][0]].append(copy)
                        row[arm] = copy.word(1)
                        captures += 1
                self.before[release].append(
                    self.add("flow", "select", outputs=[(no[lane],)], inputs=[(high[lane],), (row[2],), (row[0],)])
                )
                self.before[release].append(
                    self.add("flow", "select", outputs=[(yes[lane],)], inputs=[(high[lane],), (row[3],), (row[1],)])
                )
        if mode == "direct":
            for dest, bit, on_true, on_false in zip(output, low, yes, no, strict=True):
                self.before[end].append(
                    self.add("flow", "select", outputs=[(dest,)], inputs=[(bit,), (on_true,), (on_false,)])
                )
        else:
            self.before[end].append(self.add("flow", "vselect", outputs=[output], inputs=[low, yes, no]))
        return captures

    def stage(self, selected, saved):
        for row in selected:
            bits = tuple(row["bits"])
            at = row["tick"]
            offset = row["relative_word"]
            old = [saved[old_row(bits) + lane] for lane in range(3)]
            assert max(ref[0] for ref, _ in old) <= at
            destination = self.alu("+", (self.indices,), self.constant(offset))
            self.after[at].append(destination)
            words = self.allocate(WIDTH)
            for lane, (ref, slot) in enumerate(old):
                payload = (self.original[ref].word(2, slot),)
                self.before[ref[0]].append(self.alu("+", payload, (self.zero,), outputs=(words[lane],)))
            if len(bits) == 5:
                self.after[at].append(
                    self.alu("+", (self.tree,), self.constant(p7_offset(bits, 0)), outputs=(words[3],))
                )
                for arm in range(1, 4):
                    self.after[at].append(
                        self.alu("+", (words[3],), self.constant(-4 * arm), outputs=(words[3 + arm],))
                    )
            for lane in range(7 if len(bits) == 5 else 3, WIDTH):
                self.after[at].append(self.alu("+", (self.zero,), (self.zero,), outputs=(words[lane],)))
            inst = self.add("store", "vstore", outputs=[], inputs=[field(destination, 1), words])
            self.after[at].append(inst)
            self.stages.append((inst, {**row, "old_payload_sources": old}))

    def drop_unused(self):
        self.vm.mask_dead_reads()
        while True:
            used = {
                word
                for op in self.vm.instructions.values()
                for arg in op.operands
                if not arg.write
                for word in arg.words
                if word is not None
            }
            dead = [
                key
                for key, op in self.vm.instructions.items()
                if (op.engine not in ("store", "load") or op.slot[0] == "const")
                and op.slot[0] not in ("//", "cdiv", "%", "<<", ">>")
                and not any(word in used for arg in op.operands if arg.write for word in arg.words)
            ]
            if not dead:
                return
            for key in dead:
                self.vm.instructions.pop(key)

    def schedule(self, horizon):
        active = defaultdict(list)
        for key, op in self.vm.instructions.items():
            if key in self.original:
                active[key[0]].append(op)
        original_tick = {id(op): key[0] for key, op in self.original.items()}
        alive = {id(op) for op in self.vm.instructions.values()}
        new_positions = {}
        ticks = 0

        def sequence(ops):
            nonlocal ticks
            pending = set()
            used = Counter()
            for op in ops:
                if id(op) not in alive:
                    continue
                reads = {word for arg in op.operands if not arg.write for word in arg.words}
                if pending & reads or used[op.engine] >= problem.SLOT_LIMITS[op.engine]:
                    ticks += 1
                    used.clear()
                    pending.clear()
                op.tick = ticks
                used[op.engine] += 1
                pending.update(word for arg in op.operands if arg.write for word in arg.words)
            if used:
                ticks += 1

        for tick in range(horizon):
            sequence(self.before[tick])
            for op in active[tick]:
                assert original_tick[id(op)] == tick
                op.tick = ticks
            ticks += 1
            sequence(self.after[tick])
        seen = Counter()
        for op in self.vm.instructions.values():
            k = op.tick, op.engine
            new_positions[id(op)] = *k, seen[k]
            seen[k] += 1
        return ticks, new_positions


def compact(tape):
    """Fuse neighboring compatible bundles and retain every physical op identity."""
    out, positions = [], {}
    prev_writes = set()
    prev_store = False
    for tick, bundle in enumerate(tape):
        if not bundle:
            continue
        reads, writes = set(), set()
        for engine, slots in bundle.items():
            for slot in slots:
                dests, operands = straight_line_slot_effects(engine, slot)
                writes.update(word for addr, width in dests for word in range(addr, addr + width))
                reads.update(word for addr, width in operands for word in range(addr, addr + width))
        heap_access = "store" in bundle or any(slot[0] != "const" for slot in bundle.get("load", ()))
        # Reads in a merged bundle see the pre-bundle memory and scratch.
        # Preserve an earlier store's order relative to every later memory access.
        if (
            not out
            or prev_writes & (reads | writes)
            or (prev_store and heap_access)
            or any(
                len(out[-1].get(engine, ())) + len(slots) > problem.SLOT_LIMITS[engine]
                for engine, slots in bundle.items()
            )
        ):
            out.append({})
            prev_writes.clear()
            prev_store = False
        for engine, slots in bundle.items():
            current = out[-1].setdefault(engine, [])
            for lane, slot in enumerate(slots):
                positions[tick, engine, lane] = len(out) - 1, engine, len(current)
                current.append(slot)
        prev_writes.update(writes)
        prev_store |= "store" in bundle
    return out, positions


def main():
    if not __debug__:
        raise SystemExit("The physical consumer checks require Python assertions. Disable optimized mode.")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("audit", type=Path)
    parser.add_argument("screen", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--provenance", type=Path, required=True)
    parser.add_argument("--mode", choices=("direct", "hybrid", "vector"), default="direct")
    parser.add_argument("--compact", action="store_true")
    args = parser.parse_args()
    source = json.loads(args.source.read_bytes())
    _, links = json.loads(args.audit.read_bytes())
    roles = {tuple(dst): kind for _, dst, kind in links}
    screen = json.loads(args.screen.read_bytes())
    assert instruction_digest(source) == screen["source_sha256"]
    best = screen["best"]
    layout = Layout(**best["layout"])
    parents, children = layout.rows()
    rows = parents | children
    selected = best["stage"]
    assert len(selected) == len(rows) and {tuple(row["bits"]) for row in selected} == rows.keys()
    assert all(item["relative_word"] == rows[tuple(item["bits"])] + best["offset"] for item in selected)
    assert not best["offset"]
    stage_keys = {tuple(item["bits"]) for item in selected}
    saved, removed = payload_sources(source, stage_keys, 7)
    assert payload_sources(source, stage_keys, 8) == (saved, removed)
    consumer = Consumer(source, roles)
    consumer.wire(layout, mode=args.mode)
    consumer.stage(selected, saved)
    for key in removed:
        consumer.vm.instructions.pop(key)
    consumer.schedule(len(source))
    consumer.drop_unused()
    horizon, positions = consumer.schedule(len(source))
    peak, peak_phase = consumer.vm.pressure()
    print("allocation input", horizon, "bundles", (peak, peak_phase), flush=True)
    try:
        scratch = consumer.vm.resolve(problem.SCRATCH_SIZE)
    except BindingConflict as error:
        print("binding conflict", error.words, error.last_phase, error.chain, flush=True)
        for word in error.words:
            print(
                "word",
                word,
                [
                    (key, inst.tick, inst.slot, [(arg.field, arg.write) for arg in inst.operands if word in arg.words])
                    for key, inst in consumer.vm.instructions.items()
                    if any(word in arg.words for arg in inst.operands)
                ],
                flush=True,
            )
        raise
    tape, checked = consumer.vm.lower(scratch, horizon)
    if args.compact:
        tape, remap = compact(tape)
        positions = {key: remap[ref] for key, ref in positions.items()}
    assert all(len(ops) <= problem.SLOT_LIMITS[e] for bundle in tape for e, ops in bundle.items())
    proof = {
        "source_sha256": instruction_digest(source),
        "tape_sha256": instruction_digest(tape),
        "mode": args.mode,
        "compacted": args.compact,
        "source_calendar_peak_words": peak,
        "retained": [
            [old, positions[id(op)], roles.get(old)] for old, op in consumer.original.items() if id(op) in positions
        ],
        "stages": [{**row, "result": positions[id(op)]} for op, row in consumer.stages],
        "pointer_groups": consumer.p7_groups,
        "reaching_reads_verified": checked,
        "counts": Counter(e for bundle in tape for e, ops in bundle.items() for _ in ops),
        "cycles": sum(bool(bundle) for bundle in tape),
    }
    replay(tape)
    with args.output.open("x") as output, args.provenance.open("x") as provenance:
        json.dump(tape, output, separators=(",", ":"))
        json.dump(proof, provenance, separators=(",", ":"))
    print("result", proof["cycles"], proof["counts"], checked, proof["tape_sha256"])


if __name__ == "__main__":
    main()
