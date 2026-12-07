"""Check how many shallow words fit one load in the holes of four periodic records."""

import argparse
import json
from pathlib import Path

import z3


def check(shallow_words, load_width):
    # Use word coordinates within one tile. Reversing the rank order preserves
    # the same occupied words. The first load's origin is absorbed into its
    # three field positions, so the model admits even unaligned record loads.
    solver = z3.Solver()
    columns = [z3.Int(f"field_{i}") for i in range(3)]
    shallow = [z3.Int(f"shallow_{i}") for i in range(shallow_words)]
    window = z3.Int("window")
    occupied = [field + 4 * row for row in range(4) for field in columns]
    words = occupied + shallow
    solver.add(*(term >= 0 for term in words), *(term < 16 for term in words), z3.Distinct(*words))
    solver.add(*(z3.And(window <= address, address < window + load_width) for address in shallow))
    # Field roles are interchangeable for this feasibility question.
    for family in (columns, shallow):
        solver.add(*(a < b for a, b in zip(family, family[1:])))
    status = solver.check()
    if status == z3.unknown:
        raise ValueError(solver.reason_unknown())
    return str(status)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    cases = {}
    for n, width, expect in ((3, 8, "unsat"), (3, 9, "sat"), (2, 8, "sat")):
        actual = check(n, width)
        if actual != expect:
            raise ValueError((n, width, actual))
        cases[f"{n}_words_in_{width}"] = actual
    args.output.write_text(json.dumps(cases, indent=2) + "\n")
