"""Try extending an active-calendar witness through every original source row."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model
from cpsat_lab._model import load_model
from joint_flow import replay
from s907_guide_replay import POINT_SHA, read_archive
from unconditioned_startup_service import H, HERE, NATIVE_SOURCE_SHA, read_model, require


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("dates", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--dtime", type=float, default=8)
    args = parser.parse_args()
    raw = read_model(HERE / "native-control.pb.gz")
    require(sha256(raw).hexdigest() == NATIVE_SOURCE_SHA, "wrong source")
    proto = cp_model_pb2.CpModelProto.FromString(raw)
    point = read_archive("unconditioned-startup-point.json.gz", POINT_SHA)
    dates = {int(i): x for i, x in json.loads(args.dates.read_text()).items()}
    require(dates.keys() == set(point["active_issue_clock_ids"]), "wrong issue ids")
    fixed = {i: point["original_values"][i] for i in point["binary_source_ids"]}
    fixed.update(dates)
    fixed[next(i for i, v in enumerate(proto.variables) if v.name == "makespan")] = H
    for i, value in fixed.items():
        domain = proto.variables[i].domain
        require(any(lo <= value <= hi for lo, hi in zip(domain[::2], domain[1::2], strict=True)), "outside domain")
        del domain[:]
        domain.extend([value, value])
    proto.ClearField("solution_hint")
    proto.ClearField("objective")
    model = load_model(proto)
    require(not model.validate(), model.validate())
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = args.dtime
    status = solver.solve(model)
    report = {
        "source_sha256": NATIVE_SOURCE_SHA,
        "fixed_active_clocks": len(dates),
        "fixed_mode_count": len(point["binary_source_ids"]),
        "status": solver.status_name(status),
        "deterministic_budget": args.dtime,
        "deterministic_time": solver.response_proto.deterministic_time,
        "branches": solver.num_branches,
        "conflicts": solver.num_conflicts,
    }
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        values = list(solver.response_proto.solution)
        verification = replay(cp_model_pb2.CpModelProto.FromString(raw), values)
        require(not verification["violations"], "original source replay failed")
        report["source_replay"] = verification
        args.out.with_suffix(".solution.json").write_text(json.dumps(values))
        report["solution_sha256"] = sha256(args.out.with_suffix(".solution.json").read_bytes()).hexdigest()
    args.out.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report), flush=True)


if __name__ == "__main__":
    main()
