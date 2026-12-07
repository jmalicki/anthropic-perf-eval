"""Test a mask and odd-affine change of representation after two reconverging FMAs."""

import json

import z3

from problem import myhash

from scripts.research.hash_affine_families import affine_residue_counts
from scripts.study_hash_fanout import C1, C2, C3, L, M2, reconvergence, unmasked_mix


WIDTH = 11
# Choose the same residues at several high-bit offsets to expose carries.
PROBES = sorted({x + offset for x in (0, 1, 2, 3, 4, 7, 8, 13, 16, 31, 61, 123) for offset in (0, 64, 256, 512)})


def reachable_residues(width):
    """Witness each low word after the actual shift-XOR with legal first-round inputs."""
    modulus = 1 << width
    seen = {}
    for value in range(1 << 16):
        seen.setdefault(unmasked_mix(value) % modulus, value)
        if len(seen) == modulus:
            return seen
    raise ValueError("incomplete legal residue coverage")


def inverse_check(target, samples, width, limit):
    """The inverse odd decoder multiplies known target words, avoiding parameter products."""
    a, b, c, d, k, u, v = z3.BitVecs("a b c d k u v", width)
    solver = z3.SolverFor("QF_BV")
    solver.set(rlimit=limit, random_seed=0)
    solver.add(u & 1 == 1)
    for x in samples:
        solver.add(((a * x + b) ^ (c * x + d) ^ k) == u * target(x) + v)
    return str(solver.check())


def narrow_affine(left, right, shift, width):
    """Fold (a*y+b) XOR ((c*y+d)<<shift) on the demanded low width bits."""
    if not 1 <= width <= 32 or shift < width - 1:
        raise ValueError("shifted branch may affect more than the top demanded bit")
    mask = (1 << width) - 1
    return tuple((x + y * (1 << shift)) & mask for x, y in zip(left, right, strict=True))


def main():
    legal = reachable_residues(WIDTH)
    counts = affine_residue_counts("two-affines-xor-mask", reconvergence, sorted(legal), WIDTH)
    status = inverse_check(reconvergence, PROBES, WIDTH, 10_000_000)
    if counts.get(WIDTH) != 0 or status != "unsat":
        raise RuntimeError(f"incomplete exclusion: {counts=}, {status=}")

    # XOR with the top word bit equals addition by that bit. Absorb the
    # input mask's top bit into the bias of the resulting affine operation.
    width = 10
    top = 1 << (width - 1)
    slope, bias = narrow_affine((M2, C2 + C3), (M2, C2), L, width)
    input_mask = C1 % top
    bias = (bias + slope * (C1 & top)) % (2 * top)
    if any((reconvergence(x) - (slope * (x ^ input_mask) + bias)) % (2 * top) for x in range(2 * top)):
        raise ValueError("ten-bit witness failed")
    # Root zero makes the first pre-head input equal to the initial value.
    examples = [
        {"initial_value": v, "middle_low_ten": reconvergence(unmasked_mix(v)) % 1024, "branch": myhash(v) & 1}
        for v in (170, 177)
    ]
    if examples[0]["middle_low_ten"] != examples[1]["middle_low_ten"] or examples[0]["branch"] == examples[1]["branch"]:
        raise ValueError("narrowing counterexample failed")
    print(
        json.dumps(
            {
                "word_bits": 32,
                "projected_bits": WIDTH,
                "legal_residue_count": len(legal),
                "largest_first_input": max(legal.values()),
                "residue_counts": counts,
                "z3": z3.get_version_string(),
                "z3_result": status,
                "z3_rlimit": 10_000_000,
                "z3_samples": len(PROBES),
                "legal_branch_counterexample": examples,
                "ten_bit_witness": {
                    "input_xor_mask": input_mask,
                    "scale": slope,
                    "bias": bias,
                    "checked_inputs": 2 * top,
                },
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
