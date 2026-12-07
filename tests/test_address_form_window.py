"""Exercise both models on a pinned cut with address forms and an ordinary SelectChoice."""

from __future__ import annotations

import json
import subprocess
import sys

import pytest


@pytest.mark.parametrize("paid_full_offsets", [False, True])
def test_count_bounds_cli_keeps_address_and_select_choices_open(tmp_path, paid_full_offsets):
    ops = []
    lowered = []

    def op(engine, opcode, cycle, inputs=(), *, vector=False, imm=None, address_lanes=None):
        i = len(ops)
        srcs = [{"VReg": {"id": v, "width": "vector" if ops[v]["dest"].endswith("_v") else "scalar"}} for v in inputs]
        if imm is not None:
            srcs.append({"Imm": imm})
        if address_lanes is not None:
            srcs = [{"VReg": {"id": address_lanes, "width": "scalar"}}]
        row = dict(
            id=i,
            engine=engine,
            opcode=opcode,
            cycle=cycle,
            dep_ids=list(inputs),
            dest=f"v{i}_{'v' if vector else 's'}",
            srcs=srcs,
        )
        ops.append(row)
        lo = row.copy()
        if opcode == "select_choice":
            row["select_fma_vector_ops"] = 1
            lo.update(opcode="vselect", from_select_choice=i)
        lowered.append(lo)
        return i

    one = op("load", "const", 0, imm=1)
    two = op("load", "const", 0, imm=2)
    three = op("load", "const", 1, imm=3)
    vec_one = op("valu", "vbroadcast", 1, [one], vector=True)
    vec_two = op("valu", "vbroadcast", 1, [two], vector=True)
    stride = op("valu", "vbroadcast", 2, [three], vector=True)
    base_scalar = op("load", "load", 2, [one])
    base = op("valu", "vbroadcast", 3, [base_scalar], vector=True)
    offsets = []
    for k in (1, 2, 3):
        distance = op("load", "const", k + 3, imm=6 * k)
        offset = op("alu", "+", k + 4, [base_scalar, distance])
        offsets.append(op("valu", "vbroadcast", k + 5, [offset], vector=True))
    if paid_full_offsets:
        for j, k in enumerate((1, 3, 5, 7)):
            distance = op("load", "const", 11 + j, imm=3 * k)
            offset = op("alu", "+", 12 + j, [base_scalar, distance])
            offsets.append(op("valu", "vbroadcast", 13 + j, [offset], vector=True))
    bits = []
    for k in range(3):
        seed = op("load", "vload", k + 9, [base_scalar], vector=True)
        bits.append(op("valu", "&", k + 10, [seed, vec_one], vector=True))
    t = op("valu", "multiply_add", 20, [bits[0], vec_two, bits[1]], vector=True)
    doubled = op("valu", "+", 21, [t, t], vector=True)
    path = op("valu", "+", 22, [doubled, bits[2]], vector=True)
    addr = op("valu", "multiply_add", 23, [path, stride, base], vector=True)
    select = op("flow", "select_choice", 20, [bits[0], base, stride], vector=True)
    lanes = list(range(100, 108))
    for j, lane in enumerate(lanes):
        op("load", "vload", 24 + j // 2, [addr], vector=True, address_lanes=lane)
    for j, offset in enumerate(offsets):
        op("valu", "^", 24 + j // 6, [base, offset], vector=True)
    sched = dict(
        ssa_ops=ops,
        ops=lowered,
        vector_group_lanes={str(addr): lanes},
        run_options={"enable_valu_shift": True, "select_choice": "optimize"},
    )
    source, instance, result = (tmp_path / n for n in ("source.json", "instance.json", "result.json"))
    source.write_text(json.dumps(sched))
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "solver.count_bounds",
            "solve",
            str(source),
            "--window",
            "20:24",
            "--address-forms",
            "--write-instance",
            str(instance),
            "--out",
            str(result),
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    choices = {s["id"]: s["alts"] for s in json.loads(instance.read_text())["sites"]}
    assert set(choices[str(addr)]) == ({"a", "b", "c", "d"} if paid_full_offsets else {"a", "b", "c"})
    if paid_full_offsets:
        assert [op["engine"] for op in choices[str(addr)]["d"]["ops"]] == ["flow"] * 7
    assert set(choices[str(select)]) == {"vselect", "fma"}
    baseline = choices[str(addr)]["a"]["ops"]
    assert {o["id"] for o in baseline if o.get("shiftable")} == {f"o{doubled}", f"o{path}"}
    report = json.loads(result.read_text())
    assert report["solve"]["status"] == "OPTIMAL"
    assert report["solve"]["validation"]["ok"]
    assert report["address_build_options"] == {"address_forms": {str(addr): "c"}}
