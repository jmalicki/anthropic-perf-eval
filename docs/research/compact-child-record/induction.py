"""Check compact or banked ordered SSA against the reference recurrence, one round at a time."""

import argparse
from collections import defaultdict
from functools import cache
from hashlib import sha256
import json
from pathlib import Path

import numpy as np

from problem import HASH_STAGES
from verification.kernel_dataflow import ssa_values
from verification.ssa_equivalence import Layout, NormTerms, _TemporalMemory, recorded_shape, well_formed


MASK = 0xB55A4F09


def require(ok, message):
    if not ok:
        raise ValueError(message)


class Histories:
    """Enumerate an overapproximation of prior decisions for a single lane since its last root."""

    def __init__(self, terms, bits):
        self.terms = terms
        self.ranks = np.arange(1 << len(bits), dtype=np.int64)
        # Each lazy hash omits an odd XOR. Its low bit is the complement of the actual right-child bit.
        self.bits = {bit: 1 - (self.ranks >> (len(bits) - i - 1) & 1) for i, bit in enumerate(bits)}
        require(len(self.bits) == len(bits), "duplicate decision atom in a path")
        self.index = cache(self._index)
        self.node = cache(self._node)

    def _index(self, term):
        if term in self.bits:
            return self.bits[term]
        kind, *args = self.terms.defs[term]
        if kind == "const":
            return args[0]
        if kind == "lin":
            return (args[0] + sum(k * self.index(atom) for atom, k in args[1])) & 0xFFFFFFFF
        if kind == "sel":
            return np.where(self.index(args[0]), self.index(args[1]), self.index(args[2]))
        if kind == "eqz":
            return self.index(args[0]) == 0
        raise ValueError(f"unknown or foreign decision in address: {kind}, {term}")

    def _node(self, term):
        kind, *args = self.terms.defs[term]
        if kind == "mem":
            return self.index(args[0])
        if kind == "sel":
            return np.where(self.index(args[0]), self.node(args[1]), self.node(args[2]))
        raise ValueError(f"lookup did not simplify to a selected immutable input word: {kind}, {term}")


def reference_hash(terms, value):
    for op1, literal, op2, shift, distance in HASH_STAGES:
        left = terms.binop(op1, value, terms.const(literal))
        if shift == "<<" and op2 == "+":
            right = terms.linear(0, [(value, 1 << distance)])
        else:
            right = terms.binop(shift, value, terms.const(distance))
        value = terms.binop(op2, left, right)
    return value


def setup_words(source, terms, layout):
    last = max(
        i
        for i, op in enumerate(source["ssa_ops"])
        if op["opcode"] == "vstore" and (op.get("source_info") or {}).get("phase") == "load_data"
    )
    memory = _TemporalMemory(terms)
    ssa_values(source | {"ssa_ops": source["ssa_ops"][: last + 1]}, terms, memory)
    for row in range(128):
        start = layout.indices_p + 120 + 3 * row
        offsets = [255 + 2 * row, 256 + 2 * row, 127 + row]
        require(
            memory.immutable_sources(range(start, start + 3)) == ([layout.forest_p + k for k in offsets], MASK),
            f"unexpected immutable source or XOR mask at D7 row {row}",
        )


