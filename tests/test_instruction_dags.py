from collections import Counter
from itertools import product

from scripts.instruction_ledger_examples import OPERATIONS
from scripts.research.hash_affine_families import affine_family, affine_residue_counts
from scripts.research.hash_small_dags import affine_decoder, odd_affine_match
from verification.instruction_dags import live_programs, search_constants
from verification.instruction_ledger import Ledger, Program


def task(target, width=8, samples=((0,), (1,))):
    return Ledger("word", width, ("x",), "word output", "exact word", target, OPERATIONS, samples)


def test_live_shapes_include_shared_values_both_affine_literals_and_independent_branches():
    ledger = task(lambda x: x)
    seen = list(live_programs(ledger, 3, commutative_first_pair=tuple(OPERATIONS)))
    assert len(seen) == len(set(seen)) == 5832
    assert all(row.output == "@2" for row in seen)
    assert (
        Program(
            (
                ("multiply_add", "x", "$0_1", "$0_2"),
                ("multiply_add", "x", "$1_1", "$1_2"),
                ("^", "@0", "@1"),
            ),
            "@2",
        )
        in seen
    )
    assert (
        Program(
            (("^", "x", "$0_1"), ("+", "x", "@0"), ("multiply_add", "@0", "@1", "@1")),
            "@2",
        )
        in seen
    )


def test_independent_two_step_topology_count_without_operand_symmetry():
    ledger = task(lambda x: x)
    first_counts = Counter(op.arity for op in OPERATIONS.values())
    # Final operands are from input, previous def and free literal. Count all
    # tuples with any actual use of the previous result.
    upper = sum((2**arity - 1) * count for arity, count in first_counts.items())
    upper *= sum((3**arity - 2**arity) * count for arity, count in first_counts.items())
    rows = list(live_programs(ledger, 2))
    assert len(rows) == upper
    for atoms in product(("x", "$0_0"), repeat=2):
        if "x" in atoms:
            operands = tuple(f"$0_{i}" if value.startswith("$") else value for i, value in enumerate(atoms))
            assert any(row.steps[0] == ("^", *operands) for row in rows)


def test_cegis_open_excluded_projected_and_proved_are_distinct():
    # x and x*x agree on the initial examples but disagree at full width.
    ledger = task(lambda x: x * x)
    passthrough = Program((), "x")
    args = {"rlimit": 50_000, "bits": 8}
    first = search_constants(ledger, passthrough, **args, iterations=1)
    assert first.status == "open"
    assert first.samples[:2] == ((0,), (1,))
    ((bad,),) = first.samples[2:]
    assert (bad - bad * bad) % 256
    assert search_constants(ledger, passthrough, **args, iterations=2).status == "excluded"
    assert search_constants(ledger, passthrough, rlimit=50_000, bits=1, iterations=2).status == "projected"
    assert search_constants(ledger, passthrough, rlimit=1, bits=8, iterations=1).status == "open"

    square = Program((("multiply_add", "x", "x", "$bias"),), "@0")
    solved = search_constants(ledger, square, **args, iterations=2)
    assert solved.status == "proved"
    assert solved.constants == {"$bias": 0}


def test_decoder_proves_invertible_encoding_instead_of_exact_output():
    ledger = task(lambda x: 3 * x + 4)
    program = Program((), "x")
    args = {"rlimit": 50_000, "bits": 8, "iterations": 4}
    assert search_constants(ledger, program, **args).status == "excluded"
    result = search_constants(ledger, program, **args, matches=odd_affine_match)
    assert result.status == "proved"
    assert affine_decoder(ledger, program, 8, result.constants) == {"scale": 3, "bias": 4}
    even = Program((("+", "x", "x"),), "@0")
    assert search_constants(ledger, even, **args, matches=odd_affine_match).status == "excluded"


def test_affine_family_classification_accounts_for_every_live_argument():
    prefix = (("^", "x", "$k"), ("multiply_add", "@0", "$a", "$b"))
    assert affine_family(Program((*prefix, ("^", "@1", "$r")), "@2")) == "mask-affine-mask"
    assert affine_family(Program((*prefix, ("^", "x", "@1")), "@2")) is None
    prefix = (("^", "x", "$k"), ("^", "@0", "$r"))
    assert affine_family(Program((*prefix, ("multiply_add", "@0", "$a", "@1")), "@2")) == "bit-separable"
    assert affine_family(Program((*prefix, ("multiply_add", "@0", "@1", "x")), "@2")) is None


def test_mask_affine_mask_residue_quotient_matches_unrestricted_enumeration():
    bits = 3
    words = tuple(range(1 << bits))
    modulus = len(words)
    target = lambda x: 3 * ((5 * (x ^ 3) + 2) ^ 7) + 4
    wanted = tuple(target(x) - target(0) for x in words)
    unrestricted = 0
    for a, b, k, r in product(words, repeat=4):
        encoded = tuple((a * (x ^ k) + b) ^ r for x in words)
        step = encoded[1] - encoded[0]
        if step & 1 and all(
            (delta * step - (value - encoded[0]) * wanted[1]) % modulus == 0
            for value, delta in zip(encoded, wanted, strict=True)
        ):
            unrestricted += 1
    counts = affine_residue_counts("mask-affine-mask", target, words, bits)
    # Four independent top bits and the two mask complement symmetries.
    assert counts[bits] * 64 == unrestricted
    assert counts[bits] > 0


def test_two_affines_xor_mask_lift_matches_unrestricted_coefficients():
    bits = 3
    modulus = 1 << bits
    words = range(modulus)
    target = lambda x: 5 * (((2 * x + 1) ^ (3 * x + 7)) ^ 3) + 4
    wanted = [target(x) - target(0) for x in words]
    unrestricted = 0
    for a, b, c, d, k in product(words, repeat=5):
        encoded = [((a * x + b) ^ (c * x + d)) ^ k for x in words]
        step = encoded[1] - encoded[0]
        if step & 1 and all(
            ((g - encoded[0]) * wanted[1] - f * step) % modulus == 0 for g, f in zip(encoded, wanted, strict=True)
        ):
            unrestricted += 1
    counts = affine_residue_counts("two-affines-xor-mask", target, words, bits)
    # Slope swap, three independent complements, and five independent top bits.
    assert counts[bits] * (2 * 8 * 32) == unrestricted > 0


def test_narrow_affine_matches_symbolic_words_for_the_top_demanded_bit():
    import z3
    from scripts.research.hash_masked_fanout import narrow_affine

    for width in (1, 2, 10, 32):
        # First prove XOR equals addition for arbitrary words at this shift.
        # Then check the affine coefficients by polynomial normalization in
        # the same word ring. Splitting the obligations avoids a SAT search
        # over products of unrelated symbolic coefficients.
        u, q, x, a, b, c, d = z3.BitVecs("u q x a b c d", width)
        shift = width - 1
        solver = z3.SolverFor("QF_BV")
        solver.set(rlimit=100000)
        solver.add((u ^ (q << shift)) != u + (q << shift))
        assert solver.check() == z3.unsat
        slope, bias = narrow_affine((a, b), (c, d), shift, width)
        combined = (a * x + b) + (1 << shift) * (c * x + d)
        assert z3.is_true(z3.simplify(combined == slope * x + bias, som=True, mul2concat=False))
