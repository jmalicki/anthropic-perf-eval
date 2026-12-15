"""Z3 proofs of the algebraic rewrites the kernel emission and the dataflow checker rely on.

Every check encodes a *violation* of the identity over 32-bit bit-vectors (the machine
reduces every result modulo 2**32), so UNSAT means the identity holds for all inputs.
Checks named ``*-needs-*`` are the opposite: they drop a precondition and expect SAT, to
record that the precondition is necessary.

Constants come from ``problem.HASH_STAGES``, so the proofs track the real kernel.

Run:
    uv run --extra verify python -m verification.verify -t R1-hash-fma-fusion
    uv run --extra verify python -m verification.rewrites
"""

from __future__ import annotations

import os
import sys
from contextlib import contextmanager
from contextvars import ContextVar

from z3 import And, Array, BitVec, BitVecSort, BitVecVal, BoolSort, BoolVal, Function, If, Implies, Int, K, LShR, Not, Or, Select, Solver, Store, ULE, ULT, URem

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from problem import HASH_STAGES  # noqa: E402

from verification.fixtures import DEFAULT_TIMEOUT_MS  # noqa: E402

WIDTH = 32
# The constant XORed in by the last hash stage; emission defers it into the next round.
STAGE5_XOR_CONST = HASH_STAGES[5][1]


def _bv(name: str):
    return BitVec(name, WIDTH)


def _const(value: int):
    return BitVecVal(value, WIDTH)


def _stats(solver) -> dict:
    try:
        s = solver.statistics()
        return {str(k): s.get_key_value(k) for k in s.keys()}
    except Exception:
        return {}


# Per-query Z3 budget: a query that runs out returns "unknown", which every caller reports as a
# failure (the proofs need "unsat", the negatives "sat"), instead of hanging the test suite.
_proof_timeout_override: ContextVar[int | None] = ContextVar("rewrite_proof_timeout", default=None)


@contextmanager
def rewrite_proof_timeout(timeout_ms: int | None):
    """Use the verification runner's explicit timeout for queries in this scope."""
    token = _proof_timeout_override.set(timeout_ms)
    try:
        yield
    finally:
        _proof_timeout_override.reset(token)


def _solver(ctx=None) -> Solver:
    """A Z3 solver with the runner, environment or default rewrite proof timeout."""
    timeout_ms = _proof_timeout_override.get()
    if timeout_ms is None:
        timeout_ms = int(os.environ.get("REWRITE_PROOF_TIMEOUT_MS", str(DEFAULT_TIMEOUT_MS)))
    solver = Solver(ctx=ctx)
    solver.set("timeout", timeout_ms)
    return solver


def _refute(name: str, *violations, ctx=None) -> tuple[str, str, float, dict]:
    """Check that none of `violations` is satisfiable. Returns the first non-UNSAT result."""
    stats: dict = {}
    for violation in violations:
        solver = _solver(ctx)
        solver.add(violation)
        result = str(solver.check())
        stats = _stats(solver)
        if result != "unsat":
            return (name, result, 0.0, stats)
    return (name, "unsat", 0.0, stats)


def _reference_stage(a, stage: int):
    """One stage of problem.myhash on a bit-vector."""
    op1, val1, op2, op3, val3 = HASH_STAGES[stage]
    left = a + _const(val1) if op1 == "+" else a ^ _const(val1)
    right = a << val3 if op3 == "<<" else LShR(a, val3)
    return left + right if op2 == "+" else left ^ right


# =============================================================================
# Hash
# =============================================================================


def fma_multiplier(stage: int) -> int | None:
    """Multiplier m such that stage(a) = a * m + c, or None if the stage does not fuse."""
    op1, _, op2, op3, shift = HASH_STAGES[stage]
    if (op1, op2, op3) == ("+", "+", "<<"):
        return 1 + (1 << shift)
    return None


def check_hash_fma_fusion(ctx=None) -> tuple[str, str, float, dict]:
    """R1: stages of the form (a + c) + (a << k) equal multiply_add(a, 1 + 2^k, c).

    Emission uses one multiply_add for stages 0, 2 and 4 instead of three vector ops.
    """
    a = _bv("a")
    violations = []
    for stage in range(len(HASH_STAGES)):
        mult = fma_multiplier(stage)
        if mult is not None:
            fused = a * _const(mult) + _const(HASH_STAGES[stage][1])
            violations.append(fused != _reference_stage(a, stage))
    assert len(violations) == 3, "expected stages 0, 2, 4 to fuse"
    return _refute("R1-hash-fma-fusion", *violations, ctx=ctx)


def merged_stage_constants(first: int) -> tuple[int, int, int, int] | None:
    """Constants (m1, c1, m2, c2) with stage[first+1](stage[first](a)) = (a*m1 + c1) ^ (a*m2 + c2).

    Applies when stage `first` fuses to a*m + c (see fma_multiplier) and the next stage has
    the form (x + d) ^ (x << k): then m1 = m, c1 = c + d, m2 = m << k, c2 = c << k, all
    modulo 2^32. Returns None for any other pair of stages. Emission uses the pair (2, 3)
    under --merge-hash-stages (config.rs merged_hash_stage_constants).
    """
    if first + 1 >= len(HASH_STAGES):
        return None
    mult = fma_multiplier(first)
    op1, d, op2, op3, k = HASH_STAGES[first + 1]
    if mult is None or (op1, op2, op3) != ("+", "^", "<<"):
        return None
    c = HASH_STAGES[first][1]
    mask = (1 << WIDTH) - 1
    return (mult, (c + d) & mask, (mult << k) & mask, (c << k) & mask)


def check_hash_stage_merge(ctx=None) -> tuple[str, str, float, dict]:
    """R8: stages 2 and 3 together equal (a*33 + C2+C3) ^ (a*16896 + (C2 << 9)).

    Three ops (two multiply_adds and an XOR) instead of four (multiply_add, add, shift,
    XOR). Stage 3 is (x + C3) ^ (x << 9) with x = 33a + C2; the left shift distributes over
    the multiply_add modulo 2^32, so x << 9 = a*(33 << 9) + (C2 << 9).

    Proved operand by operand: asked as one query over the whole expression, Z3 needs 25 to
    90 s on a loaded machine (more than `verification.verify`'s 60 s timeout), while the four
    obligations below take milliseconds. Together they give the identity by substitution:

        stage3(stage2(a)) = (x + C3) ^ (x << 9)                      [stage 3, x = stage2(a)]
                          = ((a*m + C2) + C3) ^ ((a*m + C2) << 9)    [stage 2 is a*m + C2, R1]
                          = (a*m1 + c1) ^ (a*m2 + c2)                [left and right operands]
    """
    a, x = _bv("a"), _bv("x")
    consts = merged_stage_constants(2)
    assert consts is not None, "expected stages 2 and 3 to merge"
    m1, c1, m2, c2 = consts
    mult, c = fma_multiplier(2), HASH_STAGES[2][1]
    op1, d, op2, op3, k = HASH_STAGES[3]
    assert (op1, op2, op3) == ("+", "^", "<<"), "stage 3 must be (x + d) ^ (x << k)"
    stage2 = a * _const(mult) + _const(c)
    # Same theorem as the single query stage3(stage2(a)) == merged, split for speed. Sound:
    # the four obligations below together imply it by substitution (the chain in the
    # docstring), so proving them proves the original equality; nothing is weakened.
    return _refute(
        "R8-hash-stage-merge",
        # Stage 3 has the form (x + d) ^ (x << k) for every x.
        _reference_stage(x, 3) != (x + _const(d)) ^ (x << k),
        # Stage 2 is the multiply_add a*m + c (as in R1).
        _reference_stage(a, 2) != stage2,
        # The two operands of the XOR.
        stage2 + _const(d) != a * _const(m1) + _const(c1),
        (stage2 << k) != a * _const(m2) + _const(c2),
        ctx=ctx,
    )


def check_hash_stage_merge_general(ctx=None) -> tuple[str, str, float, dict]:
    """R8-general: for all a, m, c, d and every shift 0 <= k < 32,
    x = a*m + c gives (x + d) ^ (x << k) = (a*m + (c+d)) ^ (a*(m << k) + (c << k)) mod 2^32.

    The identity the `hash-merge` rewrite rule (scheduler_rs transform/hash_merge.rs) applies
    to any site it matches, whatever its constants; R8-hash-stage-merge is its instance for
    hash stages 2 and 3. One obligation per k (the rule rejects k outside 0..32).
    """
    a, m, c, d = _bv("a"), _bv("m"), _bv("c"), _bv("d")
    x = a * m + c
    violations = []
    for k in range(WIDTH):
        kk = _const(k)
        violations.append(((x + d) ^ (x << kk)) != ((a * m + (c + d)) ^ (a * (m << kk) + (c << kk))))
    return _refute("R8-hash-stage-merge-general", *violations, ctx=ctx)


def check_hash_stage_merge_needs_left_shift(ctx=None) -> tuple[str, str, float, dict]:
    """R8-needs-left-shift: the same merge is wrong when the second stage shifts right (SAT).

    A right shift does not distribute over a*m + c modulo 2^32, which is why stages 0+1 and
    4+5 (both followed by a right-shift stage) are not merged.
    """
    a = _bv("a")
    m, c = _const(fma_multiplier(0)), _const(HASH_STAGES[0][1])
    k = HASH_STAGES[1][4]
    merged = (a * m + c + _const(HASH_STAGES[1][1])) ^ (a * LShR(m, k) + LShR(c, k))
    reference = (a * m + c + _const(HASH_STAGES[1][1])) ^ LShR(a * m + c, k)
    solver = _solver(ctx)
    solver.add(merged != reference)
    return ("R8-hash-stage-merge-needs-left-shift", str(solver.check()), 0.0, _stats(solver))


def check_stage5_xor_deferral(ctx=None) -> tuple[str, str, float, dict]:
    """R2: the stage-5 constant can be left out and folded into the next round's node XOR.

    The kernel keeps values in "optimised form" v' = v ^ C. Stage 5 becomes a ^ (a >> 16)
    (two ops, not three), tree values are pre-XORed with C, and C is applied once at the
    end. Three obligations: the stage itself, the next round's XOR, and the entry/exit
    conversions.
    """
    a, node, v = _bv("a"), _bv("node"), _bv("v")
    c = _const(STAGE5_XOR_CONST)
    kernel_stage5 = a ^ LShR(a, HASH_STAGES[5][4])
    return _refute(
        "R2-stage5-xor-deferral",
        # Optimised-form output differs from the reference output by exactly C.
        kernel_stage5 ^ c != _reference_stage(a, 5),
        # Next round: v' ^ (node ^ C) is the true v ^ node.
        (v ^ c) ^ (node ^ c) != v ^ node,
        # Exit: one final XOR with C restores the true value.
        (v ^ c) ^ c != v,
        ctx=ctx,
    )


def check_branch_offset_on_optimised_value(ctx=None) -> tuple[str, str, float, dict]:
    """R3: idx*2 + (2 - (v' & 1)) is the reference update when v' = v ^ C and C is odd.

    The reference takes child 1 when the hashed value is even and child 2 when odd. The
    kernel tests the optimised-form value, whose parity is flipped because C is odd, and
    compensates by subtracting the bit from 2.
    """
    v, idx = _bv("v"), _bv("idx")
    v_opt = v ^ _const(STAGE5_XOR_CONST)
    kernel = idx * _const(2) + (_const(2) - (v_opt & _const(1)))
    reference = _const(2) * idx + If(URem(v, _const(2)) == _const(0), _const(1), _const(2))
    return _refute("R3-branch-offset", kernel != reference, ctx=ctx)


def check_branch_offset_needs_odd_constant(ctx=None) -> tuple[str, str, float, dict]:
    """R3-needs-odd: with an even deferred constant the same code picks the wrong child (SAT)."""
    v, idx, c = _bv("v"), _bv("idx"), _bv("c")
    kernel = idx * _const(2) + (_const(2) - ((v ^ c) & _const(1)))
    reference = _const(2) * idx + If(URem(v, _const(2)) == _const(0), _const(1), _const(2))
    solver = _solver(ctx)
    solver.add(c & _const(1) == _const(0), kernel != reference)
    return ("R3-branch-offset-needs-odd-constant", str(solver.check()), 0.0, _stats(solver))


def check_early_branch_bit(ctx=None) -> tuple[str, str, float, dict]:
    """R19: the adjusted stage-4 multiply-add supplies the actual lazy hash bit."""
    y = _bv("stage4_input")
    m = 1 + (1 << HASH_STAGES[4][4])
    c = HASH_STAGES[4][1]
    k = HASH_STAGES[5][4]
    stage4 = _const(m) * y + _const(c)
    lazy_bit = (stage4 ^ LShR(stage4, k)) & _const(1)
    early = _const(m + (1 << k)) * y + _const(c + (1 << k))
    return _refute("R19-early-branch-bit", (LShR(early, k) & _const(1)) != lazy_bit, ctx=ctx)


