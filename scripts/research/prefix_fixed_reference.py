"""Measure the round-prefix control with the donor's exact instructions and allocation."""

import json
from pathlib import Path

from scripts.kernel_lift import lift
from scripts.research.fixed_instruction_control import check_identity, solve_fixed
from scripts.research.prefix_slice import check, counts
from scripts.reschedule_kernel import greedy
from verification.memory_alias import MemLayout

CHECK_SEEDS = tuple(range(20_000, 20_064))


def verify(tape, original, result, groups, rounds):
    """Check identity and replay a returned tape on the standard round-prefix inputs."""
    bundles = result["bundles"]
    check_identity(original, bundles)
    cycles = check(tape, bundles, groups, rounds, CHECK_SEEDS)
    if cycles > result["objective"] or cycles < result["bound"]:
        raise ValueError(
            f"fixed-instruction replay used {cycles} cycles outside solver range [{result['bound']}, {result['objective']}]"
        )
    return cycles


def measure(tape, original, groups, rounds, deterministic_time, workers=4, seed=0):
    graph = lift(original, MemLayout.from_metadata(tape))
    result = solve_fixed(graph, greedy(graph, "height"), original, deterministic_time, workers=workers, seed=seed)
    if "bundles" in result:
        result.update(
            cycles=verify(tape, original, result, groups, rounds),
            issues=counts(result["bundles"]),
            replay_checked=True,
            check_seeds=[CHECK_SEEDS[0], CHECK_SEEDS[-1], len(CHECK_SEEDS)],
        )
    return result


def measure_path(tape_path, slice_path, groups, rounds, deterministic_time, workers=4, seed=0):
    tape = json.loads(Path(tape_path).read_text())
    row = json.loads(Path(slice_path).read_text())
    return measure(tape, row["original_bundles"], groups, rounds, deterministic_time, workers, seed)


def main():
    import argparse

    from scripts.research.prefix_slice import measure as measure_slice

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tape", type=Path)
    parser.add_argument("--groups", type=int, default=1)
    parser.add_argument("--rounds", type=int, nargs="+", default=[3, 4])
    parser.add_argument("--deterministic-time", type=float, default=10.0)
    args = parser.parse_args()
    tape = json.loads(args.tape.read_text())
    for rounds in args.rounds:
        row = measure_slice(tape, args.groups, rounds)
        control = measure(tape, row["original_bundles"], args.groups, rounds, args.deterministic_time)
        print(json.dumps(dict(groups=args.groups, rounds=rounds, **control)), flush=True)


if __name__ == "__main__":
    main()
