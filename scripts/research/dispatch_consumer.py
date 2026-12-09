"""Attach a priced R15 prehash consumer to the native R14 dispatch rungs.

The only new inputs are the existing record and hash-state ports. The
consumer reads the original Boolean route implicitly through those ports.
The packet-table pointer P, vector ones and original scratch inputs retain
their rung contract. Hash constants are initialized by actual issues.
"""

from dataclasses import replace
from functools import lru_cache

from problem import HASH_STAGES, myhash
from upstream.problem import HASH_STAGES as FROZEN_HASH_STAGES
from upstream.problem import myhash as frozen_hash
from verification.cfg_dataflow import CfgMachine, Prover, Spec

from . import dispatch_replay as replay_helpers
from . import dispatch_rungs as rung

LITERAL_START = 176
CONSTANT_START = 192
GROUP_START, GROUP_WORDS = 288, 72
WORD_MASK = (1 << 32) - 1


def hash_literals():
    """Coefficients for the frozen six-stage hash after merging its affine pairs."""
    if HASH_STAGES != FROZEN_HASH_STAGES:
        raise ValueError("the two Machine hash specifications differ")
    layouts = [(a, b, c) for a, _, b, c, _ in HASH_STAGES]
    if layouts != [
        ("+", "+", "<<"),
        ("^", "^", ">>"),
        ("+", "+", "<<"),
        ("+", "^", "<<"),
        ("+", "+", "<<"),
        ("^", "^", ">>"),
    ]:
        raise ValueError("unexpected native hash shape")
    c0, c1, c2, c3, c4, c5 = (row[1] for row in HASH_STAGES)
    l0, r1, l2, l3, l4, r5 = (row[4] for row in HASH_STAGES)
    m2 = (1 << l2) + 1
    return (
        (1 << l0) + 1,
        c0,
        c1,
        r1,
        m2,
        (c2 + c3) & WORD_MASK,
        (m2 << l3) & WORD_MASK,
        (c2 << l3) & WORD_MASK,
        (1 << l4) + 1,
        c4,
        c5,
        r5,
    )


def merged_hash(x, literals, binary, fma):
    """Kernel-independent word formula also used to construct the CFG output terms."""
    m0, c0, c1, sh1, m2, left, m3, right, m4, c4, c5, sh5 = literals
    p = fma(x, m0, c0)
    head = binary("^", binary("^", p, c1), binary(">>", p, sh1))
    middle = binary("^", fma(head, m2, left), fma(head, m3, right))
    tail = fma(middle, m4, c4)
    return binary("^", binary("^", tail, c5), binary(">>", tail, sh5))


@lru_cache(maxsize=1)
def prove_hash():
    """Prove the emitted arithmetic against the independent six-stage specification."""
    import z3

    x = z3.BitVec("dispatch_r14_input", 32)

    def binary(op, a, b):
        if op == "^":
            return a ^ b
        if op == "+":
            return a + b
        if op == ">>":
            return z3.LShR(a, b)
        if op == "<<":
            return a * (1 << b.as_long())
        raise ValueError(op)

    literal = lambda value: z3.BitVecVal(value, 32)
    expected = x
    for head_op, constant, join_op, shift_op, amount in HASH_STAGES:
        expected = binary(
            join_op, binary(head_op, expected, literal(constant)), binary(shift_op, expected, literal(amount))
        )
    actual = merged_hash(x, tuple(map(literal, hash_literals())), binary, lambda a, b, c: a * b + c)
    solver = z3.SolverFor("QF_BV")
    solver.set(rlimit=200_000)
    solver.add(z3.simplify(actual != expected, som=True, mul_to_power=True))
    if solver.check() != z3.unsat:
        raise ValueError("merged consumer hash equivalence was not proved")
    return True


def _scratch_used(program, groups):
    used = set(rung.live_ins(groups)) | set(program.constants)
    for bundle in program.code:
        for engine, slots in bundle.items():
            for slot in slots:
                if engine == "store":
                    width = 8 if slot[0] == "vstore" else 1
                    used.add(slot[1])
                    used.update(range(slot[2], slot[2] + width))
                else:
                    reads, writes = rung.access(engine, slot)
                    used.update(reads)
                    used.update(writes)
    return used


def _base(words):
    if len(words) != rung.VLEN or not all(type(w) is int and 0 <= w < rung.SCRATCH for w in words):
        raise ValueError("expected eight scratch word locations")
    return words[0] if list(words) == list(range(words[0], words[0] + rung.VLEN)) else None


