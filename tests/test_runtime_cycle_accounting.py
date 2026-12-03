import json
import os
from pathlib import Path

import pytest

import generate_ssa_kernel as accounting


def diamond():
    # input memory[0] chooses short or long arm. Every executed path halts.
    return [
        {"load": [["load", 1, 0]]},
        {"flow": [["cond_jump", 1, 5]]},
        {"alu": [["+", 2, 0, 0]]},
        {"alu": [["+", 2, 0, 0]]},
        {"flow": [["jump", 6]]},
        {"alu": [["+", 2, 0, 0]]},
        {"flow": [["halt"]]},
    ]


def test_diamond_uses_actual_control_flow_and_static_image_is_not_score():
    instrs = diamond()
    assert accounting.execute_program_sample(instrs, [1])[0] == 4
    assert accounting.execute_program_sample(instrs, [0])[0] == 6
    assert accounting.static_bundle_footprint(instrs) == (7, 0)
    record = accounting.cycle_counts(instrs, 7, pause_bundles=0, pause_ops=0)
    assert record["cycles"] is None and record["score_kind"] == "unmeasured"
    assert record["static_nonempty_bundles"] == 7
    with pytest.raises(accounting.CycleAccountingError, match="requires simulator"):
        accounting.simulator_cycles(instrs)
    accounting.check_executed_cycles(4, instrs)  # no false static comparison


def test_linear_mismatch_still_fails():
    instrs = [{"load": [["const", 1, 7]]}, {}, {"alu": [["+", 2, 1, 1]]}]
    assert accounting.cycle_counts(instrs, 3, pause_bundles=0, pause_ops=0)["cycles"] == 2
    with pytest.raises(accounting.CycleAccountingError, match="MISMATCH"):
        accounting.check_executed_cycles(3, instrs)


def test_nonlinear_scoring_requires_measured_observations(monkeypatch):
    calls = []

    def sample(instrs, *args, **kwargs):
        calls.append(True)
        return {
            "cycles": 6,
            "samples": [{"seed": 1, "cycles": 4}, {"seed": 2, "cycles": 6}],
            "score_kind": "sampled_max_not_proven_worst",
        }

    monkeypatch.setattr(accounting, "sampled_benchmark_cycles", sample)
    result = accounting.scored_cycle_counts(diamond(), {"cycles": 7, "pause_bundles": 0, "pause_ops": 0})
    assert calls and result["cycles"] == 6 and result["static_nonempty_bundles"] == 7
    assert result["score_kind"] == "sampled_max_not_proven_worst"


def test_step_limit_refuses_infinite_loop():
    with pytest.raises(accounting.CycleAccountingError, match="execution exceeded"):
        accounting.execute_program_sample([{"flow": [["jump", 0]]}], [], max_steps=5)


def test_saved_861_when_available():
    path = Path(
        os.environ.get(
            "PUBLIC_KERNEL_861", Path(__file__).resolve().parents[1] / "artifacts/public-kernels/861.kernel.json"
        )
    )
    if not path.exists():
        pytest.skip("public cache is not distributed")
    instrs = json.loads(path.read_text())["instrs"]
    result = accounting.scored_cycle_counts(instrs, {"cycles": len(instrs), "pause_bundles": 0, "pause_ops": 0})
    assert result["cycles"] == 861
    assert result["static_nonempty_bundles"] != 861
    assert result["score_kind"] == "sampled_max_not_proven_worst"


def test_two_layout_replay_reports_frozen_sampled_max_for_different_paths(monkeypatch):
    import random
    import problem
    from problem import Input, Tree

    # The local optimized reference has a special rounds=0 finalization.
    monkeypatch.setattr(problem, "reference_kernel2", lambda mem: iter([mem]))
    from solver.count_bounds.replay import ReplayFailure, simulate_samples

    parities = {}
    for seed in range(30):
        random.seed(seed)
        forest = Tree.generate(1)
        parity = Input.generate(forest, 16, 0).values[0] & 1
        parities.setdefault(parity, seed)
        if len(parities) == 2:
            break
    assert len(parities) == 2
    instrs = [
        {"load": [["const", 1, 6], ["const", 4, 1]]},
        {"load": [["load", 2, 1]]},
        {"load": [["load", 3, 2]]},
        {"alu": [["&", 5, 3, 4]]},
        {"flow": [["cond_jump", 5, 8]]},
        {"alu": [["+", 7, 0, 0]]},
        {"alu": [["+", 7, 0, 0]]},
        {"flow": [["jump", 9]]},
        {"alu": [["+", 7, 0, 0]]},
        {"flow": [["halt"]]},
    ]
    kernel = {"instrs": instrs, "forest_height": 1, "batch_size": 16, "rounds": 0, "values_only": True}
    seeds = tuple(parities.values())
    result = simulate_samples(kernel, seeds=seeds)
    frozen = [s["cycles"] for s in result["samples"] if s["layout"].endswith("frozen_problem")]
    assert len(set(frozen)) == 2 and result["cycles"] == max(frozen)
    assert result["score_kind"] == "sampled_frozen_max_not_proven_worst"
    assert simulate_samples({**kernel, "n_nodes": 3}, seeds=seeds) == result
    with pytest.raises(ReplayFailure, match="kernel n_nodes=2 conflicts with benchmark header n_nodes=3"):
        simulate_samples({**kernel, "n_nodes": 2}, seeds=seeds)


def test_straight_line_lifter_refuses_branch_image():
    from scripts.kernel_lift import simulator_cycles

    with pytest.raises(ValueError, match="execution-path graph"):
        simulator_cycles(diamond())


def test_saved_kernel_records_only_nonstandard_node_counts(tmp_path):
    path = tmp_path / "kernel.json"
    accounting.save_kernel_to_json([], path, 1, 16, 2, 123, n_nodes=3)
    standard = json.loads(path.read_text())
    assert "n_nodes" not in standard
    accounting.save_kernel_to_json([], path, 1, 16, 2, 123, n_nodes=2)
    assert json.loads(path.read_text()) == {**standard, "n_nodes": 2}
