"""Exercise the source census without needing the untracked full SSA archive."""

from pathlib import Path
from runpy import run_path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MODULE = run_path(str(ROOT / "scripts/research/r14_anchor_carrier.py"))


def operand(number, width="vector"):
    return {"VReg": {"id": number, "width": width}}


def fixture():
    ops = []

    def add(dest, engine, opcode, srcs, round_no=None, kind=None, group=None):
        op = {
            "id": len(ops),
            "dest": dest,
            "engine": engine,
            "opcode": opcode,
            "srcs": srcs,
        }
        if round_no is not None:
            op["region"] = {"round": round_no, "kind": kind, "group": group}
        ops.append(op)

    add("v500_v", "load", "vload", [operand(0, "scalar")])
    add("v1_v", "valu", "==", [operand(0, "scalar"), operand(0, "scalar")])
    add("v2_v", "valu", "+", [operand(1), operand(1)])
    add("v3_v", "valu", "+", [operand(2), operand(1)])
    add("v4_v", "valu", "-", [operand(1), operand(1)])
    add("v5_v", "valu", "-", [operand(4), operand(3)])
    for i, offset in enumerate((3, 9, 15, 21)):
        add(f"v{200 + i}_s", "load", "const_choice", [{"Imm": offset}])
        add(
            f"v{210 + i}_s",
            "alu",
            "+",
            [operand(100, "scalar"), operand(200 + i, "scalar")],
        )
        add(f"v{220 + i}_v", "valu", "vbroadcast", [operand(210 + i, "scalar")])
    for group in range(32):
        left, right, root = 1000 + 3 * group, 1001 + 3 * group, 1002 + 3 * group
        add(f"v{left}_v", "flow", "vselect", [operand(800), operand(220), operand(221)])
        add(
            f"v{right}_v", "flow", "vselect", [operand(800), operand(222), operand(223)]
        )
        add(
            f"v{root}_v",
            "flow",
            "vselect",
            [operand(801), operand(left), operand(right)],
        )
        add(
            f"v{2000 + group}_v",
            "valu",
            "multiply_add",
            [operand(802), operand(5), operand(root)],
            14,
            "tree_access:gather",
            group,
        )
    for round_no, count in ((3, 32), (5, 24), (7, 32)):
        for group in range(count):
            base = 900
            if round_no == 7:
                base = 8000 + group
                add(
                    f"v{base}_v",
                    "valu",
                    "multiply_add",
                    [operand(802), operand(1), operand(900)],
                )
            add(
                f"v{3000 + round_no * 100 + group}_v",
                "valu",
                "multiply_add",
                [operand(802), operand(5), operand(base)],
                round_no,
                "tree_access:gather",
                group,
            )
    return {
        "ssa_ops": ops,
        "vector_group_lanes": {"500": [95, 96, 97, 98, 99, 100, 101, 102]},
    }


def test_shared_multiplier_and_anchor_census_rejects_mutation():
    program = fixture()
    result = MODULE["census"](program)
    assert result["r14_gather_fmas"] == result["r7_final_fmas"] == 32
    assert result["common_multiplier_u32"] == 0xFFFFFFFD
    assert result["anchor_offsets_from_header"] == [3, 9, 15, 21]
    program["ssa_ops"][-1]["srcs"][1] = operand(1)
    with pytest.raises(ValueError, match="multiplier readers"):
        MODULE["census"](program)


def test_carrier_archive_is_digest_bound():
    raw = (ROOT / "docs/research/r14-anchor-carrier/five-fields.jsonl").read_bytes()
    rows = MODULE["carrier_receipt"](raw)
    assert (rows["dual"]["groups"], rows["dual16"]["groups"]) == (11, 16)
    assert (rows["dual"]["pooled_arithmetic"], rows["dual16"]["pooled_arithmetic"]) == (
        52160,
        52120,
    )
    with pytest.raises(ValueError, match="digest"):
        MODULE["carrier_receipt"](raw + b" ")


def test_mismatched_constant_encoding_is_rejected():
    program = fixture()
    const = next(op for op in program["ssa_ops"] if op["dest"] == "v201_s")
    three = next(op for op in program["ssa_ops"] if op["dest"] == "v200_s")
    const["const_encodings"] = [
        {
            "enc": "alu",
            "opcode": "add",
            "producers": [three["id"], three["id"]],
            "reads": [3, 3],
        }
    ]
    with pytest.raises(ValueError, match="disagrees"):
        MODULE["census"](program)
