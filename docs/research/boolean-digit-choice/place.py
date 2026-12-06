"""Complete a pinned all-alternate witness from a saved original-arm assignment.

Run after compare.py: PYTHONPATH=packages/cpsat_lab:. python place.py "$OUT/full"
Replay the resulting placed directory with native.py using the original layout.
The search is a restricted feasibility solve and supplies no makespan lower bound.
"""

import argparse
import json
import re
from bisect import bisect_right
from collections import defaultdict
from hashlib import sha256
from itertools import accumulate
from pathlib import Path

from cpsat_lab._model import load_model
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

PORTS = {"cumul_alu", "cumul_valu", "cumul_store", "cumul_load", "cumul_flow"}
ISSUE = re.compile(r"c\d+|alu_c\d+_\d+")
ENCODING = re.compile(r"shift_\d+|select_choice_\d+|const_choice(?:_enc)?_\d+(?:_\d+)?")


def project(source, original):
    objective = source.objective
    if list(objective.coeffs) != [1] or objective.offset != 0 or objective.scaling_factor != 1 or objective.domain:
        raise ValueError("expected direct unconstrained native makespan objective")
    (target,) = objective.vars
    if source.variables[target].name != "makespan" or len(original) != len(source.variables):
        raise ValueError("expected a complete assignment to this native model")

    groups = []
    for row in source.constraints:
        if row.name.startswith("alt_one_"):
            g = len(groups)
            pair = list(row.exactly_one.literals)
            if (
                row.name != f"alt_one_{g}"
                or not row.HasField("exactly_one")
                or row.enforcement_literal
                or len(pair) != 2
                or min(pair) < 0
                or [source.variables[j].name for j in pair] != [f"alt_{g}_0", f"alt_{g}_1"]
                or [original[j] for j in pair] != [1, 0]
            ):
                raise ValueError("expected an original-arm binary representation choice")
            groups.append(pair)
    if not groups:
        raise ValueError("no native digit choices")
    roles = {literal: (g, arm) for g, pair in enumerate(groups) for arm, literal in enumerate(pair)}
    dates = defaultdict(list)
    retained = set()
    for row in source.constraints:
        if row.name not in PORTS:
            continue
        for member in row.cumulative.intervals:
            interval = source.constraints[member]
            expr = interval.interval.start
            if len(expr.vars) != 1 or list(expr.coeffs) != [1] or expr.offset:
                raise ValueError("expected issue at an unshifted native clock")
            clock = expr.vars[0]
            guards = list(interval.enforcement_literal)
            if len(guards) == 1 and guards[0] in roles:
                dates[roles[guards[0]]].append(clock)
            elif all(original[g] if g >= 0 else not original[~g] for g in guards):
                retained.add(clock)

    spans = defaultdict(list)
    for g in range(len(groups)):
        if len(dates[g, 0]) != 1 or len(dates[g, 1]) not in (1, 2):
            raise ValueError(f"unsupported issue shape for choice {g}")
        spans[original[dates[g, 0][0]]].extend(dates[g, 1])
    points = sorted(spans)
    offsets = [0, *accumulate(len(spans[t]) for t in points)]

    def lift(t):
        return t + offsets[bisect_right(points, t)]

    pins = {}
    for t, alternatives in spans.items():
        for i, clock in enumerate(alternatives):
            pins[clock] = lift(t) - len(alternatives) + i
    for clock in retained:
        if ISSUE.fullmatch(source.variables[clock].name):
            pins[clock] = lift(original[clock])
    for j, var in enumerate(source.variables):
        if ENCODING.fullmatch(var.name):
            pins[j] = original[j]
    for _, alternate in groups:
        pins[alternate] = 1

    cap = lift(original[target]) + 1
    source.ClearField("objective")
    source.ClearField("solution_hint")
    for j, t in pins.items():
        row = source.constraints.add().linear
        row.vars.append(j)
        row.coeffs.append(1)
        row.domain.extend((t, t))
    row = source.constraints.add().linear
    row.vars.append(target)
    row.coeffs.append(1)
    row.domain.extend((0, cap))
    return target, groups, pins, cap, offsets[-1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("export", type=Path)
    parser.add_argument("--output", type=Path, help="fresh output directory (default: EXPORT/placed)")
    args = parser.parse_args()
    directory = args.output or args.export / "placed"
    if directory.exists():
        parser.error("choose a fresh output directory")
    raw = (args.export / "model.pb").read_bytes()
    original_dir = args.export / "original"
    if (original_dir / "model.pb").read_bytes() != raw:
        raise ValueError("original assignment belongs to a different native export")
    source = cp_model_pb2.CpModelProto.FromString(raw)
    original = json.loads((original_dir / "solution.json").read_bytes())
    target, groups, pins, cap, added = project(source, original)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = 1
    status = solver.solve(load_model(source))
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        raise RuntimeError(
            f"no completion: {solver.status_name(status)} at {solver.response_proto.deterministic_time} DT"
        )
    values = list(solver.response_proto.solution)
    if any(values[j] != v for j, v in pins.items()) or any(values[a] or values[b] != 1 for a, b in groups):
        raise ValueError("solver returned a completion inconsistent with the selected representation")
    report = dict(
        model_sha256=sha256(raw).hexdigest(),
        cases=len(groups),
        added_slots=added,
        pins=len(pins),
        cap=cap,
        status=solver.status_name(status),
        objective=values[target],
        deterministic=solver.response_proto.deterministic_time,
        branches=solver.num_branches,
    )
    directory.mkdir()
    (directory / "model.pb").write_bytes(raw)
    (directory / "solution.json").write_text(json.dumps(values))
    (directory / "projection.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report))


if __name__ == "__main__":
    main()
