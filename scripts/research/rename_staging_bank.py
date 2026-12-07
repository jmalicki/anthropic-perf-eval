"""Reuse live address registers when placing a scalar-store / vector-reload bank.

This research pass tries a single bank on a straight-line physical program. Its
choice is validated by replay on symbolic memory under each supported header.
"""

import argparse
from collections import defaultdict
from dataclasses import dataclass
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from problem import SCRATCH_SIZE, VLEN
from scripts.research.affine_select_repack import issue, layouts, read_json
from scripts.research.constant_splat_calendar import digest, operations, source_slots
from scripts.research.pinned_native_hash_rebinding import Versions
from verification.kernel_dataflow import _WrittenMemory
from verification.memory_alias import AliasTerms
from verification.packet_layout_frame import validate_straight_line_tape


def grouped(tape):
    rows = [[] for _ in tape["instrs"]]
    for op in operations(source_slots(tape)):
        rows[op.cycle].append(op)
    return rows


def key(op):
    return op.cycle, op.engine, tuple(op.slot)


@dataclass
class Bank:
    access: dict  # Physical instruction -> lane offset of its address.
    writers: tuple  # Private add_imm per lane.
    original: int


def discover(rows, layout, versions):
    terms = AliasTerms()
    mem = _WrittenMemory(terms, layout.header())
    regs = [terms.const(0)] * SCRATCH_SIZE
    last_store = {}
    banks = []
    for row in rows:
        pending = {}
        for op in row:
            if op.slot[0] == "vload":
                address = terms.const_value(regs[op.slot[2]])
                if address is None:
                    continue
                stores = [last_store.get(address + lane) for lane in range(VLEN)]
                if None in stores:
                    continue
                access = {store: lane for lane, store in enumerate(stores)}
                access[key(op)] = 0
                writers = [versions.inputs[s][0][1] for s in stores]
                if not all(w and w[1] == "flow" and w[2][0] == "add_imm" for w in writers):
                    continue
                if len(set(writers)) != VLEN or versions.inputs[key(op)][0][1] != writers[0]:
                    continue
                if all(set(versions.readers[w[2][1], w]) <= access.keys() for w in writers):
                    banks.append(Bank(access, tuple(writers), address))
            if op.engine == "store":
                address = regs[op.slot[1]]
                width = VLEN if op.slot[0] == "vstore" else 1
                for lane in range(width):
                    dest = terms.store_lane_address(address, lane)
                    for word in mem.destinations(dest):
                        if word in pending:
                            raise ValueError("simultaneous stores may alias")
                        pending[word] = key(op) if width == 1 and terms.const_value(dest) is not None else None
        last_store.update(pending)
        issue(terms, mem, regs, row)
    return banks, mem.written


def constants(rows, layout, ticks):
    terms = AliasTerms()
    mem = _WrittenMemory(terms, layout.header())
    regs = [terms.const(0)] * SCRATCH_SIZE
    result = {}
    for tick, row in enumerate(rows):
        if tick in ticks:
            result[tick] = [terms.const_value(term) for term in regs]
            if len(result) == len(ticks):
                break
        issue(terms, mem, regs, row)
    return result


def alternatives(bank, rows, abis, versions, footprint):
    ticks = {s[0] for s in bank.access}
    frozen, extended = [constants(rows, abi, ticks) for abi in abis]
    pointer = bank.writers[0][2][1]
    reload_tick = next(s[0] for s in bank.access if s[1] == "load")
    original_extended = extended[reload_tick][pointer]
    if original_extended is None:
        return
    header_delta = original_extended - bank.original
    available = defaultdict(dict)
    for slot, lane in bank.access.items():
        tick = slot[0]
        for reg, (a, b) in enumerate(zip(frozen[tick], extended[tick], strict=True)):
            if a is None or b is None or b - a != header_delta:
                continue
            base = a - lane
            if base == bank.original or not all(base + i in footprint for i in range(VLEN)):
                continue
            if not (abis[1].forest_p <= base + header_delta <= abis[1].size - VLEN):
                continue
            history, index = versions.neighbors(reg, tick)
            if index and history[index - 1] in bank.writers:
                continue
            available[base].setdefault(slot, reg)
    offers = []
    for base, regs in available.items():
        missing = {lane for s, lane in bank.access.items() if s not in regs}
        retired = {w for lane, w in enumerate(bank.writers) if lane not in missing}
        if retired:
            offers.append((base, regs, retired))
    yield from sorted(offers, key=lambda offer: (-len(offer[2]), offer[0]))


