"""Symbolic memory replay must observe setup stores before dependent loads."""

from verification.kernel_dataflow import check


def _fixture():
    def ref(i):
        return {"VReg": {"id": i, "width": "scalar"}}

    def op(i, name, dest, *srcs):
        return dict(id=i, opcode=name, dest=f"v{dest}" if dest else None, srcs=srcs, cycle=i)

    # Write a packet word, read it, restore the packet buffer, and publish the read.
    sched = dict(vector_group_lanes={}, ssa_ops=[
        op(0, "const", 1, {"Imm": 32}), op(1, "const", 2, {"Imm": 41}),
        op(2, "const", 3, {"Imm": 48}), op(3, "store", None, ref(1), ref(2)),
        op(4, "load", 4, ref(1)), op(5, "store", None, ref(1), ref(3)),
        op(6, "store", None, ref(3), ref(4)),
    ])
    bundles = [{"load": [["const", 1, 32], ["const", 2, 41]]},
               {"load": [["const", 3, 48]]}, {"store": [["store", 1, 2]]},
               {"load": [["load", 4, 1]]}, {"store": [["store", 1, 3], ["store", 3, 4]]}]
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


def test_symbolic_address_sees_previous_packet_store():
    # Two possible packet sources controlled by a free input word.
    def reg(i):
        return {"VReg": {"id": i, "width": "scalar"}}

    def op(i, code, dest, *srcs):
        return dict(id=i, opcode=code, dest=f"v{dest}" if dest else None, srcs=srcs, cycle=i)

    sched = dict(vector_group_lanes={}, ssa_ops=[
        op(0, "const", 1, {"Imm": 32}), op(1, "const", 2, {"Imm": 40}),
        op(2, "const", 3, {"Imm": 41}), op(3, "const", 4, {"Imm": 50}),
        op(4, "load", 5, reg(1)), op(5, "select", 6, reg(5), reg(2), reg(3)),
        op(6, "store", None, reg(2), reg(3)), op(7, "load", 7, reg(6)),
        op(8, "store", None, reg(4), reg(7)),
    ])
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
