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

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from generate_ssa_kernel import validate_kernel  # noqa: E402
from kernel_build_args import TRANSFORM_RULES, build_kernel_with_args  # noqa: E402
from verification.kernel_dataflow import check  # noqa: E402
from verification.ssa_equivalence import check_equivalence  # noqa: E402

RULE = "hash-tail-fold"
ROUNDS, BATCH = 4, 32
BASE = dict(rounds=ROUNDS, batch_size=BATCH, use_greedy=True, merge_hash_stages=True, index_form="mirrored",
            cached_select="bits", verbose=False)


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
        report = check({"instrs": instrs, "forest_height": 10, "batch_size": BATCH, "rounds": ROUNDS,
                        "values_only": True}, b)
        assert report.ok, report
        assert validate_kernel(instrs, 10, BATCH, ROUNDS, 123, values_only=True)
        assert check_equivalence(a, b, values_only=True, timeout_ms=5_000).ok


def test_full_output_has_no_site():
    # The final index needs the last branch bit, a second reader of the lazy word.
    with tempfile.TemporaryDirectory() as tmp:
        _, stats, _ = build(tmp, "full", values_only=False, transform=[RULE])
        assert dict(stats["transform_sites"])[RULE] == 0


# The reduced shapes where the fold removes the last latency level of the drain
# (docs/research/hash-tail-fold.md): the one-cycle gain is pinned so it cannot silently regress.
# Absolute cycles follow the greedy (measured 271 -> 270 and 416 -> 415 before a later main
# change moved 4 rounds to 269 -> 268); only the gain is pinned.
SHAPED = dict(batch_size=256, use_greedy=True, values_only=True, greedy_barriers="none",
              greedy_priority="wavefront", greedy_split_shift=True, pressure_inflation_threshold=0.95,
              merge_hash_stages=True, index_form="mirrored", cached_select="bits", greedy_justify=10,
              verbose=False)
GAIN = {4: 1, 6: 1}


def test_fold_gain_at_reduced_shapes_is_pinned():
    for rounds, gain in GAIN.items():
        with tempfile.TemporaryDirectory() as tmp:
            _, plain = build_kernel_with_args(output_json=os.path.join(tmp, "a.json"), rounds=rounds, **SHAPED)
            instrs, folded = build_kernel_with_args(output_json=os.path.join(tmp, "b.json"), rounds=rounds,
                                                    transform=[RULE], **SHAPED)
            assert dict(folded["transform_sites"])[RULE] == 32
            assert plain["cycles"] - folded["cycles"] == gain, (rounds, plain["cycles"], folded["cycles"])
            assert validate_kernel(instrs, 10, 256, rounds, 123, values_only=True)
