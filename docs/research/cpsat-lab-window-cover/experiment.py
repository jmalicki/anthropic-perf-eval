"""Replay two implied unit-window covers on the native 883 CP-SAT export."""

from __future__ import annotations

import argparse
import gzip
import json
import re
from hashlib import sha256
from pathlib import Path

from ortools.sat import cp_model_pb2

from cpsat_lab import add_unit_window_cover, compare_models, compare_proof_effort

SOURCE = Path(__file__).resolve().parents[1] / "native-proof-strength" / "native-control.pb.gz"
SOURCE_SHA256 = "2ba06456f1b1cc7217983e36f183c998bd617aa3e7bc210967681ce3330603a7"
TARGET = 882
BUDGET = 1

# Original CpModelProto constraint indices from the startup repair diagnosis.
# fmt: off
WINDOWS = (
    ("cumul_load", 253724, (0, 45), (
        235383, 235391, 235399, 235411, 235415, 235432, 235436, 235440, 235445, 235460,
        235464, 235468, 235472, 235480, 235485, 235497, 235501, 235509, 235513, 235517,
        235521, 250457, 250459, 250461, 250463, 250465, 250467, 250469, 250471, 250473,
        250475, 250477, 250479, 250481, 250483, 250485, 250487, 250489, 250491, 250493,
        250495, 250497, 250499, 250501, 250503, 250505, 250507, 250511, 250527, 250529,
        250531, 250533, 250535, 250537, 250539, 250541, 250543, 250545, 250547, 250549,
        250551, 250553, 250555, 250557, 250559, 250561, 250563, 250565, 250567, 250569,
        250589, 250591, 250593, 250595, 250597, 250599, 250601, 250603, 250605, 250607,
        250609, 250611, 250653, 250655, 250657, 250659, 250661, 250663, 250665, 250667,
        250669, 250671,
    )),
    ("cumul_flow", 255102, (1, 55), (
        235381, 235389, 235405, 235409, 235421, 235426, 235454, 235458, 235478, 235495,
        235507, 235525, 235530, 235535, 235540, 235545, 235550, 235555, 235685, 235690,
        235695, 235700, 235705, 235710, 235715, 235720, 235725, 235730, 235735, 235740,
        235745, 235750, 235755, 235760, 235765, 235770, 235775, 235780, 253917, 253919,
        253921, 253923, 253925, 253927, 253929, 253931, 253933, 253935, 253937, 253939,
        253941, 253943, 253945, 253947, 254111,
    )),
)
# fmt: on


def observe_domains(source, candidate, clock_names):
    clocks = "(?:" + "|".join(map(re.escape, sorted(clock_names))) + ")"
    result = compare_models(
        source,
        candidate,
        project=["makespan", clocks],
        upper={"makespan": TARGET},
        stage="root",
        deterministic_budget=BUDGET,
        retain_domains=True,
    )
    observations = {"stage": "root", "deterministic_budget_per_arm": BUDGET}
    for arm in ("baseline", "candidate"):
        report = result.report[arm]
        domains = result.domains[arm]["reported_domains"]
        observations[arm] = {
            "status": report["status"],
            "deterministic_time": report["deterministic_time"],
            "budget_reached": report["budget_reached"],
            "makespan_domain": domains.get("makespan", {}).get("makespan"),
            "reported_clocks": len(domains.get(clocks, {})),
        }
    comparison = result.report.get("between_arms", {})
    if clocks in comparison:
        observations["clock_comparison"] = comparison[clocks]
    return observations


def proof_input(data):
    model = cp_model_pb2.CpModelProto.FromString(data)
    model.ClearField("solution_hint")
    (objective,) = model.objective.vars
    if model.variables[objective].name != "makespan":
        raise ValueError("expected an objective on makespan")
    row = model.constraints.add(name="comparison_makespan_cap").linear
    row.vars.append(objective)
    row.coeffs.append(1)
    row.domain.extend((-(2**63), TARGET))
    return model


def study(source):
    source_hash = sha256(source).hexdigest()
    if source_hash != SOURCE_SHA256:
        raise ValueError(f"native export digest mismatch: {source_hash}")
    original = cp_model_pb2.CpModelProto.FromString(source)
    candidate = original
    cuts = {}
    clock_names = set()
    for name, cumulative, window, intervals in WINDOWS:
        result = add_unit_window_cover(candidate, cumulative=cumulative, intervals=intervals, window=window)
        if result.report["source_cumulative_name"] != name:
            raise ValueError(f"expected cumulative {name!r} at {cumulative}")
        candidate = result.model
        report = result.report.copy()
        report["interval_count"] = len(report.pop("contributions"))
        report["guarded_intervals"] = sum(bool(original.constraints[i].enforcement_literal) for i in intervals)
        cuts[name] = report
        clock_names.update(original.variables[original.constraints[i].interval.start.vars[0]].name for i in intervals)

    candidate_data = candidate.SerializeToString(deterministic=True)
    return {
        "source_sha256": source_hash,
        "candidate_sha256": sha256(candidate_data).hexdigest(),
        "makespan_upper": TARGET,
        "covers": cuts,
        "root": observe_domains(source, candidate_data, clock_names),
        "proof": compare_proof_effort(proof_input(source), proof_input(candidate_data), deterministic_budget=BUDGET),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=SOURCE)
    parser.add_argument("--report", type=Path, required=True, help="write the receipt to a fresh JSON file")
    args = parser.parse_args()
    with gzip.open(args.source, "rb") as stream:
        report = study(stream.read())
    with args.report.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2)
        stream.write("\n")


if __name__ == "__main__":
    main()
