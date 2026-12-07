"""Check parent identity, assignment validation and restriction scope."""

from pathlib import Path
import sys

import pytest

from ortools.sat import cp_model_pb2

from scripts.research.cpsat_incumbent_cases import make_case
from scripts.research.cpsat_incumbent_neighborhood import hint_values
from scripts.research.cpsat_schedule_crossover import parent_pair, restrict, verify_assignment


def parents(out, a, b):
    paths = [out / "a.pb", out / "b.pb"]
    for p, gaps in zip(paths, (a, b), strict=True):
        model, _ = make_case(12, gaps, (2, 1))
        assert model.export_to_file(str(p))
    return paths


def test_envelope_keeps_full_constraints_and_common_hint(tmp_path: Path):
    source, index, ((left, _), (right, _)) = parent_pair(parents(tmp_path, (4, 7), (6,)))
    u, _ = restrict(source, index, left, right, 12, "unrestricted", 1)
    e, choices = restrict(source, index, left, right, 12, "envelope", 1)
    r, relink = restrict(source, index, left, right, 12, "relink", 1)
    assert u.solution_hint == e.solution_hint
    assert u.constraints == e.constraints == r.constraints == source.constraints
    assert e.variables == r.variables
    assert choices["cycle_domains"] > 0
    assert relink["hint_ops_from_shorter"] and relink["hint_ops_from_longer"]
    compact = [i // 3 for i in range(36)] + [12]
    verify_assignment(source, compact)
    verify_assignment(e, compact)


def test_parent_audit_fails_for_different_graph_or_invalid_hint(tmp_path: Path):
    paths = parents(tmp_path, (4, 7), (6,))
    raw = paths[1].read_bytes()
    other = cp_model_pb2.CpModelProto.FromString(raw)
    other.name = "different graph fingerprint"
    paths[1].write_bytes(other.SerializeToString())
    with pytest.raises(ValueError, match="outside their hints"):
        parent_pair(paths)
    other = cp_model_pb2.CpModelProto.FromString(raw)
    other.solution_hint.values[-1] = 1
    paths[1].write_bytes(other.SerializeToString())
    with pytest.raises(ValueError, match="violates"):
        parent_pair(paths)


def test_assignment_checks_one_selected_signed_literal():
    model = cp_model_pb2.CpModelProto()
    for name in ("a", "b", "makespan"):
        model.variables.add(name=name, domain=[0, 1])
    model.objective.CopyFrom(cp_model_pb2.CpObjectiveProto(vars=[2], coeffs=[1], scaling_factor=1))
    model.constraints.add(name="two_arms").exactly_one.literals.extend([0, -2])
    for values in ([0, 0, 1], [1, 1, 1]):
        verify_assignment(model, values)
    for values in ([0, 1, 1], [1, 0, 1]):
        with pytest.raises(ValueError, match="violates exactly_one"):
            verify_assignment(model, values)


def test_parent_and_witness_audits_enforce_the_objective_domain(tmp_path: Path):
    paths = parents(tmp_path, (4, 7), (6,))
    for path in paths:
        model = cp_model_pb2.CpModelProto.FromString(path.read_bytes())
        # Both makespans are in the variable domain, but 14 falls in the objective-domain hole.
        model.objective.domain[:] = [1, 13, 15, 24]
        path.write_bytes(model.SerializeToString())
    verify_assignment(model, hint_values(model))
    with pytest.raises(ValueError, match="violates the original makespan objective domain"):
        parent_pair(paths)

    model.objective.domain[:] = [1, 12, 14, 24]
    with pytest.raises(ValueError, match="violates the original makespan objective domain"):
        verify_assignment(model, hint_values(model))


@pytest.mark.parametrize(
    "change",
    [
        {"vars": [0]},
        {"coeffs": [-1]},
        {"offset": 1},
        {"scaling_factor": -1},
        {"vars": [0, 1], "coeffs": [1, 1]},
    ],
)
def test_non_makespan_objectives_are_rejected(tmp_path: Path, change):
    paths = parents(tmp_path, (4, 7), (6,))
    for path in paths:
        model = cp_model_pb2.CpModelProto.FromString(path.read_bytes())
        objective = {"vars": list(model.objective.vars), "coeffs": [1], "scaling_factor": 1} | change
        model.objective.CopyFrom(cp_model_pb2.CpObjectiveProto(**objective))
        path.write_bytes(model.SerializeToString())
    with pytest.raises(ValueError, match="integer makespan minimization objective"):
        parent_pair(paths)


def test_optional_lane_envelope_uses_only_lanes_active_in_both_parents():
    source = cp_model_pb2.CpModelProto()
    for name in ("c0", "shift_0", "alu_c0_0", "c1", "shift_1", "alu_c1_0", "makespan"):
        source.variables.add(name=name, domain=(0, 1) if name.startswith("shift_") else (0, 20))
    from scripts.research.cpsat_incumbent_neighborhood import Operations

    index = Operations.inspect(source)
    left = (3, 1, 2, 8, 0, 0, 10)
    right = (2, 1, 1, 8, 0, 0, 9)
    ordinary, _ = restrict(source, index, left, right, 8, "envelope", 1)
    shaped, counts = restrict(source, index, left, right, 8, "envelope", 1, lane_envelope=True)
    assert ordinary.variables[2].domain == [0, 20]
    assert shaped.variables[2].domain == [0, 3]
    assert shaped.variables[5].domain == [0, 20]
    assert counts["lane_domains"] == 1


def test_paired_suffix_can_change_prefix_mode_at_the_fixed_clock():
    from scripts.research.cpsat_incumbent_neighborhood import Operations
    from scripts.research.cpsat_paired_suffix import prepare

    source = cp_model_pb2.CpModelProto()
    for name, domain in (("c0", [0, 3]), ("c1", [0, 3]), ("c2", [0, 3]), ("shift_0", [0, 1]), ("makespan", [1, 4])):
        source.variables.add(name=name, domain=domain)
    for successor, predecessor in ((2, 0), (2, 1), (4, 2)):
        row = source.constraints.add().linear
        row.vars[:] = [successor, predecessor]
        row.coeffs[:] = [1, -1]
        row.domain[:] = [1, 2**63 - 1]
    for clock, enforcement in ((0, [-4]), (1, []), (0, [3])):
        interval = source.constraints.add(enforcement_literal=enforcement).interval
        interval.start.vars[:] = [clock]
        interval.start.coeffs[:] = [1]
        interval.size.offset = 1
        interval.end.vars[:] = [clock]
        interval.end.coeffs[:] = [1]
        interval.end.offset = 1
    # Task zero may leave the vector engine. Task one can only issue there.
    for indices in ([3, 4], [5]):
        resource = source.constraints.add().cumulative
        resource.capacity.offset = 1
        resource.intervals.extend(indices)
        for _ in indices:
            resource.demands.add().offset = 1
    source.objective.vars[:] = [4]
    source.objective.coeffs[:] = [1]
    source.objective.scaling_factor = 1.0

    longer = [0, 2, 3, 1, 4]
    shorter = [0, 1, 2, 0, 3]
    witness = [0, 0, 1, 1, 2]
    for assignment in (longer, shorter, witness):
        verify_assignment(source, assignment)
    index = Operations.inspect(source)
    paired, pinned = prepare(source, index, longer, shorter, 2, 2, "paired")
    modes, opened = prepare(source, index, longer, shorter, 2, 2, "paired-modes")
    assert pinned["additional_open_modes"] == 0
    assert opened["additional_open_modes"] == 1
    assert paired.variables[0].domain == modes.variables[0].domain == [0, 0]
    assert paired.solution_hint == modes.solution_hint
    with pytest.raises(ValueError, match="violates a variable domain"):
        verify_assignment(paired, witness)
    verify_assignment(modes, witness)


@pytest.mark.parametrize("symlink", [False, True])
def test_paired_suffix_requires_new_output_directory(tmp_path, monkeypatch, capsys, symlink):
    from scripts.research.cpsat_paired_suffix import main

    inputs = parents(tmp_path, (4, 7), (6,))
    directory = tmp_path / "existing"
    directory.mkdir()
    stale = directory / "paired.solution.json"
    stale.write_text("existing output")
    out = tmp_path / "link" if symlink else directory
    if symlink:
        out.symlink_to(directory, target_is_directory=True)
    monkeypatch.setattr(sys, "argv", ["paired-suffix", *map(str, inputs), "--out", str(out)])
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 2
    assert "use a new output directory" in capsys.readouterr().err
    assert list(directory.iterdir()) == [stale]
    assert stale.read_text() == "existing output"
