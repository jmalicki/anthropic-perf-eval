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

Extended forms (``forms`` contains ``"extended"``; NOT taken by the Rust model, so NOT
materialisable today): for a ``vbroadcast`` whose scalar constant is read by that broadcast
alone, the vector constant can instead be derived on the vector ALU from two other broadcast
vectors (``valu_derive:<opcode>:<A>:<B>``, one VALU op) or built in memory (``mem_built``:
8 scalar stores and one vload). These are listed so the interface carries every form; a
certificate that forces one of them cannot be materialised and is refused by the consumer.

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


def vector_alternatives(bcast_site, values, target):
    """Alternatives of the broadcast site ``bcast_site`` of the scalar constant ``target``:
    the baseline ``vbroadcast`` (one VALU op reading the scalar site) plus the extended forms.

    ``values`` maps the id of every OTHER broadcast site of the instance to its constant value.
    """
    scalar = f"{SITE_PRED}{bcast_site['scalar']}"
    alts = {"vbroadcast": {"ops": [{"id": "op", "engine": "valu", "preds": [scalar], "words": 8}], "out": "op"}}
    for opcode, a, b in derivable_pairs(values, target):
        alts[f"valu_derive:{opcode}:{a}:{b}"] = {
            "ops": [{"id": "op", "engine": "valu", "preds": [f"{SITE_PRED}{a}", f"{SITE_PRED}{b}"], "words": 8}],
            "out": "op"}
    # 8 scalar stores of the constant (the scalar site is read by each), then one vload.
    stores = [{"id": f"s{i}", "engine": "store", "preds": [scalar]} for i in range(8)]
    alts["mem_built"] = {"ops": [*stores, {"id": "ld", "engine": "load", "preds": [s["id"] for s in stores],
                                           "words": 8}], "out": "ld"}
    return alts
