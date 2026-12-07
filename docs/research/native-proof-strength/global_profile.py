"""Compare root deductions from the original and globally strengthened native models."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

from cpsat_lab import compare_models
from endpoint import read_model, require


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("construction", type=Path)
    parser.add_argument("--budget", type=float, default=2)
    args = parser.parse_args()
    original = read_model(args.source)
    candidate = args.candidate.read_bytes()
    with args.construction.open() as data:
        proof = json.loads(data.readline())
    require(
        sha256(original).hexdigest() == proof["source_sha256"]
        and sha256(candidate).hexdigest() == proof["candidate_sha256"],
        "digest mismatch",
    )
    settings = dict(stage="root", deterministic_budget=args.budget, project=["^makespan$", "^total_shifted_ops$"])
    for bounds in ({}, {"makespan": 882}):
        result = compare_models(original, candidate, upper=bounds, **settings)
        print(json.dumps(result.report), flush=True)


if __name__ == "__main__":
    main()
