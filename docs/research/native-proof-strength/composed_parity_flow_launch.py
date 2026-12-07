"""Compose source-certified FLOW and launch-shift rows onto the measured parity optimizer."""

import gzip
import hashlib
import json
import math
from pathlib import Path
import sys
import types

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model
import ortools

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
P = F = L = HERE
sys.path[:0] = [str(P), str(ROOT / "packages/cpsat_lab"), str(ROOT)]
from endpoint import read_model, require
from global_service import geometry
from optimizer import MAX, linear, new_var
from scripts.research.cpsat_proto_ops import to_solver_model
from scripts.research.cpsat_schedule_crossover import hint_values, verify_assignment

SOURCE = "2ba06456f1b1cc7217983e36f183c998bd617aa3e7bc210967681ce3330603a7"
CONTROL = "71ecfa5991d51212cf945bdba54201a2e29c2299ff124a748e9aa086dc4128b6"
PARITY_CODE = "c87161c4f6cdce62ccc2a60fffd179cbe3491acc0a3ee34db940922bf986189c"
FLOW_CODE = "0ee84b0030d77f310fe7c708cc309414eca75e2bd44c71dbbe19d9b09b8bff81"
ANCHORS = "7d7a2dbae8bd35cee3fcf3d0c982edb036c26409076ae15a7e3b5829c60fab5d"
FLOW_RECEIPT = "6b82eed0f430a588bae94bbbc23c14827c8483712ce02a6a1adb523ed862d885"
LAUNCH_RECEIPT = "0de430d5c876316e9d3d1b4894ffdeb0194c6caa782431d2afdf4eff9b610114"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def checked_bytes(path, expected):
    data = path.read_bytes()
    require(digest(data) == expected, f"digest mismatch: {path}")
    return data


def module_snapshot(path, expected):
    data = checked_bytes(path, expected)
    mod = types.ModuleType("snapshot_" + path.stem)
    mod.__file__ = str(path)
    exec(compile(data, str(path), "exec"), mod.__dict__)
    return mod


def params(solver):
    p = solver.parameters
    p.num_workers = 1
    p.random_seed = 0
    p.linearization_level = 2
    p.max_deterministic_time = 64
    p.absolute_gap_limit = 0
    p.relative_gap_limit = 0
    p.mip_compute_true_objective_bound = True
    return p


