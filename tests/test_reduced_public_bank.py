import pytest

from scripts.research.reduced_public_bank import build, count_work
from solver.count_bounds.replay import simulate_samples


@pytest.mark.parametrize(("height", "batch"), [(6, 8), (7, 16)])
def test_reduced_routes_preserve_full_reference_frame(height, batch):
    scratch, _, scratch_cases = build(height, batch, banked=False)
    bank, _, bank_cases = build(height, batch, banked=True)
    assert scratch_cases == bank_cases == 512
    scratch_replay = simulate_samples(scratch, seeds=(123, 9241))
    bank_replay = simulate_samples(bank, seeds=(123, 9241))
    assert bank_replay["cycles"] > scratch_replay["cycles"]
    left, right = count_work(scratch), count_work(bank)
    groups = batch // 8
    assert {engine: right[engine] - left[engine] for engine in left} == {
        "alu": -16 * groups,
        "valu": 0,
        "load": groups,
        "store": 12 * groups,
        "flow": -groups,
    }
