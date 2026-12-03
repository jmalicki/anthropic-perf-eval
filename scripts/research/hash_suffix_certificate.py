"""Finite-width pruning for hash suffixes ending in a common-word XOR fold."""

from __future__ import annotations

import argparse
from collections.abc import Callable, Sequence
from itertools import product
import json
import operator

import z3

from problem import HASH_STAGES

_WORD = 32
_WIDTH = 11
_SLICE_WIDTH = 6
_MASK = (1 << _WORD) - 1
_HEAD_ADD, _HEAD_XOR, _MID_ADD, _MID_BIAS, _TAIL_ADD, _ = (stage[1] for stage in HASH_STAGES)
_HEAD_MUL, _MID_MUL, _TAIL_MUL = (1 + (1 << HASH_STAGES[i][4]) for i in (0, 2, 4))
_HEAD_SHIFT, _MID_SHIFT, _TAIL_SHIFT = (HASH_STAGES[i][4] for i in (1, 3, 5))


def masked_head(value: int) -> int:
    word = (_HEAD_MUL * value + _HEAD_ADD) & _MASK
    return word ^ (word >> _HEAD_SHIFT) ^ _HEAD_XOR


def pre_tail(word):
    branch = _MID_MUL * word + _MID_ADD
    return _TAIL_MUL * ((branch + _MID_BIAS) ^ (branch << _MID_SHIFT)) + _TAIL_ADD


def unfold(word: int, shift: int, width: int) -> int:
    """Invert x XOR (x >> shift), including the overshift class."""
    if shift <= 0:
        raise ValueError("zero shift gives the constant zero fold")
    result = 0
    for amount in range(0, width, shift):
        result ^= word >> amount
    return result


def fold_shift_witnesses(heads, tails, width):
    """Witnesses that a required preimage fails to preserve input parity."""
    excluded = {}
    for shift in range(1, width + 1):
        first = {}
        for value, (head, tail) in enumerate(zip(heads, tails, strict=True)):
            key = head & 1
            parity = unfold(tail, shift, width) & 1
            previous, previous_parity = first.setdefault(key, (value, parity))
            if parity != previous_parity:
                excluded[shift] = (previous, value)
                break
    return excluded


def polynomial_obstruction(values: Sequence[int], width: int):
    """Return a finite difference that excludes all integer-coefficient polynomials."""
    order, twos = 0, 0
    while twos < width:
        order += 1
        twos += (order & -order).bit_length() - 1
    modulus = 1 << width
    differences = list(values)
    for _ in range(order):
        differences = [(b - a) % modulus for a, b in zip(differences, differences[1:])]
    return next(((order, i, value) for i, value in enumerate(differences) if value), None)


def coefficient_lifts(targets, width, arity, instantiate):
    """Count exact fits at each width, lifting every coefficient residue."""
    survivors = [(0,) * arity]
    counts = []
    for bit in range(width):
        high = 1 << bit
        mask = 2 * high - 1
        wanted = [v & mask for v in targets[: mask + 1]]
        extensions = []
        for previous in survivors:
            for bits in product((0, high), repeat=arity):
                candidate = tuple(a + b for a, b in zip(previous, bits, strict=True))
                circuit = instantiate(candidate, wanted, mask)
                if circuit is not None and all(circuit(x) & mask == value for x, value in enumerate(wanted)):
                    extensions.append(candidate)
        survivors = extensions
        counts.append(len(survivors))
        if not survivors:
            break
    return counts


def parallel(binary):
    def instantiate(params, wanted, mask):
        a, b, c, d = params
        return lambda x: binary(a * x + b, c * x + d)

    return instantiate


def serial(binary):
    def instantiate(params, wanted, mask):
        a, b = params
        first = binary(b, 0)
        delta = binary(a + b, 1) - first
        if not delta & 1:
            return None
        # The target's odd difference at 0 and 1 determines the outer affine.
        outer = (wanted[1] - wanted[0]) * pow(delta, -1, mask + 1) & mask
        bias = wanted[0] - outer * first
        return lambda x: outer * binary(a * x + b, x) + bias

    return instantiate


def xor_transport(xor_input):
    def instantiate(params, wanted, mask):
        a, b, inner_mask = params
        outer_mask = (a * inner_mask + b) ^ wanted[0]
        return lambda x: (a * (x ^ inner_mask) + b) ^ (x if xor_input else 0) ^ outer_mask

    return instantiate


def affine_xor_mask(params, wanted, mask):
    a, b = params
    k = b ^ wanted[0]
    return lambda x: (a * x + b) ^ k


