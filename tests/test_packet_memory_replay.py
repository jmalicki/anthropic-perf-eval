"""Symbolic memory replay must observe setup stores before dependent loads."""

import pytest

from verification.kernel_dataflow import check


def _fixture():
    def ref(i):
        return {"VReg": {"id": i, "width": "scalar"}}

    def op(i, name, dest, *srcs):
        return dict(id=i, opcode=name, dest=f"v{dest}" if dest else None, srcs=srcs, cycle=i)

    # Write a packet word, read it, restore the packet buffer, and publish the read.
    sched = dict(
        vector_group_lanes={},
        ssa_ops=[
            op(0, "const", 1, {"Imm": 32}),
            op(1, "const", 2, {"Imm": 41}),
            op(2, "const", 3, {"Imm": 48}),
            op(3, "store", None, ref(1), ref(2)),
            op(4, "load", 4, ref(1)),
            op(5, "store", None, ref(1), ref(3)),
            op(6, "store", None, ref(3), ref(4)),
        ],
    )
    bundles = [
        {"load": [["const", 1, 32], ["const", 2, 41]]},
        {"load": [["const", 3, 48]]},
        {"store": [["store", 1, 2]]},
        {"load": [["load", 4, 1]]},
        {"store": [["store", 1, 3], ["store", 3, 4]]},
    ]
    return sched, bundles


def test_packet_read_after_setup():
    sched, bundles = _fixture()
    assert check(bundles, sched).ok
    bundles[2], bundles[3] = bundles[3], bundles[2]
    assert not check(bundles, sched).ok


def test_packet_read_in_setup_bundle_reads_old_word():
    sched, bundles = _fixture()
    bundles[2].update(bundles.pop(3))
    assert not check(bundles, sched).ok


@pytest.mark.parametrize(
    ("source", "field", "value"),
    [
        ("kernel", "n_nodes", 2),
        ("kernel", "forest_height", 2),
        ("kernel", "batch_size", 16),
        ("kernel", "rounds", 2),
        ("scheduler", "n_nodes", 2),
        ("scheduler run_options", "n_nodes", 2),
        ("kernel header-matches-shape", "n_nodes", 2),
        ("scheduler run_options header-matches-shape", "batch_size", 16),
    ],
)
def test_header_specialization_rejects_conflicting_metadata(source, field, value):
    # In the full tree, loading header word 1 and baking the value 3 agree.
    # For a declared two-node tree the same tape would store the wrong word.
    shape = dict(forest_height=1, batch_size=8, rounds=1)
    opts = {**shape, "n_nodes": 3}
    addr = {"VReg": {"id": 3, "width": "scalar"}}
    val = {"VReg": {"id": 2, "width": "scalar"}}
    sched = dict(
        run_options=opts,
        vector_group_lanes={},
        ssa_ops=[
            dict(id=0, opcode="const", dest="v1", srcs=[{"Imm": 1}], cycle=0),
            dict(id=1, opcode="load", dest="v2", srcs=[{"VReg": {"id": 1, "width": "scalar"}}], cycle=1),
            dict(id=2, opcode="const", dest="v3", srcs=[{"Imm": 10}], cycle=2),
            dict(id=3, opcode="store", dest=None, srcs=[addr, val], cycle=3),
        ],
    )
    bundles = [
        {"load": [["const", 2, 3], ["const", 3, 10]]},
        {"store": [["store", 3, 2]]},
    ]
    kernel = dict(instrs=bundles, n_nodes=3, **shape)
    assert check(bundles, sched).ok
    assert check(kernel, sched).ok

    nested = " header-matches-shape"
    record = {"kernel": kernel, "scheduler": sched, "scheduler run_options": opts}[source.removesuffix(nested)]
    if source.endswith(nested):
        record["memory_contract"] = {
            "preconditions": {"header-matches-shape": {**shape, "n_nodes": 3, field: value}},
        }
    else:
        record[field] = value
    report = check(kernel, sched)
    assert not report.ok
    assert report.findings[0].kind == "benchmark-shape"
    assert f"{source} {field}={value} conflicts" in report.findings[0].message


