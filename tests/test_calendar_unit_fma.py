import json
import subprocess
import sys

import pytest

import problem
from scripts.research.calendar_unit_fma import rewrite
from verification.packet_layout_frame import compare


def test_unit_products_lower_in_place_and_dead_setup_preserves_counted_bundles():
    tape = [
        {"load": [["const", 0, -1], ["const", 40, 1]]},
        {"valu": [["vbroadcast", 0, 0]]},
        {"valu": [["==", 24, 16, 16]]},
        {"valu": [["multiply_add", 32, 8, 0, 16], ["multiply_add", 48, 24, 8, 16]]},
        {"store": [["store", 40, 32], ["store", 40, 48]]},
    ]
    result, report = rewrite(tape)
    assert report == {
        "lowered_live_fmas": 2,
        "removed_pure_slots": {"load:const": 1, "valu:vbroadcast": 1, "valu:==": 1},
    }
    assert result[1] == result[2] == {"valu": []}
    assert result[3] == {"valu": [["-", 32, 16, 8], ["+", 48, 16, 8]]}
    assert compare(tape, result) == "PROVED"
    for code in (tape, result):
        machine = problem.Machine([0, 0], code, problem.DebugInfo({}))
        machine.run()
        assert machine.cycle == 5


def test_unit_proof_uses_precommit_words_and_keeps_shared_constant_setup():
    tape = [
        {"load": [["const", 0, 4294967295]]},
        {"valu": [["vbroadcast", 0, 0]]},
        {"load": [["const", 3, 2]], "valu": [["multiply_add", 32, 0, 8, 16]]},
        {"valu": [["multiply_add", 48, 0, 8, 16]], "store": [["vstore", 40, 32]]},
        {"store": [["vstore", 40, 48]]},
    ]
    result, report = rewrite(tape)
    assert report == {"lowered_live_fmas": 1, "removed_pure_slots": {}}
    assert result[2]["valu"] == [["-", 32, 16, 8]]
    assert result[3] == tape[3]
    assert compare(tape, result) == "PROVED"
    assert rewrite(tape, lower_fmas=False)[0] == tape


def test_whole_kernel_peephole_refuses_control_flow():
    with pytest.raises(ValueError, match="straight-line"):
        rewrite([{"flow": [["jump", 0]]}])


@pytest.mark.parametrize(
    ("engine", "slot"),
    [
        ("alu", ["+", 0, 1, 2]),
        ("valu", ["+", 0, 8, 16]),
        ("valu", ["multiply_add", 0, 8, 16, 24]),
        ("valu", ["vbroadcast", 0, 8]),
        ("load", ["const", 0, 1]),
        ("load", ["load", 0, 1]),
        ("load", ["load_offset", 0, 8, 7]),
        ("load", ["vload", 0, 8]),
        ("flow", ["add_imm", 0, 1, 2]),
        ("flow", ["select", 0, 1, 2, 3]),
        ("flow", ["vselect", 0, 8, 16, 24]),
        ("store", ["store", 0, 1]),
        ("store", ["vstore", 0, 8]),
    ],
)
def test_rewrite_and_proof_reject_malformed_frozen_slot_shapes(engine, slot):
    tape = [{engine: [slot]}]
    assert compare(tape, rewrite(tape)[0]) == "PROVED"
    for bad_slot in (slot[:-1], [*slot, 123], [slot[0], "0", *slot[2:]], [slot[0], True, *slot[2:]]):
        malformed = [{engine: [bad_slot]}]
        with pytest.raises(ValueError, match="invalid .*instruction"):
            rewrite(malformed)
        with pytest.raises(ValueError, match="invalid .*instruction"):
            compare(malformed, tape)
        with pytest.raises(ValueError, match="invalid .*instruction"):
            compare(tape, malformed)


@pytest.mark.parametrize(
    ("engine", "slot"),
    [
        ("load", ["const", 0, 1, 123]),
        ("valu", ["vbroadcast", 0, 8, 123]),
        ("flow", ["add_imm", 0, 1, 2, 123]),
        ("load", ["const", 0, [1]]),
        ("alu", ["!=", 0, 1, 2]),
    ],
)
def test_cli_never_writes_a_tape_from_a_malformed_source(tmp_path, engine, slot):
    source, output = tmp_path / "source.json", tmp_path / "output.json"
    source.write_text(json.dumps({"instrs": [{engine: [slot]}]}))
    result = subprocess.run(
        [sys.executable, "-m", "scripts.research.calendar_unit_fma", str(source), "--out", str(output)],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 2
    assert "invalid" in result.stderr and "instruction" in result.stderr
    assert "PROVED" not in result.stdout
    assert not output.exists()
