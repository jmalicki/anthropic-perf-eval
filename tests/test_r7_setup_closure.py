"""Regression coverage for the scratch-effect boundary of sparse lowering."""

from pathlib import Path
from runpy import run_path

import pytest

import problem


STUDY = Path(__file__).resolve().parents[1] / "docs/research/r7-setup-closure/study_setup.py"


@pytest.fixture(scope="module")
def sparse():
    return run_path(str(STUDY))["sparse_vector_writes"]


def test_refuses_coreid_between_a_sparse_producer_and_an_alu_vacancy(sparse):
    # The one live broadcast lane stores 7 on the original schedule.
    # Moving it to the free ALU port after coreid would read 0 instead.
    full = [("+", 100 + lane, 0, 0) for lane in range(problem.SLOT_LIMITS["alu"])]
    tape = [
        {"load": [("const", 1, 7)]},
        {"alu": full, "valu": [("vbroadcast", 16, 1)]},
        {"alu": full, "flow": [("coreid", 1)]},
        {},
        {"store": [("store", 0, 16)]},
    ]
    original = problem.Machine([0], tape, problem.DebugInfo({}))
    original.run()
    assert original.mem == [7]
    with pytest.raises(ValueError, match="unsupported instruction.*coreid"):
        sparse(tape)


@pytest.mark.parametrize(
    ("bundle", "message"),
    [
        ({"flow": [("trace_write", 16)]}, "unsupported instruction.*trace_write"),
        ({"flow": [("cond_jump_rel", 0, 4)]}, "unsupported instruction.*cond_jump_rel"),
        ({"debug": []}, "unsupported bundle engine.*debug"),
        ({"valu": [("unmodeled", 0, 8, 16)]}, "unsupported instruction.*unmodeled"),
        ({"flow": [("add_imm", 0, 1)]}, "unsupported instruction.*add_imm"),
        ({"load": [("load", 0, True)]}, "unsupported instruction.*load"),
        ({"load": [("vload", problem.SCRATCH_SIZE - 7, 0)]}, "scratch access out of bounds"),
        ({"store": [("store", -1, 0)]}, "scratch access out of bounds"),
    ],
)
def test_refuses_unmodeled_or_invalid_effects(sparse, bundle, message):
    with pytest.raises(ValueError, match=message):
        sparse([bundle])


def test_supported_empty_engine_keeps_its_counted_bundle(sparse):
    tape = [{"alu": []}, {"load": [("const", 1, 7)]}]
    changed, _ = sparse(tape)
    assert changed == tape


def test_does_not_spend_an_uncounted_bundle_as_a_scalar_slot(sparse):
    full = [("+", 100 + lane, 0, 0) for lane in range(problem.SLOT_LIMITS["alu"])]
    tape = [
        {"load": [("const", 1, 7)]},
        {"alu": full, "valu": [("vbroadcast", 16, 1)]},
        {"alu": full},
        {},
        {"store": [("store", 0, 16)]},
    ]
    changed, edits = sparse(tape)
    assert not edits["narrowed_vector_writes"]
    assert changed == tape
    for program in (tape, changed):
        machine = problem.Machine([0], program, problem.DebugInfo({}))
        machine.run()
        assert machine.cycle == 4
        assert machine.mem == [7]
