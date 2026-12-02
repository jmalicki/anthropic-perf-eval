"""scripts/cse_candidates.py on hand-made SSA programs: redundant pure ops (R26) and
cancelling XOR pairs (R27) are found, counted and rewritten as documented."""

from scripts.cse_candidates import cancelling_xors, redundant_ops, removed_by_rewrite, rewrite, value_numbers


def _v(vid, width="vector"):
    return {"VReg": {"id": vid, "width": width}}


def _op(op_id, opcode, engine, dest, srcs, deps=()):
    return {
        "id": op_id,
        "opcode": opcode,
        "engine": engine,
        "dest": dest,
        "srcs": srcs,
        "dep_ids": list(deps),
        "cycle": 0,
        "source_info": {"group": None, "iter": None, "phase": "test", "round": None, "tree_depth": None},
        "var_type": None,
    }


def _program(bit_driven: bool) -> dict:
    """Two groups: entry XOR with the constant, root pre-XORed with it, node XOR, a store.

    `bit_driven`: the root is the broadcast of a scalar XOR (one shared vector); otherwise
    each group broadcasts the root and XORs it with the constant vector.
    """
    ops = [
        _op(0, "const_choice", "load", "v1_s", [{"Imm": 7}]),  # C
        _op(1, "vbroadcast", "valu", "v2_v", [_v(1, "scalar")], [0]),  # B(C)
        _op(2, "load", "load", "v3_s", [_v(0, "scalar")]),  # tc0
        _op(3, "vload", "load", "v4_v", [_v(0, "scalar")]),  # value, group 0
        _op(4, "vload", "load", "v5_v", [_v(0, "scalar")]),  # value, group 1
        _op(5, "^", "valu", "v6_v", [_v(4), _v(2)], [1, 3]),  # entry XOR, group 0
        _op(6, "^", "valu", "v7_v", [_v(5), _v(2)], [1, 4]),  # entry XOR, group 1
    ]
    if bit_driven:
        ops += [
            _op(7, "^", "alu", "v8_s", [_v(3, "scalar"), _v(1, "scalar")], [0, 2]),  # tc0 ^ C
            _op(8, "vbroadcast", "valu", "v9_v", [_v(8, "scalar")], [7]),
            _op(9, "^", "valu", "v10_v", [_v(6), _v(9)], [5, 8]),  # node XOR, group 0
            _op(10, "^", "valu", "v11_v", [_v(7), _v(9)], [6, 8]),  # node XOR, group 1
        ]
    else:
        ops += [
            _op(7, "vbroadcast", "valu", "v8_v", [_v(3, "scalar")], [2]),  # B(tc0), group 0
            _op(8, "^", "valu", "v9_v", [_v(8), _v(2)], [1, 7]),
            _op(9, "^", "valu", "v10_v", [_v(6), _v(9)], [5, 8]),  # node XOR, group 0
            _op(11, "vbroadcast", "valu", "v12_v", [_v(3, "scalar")], [2]),  # B(tc0), group 1
            _op(12, "^", "valu", "v13_v", [_v(2), _v(12)], [1, 11]),  # operands swapped
            _op(10, "^", "valu", "v11_v", [_v(7), _v(13)], [6, 12]),  # node XOR, group 1
        ]
    ops += [
        _op(20, "vstore", "store", None, [_v(0, "scalar"), _v(10)], [9]),
        _op(21, "vstore", "store", None, [_v(0, "scalar"), _v(11)], [10]),
    ]
    return {"ssa_ops": ops, "vector_group_lanes": {}}


def test_value_numbers_merge_commutative_ops_and_keep_loads_apart():
    sched = _program(bit_driven=False)
    vn_of_op, _ = value_numbers(sched["ssa_ops"])
    assert vn_of_op[7] == vn_of_op[11]  # two broadcasts of one scalar
    assert vn_of_op[8] == vn_of_op[12]  # XOR with swapped operands
    assert vn_of_op[3] != vn_of_op[4]  # two loads of one address are not merged


def test_redundant_ops_are_the_later_members_of_a_class():
    sched = _program(bit_driven=False)
    assert [(r["op"]["id"], r["first"]) for r in redundant_ops(sched)] == [(11, 7), (12, 8)]
    assert redundant_ops(_program(bit_driven=True)) == []


