"""Positive bank split with an explicit 30-bit payload precondition."""

from collections import Counter
from itertools import product
import json
import random

import problem
from upstream.tests import frozen_problem

WORD = (1 << 32) - 1
LOW = (1 << 30) - 1
MASK = 0xB55A4F09
MULTIPLIER = 4097
SALT = 2127912214
WIDTH = 8


def checked_payloads(rows):
    if len(rows) != WIDTH or any(len(words) != 4 for words in rows):
        raise ValueError("eight complete four-arm records are required")
    if any(not 0 <= word <= LOW for words in rows for word in words):
        raise ValueError("pack requires all source payloads to fit 30 bits")


def make_tape(tagged):
    tape = []

    def issue(engine, slots):
        capacity = problem.SLOT_LIMITS[engine]
        tape.extend({engine: slots[i : i + capacity]} for i in range(0, len(slots), capacity))

    # The fixture supplies ready selector and live data banks in scratch. All
    # arm encodings, selected writes and arithmetic consumers are issued here.
    masks = [MASK & LOW | (case << 30) for case in (0, 2, 1, 3)] if tagged else [MASK]
    issue("load", [("const", 21 + i, value) for i, value in enumerate(masks)])
    literals = [(25, MULTIPLIER), (26, (SALT + ((1 << 31) if tagged else 0)) & WORD)]
    literals.extend([(27, -2), (28, 30), (29, LOW)] if tagged else [(28, -4)])
    issue("load", [("const", reg, value) for reg, value in literals])
    issue("valu", [("vbroadcast", 280 + 8 * (reg - 25), reg) for reg, _ in literals])
    issue(
        "alu",
        [
            ("^", 160 + 8 * case + lane, 128 + 8 * case + lane, 21 + (case if tagged else 0))
            for case in range(4)
            for lane in range(WIDTH)
        ],
    )
    issue("flow", [("vselect", 32, 64, 48, 56), ("vselect", 40, 72, 48, 56)])
    issue("flow", [("vselect", 80, 72, 32, 56)])
    if not tagged:
        issue("flow", [("vselect", 224, 72, 104, 96)])
    # Default, first override, second override, then both.
    for case, routing in enumerate((48, 32, 40, 80)):
        issue("store", [("store", routing + lane, 160 + 8 * case + lane) for lane in range(WIDTH)])
    issue("load", [("vload", 192, 20)])
    if tagged:
        issue("valu", [("&", 200, 192, 312), (">>", 208, 192, 304)])
        issue(
            "valu",
            [
                ("^", 216, 200, 88),
                ("multiply_add", 232, 208, 296, 96),
            ],
        )
    else:
        issue("valu", [("^", 216, 192, 88), ("multiply_add", 232, 64, 304, 224)])
    issue("valu", [("multiply_add", 240, 216, 280, 288)])
    return tape


def run(model, tagged, rows, first, second, hashes):
    checked_payloads(rows)
    image = model.build_mem_image(model.Tree(10, [0] * 2047), model.Input([0] * 8, [0] * 8, 1))
    home, sink = len(image) - 16, len(image) - 8
    tape = make_tape(tagged)
    machine = model.Machine(image, tape, model.DebugInfo(scratch_map={}))
    machine.enable_pause = False
    machine.enable_debug = False
    scratch = machine.cores[0].scratch
    scratch[20] = home
    scratch[48:56] = range(home, home + 8)
    scratch[56:64] = range(sink, sink + 8)
    scratch[64:72] = first
    scratch[72:80] = second
    scratch[88:96] = hashes
    bases = [image[4] + 255 + 8 * lane for lane in range(8)]
    scratch[96:104] = bases
    scratch[104:112] = [base - 2 for base in bases]
    scratch[128:160] = [rows[lane][case] for case in range(4) for lane in range(8)]
    machine.run()
    assert machine.mem[:home] == image[:home]
    assert machine.cycle == len(tape)
    for lane, (high, low) in enumerate(zip(first, second, strict=True)):
        digit = 2 * high + low
        expected_hash_head = ((rows[lane][high + 2 * low] ^ MASK ^ hashes[lane]) * MULTIPLIER + SALT) & WORD
        assert scratch[232 + lane] == bases[lane] - 2 * digit
        assert scratch[240 + lane] == expected_hash_head
    return Counter(engine for bundle in tape for engine, slots in bundle.items() for _ in slots) | {"cycles": len(tape)}


def exact():
    import z3

    x, node = z3.BitVecs("x node", 32)
    for digit in range(4):
        packed = node ^ ((MASK & LOW) | (digit << 30))
        original = (x ^ node ^ MASK) * MULTIPLIER + SALT
        replacement = (x ^ (packed & LOW)) * MULTIPLIER + SALT + (1 << 31)
        proof = z3.Solver()
        proof.add(z3.ULE(node, LOW))
        proof.add(z3.Or(original != replacement, z3.LShR(packed, 30) != digit))
        assert proof.check() == z3.unsat


def main():
    exact()
    rng = random.Random(9241)
    results = {}
    for model in (problem, frozen_problem):
        for predicates in product(range(2), repeat=2):
            rows = [[rng.getrandbits(30) for _ in range(4)] for _ in range(WIDTH)]
            first = [(predicates[0] + (lane // 2)) % 2 for lane in range(8)]
            second = [(predicates[1] + lane) % 2 for lane in range(8)]
            hashes = [rng.getrandbits(32) for _ in range(WIDTH)]
            for tagged in (False, True):
                results[model.__name__, tagged] = run(model, tagged, rows, first, second, hashes)
    out_of_range = [[0] * 4 for _ in range(8)]
    out_of_range[-1][-1] = 1 << 31
    try:
        checked_payloads(out_of_range)
    except ValueError:
        pass
    else:
        raise AssertionError("packing accepted a full-word producer")
    print(json.dumps({f"{abi}/{tagged}": dict(counts) for (abi, tagged), counts in results.items()}, indent=2))


if __name__ == "__main__":
    main()
