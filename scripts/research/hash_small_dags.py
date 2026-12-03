"""Search the smaller live DAGs in the bounded hash instruction ledger."""

import argparse
from collections import Counter
from dataclasses import asdict
import json
from pathlib import Path
from tempfile import NamedTemporaryFile

import z3

from scripts.instruction_ledger_examples import OPERATIONS
from scripts.research.hash_affine_families import affine_family, affine_residue_counts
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


def odd_affine_match(candidate, target, inputs):
    """Eliminate the odd affine decoder using two opposite-parity anchors."""
    bits = inputs["x"].size()
    zero, one = (z3.BitVecVal(x, bits) for x in (0, 1))
    target_zero = target(zero)
    target_delta = z3.simplify(target(one) - target_zero)
    if not z3.is_true(z3.simplify(target_delta & 1 == 1)):
        raise ValueError("target anchor difference needs to be odd")
    candidate_zero = candidate({"x": zero})
    candidate_delta = candidate({"x": one}) - candidate_zero
    return z3.And(
        candidate_delta & 1 == 1,
        (target(inputs["x"]) - target_zero) * candidate_delta == (candidate(inputs) - candidate_zero) * target_delta,
    )


def affine_decoder(ledger, program, bits, constants):
    modulus = 1 << bits
    values = {name: z3.BitVecVal(x, bits) for name, x in constants.items()}
    g0, g1 = (
        z3.simplify(program.run(ledger.ops, {"x": z3.BitVecVal(x, bits)}, bits, values)).as_long() for x in (0, 1)
    )
    f0, f1 = (ledger.target(x) for x in (0, 1))
    scale = (f1 - f0) * pow((g1 - g0) % modulus, -1, modulus) % modulus
    return {"scale": scale, "bias": (f0 - scale * g0) % modulus}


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


def affine_exclusion(ledger, program, family_counts):
    family = affine_family(program)
    if family is None:
        return None
    if family == "bit-separable":
        # Each bit contributes independently. An affine decoder preserves the
        # resulting vanishing mixed difference.
        f0, f1, f2, f3 = (ledger.target(x) for x in range(4))
        mixed_difference = (f3 - f2 - f1 + f0) & 2047
        if mixed_difference:
            return {"family": family, "bits": 11, "mixed_difference": mixed_difference}
        return None
    if family not in family_counts:
        family_counts[family] = affine_residue_counts(family, ledger.target, tuple(x for (x,) in SAMPLES), 11)
    counts = family_counts[family]
    if not next(reversed(counts.values())):
        return {"family": family, "counts": counts}
    return None


def cases(ledger, output_form, lengths, *, passes, iterations, check_residues=True):
    matches = odd_affine_match if output_form == "affine" else None
    # These instructions and the optional decoder commute with truncation.
    # Addition and FMA (and the decoder) compose into an integer polynomial.
    bits = min(bits for bits, _ in passes)
    finite_difference = polynomial_obstruction([ledger.target(x) for x in range(64)], bits)
    family_counts = {}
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
                        matches=matches,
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
            if matches is not None and check_residues and result.status == "open" and checked_width >= 11:
                exclusion = affine_exclusion(ledger, program, family_counts)
                if exclusion is not None:
                    records[-1].update(
                        status="excluded",
                        reason="exact affine-family exclusion",
                        z3_reason=result.reason,
                        exclusion=exclusion,
                    )
            if matches is not None and result.status in {"projected", "proved"}:
                records[-1]["decoder"] = affine_decoder(ledger, program, checked_width, result.constants)
        yield length, records


def write_report(path, report):
    with NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as temporary:
        staging = Path(temporary.name)
        try:
            json.dump(report, temporary, separators=(",", ":"))
            temporary.write("\n")
            temporary.close()
            staging.replace(path)
        finally:
            staging.unlink(missing_ok=True)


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
    parser.add_argument("--no-affine-residue-check", action="store_true")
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
        "check_affine_residues": not args.no_affine_residue_check,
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
        check_residues=not args.no_affine_residue_check,
    ):
        counts = Counter(row["status"] for row in records)
        result["by_length"][length] = {"counts": counts, "records": records}
        if witness_check.status == "proved" and all(
            n in result["by_length"] and set(result["by_length"][n]["counts"]) == {"excluded"}
            for n in range(len(witness.steps))
        ):
            result["certified_minimum"] = len(witness.steps)
        write_report(args.out, result)
        print(f"{length} steps  {dict(counts)}", flush=True)


if __name__ == "__main__":
    main()
