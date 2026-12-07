"""Measure how proved drain exclusions change native scheduling domains under a cutoff."""

import argparse
import gzip
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

from cpsat_lab import compare_models
from ortools.sat import cp_model_pb2


def run(proof, horizon, stage, budget):
    raw = gzip.decompress((proof / "native-control.pb.gz").read_bytes())
    digest = hashlib.sha256(raw).hexdigest()
    checked = subprocess.run(
        [sys.executable, str(proof / "drain.py"), "-", "--horizon", str(horizon)],
        check=True,
        input=raw,
        stdout=subprocess.PIPE,
    )
    drain = json.loads(checked.stdout)
    if (drain["source_sha256"], drain["horizon"]) != (digest, horizon):
        raise ValueError("drain source or horizon mismatch")

    base = cp_model_pb2.CpModelProto.FromString(raw)
    if base.HasField("floating_point_objective") or base.objective.domain:
        raise ValueError("unexpected objective")
    strengthened = cp_model_pb2.CpModelProto()
    strengthened.CopyFrom(base)
    exclusions = drain["conditional_exclusions"]
    names = []
    for evidence in exclusions:
        index, name = evidence["clock"], evidence["variable"]
        if base.variables[index].name != name or not re.fullmatch(r"c\d+", name):
            raise ValueError("proof clock mismatch")
        if evidence["reason"] != "conditional resource energy" or evidence["required"] <= evidence["available"]:
            raise ValueError("expected a strict conditional overload")
        row = strengthened.constraints.add().linear
        row.vars.append(index)
        row.coeffs.append(1)
        row.domain.extend([-(1 << 63), evidence["assumed_release"] - 1])
        names.append(name)
    if not names or len(names) != len(set(names)):
        raise ValueError("expected distinct drain exclusions")
    targets = "(?:" + "|".join(map(re.escape, names)) + ")"
    comparison = compare_models(
        raw,
        strengthened,
        upper={"makespan": horizon},
        project=[targets, f"(?!{targets}$)c[0-9]+", "alu_c[0-9]+_[0-9]+", "shift_[0-9]+", "makespan"],
        stage=stage,
        deterministic_budget=budget,
        retain_domains=True,
    )
    result = comparison.report
    result["proof"] = {"source_sha256": digest, "exclusions": exclusions}
    result["boundary_domains"] = {
        label: data["reported_domains"].get(targets, {}) for label, data in comparison.domains.items()
    }
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("proof", type=Path, help="native-proof-strength directory from PR 522")
    parser.add_argument("--horizon", type=int, choices=[881, 882], default=882)
    parser.add_argument("--stage", choices=["presolve", "root"], default="presolve")
    parser.add_argument("--budget", type=float, default=8)
    args = parser.parse_args()
    print(json.dumps(run(args.proof, args.horizon, args.stage, args.budget), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
