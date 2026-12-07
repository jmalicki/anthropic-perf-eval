"""Check the staged packet rows and address circuit on both physical machines."""

import json

import problem
from upstream.tests import frozen_problem

from solve import FIXED_BANKS, MULTIPLIER, block_cover, enumerate_linear, modular_starts, starts

WORDS = 8
MASK = (1 << 32) - 1


class Program:
    def __init__(self):
        self.tape = []
        self.next_word = 0

    def allocate(self, width):
        start = self.next_word
        self.next_word += width
        return start

    def emit(self, engine, *slot):
        self.tape.append({engine: [slot]})

    def result(self, width, engine, opcode, *sources):
        dest = self.allocate(width)
        self.emit(engine, opcode, dest, *sources)
        return dest

    def literal(self, value):
        return self.result(1, "load", "const", value & MASK)

    def vector(self, values):
        dest = self.allocate(WORDS)
        for i, value in enumerate(values):
            self.emit("load", "const", dest + i, value & MASK)
        return dest

    def splat(self, value):
        return self.result(WORDS, "valu", "vbroadcast", self.literal(value))


def payload(depth, row, field):
    return (depth << 24) | (row << 8) | field


def run_case(isa, tree_base, first_rank, choice):
    modular = "low_bias" in choice
    if modular:
        d3, d5 = modular_starts(choice["origin"], choice["low_bias"])
    else:
        d3, d5 = starts(choice["origin"], choice["pitch"], choice["steps"])
    staged = {
        offset + field: payload(depth, row, field)
        for depth, rows, width in ((3, d3, 3), (5, d5, 5))
        for row, offset in enumerate(rows)
        for field in range(width)
    }
    positions = block_cover(staged)
    assert len(positions) == choice["setup_blocks"]
    program = Program()
    tree = program.result(1, "load", "load", program.literal(4))
    indices = program.result(1, "load", "load", program.literal(5))
    for offset in positions:
        address = program.result(1, "flow", "add_imm", indices, offset)
        values = program.vector(staged.get(offset + lane, 0) for lane in range(WORDS))
        program.emit("store", "vstore", address, values)

    ranks = range(first_rank, first_rank + WORDS)
    b = [program.vector((rank >> bit) & 1 for rank in ranks) for bit in range(4, -1, -1)]
    two = program.splat(2)
    pitch = program.splat(choice["pitch"])
    p3_base = program.result(1, "flow", "add_imm", indices, choice["origin"])
    p3_base = program.result(WORDS, "valu", "vbroadcast", p3_base)

    def d3_address():
        j = program.result(WORDS, "valu", "multiply_add", b[0], two, b[1])
        j = program.result(WORDS, "valu", "multiply_add", j, two, b[2])
        return program.result(WORDS, "valu", "multiply_add", j, pitch, p3_base)

    def load(address):
        return [program.result(WORDS, "load", "vload", address + lane) for lane in range(WORDS)]

    p3 = d3_address()
    d3_loaded = load(p3)
    if modular:
        signed_low = program.result(WORDS, "valu", "-", b[4], program.splat(choice["low_bias"]))
        digit = program.result(WORDS, "valu", "multiply_add", b[3], two, signed_low)
        p5 = program.result(WORDS, "valu", "multiply_add", digit, program.splat(5), p3)
    else:
        step = program.result(
            WORDS, "flow", "vselect", b[3], program.splat(choice["steps"][1]), program.splat(choice["steps"][0])
        )
        signed_low = program.result(WORDS, "valu", "-", b[4], two)
        p5 = program.result(WORDS, "valu", "multiply_add", step, signed_low, p3)
    d5_loaded = load(p5)
    if modular:
        multiplier = program.literal(MULTIPLIER)
        first = program.result(1, "flow", "add_imm", indices, d5[0])
        high = program.result(1, "flow", "add_imm", tree, 503)
        product = program.result(1, "alu", "*", first, multiplier)
        bias = program.result(1, "alu", "-", high, product)
        multiplier = program.result(WORDS, "valu", "vbroadcast", multiplier)
        bias = program.result(WORDS, "valu", "vbroadcast", bias)
        p00 = program.result(WORDS, "valu", "multiply_add", p5, multiplier, bias)
    else:
        bias = program.result(1, "flow", "add_imm", tree, 2551)
        bias = program.result(WORDS, "valu", "vbroadcast", bias)
        masked = program.result(WORDS, "valu", "&", p5, program.splat(-16))
        p00 = program.result(WORDS, "valu", "-", bias, masked)
    p01 = program.result(WORDS, "valu", "-", p00, program.splat(8))
    load_rows = {
        "d3": d3_loaded,
        "d5": d5_loaded,
        "d7-0": load(p00),
        "d7-1": load(p01),
        "d14": load(d3_address()),
    }

    slab = tree_base + 2047
    header = [16, 2047, 256, 10, tree_base, slab, slab + 256, slab + 512][:tree_base]
    memory = header + [((offset + 1) * 0x9E3779B9) & MASK for offset in range(2047 + 512)]
    machine = isa.Machine(memory, program.tape, isa.DebugInfo({}))
    machine.run()
    scratch = machine.cores[0].scratch
    for lane, rank in enumerate(ranks):
        expected_d7 = tree_base - 1 + 504 - 16 * rank
        assert scratch[p3 + lane] == slab + d3[rank // 4]
        assert scratch[p5 + lane] == slab + d5[rank]
        assert scratch[p00 + lane] == expected_d7
        assert scratch[p01 + lane] == expected_d7 - 8
        for key, row, fields in (("d3", rank // 4, 3), ("d5", rank, 5)):
            start = load_rows[key][lane]
            depth = int(key[1])
            assert scratch[start : start + fields] == [payload(depth, row, field) for field in range(fields)]
        start = load_rows["d14"][lane]
        assert scratch[start : start + 3] == [payload(3, rank // 4, field) for field in range(3)]
        for low in (0, 1):
            start = load_rows[f"d7-{low}"][lane]
            memory_start = expected_d7 - 8 * low + 5
            assert scratch[start + 5 : start + 8] == memory[memory_start : memory_start + 3]
    assert machine.mem[:slab] == memory[:slab]
    for bank in choice["banks"]:
        assert machine.mem[slab + bank : slab + bank + 8] == memory[slab + bank : slab + bank + 8]
    assert all(machine.mem[slab + address] == value for address, value in staged.items())


def main():
    choices = {
        "masked": enumerate_linear()[0],
        "modular": {"origin": 240, "pitch": 20, "low_bias": 32, "banks": FIXED_BANKS, "setup_blocks": 28},
    }
    for choice in choices.values():
        for isa, tree_base in ((frozen_problem, 7), (problem, 8)):
            for first_rank in range(0, 32, WORDS):
                run_case(isa, tree_base, first_rank, choice)
    print(
        json.dumps(
            {
                "fixtures": choices,
                "header_abis": 2,
                "d5_ranks_per_abi": 32,
                "d7_windows_per_abi": 64,
                "d14_readbacks_per_abi": 32,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
