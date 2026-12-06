"""Integer coefficient exclusions for residual three-op affine-output hash DAGs."""

from itertools import product

import numpy as np


def affine_family(program):
    """Recognize an overapproximation of a three-op encoded output."""
    if len(program.steps) != 3 or program.output != "@2":
        return None

    def literal(operand):
        return isinstance(operand, int) or operand.startswith("$")

    def linear(step, refs):
        name, *args = step
        return (name == "+" or (name == "multiply_add" and any(literal(arg) for arg in args[:2]))) and all(
            literal(arg) or arg in refs for arg in args
        )

    def mask(step, refs):
        name, *args = step
        return name == "^" and any(literal(args[i]) and args[1 - i] in refs for i in (0, 1))

    first, second, last = program.steps
    affine = {"x"}
    masked = {"x"}
    for i, step in enumerate((first, second)):
        if linear(step, affine):
            affine.add(f"@{i}")
        if mask(step, masked):
            masked.add(f"@{i}")

    if linear(last, masked):
        return "bit-separable"
    if mask(last, affine):
        return "affine-xor-mask"
    if last[0] == "^" and ((last[1] == "x" and last[2] in affine) or (last[2] == "x" and last[1] in affine)):
        return "affine-xor-x"
    if mask(second, affine) and linear(last, {"@1"}):
        return "affine-xor-mask"
    if mask(first, {"x"}) and linear(second, {"@0"}) and mask(last, {"@1"}):
        return "mask-affine-mask"
    return None


def affine_residue_counts(family, target, samples, bits):
    """Lift every possible coefficient residue under an unknown odd affine decoder.

    Only the supplied legal samples are used. A surviving lift is partial evidence.
    """
    if not 2 <= bits <= 32:
        raise ValueError("residue width must be in [2, 32]")
    target_zero = target(0)
    if (target(1) - target_zero) & 1 != 1:
        raise ValueError("target anchor difference needs to be odd")

    if family == "mask-affine-mask":
        # For ((a*(x XOR k)+b) XOR r), parity requires odd a. Complementing
        # either mask is absorbable into a,b or the decoder, so fix k,r even.
        # At each width w>=2, toggling a top parameter bit changes only
        # the top output bit, either uniformly or according to input parity.
        # This too is an odd affine change of the output (its parity is x's
        # parity up to one global bit). Enumerate representatives with all
        # top bits zero. The next width restores all old top bits in its lift.
        initial = ((1, 0, 0, 0), (1, 1, 0, 0))
        arity, start = 4, 2

        def encode(p, x):
            return (p[:, 0] * (x ^ p[:, 2]) + p[:, 1]) ^ p[:, 3]
    elif family == "two-affines-xor-mask":
        # One slope must be odd and the other even. Swap the branches to put
        # the odd slope first. Complementing one whole branch or the XOR
        # mask complements the output, which is absorbed by the decoder.
        # Hence both intercepts and the mask may be taken even. At width w
        # the top bits change the output only by 2^(w-1) times a constant
        # or the input parity, both absorbable by an odd affine decoder.
        initial = ((1, 0, 0, 0, 0),)
        arity, start = 5, 2

        def encode(p, x):
            return ((p[:, 0] * x + p[:, 1]) ^ (p[:, 2] * x + p[:, 3])) ^ p[:, 4]
    elif family == "affine-xor-mask":
        initial = ((0, 0, 0),)
        arity, start = 3, 1

        def encode(p, x):
            return (p[:, 0] * x + p[:, 1]) ^ p[:, 2]
    elif family == "affine-xor-x":
        initial = ((0, 0),)
        arity, start = 2, 1

        def encode(p, x):
            return (p[:, 0] * x + p[:, 1]) ^ x
    else:
        raise ValueError(f"unknown coefficient family {family}")

    candidates = np.array(initial, dtype=np.uint32)
    extensions = np.array(list(product((0, 1), repeat=arity)), dtype=np.uint32)
    counts = {}
    for width in range(start, bits + 1):
        mask = (1 << width) - 1
        if family in ("mask-affine-mask", "two-affines-xor-mask"):
            step = 1 << (width - 2) if width > start else 0
        else:
            step = 1 << (width - 1)
        choices = extensions * step if step else extensions[:1]
        samples_at_width = tuple(dict.fromkeys(x & mask for x in samples))
        target_step = np.uint32((target(1) - target_zero) & mask)
        survivors = []
        for offset in range(0, len(candidates), 32768):
            rows = candidates[offset : offset + 32768]
            rows = (rows[:, None, :] + choices[None, :, :]).reshape(-1, arity)
            zero = encode(rows, np.uint32(0))
            delta = encode(rows, np.uint32(1)) - zero
            live = delta & 1 == 1
            rows, zero, delta = rows[live], zero[live], delta[live]
            for x in samples_at_width:
                target_delta = np.uint32((target(x) - target_zero) & mask)
                residual = target_delta * delta - (encode(rows, np.uint32(x)) - zero) * target_step
                live = residual & mask == 0
                rows, zero, delta = rows[live], zero[live], delta[live]
                if not len(rows):
                    break
            survivors.append(rows)
        candidates = np.concatenate(survivors)
        counts[width] = len(candidates)
        if not len(candidates):
            break
    return counts
