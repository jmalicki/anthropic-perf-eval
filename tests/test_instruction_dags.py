from collections import Counter
from itertools import product

from scripts.instruction_ledger_examples import OPERATIONS
from scripts.research.hash_small_dags import odd_affine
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
    result = search_constants(ledger, program, **args, decode=odd_affine)
    assert result.status == "proved"
    assert result.constants == {"$decode_scale": 3, "$decode_bias": 4}
    even = task(lambda x: 2 * x)
    assert search_constants(even, program, **args, decode=odd_affine).status == "excluded"
