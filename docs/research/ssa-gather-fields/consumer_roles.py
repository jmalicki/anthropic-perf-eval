"""Trace the issued round-seven address family and reconcile the complete arithmetic gap."""

import argparse
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "reference-stage-gap"))
from instruction_families import SEEDS, program, sample


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("tape", type=Path)
    args = ap.parse_args()
    digest = json.loads((HERE / "relative-stored.json").read_bytes())["greedy"]["pitch-four-half-bias"]
    native = program(args.tape, digest)
    reference = json.loads((HERE.parent / "reference-stage-gap/instruction-families.json").read_bytes())["861"]
    result = []
    for seed in SEEDS:
        current = sample(native, seed)
        (other,) = [s for s in reference["samples"] if s["seed"] == seed]
        delta = current["arithmetic_lanes"] - other["arithmetic_lanes"]
        role_delta = {
            k: current["roles"].get(k, 0) - other["roles"].get(k, 0)
            for k in sorted(current["roles"].keys() | other["roles"].keys())
        }
        if sum(role_delta.values()) != delta:
            raise ValueError("unreconciled arithmetic gap")
        result.append(
            dict(
                seed=seed,
                cycles=current["cycles"],
                reference_cycles=other["cycles"],
                arithmetic_lanes=current["arithmetic_lanes"],
                reference_lanes=other["arithmetic_lanes"],
                delta=delta,
                difference_by_role=role_delta,
                address_by_round=current["address_by_round"],
                reference_address_by_round=other["address_by_round"],
                round_seven=[r for r in current["address_families"] if r["round"] == "7"],
            )
        )
    print(json.dumps(dict(native_sha256=digest, reference_sha256=reference["sha256"], samples=result), indent=2))


if __name__ == "__main__":
    main()