def construct():
    require(ortools.__version__ == "9.15.6755", "unexpected OR-Tools version")
    raw = read_model(P / "native-control.pb.gz")
    require(digest(raw) == SOURCE, "wrong source")
    original = cp_model_pb2.CpModelProto.FromString(raw)
    original_hint = hint_values(original)
    verify_assignment(original, original_hint)
    parity = module_snapshot(P / "producer_parity.py", PARITY_CODE)
    (models, counts, _, _) = parity.build(raw)
    model = models[1]
    control_bytes = model.SerializeToString(deterministic=True)
    require(digest(control_bytes) == CONTROL, "parity control differs from measured lifted model")
    control_receipt = (P / "parity-optimization-lifted.json").read_bytes()
    control = json.loads(control_receipt)
    require(
        control["model_sha256"] == CONTROL
        and control["source_sha256"] == SOURCE
        and control["ortools_version"] == ortools.__version__
        and control["budget"] == 64,
        "incompatible prior control",
    )
    require(control["parameters"] == str(params(cp_model.CpSolver())), "control parameters differ")
    require(
        model.objective == original.objective
        and list(model.variables[: len(original.variables)]) == list(original.variables),
        "original objective or domains changed",
    )
    verify_assignment(model, hint_values(model))

    flow = module_snapshot(F / "flow_shifted_window.py", FLOW_CODE)
    anchors_data = checked_bytes(F / "flow-shifted-window-dates.json", ANCHORS)
    flow_receipt = json.loads(checked_bytes(F / "flow-shifted-window-receipt.json", FLOW_RECEIPT))
    donor = read_model(ROOT / "docs/research/native-middle-shifts/donor-905.json.gz")
    _, _, _, constant, fma, flow_proof = flow.construct(raw, donor, anchors_data)
    require(flow_proof == flow_receipt["construction"], "FLOW proof/receipt mismatch")
    require(flow_proof["num_path_clocks"] == 693, "FLOW path count mismatch")
    anchors = dict(json.loads(anchors_data)["dates"])
    require(len(anchors) == 34, "anchor duplicate")
    offset = flow.add_offset(model, anchors, original_hint)
    linear(
        model,
        "flow_shifted_window_capacity",
        [(offset, 1), *((i, -1) for i in constant), *((i, 1) for i in fma)],
        -11,
        MAX,
    )

    launch = json.loads(checked_bytes(L / "launch-vector-loss-results/launch.json", LAUNCH_RECEIPT))
    require(launch["source_sha256"] == SOURCE and len(launch["proofs"]) == 8, "launch proof source mismatch")
    seen = set()
    for proof in launch["proofs"]:
        mask = tuple(proof["mask"])
        require(
            len(mask) == 3
            and set(mask) <= {0, 1}
            and mask not in seen
            and proof["status"] == "OPTIMAL"
            and proof["vectors"] == 14 - sum(mask),
            "launch proof mismatch",
        )
        seen.add(mask)
    goal, shifts, optional, _, _ = geometry(raw)
    group = parity.producer_groups(original)
    cost = set(group) | {i for values in group.values() for i in values}
    require(cost == set(optional) and len(cost) == 323, "optional K sets differ")
    k = counts[0]
    require(model.variables[k].name == "K", "unexpected parity cost coordinate")
    matching = [r.linear for r in model.constraints if r.name == "count_K" and r.HasField("linear")]
    require(
        len(matching) == 1
        and dict(zip(matching[0].vars, matching[0].coeffs, strict=True)) == {k: 1, **{i: -1 for i in cost}}
        and list(matching[0].domain) == [0, 0],
        "parity K does not match source choices",
    )
    ids = []
    for name in ("shift_10", "shift_11", "shift_12"):
        found = [i for i, v in enumerate(original.variables) if v.name == name]
        require(len(found) == 1, "ambiguous launch shift")
        ids.append(found[0])
    definition = [
        r.linear for r in original.constraints if r.name == "total_shifted_ops_definition" and r.HasField("linear")
    ]
    require(len(definition) == 1, "missing shift count")
    terms = dict(zip(definition[0].vars, definition[0].coeffs, strict=True))
    require(
        len(terms) == 3817
        and terms.pop(shifts) == -1
        and set(terms.values()) == {1}
        and set(ids) <= terms.keys()
        and all(list(original.variables[i].domain) == [0, 1] for i in terms),
        "shift definition changed",
    )
    full_hint = hint_values(model)
    rest = new_var(model, "composed_other_shifts", 0, 3813, full_hint[shifts] - sum(full_hint[i] for i in ids))
    linear(model, "composed_other_shifts_definition", [(rest, 1), (shifts, -1), *((i, 1) for i in ids)], 0, 0)
    linear(model, "composed_launch_vector_service", [(goal, 6), (rest, 1), (k, -1)], 6197, MAX)
    values = hint_values(model)
    require(values[goal] == 883, "original 883 hint changed")
    verify_assignment(model, values)
    require(
        model.objective == original.objective
        and list(model.variables[: len(original.variables)]) == list(original.variables),
        "original model changed",
    )
    data = model.SerializeToString(deterministic=True)
    manifest = {
        "source_sha256": SOURCE,
        "control_sha256": CONTROL,
        "control_receipt_sha256": digest(control_receipt),
        "candidate_sha256": digest(data),
        "ortools_version": ortools.__version__,
        "parameters": str(params(cp_model.CpSolver())),
        "parity_code_sha256": PARITY_CODE,
        "flow_code_sha256": FLOW_CODE,
        "flow_receipt_sha256": FLOW_RECEIPT,
        "anchors_sha256": ANCHORS,
        "flow_paths_sha256": flow_proof["paths_sha256"],
        "flow_path_count": 693,
        "launch_receipt_sha256": LAUNCH_RECEIPT,
        "source_variables": len(original.variables),
        "parity_variables": offset,
        "offset_index": offset,
        "other_shifts_index": rest,
        "goal_index": goal,
        "k_index": k,
        "shift_indices": ids,
        "hint_makespan": values[goal],
        "hint_verified": True,
    }
    return data, manifest


