"""Compare redundant two-hop precedences on a native reduced-kernel CP-SAT export."""

import argparse
from collections import defaultdict
import gzip
import hashlib
import json
from pathlib import Path

from ortools.sat import cp_model_pb2
from cpsat_lab import compare_models

MAX = (1 << 63) - 1


def add_two_hop(proto):
    """Add exactly implied c_b >= c_a + 2 rows from pairs of unconditional unit RAW rows."""
    edges = set()
    for row in proto.constraints:
        if not row.name.startswith("prec_raw_") or row.enforcement_literal:
            continue
        terms = list(zip(row.linear.vars, row.linear.coeffs, strict=True))
        if len(terms) != 2 or list(row.linear.domain) != [1, MAX]:
            continue
        mapping = {coefficient: index for index, coefficient in terms}
        if set(mapping) == {-1, 1} and all(
            proto.variables[i].name.startswith("c") and proto.variables[i].name[1:].isdigit() for i, _ in terms
        ):
            edges.add((mapping[-1], mapping[1]))
    incoming, outgoing = defaultdict(set), defaultdict(set)
    for a, b in edges:
        incoming[b].add(a)
        outgoing[a].add(b)
    witnesses = {}
    for middle in sorted(outgoing):
        for first in sorted(incoming[middle]):
            for last in sorted(outgoing[middle]):
                if first != last and (first, last) not in edges:
                    witnesses.setdefault((first, last), middle)
    for (first, last), middle in sorted(witnesses.items()):
        row = proto.constraints.add()
        row.name = f"lab_two_hop_{first}_{middle}_{last}"
        row.linear.vars.extend([last, first])
        row.linear.coeffs.extend([1, -1])
        row.linear.domain.extend([2, MAX])
    return edges, witnesses


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("model", type=Path)
    ap.add_argument("output", type=Path)
    ap.add_argument("--target", type=int, default=133)
    ap.add_argument("--budget", type=float, default=4)
    args = ap.parse_args()
    compressed = args.model.read_bytes()
    raw = gzip.decompress(compressed) if args.model.suffix == ".gz" else compressed
    candidate = cp_model_pb2.CpModelProto.FromString(raw)
    edges, witnesses = add_two_hop(candidate)
    candidate_bytes = candidate.SerializeToString(deterministic=True)
    try:
        args.output.mkdir()
    except OSError as exc:
        ap.error(f"output must be a new directory with an existing parent: {exc}")
    with (args.output / "candidate.pb").open("xb") as stream:
        stream.write(candidate_bytes)
    first, last = next(iter(sorted(witnesses)))
    middle = witnesses[first, last]
    result = compare_models(
        raw,
        candidate_bytes,
        project=[r"c[0-9]+", "makespan"],
        upper={"makespan": args.target},
        stage="root",
        deterministic_budget=args.budget,
        retain_domains=True,
    )
    result.write_details(args.output / "domains.json.gz")
    report = {
        "baseline_sha256": hashlib.sha256(raw).hexdigest(),
        "candidate_sha256": hashlib.sha256(candidate_bytes).hexdigest(),
        "unconditional_unit_raw_edges": len(edges),
        "added_two_hop_rows": len(witnesses),
        "example": [candidate.variables[i].name for i in (first, middle, last)],
        "lab": result.report,
    }
    with (args.output / "profile.json").open("x", encoding="utf-8") as stream:
        stream.write(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report), flush=True)


if __name__ == "__main__":
    main()
