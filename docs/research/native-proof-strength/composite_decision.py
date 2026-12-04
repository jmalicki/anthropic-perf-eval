"""Run matched full native H<=882 decisions using the verified 905-shift donor."""

import argparse
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
import sys

import ortools
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from endpoint import read_model, require
from joint_flow import hint_values, replay
from optimizer import MIN, linear
from scripts.research.cpsat_proto_ops import to_solver_model
from startup_compare import unique_variable

HERE = Path(__file__).parent
FAN_SHA256 = "5f118e65246f7405f47618bed311796c9154f410cce3bffe12f03ee7cd30a710"
LANDMARK_BASE_SHA256 = "b69ba4f1d29aaf7b45f1feed58b3b6d6f1360033d151c85df4b392dd1ce8629e"
LANDMARK_SHA256 = "282e496000c2af3800425394e40903b4e8a8d6e43b1d69a19422a6597177bd97"
DONOR_SHA256 = "176c2acc802369222a73c66c611b72a63f19e958bee7281c74bb723811093e47"
COMPOSITE_SHA256 = "441af34937e323c82aaa837b73b71c5c0654f6e8b31aaff79017ea846713e0ac"


def digest(model):
    return sha256(model.SerializeToString(deterministic=True)).hexdigest()


def append_rows(source, items):
    model = cp_model_pb2.CpModelProto()
    model.CopyFrom(source)
    names = {row.name for row in source.constraints}
    for item in items:
        row = cp_model_pb2.ConstraintProto.FromString(bytes.fromhex(item["encoded"]))
        require(
            row.name == item["name"]
            and row.name not in names
            and row.HasField("linear")
            and not row.enforcement_literal
            and all(0 <= i < len(source.variables) for i in row.linear.vars),
            "invalid original-variable row in manifest",
        )
        names.add(row.name)
        model.constraints.add().CopyFrom(row)
    return model


def verified_candidates(raw, manifest):
    def known(name):
        report = json.loads(read_model(HERE / name))
        require(report["source_sha256"] == manifest["source_sha256"], "different source in ancestor receipt")
        return report

    require(sha256(raw).hexdigest() == manifest["source_sha256"], "source digest differs")
    source = cp_model_pb2.CpModelProto.FromString(raw)
    sections = {}
    for section, (pr, size) in zip(manifest["groups"], ((554, 2), (569, 2), (581, 3), (575, 4), (586, 2)), strict=True):
        require(section["pr"] == pr and len(section["rows"]) == size, "unexpected original-row provenance")
        sections[pr] = section["rows"]
    base, priced, first, fan, landmark = (sections[pr] for pr in sections)
    first_receipt = known("first-issue-receipt.json.gz")
    anc = {
        "global": (base, known("global-service-certificate.json")["candidate_sha256"]),
        "joint": (base + priced[:1], known("priced-service-receipt.json")["candidate_sha256"]),
        "scalar": (base + priced[1:], known("scalar-service-receipt.json")["candidate_sha256"]),
        "first_baseline": (base + priced, first_receipt["baseline_sha256"]),
        "first": (base + priced + first, first_receipt["candidate_sha256"]),
        "fan": (fan, FAN_SHA256),
        "landmark_baseline": (base + fan, LANDMARK_BASE_SHA256),
        "landmark": (base + fan + landmark, LANDMARK_SHA256),
    }
    for name, (items, expected) in anc.items():
        require(
            manifest["ancestors"][name] == expected and digest(append_rows(source, items)) == expected,
            f"certified ancestor differs: {name}",
        )
    baseline = append_rows(source, base)
    composite = append_rows(source, base + priced + first + fan + landmark)
    require(
        digest(composite) == manifest["composite_sha256"] == COMPOSITE_SHA256,
        "composite optimizer digest differs from the certified assembly",
    )
    require(
        composite.variables == source.variables
        and composite.solution_hint == source.solution_hint
        and composite.objective == source.objective,
        "original optimizer semantics changed",
    )
    return source, baseline, composite


def set_full_hint(model, values):
    model.ClearField("solution_hint")
    model.solution_hint.vars.extend(range(len(values)))
    model.solution_hint.values.extend(values)


def checked_donor(source, candidate, raw):
    require(sha256(raw).hexdigest() == DONOR_SHA256, "wrong complete donor")
    values = json.loads(raw)
    original = hint_values(source)
    goal = unique_variable(source, "makespan")
    shifts = unique_variable(source, "total_shifted_ops")
    flipped = unique_variable(source, "shift_878")
    changes = [(i, a, b) for i, (a, b) in enumerate(zip(original, values, strict=True)) if a != b]
    require(
        values[goal] == 883 and sorted(changes) == sorted([(shifts, 904, 905), (flipped, 0, 1)]),
        "unexpected donor changes",
    )
    checks = [replay(model, values) for model in (source, candidate)]
    require(all(not r["violations"] for r in checks), "complete donor violates the source or certified rows")
    return values, goal, shifts