def test_symbolic_address_sees_previous_packet_store():
    # Two possible packet sources controlled by a free input word.
    def reg(i):
        return {"VReg": {"id": i, "width": "scalar"}}

    def op(i, code, dest, *srcs):
        return dict(id=i, opcode=code, dest=f"v{dest}" if dest else None, srcs=srcs, cycle=i)

    sched = dict(
        vector_group_lanes={},
        ssa_ops=[
            op(0, "const", 1, {"Imm": 32}),
            op(1, "const", 2, {"Imm": 40}),
            op(2, "const", 3, {"Imm": 41}),
            op(3, "const", 4, {"Imm": 50}),
            op(4, "load", 5, reg(1)),
            op(5, "select", 6, reg(5), reg(2), reg(3)),
            op(6, "store", None, reg(2), reg(3)),
            op(7, "load", 7, reg(6)),
            op(8, "store", None, reg(4), reg(7)),
        ],
    )
    bundles = [
        {"load": [["const", 1, 32], ["const", 2, 40]]},
        {"load": [["const", 3, 41], ["const", 4, 50]]},
        {"load": [["load", 5, 1]]},
        {"flow": [["select", 6, 5, 2, 3]]},
        {"store": [["store", 2, 3]]},
        {"load": [["load", 7, 6]]},
        {"store": [["store", 4, 7]]},
    ]
    assert check(bundles, sched).ok
    bundles[4], bundles[5] = bundles[5], bundles[4]
    assert not check(bundles, sched).ok


def _conditional_store():
    def reg(i):
        return {"VReg": {"id": i, "width": "scalar"}}

    def op(i, code, dest, *srcs):
        return dict(id=i, opcode=code, dest=f"v{dest}" if dest else None, srcs=srcs, cycle=i)

    # The condition comes from a free tree word on either layout. Write the
    # baseline to word 11 and overwrite 11 or 12 depending on that condition.
    constants = (9, 11, 12, 47, 41, 48)
    ops = [op(i, "const", i + 1, {"Imm": k}) for i, k in enumerate(constants)]
    ops.extend(
        [
            op(6, "load", 7, reg(1)),
            op(7, "select", 8, reg(7), reg(2), reg(3)),
            op(8, "store", None, reg(2), reg(4)),
            op(9, "store", None, reg(8), reg(5)),
            op(10, "load", 9, reg(2)),
            op(11, "store", None, reg(6), reg(9)),
        ]
    )
    sched = dict(vector_group_lanes={}, run_options=dict(forest_height=3, batch_size=16, rounds=1), ssa_ops=ops)
    bundles = [
        {"load": [["const", i + 1, k], ["const", i + 2, constants[i + 1]]]}
        for i, k in enumerate(constants)
        if i % 2 == 0
    ]
    bundles.extend(
        [
            {"load": [["load", 7, 1]]},
            {"flow": [["select", 8, 7, 2, 3]]},
            {"store": [["store", 2, 4]]},
            {"store": [["store", 8, 5]]},
            {"load": [["load", 9, 2]]},
            {"store": [["store", 6, 9]]},
        ]
    )
    return sched, bundles


def test_conditional_store_controls_reload():
    sched, bundles = _conditional_store()
    assert check(bundles, sched).ok
    bundles[6].update(bundles.pop(7))
    assert any(f.kind == "wrong-store" for f in check(bundles, sched).findings)


def test_conditional_store_order_changes_final_word_without_a_reload():
    sched, bundles = _conditional_store()
    del sched["ssa_ops"][-2:], bundles[-2:]
    assert check(bundles, sched).ok
    bundles[-2], bundles[-1] = bundles[-1], bundles[-2]
    # The last values stored to each address expression are unchanged. Only a
    # comparison of the physical words detects this WAW reordering.
    assert any(f.kind == "wrong-final-memory" for f in check(bundles, sched).findings)


def test_conditional_store_that_may_collide_in_bundle_is_rejected():
    sched, bundles = _conditional_store()
    bundles[5]["store"].extend(bundles.pop(6)["store"])
    assert any(f.kind == "memory-write-conflict" for f in check(bundles, sched).findings)


def test_conditional_store_requires_known_in_bounds_arms_on_both_replays():
    sched, bundles = _conditional_store()
    bundles[1]["load"][0][2] = 54  # Outside the portable store range.
    assert any(f.kind == "unsupported-memory" for f in check(bundles, sched).findings)
    sched, bundles = _conditional_store()
    sched["ssa_ops"][9]["srcs"][0]["VReg"]["id"] = 7  # Unconstrained input word.
    assert any(f.kind == "unsupported-memory" for f in check(bundles, sched).findings)
    sched, bundles = _conditional_store()
    del sched["run_options"]
    assert any(f.kind == "unsupported-memory" for f in check(bundles, sched).findings)


