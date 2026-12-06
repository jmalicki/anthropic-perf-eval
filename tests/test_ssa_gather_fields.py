"""Independent two-level pointer-array SSA with an unrelated stride and flag convention."""

from importlib import import_module

import pytest

gather = import_module("docs.research.ssa-gather-fields.discover")
verify = import_module("docs.research.ssa-gather-fields.check_identity").verify


def program():
    ops = []
    lanes = {}

    def operand(x):
        return {"VReg": {"id": x, "width": "vector" if x in (10, 11, 12, 13, 14, 15, 16) else "scalar"}}

    def emit(dest, engine, code, inputs):
        ops.append({"id": 300 + len(ops), "dest": dest, "engine": engine, "opcode": code, "srcs": inputs})

    def packets(vector, first):
        lanes[str(vector)] = list(range(first, first + 8))
        for j in range(8):
            emit(f"v{first + 100 + j}_v", "load", "vload", [operand(first + j)])

    emit("v10_v", "load", "vload", [operand(0)])
    packets(10, 40)
    emit("v1_s", "load", "const", [{"Imm": 1}])
    emit("v11_v", "valu", "vbroadcast", [operand(1)])
    emit("v12_v", "load", "vload", [operand(2)])
    emit("v13_v", "valu", "&", [operand(12), operand(11)])
    emit("v3_s", "load", "const", [{"Imm": 17}])
    emit("v14_v", "valu", "vbroadcast", [operand(3)])
    emit("v15_v", "valu", "multiply_add", [operand(13), operand(14), operand(10)])
    packets(15, 60)
    return {"ssa_ops": ops, "vector_group_lanes": lanes}


def test_independent_pointer_array():
    ix = gather.Index(program())
    [(p, t, bits, rows)] = list(gather.families(ix))
    assert [x.offset for x in rows] == [0, 17]
    assert rows[1].terms == (("previous_address", 1),)
    verify(ix, p, t, bits, rows)
    with pytest.raises(ValueError, match="unverified"):
        verify(ix, p, t, bits, [rows[0], gather.Affine(16, rows[1].terms)])


def test_unbounded_digit_and_ambiguous_lane():
    src = program()
    next(op for op in src["ssa_ops"] if op["dest"] == "v1_s")["srcs"] = [{"Imm": 7}]
    assert list(gather.families(gather.Index(src))) == []
    src = program()
    src["vector_group_lanes"]["15"][3] = src["vector_group_lanes"]["10"][2]
    with pytest.raises(ValueError, match="ambiguous vector lane"):
        gather.Index(src)
