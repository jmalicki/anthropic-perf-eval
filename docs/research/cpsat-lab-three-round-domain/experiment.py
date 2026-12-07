"""Compare domain-only closure of the native makespan-53 cutoff."""

from __future__ import annotations

import argparse
import gzip
from hashlib import sha256
import json
from pathlib import Path
import re
import sys

from cpsat_lab import compare_proof_effort
from ortools.sat import cp_model_pb2 as pb

from scripts.research.temporal_domain_closure import temporal_bounds

SOURCE = Path(__file__).resolve().parents[1] / "cpsat-lab-three-round"
SOURCE_SHA = "fcbf5951f3ed721bade7d1a87326ff0f8c95ccbf9fefdb123a0da33dbd24ba34"
CAP = 53
CLOCK = re.compile(
    r"(?:c\d+|alu_c\d+_\d+|shifted_dest_start_\d+|completion_c\d+|"
    r"fma_cycle_\d+|cse_sub_end_\d+|max_cycle|makespan)"
)
sys.path.insert(0, str(SOURCE))
from ternary import add_mode_precedences  # noqa: E402


def intersect(domain, lo, hi):
    """Keep the source holes while intersecting the exact integer hull."""
    return tuple(
        value
        for a, b in zip(domain[::2], domain[1::2], strict=True)
        if (start := max(a, lo)) <= (stop := min(b, hi))
        for value in (start, stop)
    )


def cutoff(model, makespan):
    model.ClearField("solution_hint")
    row = model.constraints.add(name="target_makespan_at_most_53").linear
    row.vars.append(makespan)
    row.coeffs.append(1)
    row.domain.extend([-(1 << 63), CAP])


def project(capped, lower, upper):
    result = pb.CpModelProto()
    result.CopyFrom(capped)
    edited = set()
    endpoints = 0
    for i, variable in enumerate(result.variables):
        domain = tuple(variable.domain)
        revised = intersect(domain, lower[i], upper[i])
        if not revised:
            raise ValueError(f"temporal intersection empties {variable.name}")
        if revised == domain or not CLOCK.fullmatch(variable.name):
            continue
        variable.domain[:] = revised
        edited.add(variable.name)
        endpoints += (revised[0] > domain[0]) + (revised[-1] < domain[-1])
    return result, {"clock_domains_edited": len(edited), "clock_endpoints_trimmed": endpoints}


def models():
    raw = gzip.decompress((SOURCE / "native-model.pb.gz").read_bytes())
    if sha256(raw).hexdigest() != SOURCE_SHA:
        raise ValueError("native source archive differs")
    original = pb.CpModelProto.FromString(raw)
    (makespan,) = original.objective.vars
    if list(original.objective.coeffs) != [1] or original.variables[makespan].name != "makespan":
        raise ValueError("expected the makespan objective")
    before_lo, before_hi, before_edges = temporal_bounds(original, (makespan, CAP))
    augmented = pb.CpModelProto.FromString(raw)
    rows = add_mode_precedences(augmented)
    after_lo, after_hi, after_edges = temporal_bounds(augmented, (makespan, CAP))

    # The uncapped complete hint above supplies a shortest-path potential.
    # The proof arms use the same capped, hint-free, original constraint list.
    cutoff(original, makespan)
    rows_only = pb.CpModelProto.FromString(original.SerializeToString(deterministic=True))
    add_mode_precedences(rows_only)
    plain, plain_stats = project(original, before_lo, before_hi)
    implied, implied_stats = project(original, after_lo, after_hi)
    digest = lambda model: sha256(model.SerializeToString(deterministic=True)).hexdigest()
    narrowed = [
        (a.name, tuple(a.domain), tuple(b.domain))
        for a, b in zip(plain.variables, implied.variables, strict=True)
        if a.domain != b.domain
    ]
    return (
        plain,
        implied,
        {
            "source_sha256": SOURCE_SHA,
            "horizon": CAP,
            "hints_cleared": True,
            "constraints_in_each_proof_arm": len(original.constraints),
            "raw_cutoff_sha256": digest(original),
            "rows_only_cutoff_sha256": digest(rows_only),
            "added_rows_in_closure_only": rows,
            "original_lags": plain_stats | {"edges": before_edges},
            "implied_lags": implied_stats | {"edges": after_edges},
            "extra_clock_domains_edited": len(narrowed),
            "examples": narrowed[:8],
        },
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--budget", type=float, default=4)
    parser.add_argument("--seeds", type=int, nargs="+", default=[0, 1, 2, 3])
    args = parser.parse_args()
    baseline, candidate, preparation = models()
    print(json.dumps({"preparation": preparation}), flush=True)
    for seed in args.seeds:
        paired = compare_proof_effort(baseline, candidate, deterministic_budget=args.budget, random_seed=seed)
        print(json.dumps({"seed": seed, "paired": paired}), flush=True)


if __name__ == "__main__":
    main()