def _reload(group, port, header, scratch, eight, sixteen):
    """Reload the node-plus-child or child-only staging layout."""
    indices = header[5]
    c1 = port["c1"]
    if len(c1) != 8 or any(not isinstance(word, tuple) or word[0] != "m" for word in c1):
        raise ValueError("expected eight child-memory ports")
    stride = c1[1][1] - c1[0][1]
    if stride not in (2, 3):
        raise ValueError("unknown dispatch child record width")
    start = indices + 8 * stride * group
    first = c1[0][1] - start
    if not 0 <= first <= stride - 2:
        raise ValueError("child pair lies outside its staged record")
    for field, name in enumerate(("c1", "c2"), first):
        if list(port[name]) != [("m", start + stride * i + field) for i in range(8)]:
            raise ValueError("noncanonical chain child-memory port")
    count = stride
    if start + 8 * count > header[6]:
        raise ValueError("R15 reload leaves the disposable Indices region")

    a = scratch + 64
    window = scratch + 40
    reloads = [("flow", ("add_imm", a, rung.P_WORD, start - indices - 245))]
    reloads.append(("alu", ("+", a + 1, a, eight)))
    if count == 3:
        reloads.append(("alu", ("+", a + 2, a, sixteen)))
    reloads.extend(("load", ("vload", window + 8 * i, a + i)) for i in range(count))
    children = [[window + stride * i + field for i in range(8)] for field in (first, first + 1)]
    return reloads, children


def extend(program, groups, layout):
    """Append an observable, freely retimable R15 consumer to the rung Program.

    Outputs are port["mixed"] for each group. The original x/c1/c2 ports and
    the original empty chain rejoin remain valid. Each new group uses its own
    scratch, so reuse never constrains scheduling between groups.
    """
    if type(groups) is not int or not 1 <= groups <= 4 or set(program.ports) != set(range(groups)):
        raise ValueError("expected one to four dispatch groups")
    header = rung.LAYOUT_HEADERS[layout]
    if program.constants.get(rung.P_WORD) != header[5] + 245 or program.constants.get(0) != 0:
        raise ValueError("consumer requires the matched P and scratch zero live-ins")
    if any(program.constants.get(rung.ONE_VEC + i) != 1 for i in range(8)):
        raise ValueError("consumer requires the fixture's matched vector of ones")
    if set(range(LITERAL_START, GROUP_START + GROUP_WORDS * groups)) & _scratch_used(program, groups):
        raise ValueError("consumer scratch is already in use")
    literals = hash_literals()
    vregs = tuple(CONSTANT_START + 8 * i for i in range(len(literals)))
    ops = []
    for i, (value, vreg) in enumerate(zip(literals, vregs, strict=True)):
        scalar = LITERAL_START + i
        ops.extend([("load", ("const", scalar, value)), ("valu", ("vbroadcast", vreg, scalar))])
    m0, c0, c1, sh1, m2, lb, m3, rb, m4, c4, c5, sh5 = vregs
    sixteen = LITERAL_START + len(literals) - 1
    eight = LITERAL_START + len(literals)
    memory_ports = any(isinstance(port["c1"][0], tuple) for port in program.ports.values())
    if memory_ports:
        ops.append(("load", ("const", eight, 8)))

    ports = {}
    for group, port in sorted(program.ports.items()):
        if "mixed" in port:
            raise ValueError("consumer already attached")
        scratch = GROUP_START + GROUP_WORDS * group
        a, b, c, right, out = (scratch + 8 * i for i in range(5))
        x = _base(port["x"])
        if x is None:
            raise ValueError("R14 XOR result must be contiguous")
        children = [port["c1"], port["c2"]]
        if any(isinstance(w, tuple) for words in children for w in words):
            loads, children = _reload(group, port, header, scratch, eight, sixteen)
            ops.extend(loads)

        ops.extend(
            [
                ("valu", ("multiply_add", a, x, m0, c0)),
                ("valu", ("^", b, a, c1)),
                ("valu", (">>", c, a, sh1)),
                ("valu", ("^", a, b, c)),
                ("valu", ("multiply_add", b, a, m2, lb)),
                ("valu", ("multiply_add", c, a, m3, rb)),
                ("valu", ("^", a, b, c)),
                ("valu", ("multiply_add", b, a, m4, c4)),
                ("valu", (">>", c, b, sh5)),
                ("valu", ("^", a, b, c5)),
                ("valu", ("^", b, a, c)),
                ("valu", ("&", a, b, rung.ONE_VEC)),
            ]
        )
        left_base, right_base = map(_base, children)
        if left_base is not None and right_base is not None:
            ops.extend([("flow", ("vselect", c, a, right_base, left_base)), ("valu", ("^", out, b, c))])
        else:
            # Distribute the hash XOR into the two packed arms. Each lane's
            # scalar XOR both mixes the value and assembles the wide select input.
            for destination, words in zip((c, right), children, strict=True):
                ops.extend(("alu", ("^", destination + i, b + i, w)) for i, w in enumerate(words))
            ops.append(("flow", ("vselect", out, a, right, c)))
        ports[group] = dict(port, mixed=list(range(out, out + 8)))

    suffix = rung.list_schedule(ops)
    start = len(program.code)
    return replace(
        program,
        ports=ports,
        code=[*program.code, *suffix],
        stages=[*program.stages, *([pc] for pc in range(start, start + len(suffix)))],
    )


