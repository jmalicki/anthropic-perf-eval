"""Guards around the Z3 proofs of emission rewrites (verification/rewrites.py): they are not vacuous,
their constants match emission, and their timeout precedence.

The proofs themselves run in the proofs step (`./scripts/test.sh proofs`, verification/verify.py),
which checks every REWRITE_CHECKS row against EXPECT_SAT and fails on a mismatch, an unknown or an
error; this file does not run them a second time.
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

pytest.importorskip("z3")

from verification import rewrites  # noqa: E402


def test_rewrite_timeout_precedence(monkeypatch):
    from verification import verify

    budgets = []

    class Solver:
        def __init__(self, ctx):
            pass

        def set(self, key, value):
            assert key == "timeout"
            budgets.append(value)

        def add(self, *_):
            pass

        def check(self):
            return "unknown"

    monkeypatch.setattr(rewrites, "Solver", Solver)
    monkeypatch.setattr(verify.z3, "set_param", lambda *_: None)

    monkeypatch.delenv("REWRITE_PROOF_TIMEOUT_MS", raising=False)
    assert rewrites.check_hash_fma_fusion()[1] == "unknown"
    assert budgets[-1] == 60_000

    monkeypatch.setenv("REWRITE_PROOF_TIMEOUT_MS", "12")
    selected = ["R1-hash-fma-fusion"]
    assert verify.run_verification(theorems=selected, verbose=False) == 1
    assert budgets[-1] == 12
    assert verify.run_verification(theorems=selected, timeout_ms=23, verbose=False) == 1
    assert budgets[-1] == 23
    assert rewrites.check_hash_fma_fusion()[1] == "unknown"
    assert budgets[-1] == 12


def test_fma_multipliers_match_emission():
    """scheduler_rs fuses stages 0, 2, 4 with these multipliers (context_ssa.rs hash_fma_mult)."""
    assert [rewrites.fma_multiplier(i) for i in range(6)] == [4097, None, 33, None, 9, None]


def test_merged_stage_constants_match_emission():
    """scheduler_rs merges stages 2+3 with these constants (config.rs merged_hash_stage_constants)."""
    assert [rewrites.merged_stage_constants(i) for i in range(6)] == [
        None,
        None,
        (33, 0xE9F8CC1D, 16896, 0xACCF6200),
        None,
        None,
        None,
    ]


def test_stage_merge_proof_rejects_a_wrong_constant(monkeypatch):
    """Off-by-one in any of the four merged constants must make the proof fail."""
    real = rewrites.merged_stage_constants
    for k in range(4):
        monkeypatch.setattr(
            rewrites,
            "merged_stage_constants",
            lambda first, k=k: tuple(v + (i == k) for i, v in enumerate(real(first))),
        )
        _, result, _, _ = rewrites.check_hash_stage_merge()
        assert result == "sat", f"constant {k}"


def test_fusion_proof_rejects_a_wrong_multiplier(monkeypatch):
    """The proof must fail if the multiplier is off by one, i.e. it really constrains the constants."""
    real = rewrites.fma_multiplier
    monkeypatch.setattr(rewrites, "fma_multiplier", lambda stage: None if real(stage) is None else real(stage) + 1)
    _, result, _, _ = rewrites.check_hash_fma_fusion()
    assert result == "sat"


def test_stage5_proof_rejects_a_wrong_constant(monkeypatch):
    monkeypatch.setattr(rewrites, "STAGE5_XOR_CONST", rewrites.STAGE5_XOR_CONST ^ 4)
    _, result, _, _ = rewrites.check_stage5_xor_deferral()
    assert result == "sat"


def test_level_last_index_matches_emission():
    """scheduler_rs uses the same per-level constants (config.rs level_last_index)."""
    assert [rewrites.level_last_index(d) for d in range(6)] == [0, 2, 6, 14, 30, 62]


def test_mirrored_step_proof_rejects_a_wrong_constant(monkeypatch):
    """With an even deferred constant the parity is not inverted and the mirrored update is wrong."""
    monkeypatch.setattr(rewrites, "STAGE5_XOR_CONST", rewrites.STAGE5_XOR_CONST ^ 1)
    _, result, _, _ = rewrites.check_mirrored_index_step()
    assert result == "sat"


def test_select_table_is_indexed_by_bits_oldest_lowest():
    """Depth 2: bits (b0, b1) address position n = 2*b0 + b1 from the right, i.e. tree[6 - n]."""
    import z3

    table = rewrites.select_table({k: rewrites._const(k) for k in range(3, 7)}, 2)
    c = rewrites.STAGE5_XOR_CONST
    # table index m = b0 + 2*b1  ->  n = 2*b0 + b1  ->  tree index 6 - n
    assert [z3.simplify(e).as_long() ^ c for e in table] == [6, 4, 5, 3]


def test_mobius_coefficients_of_a_concrete_table():
    """U = [u0, u1, u2, u3] -> [u0, u1-u0, u2-u0, u3-u2-u1+u0]; evaluation returns the entry."""
    coeff = rewrites.mobius_coefficients([5, 7, 11, 20])
    assert coeff == [5, 2, 6, 7]
    for m, want in enumerate([5, 7, 11, 20]):
        assert rewrites.mobius_eval(coeff, [m & 1, m >> 1]) == want


def test_select_proof_rejects_a_table_without_the_deferred_constant(monkeypatch):
    """R13 must notice a table that is not XORed with the stage-5 constant."""
    real = rewrites.select_table
    monkeypatch.setattr(
        rewrites,
        "select_table",
        lambda nodes, depth: [e ^ rewrites._const(rewrites.STAGE5_XOR_CONST) for e in real(nodes, depth)],
    )
    _, result, _, _ = rewrites.check_select_by_path_bits()
    assert result == "sat"