def check():
    data, manifest = construct()
    expected = json.loads((HERE / "composed-parity-flow-launch-manifest.json").read_bytes())
    require(manifest == expected, "reconstructed manifest mismatch")
    result = json.loads((HERE / "composed-parity-flow-launch-result.json").read_bytes())
    events = [json.loads(line) for line in (HERE / "composed-parity-flow-launch-events.jsonl").read_text().splitlines()]
    require(result["events"] == events and result["candidate_sha256"] == digest(data), "result/chronology mismatch")
    require(result["control_sha256"] == CONTROL and result["parameters"] == manifest["parameters"], "control mismatch")
    require(
        result["status"] == "FEASIBLE" and result["incumbent"] == 883 and result["best_objective_bound"] == 882,
        "archived outcome changed",
    )
    print(
        json.dumps({"candidate_sha256": digest(data), "control_sha256": CONTROL, "events": events}, indent=2),
        flush=True,
    )


def solve(directory):
    data, manifest = construct()
    directory.mkdir(parents=False, exist_ok=False)
    with (directory / "manifest.json").open("x") as f:
        json.dump(manifest, f, indent=2)
        f.write("\n")
    model = cp_model_pb2.CpModelProto.FromString(data)
    raw = read_model(P / "native-control.pb.gz")
    require(digest(raw) == SOURCE, "source changed")
    original = cp_model_pb2.CpModelProto.FromString(raw)
    solver = cp_model.CpSolver()
    p = params(solver)
    require(str(p) == manifest["parameters"] and ortools.__version__ == manifest["ortools_version"], "solver changed")
    events = []
    event_path = directory / "events.jsonl"
    event_path.touch(exist_ok=False)

    def record(item):
        item = {"sequence": len(events), **item}
        events.append(item)
        with event_path.open("a") as f:
            f.write(json.dumps(item, allow_nan=False) + "\n")

    def bound(value):
        if math.isfinite(value):
            record({"kind": "bound", "value": value})

    solver.best_bound_callback = bound

    class Incumbents(cp_model.CpSolverSolutionCallback):
        def on_solution_callback(self):
            objective = self.objective_value
            record(
                {
                    "kind": "incumbent",
                    "value": objective,
                    "best_bound": self.best_objective_bound,
                    "deterministic_time": self.deterministic_time,
                }
            )
            if objective < 883:
                values = list(self.response_proto.solution)
                verify_assignment(model, values)
                native = values[: len(original.variables)]
                verify_assignment(original, native)
                path = directory / f"contender-{int(objective)}.json.gz"
                if not path.exists():
                    with path.open("xb") as f:
                        f.write(
                            gzip.compress(
                                json.dumps(
                                    {
                                        "source_sha256": SOURCE,
                                        "candidate_sha256": digest(data),
                                        "makespan": objective,
                                        "values": native,
                                    },
                                    separators=(",", ":"),
                                ).encode(),
                                mtime=0,
                            )
                        )

    status = solver.solve(to_solver_model(model), Incumbents())
    r = solver.response_proto
    require(status != cp_model.MODEL_INVALID, r.solution_info)
    valid = status in (cp_model.FEASIBLE, cp_model.OPTIMAL)
    result = {
        "source_sha256": SOURCE,
        "control_sha256": CONTROL,
        "candidate_sha256": digest(data),
        "ortools_version": ortools.__version__,
        "parameters": str(p),
        "budget": 64,
        "status": solver.status_name(status),
        "incumbent": r.objective_value if valid else None,
        "best_objective_bound": r.best_objective_bound if valid else None,
        "deterministic_time": r.deterministic_time,
        "deterministic_budget_overshoot": max(0, r.deterministic_time - 64),
        "branches": r.num_branches,
        "conflicts": r.num_conflicts,
        "binary_propagations": r.num_binary_propagations,
        "integer_propagations": r.num_integer_propagations,
        "lp_iterations": r.num_lp_iterations,
        "restarts": r.num_restarts,
        "events": events,
    }
    with (directory / "result.json").open("x") as f:
        json.dump(result, f, indent=2, allow_nan=False)
        f.write("\n")
    print(json.dumps(result, indent=2), flush=True)


def main():
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="reconstruct inputs and check saved digests without solving")
    mode.add_argument("--run-dir", type=Path, help="fresh output directory for the 64-unit solve")
    args = parser.parse_args()
    if args.check:
        check()
    else:
        solve(args.run_dir)


if __name__ == "__main__":
    main()
