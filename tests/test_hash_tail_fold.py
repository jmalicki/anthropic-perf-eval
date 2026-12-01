"""Rule `hash-tail-fold` (R28, scheduler_rs/src/kernel_builder/transform/critical_path.rs):
`(e ^ u) ^ C5 -> (e ^ C5) ^ u` where the lazy word `e ^ u` has no other live reader. With the
values-only contract that is the final restore of every group. The kernel is proved against
its SSA program, validated, and its SSA program is proved equivalent to the unfolded one.
docs/research/hash-tail-fold.md.
"""

import json
import os
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from generate_ssa_kernel import scored_cycle_counts, validate_kernel  # noqa: E402
from kernel_build_args import TRANSFORM_RULES, build_kernel_with_args  # noqa: E402
from verification.kernel_dataflow import check  # noqa: E402
from verification.ssa_equivalence import check_equivalence  # noqa: E402

RULE = "hash-tail-fold"
ROUNDS, BATCH = 4, 32
BASE = dict(
    rounds=ROUNDS,
    batch_size=BATCH,
    use_greedy=True,
    merge_hash_stages=True,
    index_form="mirrored",
    cached_select="bits",
    verbose=False,
)


def build(tmp, name, **extra):
    path = os.path.join(tmp, f"{name}.json")
    instrs, stats = build_kernel_with_args(output_json=path, **BASE, **extra)
    return instrs, stats, path


def test_rule_is_listed():
    assert RULE in TRANSFORM_RULES


def test_values_only_folds_every_final_restore_and_keeps_the_program():
    with tempfile.TemporaryDirectory() as tmp:
        _, _, plain = build(tmp, "plain", values_only=True)
        instrs, stats, folded = build(tmp, "folded", values_only=True, transform=[RULE])
        assert dict(stats["transform_sites"])[RULE] == BATCH // 8
        with open(plain) as f:
            a = json.load(f)
        with open(folded) as f:
            b = json.load(f)
        assert len(a["ssa_ops"]) == len(b["ssa_ops"]), "same op count"
        report = check(
            {"instrs": instrs, "forest_height": 10, "batch_size": BATCH, "rounds": ROUNDS, "values_only": True}, b
        )
        assert report.ok, report
        assert validate_kernel(instrs, 10, BATCH, ROUNDS, 123, values_only=True)
        assert check_equivalence(a, b, values_only=True, timeout_ms=5_000).ok


def test_full_output_has_no_site():
    # The final index needs the last branch bit, a second reader of the lazy word.
    with tempfile.TemporaryDirectory() as tmp:
        _, stats, _ = build(tmp, "full", values_only=False, transform=[RULE])
        assert dict(stats["transform_sites"])[RULE] == 0


# Regression pin, not a claim of gain: one greedy build per arm at one setting, which is
# within the greedy's +-1 noise (the gain claim belongs to a neighbourhood comparison,
# scripts/research/transform_axis.py). Both builds are validated. Both are pinned, as
# simulator cycles (`scored_cycle_counts`, what the generator prints as "Cycles"): that is the
# schedule plus the 2 pause bundles, so 271 / 270 here are 269 / 268 scheduled bundles
# (`stats["cycles"]`). An unexplained move of either number should fail here.
SHAPED = dict(
    batch_size=256,
    use_greedy=True,
    values_only=True,
    greedy_barriers="none",
    greedy_priority="wavefront",
    greedy_split_shift=True,
    pressure_inflation_threshold=0.95,
    merge_hash_stages=True,
    index_form="mirrored",
    cached_select="bits",
    greedy_justify=10,
    verbose=False,
)
PINNED = {4: (271, 270), 6: (416, 415)}


@pytest.mark.ci_only  # four batch-256 shaped-greedy builds: CI's ci-only step, not the shallow tier
def test_fold_builds_at_reduced_shapes_are_pinned():
    for rounds, expected in PINNED.items():
        got = []
        for transform in ([], [RULE]):
            with tempfile.TemporaryDirectory() as tmp:
                instrs, stats = build_kernel_with_args(
                    output_json=os.path.join(tmp, "s.json"), rounds=rounds, transform=transform, **SHAPED
                )
            if transform:
                assert dict(stats["transform_sites"])[RULE] == 32
            assert validate_kernel(instrs, 10, 256, rounds, 123, values_only=True)
            got.append(scored_cycle_counts(instrs, stats, rounds=rounds, values_only=True)["cycles"])
        assert tuple(got) == expected, (rounds, got)