def verify(schedule, *, upstream, compact, memory_type=_TemporalMemory, check_raw_r9=False):
    require(recorded_shape(schedule) == (16, 256, 10), "unexpected native benchmark shape")
    layout = Layout.from_params(16, 256, 10, upstream=upstream)
    terms = NormTerms(layout, layout.sample_images(2, 0), temporal_memory=True)
    source = well_formed(schedule, "source")
    if compact:
        setup_words(source, terms, layout)
    memory = memory_type(terms)
    values = ssa_values(source, terms, memory).values
    if check_raw_r9:
        require(compact, "the address relation requires compact D7")
    hashes, reads, raw_r9 = defaultdict(list), defaultdict(list), defaultdict(list)
    multiplier = (4 * pow(3, -1, 2**32)) % 2**32
    bias = layout.forest_p + 507 - multiplier * (layout.indices_p + 120)
    r9_cases = 0
    for op in source["ssa_ops"]:
        region = op.get("region") or {}
        if region.get("kind") == "hash":
            hashes[region["round"], region["group"]].append(op)
        if region.get("round") == 7 and op["opcode"] == "vload":
            reads[region["group"]].append(op)
        if check_raw_r9 and region.get("round") == 9 and op["opcode"] == "vload":
            raw_r9[region["group"]].append(op)
    require(not terms.traps, f"temporal SSA reports possible traps: {terms.traps[:1]}")
    for word, term in memory.words.items():
        if word not in layout.index_words() and word not in layout.value_words():
            require(term == terms.mem(terms.const(word), record=False), f"frame changed at {word}")
    cases = 0
    for group in range(32):
        if compact:
            require(len(reads[group]) == 8, f"missing a D7 gather in group {group}")
        if check_raw_r9:
            require(len(raw_r9[group]) == 8, f"missing a raw R9 gather in group {group}")
        for lane in range(8):
            cursor7 = None
            output = layout.values_p + 8 * group + lane
            previous = terms.mem(terms.const(output), record=False)
            bits = []
            for rnd in range(16):
                if rnd % 11 == 0:
                    bits.clear()
                here = (rnd, group, lane)
                ops = hashes[rnd, group]
                require(ops[0]["opcode"] == "multiply_add", f"unexpected first hash operation at {here}")
                word = values[ops[0]["srcs"][0]["VReg"]["id"]][lane]
                lookup = terms.xor([word, previous, terms.const(MASK if rnd else 0)])
                path = Histories(terms, bits)
                expected = layout.forest_p + len(path.ranks) - 1 + path.ranks
                require(np.all(path.node(lookup) == expected), f"incorrect heap lookup at {here}")
                cases += len(path.ranks)
                if compact and rnd == 7:
                    cursor7 = values[reads[group][lane]["srcs"][0]["VReg"]["id"]][0]
                    require(
                        np.all(path.index(cursor7) == layout.indices_p + 120 + 3 * path.ranks),
                        f"unexpected D7 record address at {here}",
                    )
                if check_raw_r9 and rnd == 9:
                    path7 = Histories(terms, bits[:7])
                    starts7 = path7.index(cursor7)[path.ranks >> 2]
                    b7, b8 = (path.index(bit) for bit in bits[7:9])
                    calculated = (multiplier * starts7 + bias - 2 * b7 - b8) & 0xFFFFFFFF
                    cursor9 = values[raw_r9[group][lane]["srcs"][0]["VReg"]["id"]][0]
                    require(np.all(path.index(cursor9) == calculated), f"R9 affine rebasing failed at {here}")
                    require(np.all(calculated == expected - 7), f"R9 window is not lane seven at {here}")
                    r9_cases += len(path.ranks)
                hashed = reference_hash(terms, word)
                if rnd < 15:
                    previous = values[int(ops[-1]["dest"][1:].split("_")[0])][lane]
                    require(terms.xor([previous, terms.const(MASK)]) == hashed, f"hash body mismatch at {here}")
                    bits.append(terms.binop("&", previous, terms.const(1)))
                else:
                    require(memory.words[output] == hashed, f"final write mismatch at {here}")
    result = {
        "header_words": layout.forest_p,
        "lane_rounds": 4096,
        "path_cases": cases,
        "outputs": 256,
        "checked_d7_payloads": 384 if compact else 0,
        "checked_frame": True,
    }
    if check_raw_r9:
        result["raw_r9_address_cases"] = r9_cases
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("schedule", type=Path)
    parser.add_argument("--compact", action="store_true")
    parser.add_argument("--check-raw-r9", action="store_true")
    args = parser.parse_args()
    blob = args.schedule.read_bytes()
    print(
        json.dumps(
            {
                "ssa_sha256": sha256(blob).hexdigest(),
                "checks": [
                    verify(json.loads(blob), upstream=u, compact=args.compact, check_raw_r9=args.check_raw_r9)
                    for u in (False, True)
                ],
            },
            indent=2,
        )
    )