def check_early_branch_bit_needs_polarity(ctx=None) -> tuple[str, str, float, dict]:
    """R19 negative guard: the unadjusted constant emits the opposite bit."""
    y = _bv("stage4_input")
    m = 1 + (1 << HASH_STAGES[4][4])
    c = HASH_STAGES[4][1]
    k = HASH_STAGES[5][4]
    stage4 = _const(m) * y + _const(c)
    lazy_bit = (stage4 ^ LShR(stage4, k)) & _const(1)
    early = _const(m + (1 << k)) * y + _const(c)
    solver = _solver(ctx)
    solver.add((LShR(early, k) & _const(1)) != lazy_bit)
    return ("R19-early-branch-bit-needs-polarity", str(solver.check()), 0.0, _stats(solver))


def check_hash_tail_fold(ctx=None) -> tuple[str, str, float, dict]:
    """R28: (e ^ (e >> 16)) ^ C5 = (e ^ C5) ^ (e >> 16) for every 32-bit e, with C5 the
    deferred stage-5 constant: the true hash word from the lazy tail. The restore then waits
    for the shift only, not for the lazy XOR (one level less, same op count). Valid only where
    the lazy word has no other reader (the transform's sole-reader guard), else the lazy word
    is still needed and the fold costs an op."""
    e = _bv("e")
    k = _const(STAGE5_XOR_CONST)
    u = LShR(e, HASH_STAGES[5][4])
    return _refute(
        "R28-hash-tail-fold",
        (e ^ u) ^ k != (e ^ k) ^ u,
        # The folded word is the reference stage 5 of e (the true hash, R2).
        (e ^ k) ^ u != _reference_stage(e, 5),
        ctx=ctx,
    )


def check_hash_tail_fold_general(ctx=None) -> tuple[str, str, float, dict]:
    """R28-general: (e ^ u) ^ k = (e ^ k) ^ u for every 32-bit e, u and k, in either operand
    order of both XORs. The transform rule `hash-tail-fold`
    (scheduler_rs/src/kernel_builder/transform/critical_path.rs) matches any broadcast
    constant as k and any u computed from e."""
    e, u, k = _bv("e"), _bv("u"), _bv("k")
    return _refute(
        "R28-hash-tail-fold-general",
        (e ^ u) ^ k != (e ^ k) ^ u,
        k ^ (e ^ u) != (e ^ k) ^ u,
        (u ^ e) ^ k != u ^ (e ^ k),
        k ^ (u ^ e) != u ^ (e ^ k),
        ctx=ctx,
    )


# =============================================================================
# Select
# =============================================================================


def check_fma_select(ctx=None) -> tuple[str, str, float, dict]:
    """R4: cond * (t - f) + f equals select(cond, t, f) when cond is 0 or 1.

    This is the SelectChoice FMA lowering, and the normalisation the dataflow checker
    applies (verification/kernel_dataflow.py, Terms.fma).
    """
    cond, t, f = _bv("cond"), _bv("t"), _bv("f")
    fma = cond * (t - f) + f
    select = If(cond != _const(0), t, f)
    return _refute("R4-fma-select", And(Or(cond == _const(0), cond == _const(1)), fma != select), ctx=ctx)


def check_fma_select_needs_boolean(ctx=None) -> tuple[str, str, float, dict]:
    """R4-needs-boolean: for a condition outside {0, 1} the lowering is wrong (SAT)."""
    cond, t, f = _bv("cond"), _bv("t"), _bv("f")
    solver = _solver(ctx)
    solver.add(cond * (t - f) + f != If(cond != _const(0), t, f))
    return ("R4-fma-select-needs-boolean", str(solver.check()), 0.0, _stats(solver))


def check_delta_roundtrip(ctx=None) -> tuple[str, str, float, dict]:
    """R5: (x - y) + y = x and (x + y) - y = x modulo 2^32.

    Emission precomputes select deltas as t - f and rebuilds t as f + delta; the dataflow
    checker treats both spellings as one term (Terms.binop).
    """
    x, y = _bv("x"), _bv("y")
    return _refute("R5-delta-roundtrip", (x - y) + y != x, (x + y) - y != x, ctx=ctx)


def check_comparison_is_boolean(ctx=None) -> tuple[str, str, float, dict]:
    """R6: the forms the checker accepts as 0/1 conditions really are 0 or 1.

    Mirrors Terms.is_bool: a comparison result, a value ANDed with 1, and a select between
    two 0/1 values.
    """
    x, y, c = _bv("x"), _bv("y"), _bv("c")
    eq = If(x == y, _const(1), _const(0))
    bit = x & _const(1)
    sel = If(c != _const(0), eq, bit)

    def not_bool(e):
        return And(e != _const(0), e != _const(1))

    return _refute("R6-boolean-forms", not_bool(eq), not_bool(bit), not_bool(sel), ctx=ctx)


# =============================================================================
# Index range (bounds-check elimination and the wrap round)
# =============================================================================


def check_index_range_by_depth(ctx=None) -> tuple[str, str, float, dict]:
    """R7: at tree depth d the index lies in [2^d - 1, 2^(d+1) - 2], so it never needs a
    bounds check before the last level and always wraps after it.

    Induction over depth with p = 2^d as an unbounded integer: if idx is in [p - 1, 2p - 2]
    then both children 2*idx + 1 and 2*idx + 2 are in [2p - 1, 4p - 2], which is the range
    for depth d + 1. A complete tree of height h has 2^(h+1) - 1 nodes, so the range for
    depth h + 1 starts exactly at n_nodes: every index wraps to 0 there and none earlier.
    """
    p, idx, child, n_nodes = Int("p"), Int("idx"), Int("child"), Int("n_nodes")
    in_range = And(p >= 1, idx >= p - 1, idx <= 2 * p - 2)
    is_child = Or(child == 2 * idx + 1, child == 2 * idx + 2)
    return _refute(
        "R7-index-range-by-depth",
        # Base: depth 0 (p = 1) is exactly index 0.
        And(p == 1, idx >= p - 1, idx <= 2 * p - 2, idx != 0),
        # Step: children land in the next depth's range.
        And(in_range, is_child, Not(And(child >= 2 * p - 1, child <= 4 * p - 2))),
        # Below the last level (2p - 1 <= n_nodes means depth d exists): no index is out of bounds.
        And(in_range, 2 * p - 1 <= n_nodes, idx >= n_nodes),
        # Leaving the last level (n_nodes = 2p - 1): every child is out of bounds, so wraps.
        And(in_range, n_nodes == 2 * p - 1, is_child, child < n_nodes),
        ctx=ctx,
    )


# =============================================================================
# Mirrored index (--index-form mirrored)
# =============================================================================
#
# The kernel may track n = L_d - idx instead of idx, where L_d = 2^(d+1) - 2 is the last
# index of tree level d: n is the node's position in its level counted from the right.


def level_last_index(depth: int) -> int:
    """L_d = 2^(d+1) - 2, the largest index at tree depth d (config.rs level_last_index)."""
    return (1 << (depth + 1)) - 2


def _reference_next_index(idx, v):
    """The reference update before the wrap: child 1 when the hashed value is even, else 2."""
    return _const(2) * idx + If(URem(v, _const(2)) == _const(0), _const(1), _const(2))


def check_mirrored_index_step(ctx=None) -> tuple[str, str, float, dict]:
    """R9: with n = L - idx, the reference update becomes n' = 2n + (v' & 1), L' = 2L + 2.

    v' = v ^ C is the optimised-form value and C is odd, so v' & 1 is 1 exactly when the
    reference takes child 1. Mirroring the index absorbs that inversion: two ops (AND,
    multiply_add) instead of three (AND, SUB, multiply_add; R3). Holds for every L, so in
    particular for L_d = 2^(d+1) - 2, whose successor 2 L_d + 2 is L_(d+1). At depth 0
    (n = 0) the update is the bit itself, so that round needs no multiply_add.
    """
    v, idx, level = _bv("v"), _bv("idx"), _bv("L")
    bit = (v ^ _const(STAGE5_XOR_CONST)) & _const(1)
    n = level - idx
    return _refute(
        "R9-mirrored-index-step",
        (_const(2) * level + _const(2)) - _reference_next_index(idx, v) != _const(2) * n + bit,
        # Depth 0: idx = 0 and L = 0, so n = 0 and the next n is the bit.
        (_const(2) - _reference_next_index(_const(0), v)) != bit,
        ctx=ctx,
    )


def check_mirrored_index_step_needs_odd_constant(ctx=None) -> tuple[str, str, float, dict]:
    """R9-needs-odd: with an even deferred constant the mirrored update is wrong (SAT)."""
    v, idx, level, c = _bv("v"), _bv("idx"), _bv("L"), _bv("c")
    bit = (v ^ c) & _const(1)
    solver = _solver(ctx)
    solver.add(
        c & _const(1) == _const(0),
        (_const(2) * level + _const(2)) - _reference_next_index(idx, v) != _const(2) * (level - idx) + bit,
    )
    return ("R9-mirrored-index-step-needs-odd-constant", str(solver.check()), 0.0, _stats(solver))


def check_mirrored_index_uses(ctx=None) -> tuple[str, str, float, dict]:
    """R10: every use of idx can be written with n = L - idx at the same op count.

    Gather address: forest_p + idx = (forest_p + L) - n, one SUB against a per-level constant.
    Cached-level compare: idx == k iff n == L - k. Position from the left end of the level:
    idx - c = c - n when L = 2c (c = 2^d - 1, the first index of the level). Final index
    store: idx = L - n.
    """
    idx, level, p, k, c = _bv("idx"), _bv("L"), _bv("p"), _bv("k"), _bv("c")
    n = level - idx
    return _refute(
        "R10-mirrored-index-uses",
        (p + level) - n != p + idx,
        (idx == k) != (n == level - k),
        And(level == _const(2) * c, idx - c != c - n),
        level - n != idx,
        ctx=ctx,
    )


def check_mirrored_index_range(ctx=None) -> tuple[str, str, float, dict]:
    """R11: at depth d, n lies in [0, 2^d - 1] and L_d - n is the index range of R7.

    Induction with p = 2^d as an unbounded integer and L = 2p - 2. So n is 0 at depth 0
    (and again after the wrap), 0 or 1 at depth 1, and the level constants never overflow.
    """
    p, n, bit, level = Int("p"), Int("n"), Int("bit"), Int("L")
    in_range = And(p >= 1, n >= 0, n <= p - 1, level == 2 * p - 2)
    return _refute(
        "R11-mirrored-index-range",
        # Base: depth 0 (p = 1) is n = 0, idx = L - n = 0.
        And(p == 1, n >= 0, n <= p - 1, level == 2 * p - 2, Or(n != 0, level - n != 0)),
        # Step: 2n + bit stays in the next level's range.
        And(in_range, Or(bit == 0, bit == 1), Not(And(2 * n + bit >= 0, 2 * n + bit <= 2 * p - 1))),
        # The level constant follows L' = 2L + 2.
        And(in_range, 2 * level + 2 != 2 * (2 * p) - 2),
        # idx = L - n covers exactly [p - 1, 2p - 2], the range R7 proves for depth d.
        And(in_range, Not(And(level - n >= p - 1, level - n <= 2 * p - 2))),
        ctx=ctx,
    )


# =============================================================================
# Index work with a known result (--prune-dead-index)
# =============================================================================


def check_index_update_from_root(ctx=None) -> tuple[str, str, float, dict]:
    """R12: from idx = 0 the zero-based update idx*2 + (2 - (v' & 1)) is 2 - (v' & 1).

    At depth 0 every index is 0 (R7: before the first round by assumption, and again after
    the wrap), so the multiply_add of the update has a known first operand and the offset
    is the new index. The result is the reference child (R3 with idx = 0).
    """
    v = _bv("v")
    offset = _const(2) - ((v ^ _const(STAGE5_XOR_CONST)) & _const(1))
    return _refute(
        "R12-index-update-from-root",
        _const(0) * _const(2) + offset != offset,
        offset != _reference_next_index(_const(0), v),
        ctx=ctx,
    )


def check_cse_identical_broadcast(ctx=None) -> tuple[str, str, float, dict]:
    """CSE-identical-broadcast: two vbroadcasts of one scalar hold the same 8 lanes.

    The justification of the prune-index rule's `shared-constant` sites (rule 5): a later
    `vbroadcast(s)` is replaced by an earlier one of the same scalar `s`. Plain common
    subexpression elimination of a pure op; R12 says nothing about it. Lane-wise model: lane i
    of vbroadcast(s) is s.
    """
    s = _bv("s")
    first = [s for _ in range(8)]
    second = [s for _ in range(8)]
    return _refute("CSE-identical-broadcast", Or(*[a != b for a, b in zip(first, second, strict=True)]), ctx=ctx)


