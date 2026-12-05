from hashlib import sha256
from itertools import product
import json
from pathlib import Path

import pytest

from ortools.sat import cp_model_pb2
import z3


def test_translation_preserves_guarded_source_differences(monkeypatch):
    root = Path(__file__).resolve().parents[1]
    for folder in ("packages/cpsat_lab", "docs/research/native-proof-strength"):
        monkeypatch.syspath_prepend(str(root / folder))
    from global_service import relative_bounds

    model = cp_model_pb2.CpModelProto()
    for name, domain in (("m", [4, 8]), ("x", [0, 7]), ("y", [0, 7]), ("g", [0, 1])):
        model.variables.add(name=name, domain=domain)
    for terms, lag, guards in (([(0, 1), (1, -1)], 1, ()), ([(1, 1), (2, -1)], 2, [~3])):
        eq = model.constraints.add(enforcement_literal=guards).linear
        eq.vars.extend(i for i, _ in terms)
        eq.coeffs.extend(c for _, c in terms)
        eq.domain.extend([lag, (1 << 63) - 1])
    high, bounds, _, _, conditional = relative_bounds(model, 0)
    n = len(model.variables)
    assert high == 8 and -bounds[n + 1] == high - 1
    assert -conditional[~3][n + 2] == high - 3
    for m, x, y, g in product(range(4, 9), range(8), range(8), range(2)):
        if x + 1 > m or (not g and y + 2 > x):
            continue
        for i, v in enumerate((m, x, y, g)):
            shifted = v + high - m
            assert bounds[i] <= shifted <= -bounds[n + i]
            arm = conditional.get(3 if g else ~3, {})
            assert arm.get(i, bounds[i]) <= shifted <= -arm.get(n + i, bounds[n + i])


def test_integer_service_rows_follow_at_any_makespan():
    m, k, shifts, p3, d, v4, vlate = z3.Ints("m k shifts p3 d v4 vlate")
    solver = z3.Solver()
    solver.add(m >= 7, k >= 0, p3 <= 74, d <= 64, v4 <= 14, 8 * vlate <= d)
    solver.add(52655 + 8 * k <= p3 + 60 * (m - 6) + d)
    solver.add(6177 - shifts + k <= v4 + 6 * (m - 7) + vlate)
    solver.add(z3.Or(60 * m - 8 * k < 52877, 6 * m + shifts - k < 6197))
    assert solver.check() == z3.unsat


def test_scalar_transfer_preserves_original_rows_and_archived_witness(monkeypatch):
    import json

    root = Path(__file__).resolve().parents[1]
    for folder in ("packages/cpsat_lab", "docs/research/native-proof-strength"):
        monkeypatch.syspath_prepend(str(root / folder))
    from endpoint import read_model
    from scripts.research.cpsat_schedule_crossover import verify_assignment
    from transfer_service import build

    folder = root / "docs/research/cpsat-lab-three-round"
    raw = read_model(folder / "native-model.pb.gz")
    original = cp_model_pb2.CpModelProto.FromString(raw)
    strengthened, report = build(raw, budget=1, scalar_row=True)
    values = json.loads(read_model(folder / "native-54.solution.json.gz"))
    verify_assignment(strengthened, values)
    assert report["rows"]["scalar"]["head"]["width"] == 4
    assert strengthened.constraints[-1].name == "transfer_global_scalar_service"
    assert len(strengthened.constraints) == len(original.constraints) + 3
    del strengthened.constraints[len(original.constraints) :]
    assert strengthened == original


def test_translated_nonnegative_time_cannot_mask_negative_source_work(monkeypatch):
    root = Path(__file__).resolve().parents[1]
    for folder in ("packages/cpsat_lab", "docs/research/native-proof-strength"):
        monkeypatch.syspath_prepend(str(root / folder))
    from global_service import geometry
    from endpoint import read_model
    from joint_flow import hint_values
    from scripts.research.cpsat_schedule_crossover import verify_assignment

    folder = root / "docs/research/native-proof-strength"
    proto = cp_model_pb2.CpModelProto.FromString(read_model(folder / "native-control.pb.gz"))
    alu = next(r.cumulative for r in proto.constraints if r.name == "cumul_alu")
    makespan = proto.objective.vars[0]
    for t in range(-10, 0):
        var = len(proto.variables)
        proto.variables.add(name=f"prestart_{-t}", domain=[t, t])
        lag = proto.constraints.add().linear
        lag.vars.extend([var, makespan])
        lag.coeffs.extend([1, -1])
        lag.domain.extend([-12027, (1 << 63) - 1])
        for _ in range(12):
            index = len(proto.constraints)
            interval = proto.constraints.add().interval
            for expr, offset in ((interval.start, 0), (interval.end, 1)):
                expr.vars.append(var)
                expr.coeffs.append(1)
                expr.offset = offset
            interval.size.offset = 1
            alu.intervals.append(index)
            alu.demands.add(offset=1)
    verify_assignment(proto, hint_values(proto))
    with pytest.raises(ValueError, match="before tick zero"):
        geometry(proto.SerializeToString(deterministic=True))


