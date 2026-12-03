"""Word-level identity and constructor credit for overlapping affine pairs."""

import pytest
import z3

from solver.count_bounds.affine_constant_views import compact, initialize, saved_constructor


def test_swapping_lanes_preserves_the_join_for_arbitrary_words():
    x, a, b, c, d = z3.BitVecs("x a b c d", 32)
    odd = z3.Bool("odd")
    first, second = x * a + b, x * c + d
    left = x * z3.If(odd, c, a) + z3.If(odd, d, b)
    right = x * z3.If(odd, a, c) + z3.If(odd, b, d)
    for parity in (False, True):
        solver = z3.Solver()
        solver.add(z3.simplify(z3.substitute((first ^ second) != (left ^ right), (odd, z3.BoolVal(parity)))))
        assert solver.check() == z3.unsat
    # A noncommutative consumer cannot inherit the same pair.
    solver = z3.Solver()
    solver.add(odd, x == 0, b == 1, d == 3, first - second != left - right)
    assert solver.check() == z3.sat


def test_shared_constructor_reads_only_prior_bundles():
    from problem import SLOT_LIMITS

    # The literal 37 is initially unavailable. One LOAD and no FLOW do
    # not allow same-cycle ALU copies even with two free ALU issue slots.
    occupied = {"load": [["const", 10, 11]] * (SLOT_LIMITS["load"] - 1), "flow": [["add_imm", 11, 0, 13]]}
    # Bundle lengths consume capacity; destinations are distinct.
    assert initialize([occupied.copy()], {37: [20, 21]}, 20) == ("INFEASIBLE", None)
    status, work = initialize([occupied.copy(), {}], {37: [20, 21]}, 20)
    assert status == "OPTIMAL" and sum(work.values()) == 2


def test_saved_constructor_requires_ready_word_and_exact_lane_value():
    with pytest.raises(ValueError, match="literal"):
        saved_constructor([{}], {37: [20]}, 20, [[("load", ["const", 20, 36])]])
    with pytest.raises(ValueError, match="unavailable"):
        saved_constructor([{}], {37: [20, 21]}, 20, [[("load", ["const", 20, 37]), ("alu", ["+", 21, 0, 20])]])


def test_existing_uniform_carrier_must_still_hold_all_lanes_at_the_reader():
    from copy import deepcopy
    from scripts.research.broadcast_carriers import reuse_resident

    kernel = {
        "instrs": [
            {"load": [["const", 1, 7]]},
            {"valu": [["vbroadcast", 8, 1]]},
            {"valu": [["vbroadcast", 16, 1]]},
            {},
            {"valu": [["+", 24, 8, 16]]},
        ]
    }
    lowered, matches = reuse_resident(kernel)
    assert matches == [{"pc": 2, "old": 16, "resident": 8}]
    assert lowered["instrs"][-1]["valu"] == [["+", 24, 8, 8]]
    changed = deepcopy(kernel)
    changed["instrs"][3] = {"load": [["const", 9, 99]]}
    assert reuse_resident(changed)[1] == []


def test_fixed_count_provider_refuses_a_statically_unreachable_suffix():
    with pytest.raises(ValueError, match="every measured bundle"):
        compact([{"flow": [["halt"]]}, {"load": [["const", 1, 3]]}], {}, set())


def test_computed_uniform_coefficient_retires_only_its_exclusive_producer():
    from scripts.address_forms_producer import _G
    from solver.count_bounds.affine_constant_views import cut

    def source(v):
        return {"VReg": {"id": v}}

    def op(oid, engine, opcode, operands):
        return {"id": oid, "dest": f"v{oid}_v", "engine": engine, "opcode": opcode, "srcs": operands}

    ops = [
        op(1, "load", "const", [{"Imm": 2}]),
        op(2, "valu", "vbroadcast", [source(1)]),
        op(3, "valu", "multiply_add", [source(2), source(2), source(2)]),
        op(4, "load", "const", [{"Imm": 9}]),
        op(5, "valu", "vbroadcast", [source(4)]),
        op(6, "valu", "multiply_add", [source(100), source(3), source(5)]),
        op(7, "valu", "multiply_add", [source(100), source(5), source(3)]),
        op(8, "alu", "+", [source(4), source(0)]),
    ]
    program = [{obj["engine"]: [[obj["opcode"]]]} for obj in ops]
    pairs = [[((6, 9), 100, 6, 3, 3, 5), ((9, 6), 100, 7, 3, 5, 3)]]

    def locate(oid):
        return oid - 1, ops[oid - 1]["engine"], 0

    facts = _G({"ssa_ops": ops})
    views, removed = cut(facts, pairs, locate, program)
    assert set(views) == {locate(6), locate(7)}
    assert removed == {locate(3), locate(5)}
    # A separate use of a coefficient lane keeps its whole vector producer live.
    facts.lanes[3] = (400,)
    facts.readers[400].append(ops[-1])
    with pytest.raises(ValueError, match="other readers"):
        cut(facts, pairs, locate, program)


def test_demanded_select_binding_uses_original_slot_and_exact_relocation():
    from solver.count_bounds.affine_constant_views import relocated_select_bindings
    from verification.kernel_dataflow import check

    select = ["vselect", 4, 8, 16, 24]
    old = {"id": 21, "engine": "flow", "opcode": "vselect", "cycle": 1, "slot": list(map(str, select))}
    vector = {"VReg": {"id": 1, "width": "vector"}}
    zero = {"id": 1, "engine": "valu", "opcode": "vbroadcast", "dest": "v1_v", "cycle": 0, "srcs": [{"Imm": 0}]}
    demanded = {
        "id": 21,
        "engine": "flow",
        "opcode": "demanded_packet_select",
        "dest": "v21_v",
        "cycle": 1,
        "srcs": [vector] * 5 + [{"Imm": 0}],
    }
    graph = {"ssa_ops": [zero, demanded], "vector_group_lanes": {}, "ops": [old]}
    original = [{}, {"flow": [select]}]
    mapped = relocated_select_bindings(graph, original, {4: 2, 8: 6, 16: 14, 24: 22}, 3)
    assert mapped["ssa_ops"] is graph["ssa_ops"]
    assert mapped["ops"][0]["cycle"] == 4
    assert mapped["ops"][0]["slot"] == ["vselect", 2, 6, 14, 22]
    assert old["cycle"] == 1 and old["slot"][1:] == ["4", "8", "16", "24"]
    relocated = [{}, {}, {}, {}, {"flow": [["vselect", 2, 6, 14, 22]]}]
    assert check(relocated, mapped).ok
    relocated[-1]["flow"][0][3:5] = [22, 14]
    assert any(f.kind == "missing-select" for f in check(relocated, mapped).findings)
    with pytest.raises(ValueError, match="missing or ambiguous"):
        relocated_select_bindings(graph, [{}, {}], {}, 3)