def check_fma_zero_factor(ctx=None) -> tuple[str, str, float, dict]:
    """R12-fma-zero-factor: multiply_add(0, m, c) = multiply_add(m, 0, c) = c for all m, c.

    The identity the `prune-index` rewrite rule (scheduler_rs transform/prune_index.rs)
    applies to any multiply_add with a factor it shows to be 0; R12-index-update-from-root is
    its instance on the zero-based index update.
    """
    m, c = _bv("m"), _bv("c")
    return _refute(
        "R12-fma-zero-factor",
        _const(0) * m + c != c,
        m * _const(0) + c != c,
        ctx=ctx,
    )


def check_index_update_from_root_needs_zero(ctx=None) -> tuple[str, str, float, dict]:
    """R12-needs-zero: for a nonzero index the offset alone is not the new index (SAT)."""
    v, idx = _bv("v"), _bv("idx")
    offset = _const(2) - ((v ^ _const(STAGE5_XOR_CONST)) & _const(1))
    solver = _solver(ctx)
    solver.add(idx != _const(0), idx * _const(2) + offset != offset)
    return ("R12-index-update-from-root-needs-zero", str(solver.check()), 0.0, _stats(solver))


# =============================================================================
# Cached-level selection from the branch bits (--cached-select bits|bits-flow|mobius)
# =============================================================================
#
# Mirrors ssa_emit.rs emit_cached_select_init / emit_cached_level_select / emit_select_bits.

MAX_CACHED_DEPTH = 4  # config.rs MAX_TREE_REDUCE_DEPTH


def _bit_vars(depth: int):
    """Branch bits b_0 .. b_(d-1), oldest first, and the constraint that each is 0 or 1."""
    bits = [_bv(f"b{i}") for i in range(depth)]
    return bits, And(*[Or(b == _const(0), b == _const(1)) for b in bits])


def _position(bits):
    """n after the rounds that produced `bits`: n' = 2n + bit from n = 0 (R9)."""
    n = _const(0)
    for bit in bits:
        n = _const(2) * n + bit
    return n


def _reference_node(nodes, depth: int, n):
    """tree[idx] ^ C for idx = L_d - n, as a chain of compares on the reference index."""
    idx = _const(level_last_index(depth)) - n
    first = (1 << depth) - 1
    out = nodes[first]
    for k in range(first + 1, 2 * first + 1):
        out = If(idx == _const(k), nodes[k], out)
    return out ^ _const(STAGE5_XOR_CONST)


def select_table(nodes, depth: int):
    """U[m] = tree[L_d - reverse_d(m)] ^ C: the node table indexed by the bits, oldest lowest."""
    table = []
    for m in range(1 << depth):
        n = 0
        for i in range(depth):
            n = (n << 1) | ((m >> i) & 1)
        table.append(nodes[level_last_index(depth) - n] ^ _const(STAGE5_XOR_CONST))
    return table


