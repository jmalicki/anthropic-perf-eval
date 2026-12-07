"""Check individual resource ablations inside a fixed incumbent neighborhood."""

import argparse
import gzip
import json
from pathlib import Path

from ortools.sat import cp_model_pb2 as pb

from cpsat_lab._model import validate_budget
from repair import engine_jobs, neighborhood, objective_clock
from targeted import ablate, solve


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("source", type=Path)
    ap.add_argument("assignment", type=Path)
    ap.add_argument("--radius", type=int, default=1)
    ap.add_argument("--step-budget", type=float, default=0.25)
    args = ap.parse_args()
    validate_budget(args.step_budget)
    if args.radius < 0:
        ap.error("--radius must be nonnegative")
    proto = pb.CpModelProto.FromString(gzip.decompress(args.source.read_bytes()))
    data = json.loads(gzip.decompress(args.assignment.read_bytes()))
    incumbent = data["positive_work"] if isinstance(data, dict) else data
    jobs, _ = engine_jobs(proto, incumbent)
    goal = objective_clock(proto)
    for what in ("scratch", "flow", "load", "valu", "open_choices"):
        model = neighborhood(proto, incumbent, jobs, goal, incumbent[goal] - 1, args.radius, what != "open_choices")
        removed = ablate(model, what) if what != "open_choices" else []
        result, _ = solve(model, args.step_budget)
        print(json.dumps({"control": what, "removed": removed, **result}), flush=True)


if __name__ == "__main__":
    main()
