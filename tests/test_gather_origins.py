"""Regression controls for translating a load while preserving its other address users."""

import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory


def exercise():
    from solver.gather_origins import narrow_ssa  # ortools: child process launched by test_narrow_ssa
    from scripts.narrow_gather_origins import certify, unplaced  # ortools: child process launched by test_narrow_ssa
    from scripts.narrow_gather_origins import write_outputs  # ortools: child process launched by test_narrow_ssa

    # A shorter tree makes a formerly in-bounds eight-word read fault.
    opts = {"rounds": 1, "batch_size": 8, "forest_height": 2}
    contract = {"preconditions": {"header-matches-shape": {"n_nodes": 1}}}
    for bad in (
        {"run_options": {**opts, "n_nodes": 1}},
        {"run_options": opts, "n_nodes": 1},
        {"run_options": opts, "memory_contract": contract},
    ):
        for verify in (certify, unplaced):
            try:
                verify(bad)
            except ValueError as e:
                assert "n_nodes" in str(e)
            else:
                raise AssertionError("accepted conflicting source geometry")

    def reg(i, width="scalar"):
        return {"VReg": {"id": i, "width": width}}

    def op(i, code, engine, dest, *args):
        return {
            "id": i,
            "opcode": code,
            "engine": engine,
            "dest": dest,
            "srcs": list(args),
        }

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
    # Exercise the same serialization and both-ABI certification as a native
    # export. v1 is the translated address, v11 is a second vector lane.
    source = {
        "run_options": opts,
        "ssa_placement": "unplaced",
        "vector_group_lanes": lanes,
        "ssa_ops": [ops[0], ops[2], op(5, "store", "store", None, reg(0), reg(18))],
    }
    with TemporaryDirectory() as tmp:
        src = Path(tmp) / "input.json"
        out = Path(tmp) / "output.json"
        for reads in ([], ["v1_s"], ["v11_s"], ["v10_v"], ["v18_s"]):
            inventory = [{"op": 5, "reads": reads, "observed": False}] if reads else []
            src.write_text(json.dumps({**source, "auxiliary_uses": inventory}))
            run = subprocess.run(
                [sys.executable, "-m", "scripts.narrow_gather_origins", src, out],
                capture_output=True,
                check=True,
                text=True,
            )
            selected = reads in ([], ["v18_s"])
            assert json.loads(run.stdout)["selected"] == ([[2, 7]] if selected else [])
            exported = json.loads(out.read_text())
            assert exported["auxiliary_uses"] == inventory
            assert exported["ssa_ops"][0]["srcs"] == [{"Imm": 7 if selected else 0}]
            assert (exported["ssa_ops"][1]["dest"] == "v18_s") == selected
            out.unlink()
        for extra, error in (
            ({}, "auxiliary_uses"),
            (
                {"auxiliary_uses": [{"op": 0, "reads": [], "observed": True}]},
                "trace observations",
            ),
            (
                {"auxiliary_uses": [{"op": 2, "reads": ["v11_s"], "observed": False}]},
                "preceding definition",
            ),
        ):
            src.write_text(json.dumps({**source, **extra}))
            run = subprocess.run(
                [sys.executable, "-m", "scripts.narrow_gather_origins", src, out],
                capture_output=True,
                text=True,
                check=False,
            )
            assert run.returncode != 0 and error in run.stderr and not out.exists(), run.stderr
    # An alternate "ones" would yield the old address after translation.
    # An independent derivation of two from one+one also loses its provider.
    options = [{"enc": "broadcast"}, {"enc": "ones"}]
    derived = [{"enc": "broadcast"}, {"enc": "derive", "operands": [1, 1]}]
    vec_lanes = {**lanes, "40": list(range(41, 49))}
    broadcast_ops = [
        op(0, "const", "load", "v1_s", {"Imm": 1}),
        {
            **op(1, "vbroadcast", "valu", "v40_v", reg(1)),
            "vector_const_alternatives": options,
        },
        op(2, "vload", "load", "v10_v", reg(41)),
        op(3, "store", "store", None, reg(99), reg(18)),
        op(4, "const", "load", "v2_s", {"Imm": 2}),
        {
            **op(5, "vbroadcast", "valu", "v50_v", reg(2)),
            "vector_const_alternatives": derived,
        },
    ]
    (out, _), audit = narrow_ssa(broadcast_ops, vec_lanes, {2})
    assert audit["selected"] == [[2, 7]]
    assert out[0]["srcs"] == [{"Imm": 8}]
    assert out[1]["vector_const_alternatives"] == out[5]["vector_const_alternatives"] == [{"enc": "broadcast"}]
    legacy = [{**o, "const_alu_derivable": True} if o["id"] in (0, 4) else o for o in broadcast_ops]
    (out, _), _ = narrow_ssa(legacy, vec_lanes, {2})
    assert not out[0]["const_alu_derivable"] and not out[4]["const_alu_derivable"]
    # A native select lowered as predicate*yes+no assumes no == 0.
    select_ops = [
        op(0, "const", "load", "v1_s", {"Imm": 2}),
        op(1, "const", "load", "v2_s", {"Imm": 0}),
        {
            **op(2, "select_choice", "flow", "v3_s", reg(80), reg(1), reg(2)),
            "select_fma_vector_ops": 1,
            "select_fma_slot_offset": 1,
            "select_result_latency": 1,
        },
        op(3, "vload", "load", "v10_v", reg(3)),
        op(4, "store", "store", None, reg(90), reg(18)),
    ]
    (_, _), audit = narrow_ssa(select_ops, lanes, {3})
    assert audit["selected"] == []
    cached = [{**o, "select_fma_slot_offset": 0, "fma_only_deps": []} if o["id"] == 2 else o for o in select_ops]
    (_, _), audit = narrow_ssa(cached, lanes, {3})
    assert audit["selected"] == []
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        from unittest.mock import patch
        from scripts import narrow_gather_origins as planner

        output = root / "result"
        output.mkdir()  # Even an existing empty directory must survive.
        try:
            write_outputs(output, True, {}, {})
        except FileExistsError:
            pass
        else:
            raise AssertionError("replaced an existing directory")
        assert output.is_dir() and not list(output.iterdir())
        output.rmdir()
        try:
            write_outputs(output, True, {}, {"unserializable": object()})
        except TypeError:
            pass
        else:
            raise AssertionError("accepted unserializable certificate")
        assert not output.exists()

        rename = planner.publish_directory

        def interrupted(staged, dest):
            rename(staged, dest)
            raise KeyboardInterrupt

        with patch.object(planner, "publish_directory", interrupted):
            try:
                write_outputs(output, True, {"program": True}, {"proof": True})
            except KeyboardInterrupt:
                pass
            else:
                raise AssertionError("expected interruption")
        assert (output / "program.json").read_text() == '{"program":true}'
        assert (output / "certificate.json").read_text() == '{"proof":true}'
        assert list(root.iterdir()) == [output]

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