def strided_high_slice():
    """Check the upper-half polynomial projection on an upper-half input stride."""
    stride = 1 << (_WORD // 2)
    size = 1 << _SLICE_WIDTH
    targets = [(pre_tail(t * stride) & _MASK) >> (_WORD // 2) for t in range(size)]

    # Invert the real head to confirm these upper-half residue classes are
    # covered even by the 30-bit inputs of the first hash round.
    inverse = pow(_HEAD_MUL, -1, 1 << _WORD)
    reachable = set()
    for last, word in enumerate(range(0, _MASK + 1, stride)):
        head_affine = unfold(word ^ _HEAD_XOR, _HEAD_SHIFT, _WORD)
        original = ((head_affine - _HEAD_ADD) * inverse) & _MASK
        if original < 1 << 30:
            reachable.add(last % size)
        if len(reachable) == size:
            break
    if len(reachable) != size:
        raise ValueError("incomplete upper-half residue coverage")
    return targets, last


def _unsat(counterexample, rlimit):
    solver = z3.SolverFor("QF_BV")
    solver.set(rlimit=rlimit, random_seed=1)
    solver.add(counterexample)
    result = solver.check()
    if result != z3.unsat:
        detail = solver.reason_unknown() if result == z3.unknown else str(result)
        raise ValueError(f"certificate not established: {detail}")
    return str(result)


def certify(rlimit=2_000_000):
    expected = [
        ("+", "+", "<<"),
        ("^", "^", ">>"),
        ("+", "+", "<<"),
        ("+", "^", "<<"),
        ("+", "+", "<<"),
        ("^", "^", ">>"),
    ]
    if [(a, b, shift) for a, _, b, shift, _ in HASH_STAGES] != expected or _TAIL_SHIFT != 16:
        raise ValueError("unsupported hash stage shape")

    mask = (1 << _WIDTH) - 1
    heads = [masked_head(value) for value in range(4096)]
    reachable = set()
    for last, head in enumerate(heads):
        reachable.add(head & mask)
        if len(reachable) == mask + 1:
            break
    if len(reachable) != mask + 1:
        raise ValueError("incomplete masked residue coverage")
    small_heads = heads[:7]
    small_prefix = [pre_tail(head) & _MASK for head in small_heads]
    small_tails = [word ^ (word >> _TAIL_SHIFT) for word in small_prefix]
    shifts = fold_shift_witnesses(small_heads, small_tails, _WORD)
    if set(range(1, _WORD + 1)) - shifts.keys() != {_TAIL_SHIFT} or not small_tails[0]:
        raise ValueError("shift exclusions not established")

    targets = [pre_tail(x) & mask for x in range(mask + 1)]
    if len(set(targets)) != len(targets) or not (targets[1] - targets[0]) & 1:
        raise ValueError("target is not an odd permutation")
    obstruction = polynomial_obstruction(targets, _WIDTH)
    if obstruction is None:
        raise ValueError("polynomial obstruction not found")

    families: dict[str, tuple[int, Callable]] = {}
    for name, gate in (("xor", operator.xor), ("and", operator.and_), ("or", operator.or_)):
        families[f"parallel_{name}"] = (4, parallel(gate))
        families[f"serial_{name}_input"] = (2, serial(gate))
    families["xor_affine_xor"] = (3, xor_transport(False))
    families["xor_affine_xor_input_and_mask"] = (3, xor_transport(True))
    counts = {name: coefficient_lifts(targets, _WIDTH, arity, builder) for name, (arity, builder) in families.items()}
    if any(row[-1] for row in counts.values()):
        raise ValueError("coefficient candidates remain")

    slope, bias = targets[1] - targets[0], targets[0]
    low_word = z3.BitVec("masked_low", _WIDTH - 1)
    low_affine = _unsat(pre_tail(low_word) != slope * low_word + bias, rlimit)
    input_word = z3.BitVec("masked_word", _WORD)
    top = 1 << (_WORD - 1)
    top_flip = _unsat((pre_tail(input_word ^ top) ^ pre_tail(input_word)) != top, rlimit)
    # Inverse affine transport forces the mask's low WIDTH-2 bits to be all
    # zero or all one. Complementing it and absorbing the top bit leave
    # only 0 and this step. Both normalized choices have constant step-delta.
    step = 1 << (_WIDTH - 2)
    deltas = [(targets[i + step] - targets[i]) & mask for i in range(2)]
    if deltas[0] == deltas[1]:
        raise ValueError("masked affine derivative obstruction not found")
    u, v, delta, k = z3.BitVecs("u v inner_step normalized_mask", _WIDTH)
    normalized = z3.And(z3.Or(delta == step, delta == 3 * step), z3.Or(k == 0, k == step))
    normalized_family = _unsat(
        z3.And(normalized, (((u + delta) ^ k) - (u ^ k)) != (((v + delta) ^ k) - (v ^ k))),
        rlimit,
    )

    slice_targets, slice_last = strided_high_slice()
    slice_counts = coefficient_lifts(slice_targets, _SLICE_WIDTH, 2, affine_xor_mask)
    if slice_counts[-1]:
        raise ValueError("shifted polynomial branch candidates remain")
    a, b, k = z3.BitVecs("slice_slope slice_bias slice_xor", _SLICE_WIDTH)
    slice_mask = (1 << _SLICE_WIDTH) - 1
    slice_smt = _unsat(
        z3.And(*(((a * x + b) ^ k) == (target & slice_mask) for x, target in enumerate(slice_targets))),
        rlimit,
    )

    return {
        "width": _WIDTH,
        "reachable_residues": len(reachable),
        "last_input_for_coverage": last,
        "fold_shift": _TAIL_SHIFT,
        "excluded_shift_witnesses": {0: (0,), **shifts},
        "polynomial_obstruction": obstruction,
        "coefficient_lifts": counts,
        "masked_affine_step": step,
        "masked_affine_deltas": deltas,
        "strided_high_slice": {
            "stride": 1 << (_WORD // 2),
            "width": _SLICE_WIDTH,
            "coefficient_lifts": slice_counts,
            "last_stride_index_for_coverage": slice_last,
        },
        "z3_rlimit_per_check": rlimit,
        "z3": {
            "low_affine": low_affine,
            "top_flip": top_flip,
            "normalized_masked_affine_derivative": normalized_family,
            "strided_high_slice": slice_smt,
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rlimit", type=int, default=2_000_000)
    args = parser.parse_args()
    if args.rlimit <= 0:
        parser.error("rlimit must be positive")
    print(json.dumps(certify(args.rlimit), indent=2))


if __name__ == "__main__":
    main()
