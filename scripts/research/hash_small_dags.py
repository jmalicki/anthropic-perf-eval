"""Search the smaller live DAGs in the bounded hash instruction ledger."""

import argparse
from collections import Counter
from dataclasses import asdict
import json
from pathlib import Path

import z3

from scripts.instruction_ledger_examples import OPERATIONS
from scripts.research.hash_suffix_certificate import polynomial_obstruction
from scripts.study_hash_fanout import C1, reconvergence
from verification.instruction_dags import DagResult, live_programs, search_constants
from verification.instruction_ledger import Ledger, Program
from verification.rewrites import merged_stage_constants

SAMPLES = tuple(
    (x,)
    for x in (
        0,
        1,
        2,
        3,
        4,
        5,
        6,
        7,
        8,
        9,
        10,
        15,
        16,
        31,
        32,
        63,
        64,
        127,
        128,
        255,
        256,
        511,
        512,
        767,
        1023,
        1024,
        1536,
        2047,
    )
)


def odd_affine(value, parameter):
    """Let the next affine consumer absorb this odd, invertible decoder."""
    scale, bias = parameter("$decode_scale"), parameter("$decode_bias")
    return scale * value + bias, scale & 1 == 1


def hash_ledger(input_form):
    target = reconvergence if input_form == "unmasked" else lambda x: reconvergence(x ^ C1)
    return Ledger(
        "hash fanout",
        32,
        ("x",),
        "exact reconvergence",
        "following affine hash stage",
        target,
        OPERATIONS,
        SAMPLES,
    )


def existing_witness(input_form):
    steps: list[tuple] = [("^", "x", C1)] if input_form == "unmasked" else []
    left, right = len(steps), len(steps) + 1
    word = "@0" if steps else "x"
    constants = merged_stage_constants(2)
    if constants is None:
        raise ValueError("expected consecutive add/shift and XOR/shift hash stages")
    left_scale, left_bias, right_scale, right_bias = constants
    steps.extend(
        (
            ("multiply_add", word, left_scale, left_bias),
            ("multiply_add", word, right_scale, right_bias),
            ("^", f"@{left}", f"@{right}"),
        )
    )
    return Program(tuple(steps), f"@{len(steps) - 1}")


def cases(ledger, output_form, lengths, *, passes, iterations):
    decoder = odd_affine if output_form == "affine" else None
    # These instructions and the optional decoder commute with truncation.
    # Addition and FMA (and the decoder) compose into an integer polynomial.
    bits = min(bits for bits, _ in passes)
    finite_difference = polynomial_obstruction([ledger.target(x) for x in range(64)], bits)
    for length in lengths:
        records = []
        for program in live_programs(ledger, length, commutative_first_pair=tuple(OPERATIONS)):
            attempted_queries = 0
            attempted_resources = []
            if finite_difference and all(step[0] != "^" for step in program.steps):
                order, start, difference = finite_difference
                result = DagResult(
                    "excluded",
                    f"order-{order} finite difference = {difference} modulo 2^{bits}, but {order}! divides it",
                    tuple((x,) for x in range(start, start + order + 1)),
                    0,
                )
                checked_width = bits
            else:
                previous_samples = ledger.samples
                for checked_width, rlimit in passes:
                    result = search_constants(
                        ledger,
                        program,
                        bits=checked_width,
                        rlimit=rlimit,
                        iterations=iterations,
                        samples=previous_samples,
                        decode=decoder,
                    )
                    attempted_queries += result.queries
                    attempted_resources.append([checked_width, rlimit])
                    if result.status in {"excluded", "proved"}:
                        break
                    # Keep the declared examples even if they projected to the same
                    # row at a narrow width. Add the learned concrete counterexamples.
                    previous_samples = (*previous_samples, *result.samples)
            records.append(
                {
                    "steps": program.steps,
                    "output": program.output,
                    "checked_bits": checked_width,
                    **asdict(result),
                    "attempted_queries": attempted_queries,
                    "passes": attempted_resources,
                }
            )
        yield length, records


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", choices=("unmasked", "masked"), default="unmasked")
    parser.add_argument("--output-form", choices=("exact", "affine"), default="exact")
    parser.add_argument("--lengths", nargs="+", type=int, default=[0, 1, 2, 3])
    parser.add_argument("--widths", nargs="+", type=int, default=[11])
    parser.add_argument("--rlimit", type=int, default=10_000)
    parser.add_argument("--refine-rlimits", nargs="+", type=int, default=[])
    parser.add_argument("--full-rlimit", type=int, help="verify or search survivors using full 32-bit words")
    parser.add_argument("--iterations", type=int, default=4)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if any(not 0 <= n <= 3 for n in args.lengths):
        parser.error("the study scans lengths zero through three")
    if args.widths != sorted(set(args.widths)) or any(not 1 <= width <= 32 for width in args.widths):
        parser.error("widths must be strictly increasing and within [1, 32]")
    if args.iterations <= 0 or any(limit <= 0 for limit in (args.rlimit, *args.refine_rlimits)):
        parser.error("resource and iteration limits must be positive")

    passes = [(bits, args.rlimit) for bits in args.widths]
    passes.extend((args.widths[-1], limit) for limit in args.refine_rlimits)
    if args.full_rlimit is not None:
        if args.full_rlimit <= 0:
            parser.error("full-width resource limit must be positive")
        passes.append((32, args.full_rlimit))

    ledger = hash_ledger(args.input)
    witness = existing_witness(args.input)
    witness_check = search_constants(ledger, witness, bits=32, rlimit=args.rlimit, iterations=args.iterations)
    result = {
        "solver": "Z3 " + z3.get_version_string(),
        "input": args.input,
        "output_form": args.output_form,
        "passes": passes,
        "max_cegis_iterations_per_pass": args.iterations,
        "witness": {"steps": witness.steps, "output": witness.output, **asdict(witness_check)},
        "certified_minimum": None,
        "by_length": {},
    }
    for length, records in cases(
        ledger,
        args.output_form,
        args.lengths,
        passes=passes,
        iterations=args.iterations,
    ):
        counts = Counter(row["status"] for row in records)
        result["by_length"][length] = {"counts": counts, "records": records}
        if witness_check.status == "proved" and all(
            n in result["by_length"] and set(result["by_length"][n]["counts"]) == {"excluded"}
            for n in range(len(witness.steps))
        ):
            result["certified_minimum"] = len(witness.steps)
        temporary = args.out.with_name(args.out.name + ".partial")
        temporary.write_text(json.dumps(result, separators=(",", ":")) + "\n")
        temporary.replace(args.out)
        print(f"{length} steps  {dict(counts)}", flush=True)


if __name__ == "__main__":
    main()