def test_cancelling_xors_vector_form():
    sites = cancelling_xors(_program(bit_driven=False))
    assert [s["op"]["id"] for s in sites] == [9, 10]
    # Both inner XORs of each site have the node XOR as their only reader.
    assert [sorted(o["id"] for o in s["removable"]) for s in sites] == [[5, 8], [6, 12]]
    assert all(s["new_broadcasts"] == [] for s in sites)  # B(tc0) exists


def test_cancelling_xors_through_a_broadcast_of_a_scalar_xor():
    sites = cancelling_xors(_program(bit_driven=True))
    assert [s["op"]["id"] for s in sites] == [9, 10]
    assert [[o["id"] for o in s["removable"]] for s in sites] == [[5], [6]]
    # The program has no broadcast of tc0 itself: the rewrite needs one.
    assert all(len(s["new_broadcasts"]) == 1 for s in sites)
    assert all(b["id"] == 8 and sorted(readers) == [9, 10] for s in sites for b, readers in s["broadcasts"])


def test_rewrite_op_counts():
    # Vector form: 4 inner XORs and the second broadcast go; 2 node XORs read B(tc0). The
    # constant and its broadcast have no other reader in this small program and go too.
    out = rewrite(_program(bit_driven=False))
    assert len(out["ssa_ops"]) == 15 - 5 - 2
    # Bit-driven form: 2 entry XORs, the broadcast and its scalar XOR go (and the constant
    # and its broadcast, as above); one broadcast is new.
    out = rewrite(_program(bit_driven=True))
    assert len(out["ssa_ops"]) == 13 - 4 - 2 + 1
    node_xors = [op for op in out["ssa_ops"] if op["id"] in (9, 10)]
    new_broadcast = next(op for op in out["ssa_ops"] if op["id"] not in {o["id"] for o in _program(True)["ssa_ops"]})
    assert new_broadcast["opcode"] == "vbroadcast" and new_broadcast["srcs"] == [_v(3, "scalar")]
    new_vreg = int(new_broadcast["dest"][1:].split("_")[0])
    assert [sorted(s["VReg"]["id"] for s in op["srcs"]) for op in node_xors] == [[4, new_vreg], [5, new_vreg]]
    assert all(new_broadcast["id"] in op["dep_ids"] for op in node_xors)


def test_rewrite_only_one_kind():
    sched = _program(bit_driven=False)
    assert len(rewrite(sched, xor=False)["ssa_ops"]) == 15 - 2  # the redundant broadcast and XOR
    assert len(sched["ssa_ops"]) == 15  # the input is not modified


class _AllLowered:
    """Stands in for scripts.inspect_schedule.Schedule: every SSA op has a kernel op."""

    class _Map(dict):
        def get(self, key, default=None):
            return [key]

    lowered_of = _Map()


def _removed(sched, cse=True, xor=True):
    diff = removed_by_rewrite(sched, _AllLowered(), cse, xor)
    return diff["net_vector"], diff["net_scalar"]


def test_counts_follow_the_rewrite_for_a_site_it_leaves_alone():
    # out = B(a ^ b) ^ B(a ^ b): everything cancels, nothing is left to read, and the
    # rewrite does not touch such a site. Nothing is counted as removed.
    ops = [
        _op(0, "load", "load", "v1_s", [_v(0, "scalar")]),
        _op(1, "load", "load", "v2_s", [_v(0, "scalar")]),
        _op(2, "^", "alu", "v3_s", [_v(1, "scalar"), _v(2, "scalar")], [0, 1]),
        _op(3, "vbroadcast", "valu", "v4_v", [_v(3, "scalar")], [2]),
        _op(4, "^", "valu", "v5_v", [_v(4), _v(4)], [3]),
        _op(5, "vstore", "store", None, [_v(0, "scalar"), _v(5)], [4]),
    ]
    sched = {"ssa_ops": ops, "vector_group_lanes": {}}
    assert [s["op"]["id"] for s in cancelling_xors(sched)] == [4]
    assert _removed(sched) == (0, 0)