def run(arm, model, source, raw, values, goal, shifts, budget, out):
    require(
        model.HasField("objective") and not model.objective.domain and not model.HasField("floating_point_objective"),
        "cannot remove a restricting objective",
    )
    model.ClearField("objective")
    set_full_hint(model, values)
    linear(model, "matched_native_makespan_cap", [(goal, 1)], MIN, 882)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = budget
    solver.parameters.log_search_progress = True
    solver.parameters.log_to_stdout = True
    require(
        solver.parameters.linearization_level == 1
        and solver.parameters.hint_conflict_limit == 10
        and not solver.parameters.repair_hint,
        "unexpected defaults",
    )
    conditioned = digest(model)
    print(
        json.dumps({"start": arm, "conditioned_sha256": conditioned, "constraints": len(model.constraints)}), flush=True
    )
    actual = to_solver_model(model)
    sys.stdout.flush()
    with (out / f"{arm}.log").open("x+", buffering=1) as log:
        saved = os.dup(1)
        try:
            os.dup2(log.fileno(), 1)
            status = solver.solve(actual)
        finally:
            os.dup2(saved, 1)
            os.close(saved)
        log.seek(0)
        native_log = log.read()
    response = solver.response_proto
    require(status != cp_model.MODEL_INVALID, response.solution_info)
    fingerprints = re.findall(r"model_fingerprint: (0x[0-9a-f]+)", native_log)
    cuts = re.search(r"'main':\s+\d+\s+[0-9']+\s+([0-9']+)", native_log.partition("Lp stats")[2])
    result = {
        "arm": arm,
        "matched_makespan_cap": 882,
        "original_makespan_variable_domain": list(source.variables[goal].domain),
        "conditioned_sha256": conditioned,
        "status": solver.status_name(status),
        "deterministic_budget": budget,
        "deterministic_time": response.deterministic_time,
        "branches": response.num_branches,
        "conflicts": response.num_conflicts,
        "restarts": response.num_restarts,
        "binary_propagations": response.num_binary_propagations,
        "integer_propagations": response.num_integer_propagations,
        "lp_iterations": response.num_lp_iterations,
        "lp_cuts": int(cuts[1].replace("'", "")) if cuts else 0,
        "hint_events": [
            re.sub(r" at [0-9.]+s$", "", line)
            for line in native_log.splitlines()
            if line.startswith("Starting subsolver") or "[hint]" in line
        ],
        "fingerprints": fingerprints,
    }
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        solution = list(response.solution)
        require(
            solution[goal] <= 882 and not replay(source, solution)["violations"], "witness failed exact source replay"
        )
        directory = out / f"{arm}-replay"
        directory.mkdir()
        with (directory / "model.pb").open("xb") as output:
            output.write(raw)
        assignment = (json.dumps(solution) + "\n").encode()
        with (directory / "solution.json").open("xb") as output:
            output.write(assignment)
        result.update(
            witness_sha256=sha256(assignment).hexdigest(),
            makespan=solution[goal],
            shifts=solution[shifts],
            complete_source_replay=True,
        )
    print(json.dumps(result), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("source", "donor", "manifest", "output"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--budget", type=float, default=64)
    parser.add_argument(
        "--export-only", action="store_true", help="write the original-objective composite with donor hint"
    )
    args = parser.parse_args()
    require(math.isfinite(args.budget) and args.budget > 0, "expected positive deterministic budget")
    raw = read_model(args.source)
    manifest = json.loads(args.manifest.read_text())
    source, baseline, composite = verified_candidates(raw, manifest)
    values, goal, shifts = checked_donor(source, composite, read_model(args.donor))
    if args.export_only:
        set_full_hint(composite, values)
        with args.output.open("xb") as output:
            output.write(composite.SerializeToString(deterministic=True))
        print(json.dumps({"export_sha256": digest(composite), "donor_sha256": DONOR_SHA256}), flush=True)
        return
    print(
        json.dumps(
            {
                "source_sha256": manifest["source_sha256"],
                "two_row_sha256": digest(baseline),
                "thirteen_row_sha256": digest(composite),
                "donor_sha256": DONOR_SHA256,
                "donor_makespan": 883,
                "donor_shift_count": 905,
                "donor_exact_source_replay": True,
                "original_variables": len(source.variables),
                "new_variables": 0,
                "ortools_version": ortools.__version__,
                "workers": 1,
                "seed": 0,
                "linearization_level": 1,
                "hint_conflict_limit": 10,
            }
        ),
        flush=True,
    )
    run("two-row", baseline, source, raw, values, goal, shifts, args.budget, args.output)
    run("composite", composite, source, raw, values, goal, shifts, args.budget, args.output)


if __name__ == "__main__":
    main()
