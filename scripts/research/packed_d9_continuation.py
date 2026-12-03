"""Verify and price a packed physical pointer and D9 rank on signed packets."""

from __future__ import annotations

from collections import Counter
from itertools import product
import json
from typing import Any

from problem import SCRATCH_SIZE, VLEN

WORD = 1 << 32
HIGH = 1 << 16
LOW_MASK = HIGH - 1
SIGMA = 32 * pow(15, -1, HIGH) % HIGH
TAU = 4 * pow(3, -1, HIGH) % HIGH
D5_TAG_BIAS = 8 + 24 * SIGMA
D7_TAG_BIAS = 12
TAG_BIAS = D5_TAG_BIAS + D7_TAG_BIAS


def tagged(value, high):
    return (value + HIGH * high) % WORD


class Fragment:
    """Emit real machine slots and keep setup, routing and diagnostic costs distinct."""

    def __init__(self):
        self.program = []
        self.counts = Counter()
        self.fields = {}
        self.next_word = 0
        self.constants = {}
        self.loads = []

    def allocate(self, name, width):
        address = self.next_word
        self.fields[name] = address
        self.next_word += width
        if self.next_word > SCRATCH_SIZE:
            raise ValueError("diagnostic scratch exhausted")
        return address

    def emit(self, phase, engine, slot):
        self.program.append({engine: [slot]})
        self.counts[phase, engine] += 1

    def scalar(self, value):
        key = "scalar", value % WORD
        if key not in self.constants:
            address = self.allocate(str(key), 1)
            self.emit("setup", "load", ["const", address, key[1]])
            self.constants[key] = address
        return self.constants[key]

    def vector(self, value):
        key = "vector", value % WORD
        if key not in self.constants:
            self.constants[key] = self.operation("setup", "valu", str(key), "vbroadcast", self.scalar(value))
        return self.constants[key]

    def operation(self, phase, engine, name, opcode, *args):
        address = self.allocate(name, VLEN if engine == "valu" or opcode == "vselect" else 1)
        self.emit(phase, engine, [opcode, address, *args])
        return address

    def input_vector(self, name, values):
        address = self.allocate(name, VLEN)
        for i, value in enumerate(values):
            self.emit("probe", "load", ["const", address + i, value])
        return address

    def scalar_reads(self, addresses):
        output = self.allocate("raw9_nodes", VLEN)
        for lane in range(VLEN):
            self.emit("raw", "load", ["load", output + lane, addresses + lane])

    def packet_reads(self, addresses):
        output = self.allocate(f"packet{len(self.loads)}", VLEN)
        for lane in range(VLEN):
            self.emit("packet", "load", ["vload", output, addresses + lane])
            self.loads.append(addresses + lane)


def lower(rows, pitch, packed, live_bit):
    lowered = Fragment()
    # Bits are mirrored, one for left. High hash bits vary across diagnostic lanes.
    input_names = ("g", "b3", "b4", "b5", "b6", "b7", "b8", "hash6")
    inputs = {
        name: lowered.input_vector(name, values)
        for name, values in zip(input_names, zip(*rows, strict=True), strict=True)
        if name != "b6" or live_bit
    }
    g, b3, b4, b5, b7, b8, hash6 = (inputs[name] for name in ("g", "b3", "b4", "b5", "b7", "b8", "hash6"))
    b6 = inputs.get("b6")
    forest = lowered.operation("setup", "load", "forest", "load", lowered.scalar(4))
    offset = 25 if pitch == 64 else 30

    def valu(name, opcode, *args):
        return lowered.operation("body", "valu", name, opcode, *args)

    def select(name, predicate, yes, no):
        return lowered.operation("body", "flow", name, "vselect", predicate, lowered.vector(yes), lowered.vector(no))

    def address(name, word):
        if packed:
            word = valu(name, "&", word, lowered.vector(LOW_MASK))
        else:
            lowered.fields[name] = word
        lowered.packet_reads(word)

    if packed:
        shifted = lowered.operation("setup", "alu", "shifted_forest", "<<", forest, lowered.scalar(16))
        joined = lowered.operation("setup", "alu", "both_forests", "+", shifted, forest)
        base = lowered.operation(
            "setup", "alu", "packed_base", "+", joined, lowered.scalar(tagged(2047 + offset, 574 - TAG_BIAS))
        )
        pitch_operand = tagged(pitch, 64)
    else:
        base = lowered.operation("setup", "flow", "physical_base", "add_imm", forest, 2047 + offset)
        pitch_operand = pitch
    broadcast = lowered.operation("setup", "valu", "p3_base", "vbroadcast", base)
    p3 = valu("p3_word", "multiply_add", g, lowered.vector(pitch_operand), broadcast)
    address("p3", p3)

    amplitude = select("amplitude", b3, tagged(9, 8) if packed else 9, tagged(24, 8) if packed else 24)
    direction = select("direction", b4, tagged(-1, SIGMA) if packed else -1, tagged(1, SIGMA) if packed else 1)
    p5 = valu("p5_word", "multiply_add", amplitude, direction, p3)
    address("p5", p5)

    stride = select("stride", b5, tagged(-3, -4) if packed else -3, tagged(3, -4) if packed else 3)
    if packed:
        if b6 is None:
            b6 = valu("normalized_b6", "&", hash6, lowered.vector(1))
        signed = valu("signed_b6", "+", b6, lowered.vector(tagged(-2, TAU)))
    elif b6 is None:
        signed = valu("signed_b6", "|", hash6, lowered.vector(-2))
    else:
        signed = valu("signed_b6", "+", b6, lowered.vector(-2))
    p7 = valu("p7_word", "multiply_add", stride, signed, p5)
    address("p7", p7)

    if packed:
        prefix = valu("prefix", ">>", p7, lowered.vector(16))
    else:
        top = valu("rank3", "multiply_add", b3, lowered.vector(2), b4)
        bottom = valu("rank5", "multiply_add", b5, lowered.vector(2), signed)
        if pitch == 64:
            origin = valu("raw_origin", "+", p3, lowered.vector(566 - 2047 - offset))
        else:
            multiplier = 64 * pow(63, -1, WORD) % WORD
            runtime_bias = lowered.operation(
                "setup", "alu", "raw_header_bias", "*", forest, lowered.scalar(1 - multiplier)
            )
            base9 = lowered.operation(
                "setup", "alu", "raw_scalar", "+", runtime_bias, lowered.scalar(566 - multiplier * (2047 + offset))
            )
            bias = lowered.operation("setup", "valu", "raw_base", "vbroadcast", base9)
            origin = valu("raw_origin", "multiply_add", p3, lowered.vector(multiplier), bias)
        high_prefix = valu("high_prefix", "multiply_add", top, lowered.vector(-16), origin)
        prefix = valu("prefix", "multiply_add", bottom, lowered.vector(-4), high_prefix)
    partial = valu("penultimate", "multiply_add", b7, lowered.vector(-2), prefix)
    raw9 = valu("raw9", "-", partial, b8)
    lowered.scalar_reads(raw9)
    return lowered