def select_tree(table, bits):
    """The select tree: bits[0] selects within leaf pairs, bits[-1] at the root."""
    cur = list(table)
    for bit in bits:
        cur = [If(bit != _const(0), cur[2 * k + 1], cur[2 * k]) for k in range(len(cur) // 2)]
    return cur[0]


def mobius_coefficients(table):
    """a[m] = sum over subsets s of m of (-1)^(|m|-|s|) U[s] (in-place subset transform)."""
    coeff = list(table)
    depth = len(coeff).bit_length() - 1
    for bit in range(depth):
        for m in range(len(coeff)):
            if m & (1 << bit):
                coeff[m] = coeff[m] - coeff[m ^ (1 << bit)]
    return coeff


def mobius_eval(coeff, bits):
    """2^d - 1 multiply_adds: fold the coefficients pairwise, one bit per level."""
    cur = list(coeff)
    for bit in bits:
        cur = [bit * cur[2 * k + 1] + cur[2 * k] for k in range(len(cur) // 2)]
    return cur[0]


def _nodes(depth: int):
    first = (1 << depth) - 1
    return {k: _bv(f"tree{k}") for k in range(first, 2 * first + 1)}


def check_select_by_path_bits(ctx=None) -> tuple[str, str, float, dict]:
    """R13: the select tree over the pre-XORed node table, driven by the branch bits oldest
    first, yields tree[idx] ^ C for the reference index idx = L_d - n (depths 1 to 4).

    n is built from the bits by the mirrored update (R9), so this ties the selection to the
    reference index in either index form. Depth 0 is the root for every lane (R7). Each
    two-way select is a SelectChoice (vselect, or multiply_add by R4).
    """
    violations = []
    for depth in range(1, MAX_CACHED_DEPTH + 1):
        bits, boolean = _bit_vars(depth)
        nodes = _nodes(depth)
        selected = select_tree(select_table(nodes, depth), bits)
        violations.append(And(boolean, selected != _reference_node(nodes, depth, _position(bits))))
    return _refute("R13-select-by-path-bits", *violations, ctx=ctx)


def check_select_by_path_bits_needs_bit_order(ctx=None) -> tuple[str, str, float, dict]:
    """R13-needs-bit-order: feeding the bits newest first into the same table is wrong (SAT)."""
    depth = 2
    bits, boolean = _bit_vars(depth)
    nodes = _nodes(depth)
    selected = select_tree(select_table(nodes, depth), list(reversed(bits)))
    solver = _solver(ctx)
    solver.add(boolean, selected != _reference_node(nodes, depth, _position(bits)))
    return ("R13-select-by-path-bits-needs-bit-order", str(solver.check()), 0.0, _stats(solver))


def check_mobius_select(ctx=None) -> tuple[str, str, float, dict]:
    """R14: 2^d - 1 multiply_adds over the Mobius coefficients equal the table entry the
    bits address, for every 0/1 assignment of the bits (depths 1 to 4).

    The bits are enumerated (that they are 0 or 1 is the precondition), which leaves an
    identity that is linear in the table entries; together with R13 the result is
    tree[idx] ^ C.
    """
    violations = []
    for depth in range(1, MAX_CACHED_DEPTH + 1):
        table = [_bv(f"u{m}") for m in range(1 << depth)]
        coeff = mobius_coefficients(table)
        for m in range(1 << depth):
            bits = [_const((m >> i) & 1) for i in range(depth)]
            violations.append(mobius_eval(coeff, bits) != table[m])
            violations.append(mobius_eval(coeff, bits) != select_tree(table, bits))
    return _refute("R14-mobius-select", *violations, ctx=ctx)


def check_mobius_select_needs_boolean(ctx=None) -> tuple[str, str, float, dict]:
    """R14-needs-boolean: for a bit outside {0, 1} the multiply_add form is not the select (SAT)."""
    bit = _bv("b0")
    table = [_bv("u0"), _bv("u1")]
    solver = _solver(ctx)
    solver.add(mobius_eval(mobius_coefficients(table), [bit]) != select_tree(table, [bit]))
    return ("R14-mobius-select-needs-boolean", str(solver.check()), 0.0, _stats(solver))


def _top_index_predicate(word):
    return If(ULT(_const(1), word), _const(1), _const(0))


def extract_bits(n, count: int, *, compare_top: bool):
    """The older bits extracted by masking, shifting, and comparing the top fragment."""
    bits = [None] * count
    cur = n
    for k in range(count - 1, 0, -1):
        bits[k] = cur & _const(1)
        cur = _top_index_predicate(cur) if k == 1 and compare_top else LShR(cur, 1)
    bits[0] = cur
    return bits


def check_bits_from_index(ctx=None) -> tuple[str, str, float, dict]:
    """R15: the older branch bits can be read back from the index (1 to 3 bits).

    With n = b_0 .. b_(k-1) in binary (the mirrored index after k rounds, R9), AND/shift
    extraction returns exactly those bits. A zero-based index is mirrored first (R10).
    The comparison replacing the last shift also preserves the original nonzero test
    for unrestricted words.
    """
    word = _bv("top_index_fragment")
    shifted = LShR(word, 1)
    violations = [_top_index_predicate(word) != If(shifted != 0, _const(1), _const(0))]
    for count in range(1, MAX_CACHED_DEPTH):
        bits, boolean = _bit_vars(count)
        n = _position(bits)
        idx = _const(level_last_index(count)) - n
        for compare_top in (False, True):
            extracted = extract_bits(n, count, compare_top=compare_top)
            violations.append(And(boolean, Or(*[e != b for e, b in zip(extracted, bits, strict=True)])))
            from_zero_based = extract_bits(_const(level_last_index(count)) - idx, count, compare_top=compare_top)
            violations.append(And(boolean, Or(*[e != b for e, b in zip(from_zero_based, bits, strict=True)])))
    return _refute("R15-bits-from-index", *violations, ctx=ctx)


def check_bits_from_index_needs_range(ctx=None) -> tuple[str, str, float, dict]:
    """R15-needs-range: for n >= 2^k the unmasked top "bit" is not 0 or 1 (SAT)."""
    n = _bv("n")
    top = LShR(n, 1)
    solver = _solver(ctx)
    solver.add(And(top != _const(0), top != _const(1)))
    return ("R15-bits-from-index-needs-range", str(solver.check()), 0.0, _stats(solver))


def check_bit_path_steps(ctx=None) -> tuple[str, str, float, dict]:
    """R15-bit-path-steps: the induction steps of the select-bits-path rule's bit-path forms.

    The rule (scheduler_rs transform/select_bits.rs) gives values two forms over earlier
    branch bits b_j = x_j & 1: Pos(b_0..b_(k-1)) = sum b_j 2^(k-1-j) (k <= 31) and
    Zero(L) = L_k - Pos(L) with L_k = 2^(k+1) - 2. Each step it takes is an identity on
    32-bit words, for every n, x and every L_k (symbolic, so the steps hold at every depth):

    * multiply_add(n, 2, b) and multiply_add(2, n, b) are 2n + b (Pos extends by b);
    * (2n + b) & 1 = b and, for n < 2^31, (2n + b) >> 1 = n (AND reads the newest bit, SHR
      drops it);
    * Pos stays below 2^31: n < 2^k and k <= 30 give 2n + b < 2^(k+1);
    * L - (L - n) = n (Sub(L_k, Zero) is Pos), and 2 - b is L_1 - Pos([b]) (the offset);
    * 2 (L - n) + (2 - b) = (2L + 2) - (2n + b), and L_(k+1) = 2 L_k + 2 (Zero extends by b).
    """
    n, x, big_l = _bv("n"), _bv("x"), _bv("L")
    b = x & _const(1)
    two, one = _const(2), _const(1)
    violations = [
        n * two + b != two * n + b,
        (n * two + b) & one != b,
        big_l - (big_l - n) != n,
        (big_l - n) * two + (two - b) != (big_l * two + two) - (n * two + b),
    ]
    # The bound per path length (unsigned compares).
    for k in range(0, 31):
        violations.append(And(ULT(n, _const(1 << k)), Not(ULT(n * two + b, _const(1 << (k + 1))))))
    # L_(k+1) = 2 L_k + 2 for the level constants the rule uses (`select_bits::level_last`).
    for k in range(0, 31):
        violations.append(_const((1 << (k + 2)) - 2) != _const(2 * ((1 << (k + 1)) - 2) + 2))
    # The SHR step under the bound, unsigned.
    violations.append(And(ULT(n, _const(1 << 31)), LShR(n * two + b, one) != n))
    return _refute("R15-bit-path-steps", *violations, ctx=ctx)


def check_mirror_uses_general(ctx=None) -> tuple[str, str, float, dict]:
    """R10-mirror-uses-general: every use the mirror-index rule rewrites, for any constants.

    The rule (scheduler_rs transform/mirror_index.rs) knows idx = L - n for every index value
    (the bit-path forms, R15-bit-path-steps) and rewrites each use to read n. For all 32-bit
    L, n, s, c:

    * gather address: s + (L - n) = (s + L) - n (either operand order);
    * compare: (L - n == c) iff (n == L - c), and so the 0/1 results are equal;
    * level position: (L - n) - c = (L - c) - n;
    * mirror: L - (L - n) = n;
    * index step: 2 (L - n) + (2 - b) = (2L + 2) - (2n + b) (the zero-based step is the
      mirrored step 2n + b under L -> 2L + 2).

    R10-mirrored-index-uses is the instance at the emitter's constants; this is the general
    form the rule relies on, since it reads the constants from the program.
    """
    big_l, n, s, c, x = _bv("L"), _bv("n"), _bv("s"), _bv("c"), _bv("x")
    b = x & _const(1)
    eq = lambda p, q: If(p == q, _const(1), _const(0))  # noqa: E731
    return _refute(
        "R10-mirror-uses-general",
        s + (big_l - n) != (s + big_l) - n,
        (big_l - n) + s != (s + big_l) - n,
        eq(big_l - n, c) != eq(n, big_l - c),
        eq(c, big_l - n) != eq(big_l - c, n),
        (big_l - n) - c != (big_l - c) - n,
        big_l - (big_l - n) != n,
        (big_l - n) * _const(2) + (_const(2) - b) != (big_l * _const(2) + _const(2)) - (n * _const(2) + b),
        ctx=ctx,
    )


def check_bit_path_steps_needs_boolean(ctx=None) -> tuple[str, str, float, dict]:
    """R15-bit-path-steps-needs-boolean: with an addend that is not 0/1, AND no longer reads it (SAT)."""
    n, b = _bv("n"), _bv("b")
    solver = _solver(ctx)
    solver.add(b != _const(0), b != _const(1), (n * _const(2) + b) & _const(1) != b)
    return ("R15-bit-path-steps-needs-boolean", str(solver.check()), 0.0, _stats(solver))


def check_gather_xor_reassociation(ctx=None) -> tuple[str, str, float, dict]:
    """R16: val ^ (node ^ K) = (val ^ K) ^ node for every 32-bit val, node and the deferred
    stage-5 constant K: the constant can go into the value (ready before the gather returns)
    instead of the loaded node, so one XOR follows the load. Same op count."""
    val, node = _bv("val"), _bv("node")
    k = _const(STAGE5_XOR_CONST)
    return _refute("R16-gather-xor-reassociation", val ^ (node ^ k) != (val ^ k) ^ node, ctx=ctx)


def check_gather_xor_reassociation_general(ctx=None) -> tuple[str, str, float, dict]:
    """R16-general: val ^ (node ^ k) = (val ^ k) ^ node for every 32-bit val, node and k, in
    either operand order of both XORs. The transform rule `reassociate-gather-xor`
    (scheduler_rs/src/kernel_builder/transform/critical_path.rs) matches any vector as k."""
    val, node, k = _bv("val"), _bv("node"), _bv("k")
    return _refute(
        "R16-gather-xor-reassociation-general",
        val ^ (node ^ k) != (val ^ k) ^ node,
        val ^ (k ^ node) != (val ^ k) ^ node,
        (node ^ k) ^ val != node ^ (val ^ k),
        (k ^ node) ^ val != node ^ (val ^ k),
        ctx=ctx,
    )


def check_index_early_terms(ctx=None) -> tuple[str, str, float, dict]:
    """R17: a consumer V - n' of the mirrored update n' = 2n + bit equals
    multiply_add(n, -2, V) - bit (mod 2^32), whose multiply_add needs only n: the final index
    store (V = L) and a gather address (V = forest_p + L) keep one op after the newest bit."""
    v, n, bit = _bv("V"), _bv("n"), _bv("bit")
    minus2 = _const(0xFFFFFFFE)
    return _refute("R17-index-early-terms", v - (_const(2) * n + bit) != (n * minus2 + v) - bit, ctx=ctx)


def check_index_early_terms_needs_wrap(ctx=None) -> tuple[str, str, float, dict]:
    """R17-needs-wrap: with -2 replaced by 2 the early form is wrong (SAT): the constant is
    the two's complement of 2, not 2."""
    v, n, bit = _bv("V"), _bv("n"), _bv("bit")
    solver = _solver(ctx)
    solver.add(v - (_const(2) * n + bit) != (n * _const(2) + v) - bit)
    return ("R17-index-early-terms-needs-wrap", str(solver.check()), 0.0, _stats(solver))


def check_select_xor_pushdown(ctx=None) -> tuple[str, str, float, dict]:
    """R18: val ^ select(c, hi, lo) = select(c, val ^ hi, val ^ lo) for every condition, so
    the round XOR can run on both select operands in parallel with the branch bit."""
    val, hi, lo, c = _bv("val"), _bv("hi"), _bv("lo"), _bv("c")
    cond = c != _const(0)
    return _refute("R18-select-xor-pushdown", val ^ If(cond, hi, lo) != If(cond, val ^ hi, val ^ lo), ctx=ctx)


def check_signed_branch_offset(ctx=None) -> tuple[str, str, float, dict]:
    """R31: the lazy hash word OR 0xFFFFFFFE is the signed offset -(1 + true bit).

    The public 864/861 form the R4 address multiplier this way: with h the true hash and the
    deferred constant C5 odd, (h ^ C5) | ~1 is -1 when the true bit is 0 and -2 when it is 1.
    One OR, the same cost as the AND that forms the lazy bit.
    """
    h = _bv("h")
    lazy = h ^ _const(STAGE5_XOR_CONST)
    offset = lazy | _const(0xFFFFFFFE)
    return _refute("R31-signed-branch-offset", offset != -(_const(1) + (h & _const(1))), ctx=ctx)


def check_signed_branch_offset_needs_odd_constant(ctx=None) -> tuple[str, str, float, dict]:
    """R31-needs-odd: with an even deferred constant the offset has the wrong polarity (SAT)."""
    h, c = _bv("h"), _bv("c")
    solver = _solver(ctx)
    solver.add(c & _const(1) == _const(0), ((h ^ c) | _const(0xFFFFFFFE)) != -(_const(1) + (h & _const(1))))
    return ("R31-signed-branch-offset-needs-odd-constant", str(solver.check()), 0.0, _stats(solver))


def _r29_pre(s0, s1):
    """R29's stride conditions."""
    two = _const(2)
    return And(s0 != _const(0), s1 != _const(0), s0 != s1, s0 != two * s1, s1 != two * s0,
               two * (s0 - s1) != _const(0))


def _r33_pre(s0, s1, w):
    """R33's precondition: 1 <= w <= 2^16 and each of the six start differences is >= w in
    absolute value (signed 32-bit)."""
    two = _const(2)
    diffs = [s0, s1, s1 - s0, two * s1 - s0, s1 - two * s0, two * (s1 - s0)]
    return And(ULT(_const(0), w), ULT(w, _const((1 << 16) + 1)), *[Not(_within(d, w)) for d in diffs])


def check_bilinear_two_bit_step_precondition_satisfiable(ctx=None) -> tuple[str, str, float, dict]:
    """R29-precondition-satisfiable: s0 = 1, s1 = 3 meets R29's conditions (SAT: not vacuous)."""
    solver = _solver(ctx)
    solver.add(_r29_pre(_const(1), _const(3)))
    return ("R29-precondition-satisfiable", str(solver.check()), 0.0, _stats(solver))


def check_bilinear_record_non_overlap_precondition_satisfiable(ctx=None) -> tuple[str, str, float, dict]:
    """R33-precondition-satisfiable: w = 64, s0 = 64, s1 = 192 meets R33's precondition (SAT)."""
    solver = _solver(ctx)
    solver.add(_r33_pre(_const(64), _const(192), _const(64)))
    return ("R33-precondition-satisfiable", str(solver.check()), 0.0, _stats(solver))


def check_bilinear_two_bit_step(ctx=None) -> tuple[str, str, float, dict]:
    """R29: p + select(b, s1, s0) * -(1 + t) reaches four distinct addresses for b, t in {0, 1}.

    The one-FMA d3->d5 step of the public 864: the record for (b, t) must sit at
    p - s_b * (1 + t). The four addresses are pairwise distinct for every p if
    s0 != 0, s1 != 0, s0 != s1, s0 != 2*s1, s1 != 2*s0 and 2*(s0 - s1) != 0 (mod 2^32); this
    check refutes a collision under those conditions (sufficiency only). That the table places
    each record there is a layout obligation of the emitter, not part of this identity.
    R29-precondition-satisfiable shows the conditions are not vacuous.
    """
    p, s0, s1 = _bv("p"), _bv("s0"), _bv("s1")

    def addr(b, t):
        return p + (s1 if b else s0) * -(_const(1) + _const(t))

    points = [addr(b, t) for b in (0, 1) for t in (0, 1)]
    pre = _r29_pre(s0, s1)
    collision = Or(*[points[i] == points[j] for i in range(4) for j in range(i + 1, 4)])
    return _refute("R29-bilinear-two-bit-step", And(pre, collision), ctx=ctx)


def _within(d, w):
    """d, read as a signed 32-bit difference, lies in (-w, w): ULT(d + (w - 1), 2w - 1)."""
    return ULT(d + (w - _const(1)), _const(2) * w - _const(1))


def check_bilinear_record_non_overlap(ctx=None) -> tuple[str, str, float, dict]:
    """R33: the four w-word records at p - s_b * (1 + t) do not overlap.

    Precondition (one parent): each of the six start differences s0, s1, s1 - s0, 2*s1 - s0,
    s1 - 2*s0 and 2*(s1 - s0) is at least w in absolute value (signed 32-bit), 1 <= w <= 2^16.
    Conclusion: for any p, no record start lies within another record. Non-overlap across
    different parents p depends on the table's parent spacing and is not claimed here
    (see R34 in #259 for the emitted tables).

    Near-tautological: every pairwise start difference is +- one of the six listed. Its value is
    checking that list is complete (no pair is missed) and the signed-window encoding.
    R33-precondition-satisfiable shows the precondition is not vacuous.
    """
    p, s0, s1, w = _bv("p"), _bv("s0"), _bv("s1"), _bv("w")

    def start(b, t):
        return p + (s1 if b else s0) * -(_const(1) + _const(t))

    starts = [start(b, t) for b in (0, 1) for t in (0, 1)]
    pre = _r33_pre(s0, s1, w)
    overlap = Or(*[_within(starts[i] - starts[j], w) for i in range(4) for j in range(4) if i != j])
    return _refute("R33-bilinear-record-non-overlap", And(pre, overlap), ctx=ctx)


def check_bilinear_record_non_overlap_needs_spacing(ctx=None) -> tuple[str, str, float, dict]:
    """R33-needs-spacing: 4-word records with s0 = -4, s1 = -6 overlap (SAT)."""
    p = _bv("p")
    w, s0, s1 = _const(4), _const(-4 & 0xFFFFFFFF), _const(-6 & 0xFFFFFFFF)
    starts = [p + s * -(_const(1) + _const(t)) for s in (s0, s1) for t in (0, 1)]
    solver = _solver(ctx)
    solver.add(Or(*[_within(starts[i] - starts[j], w) for i in range(4) for j in range(4) if i != j]))
    return ("R33-bilinear-record-non-overlap-needs-spacing", str(solver.check()), 0.0, _stats(solver))


def check_bilinear_two_bit_step_needs_distinct_strides(ctx=None) -> tuple[str, str, float, dict]:
    """R29-needs-distinct: with s1 = 2*s0 two records collide (SAT)."""
    p, s0 = _bv("p"), _bv("s0")
    s1 = _const(2) * s0
    solver = _solver(ctx)
    solver.add(s0 != _const(0), p - s0 * _const(2) == p - s1 * _const(1))
    return ("R29-bilinear-two-bit-step-needs-distinct-strides", str(solver.check()), 0.0, _stats(solver))


# =============================================================================
# Candidate rewrites of docs/TRANSFORM_RULE_CATALOGUE.md ("Candidates found while reading")
# =============================================================================
#
# Counted in real programs by scripts/cse_candidates.py, which matches exactly the forms
# proved here. R19 and R20 are unused numbers; these take the next ones after R25.

VLEN = 8

# Opcodes whose operands scripts/cse_candidates.py compares as a set.
_COMMUTATIVE_OPS = {
    "+": lambda a, b: a + b,
    "*": lambda a, b: a * b,
    "^": lambda a, b: a ^ b,
    "&": lambda a, b: a & b,
    "|": lambda a, b: a | b,
    "==": lambda a, b: If(a == b, _const(1), _const(0)),
}


def check_cse_pure_op(ctx=None) -> tuple[str, str, float, dict]:
    """R26: a later pure op with the same opcode and the same operand values can be replaced
    by the earlier one (common subexpression elimination).

    Three obligations, the ones the value numbering in scripts/cse_candidates.py uses:

    1. Lane-wise, a vector op on equal operand vectors gives equal result vectors. The op is
       modelled as an uninterpreted function per lane, so this holds for every opcode of the
       vector ALU (the machine applies the scalar op to each lane and reads no other state).
    2. For + * ^ & | == the operands may be swapped.
    3. The two instances the catalogue names: the per-group true value `base + delta` of a
       Standard select (the same two setup vectors in every group), and the mirrored gather
       base `broadcast(forest_p + L_d)` of a level visited twice.
    """
    word = BitVecSort(WIDTH)
    op = Function("op", word, word, word)
    a = [_bv(f"a{i}") for i in range(VLEN)]
    b = [_bv(f"b{i}") for i in range(VLEN)]
    a2 = [_bv(f"a2_{i}") for i in range(VLEN)]
    b2 = [_bv(f"b2_{i}") for i in range(VLEN)]
    same_operands = And(*[x == y for x, y in zip(a + b, a2 + b2, strict=True)])
    lanes_differ = Or(*[op(a[i], b[i]) != op(a2[i], b2[i]) for i in range(VLEN)])

    x, y = _bv("x"), _bv("y")
    swapped = [f(x, y) != f(y, x) for f in _COMMUTATIVE_OPS.values()]

    base, delta = _bv("base"), _bv("delta")
    forest_p, level_last = _bv("forest_p"), _bv("level_last")
    group_g = [base + delta for _ in range(VLEN)]  # lane i of V+(B(base), B(delta)) in group g
    group_h = [delta + base for _ in range(VLEN)]  # the same op in group h, operands in any order
    visit_1 = [forest_p + level_last for _ in range(VLEN)]  # lane i of B(forest_p + L_d), first visit
    visit_2 = [level_last + forest_p for _ in range(VLEN)]  # second visit of the level
    instances = Or(
        *[p != q for p, q in zip(group_g, group_h, strict=True)],
        *[p != q for p, q in zip(visit_1, visit_2, strict=True)],
    )
    return _refute("R26-cse-pure-op", And(same_operands, lanes_differ), *swapped, instances, ctx=ctx)


def check_header_read(ctx=None) -> tuple[str, str, float, dict]:
    """R30 (transform header-read): lane k of `vload` through the zero register is the word a
    scalar `load` of the constant header address k reads, for k = 0..7, with no store in
    between (one memory version); and `p + 0 = p` mod 2^32 (zero-offset address).

    This is close to a tautology (mem[0 + k] = mem[k]): it records the arithmetic only. The
    real preconditions are discharged elsewhere, not here:
    * the zero word holds 0 when the vload issues: the allocator reserves scratch word 0
      (address assignment starts at 1 and keeps `zero_vreg` live over the whole program),
      and the vload's only address operand is `zero_vreg`;
    * no store reaches words 0..7 before the vload: `header_read.rs` only takes header loads
      that precede the first memory write in program order, and the vload carries the
      header MemLocation so memory edges order it against later stores;
    * all 8 words are in bounds on both layouts and fields 4, 5, 6 agree: memory images of
      problem.py (8-word header) and the frozen 7-word header;
    * end to end, per build: `verification.kernel_dataflow` proves the lowered kernel equal
      to its SSA program on both layouts, and `verification.ssa_equivalence` (2 and 4 rounds)
      the transformed program equal to the untransformed one."""
    word = BitVecSort(WIDTH)
    mem = Array("mem", word, word)
    zero = BitVecVal(0, WIDTH)  # scratch[zero_vreg] while the zero word is reserved
    lanes_differ = Or(*[Select(mem, zero + k) != Select(mem, BitVecVal(k, WIDTH)) for k in range(VLEN)])
    p = _bv("p")
    return _refute("R30-header-read", lanes_differ, p + zero != p, ctx=ctx)


def check_pointer_increment(ctx=None) -> tuple[str, str, float, dict]:
    """R35 (transform pointer-increments): (B + (K - p)) + p = B + K mod 2^32."""
    b, k, p = _bv("b"), _bv("k"), _bv("p")
    return _refute("R35-pointer-increment", (b + (k - p)) + p != b + k, ctx=ctx)


def check_header_read_needs_zero_word(ctx=None) -> tuple[str, str, float, dict]:
    """R30-needs-zero-word: if scratch word 0 no longer holds 0 when the vload issues, its lanes
    are other words (SAT). Trivially satisfiable; it documents the dependence on the zero-word
    reservation (see R30), which the allocator, not this check, guarantees."""
    word = BitVecSort(WIDTH)
    mem = Array("mem", word, word)
    z = _bv("z")
    solver = _solver(ctx)
    solver.add(Select(mem, z + 6) != Select(mem, BitVecVal(6, WIDTH)))
    return ("R30-header-read-needs-zero-word", str(solver.check()), 0.0, _stats(solver))


def check_cse_pure_op_needs_commutative(ctx=None) -> tuple[str, str, float, dict]:
    """R26-needs-commutative: with the operands swapped a subtraction is another value (SAT),
    so only the opcodes of obligation 2 are compared as a set."""
    x, y = _bv("x"), _bv("y")
    solver = _solver(ctx)
    solver.add(x - y != y - x)
    return ("R26-cse-pure-op-needs-commutative", str(solver.check()), 0.0, _stats(solver))


def check_xor_pair_cancel(ctx=None) -> tuple[str, str, float, dict]:
    """R27: `(x ^ k) ^ (y ^ k) = x ^ y`, and through a broadcast of a scalar XOR,
    `(x ^ B(c)) ^ B(t ^ c) = x ^ B(t)`.

    Round 0 is depth 0 for every lane. The value enters in the deferred form `v ^ C` (R2)
    and the node is the root pre-XORed with the same constant, as a vector `B(tc0) ^ B(C)`
    (Standard) or as the broadcast of the scalar `tc0 ^ C` (bit-driven encodings). Either way
    the round-0 node XOR equals `v ^ B(tc0)`, the reference's `val ^ tree[0]`, so the entry
    XOR is not needed. Lane-wise model: lane i of vbroadcast(s) is s.
    """
    x, y, k = _bv("x"), _bv("y"), _bv("k")
    v = [_bv(f"v{i}") for i in range(VLEN)]
    t, c = _bv("t"), _bv("c")
    entry = [v[i] ^ c for i in range(VLEN)]  # v ^ B(c)
    root_vector = [t ^ c for _ in range(VLEN)]  # B(t) ^ B(c), lane-wise
    root_scalar = [(t ^ c) for _ in range(VLEN)]  # B(t ^ c)
    want = [v[i] ^ t for i in range(VLEN)]  # v ^ B(t)
    return _refute(
        "R27-xor-pair-cancel",
        (x ^ k) ^ (y ^ k) != x ^ y,
        Or(*[entry[i] ^ root_vector[i] != want[i] for i in range(VLEN)]),
        Or(*[entry[i] ^ root_scalar[i] != want[i] for i in range(VLEN)]),
        # The concrete constant: the reference's round-0 hash input is val ^ tree[0].
        (x ^ _const(STAGE5_XOR_CONST)) ^ (t ^ _const(STAGE5_XOR_CONST)) != x ^ t,
        ctx=ctx,
    )


def check_xor_pair_cancel_needs_same_constant(ctx=None) -> tuple[str, str, float, dict]:
    """R27-needs-same-constant: with two different constants the pair does not cancel (SAT).
    The rewrite applies only where both sides carry the same value, which is why the site
    search compares value numbers."""
    x, y, k1, k2 = _bv("x"), _bv("y"), _bv("k1"), _bv("k2")
    solver = _solver(ctx)
    solver.add(k1 != k2, (x ^ k1) ^ (y ^ k2) != x ^ y)
    return ("R27-xor-pair-cancel-needs-same-constant", str(solver.check()), 0.0, _stats(solver))


# =============================================================================
# Normal forms used by the SSA equivalence checker (verification/ssa_equivalence.py)
# =============================================================================
#
# The checker builds terms in normal form: sums of constant multiples (linear forms), XOR
# sets, equality as a difference compared with zero, and selects. Each rule below is one of
# the rewrites its constructors apply; constructors cite these ids.


def check_linear_normal_form(ctx=None) -> tuple[str, str, float, dict]:
    """R21: +, -, multiplication by a constant and shifts left by a constant are linear forms.

    Z/2^32 is a commutative ring, so any expression built from +, - and multiplication by
    constants equals c + sum(k_i * x_i) with one coefficient per distinct atom x_i. A left
    shift by a constant k is multiplication by 2^k (by 0 for k >= 32, as the machine reduces
    modulo 2^32), and multiply_add(a, b, c) with a constant factor is a linear form too.
    """
    x, y, z, k, c1, c2 = (_bv(n) for n in ("x", "y", "z", "k", "c1", "c2"))
    from z3 import UGE, ULT

    return _refute(
        "R21-linear-normal-form",
        And(ULT(k, _const(WIDTH)), (x << k) != x * (_const(1) << k)),
        And(UGE(k, _const(WIDTH)), (x << k) != _const(0)),
        (x + y) + z != x + (y + z),
        x + y != y + x,
        c1 * x + c2 * x != (c1 + c2) * x,
        c1 * (x + y) != c1 * x + c1 * y,
        c1 * (c2 * x) != (c1 * c2) * x,
        x - y != x + _const(2**WIDTH - 1) * y,
        _const(1) * x != x,
        _const(0) * x != _const(0),
        ctx=ctx,
    )


def check_xor_normal_form(ctx=None) -> tuple[str, str, float, dict]:
    """R22: XOR is associative and commutative, x ^ x = 0 and x ^ 0 = x, so any XOR
    expression equals c ^ (XOR of a set of atoms)."""
    x, y, z = _bv("x"), _bv("y"), _bv("z")
    return _refute(
        "R22-xor-normal-form",
        (x ^ y) ^ z != x ^ (y ^ z),
        x ^ y != y ^ x,
        x ^ x != _const(0),
        x ^ _const(0) != x,
        ctx=ctx,
    )


def check_equality_as_difference(ctx=None) -> tuple[str, str, float, dict]:
    """R23: (a == b) iff (a - b == 0) iff (b - a == 0) modulo 2^32, so an equality test is
    normalised to one linear form compared with zero, with a canonical sign."""
    a, b = _bv("a"), _bv("b")
    return _refute(
        "R23-equality-as-difference",
        (a == b) != (a - b == _const(0)),
        (a - b == _const(0)) != (b - a == _const(0)),
        ctx=ctx,
    )


def check_select_forms(ctx=None) -> tuple[str, str, float, dict]:
    """R24: the select forms the normaliser produces.

    select(c, t, t) = t for every c; for cond in {0, 1}, multiply_add(cond, d, f) =
    select(cond, f + d, f) (R4 with t = f + d, R5) and cond * d = select(cond, d, 0).
    A select over constants is f + c * (t - f) when c is a bit.
    For Boolean c and f, c*d + f selects between f and one of the consecutive words d, d+1.
    """
    c, t, f, d = _bv("c"), _bv("t"), _bv("f"), _bv("d")
    tt, tf, ft, ff = map(_bv, ("tt", "tf", "ft", "ff"))
    boolean = Or(c == _const(0), c == _const(1))

    def sel(cond, if_true, if_false):
        return If(cond != _const(0), if_true, if_false)

    return _refute(
        "R24-select-forms",
        sel(c, t, t) != t,
        And(boolean, c * d + f != sel(c, f + d, f)),
        And(boolean, c * d != sel(c, d, _const(0))),
        And(boolean, f + c * (t - f) != sel(c, t, f)),
        And(boolean, Or(d == _const(0), d == _const(1)), tt - tf == ft - ff,
            ff + c * (tf - ff) + d * (ft - ff) != sel(c, sel(d, tt, tf), sel(d, ft, ff))),
        And(boolean, Or(f == _const(0), f == _const(1)),
            d * c + f != sel(c, sel(f, d + _const(1), d), f)),
        ctx=ctx,
    )


def check_interval_transfer(ctx=None) -> tuple[str, str, float, dict]:
    """R25: the interval rules of the normaliser are sound (unsigned 32-bit).

    Used to recognise 0/1 conditions (R4 and R24 need them), to bound load addresses, and
    as facts on cut points. For an operand x in [lo, hi]:
      * x & y <= min(x, y);  x | y >= max(x, y);
      * x, y < 2^m implies x | y < 2^m and x ^ y < 2^m;
      * x >> k lies in [lo >> k, hi >> k];
      * a comparison is 0 or 1; select(c, t, f) is t or f;
      * a linear form: the 32-bit result equals the integer value of c + sum(k_i x_i)
        modulo 2^32 (addition and multiplication commute with reduction modulo 2^32), so if
        that integer lies in [0, 2^32) the result is that integer.
    Division and remainder get no interval rule (the checker treats them as unbounded):
    with a symbolic divisor Z3 does not decide their monotonicity within a minute.
    """
    from z3 import Extract, If as ZIf, ULE, ULT, ZeroExt

    x, y, lo, hi, k, m = (_bv(n) for n in ("x", "y", "lo", "hi", "k", "m"))
    in_range = And(ULE(lo, x), ULE(x, hi))
    p = _const(1) << m
    xw, yw, kw = ZeroExt(WIDTH, x), ZeroExt(WIDTH, y), ZeroExt(WIDTH, k)
    return _refute(
        "R25-interval-transfer",
        Not(And(ULE(x & y, x), ULE(x & y, y))),
        Not(And(ULE(x, x | y), ULE(y, x | y))),
        And(ULT(m, _const(WIDTH)), ULT(x, p), ULT(y, p), Not(And(ULT(x | y, p), ULT(x ^ y, p)))),
        And(in_range, Not(And(ULE(LShR(lo, k), LShR(x, k)), ULE(LShR(x, k), LShR(hi, k))))),
        Not(ULE(ZIf(ULT(x, y), _const(1), _const(0)), _const(1))),
        Not(ULE(ZIf(x == y, _const(1), _const(0)), _const(1))),
        And(in_range, ULE(lo, y), ULE(y, hi), Not(And(ULE(lo, ZIf(k != _const(0), x, y)),
                                                      ULE(ZIf(k != _const(0), x, y), hi)))),
        # Reduction modulo 2^32 commutes with + and *: the low 32 bits of the exact (64-bit,
        # no overflow) sum and product are the 32-bit sum and product.
        Extract(WIDTH - 1, 0, xw + yw) != x + y,
        Extract(WIDTH - 1, 0, kw * xw) != k * x,
        ctx=ctx,
    )



def check_vector_constants(ctx=None) -> tuple[str, str, float, dict]:
    """R32 (rule vector-constants): `x == x` is 1 for every 32-bit word x, so `ones = z == z`
    holds 1 in every lane whatever the eight words it reads hold; and each derivation of
    `transform/vector_constants.rs` gives its constant modulo 2^32 (lane-wise, every lane alike):
    2 = 1+1, 3 = 1+2, 9 = 3*3, 16 = 2<<3, 19 = 3+16, 33 = 2*16+1, -7 = 2-9, -3 = 16-19."""
    x = _bv("x")
    ones = If(x == x, _const(1), _const(0))
    two = ones + ones
    three = ones + two
    nine = three * three
    sixteen = two << three
    nineteen = three + sixteen
    thirty_three = two * sixteen + ones
    minus_seven = two - nine
    minus_three = sixteen - nineteen
    claims = [(ones, 1), (two, 2), (three, 3), (nine, 9), (sixteen, 16), (nineteen, 19),
              (thirty_three, 33), (minus_seven, -7), (minus_three, -3)]
    return _refute("R32-vector-constants", Or(*[got != _const(want) for got, want in claims]), ctx=ctx)


# =============================================================================
# Deep record tables (docs/research/deep-record-spec.md)
# =============================================================================

# The 864 "shared" layout as lifted from its tape: D3 starts Y[b1] + X[b0]*o2, D5 starts
# p3 + V[b3]*o4, with signed offsets o in {-1, -2} (R31) and 4-word records.
TABLE_864_SHARED = dict(x=(-60, -40), y=(2310, 2430), v=(4, 16), width=4)


def bilinear_table_starts(base, x, y, v):
    """All 8 D3 and 32 D5 record starts of a two-level bilinear table, relative to `base`."""
    d3 = [base + _const(y[b1]) + _const(x[b0]) * o for b0 in (0, 1) for b1 in (0, 1)
          for o in (_const(-1), _const(-2))]
    d5 = [p + _const(v[b3]) * o for p in d3 for b3 in (0, 1) for o in (_const(-1), _const(-2))]
    return d3 + d5


def _table_overlap(table, ctx=None):
    base = _bv("base")
    starts = bilinear_table_starts(base, table["x"], table["y"], table["v"])
    w = table["width"]
    # Two w-word records at a and b overlap iff (b - a) mod 2^32 < w or (a - b) mod 2^32 < w.
    return [Or(ULT(b - a, _const(w)), ULT(a - b, _const(w)))
            for i, a in enumerate(starts) for b in starts[i + 1:]]


def check_bilinear_table_non_overlap(ctx=None) -> tuple[str, str, float, dict]:
    """R34: across parents, the 40 records (8 D3, 32 D5) of the lifted 864 shared table are
    pairwise disjoint for every table base (the within-parent case alone is R33). Holds for
    any base because overlap is translation-invariant modulo 2^32."""
    return _refute("R34-bilinear-table-non-overlap", *_table_overlap(TABLE_864_SHARED, ctx), ctx=ctx)


def check_bilinear_table_needs_spacing(ctx=None) -> tuple[str, str, float, dict]:
    """R34 guard: with D5 strides (4, 8) two records of one table collide (SAT)."""
    solver = _solver(ctx)
    solver.add(Or(*_table_overlap(dict(TABLE_864_SHARED, v=(4, 8)), ctx)))
    return ("R34-bilinear-table-needs-spacing", str(solver.check()), 0.0, _stats(solver))


# =============================================================================
# R37: stored-pointer bound (scheduler_rs transform/address_bounds.rs, load_lane)
# =============================================================================

STORED_POINTER_STRIDES = (1, 2, 3, 4, 5, 7, 8)  # scheduler_rs address_bounds::PROVED_STRIDES
STORED_POINTER_STORES = 3  # symbolic setup stores in the checked instance (the last writer of w is one of them; more stores do not change the argument)


def _stored_pointer_instance(covering: bool, stride: int = 7, ctx=None):
    """A load from word `w` after STORED_POINTER_STORES stores of 32-bit words.

    Memory starts as an arbitrary array (the input image). Store i writes value v_i to word a_i
    in program order. The load reads word w, where w = s + k for a vector load starting at
    s = base + m*i (stride m, lane k). Preconditions, as the analysis checks them:
    * congruence: the load's word is in the class base + k (mod m), without wraparound;
    * possible writers: every store whose word is in that class and within the table writes a
      value in [lo, hi] (the bounded pointer lane of a setup record);
    * definitely written before (`covering`): some store wrote exactly word w.
    Returns (solver assertions, loaded value, lo, hi)."""
    word = BitVecSort(WIDTH)
    mem0 = Array("mem0", word, word)
    mem = mem0
    base, i, k, lo, hi = (_bv(n) for n in ("base", "i", "k", "lo", "hi"))
    m = _const(stride)
    s = base + m * i
    w = s + k
    # No wraparound: table addresses are small (the analysis only applies this to words of the
    # 2,566-word image, strides below 256 and at most 4,096 records), so `base + m*i + k` is the
    # exact integer and the class is a true congruence for any stride. Checked per stride in STORED_POINTER_STRIDES.
    # Lanes 0..7 at any stride, as the analysis applies the bound (k may exceed m: the class is
    # still base + k mod m, since no word wraps).
    pre = [ULE(k, _const(VLEN - 1)), ULE(i, _const(1 << 12)), ULE(base, _const(1 << 16))]
    in_class = lambda a: URem(a - base - k, m) == _const(0)
    covered = []
    for j in range(STORED_POINTER_STORES):
        a, v = _bv(f"a{j}"), _bv(f"v{j}")
        pre.append(Or(Not(in_class(a)), And(ULE(lo, v), ULE(v, hi))))
        covered.append(a == w)
        mem = Store(mem, a, v)
    if covering:
        pre.append(Or(*covered))
    loaded = Select(mem, w)
    return pre, loaded, lo, hi


def check_stored_pointer_lane_class(ctx=None) -> tuple[str, str, float, dict]:
    """R37-lane-class (bounded instance, per stride): lane k of a load from base + m*i (no
    wraparound) reads a word of the class base + k (mod m), so bounded class writers and a
    covering store bound it. The memory part holds for any number of stores by the inductive
    checks below (R37-init/-preserve/-conclude); this check ties it to the address arithmetic
    for each stride the analysis accepts (`PROVED_STRIDES` in address_bounds.rs, which the
    analysis asserts).

    Split in two, each for every stride, so no query bit-blasts a 32-bit remainder per store
    (that made one query take ~20 s per odd stride and time out in CI):
    * the congruence: the loaded word w = base + m*i + k is in the class (URem(w - base - k, m)
      = 0) under the same preconditions;
    * the memory: STORED_POINTER_STORES symbolic stores, the class an uninterpreted predicate
      (so any class, this one included), class writers bounded, a covering store and w in the
      class give a bounded load.
    Together they are the earlier end-to-end instance: the second needs of the class only that
    w is in it, which the first proves."""
    violations = []
    for stride in STORED_POINTER_STRIDES:  # the strides the analysis is applied to
        base, i, k = (_bv(n) for n in ("base", "i", "k"))
        m = _const(stride)
        w = base + m * i + k
        pre = And(ULE(k, _const(VLEN - 1)), ULE(i, _const(1 << 12)), ULE(base, _const(1 << 16)))
        violations.append(And(pre, URem(w - base - k, m) != _const(0)))
    word = BitVecSort(WIDTH)
    in_class = Function("in_class", word, BoolSort())
    mem, w, lo, hi = Array("mem0", word, word), _bv("w"), _bv("lo"), _bv("hi")
    pre, covered = [in_class(w)], []
    for j in range(STORED_POINTER_STORES):
        a, v = _bv(f"a{j}"), _bv(f"v{j}")
        pre.append(Or(Not(in_class(a)), And(ULE(lo, v), ULE(v, hi))))
        covered.append(a == w)
        mem = Store(mem, a, v)
    loaded = Select(mem, w)
    violations.append(And(*pre, Or(*covered), Not(And(ULE(lo, loaded), ULE(loaded, hi)))))
    return _refute("R37-stored-pointer-lane-class", *violations, ctx=ctx)


def _class_memory(ctx=None):
    word = BitVecSort(WIDTH)
    in_class = Function("in_class", word, BoolSort())  # the congruence class the analysis supplies
    lo, hi = _bv("lo"), _bv("hi")
    bounded = lambda v: And(ULE(lo, v), ULE(v, hi))
    return word, in_class, bounded


def _invariant_at(mem, written, w, in_class, bounded):
    """I(mem, written) at word w: a written word of the class holds a bounded value."""
    return Implies(And(in_class(w), Select(written, w)), bounded(Select(mem, w)))


def check_stored_pointer_init(ctx=None) -> tuple[str, str, float, dict]:
    """R37-init: before any store nothing is written, so the invariant holds at every word."""
    word, in_class, bounded = _class_memory(ctx)
    mem, w = Array("mem0", word, word), _bv("w")
    written = K(word, BoolVal(False))
    return _refute("R37-stored-pointer-init", Not(_invariant_at(mem, written, w, in_class, bounded)), ctx=ctx)


def check_stored_pointer_preserve(ctx=None) -> tuple[str, str, float, dict]:
    """R37-preserve: one store (a, v) whose value is bounded whenever a is in the class keeps
    the invariant at every word (so, by induction, after any number of stores)."""
    word, in_class, bounded = _class_memory(ctx)
    mem, written = Array("mem", word, word), Array("written", word, BoolSort())
    a, v, w = _bv("a"), _bv("v"), _bv("w")
    before = _invariant_at(mem, written, w, in_class, bounded)
    store_ok = Implies(in_class(a), bounded(v))
    after = _invariant_at(Store(mem, a, v), Store(written, a, BoolVal(True)), w, in_class, bounded)
    return _refute("R37-stored-pointer-preserve", And(before, store_ok, Not(after)), ctx=ctx)


def check_stored_pointer_conclude(ctx=None) -> tuple[str, str, float, dict]:
    """R37-conclude: the invariant plus a covering store (the word was written) for a load of a
    class word gives a bounded loaded value."""
    word, in_class, bounded = _class_memory(ctx)
    mem, written, w = Array("mem", word, word), Array("written", word, BoolSort()), _bv("w")
    inv = _invariant_at(mem, written, w, in_class, bounded)
    return _refute("R37-stored-pointer-conclude",
                   And(inv, in_class(w), Select(written, w), Not(bounded(Select(mem, w)))), ctx=ctx)


def check_stored_pointer_bound_needs_covering_store(ctx=None) -> tuple[str, str, float, dict]:
    """Negative: without a store that definitely wrote the word, the load can return input data
    outside the hull (SAT). The analysis must refuse the bound then."""
    pre, loaded, lo, hi = _stored_pointer_instance(covering=False, ctx=ctx)
    solver = _solver(ctx)
    solver.add(*pre, Not(And(ULE(lo, loaded), ULE(loaded, hi))))
    return ("R37-stored-pointer-needs-covering-store", str(solver.check()), 0.0, _stats(solver))


# =============================================================================
# R38: bilinear record address (packet_setup.rs BilinearPlacement, chain part C). Setup places
# the level-d record of node n at off + w (g - F) + s[left(c)] (left(n) - 2), with c = (n-1)/2
# its parent, g = (c-1)/2 its grandparent, F the first index of level d-2 and left(x) = x odd.
# The emitter computes FMA(select(b, s1, s0), lazy | !1, p) from the grandparent's record
# address p = off + w (g - F), the branch bits b, b' (1 on the left) and b' = lazy & 1.
# =============================================================================


def check_bilinear_record_address(ctx=None) -> tuple[str, str, float, dict]:
    """R38: recover the grandparent index and both branch bits from the heap addresses.

    Setup and emission then apply the same address formula to these equal operands.
    The signed lazy offset identity holds in the machine's 32-bit ring, so the
    multiply-add equality also holds across wraparound.
    """
    g, b, b2 = (Int(name, ctx=ctx) for name in ("g", "b", "b2"))
    c = 2 * g + 2 - b
    n = 2 * c + 2 - b2
    parent = (n - 1) / 2
    grand = (parent - 1) / 2
    pre = And(g >= 0, Or(b == 0, b == 1), Or(b2 == 0, b2 == 1))
    # Prove equality of the operands before multiplying them by the symbolic
    # stride. Index recovery and parity are linear integer arithmetic.
    wrong_operands = Or(grand != g, parent % 2 != b, n % 2 != b2)
    lazy = BitVec("lazy", WIDTH, ctx=ctx)
    signed = lazy | BitVecVal(~1 & 0xFFFFFFFF, WIDTH, ctx=ctx)
    return _refute("R38-bilinear-record-address",
                   And(pre, wrong_operands),
                   signed != (lazy & 1) - 2,
                   ctx=ctx)


# =============================================================================
# R39: chained grandchild address (packet_setup.rs PacketRecord::continue_pointer, part B of
# docs/research/chain-layout-plan.md). Heap-ordered 4-word records at heap offset h put level-d
# node m (first index F = 2^d - 1) at p = fp + h + 4 (m - F). With path bits b (at m) and b'
# (at its child), 1 on the left, the grandchild is n = 2 (2m + 2 - b) + 2 - b', and the
# emitted address is p - 2b - b' + (6 - h + 4F - lane) = fp + n - lane.
# =============================================================================


def _chain_address(stride: int, ctx=None):
    fp, h, first, m, b, b2, lane = (BitVec(n, WIDTH, ctx=ctx) for n in ("fp", "h", "F", "m", "b", "b2", "lane"))
    four = BitVecVal(4, WIDTH, ctx=ctx)
    record = fp + h + BitVecVal(stride, WIDTH, ctx=ctx) * (m - first)
    child = 2 * m + 2 - b
    grandchild = 2 * child + 2 - b2
    emitted = record - 2 * b - b2 + (6 - h + four * first - lane)
    return emitted, fp + grandchild - lane


def check_chain_grandchild_address(ctx=None) -> tuple[str, str, float, dict]:
    """R39: for every forest pointer, heap offset, level, node, path bits and window lane (all
    32-bit, wrapping as the machine does), the chained address equals forest_p + grandchild - lane."""
    emitted, wanted = _chain_address(4, ctx)
    return _refute("R39-chain-grandchild-address", emitted != wanted, ctx=ctx)


def check_chain_table_below_d9(ctx=None) -> tuple[str, str, float, dict]:
    """R39 placement: the tree-resident depth-7 table (4-word records at heap 0, node m at
    4 (m - 127)) writes only heap words below 511, the first depth-9 node, except the last
    record's pad (word 511), which setup writes back with the tree's own word; so every
    depth-9/10 read (heap >= 511) sees the original tree. Words are compared as integers."""
    m, k = Int("m"), Int("k")
    word = 4 * (m - 127) + k
    in_table = And(m >= 127, m <= 254, k >= 0, k <= 3)
    record_word = And(in_table, k <= 2)  # fields 0..2; k = 3 is the pad
    return _refute("R39-chain-table-below-d9",
                   And(record_word, word >= 511),
                   And(in_table, k == 3, word >= 511, Not(word == 511)),
                   And(in_table, word < 0),
                   ctx=ctx)


def check_chain_grandchild_address_needs_stride_four(ctx=None) -> tuple[str, str, float, dict]:
    """R39 guard: at a 3-word stride the offset depends on the node (SAT)."""
    emitted, wanted = _chain_address(3, ctx)
    solver = _solver(ctx)
    solver.add(emitted != wanted)
    return ("R39-chain-grandchild-address-needs-stride-four", str(solver.check()), 0.0, _stats(solver))


# =============================================================================
# R40: a delta SelectChoice's multiply-add form needs no read of its true arm
# =============================================================================


def check_delta_select_fma_form(ctx=None) -> tuple[str, str, float, dict]:
    """R40 (class: every SelectChoice with a precomputed delta, all 32-bit words): the emitter
    defines the true arm as t = f + delta (`emit_select_choice_shared_delta` asserts it), so for
    a 0/1 condition c the multiply-add form c * delta + f equals select(c, t, f). The form's value
    is a function of (c, delta, f) only: it never needs t, so its dependencies and reads are the
    delta's and the false arm's, not the true arm's (the scheduler's per-form edges,
    `SsaOp::vselect_only_deps` / `fma_only_deps`)."""
    c, f, delta = _bv("c"), _bv("f"), _bv("delta")
    t = f + delta
    boolean = Or(c == _const(0), c == _const(1))
    return _refute("R40-delta-select-fma-form", And(boolean, c * delta + f != If(c == _const(1), t, f)), ctx=ctx)


def check_delta_select_fma_form_needs_boolean(ctx=None) -> tuple[str, str, float, dict]:
    """Negative: with a condition that is not 0/1 the forms differ (SAT)."""
    c, f, delta = _bv("c"), _bv("f"), _bv("delta")
    solver = Solver(ctx=ctx)
    solver.add(c * delta + f != If(c == _const(1), f + delta, f))
    return ("R40-delta-select-fma-form-needs-boolean", str(solver.check()), 0.0, _stats(solver))


# =============================================================================
# R42: header-lane and constant recipes (scheduler_rs/.../transform/constant_materialization.rs)
# =============================================================================


def _recipe_evaluator(opcode: str, a, b):
    """`constant_dag::Recipe::result`, word for word: wrapping u32 arithmetic, `checked_shl` /
    `checked_shr` with 0 for a shift of 32 or more."""
    big = Not(ULT(b, _const(32)))
    return {
        "+": a + b,
        "-": a - b,
        "*": a * b,
        "^": a ^ b,
        "&": a & b,
        "|": a | b,
        "<<": If(big, _const(0), a << b),
        ">>": If(big, _const(0), LShR(a, b)),
    }[opcode]


def _machine_alu(opcode: str, a, b):
    """problem.py `alu` (and `valu`, lane-wise) on 32-bit words: the Python result reduced
    modulo 2^32. For words a, b < 2^32: +, -, * wrap; ^ & | are bitwise; `a << b` mod 2^32 is
    0 once b >= 32 (Z3's bvshl agrees); `a >> b` is a logical shift (operands are non-negative)."""
    return {
        "+": a + b,
        "-": a - b,
        "*": a * b,
        "^": a ^ b,
        "&": a & b,
        "|": a | b,
        "<<": a << b,
        ">>": LShR(a, b),
    }[opcode]


RECIPE_OPCODES = ("+", "-", "*", "^", "&", "|", "<<", ">>")


def check_constant_recipes(ctx=None) -> tuple[str, str, float, dict]:
    """R42 (class: every implementation `constant_materialization` offers, any words): each
    alternative writes the same 32-bit word as the op it replaces.

    * `direct-<op>`, `shared-<w>-<op>`, `earlier-<op>`: one ALU op (or VALU op, lane-wise) on
      operands whose words are known; the offer chose the recipe because
      `constant_dag::Recipe::result` gives the target word. That evaluator equals the machine's
      result for every opcode in its set and all operand words (shown here), so the machine
      writes the target word. Operand words come from `ValueFacts` (R21, R25).
    * `absolute-flow`: `add_imm(zero, w)` writes w while the zero word holds 0 (problem.py
      `flow`: (scratch[a] + imm) mod 2^32); the zero word's invariant is R30's precondition.
    * `literal-load`: `const w` writes w.
    * `one = (zero == zero)`: 1 for every word (also R32).
    * `header-broadcast`: lane k of the header vload through the zero word is header word k
      (R30); a broadcast copies one word to every lane; the word itself is the caller's memory
      ABI promise (`CompilerConfig::transform_header`), not proved here.
    """
    a, b, z, w = _bv("a"), _bv("b"), _bv("z"), _bv("w")
    violations = [_recipe_evaluator(op, a, b) != _machine_alu(op, a, b) for op in RECIPE_OPCODES]
    violations.append(And(z == _const(0), z + w != w))
    violations.append(If(z == z, _const(1), _const(0)) != _const(1))
    return _refute("R42-constant-recipes", *violations, ctx=ctx)


def check_constant_recipes_need_zero_word(ctx=None) -> tuple[str, str, float, dict]:
    """Negative: if the zero word does not hold 0, `add_imm(zero, w)` writes another word (SAT)."""
    z, w = _bv("z"), _bv("w")
    solver = Solver(ctx=ctx)
    solver.add(z + w != w)
    return ("R42-constant-recipes-need-zero-word", str(solver.check()), 0.0, _stats(solver))


# =============================================================================
# R41: affine displacement (scheduler_rs/src/kernel_builder/transform/affine_displacement.rs)
# =============================================================================


def check_affine_displacement_fold(ctx=None) -> tuple[str, str, float, dict]:
    """R41: a translated FMA input folds into the addend, multiplicand in either slot.

    Discovery records x' = base + s for `base + d` (s = d), `d + base` (s = d) and
    `base - d` (s = -d, `k.wrapping_neg()`); `d - base` is not a translation. The site
    multiply_add(x', f, b) or multiply_add(f, x', b) with f a constant becomes
    multiply_add(base, f, b + s*f) (correction `shift.wrapping_mul(factor)`).
    """
    x, d, f, b = _bv("x"), _bv("d"), _bv("f"), _bv("b")
    violations = []
    for translated, shift in ((x + d, d), (d + x, d), (x - d, -d)):
        bias = b + shift * f
        violations.append(translated * f + b != x * f + bias)
        violations.append(f * translated + b != f * x + bias)
    return _refute("R41-affine-displacement-fold", *violations, ctx=ctx)


def check_affine_displacement_bias_shift(ctx=None) -> tuple[str, str, float, dict]:
    """R41: each bias shape `Builder::shift` rebuilds is the original shifted by delta.

    A literal k becomes the word k + delta (a new constant, wrapping). Scalar Add: either
    operand shifted by delta. Scalar Sub: the minuend shifted by delta or the subtrahend by
    -delta (the `negate` slot). vbroadcast of a shifted scalar (lane-wise the identity).
    multiply_add with a shifted addend. vselect with both arms shifted, for any predicate.
    By induction over the recursion the rebuilt bias is the original plus the correction.
    """
    a, b, c, p, delta = _bv("a"), _bv("b"), _bv("c"), _bv("p"), _bv("delta")
    cond = p != _const(0)
    return _refute(
        "R41-affine-displacement-bias-shift",
        (a + delta) + b != (a + b) + delta,
        a + (b + delta) != (a + b) + delta,
        (a + delta) - b != (a - b) + delta,
        a - (b + (-delta)) != (a - b) + delta,
        a * b + (c + delta) != (a * b + c) + delta,
        If(cond, a + delta, b + delta) != If(cond, a, b) + delta,
        ctx=ctx,
    )


def check_affine_displacement_needs_negated_subtrahend(ctx=None) -> tuple[str, str, float, dict]:
    """R41-needs-negation: shifting a Sub's subtrahend by +delta is wrong (SAT)."""
    a, b, delta = _bv("a"), _bv("b"), _bv("delta")
    solver = _solver(ctx)
    solver.add(a - (b + delta) != (a - b) + delta)
    return ("R41-affine-displacement-needs-negated-subtrahend", str(solver.check()), 0.0, _stats(solver))


def check_affine_displacement_needs_translation_form(ctx=None) -> tuple[str, str, float, dict]:
    """R41-needs-translation-form: `d - x` is not x + s for a constant s, so it is not folded (SAT)."""
    x, d, f, b = _bv("x"), _bv("d"), _bv("f"), _bv("b")
    solver = _solver(ctx)
    solver.add((d - x) * f + b != x * f + (b + (-d) * f))
    return ("R41-affine-displacement-needs-translation-form", str(solver.check()), 0.0, _stats(solver))


def check_signed_mask_record_bounds(ctx=None) -> tuple[str, str, float, dict]:
    """An arbitrary word OR a sign-set mask stays in its signed interval.

    For the four-field record, the two finite signed factors produce four
    possible displacements modulo the machine word. The R3 row varies
    independently across its eight admitted values.
    """
    x, mask, pred, row = (_bv(name) for name in ("x", "mask", "pred", "row"))
    masked = x | mask
    bit = pred & _const(1)
    multiplier = x | _const(-2)
    bias = bit * _const(112) + _const(-56)
    offset = _const(112) + _const(7) * row + bias * multiplier
    return _refute("signed-mask-record-bounds",
                   And(mask < 0, Or(masked < mask, masked >= 0)),
                   And(ULT(row, _const(8)), Or(ULT(_const(273), offset), URem(offset, _const(7)) != 0)),
                   ctx=ctx)


REWRITE_CHECKS = [
    ("signed-mask-record-bounds", "Signed mask range and relative record offsets", check_signed_mask_record_bounds),
    ("R1-hash-fma-fusion", "Hash stages 0/2/4 equal one multiply_add", check_hash_fma_fusion),
    ("R2-stage5-xor-deferral", "Stage-5 constant deferred into the next round's node XOR", check_stage5_xor_deferral),
    ("R3-branch-offset", "Branch on the optimised-form value picks the reference child", check_branch_offset_on_optimised_value),
    ("R3-branch-offset-needs-odd-constant", "Branch trick fails for an even deferred constant (SAT)", check_branch_offset_needs_odd_constant),
    ("R4-fma-select", "cond*(t-f)+f equals select for 0/1 cond", check_fma_select),
    ("R4-fma-select-needs-boolean", "FMA select is wrong for non-0/1 cond (SAT)", check_fma_select_needs_boolean),
    ("R5-delta-roundtrip", "(x-y)+y = x and (x+y)-y = x", check_delta_roundtrip),
    ("R6-boolean-forms", "Forms the dataflow checker accepts as 0/1 are 0/1", check_comparison_is_boolean),
    ("R7-index-range-by-depth", "Index range per depth: no bounds check before the last level, always wrap after", check_index_range_by_depth),
    ("R8-hash-stage-merge", "Hash stages 2+3 equal two multiply_adds and an XOR", check_hash_stage_merge),
    ("R8-hash-stage-merge-general", "Stage merge holds for any constants m, c, d and shift 0 <= k < 32", check_hash_stage_merge_general),
    ("R8-hash-stage-merge-needs-left-shift", "Stage merge fails across a right shift (SAT)", check_hash_stage_merge_needs_left_shift),
    ("R9-mirrored-index-step", "Mirrored index n = L - idx updates as 2n + (v' & 1)", check_mirrored_index_step),
    ("R9-mirrored-index-step-needs-odd-constant", "Mirrored update fails for an even deferred constant (SAT)", check_mirrored_index_step_needs_odd_constant),
    ("R10-mirrored-index-uses", "Gather address, compares and the final store written with the mirrored index", check_mirrored_index_uses),
    ("R11-mirrored-index-range", "Mirrored index range per depth and the level constants", check_mirrored_index_range),
    ("R12-index-update-from-root", "From idx = 0 the index update is its offset", check_index_update_from_root),
    ("R12-index-update-from-root-needs-zero", "The offset alone is wrong for a nonzero index (SAT)", check_index_update_from_root_needs_zero),
    ("CSE-identical-broadcast", "Two vbroadcasts of one scalar are equal lane for lane", check_cse_identical_broadcast),
    ("R12-fma-zero-factor", "multiply_add with a zero factor is its addend", check_fma_zero_factor),
    ("R13-select-by-path-bits", "Select tree driven by the branch bits yields the reference node", check_select_by_path_bits),
    ("R13-select-by-path-bits-needs-bit-order", "Select tree with the bits in the wrong order is wrong (SAT)", check_select_by_path_bits_needs_bit_order),
    ("R14-mobius-select", "2^d - 1 multiply_adds over Mobius coefficients equal the select tree", check_mobius_select),
    ("R14-mobius-select-needs-boolean", "Mobius form is wrong for a non-0/1 bit (SAT)", check_mobius_select_needs_boolean),
    ("R15-bits-from-index", "Older branch bits read back from the index", check_bits_from_index),
    ("R15-bits-from-index-needs-range", "Unmasked top bit is not 0/1 outside the index range (SAT)", check_bits_from_index_needs_range),
    ("R10-mirror-uses-general", "Mirror-index use rewrites hold for any constants", check_mirror_uses_general),
    ("R15-bit-path-steps", "Bit-path forms: each step of the select-bits-path analysis is an identity", check_bit_path_steps),
    ("R15-bit-path-steps-needs-boolean", "AND reads the addend back only if it is 0/1 (SAT)", check_bit_path_steps_needs_boolean),
    ("R16-gather-xor-reassociation", "Deferred constant XORed into the value instead of the gathered node", check_gather_xor_reassociation),
    ("R16-gather-xor-reassociation-general", "The same for any vector in place of the constant, either operand order", check_gather_xor_reassociation_general),
    ("R17-index-early-terms", "V - (2n + bit) = madd(n, -2, V) - bit: one op after the newest bit", check_index_early_terms),
    ("R17-index-early-terms-needs-wrap", "With +2 instead of -2 the early form is wrong (SAT)", check_index_early_terms_needs_wrap),
    ("R18-select-xor-pushdown", "Round XOR pushed below the top select", check_select_xor_pushdown),
    ("R19-early-branch-bit", "The adjusted stage-4 FMA gives the lazy branch bit", check_early_branch_bit),
    ("R19-early-branch-bit-needs-polarity", "The unadjusted constant gives the wrong bit (SAT)", check_early_branch_bit_needs_polarity),
    ("R28-hash-tail-fold", "Deferred constant folded into the hash tail before its last XOR", check_hash_tail_fold),
    ("R28-hash-tail-fold-general", "The same for any u and constant, either operand order", check_hash_tail_fold_general),
    ("R31-signed-branch-offset", "(h ^ C5) | ~1 is -(1 + true bit) for the odd deferred constant", check_signed_branch_offset),
    ("R31-signed-branch-offset-needs-odd-constant", "With an even constant the signed offset is wrong (SAT)", check_signed_branch_offset_needs_odd_constant),
    ("R29-bilinear-two-bit-step", "p - s_b(1 + t): four distinct record addresses under the stride conditions", check_bilinear_two_bit_step),
    ("R29-precondition-satisfiable", "s0 = 1, s1 = 3 meets R29's stride conditions (SAT)", check_bilinear_two_bit_step_precondition_satisfiable),
    ("R33-precondition-satisfiable", "w = 64, s0 = 64, s1 = 192 meets R33's precondition (SAT)", check_bilinear_record_non_overlap_precondition_satisfiable),
    ("R33-bilinear-record-non-overlap", "The four w-word records p - s_b(1 + t) do not overlap when the start differences are >= w", check_bilinear_record_non_overlap),
    ("R33-bilinear-record-non-overlap-needs-spacing", "4-word records with s0 = -4, s1 = -6 overlap (SAT)", check_bilinear_record_non_overlap_needs_spacing),
    ("R29-bilinear-two-bit-step-needs-distinct-strides", "With s1 = 2*s0 two records collide (SAT)", check_bilinear_two_bit_step_needs_distinct_strides),
    ("R34-bilinear-table-non-overlap", "The 864 shared D3/D5 record table: 40 records pairwise disjoint", check_bilinear_table_non_overlap),
    ("R34-bilinear-table-needs-spacing", "With D5 strides (4, 8) records collide (SAT)", check_bilinear_table_needs_spacing),
    ("R38-bilinear-record-address", "Bilinear record: FMA(select(b, s1, s0), lazy | !1, p) equals the setup placement", check_bilinear_record_address),
    ("R39-chain-grandchild-address", "Heap-ordered 4-word records: p - 2b - b' + (6 - h + 4F - lane) = forest_p + grandchild - lane", check_chain_grandchild_address),
    ("R39-chain-table-below-d9", "Tree-resident D7 records at heap 0 write below 511 except the written-back pad 511", check_chain_table_below_d9),
    ("R39-chain-grandchild-address-needs-stride-four", "At a 3-word stride the offset depends on the node (SAT)", check_chain_grandchild_address_needs_stride_four),
    ("R40-delta-select-fma-form", "Delta select: c * delta + f = select(c, f + delta, f) for 0/1 c (the FMA form needs no true arm)", check_delta_select_fma_form),
    ("R40-delta-select-fma-form-needs-boolean", "A condition that is not 0/1 separates the forms (SAT)", check_delta_select_fma_form_needs_boolean),
    ("R42-constant-recipes", "Constant recipes: evaluator = machine for + - * ^ & | << >>, add_imm(zero, w) = w, zero == zero is 1", check_constant_recipes),
    ("R42-constant-recipes-need-zero-word", "add_imm(zero, w) is another word when the zero word is not 0 (SAT)", check_constant_recipes_need_zero_word),
    ("R41-affine-displacement-fold", "(x+d)f+b, (d+x)f+b, (x-d)f+b, either multiplicand slot, fold into the addend", check_affine_displacement_fold),
    ("R41-affine-displacement-bias-shift", "Literal, Add/Sub (negated subtrahend), broadcast, FMA addend and select-arm bias shifts", check_affine_displacement_bias_shift),
    ("R41-affine-displacement-needs-negated-subtrahend", "Shifting a subtrahend by +delta is wrong (SAT)", check_affine_displacement_needs_negated_subtrahend),
    ("R41-affine-displacement-needs-translation-form", "d - x does not fold as a translation (SAT)", check_affine_displacement_needs_translation_form),
    ("R26-cse-pure-op", "A pure op with the same opcode and operand values as an earlier op is that op", check_cse_pure_op),
    ("R26-cse-pure-op-needs-commutative", "Operands of a subtraction may not be swapped (SAT)", check_cse_pure_op_needs_commutative),
    ("R27-xor-pair-cancel", "(x ^ k) ^ (y ^ k) = x ^ y, also through a broadcast of a scalar XOR", check_xor_pair_cancel),
    ("R27-xor-pair-cancel-needs-same-constant", "The XOR pair cancels only for the same constant (SAT)", check_xor_pair_cancel_needs_same_constant),
    ("R32-vector-constants", "Small constant vectors from z == z: each derivation equals its constant", check_vector_constants),
    ("R21-linear-normal-form", "+, -, constant multiples and constant left shifts form linear forms", check_linear_normal_form),
    ("R22-xor-normal-form", "XOR expressions are a constant XOR a set of atoms", check_xor_normal_form),
    ("R23-equality-as-difference", "a == b is a - b == 0 (either sign)", check_equality_as_difference),
    ("R24-select-forms", "select(c,t,t) = t; boolean multiply_add and product are selects", check_select_forms),
    ("R25-interval-transfer", "Interval rules used for 0/1 conditions, load addresses and cut facts", check_interval_transfer),
    ("R30-header-read", "Header vload lanes through the zero word equal the scalar header loads; p + 0 = p", check_header_read),
    ("R35-pointer-increment", "Rebased address (B + (K - p)) + p equals B + K", check_pointer_increment),
    ("R30-header-read-needs-zero-word", "Through a nonzero address word the lanes are other words (SAT)", check_header_read_needs_zero_word),
    ("R37-stored-pointer-init", "Stored-pointer invariant holds before any store", check_stored_pointer_init),
    ("R37-stored-pointer-preserve", "A store with a bounded value for class words preserves the invariant (any number of stores)", check_stored_pointer_preserve),
    ("R37-stored-pointer-conclude", "Invariant plus a covering store bounds a load of a class word", check_stored_pointer_conclude),
    ("R37-stored-pointer-lane-class", "Lane k of a strided load reads only class words (per proved stride, no wraparound)", check_stored_pointer_lane_class),
    ("R37-stored-pointer-needs-covering-store", "Without a covering store the load may read input data (SAT)", check_stored_pointer_bound_needs_covering_store),
]

# Checks that are expected to find a counterexample.
EXPECT_SAT = {
    "R19-early-branch-bit-needs-polarity",
    "R3-branch-offset-needs-odd-constant",
    "R4-fma-select-needs-boolean",
    "R8-hash-stage-merge-needs-left-shift",
    "R9-mirrored-index-step-needs-odd-constant",
    "R12-index-update-from-root-needs-zero",
    "R13-select-by-path-bits-needs-bit-order",
    "R14-mobius-select-needs-boolean",
    "R15-bits-from-index-needs-range",
    "R15-bit-path-steps-needs-boolean",
    "R17-index-early-terms-needs-wrap",
    "R26-cse-pure-op-needs-commutative",
    "R27-xor-pair-cancel-needs-same-constant",
    "R30-header-read-needs-zero-word",
    "R31-signed-branch-offset-needs-odd-constant",
    "R29-bilinear-two-bit-step-needs-distinct-strides",
    "R33-bilinear-record-non-overlap-needs-spacing",
    "R34-bilinear-table-needs-spacing",
    "R29-precondition-satisfiable",
    "R33-precondition-satisfiable",
    "R37-stored-pointer-needs-covering-store",
    "R39-chain-grandchild-address-needs-stride-four",
    "R40-delta-select-fma-form-needs-boolean",
    "R41-affine-displacement-needs-negated-subtrahend",
    "R41-affine-displacement-needs-translation-form",
    "R42-constant-recipes-need-zero-word",
}


def main() -> int:
    failed = 0
    for name, desc, fn in REWRITE_CHECKS:
        _, result, _, _ = fn()
        want = "sat" if name in EXPECT_SAT else "unsat"
        ok = result == want
        failed += not ok
        print(f"{'PASS' if ok else 'FAIL'} [{name}] {desc}: {result}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
