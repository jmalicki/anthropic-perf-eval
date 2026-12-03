"""Check paired scratch translation and retiming against physical validation."""

from ortools.sat.python import cp_model
import pytest

from scripts.research.constant_issue_repair import lift_source
from scripts.research.joint_scratch_calendar import (
    Version,
    against_fixed,
    build_joint,
    materialize,
    pair_edges,
    scratch_versions,
)
from scripts.research.scratch_version_layout import ScratchLayout

from problem import SCRATCH_SIZE


def run(model):
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_deterministic_time = 1.0
    return solver, solver.solve(model.calendar.model)


def test_translation_can_release_a_hard_anti_dependency():
    code = [
        {"load": [["const", 0, 1]]},
        {"flow": [["add_imm", 2, 0, 10]], "load": [["const", 0, 3]]},
        {"alu": [["+", 3, 0, 0]]},
    ]
    tape = {"forest_height": 3, "batch_size": 8, "rounds": 1, "instrs": code}
    _, physical = lift_source(tape)
    layout = ScratchLayout(code, SCRATCH_SIZE)
    versions = scratch_versions(layout, physical, SCRATCH_SIZE)
    writer = next(op.index for op in physical.ops if op.slot == ["const", 0, 3])
    moving = next(root for root, parts in versions.items() if any(part.writer == writer for part in parts))
    hint = [op.cycle for op in physical.ops]
    fixed = build_joint(physical, layout, [], 2, advance=1, delay=0, max_bases=4, hint=hint)
    assert run(fixed)[1] == cp_model.INFEASIBLE
    joint = build_joint(physical, layout, [moving], 2, advance=1, delay=0, max_bases=4, hint=hint)
    solver, status = run(joint)
    assert status == cp_model.OPTIMAL
    bases, clocks = joint.assignment(solver)
    assert bases[moving] != layout.components[moving].origin
    output, evidence = materialize(tape, physical, joint, bases, clocks)
    assert len(output["instrs"]) == 2
    assert evidence["checked_scratch_reads"] > 0
    with pytest.raises(ValueError, match="in-horizon"):
        materialize(tape, physical, joint, bases, [clock + 1 for clock in clocks])


def test_shared_candidate_words_preserve_same_cycle_source_reads():
    left = Version(0, 1, 4, 0, (1,))
    right = Version(0, 5, 6, 2, (3,))
    assert pair_edges([left], 0, {0: [right]}, 0) == ((0, 2, 1), (1, 2, 0))
    assert pair_edges([left], 1, {0: [right]}, 0) == ()
    conflicting = Version(0, 3, 7, 4, ())
    assert pair_edges([left], 0, {0: [conflicting]}, 0) is None
    assert against_fixed([left], 0, [[right]], [[right.born]]) == ((0, 2, 1), (1, 2, 0))
    assert against_fixed([left], 0, [[conflicting]], [[conflicting.born]]) is None


def test_materialization_preserves_empty_issue_ticks():
    code = [{"load": [["const", 0, 1]]}, {"alu": []}, {"alu": [["+", 1, 0, 0]]}]
    tape = {"forest_height": 3, "batch_size": 8, "rounds": 1, "instrs": code}
    _, physical = lift_source(tape)
    layout = ScratchLayout(code, SCRATCH_SIZE)
    joint = build_joint(physical, layout, [], 3, advance=0, delay=0, max_bases=1, hint=[0, 2])
    solver, status = run(joint)
    assert status == cp_model.OPTIMAL
    bases, clocks = joint.assignment(solver)
    assert clocks == [0, 2]
    output, _ = materialize(tape, physical, joint, bases, clocks)
    assert output["instrs"] == code

    # The gap also survives when a vector issues as eight scalar lanes.
    code = [
        {"load": [["const", 0, 1]]},
        {"alu": []},
        {"valu": [["+", 8 + 8 * i, 0, 0] for i in range(6)]},
        {"valu": [["+", 56, 0, 0]]},
    ]
    tape = tape | {"instrs": code}
    _, physical = lift_source(tape)
    layout = ScratchLayout(code, SCRATCH_SIZE)
    clocks = [0, *([2] * 7)]
    joint = build_joint(physical, layout, [], 3, advance=1, delay=0, max_bases=1, hint=clocks)
    bases = {root: component.origin for root, component in layout.components.items()}
    output, evidence = materialize(tape, physical, joint, bases, clocks)
    assert len(output["instrs"]) == 3
    assert output["instrs"][1] == {"alu": []}
    assert len(output["instrs"][2]["valu"]) == 6
    assert len(output["instrs"][2]["alu"]) == 8
    assert evidence["shifted_vectors"] == 1
