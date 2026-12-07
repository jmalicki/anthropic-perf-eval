from collections import Counter

import json
import subprocess
import sys

import pytest

from scripts.research.joint_packet_bias import _recipe_overwrites, discover, solve
from scripts.research.joint_packet_bias_lower import materialize


def packet(*, subtract=False, shared=False, nonbit=False):
    delta = 1 if subtract else 3
    tail = ["-", 112, 104, 80] if subtract else ["multiply_add", 112, 80, 88, 104]
    tape = [
        {"load": [["const", 0, 10], ["const", 1, 13]]},
        {"load": [["const", 2, 10 - delta], ["const", 3, 13 - delta]]},
        {"load": [["const", 4, -delta]], "valu": [["vbroadcast", 16, 0], ["vbroadcast", 24, 1]]},
        {
            "valu": [
                ["vbroadcast", 32, 2],
                ["vbroadcast", 40, 3],
                ["vbroadcast", 88, 4],
                ["==", 72, 0, 0],
                ["==", 80, 0, 0],
            ]
        },
        {"flow": [["vselect", 96, 72, 16, 24]]},
        {"valu": [["multiply_add", 104, 56, 64, 96]]},
        {},
        {"valu": [tail]},
        *[{"load": [["vload", 128 + 8 * lane, 112 + lane]]} for lane in range(8)],
        {"store": [["vstore", 0, 128]]},
    ]
    if shared:
        tape[-1]["store"].append(["vstore", 1, 104])
    if nonbit:
        tape[3]["valu"][-1] = ["vbroadcast", 80, 0]
    return {"forest_height": 3, "batch_size": 8, "rounds": 2, "instrs": tape}


@pytest.mark.parametrize("subtract", [False, True])
def test_schedule_preserving_lowering(subtract):
    kernel = packet(subtract=subtract)
    ops, offers, literals, screened = discover(kernel)
    assert len(offers) == 1 and not screened
    choice = solve(ops, offers, literals, len(kernel["instrs"]), budget=1)
    assert choice["arithmetic_credit"] == 8
    output, receipt = materialize(kernel, offers, literals, choice)
    assert len(output["instrs"]) == len(kernel["instrs"])
    assert receipt["reaching_reads"] > 0
    used = Counter(op.engine for op in discover(output)[0])
    orig = Counter(op.engine for op in ops)
    assert used == orig + Counter({"flow": 2, "valu": -1})


def test_refuses_shared_intermediate_and_nonbit_predicate():
    _, offers, _, screened = discover(packet(shared=True))
    assert not offers and screened["shared_intermediate"] == 1
    assert not discover(packet(nonbit=True))[1]


def test_rejects_malformed_input_before_or_tools():
    kernel = packet()
    kernel["instrs"][0]["load"][0].append(37)
    with pytest.raises(ValueError, match="invalid instruction"):
        discover(kernel)


def test_mixed_predicate_reuse_bounds_new_read_tick():
    kernel = packet()
    kernel["instrs"][5]["alu"] = [["+", 73, 0, 1]]
    kernel["instrs"][6]["flow"] = [["vselect", 200, 72, 16, 24]]
    ops, offers, literals, _ = discover(kernel)
    (final,) = offers
    writer = next(i for i, op in enumerate(ops) if op.engine == "alu" and op.dest == 73)
    complement_writers, _, _ = _recipe_overwrites(ops, offers)[final]
    assert writer in complement_writers
    choice = solve(ops, offers, literals, len(kernel["instrs"]), budget=1)
    assert choice["selected"] == [final]
    assert choice["added_flow"][final][0] <= ops[writer].tick
    materialize(kernel, offers, literals, choice)


def test_requires_explicit_consistent_benchmark_layout():
    kernel = packet()
    kernel["instrs"][0]["load"][0] = ["load", 0, 0]
    kernel.pop("rounds")
    with pytest.raises(ValueError, match="rounds must be an integer"):
        discover(kernel)
    kernel.update(rounds=12, n_nodes=999)
    with pytest.raises(ValueError, match="n_nodes must agree"):
        discover(kernel)


def test_cli_refuses_hardlinks_and_case_aliases(tmp_path):
    source = tmp_path / "source.json"
    original = json.dumps(packet())
    source.write_text(original)
    link = tmp_path / "link.json"
    link.hardlink_to(source)
    for report, out in ((link, tmp_path / "out.json"), (tmp_path / "Out.json", tmp_path / "out.json")):
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "scripts.research.joint_packet_bias",
                str(source),
                "--report",
                str(report),
                "--out",
                str(out),
            ],
            capture_output=True,
            text=True,
        )
        assert result.returncode == 2
        assert source.read_text() == original and not out.exists()