def replay(model: Any, pitch, packed, live_bit):
    from random import Random

    if pitch not in (63, 64):
        raise ValueError("expected the pitch-63 or pitch-64 comparison")
    tree = model.Tree(10, list(range(2047)))
    memory = model.build_mem_image(tree, model.Input([0] * 256, [0] * 256, 16))
    forest, index = memory[4], memory[5]
    rng = Random(739)
    cases = [(*case, (rng.getrandbits(31) << 1) | case[4]) for case in product(range(8), *(range(2),) * 6)]
    counts = None
    for group in range(0, len(cases), VLEN):
        rows = cases[group : group + VLEN]
        lowered = lower(rows, pitch, packed, live_bit)
        cpu = model.Machine(memory, lowered.program, model.DebugInfo({}))
        cpu.run()
        scratch = cpu.cores[0].scratch
        checked = ("p3", "p5", "p7", "prefix", "raw9")
        for lane, (g, b3, b4, b5, b6, b7, b8, _) in enumerate(rows):
            p3 = index + (25 if pitch == 64 else 30) + pitch * g
            p5 = p3 + (24 - 15 * b3) * (1 - 2 * b4)
            p7 = p5 + (3 - 6 * b5) * (b6 - 2)
            prefix = forest + 574 + 64 * g - 32 * b3 - 16 * b4 - 8 * b5 - 4 * b6
            expected = (p3, p5, p7, prefix, prefix - 2 * b7 - b8)
            if tuple(scratch[lowered.fields[name] + lane] for name in checked) != expected:
                raise ValueError("physical address or D9 prefix mismatch")
            if scratch[lowered.fields["raw9_nodes"] + lane] != expected[-1] - forest:
                raise ValueError("raw D9 consumer loaded a different tree node")
            if packed:
                high3 = 64 * g + forest + 574 - TAG_BIAS
                highs = (high3, high3 + D5_TAG_BIAS - 32 * b3 - 16 * b4, prefix)
                for name, address, high in zip(checked[:3], expected[:3], highs, strict=True):
                    word = scratch[lowered.fields[name + "_word"] + lane]
                    if word != tagged(address, high):
                        raise ValueError("intermediate packed field mismatch")
        if counts is not None and counts != lowered.counts:
            raise ValueError("emission credit depends on the test paths")
        counts = lowered.counts
    assert counts is not None
    return {
        "header_words": forest,
        "pitch": pitch,
        "packed": packed,
        "live_bit": live_bit,
        "paths": len(cases),
        "body": {engine: n for (phase, engine), n in counts.items() if phase == "body"},
        "setup": {engine: n for (phase, engine), n in counts.items() if phase == "setup"},
        "packet_load_slots": counts["packet", "load"],
        "raw_consumer_load_slots": counts["raw", "load"],
    }


def main():
    import problem
    from upstream.tests import frozen_problem

    print(
        json.dumps(
            [
                replay(model, pitch, packed, live_bit)
                for model, pitch, packed, live_bit in product(
                    (frozen_problem, problem), (63, 64), (False, True), (False, True)
                )
            ],
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