def test_each_conditional_destination_preserves_its_prior_value_on_the_other_arm():
    from verification.kernel_dataflow import _WrittenMemory
    from verification.memory_alias import AliasTerms

    terms = AliasTerms()
    memory = _WrittenMemory(terms, (1, 15, 16, 3, 7, 22, 38))
    cond = terms.mem(terms.const(9))
    left, right, new = (terms.const(k) for k in (11, 12, 41))
    memory.store(left, terms.const(47))
    memory.store(terms.select(cond, left, right), new)
    assert memory.load(left) == terms.select(cond, new, terms.const(47))
    assert memory.load(right) == terms.select(cond, terms.mem(right), new)


def test_physical_replay_word_seven_is_layout_specific():
    def reg(i):
        return {"VReg": {"id": i}}

    def op(i, code, *srcs):
        return dict(id=i, opcode=code, dest=f"v{i}" if code != "store" else None, srcs=srcs, cycle=i)

    # On upstream the select ignores the symbolic tree root. On local it must
    # read the eighth header word, which is the pointer to extra memory.
    sched = dict(
        vector_group_lanes={},
        run_options=dict(forest_height=3, batch_size=16, rounds=1),
        ssa_ops=[
            op(1, "load", {"Imm": 4}),
            op(2, "==", reg(1), {"Imm": 8}),
            op(3, "load", {"Imm": 7}),
            op(4, "select", reg(2), reg(3), {"Imm": 55}),
            op(5, "store", {"Imm": 9}, reg(4)),
        ],
    )
    bundles = [{"load": [["const", 1, 9], ["const", 2, 55]]}, {"store": [["store", 1, 2]]}]
    assert check(bundles, sched).ok


def test_kernel_only_vector_read_after_write_replays_physical_memory():
    def reg(i):
        return {"VReg": {"id": i}}

    def op(i, opcode, dest, *srcs):
        return dict(id=i, opcode=opcode, dest=dest, srcs=srcs, cycle=i)

    # SSA reads the old vector before any writes. A corrupt schedule overwrites
    # it first. Both programs still store to exactly the same two base addresses.
    sched = dict(
        vector_group_lanes={},
        ssa_ops=[
            op(0, "const", "v1", {"Imm": 32}),
            op(1, "const", "v2", {"Imm": 48}),
            op(2, "vload", "v3_v", reg(1)),
            op(3, "vbroadcast", "v4_v", reg(2)),
            op(4, "vstore", None, reg(1), reg(4)),
            op(5, "vstore", None, reg(2), reg(3)),
        ],
    )
    bundles = [
        {"load": [["const", 1, 32], ["const", 2, 48]]},
        {"valu": [["vbroadcast", 20, 2]]},
        {"load": [["vload", 10, 1]]},
        {"store": [["vstore", 1, 20]]},
        {"store": [["vstore", 2, 10]]},
    ]
    assert check(bundles, sched).ok
    bundles[2], bundles[3] = bundles[3], bundles[2]
    assert any(f.kind == "wrong-store" for f in check(bundles, sched).findings)
    # For lane zero the selected base is the scalar in scratch[1]. Verify the
    # load_offset opcode also triggers ordered replay when it is the only read.
    bundles[3] = {"load": [["load_offset", 10, 1, 0]]}
    assert any(f.kind == "wrong-final-memory" for f in check(bundles, sched).findings)


def test_ordered_nested_address_overwrites_match_the_value_decision_tree():
    from verification.kernel_dataflow import _WrittenMemory
    from verification.memory_alias import AliasTerms

    terms = AliasTerms()
    memory = _WrittenMemory(terms, (1, 15, 16, 3, 7, 22, 38))
    first, second = (terms.mem(terms.const(word)) for word in (9, 10))
    bank, sink = (terms.const(word) for word in (11, 12))
    ff, tf, ft, tt = (terms.const(word) for word in (41, 42, 43, 44))
    first_target = terms.select(first, bank, sink)
    memory.store(bank, ff)
    memory.store(first_target, tf)
    memory.store(terms.select(second, bank, sink), ft)
    both_target = terms.select(second, first_target, sink)
    assert memory.destinations(both_target) == (11, 12)
    memory.store(both_target, tt)
    assert memory.load(bank) == terms.select(second, terms.select(first, tt, ft), terms.select(first, tf, ff))
