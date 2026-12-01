"""Experimental two-lane, three-field record dispatch region.

ABI: selectors s1..s8 (0..7), s9=7, s0=0; the eight records are
24 scalar scratch words s32..s55; outputs are s64..s87 (lane-major).
Temporaries s96..s115 are clobbered. All these slices must be disjoint,
and the caller must prove table contents, lifetime and scratch allocation.
This is a relocatable CFG fragment, not yet emitted by the SSA scheduler.
"""


def materialize(base_pc=0, reverse_records=False):
    if type(base_pc) is not int or not 0 <= base_pc < 2**32 - 264:
        raise ValueError("invalid code relocation")
    # Four pairs, each with 8*8 cases. 64 positions per pair.
    entries = [base_pc + 7 + 64 * j for j in range(4)]
    end = base_pc + 7 + 256
    norm = [("&", 96 + j, 1 + 2 * j, 9) for j in range(4)] + [
        ("&", 100 + j, 2 + 2 * j, 9) for j in range(4)
    ]
    code = [
        {"alu": norm, "load": [("const", 108, entries[0]), ("const", 109, entries[1])]},
        {
            "alu": [("+", 104 + j, 96 + j, 96 + j) for j in range(4)],
            "load": [("const", 110, entries[2]), ("const", 111, entries[3])],
        },
    ]
    for _ in range(2):
        code.append({"alu": [("+", 104 + j, 104 + j, 104 + j) for j in range(4)]})
    code.append({"alu": [("+", 104 + j, 104 + j, 100 + j) for j in range(4)]})
    code.append({"alu": [("+", 112 + j, 104 + j, 108 + j) for j in range(4)]})
    code.append({"flow": [("jump_indirect", 112)]})
    for pair in range(4):
        for key in range(64):
            a, b = divmod(key, 8)
            copies = [
                (
                    "+",
                    64 + 6 * pair + 3 * lane + f,
                    32 + 3 * (7 - record if reverse_records else record) + f,
                    0,
                )
                for lane, record in enumerate((a, b))
                for f in range(3)
            ]
            jump = ("jump", end) if pair == 3 else ("jump_indirect", 113 + pair)
            code.append({"alu": copies, "flow": [jump]})
    assert len(code) == 263
    return tuple(code)


def materialize_from_bits(base_pc=0, reverse_records=False):
    """Include key formation from three caller-proved Boolean vectors.

    Inputs b0,b1,b2 occupy s128..151. Two charged constants, a broadcast,
    and two vector multiply-adds form s1..8 = 4*b0 + 2*b1 + b2. The region
    additionally clobbers s10,s160..175. Those words must be disjoint from
    live values; the input-bit Boolean precondition is a compiler obligation.
    """
    if type(base_pc) is not int or not 0 <= base_pc < 2**32 - 268:
        raise ValueError("invalid code relocation")
    prefix = (
        {"load": [("const", 9, 7), ("const", 10, 2)]},
        {"valu": [("vbroadcast", 160, 10)]},
        {"valu": [("multiply_add", 168, 128, 160, 136)]},
        {"valu": [("multiply_add", 1, 168, 160, 144)]},
    )
    return prefix + materialize(base_pc + len(prefix), reverse_records)


def fragment_for_candidate(candidate, base_pc=0):
    """Materialize a discovered SSA cohort at a logical CFG boundary.

    This does not rewrite the source SSA or allocate physical scratch. The
    returned VReg binding and memory obligations are explicit: callers must
    prove them and map them to the fragment ABI before whole-kernel use.
    """
    bits = candidate.get("bit_vregs")
    fields = candidate.get("field_vregs")
    offsets = candidate.get("record_offsets")
    if (
        not isinstance(bits, list)
        or len(bits) != 3
        or len(set(bits)) != 3
        or not isinstance(fields, list)
        or len(fields) != 8
        or any(len(row) != 3 for row in fields)
        or offsets != [245 - 3 * k for k in range(8)]
    ):
        raise ValueError("unsupported or incomplete SSA candidate")
    return {
        "group": candidate["group"],
        "bit_inputs": tuple(bits),
        "field_outputs": tuple(tuple(row) for row in fields),
        "record_offsets": tuple(offsets),
        "instructions": materialize_from_bits(base_pc, reverse_records=True),
        "obligations": (
            "same record values and order in both layouts",
            "unclobbered 24-word record lifetime",
            "disjoint allocated scratch and live-out bindings",
            "shared-PC schedule and relocation",
            "whole-kernel path and memory replay",
        ),
        "native_emitter_integrated": False,
    }