def rewrite(code, bank, base, regs, retired):
    result = []
    for tick, bundle in enumerate(code):
        out = {}
        for engine, slots in bundle.items():
            for old in slots:
                slot = tick, engine, tuple(old)
                if slot in retired:
                    continue
                new = list(old)
                if slot in regs:
                    new[1 if engine == "store" else 2] = regs[slot]
                if slot in bank.writers:
                    new[-1] += base - bank.original
                out.setdefault(engine, []).append(new)
        result.append(out)
    return result


def verify(rows, candidate, abis, bank, delta):
    """Compare every memory address, then compare complete final written states."""
    for layout in abis:
        terms = AliasTerms()
        states = [(_WrittenMemory(terms, layout.header()), [terms.const(0)] * SCRATCH_SIZE) for _ in range(2)]
        for original, changed in zip(rows, candidate, strict=True):
            accesses = []
            for row, (_, scratch) in zip((original, changed), states, strict=True):
                addresses = []
                for op in row:
                    if op.engine == "store" or (op.engine == "load" and op.slot[0] != "const"):
                        reg = op.slot[1] if op.engine == "store" else op.slot[2]
                        if op.slot[0] == "load_offset":
                            reg += op.slot[3]
                        addresses.append((op, scratch[reg]))
                accesses.append(addresses)
            prior_stores = set()
            for (src, a), (dst, b) in zip(*accesses, strict=True):
                if key(src) in bank.access:
                    before, after = terms.const_value(a), terms.const_value(b)
                    width = VLEN if dst.slot[0] == "vload" else 1
                    if (
                        before is None
                        or after is None
                        or after != before + delta
                        or not 0 <= after <= layout.size - width
                    ):
                        return False
                elif a != b:
                    return False
                if dst.engine == "store":
                    for lane in range(VLEN if dst.slot[0] == "vstore" else 1):
                        words = states[1][0].destinations(terms.store_lane_address(b, lane))
                        if prior_stores.intersection(words):
                            return False
                        prior_stores.update(words)
            for row, (memory, regs) in zip((original, changed), states, strict=True):
                issue(terms, memory, regs, row)
        left, right = (state[0] for state in states)
        if left.written != right.written or any(
            left.load(terms.const(i)) != right.load(terms.const(i)) for i in left.written
        ):
            return False
    return True


def optimize(tape):
    validate_straight_line_tape(tape["instrs"])
    versions = Versions(tape["instrs"])
    rows = grouped(tape)
    abis = layouts(tape)
    banks, footprint = discover(rows, abis[0], versions)
    checked = 0
    for bank in banks:
        for base, regs, retired in alternatives(bank, rows, abis, versions, footprint):
            changed = dict(tape, instrs=rewrite(tape["instrs"], bank, base, regs, retired))
            checked += 1
            if verify(rows, grouped(changed), abis, bank, base - bank.original):
                return changed, dict(
                    original_base=bank.original,
                    relocated_base=base,
                    retired_flow_ticks=sorted(w[0] for w in retired),
                    eligible_banks=len(banks),
                    candidates_checked=checked,
                )
    return tape, dict(eligible_banks=len(banks), candidates_checked=checked, retired_flow_ticks=[])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if os.path.lexists(args.output):
        raise FileExistsError(f"output already exists: {args.output}")
    raw = read_json(args.source)
    tape = {"instrs": raw} if isinstance(raw, list) else raw
    changed, receipt = optimize(tape)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=args.output.parent) as tmp:
        json.dump(changed["instrs"] if isinstance(raw, list) else changed, tmp)
        tmp.flush()
        os.link(tmp.name, args.output)
    # Straight-line validation excludes debug. The frozen machine charges one
    # cycle for any bundle with an engine key, even if its slot list is empty.
    receipt.update(
        input_cycles=sum(map(bool, tape["instrs"])),
        cycles=sum(map(bool, changed["instrs"])),
        calendar_positions=len(changed["instrs"]),
        input=digest(tape),
        output=digest(changed),
    )
    print(json.dumps(receipt, indent=2))


if __name__ == "__main__":
    main()
