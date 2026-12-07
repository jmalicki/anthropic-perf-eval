import copy

import pytest

from verification.kernel_dataflow import check


def fixture():
    def ref(register):
        return {"VReg": {"id": register, "width": "scalar"}}

    def op(op_id, opcode, dest, *srcs):
        return dict(id=op_id, opcode=opcode, dest=dest, srcs=list(srcs), cycle=op_id)

    # Input x is unknown. The mask includes arbitrary nonzero values, and
    # the zero lanes are explicit XORs of x. The VSELECT's result must equal
    # x at all lanes, including when x is zero or has its high bit set.
    ssa = [
        op(1, "const", "v1_s", {"Imm": 64}),
        op(2, "load", "v21_s", ref(0)),
        *[op(3 + i, "const", f"v{10 + 2 * i}_s", {"Imm": v}) for i, v in enumerate((1, 7, 5, 2**31))],
        *[op(7 + i, "^", f"v{11 + 2 * i}_s", ref(21), ref(21)) for i in range(4)],
        *[op(11 + i, "&", f"v{23 + 2 * i}_s", ref(21), ref(21)) for i in range(3)],
        op(14, "alternating_splat", "v32_v", *map(ref, [*range(10, 18), 21, 23, 25, 27])),
        op(15, "vstore", None, ref(1), ref(32)),
    ]
    bundles = [
        {"load": [["const", 1, 64], ["load", 21, 0]]},
        {"load": [["const", 10, 1], ["const", 12, 7]]},
        {"load": [["const", 14, 5], ["const", 16, 2**31]]},
        {"alu": [["^", addr, 21, 21] for addr in (11, 13, 15, 17)] + [["&", addr, 21, 21] for addr in (23, 25, 27)]},
        {"flow": [["vselect", 32, 10, 21, 20]]},
        {"store": [["vstore", 1, 32]]},
    ]
    return {"ssa_ops": ssa, "vector_group_lanes": {}}, bundles


def test_alternating_splat_symbolic_replay_uses_the_shifted_views():
    sched, bundles = fixture()
    assert check(bundles, sched).ok
    wrong_bases = copy.deepcopy(bundles)
    wrong_bases[4]["flow"][0][3:] = [20, 21]
    assert not check(wrong_bases, sched).ok


def test_alternating_splat_symbolic_replay_rejects_a_false_ssa_proof():
    sched, bundles = fixture()
    sched["ssa_ops"][-2]["srcs"][-1] = {"VReg": {"id": 12, "width": "scalar"}}
    with pytest.raises(ValueError, match="unequal carrier words"):
        check(bundles, sched)
