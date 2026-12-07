"""Exercise the weighted all-horizon proposition and original model binding."""

from pathlib import Path

import pytest

from endpoint import read_model
from scripts.research.cpsat_incumbent_neighborhood import hint_values
from scripts.research.cpsat_schedule_crossover import verify_assignment
from weighted_landmark import build_weighted, build_weighted_optional, head_issues, landmark_lag

SOURCE = Path(__file__).resolve().parents[1] / "docs/research/native-proof-strength/native-control.pb.gz"


def test_disjointness_is_proved_before_using_endpoint_credits():
    assert landmark_lag(52_441, 1, 2, 2, 47, 3, 64, 60) == (877, 879)
    with pytest.raises(ValueError, match="disjoint"):
        landmark_lag(180, 1, 2, 2, 0, 3, 0, 60)
    assert landmark_lag(181, 1, 2, 2, 120, 3, 120, 60) == (6, 6)
    with pytest.raises(ValueError, match="invalid workload geometry"):
        landmark_lag(52_441, 1, 0, 2, 47, 3, 64, 60)


def test_head_capacity_allows_later_issue_but_no_issue_before_release():
    assert head_issues([1, 1, 1, 2, 3, 3], 2, 1, 2) == [2, 2]
    assert head_issues([2, 2, 3], 6, 1, 2) == [0, 2]


def test_native_weighted_landmark_adds_one_unconditional_row():
    raw = read_model(SOURCE)
    model, receipt = build_weighted(raw)
    assert receipt["total_mass"] == 52_441
    assert receipt["head_credit"] == 47 and receipt["drain_credit"] == 64
    assert receipt["lag"] == 879 and receipt["preliminary_lag"] == 877
    row = model.constraints[-1]
    assert not row.enforcement_literal
    assert list(zip(row.linear.vars, row.linear.coeffs, strict=True)) == [
        (receipt["goal_index"], 1),
        (receipt["anchor_index"], -1),
    ]
    assert row.linear.domain[0] == 879
    verify_assignment(model, hint_values(model))
    del model.constraints[-1]
    assert model.SerializeToString() == raw


def test_optional_work_has_no_drain_claim_and_preserves_source_hint():
    raw = read_model(SOURCE)
    model, receipt = build_weighted_optional(raw)
    guards = receipt["optional_guards"]
    assert len(guards) == len(set(guards)) == 256
    assert receipt["minimum_optional_tail"] == 36
    assert receipt["head_credit"] == 47 and receipt["weighted_row_lower"] == 52_690
    row = model.constraints[-1]
    assert not row.enforcement_literal
    assert list(zip(row.linear.vars, row.linear.coeffs, strict=True)) == [
        (receipt["goal_index"], 60),
        (receipt["anchor_index"], -60),
        *((bit, -8) for bit in guards),
    ]
    verify_assignment(model, hint_values(model))
    del model.constraints[-1]
    assert model.SerializeToString() == raw


def test_load_and_optional_row_for_every_source_horizon():
    import z3

    m, clock, k = z3.Ints("makespan first_load optional")
    solver = z3.Solver()
    solver.add(k >= 0, clock >= 0, 60 * m - 8 * k >= 52877, m - clock >= 879)
    # The five-tick projections rule out all three conditions at M=882.
    solver.add(z3.Implies(m == 882, z3.Not(z3.Or(clock >= 3, z3.And(clock >= 2, k >= 2), z3.And(clock >= 1, k >= 4)))))
    solver.add(15 * m - 2 * clock - k < 13225)
    assert solver.check() == z3.unsat


def test_native_delay_receipts_replay_at_each_threshold():
    import gzip
    import json
    from ortools.sat import cp_model_pb2
    from choice_lags import add_choice_lags
    from load_startup import startup_projection
    from prefix import task_list
    from prefix_idle import check_assignment
    from startup_compare import unique_variable

    source = cp_model_pb2.CpModelProto.FromString(read_model(SOURCE))
    optional = {g for engine, _, g in task_list(source) if engine == "cumul_valu" and g is not None and g >= 0}
    assert len(optional) == 323
    anchor = unique_variable(source, "c1")
    add_choice_lags(source, {i for i, v in enumerate(source.variables) if list(v.domain) == [0, 1]})
    receipt = json.loads(gzip.decompress(SOURCE.with_name("load-startup-root.json.gz").read_bytes()))
    assert [(row["minimum_load_tick"], row["minimum_k"]) for row in receipt["startup"]] == [(3, 0), (2, 2), (1, 4)]
    for row in receipt["startup"]:
        model, _, _, _ = startup_projection(source, anchor, optional, row["minimum_load_tick"], row["minimum_k"])
        values = bytes.fromhex(row["assignment_hex"])
        check_assignment(model, values)
        objective = model.proto.objective
        score = objective.scaling_factor * (
            objective.offset + sum(c * values[i] for i, c in zip(objective.vars, objective.coeffs, strict=True))
        )
        assert score == row["net_upper"] == row["compulsory"] + 8 * (row["early_optional"] - row["optional"])
        assert row["status"] == "OPTIMAL" and score < 151
