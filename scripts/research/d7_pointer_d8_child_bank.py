"""Eight-lane witness for D7 half-anchors and copy-free D8 child selection.

The benchmark's head and hash work is represented by typed live inputs. The
programs are generated from packet geometry and the machine's slot semantics.
"""

import json
import random
from collections import Counter

import problem as local
from upstream.tests import frozen_problem as frozen

LANES = 8
D7_FIRST_NODE = 127
D7_ROW_WIDTH = 3
D5_ROWS = 32
D5_TABLE_START = 288
D5_COMPACT_ROW_WIDTH = 5
BANK_START = D5_TABLE_START + D5_ROWS * D5_COMPACT_ROW_WIDTH + 1
BANK_WIDTH = 19
C5 = frozen.HASH_STAGES[-1][1]

PACKET5 = 32
PACKET7 = 160
BIT5, BIT6, BIT7 = 288, 296, 304
HASH6, HASH7 = 312, 320
BASE, ZERO, MINUS_WIDTH = 328, 329, 330
ADDRESSES, OFFSETS, CHOSEN = 336, 352, 368
HALF, POINTER, MIX7, MIX8 = 376, 384, 392, 400
LEFT, RIGHT, P0, P1, P2, P3, T0, T1 = range(408, 472, LANES)
OVERLAP_ROWS = 480, 496


def batches(engine, slots):
    capacity = frozen.SLOT_LIMITS[engine]
    return [{engine: slots[i : i + capacity]} for i in range(0, len(slots), capacity)]


def route(rows, bit, output):
    """Move source[0] if bit=1 else source[1] into each bank output lane."""
    # Ascending even stores preserve earlier even targets: the next write
    # starts at least one word beyond the previous target. Odd repairs follow.
    wide = [("vstore", CHOSEN + i, rows[i]) for i in range(0, LANES, 2)]
    default = [("store", ADDRESSES + i, rows[i] + 1) for i in range(1, LANES, 2)]
    override = [("store", CHOSEN + i, rows[i]) for i in range(1, LANES, 2)]
    return [
        {"flow": [("vselect", CHOSEN, bit, ADDRESSES, ADDRESSES + LANES)]},
        *({"store": [slot]} for slot in wide),
        *batches("store", default),
        *batches("store", override),
        {"load": [("vload", output, ADDRESSES)]},
    ]


