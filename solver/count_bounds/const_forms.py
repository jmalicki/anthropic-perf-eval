"""Choice producer for scalar-constant sites and vector-constant (broadcast) sites.

Constant sites are the ConstChoice ops of a scheduler output JSON (``opcode == const_choice``).
Their key is ``ssa:<id>`` (``sites[].id`` is the decimal id, interface v1 section 1) and the
baseline is ``load``. The alternatives come from the emitter, not from this module: the Rust
emitter lists them on the op (``SsaOp::const_alternatives``) and the JSON exports the ones the
CP-SAT model can take as ``const_encodings`` (``load``, ``add_imm`` and ALU derivations whose
operand constants are produced by some op). This module only turns that list into instance
alternatives:

- ``load``: one LOAD op.
- ``add_imm``: one FLOW op (it reads the hardware zero, which has no producer and no edge).
- ``alu:<opcode>:<a>:<b>``: one ALU op reading the producers of the constant values ``a`` and
  ``b``. The producer is either another site of the instance (``site:<id>``) or an op before the
  window (an input ready at its source cycle + 1). The emitter only offers values already
  emitted, so the reads form no cycle.

Vector forms (``vector_alternatives``; NOT taken by the Rust model, so NOT materialisable
today): the vector constant of a ``vbroadcast`` can instead be derived on the vector ALU from two
other broadcast vectors (``valu_derive:<opcode>:<A>:<B>``, one VALU op). ``mem_built`` (store
the scalar 8 times, vload) is refused: it needs a memory lease (interface v1 section 4).
Lifetimes: every alternative that reads another site's output (``site:<id>``) or an input names it
in ``preds``, and all three models (Stage 2, ``validate``) keep a value live to the last read among
its readers and the preds of the chosen alternatives, so an ALU derivation extends its operands'
lifetimes; Stage 1 drops scratch, which keeps it a relaxation.

Value relations are checked on 32-bit words (``check_relation``), never trusted from the list.
"""
from __future__ import annotations

from .instance import SITE_PRED

WORD = 32
MASK = (1 << WORD) - 1

# ALU opcodes of ConstEncoding and the VALU opcodes the vector forms may use.
ALU_OPS = {
    "add": lambda a, b: (a + b) & MASK,
    "sub": lambda a, b: (a - b) & MASK,
    "mul": lambda a, b: (a * b) & MASK,
    "shl": lambda a, b: (a << b) & MASK if b < WORD else 0,  # simulator: (a << b) % 2**32
}
VALU_OPS = {
    "add": ALU_OPS["add"],
    "sub": ALU_OPS["sub"],
    "xor": lambda a, b: a ^ b,
    "or": lambda a, b: a | b,
}
# A vector shift needs the shift amount as a vector too, and a vector multiply is not a VALU op.
BASELINE = "load"


def wrap(value):
    """The 32-bit word a signed or unsigned constant denotes."""
    return value & MASK


def check_relation(opcode, a, b, target, ops=ALU_OPS):
    """True iff ``a opcode b == target`` over 32-bit words."""
    return ops[opcode](wrap(a), wrap(b)) == wrap(target)


def const_value(op):
    """The constant a ``const_choice`` op materialises (its immediate)."""
    (src,) = op["srcs"]
    return wrap(src["Imm"])


def producers_by_value(ssa_ops):
    """``{value: op id}`` of the op producing each constant (ConstChoice or plain constant op)."""
    out = {}
    for o in ssa_ops:
        if o["opcode"] == "const_choice" or (o["opcode"] in ("const", "load") and len(o["srcs"]) == 1
                                              and "Imm" in o["srcs"][0] and o["engine"] == "load"
                                              and o.get("var_type") == "constant"):
            out.setdefault(const_value(o), o["id"])
    return out


def const_alternatives(op, producer_of, resolve):
    """``{encoding: alternative}`` for one ConstChoice op, or ``None`` when the JSON has no list.

    ``producer_of`` maps a constant value to the producing op id; ``resolve(op_id)`` returns the
    pred name for that producer (``"site:<id>"`` in the window or an input name) or ``None`` when
    it cannot be named, in which case that derivation is left out only if the model cannot take it
    either: the caller must refuse the window instead, so ``resolve`` raises rather than returns None.
    """
    encodings = op.get("const_encodings")
    if encodings is None:
        return None
    target = const_value(op)
    alts = {}
    for e in encodings:
        if e["enc"] == "load":
            alts["load"] = {"ops": [{"id": "op", "engine": "load", "preds": []}], "out": "op"}
        elif e["enc"] == "add_imm":
            alts["add_imm"] = {"ops": [{"id": "op", "engine": "flow", "preds": []}], "out": "op"}
        elif e["enc"] == "alu":
            a, b = e["reads"]
            if not check_relation(e["opcode"], a, b, target):
                raise ValueError(f"const {op['id']}: {e['opcode']}({a}, {b}) is not {target}")
            preds = []
            for v in (a, b):
                p = producer_of[wrap(v)]
                if p == op["id"]:
                    raise ValueError(f"const {op['id']}: derivation reads itself")
                name = resolve(p)
                if name not in preds:
                    preds.append(name)
            alts[f"alu:{e['opcode']}:{wrap(a)}:{wrap(b)}"] = {
                "ops": [{"id": "op", "engine": "alu", "preds": preds}], "out": "op"}
        else:
            raise ValueError(f"const {op['id']}: unknown encoding {e}")
    if BASELINE not in alts:
        raise ValueError(f"const {op['id']}: no load alternative")
    return alts


