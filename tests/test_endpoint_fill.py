"""Endpoint-fill candidates: derivations compute their targets, rewrites keep the DAG shape
they claim, and the reassociated final XOR is an identity (Z3)."""

import json

import pytest

from scripts.research.endpoint_fill import (
    C5,
    LaneDag,
    _cheap_derivations,
    apply,
    load_ops,
    price,
)

MASK = 2**32 - 1


def evaluate(deriv, v, zero=True):
    if v == 0 and zero:
        return 0
    _, name, *args = deriv[v]
    if name == "==":
        return 1
    xs = [evaluate(deriv, a, zero) for a in args]
    if name == "+":
        return (xs[0] + xs[1]) & MASK
    if name == "-":
        return (xs[0] - xs[1]) & MASK
    if name == "*":
        return (xs[0] * xs[1]) & MASK
    if name == "<<":
        return (xs[0] << xs[1]) & MASK
    if name == "multiply_add":
        return (xs[0] * xs[1] + xs[2]) & MASK
    raise AssertionError(name)


@pytest.mark.parametrize("madd,zero", [(False, True), (True, False)])
def test_derivations_compute_their_targets(madd, zero):
    targets = {-7, -3, 1, 2, 3, 9, 16, 19, 33, 8, 24, 40, 248, 245, -3}
    deriv = _cheap_derivations(targets, madd, zero=zero)
    for v in targets & set(deriv):
        assert evaluate(deriv, v, zero) == v & MASK
    if not zero:
        # No free zero vector: nothing may read operand 0.
        assert all(0 not in args for _, name, *args in deriv.values() if name != "==")
        assert {-7, -3, 1, 2, 3, 9, 16, 19, 33} <= set(deriv)


def test_final_xor_reassociation_is_an_identity():
    z3 = pytest.importorskip("z3")
    a = z3.BitVec("a", 32)
    c5 = z3.BitVecVal(C5, 32)
    s = z3.Solver()
    s.add((a ^ z3.LShR(a, 16)) ^ c5 != (a ^ c5) ^ z3.LShR(a, 16))
    assert s.check() == z3.unsat


def tape(tmp_path):
    # Header pointers by scalar loads, a copy, vector loads, a first-ready constant chain
    # and a final hash stage with the deferred C5 XOR.
    instrs = [
        {"load": [["const", 100, 6], ["const", 101, C5]], "flow": [["add_imm", 102, 0, 2]]},
        {"load": [["load", 103, 100]], "valu": [["vbroadcast", 200, 101], ["vbroadcast", 208, 102]]},
        {"alu": [["+", 104, 103, 0]]},
        {"load": [["vload", 300, 104]]},
        {"valu": [[">>", 308, 300, 208]]},
        {"valu": [["^", 316, 300, 308]]},
        {"valu": [["^", 324, 316, 200]]},
        {"store": [["vstore", 104, 324]]},
    ]
    path = tmp_path / "k.json"
    path.write_text(json.dumps({"instrs": instrs}))
    return str(path)


def test_rewrites_on_a_small_tape(tmp_path):
    base = LaneDag.build(load_ops(tape(tmp_path)))
    b = price(base, 2)
    # header-vload: the value pointer comes from one parentless vload.
    h = apply(base, ["header-vload"])
    assert any("1 scalar header loads -> 1 vload" in n for n in h.notes)
    # address-copies: the vload address copy feeds a vload and a vstore address only.
    c = apply(base, ["address-copies"])
    assert any("1 address copies" in n for n in c.notes)
    assert price(c, 2)["work_lanes"] == b["work_lanes"] - 1
    # vector-constants: the shift amount 2 is built from a ones vector, with no
    # load or flow behind it; the add_imm becomes dead.
    v = apply(base, ["vector-constants"])
    assert price(v, 2)["flows"] == b["flows"] - 1
    # c5-reassoc: same work, the final XOR's inputs are the shift and (a ^ C5).
    r = apply(base, ["c5-reassoc"])
    assert any("8 final lanes" in n for n in r.notes)
    assert price(r, 2)["work_lanes"] == b["work_lanes"]
    # c5-drop removes the 8 restore lanes and the C5 broadcast that only they read.
    assert price(apply(base, ["c5-drop"]), 2)["work_lanes"] == b["work_lanes"] - 16
