"""Emit the matched guard-4 controls and research-only vector-recipe compiler variants."""

import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path

from scripts.research.greedy_neighbourhood import build_one

ARMS = ("control", "recipe", "binary-only", "fma-only", "multi-scalar")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path, help="the native 883 emission-plan JSON")
    parser.add_argument("output", type=Path)
    parser.add_argument("arms", nargs="*", metavar="ARM")
    args = parser.parse_args()
    if any(arm not in ARMS for arm in args.arms):
        parser.error(f"arm must be one of {', '.join(ARMS)}")
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    plan = json.loads(args.plan.read_text())
    options = dict(plan["build_options"])
    options["transform"] = [*options["transform"], "address-cse"]
    results = {}
    for arm in args.arms or ARMS:
        if arm == "control":
            os.environ.pop("APE_EXPERIMENT_VECTOR_RECIPES", None)
        else:
            os.environ["APE_EXPERIMENT_VECTOR_RECIPES"] = arm
        row = build_one(plan, options, 16, output, arm, plan["incumbent"]["address_encoding"])
        if not (row.get("passed") and row.get("proved")):
            raise RuntimeError(f"{arm}: {row.get('error') or row.get('invalid')}")
        data = json.loads((output / f"{arm}.ssa.json").read_text())
        counts = Counter(op["engine"] for op in data["ops"])
        result = {key: row[key] for key in ("cycles", "peak_scratch", "lanes", "transform_sites", "passed", "proved")}
        result["counts"] = counts
        result["ssa_ops"] = len(data["ssa_ops"])
        slots = json.dumps(row["instrs"], separators=(",", ":"))
        result["tape_sha256"] = hashlib.sha256(slots.encode()).hexdigest()
        results[arm] = result
        print(arm, result, flush=True)
    (output / "results.json").write_text(json.dumps(results, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