LOWERED_OPCODE = {"+": "add", "-": "sub", "*": "mul", "<<": "shl"}
COMMUTATIVE = {"add", "mul"}


class SourceNotInModel(ValueError):
    """The source's ALU derivation is not one of the alternatives the model offers."""


def _vreg_key(dest):
    """The ``vreg_to_addr`` key of an SSA dest name such as ``v16_s``."""
    width = {"s": "Scalar", "v": "Vector"}[dest[-1]]
    return f"VReg {{ id: {int(dest[1:-2])}, width: {width} }}"


def source_alu_encoding(op, lowered, d, producer_of):
    """The alternative name (``alu:<op>:<a>:<b>``) of the ALU op a source placement used for ConstChoice
    ``op``, found by the scratch words the lowered op reads (``slot`` = ``[opcode, dest, left, right]``)
    against the words of the operand producers. Refuses, never guesses: a derivation the emitter did not
    list (the greedy's own ``a + b`` of two live constants), no unique match, or an operand whose
    word is not the producer's.
    """
    from .from_ssa import CutRefused  # local: from_ssa imports this module
    opcode = LOWERED_OPCODE.get(lowered["opcode"])
    try:
        _, _, left, right = lowered["slot"]
        left, right = int(left), int(right)
    except (KeyError, ValueError):
        raise CutRefused(f"const {op['id']}: lowered ALU op has no operand words") from None
    ssa = {o["id"]: o for o in d["ssa_ops"]}
    addr = d["vreg_to_addr"]
    matches = set()
    for e in op.get("const_encodings", []):
        if e["enc"] != "alu" or e["opcode"] != opcode:
            continue
        a, b = (wrap(v) for v in e["reads"])
        try:
            wa, wb = (addr[_vreg_key(ssa[producer_of[v]]["dest"])] for v in (a, b))
        except KeyError:
            continue
        if (wa, wb) == (left, right) or (opcode in COMMUTATIVE and (wb, wa) == (left, right)):
            matches.add(f"alu:{e['opcode']}:{a}:{b}")
    if len(matches) != 1:
        raise CutRefused(f"const {op['id']}: the source's ALU derivation ({lowered['opcode']} of words "
                         f"{left}, {right}) is not one of the model's listed derivations "
                         f"({'ambiguous' if matches else 'none match'}); the greedy's own derivations of live "
                         "constants are outside the scheduler's alternatives")
    return matches.pop()


def derivable_pairs(values, target, ops=VALU_OPS):
    """Every ``(opcode, a, b)`` over ``values`` (a, b distinct sites' values, a may equal b only
    for sites that are distinct) with ``a opcode b == target``; the exhaustive form of the matcher
    the extended vector forms use. Commutative opcodes are listed once, in sorted operand order."""
    out = []
    items = sorted(values.items())
    for name, fn in sorted(ops.items()):
        for ia, (ka, va) in enumerate(items):
            for ib, (kb, vb) in enumerate(items):
                if ka == kb:
                    continue
                if name in ("add", "xor", "or") and ia > ib:
                    continue
                if fn(va, vb) == wrap(target):
                    out.append((name, ka, kb))
    return out


class NotModelled(ValueError):
    """A form the instance format (interface v1) cannot describe; the producer refuses it."""


def vector_alternatives(bcast_site, values, target, shiftable=False, forms=("valu_derive",)):
    """Alternatives of the broadcast site ``bcast_site`` of the scalar constant ``target``:
    the baseline ``vbroadcast`` (one VALU op reading the scalar site) plus ``valu_derive:<op>:<A>:<B>``
    (one VALU op reading the vectors of two other broadcast sites; ``values`` maps their ids to
    constants, and only EARLIER sites may be passed so that the reads form no cycle).

    ``shiftable``: whether the run lets VALU add/sub/xor/or run as 8 ALU ops (the derive op then
    carries ``shiftable``, as every VALU op of its opcode does in ``from_ssa``).

    ``mem_built`` (8 scalar stores and a vload) is REFUSED with ``NotModelled``: the stores write a
    memory block that the vload must read unclobbered, a lease (interface v1 section 4), and the
    store addresses are further constants; describing it without them would undercharge it.
    Both derived forms are NOT materialisable: the emitter has no switch for them.
    """
    if "mem_built" in forms:
        raise NotModelled("mem_built needs a lease on its memory block and address constants (interface v1 section 4)")
    scalar = f"{SITE_PRED}{bcast_site['scalar']}"
    alts = {"vbroadcast": {"ops": [{"id": "op", "engine": "valu", "preds": [scalar], "words": 8}], "out": "op"}}
    if "valu_derive" in forms:
        for opcode, a, b in derivable_pairs(values, target):
            op = {"id": "op", "engine": "valu", "preds": [f"{SITE_PRED}{a}", f"{SITE_PRED}{b}"], "words": 8}
            if shiftable:
                op["shiftable"] = True
            alts[f"valu_derive:{opcode}:{a}:{b}"] = {"ops": [op], "out": "op"}
    return alts
