from copy import deepcopy

import pytest

from solver.count_bounds.parity_forward import discover, make_plan, selection


def shape():
    def op(number, engine, opcode, inputs, *, scalar=False, **kwargs):
        operands = [{"Imm": value} if isinstance(value, int) else
                    {"VReg": {"id": int(value[:-1]), "width": "vector" if value[-1] == "v" else "scalar"}}
                    for value in inputs]
        width = "s" if scalar else "v"
        return dict(id=number, engine=engine, opcode=opcode, srcs=operands,
                    dest=f"v{number}_{width}", **kwargs)

    return {"ssa_ops": [
        op(1, "load", "const", [4], scalar=True), op(2, "load", "load", ["1s"], scalar=True),
        op(3, "load", "const", [9], scalar=True), op(4, "alu", "-", ["3s", "2s"], scalar=True),
        op(5, "valu", "vbroadcast", ["4s"]),
        op(6, "load", "const", [1], scalar=True), op(7, "valu", "vbroadcast", ["6s"]),
        op(8, "valu", "-", ["5v", "7v"]),
        op(9, "load", "const", [2], scalar=True), op(10, "valu", "vbroadcast", ["9s"]),
        op(11, "load", "const", [0xb55a4f09], scalar=True), op(12, "valu", "vbroadcast", ["11s"]),
        op(13, "valu", "&", ["100v", "7v"]), op(14, "flow", "vselect", ["13v", "8v", "5v"]),
        op(15, "valu", "multiply_add", ["200v", "10v", "14v"],
           region={"kind": "index_step", "round": 8, "group": 9}),
        op(16, "valu", "^", ["100v", "12v"]), op(17, "valu", "^", ["16v", "101v"]),
    ]}


def test_plan_is_independent_of_issue_ticks_and_physical_placement():
    source = shape()
    result = make_plan(source, requested={(8, 9)})
    site = selection(result, source)[8, 9]
    assert (site.restored, site.parity, site.parity_op, site.select_op, site.fma_op) == (
        "v16_v", "v13_v", 13, 14, 15
    )
    retimed = deepcopy(source)
    retimed["vreg_to_addr"] = {"arbitrary": 72}
    retimed["ops"] = [{"arbitrary": "physical calendar"}]
    retimed["ssa_ops"][-2]["cycle"] = 900
    assert selection(result, retimed) == {(8, 9): site}


def test_unproved_or_observed_alternative_refuses_before_placement():
    changed = shape()
    old = make_plan(changed, requested={(8, 9)})
    changed["ssa_ops"][-1]["srcs"].append({"VReg": {"id": 13, "width": "vector"}})
    assert not discover(changed)
    with pytest.raises(ValueError, match="source or coordinate"):
        selection(old, changed)
