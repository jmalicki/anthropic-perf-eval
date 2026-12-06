"""Identify which resource windows can rule out a shorter pointer selection."""

from collections import Counter
import json

from compare import Continuation, compile_arm, issue_windows, path_windows, precedences, problem
from paired import Permuted, allow_ordered_stores, placements


def floors(program):
    edges = [precedences(program, i) for i in range(len(program.ops))]
    engines = [op.engine for op in program.ops]
    counts = Counter(engines)
    caps = problem.SLOT_LIMITS
    port = max((n + caps[e] - 1) // caps[e] for e, n in counts.items())
    path = path_windows(edges)[2]
    h, tails, resources = issue_windows(edges, engines, caps)
    strongest = max(a + b + 1 for a, b in zip(h, tails, strict=True))
    return dict(
        path=path, port=port, both=max(path, port), end_window=resources, window=max(strongest, resources, port)
    )


def main():
    for case_name, case in (
        ("affine", Continuation(2104, 400, 8, 8, 4)),
        ("permuted", Permuted(2112, 512, 7, 8, 5)),
        ("permuted-early-field", Permuted(2112, 512, 7, 8, 5, transposed_fields=True)),
    ):
        for paid in (False, True):
            variants = [
                (name, name, ()) for name in ("registers", "hybrid", "scalar-select", "bank-first", "bank", "wide-bank")
            ]
            if case_name == "affine":
                variants.append(("arithmetic", "arithmetic", ()))
            variants += [("paired-" + "-".join(map(str, lanes)), "paired-bank", lanes) for lanes in placements()]
            rows = {}
            for name, mode, lanes in variants:
                p, _, _ = compile_arm(case, mode, paid=paid, wide_lanes=lanes)
                allow_ordered_stores(p)
                rows[name] = floors(p)
            print(json.dumps(dict(case=case_name, charged=paid, variants=rows)))


if __name__ == "__main__":
    main()