def bank_setup():
    # Bank-relative offsets [-1, 14) cover the wide writes. Four distinct
    # false sinks [14, 18) make the paired scalar stores nonconflicting.
    offsets = [*range(LANES), *(i - 1 if i % 2 == 0 else 14 + i // 2 for i in range(LANES))]
    constants = [("const", OFFSETS + i, BANK_START + offset) for i, offset in enumerate(offsets)]
    constants.append(("const", MINUS_WIDTH, (-D7_ROW_WIDTH) & 0xFFFFFFFF))
    adds = [("+", ADDRESSES + i, BASE, OFFSETS + i) for i in range(len(offsets))]
    return [*batches("load", constants), *batches("alu", adds), {"valu": [("vbroadcast", P0, MINUS_WIDTH)]}]


def copies(destinations, rows):
    return [("+", dest + i, row + col, ZERO) for col, dest in enumerate(destinations) for i, row in enumerate(rows)]


def programs():
    # Both variants receive already-loaded D5 windows. They issue the same
    # D7 gathers and the same node XORs at the D7 and D8 hash-input cutpoints.
    old5 = [PACKET5 + 16 * i + 4 for i in range(LANES)]
    new5 = [PACKET5 + 16 * i + 6 for i in range(LANES)]
    child7 = [PACKET7 + 16 * i + 6 for i in range(LANES)]
    d7 = batches("load", [("vload", PACKET7 + 16 * i, POINTER + i) for i in range(LANES)])
    mix7 = {"alu": [("^", MIX7 + i, HASH6 + i, PACKET7 + 16 * i + 5) for i in range(LANES)]}

    direct = [
        *batches("alu", copies([P0, P1, P2, P3], old5)),
        {"flow": [("vselect", T0, BIT5, P0, P2)]},
        {"flow": [("vselect", T1, BIT5, P1, P3)]},
        {"flow": [("vselect", POINTER, BIT6, T0, T1)]},
        *d7,
        mix7,
        *batches("alu", copies([LEFT, RIGHT], child7)),
        {"flow": [("vselect", HALF, BIT7, LEFT, RIGHT)]},
        {"valu": [("^", MIX8, HASH7, HALF)]},
    ]
    bank = [
        *route(new5, BIT5, HALF),
        {"valu": [("multiply_add", POINTER, BIT6, P0, HALF)]},
        *d7,
        mix7,
        *route(child7, BIT7, HALF),
        {"valu": [("^", MIX8, HASH7, HALF)]},
    ]
    # Each four-item stream leaves its child pairs at stride two. Read the
    # previous parent at offset two before the next VLOAD commits over it.
    row = [OVERLAP_ROWS[i % 2] + (i & ~1) for i in range(LANES)]
    fetch = [("vload", row[i], POINTER + i) for i in range(LANES)]
    xor7 = [("^", MIX7 + i, HASH6 + i, row[i] + 2) for i in range(LANES)]
    overlap = [
        *route(new5, BIT5, HALF),
        {"valu": [("multiply_add", POINTER, BIT6, P0, HALF)]},
        {"load": fetch[:2]},
        *({"load": fetch[i : i + 2], "alu": xor7[i - 2 : i]} for i in range(2, LANES, 2)),
        {"alu": xor7[-2:]},
        {"flow": [("vselect", LEFT, BIT7, OVERLAP_ROWS[0], OVERLAP_ROWS[0] + 1)]},
        {"flow": [("vselect", RIGHT, BIT7, OVERLAP_ROWS[1] - 1, OVERLAP_ROWS[1])]},
        {"alu": [("^", MIX8 + i, HASH7 + i, (RIGHT if i % 2 else LEFT) + i) for i in range(LANES)]},
    ]
    return direct, bank, overlap


def d7_start(indices, position):
    # The first forty rows borrow the tree tail. The others continue across
    # the Indices boundary with no hole, and each vload reads at offset five.
    return indices - 125 + D7_ROW_WIDTH * position


def fixture(indices, *, overlap=False):
    rng = random.Random(1009)
    memory = [rng.getrandbits(32) for _ in range(indices + 512)]
    rows = []
    for node in range(128):
        row = [rng.getrandbits(32) for _ in range(3)]
        start = d7_start(indices, node) + 5
        assert start == (indices - 120 + 3 * node if node < 40 else indices + 3 * (node - 40))
        # The native packet XOR uses the bias in both operands. The scratch
        # overlap version reorders the physical record and reads it forward.
        fields = (row[1], row[2], row[0]) if overlap else row
        memory[start : start + 3] = [value ^ C5 for value in fields]
        rows.append(row)
    return memory, rows


def replay(isa, code, memory, rows, indices, parents, masks, *, bank, overlap=False):
    m = isa.Machine(memory.copy(), code, isa.DebugInfo({}))
    m.enable_pause = m.enable_debug = False
    s = m.cores[0].scratch
    s[BASE] = indices
    s[PACKET5:PACKET7] = [0xCE000000 + i for i in range(PACKET7 - PACKET5)]
    for i, parent in enumerate(parents):
        left5, left6, left7 = [(mask >> i) & 1 for mask in masks]
        s[BIT5 + i], s[BIT6 + i], s[BIT7 + i] = left5, left6, left7
        s[HASH6 + i] = (0x9ABCDEF0 + (i << 1)) | left6
        s[HASH7 + i] = (0xDEADBEE0 + (i << 1)) | left7
        # Packet5 field layout keeps the D5 parent and both D6 children in
        # both versions. Given the loaded windows, they have identical data.
        words = [0x70000000 + 8 * parent + j for j in range(3)]
        anchors = [d7_start(indices, 4 * parent + j) + (5 if overlap else 0) for j in range(4)]
        base = PACKET5 + 16 * i
        if bank:
            s[base + 3 : base + 8] = [*words, anchors[1], anchors[3]]
            assert s[base + 3 : base + 6] == words
        else:
            s[base + 1 : base + 8] = [*words, *anchors]
            assert s[base + 1 : base + 4] == words
    m.run()
    expected_pointer, mix7, mix8 = [], [], []
    for i, parent in enumerate(parents):
        left5, left6, left7 = [(mask >> i) & 1 for mask in masks]
        # Compute using the binary heap child relation from the semantic
        # parent positions, with no dependence on the selected anchor.
        idx5 = 31 + parent
        idx6 = 2 * idx5 + 2 - left5
        idx7 = 2 * idx6 + 2 - left6
        pos7 = idx7 - D7_FIRST_NODE
        expected_pointer.append(d7_start(indices, pos7) + (5 if overlap else 0))
        node, child_l, child_r = rows[pos7]
        mix7.append((s[HASH6 + i] ^ C5) ^ node)
        mix8.append((s[HASH7 + i] ^ C5) ^ (child_l if left7 else child_r))
    assert s[POINTER : POINTER + LANES] == expected_pointer
    assert s[MIX7 : MIX7 + LANES] == mix7
    assert s[MIX8 : MIX8 + LANES] == mix8
    lo, hi = indices + BANK_START - 1, indices + BANK_START - 1 + BANK_WIDTH
    assert m.mem[:lo] == memory[:lo] and m.mem[hi:] == memory[hi:]
    if not bank:
        assert m.mem == memory


def check_forward_d9_rebase(header, indices):
    """Enumerate both D7 layouts and prove their D9 and D10 address ports."""
    modulus = 1 << 32
    scale = 4 * pow(D7_ROW_WIDTH, -1, modulus) % modulus
    assert (scale, (-5 * scale) % modulus) == (0xAAAAAAAC, 0xAAAAAAA4)
    old_base = d7_start(indices, 0)
    d9_base = header + ((1 << 9) - 1) - 7
    old_words, forward_words = set(), set()
    for parent in range(128):
        old = d7_start(indices, parent)
        old_words.update(range(old, old + LANES))
        forward_words.update(range(old + 5, old + 5 + LANES))
        for digit in range(4):
            adjustment = d9_base + 3 - digit - scale * old_base
            idx9 = (1 << 9) - 1 + 4 * parent + 3 - digit
            expect = header + idx9 - 7
            assert (old * scale + adjustment) % modulus == expect
            forward = ((old + 5) * scale + adjustment - 5 * scale) % modulus
            assert forward == expect
            for left in (0, 1):
                idx10 = 2 * idx9 + 2 - left
                assert (2 * forward + 9 - header - left) % modulus == header + idx10 - 7
    assert old_words == set(range(indices - 125, indices + 264))
    assert forward_words == set(range(indices - 120, indices + 269))


def all_router_masks(isa, indices, memory, setup):
    sources = [PACKET5 + 16 * i for i in range(LANES)]
    payload = [[256 * i + j for j in range(LANES)] for i in range(LANES)]
    code = [*setup, *route(sources, BIT5, HALF)]
    start = indices + BANK_START
    for mask in range(1 << LANES):
        m = isa.Machine(memory.copy(), code, isa.DebugInfo({}))
        m.enable_pause = m.enable_debug = False
        s = m.cores[0].scratch
        s[BASE] = indices
        expected_mem = memory.copy()
        for i, words in enumerate(payload):
            bit = (mask >> i) & 1
            s[BIT5 + i] = bit
            s[sources[i] : sources[i] + LANES] = words
            if i % 2 == 0:
                at = start + i - (1 - bit)
                expected_mem[at : at + LANES] = words
        for i in range(1, LANES, 2):
            expected_mem[start + i] = payload[i][1]
        for i in range(1, LANES, 2):
            at = i if mask >> i & 1 else 14 + i // 2
            expected_mem[start + at] = payload[i][0]
        m.run()
        assert m.mem == expected_mem
        assert s[HALF : HALF + LANES] == [words[1 - (mask >> i & 1)] for i, words in enumerate(payload)]


def counts(code):
    result = Counter({engine: 0 for engine in ("load", "store", "flow", "alu", "valu")})
    for bundle in code:
        for engine, slots in bundle.items():
            result[engine] += len(slots)
    return dict(result, arith=result["alu"] + LANES * result["valu"])


def main():
    direct, bank, overlap = programs()
    setup = bank_setup()
    assert C5 & 1  # Lazy-state parity selects the left child.
    for header, isa in ((7, frozen), (8, local)):
        indices = header + 2047
        memory, rows = fixture(indices)
        forward, forward_rows = fixture(indices, overlap=True)
        assert rows == forward_rows
        check_forward_d9_rebase(header, indices)
        all_router_masks(isa, indices, memory, setup)
        for parent in range(D5_ROWS):
            # Each group covers all eight combinations of the three bits.
            # Rotating the masks exercises every branch combination per lane
            # and every one of the 128 D7 VLOAD starts, including the seam.
            for rotation in range(LANES):
                masks = tuple(sum((((i + rotation) >> b) & 1) << i for i in range(LANES)) for b in range(3))
                parents = tuple((parent + i) % D5_ROWS for i in range(LANES))
                replay(isa, direct, memory, rows, indices, parents, masks, bank=False)
                replay(isa, [*setup, *bank], memory, rows, indices, parents, masks, bank=True)
                replay(isa, [*setup, *overlap], forward, rows, indices, parents, masks, bank=True, overlap=True)
    baseline, once = counts(direct), counts(setup)
    candidates = {}
    for name, code in (("two_bank_transfers", bank), ("bank_then_scratch_overlap", overlap)):
        per_group = counts(code)
        scaled = {engine: D5_ROWS * (per_group[engine] - baseline[engine]) + once[engine] for engine in baseline}
        candidates[name] = {"per_group": per_group, "delta_at_32_groups": scaled}
    print(
        json.dumps(
            {
                "abis": [7, 8],
                "router_masks_per_abi": 256,
                "composed_cases_per_abi": D5_ROWS * LANES,
                "d9_address_cases_per_abi": 128 * 4,
                "d10_address_cases_per_abi": 128 * 4 * 2,
                "direct_per_group": baseline,
                "bank_shared_setup": once,
                "candidates": candidates,
                "bank_lease_words": BANK_WIDTH,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
