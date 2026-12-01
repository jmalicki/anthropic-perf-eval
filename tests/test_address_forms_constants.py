"""Constant evaluation used to match address sites (scripts/address_forms_producer.py `_G.const`).

`vector-constants` builds lane-uniform constants from `ones = z == z` (z the reserved zero
register, VReg 0) with VALU ops, multiply_add included. A stride such as -3 = 16 - 19 must still
be recognised as a constant, or the three-bit address sites are not matched and a plan's address
forms are silently not applied (the composition result that motivated this test)."""
from scripts.address_forms_producer import M, _G


def vec(i):
    return {"VReg": {"id": i, "width": "vector"}}


def op(i, opcode, dest, *srcs):
    return {"id": i, "engine": "valu", "opcode": opcode, "dest": f"v{dest}_v", "srcs": list(srcs), "dep_ids": []}


def test_vector_constant_chain_from_the_zero_register_is_constant():
    ops = [
        op(0, "==", 10, vec(0), vec(0)),            # 1
        op(1, "+", 11, vec(10), vec(10)),           # 2
        op(2, "+", 12, vec(10), vec(11)),           # 3
        op(3, "<<", 13, vec(11), vec(12)),          # 16
        op(4, "+", 14, vec(12), vec(13)),           # 19
        op(5, "-", 15, vec(13), vec(14)),           # -3
        op(6, "multiply_add", 16, vec(11), vec(13), vec(10)),  # 33
    ]
    g = _G({"ssa_ops": ops, "vector_group_lanes": {}})
    assert [g.const(v) for v in (10, 11, 12, 13, 14, 15, 16)] == [1, 2, 3, 16, 19, M - 3, 33]


def test_equality_of_different_unknowns_is_not_constant():
    ops = [{"id": 0, "engine": "load", "opcode": "vload", "dest": "v5_v", "srcs": [vec(0)], "dep_ids": []},
           {"id": 1, "engine": "load", "opcode": "vload", "dest": "v6_v", "srcs": [vec(0)], "dep_ids": []},
           op(2, "==", 7, vec(5), vec(6))]
    g = _G({"ssa_ops": ops, "vector_group_lanes": {}})
    assert g.const(7) is None
