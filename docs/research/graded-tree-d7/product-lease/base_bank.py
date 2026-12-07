"""Run signed-product D3/D5 with a reused Indices bank for outgoing D7 bases."""

import argparse
from collections import Counter, defaultdict
from dataclasses import asdict
import json
from pathlib import Path

import problem
from scripts.research.constant_issue_repair import instruction_digest
from scripts.research.frame_provenance import bundle_effect, commit, constant
from scripts.research.product_record_layout import measure, search

from consumer import WIDTH, Consumer, compact, field, old_row, p7_offset, payload_sources, replay
from study import assign, initial_memory, profile
from versions import VersionProgram


def choose_setup(tape, links):
    profiles = [profile(tape, links, header) for header in (7, 8)]
    assert profiles[0]["occupied"] == profiles[1]["occupied"]
    best = None
    for layout in search(200, 4, 3, 4):
        groups = defaultdict(list)
        parents, children = layout.rows()
        for bits, address in sorted((parents | children).items()):
            assert address % 4 == 0
            groups[address // WIDTH * WIDTH].append((bits, address))
        windows = {
            address: (
                max(p["ready"][bits] for bits, _ in rows for p in profiles),
                min(p["first"][bits] - 1 for bits, _ in rows for p in profiles),
            )
            for address, rows in groups.items()
        }
        dates = assign(windows, profiles[0]["occupied"])
        if dates is not None and (best is None or len(groups) < len(best[1])):
            best = layout, [(address, dates[address], group) for address, group in sorted(groups.items())]
    assert best is not None
    return best


class BaseBank(Consumer):
    def __init__(self, source, roles, start):
        super().__init__(source, roles)
        self.bank_start = start
        self.pending_banks = []
        self.banks = []
        self.addresses = {}
        self.coef5 = self.splat(self.constant(-8))
        self.coef6 = self.splat(self.constant(-4))

    def constant(self, value):
        if value not in self.constants:
            out = self.allocate(1)
            initial_zero = (self.header.word(2),)
            assert initial_zero[0] < self.vm.initial
            self.before[self.start].append(self.imm(initial_zero, value, out))
            self.constants[value] = out
        return self.constants[value]

    def imm(self, words, offset, destination=None):
        return self.add("flow", "add_imm", outputs=[destination or self.allocate(1)], inputs=[words], literals=[offset])

    def address(self, offset):
        if offset not in self.addresses:
            issue = self.imm((self.indices,), offset)
            self.before[2].append(issue)
            self.addresses[offset] = field(issue, 1)
        return self.addresses[offset]

    def select_pointers(self, end, loads, high, low, output, mode):
        self.pending_banks.append((end, loads, high, low, output))
        return 0

    def wire_bank(self):
        reuse = [0, 0]
        for end, loads, high, low, output in sorted(self.pending_banks, key=lambda fields: min(fields[1])):
            first = min(key[0] for key in loads)
            reload_tick = max(key[0] for key in loads) + 1
            bank = reuse.index(min(reuse))
            # A reload in the before-phase reads the old group. Stores are in the after-phase.
            assert reuse[bank] <= first
            reuse[bank] = reload_tick
            start = self.bank_start + bank * WIDTH
            stores = []
            for lane, key in enumerate(loads):
                pointer = (self.original[key].word(1, 3),)
                store = self.add("store", "store", outputs=[], inputs=[self.address(start + lane), pointer])
                self.after[key[0]].append(store)
                stores.append(store)
            load = self.add("load", "vload", outputs=[self.allocate(WIDTH)], inputs=[self.address(start)])
            self.before[reload_tick].append(load)
            issue5 = max(reload_tick, max(self.writer[bit][0] for bit in high) + 1)
            assert issue5 <= end
            first_fma = self.add(
                "valu", "multiply_add", outputs=[self.allocate(WIDTH)], inputs=[high, self.coef5, field(load, 1)]
            )
            self.before[issue5].append(first_fma)
            final_fma = self.add(
                "valu", "multiply_add", outputs=[output], inputs=[low, self.coef6, field(first_fma, 1)]
            )
            self.before[end].append(final_fma)
            self.banks.append((start, loads, stores, load, first_fma, final_fma))

    def stage_packs(self, packs, saved):
        for address, at, rows in packs:
            words = self.allocate(WIDTH)
            payload = []
            alive = set()
            for bits, base in rows:
                boundary = base - address
                old = [saved[old_row(bits) + lane] for lane in range(3)]
                payload.append(dict(bits=bits, relative_word=base, old_payload_sources=old))
                assert max(ref[0] for ref, _ in old) <= at
                for lane, (ref, slot) in enumerate(old):
                    version = (self.original[ref].word(2, slot),)
                    position = boundary + lane
                    self.before[ref[0]].append(self.alu("+", version, (self.zero,), outputs=(words[position],)))
                    alive.add(position)
                if len(bits) == 5:
                    position = boundary + 3
                    body = self.imm((self.tree,), p7_offset(bits, 0), (words[position],))
                    self.after[at].append(body)
                    alive.add(position)
            for position in set(range(WIDTH)) - alive:
                self.after[at].append(self.alu("+", (self.zero,), (self.zero,), outputs=(words[position],)))
            store = self.add("store", "vstore", outputs=[], inputs=[self.address(address), words])
            self.after[at].append(store)
            self.stages.append((store, dict(tick=at, relative_word=address, rows=payload)))


def verify_banks(tape, proof):
    instructions = VersionProgram(tape, problem.SCRATCH_SIZE).instructions
    retained = {tuple(source): tuple(result) for source, result, _ in proof["retained"]}
    store_offsets = {}
    load_stores = {}
    for group in proof["banks"]:
        base = group["relative_word"]
        stores = tuple(tuple(ref) for ref in group["stores"])
        load = tuple(group["load"])
        for lane, (ref, source) in enumerate(zip(stores, group["source_d5_loads"], strict=True)):
            store_offsets[ref] = base + lane
            assert instructions[ref].word(2) == instructions[retained[tuple(source)]].word(1, 3)
        load_stores[load] = base, stores

    assert len(store_offsets) == 256 and len(load_stores) == 32
    bank = set(store_offsets.values())
    assert len(bank) == 2 * WIDTH
    for header in (7, 8):
        indices = header + 2047
        reserved = {indices + word for word in bank}
        scratch = [constant(0)] * problem.SCRATCH_SIZE
        memory = initial_memory(header)
        latest = {}
        for tick, bundle in enumerate(tape):
            for issue, slot in enumerate(bundle.get("load", ())):
                if slot[0] == "const":
                    continue
                assert slot[0] in ("load", "vload")
                ref = tick, "load", issue
                bases = scratch[slot[2]].values
                if ref in load_stores:
                    offset, owners = load_stores[ref]
                    base = indices + offset
                    assert slot[0] == "vload" and bases == {base}
                    assert tuple(latest.get(base + lane) for lane in range(WIDTH)) == owners
                else:
                    width = WIDTH if slot[0] == "vload" else 1
                    assert all(reserved.isdisjoint(range(base, base + width)) for base in bases)
            writes = {}
            for issue, slot in enumerate(bundle.get("store", ())):
                ref = tick, "store", issue
                bases = scratch[slot[1]].values
                if ref in store_offsets:
                    address = indices + store_offsets[ref]
                    assert slot[0] == "store" and bases == {address} and address not in writes
                    writes[address] = ref
                else:
                    width = WIDTH if slot[0] == "vstore" else 1
                    assert all(reserved.isdisjoint(range(base, base + width)) for base in bases)
            commit(bundle_effect(bundle, scratch, memory, tick=tick), scratch, memory)
            latest.update(writes)
    return len(bank)


def checked_slot_map(original, retimed, pairs):
    """Authenticate each remapped issue, including pre-bundle reaching scratch versions."""
    before = VersionProgram(original, problem.SCRATCH_SIZE).instructions
    after = VersionProgram(retimed, problem.SCRATCH_SIZE).instructions
    mapping = {}
    for pair in pairs:
        if len(pair) != 2 or any(
            len(ref) != 3 or type(ref[0]) is not int or type(ref[2]) is not int or not isinstance(ref[1], str)
            for ref in pair
        ):
            raise ValueError("invalid slot reference")
        old, new = map(tuple, pair)
        if old in mapping:
            raise ValueError("duplicate original slot")
        mapping[old] = new
    if (
        mapping.keys() != before.keys()
        or len(set(mapping.values())) != len(mapping)
        or set(mapping.values()) != after.keys()
    ):
        raise ValueError("slot map must bijectively cover both tapes")
    versions = {}
    reads = []
    for old, new in mapping.items():
        src, dst = before[old], after[new]
        fields = {o.field for o in src.operands}
        if (
            old[1] != new[1]
            or len(src.slot) != len(dst.slot)
            or any(src.slot[i] != dst.slot[i] for i in range(len(src.slot)) if i not in fields)
        ):
            raise ValueError("slot map changes an opcode or immediate")
        for left, right in zip(src.operands, dst.operands, strict=True):
            words = zip(left.words, right.words, strict=True)
            if left.write:
                versions.update(words)
            else:
                reads.extend(words)
    for old_word, new_word in reads:
        if old_word < problem.SCRATCH_SIZE and new_word < problem.SCRATCH_SIZE:
            continue  # All scratch words start at zero.
        if versions.get(old_word) != new_word:
            raise ValueError("slot map changes a reaching scratch definition")
    return mapping


def main():
    if not __debug__:
        raise SystemExit("verification requires Python assertions; run without -O")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("audit", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--provenance", type=Path, required=True)
    parser.add_argument("--bank-source", type=Path, help="original bank tape recorded in provenance")
    parser.add_argument("--check-slot-map", type=Path, help="verify a retimed output with the existing provenance")
    parser.add_argument("--retimed-provenance", type=Path, help="write remapped provenance for the retimed output")
    args = parser.parse_args()
    if args.check_slot_map:
        tape = json.loads(args.output.read_bytes())
        proof = json.loads(args.provenance.read_bytes())
        assert instruction_digest(json.loads(args.source.read_bytes())) == proof["source_sha256"]
        if args.bank_source is None:
            parser.error("--check-slot-map requires --bank-source")
        original = json.loads(args.bank_source.read_bytes())
        if instruction_digest(original) != proof["tape_sha256"]:
            raise ValueError("original bank tape differs from the recorded provenance")
        old_to_new = checked_slot_map(original, tape, json.loads(args.check_slot_map.read_bytes()))
        for row in proof["retained"]:
            row[1] = old_to_new[tuple(row[1])]
        for row in proof["stages"]:
            row["result"] = old_to_new[tuple(row["result"])]
        for group in proof["banks"]:
            group["stores"] = [old_to_new[tuple(ref)] for ref in group["stores"]]
            group["load"] = old_to_new[tuple(group["load"])]
            group["fmas"] = [old_to_new[tuple(ref)] for ref in group["fmas"]]
        proof["bank_words_verified_per_abi"] = verify_banks(tape, proof)
        print("verified bank words per ABI", proof["bank_words_verified_per_abi"])
        replay(tape)
        if args.retimed_provenance:
            proof["tape_sha256"] = instruction_digest(tape)
            proof["cycles"] = sum(map(bool, tape))
            del proof["reaching_reads_verified"]
            with args.retimed_provenance.open("x") as out:
                json.dump(proof, out, separators=(",", ":"))
        return
    if args.retimed_provenance:
        parser.error("--retimed-provenance requires --check-slot-map")
    source = json.loads(args.source.read_bytes())
    _, links = json.loads(args.audit.read_bytes())
    roles = {tuple(dst): kind for _, dst, kind in links}
    layout, packs = choose_setup(source, links)
    bank_start = (measure(layout, 3, 4)["read_span"] + WIDTH - 1) // WIDTH * WIDTH
    assert bank_start + 2 * WIDTH <= 256
    bits = {bits for _, _, rows in packs for bits, _ in rows}
    saved, removed = payload_sources(source, bits, 7)
    assert payload_sources(source, bits, 8) == (saved, removed)
    consumer = BaseBank(source, roles, bank_start)
    consumer.wire(layout, mode="bank")
    consumer.stage_packs(packs, saved)
    consumer.wire_bank()
    for key in removed:
        consumer.vm.instructions.pop(key)
    consumer.schedule(len(source))
    consumer.drop_unused()
    horizon, positions = consumer.schedule(len(source))
    peak, _ = consumer.vm.pressure()
    scratch = consumer.vm.resolve(problem.SCRATCH_SIZE)
    tape, checked = consumer.vm.lower(scratch, horizon)
    tape, remap = compact(tape)
    positions = {key: remap[ref] for key, ref in positions.items()}
    proof = {
        "source_sha256": instruction_digest(source),
        "tape_sha256": instruction_digest(tape),
        "layout": asdict(layout),
        "stage_ready": len(packs),
        "source_calendar_peak_words": peak,
        "retained": [
            [old, positions[id(op)], roles.get(old)] for old, op in consumer.original.items() if id(op) in positions
        ],
        "stages": [{**row, "result": positions[id(op)]} for op, row in consumer.stages],
        "banks": [
            {
                "relative_word": start,
                "source_d5_loads": loads,
                "stores": [positions[id(store)] for store in stores],
                "load": positions[id(load)],
                "fmas": [positions[id(first)], positions[id(final)]],
            }
            for start, loads, stores, load, first, final in consumer.banks
        ],
        "pointer_groups": consumer.p7_groups,
        "reaching_reads_verified": checked,
        "counts": Counter(e for bundle in tape for e, ops in bundle.items() for _ in ops),
        "cycles": len(tape),
    }
    proof["bank_words_verified_per_abi"] = verify_banks(tape, proof)
    replay(tape)
    with args.output.open("x") as out, args.provenance.open("x") as provenance:
        json.dump(tape, out, separators=(",", ":"))
        json.dump(proof, provenance, separators=(",", ":"))
    print("result", proof["cycles"], proof["counts"], checked, proof["tape_sha256"])


if __name__ == "__main__":
    main()