def test_transferred_solution_keeps_original_coordinates_for_compiler_replay(monkeypatch, tmp_path):
    root = Path(__file__).resolve().parents[1]
    for folder in ("packages/cpsat_lab", "docs/research/native-proof-strength"):
        monkeypatch.syspath_prepend(str(root / folder))
    from endpoint import read_model
    from scripts.research.cpsat_schedule_crossover import verify_assignment
    from transfer_service import build, solve_for_replay

    raw = read_model(root / "docs/research/cpsat-lab-three-round/native-model.pb.gz")
    candidate, _ = build(raw, budget=1)
    directory = tmp_path / "replay"
    report = solve_for_replay(raw, candidate, directory, budget=1, backstop=60)
    assert report["status"] in ("FEASIBLE", "OPTIMAL")
    assert (directory / "model.pb").read_bytes() == raw
    assignment = (directory / "solution.json").read_bytes()
    assert report["assignment_sha256"] == sha256(assignment).hexdigest()
    verify_assignment(candidate, json.loads(assignment))


def test_replay_rejects_a_dangling_output_symlink(monkeypatch, tmp_path):
    root = Path(__file__).resolve().parents[1]
    monkeypatch.syspath_prepend(str(root / "docs/research/native-proof-strength"))
    from export_service_variant import replay

    outside = tmp_path / "outside"
    link = tmp_path / "compiled"
    link.symlink_to(outside)
    with pytest.raises(FileExistsError):
        replay(tmp_path, {})
    assert link.is_symlink()
    assert not outside.exists()
    assert set(tmp_path.iterdir()) == {link}


@pytest.mark.parametrize("failure", ["validation", "collision", None])
def test_replay_stages_outputs_and_refuses_replacement(monkeypatch, tmp_path, failure):
    root = Path(__file__).resolve().parents[1]
    monkeypatch.syspath_prepend(str(root / "docs/research/native-proof-strength"))
    import export_service_variant as driver

    link = tmp_path / "compiled"

    def write_staged(directory, staging, options):
        assert directory == tmp_path
        assert staging.stat().st_mode & 0o777 == 0o700
        (staging / "schedule.json").write_text("schedule")
        (staging / "schedule.error.json").write_text("native diagnostic")
        if failure == "validation":
            raise ValueError("invalid replay")
        (staging / "kernel.json").write_text("kernel")
        if failure == "collision":
            link.mkdir()
            (link / "kernel.json").write_text("competing kernel")

    monkeypatch.setattr(driver, "build_replay", write_staged)
    if failure == "validation":
        with pytest.raises(ValueError, match="invalid replay"):
            driver.replay(tmp_path, {})
        assert not list(tmp_path.iterdir())
    elif failure == "collision":
        with pytest.raises(FileExistsError):
            driver.replay(tmp_path, {})
        assert (link / "kernel.json").read_text() == "competing kernel"
        assert not (link / "schedule.json").exists()
        assert set(tmp_path.iterdir()) == {link}
    else:
        driver.replay(tmp_path, {})
        assert (link / "schedule.json").read_text() == "schedule"
        assert (link / "kernel.json").read_text() == "kernel"
        assert {path.name for path in link.iterdir()} == {"schedule.json", "kernel.json"}


@pytest.mark.parametrize("invalid", ["inf", "-inf", "nan", "0", "-1"])
def test_conditional_launch_rejects_budget_before_read_or_build(monkeypatch, capsys, invalid):
    root = Path(__file__).resolve().parents[1]
    for folder in ("packages/cpsat_lab", "docs/research/native-proof-strength"):
        monkeypatch.syspath_prepend(str(root / folder))
    import conditional_launch

    def unexpected(*args, **kwargs):
        pytest.fail("invalid budget reached input, model construction, or solver")

    raw = b"source"
    monkeypatch.setattr(conditional_launch, "SOURCE_SHA", sha256(raw).hexdigest())
    monkeypatch.setattr(conditional_launch, "read_model", unexpected)
    monkeypatch.setattr(conditional_launch, "build_global", unexpected)
    monkeypatch.setattr(conditional_launch.cp_model, "CpSolver", unexpected)
    with pytest.raises(SystemExit) as error:
        conditional_launch.main(["unused.pb", f"--budget={invalid}"])
    assert error.value.code == 2
    assert "finite and positive" in capsys.readouterr().err
    with pytest.raises(ValueError, match="finite and positive"):
        conditional_launch.experiment(raw, float(invalid))


def test_joint_launch_drain_rejects_coordinated_first_issue_receipt_mutation(monkeypatch):
    root = Path(__file__).resolve().parents[1]
    for folder in ("packages/cpsat_lab", "docs/research/native-proof-strength"):
        monkeypatch.syspath_prepend(str(root / folder))
    from joint_launch_drain import check_first_issue_model, digest

    # Simulate a receipt and regenerated model that agree on an altered row.
    model = cp_model_pb2.CpModelProto()
    model.variables.add(name="makespan", domain=[878, 12027])
    row = model.constraints.add(name="first_issue_service_1_0").linear
    row.vars.append(0)
    row.coeffs.append(3)
    row.domain.extend([818, (1 << 63) - 1])
    receipt = {"candidate_sha256": digest(model), "rows": [{"coeffs_and_rhs": [3, -2, 0, 2, 818]}]}
    assert digest(model) == receipt["candidate_sha256"]
    with pytest.raises(ValueError, match="first-issue candidate digest mismatch"):
        check_first_issue_model(model, receipt)
