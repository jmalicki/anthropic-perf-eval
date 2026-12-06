"""Regression controls for translating a load while preserving its other address users."""

from pathlib import Path
import os
import subprocess
import sys


def exercise():
    from solver.gather_origins import narrow_ssa

    def reg(i, width="scalar"):
        return {"VReg": {"id": i, "width": width}}

    def op(i, code, engine, dest, *args):
        return {"id": i, "opcode": code, "engine": engine, "dest": dest, "srcs": list(args)}

    # P feeds a scalar-load candidate and a large modular multiplication.
    # C can absorb the changed product; the second store must keep its old value.
    coeff = 2**30 + 1
    ops = [
        op(0, "const", "load", "v1_s", {"Imm": 0}),
        op(1, "const", "load", "v2_s", {"Imm": coeff}),
        op(2, "vload", "load", "v10_v", reg(1)),
        op(3, "*", "alu", "v4_s", reg(1), reg(2)),
        op(4, "add_imm", "flow", "v5_s", reg(4), {"Imm": 11}),
        op(5, "store", "store", None, reg(90), reg(18)),
        op(6, "store", "store", None, reg(91), reg(5)),
    ]
    lanes = {"10": list(range(11, 19))}
    (out, groups), result = narrow_ssa(ops, lanes, {2}, certificate=True)
    assert result["status"] == "OPTIMAL" and result["selected"] == [[2, 7]]
    assert out[2]["dest"] == "v18_s" and groups == {}
    shifts = dict(result["displacements"])
    assert shifts[0] == [7] and shifts[2] == [0] * 8 and shifts[4] == [0]
    assert (out[0]["srcs"][0]["Imm"] * coeff + out[4]["srcs"][1]["Imm"]) % 2**32 == 11
    assert ops[0]["srcs"][0]["Imm"] == 0 and ops[2]["opcode"] == "vload"

    for protected, observed in (
        (set(), ops),
        ({2}, ops + [op(7, "store", "store", None, reg(92), reg(1))]),
        ({2}, ops + [op(7, "store", "store", None, reg(92), reg(11))]),
    ):
        unchanged, audit = narrow_ssa(observed, lanes, protected)
        assert audit["status"] == "OPTIMAL" and audit["selected"] == []
        assert unchanged == (observed, lanes)
    traced = [{**o, "trace_id": 0} if o["id"] == 2 else o for o in ops]
    try:
        narrow_ssa(traced, lanes, {2})
    except ValueError:
        pass
    else:
        raise AssertionError("trace discarded")


def test_narrow_ssa():
    root = str(Path(__file__).resolve().parents[1])
    subprocess.run([sys.executable, __file__], check=True, env={**os.environ, "PYTHONPATH": root})


if __name__ == "__main__":
    exercise()
