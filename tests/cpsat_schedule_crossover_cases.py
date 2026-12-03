"""Check parent identity, assignment validation and restriction scope."""

from pathlib import Path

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
