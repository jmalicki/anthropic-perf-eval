"""Load-address branch parity is independently selectable in the finished SSA."""

import pytest

from kernel_build_args import emission_options
from test_transform_critical_path import build, program
from verification.ssa_equivalence import check_equivalence


RULE = "early-branch-bit"


def test_group_prefix_selects_exactly_the_intersection_with_eligible_sites():
    baseline, _ = build()
    _, full = build(transform=[RULE])
    eligible = {tuple(site) for site in full["early_branch_bit_sites"]}
    assert eligible
    assert len(eligible) == dict(full["transform_sites"])[RULE]

    prefix = [0, 0, 0, 1, 0, 0]
    rewritten, stats = build(transform=[RULE], early_branch_bit_groups=prefix)
    actual = {tuple(site) for site in stats["early_branch_bit_sites"]}
    assert actual == {(3, 0)}
    assert actual == {(r, g) for r, g in eligible if g < prefix[r]}
    assert dict(stats["transform_sites"])[RULE] == 1
    assert check_equivalence(baseline, rewritten, shape=(6, 16, 10), timeout_ms=5_000).ok


def test_zero_prefix_preserves_the_program():
    baseline, _ = build()
    unchanged, stats = build(transform=[RULE], early_branch_bit_groups=[0] * 6)
    assert stats["early_branch_bit_sites"] == []
    assert dict(stats["transform_sites"])[RULE] == 0
    assert program(baseline) == program(unchanged)


@pytest.mark.parametrize("prefix", [[0], [-1] * 6, [3] * 6])
def test_bad_prefix_is_rejected(prefix):
    with pytest.raises(ValueError, match="early_branch_bit_groups"):
        build(transform=[RULE], early_branch_bit_groups=prefix)


def test_plan_prefix_is_used_and_can_be_overridden():
    prefix = [0, 0, 0, 1, 0, 0]
    opts = {"rounds": 6, "batch_size": 16, "transform": [RULE],
            "emission_plan": {"access": ["bits"] + ["bits-flow"] * 3 + ["gather"] * 2,
                              "early_branch_bit_groups": prefix}}
    assert emission_options(opts.get)["early_branch_bit_groups"] == prefix
    assert emission_options(dict(opts, early_branch_bit_groups=[0] * 6).get)["early_branch_bit_groups"] == [0] * 6