def mixed_words(terms, program, groups, scratch, memory):
    """R15 prehash words as a pure function of the original ports."""
    literals = tuple(map(terms.const, hash_literals()))

    def field(where):
        return memory[terms.const(where[1])] if isinstance(where, tuple) else scratch[where]

    expected = {}
    for group in range(groups):
        port = program.ports[group]
        both_scratch = all(type(word) is int for key in ("c1", "c2") for word in port[key])
        dense = both_scratch and all(_base(port[key]) is not None for key in ("c1", "c2"))
        for lane, dest in enumerate(port["mixed"]):
            x = scratch[port["x"][lane]]
            hashed = merged_hash(x, literals, terms.binop, terms.fma)
            odd = terms.binop("&", hashed, terms.const(1))
            left, right = field(port["c1"][lane]), field(port["c2"][lane])
            if dense:
                expected[dest] = terms.binop("^", hashed, terms.select(odd, right, left))
            else:
                expected[dest] = terms.select(odd, terms.binop("^", hashed, right), terms.binop("^", hashed, left))
    return expected


def specification(terms, program, groups, *, layout, background=(0, 0, 0, 0)):
    """Direct, standalone full specification using the original table fields."""
    p = rung.LAYOUT_HEADERS[layout][5] + 245
    spec = rung.spec(terms, program, groups, *background, p_value=p)
    spec.scratch.update(mixed_words(terms, program, groups, spec.scratch, spec.memory))
    return spec


def consumer_specification(terms, program, groups, layout):
    """Compose against the final ports proved by dispatch_replay.verify_all_paths.

    The observed port terms occur identically inside the emitted hash, so the
    solver can use congruence. The caller separately proves those same ports
    against the independent record specification, along with the whole frame.
    """
    domains = {
        rung.group_inputs(group)[name] + lane: (0, 1)
        for group in range(groups)
        for name in ("b0", "b1", "b2")
        for lane in range(8)
    }
    observer = CfgMachine(
        terms,
        Prover(terms, domains=domains),
        live_ins=rung.live_ins(groups),
        scratch_constants=program.constants,
        header=rung.LAYOUT_HEADERS[layout],
        tables=program.tables,
        order="pc",
    )
    finals = observer.run(program.code)
    if len(finals) != 1 or observer.findings:
        raise ValueError("could not recover the verified final port terms")
    final = finals[0]
    return Spec(mixed_words(terms, program, groups, final.scratch, final.memory), {})


def expectations(program, groups, memory, scratch):
    """Independent concrete specification using both Machines' six-stage hash."""
    expected = {}
    for group in range(groups):
        ports = rung.group_inputs(group)
        for lane, dest in enumerate(program.ports[group]["mixed"]):
            b0, b1, b2 = (scratch[ports[name] + lane] for name in ("b0", "b1", "b2"))
            record = scratch[rung.P_WORD] - 3 * (4 * b0 + 2 * b1 + b2)
            root, left, right = program.record_fields
            x = scratch[ports["v"] + lane] ^ memory[record + root]
            hashed = myhash(x)
            if hashed != frozen_hash(x):
                raise ValueError("Machines disagree on the expected consumer hash")
            expected["s", dest] = hashed ^ memory[record + (right if hashed & 1 else left)]
    return expected


def verify_all_paths(program, groups, *, layout, background=(0, 0, 0, 0), expected_cycles=None, source_program=None):
    prove_hash()
    return replay_helpers.verify_all_paths(
        program,
        groups,
        layout=layout,
        background=background,
        expected_cycles=expected_cycles,
        source_program=program if source_program is None else source_program,
        specification=lambda terms: consumer_specification(terms, program, groups, layout),
    )


def replay(
    program, groups, *, layout, background=(0, 0, 0, 0), seeds=(0, 67), expected_cycles=None, source_program=None
):
    return replay_helpers.replay(
        program,
        groups,
        layout=layout,
        background=background,
        expected_cycles=expected_cycles,
        source_program=program if source_program is None else source_program,
        seeds=seeds,
        expectations=lambda memory, scratch: expectations(program, groups, memory, scratch),
    )
