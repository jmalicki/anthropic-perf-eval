"""Test a store-clock consequence of the H882 prefix and drain capacity certificate."""

import argparse
import gzip
import hashlib
import json
from pathlib import Path
import subprocess
import sys

from cpsat_lab import compare_models
from ortools.sat import cp_model_pb2

MIN, MAX = -(1 << 63), (1 << 63) - 1


def threshold(proto, clock, tick):
    literal = len(proto.variables)
    proto.variables.add(name=f"store_ge_{tick}_{clock}").domain.extend([0, 1])
    for guard, bounds in ((literal, [tick, MAX]), (~literal, [MIN, tick - 1])):
        row = proto.constraints.add()
        row.enforcement_literal.append(guard)
        row.linear.vars.append(clock)
        row.linear.coeffs.append(1)
        row.linear.domain.extend(bounds)
    return literal


def run(proof, budget, bad_store=False):
    horizon, width = 882, 3
    raw = gzip.decompress((proof / "native-control.pb.gz").read_bytes())
    digest = hashlib.sha256(raw).hexdigest()
    proc = subprocess.run(
        [sys.executable, str(proof / "study.py"), "-", "--horizon", str(horizon), "--width", str(width)],
        input=raw,
        stdout=subprocess.PIPE,
        check=True,
    )
    cert = json.loads(proc.stdout)
    head, drain, endpoint = cert["prefix"][-1], cert["drain"], cert["endpoint"]
    if any(row["source_sha256"] != digest for row in (head, drain, endpoint)):
        raise ValueError("certificate source mismatch")
    ticks = [horizon - 2, horizon - 1]
    credit = [max(map(int, drain["store_clock_limits"][str(t)]["owner_credit_histogram"])) for t in ticks]
    required = endpoint["required_arithmetic_lanes"] - head["upper"]
    residual = required - (horizon - width - 3) * endpoint["weighted_lanes_per_tick"]
    if (head["width"], drain["interval"], credit, residual) != (width, [879, 882], [8, 24], 11):
        raise ValueError("unexpected source certificate")

    base = cp_model_pb2.CpModelProto.FromString(raw)
    if base.HasField("floating_point_objective") or base.objective.domain:
        raise ValueError("cannot drop a constrained or floating objective in the feasibility probe")
    (store,) = [row.cumulative for row in base.constraints if row.name == "cumul_store"]
    clocks = sorted(base.constraints[i].interval.start.vars[0] for i in store.intervals)
    if len(set(clocks)) != len(clocks) or len(clocks) != drain["mandatory_store_intervals"]:
        raise ValueError("unexpected store clocks")
    names = [base.variables[i].name for i in clocks]
    if len(set(names)) != len(names) or any(not name for name in names):
        raise ValueError("store clocks must have distinct names")
    terms, coeffs = [], []
    for clock in clocks:
        terms.extend(threshold(base, clock, tick) for tick in ticks)
        coeffs.extend([credit[0], credit[1] - credit[0]])
    candidate = cp_model_pb2.CpModelProto()
    candidate.CopyFrom(base)
    row = candidate.constraints.add(name="minimum_store_credit_in_last_two_ticks").linear
    row.vars.extend(terms)
    row.coeffs.extend(coeffs)
    row.domain.extend([residual, MAX])

    # This explicit common probe leaves two stores eligible for tick 880
    # and keeps tick 881 empty. Selection is by original variable order.
    upper = {name: ticks[0] - 1 for name in names}
    upper.update({name: ticks[0] for name in names[-2:]})
    upper["makespan"] = horizon
    selected = "(?:" + "|".join(names[-2:]) + ")"
    evidence = dict(source_sha256=digest, residual=residual, store_count=len(names), credit=credit)
    if bad_store:
        from cpsat_lab.proof import compare_proof_effort

        for arm in (base, candidate):
            arm.ClearField("objective")
            arm.ClearField("solution_hint")
            indices = {v.name: i for i, v in enumerate(arm.variables)}
            for name, limit in upper.items():
                constraint = arm.constraints.add().linear
                constraint.vars.append(indices[name])
                constraint.coeffs.append(1)
                constraint.domain.extend([MIN, limit])
            bad = arm.constraints.add().linear
            bad.vars.append(clocks[-2])
            bad.coeffs.append(1)
            bad.domain.extend([ticks[0] - 1, ticks[0] - 1])
        return {
            "proof": evidence,
            "bad_value": {names[-2]: ticks[0] - 1},
            "upper": upper,
            "paired": compare_proof_effort(base, candidate, deterministic_budget=budget),
        }
    comparison = compare_models(
        base,
        candidate,
        project=[selected, "c[0-9]+", "alu_c[0-9]+_[0-9]+", "shift_[0-9]+", "makespan"],
        upper=upper,
        stage="presolve",
        deterministic_budget=budget,
        retain_domains=True,
    )
    result = comparison.report
    result["proof"] = evidence
    result["store_domains"] = {
        label: data["reported_domains"].get(selected, {}) for label, data in comparison.domains.items()
    }
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("proof", type=Path)
    parser.add_argument("--budget", type=float, default=8)
    parser.add_argument("--bad-store", action="store_true", help="test the penultimate owner at the preceding tick")
    args = parser.parse_args()
    print(json.dumps(run(args.proof, args.budget, args.bad_store), indent=2, sort_keys=True))
