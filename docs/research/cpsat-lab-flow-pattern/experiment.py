"""Compare the exact two-window FLOW projection with the original native model."""

import argparse
import gzip
import hashlib
import json
from pathlib import Path

from cpsat_lab import compare_models, compare_proof_effort

from formulation import augment
from projection import enumerate_patterns

STUDY = Path(__file__).resolve().parents[1] / "cpsat-lab-three-round"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--root", action="store_true", help="run root-domain comparisons instead of optimization")
    args = parser.parse_args()
    raw = gzip.decompress((STUDY / "native-model.pb.gz").read_bytes())
    candidates = {name: augment(raw, name) for name in ("five", "seven", "scalar")}
    result = {
        "source_sha256": hashlib.sha256(raw).hexdigest(),
        "projection": enumerate_patterns(),
        "candidate_sha256": {name: hashlib.sha256(data).hexdigest() for name, data in candidates.items()},
    }
    if args.root:
        result["root"] = {
            name: compare_models(raw, data, project="^makespan$", stage="root", deterministic_budget=4).report
            for name, data in candidates.items()
        }
    else:
        result["optimization"] = compare_proof_effort(
            raw, candidates["seven"], random_seed=args.seed, deterministic_budget=4
        )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