def test_counts_keep_a_scalar_xor_read_through_a_lane_alias():
    # tc0 ^ C (v8) is also lane 0 of an assembled vector that is stored: the broadcast dies
    # (and a new one of tc0 is added), the scalar XOR stays.
    sched = _program(bit_driven=True)
    sched["vector_group_lanes"] = {"50": [8, 61, 62, 63, 64, 65, 66, 67]}
    sched["ssa_ops"].append(_op(22, "vstore", "store", None, [_v(0, "scalar"), _v(50)], []))
    assert 7 in {op["id"] for op in rewrite(sched)["ssa_ops"]}
    # Vector ops: 2 entry XORs, the broadcast, and B(C) (unread in this small program), less the new one.
    assert _removed(sched, cse=False) == (2 + 1 + 1 - 1, 0)
    # Without the alias the scalar XOR goes too.
    assert _removed(_program(bit_driven=True), cse=False) == (2 + 1 + 1 - 1, 1)


def test_counts_keep_an_inner_xor_that_cse_hands_another_reader():
    # a = x ^ k, b = y ^ k, dup = y ^ k, out = a ^ b; out and dup are stored. The pair
    # cancels (a and b unread afterwards) and dup is redundant, but CSE points dup's store
    # at b, so b stays: 2 vector ops go, not 3.
    ops = [
        _op(0, "vload", "load", "v1_v", [_v(0, "scalar")]),  # x
        _op(1, "vload", "load", "v2_v", [_v(0, "scalar")]),  # y
        _op(2, "vload", "load", "v3_v", [_v(0, "scalar")]),  # k
        _op(3, "^", "valu", "v4_v", [_v(1), _v(3)], [0, 2]),  # a
        _op(4, "^", "valu", "v5_v", [_v(2), _v(3)], [1, 2]),  # b
        _op(5, "^", "valu", "v6_v", [_v(2), _v(3)], [1, 2]),  # dup
        _op(6, "^", "valu", "v7_v", [_v(4), _v(5)], [3, 4]),  # out
        _op(7, "vstore", "store", None, [_v(0, "scalar"), _v(7)], [6]),
        _op(8, "vstore", "store", None, [_v(0, "scalar"), _v(6)], [5]),
    ]
    sched = {"ssa_ops": ops, "vector_group_lanes": {}}
    assert _removed(sched, cse=False) == (2, 0)
    assert _removed(sched, xor=False) == (1, 0)
    assert _removed(sched) == (2, 0)


def test_aliased_lane_is_never_redundant():
    # Two scalar adds of the same operands, the second a lane of an assembled vector: the
    # alias table names its VReg, so it is not reported.
    sched = _program(bit_driven=True)
    sched["ssa_ops"][7:7] = [
        _op(30, "+", "alu", "v30_s", [_v(3, "scalar"), _v(1, "scalar")], [0, 2]),
        _op(31, "+", "alu", "v31_s", [_v(3, "scalar"), _v(1, "scalar")], [0, 2]),
    ]
    assert [r["op"]["id"] for r in redundant_ops(sched)] == [31]
    sched["vector_group_lanes"] = {"40": [31, 32, 33, 34, 35, 36, 37, 38]}
    assert redundant_ops(sched) == []


def test_scalar_xor_with_another_reader_survives_its_broadcast():
    sched = _program(bit_driven=True)
    # A scalar store also reads tc0 ^ C: the broadcast dies, the scalar XOR does not.
    sched["ssa_ops"].append(_op(22, "store", "store", None, [_v(0, "scalar"), _v(8, "scalar")], [7]))
    sites = cancelling_xors(sched)
    sources = {
        (b, scalar["id"], tuple(sorted(readers))) for s in sites for b, scalar, readers in s["broadcast_sources"]
    }
    assert sources == {(8, 7, (8, 22))}
    kept = {op["id"] for op in rewrite(sched)["ssa_ops"]}
    assert 7 in kept and 8 not in kept
    # Without the extra reader the scalar XOR goes with its broadcast.
    kept = {op["id"] for op in rewrite(_program(bit_driven=True))["ssa_ops"]}
    assert 7 not in kept and 8 not in kept
