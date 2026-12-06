"""Force one admitted sum while keeping the baseline SSA issue clocks."""

import argparse
import json
import re
from pathlib import Path

from cpsat_lab._model import load_model
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model


def operation_indices(proto, alternatives):
    """Find the primary one-cycle issue interval of each body."""
    literals = set(alternatives)
    indices = {}
    for constraint in proto.constraints:
        if constraint.WhichOneof("constraint") != "interval" or len(constraint.enforcement_literal) != 1:
            continue
        (literal,) = constraint.enforcement_literal
        interval = constraint.interval
        if literal not in literals or interval.size.vars or interval.size.offset != 1 or len(interval.start.vars) != 1:
            continue
        match = re.fullmatch(r"c(\d+)", proto.variables[interval.start.vars[0]].name)
        if match:
            indices[literal] = int(match[1])
    if indices.keys() != literals:
        raise ValueError("cannot identify the original issue variables")
    return indices


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("export", type=Path)
    parser.add_argument("word", type=int)
    parser.add_argument("--budget", type=float, default=2)
    args = parser.parse_args()
    baseline = args.export / "original"
    source = (args.export / "model.pb").read_bytes()
    assignment = json.loads((baseline / "solution.json").read_bytes())
    ssa_ops = json.loads((baseline / "schedule.json").read_bytes())["ssa_ops"]
    proto = cp_model_pb2.CpModelProto.FromString(source)
    groups = [list(c.exactly_one.literals) for c in proto.constraints if c.name.startswith("alt_one_")]
    if any(len(group) != 3 or assignment[group[0]] != 1 for group in groups):
        raise ValueError("the baseline must choose each inline body")
    original_issues = operation_indices(proto, [group[0] for group in groups])
    template_issues = operation_indices(proto, [literal for group in groups for literal in group[1:]])
    first_template = min(template_issues.values())
    if first_template != len(ssa_ops):
        raise ValueError("baseline SSA order differs from the native model")
    targets = [
        host
        for host, group in enumerate(groups)
        if ssa_ops[original_issues[group[0]]]["srcs"][-1] == {"Imm": args.word}
    ]
    if len(targets) != 1:
        raise ValueError("constant value must identify exactly one admitted choice")
    for index, group in enumerate(groups):
        row = proto.constraints.add().linear
        row.vars.append(group[2 if index == targets[0] else 0])
        row.coeffs.append(1)
        row.domain.extend([1, 1])
    for index, variable in enumerate(proto.variables):
        match = re.fullmatch(r"c(\d+)", variable.name)
        if match and int(match[1]) < first_template:
            variable.domain[:] = [assignment[index], assignment[index]]
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = args.budget
    status = solver.solve(load_model(proto))
    solution = list(solver.response_proto.solution)
    output = args.export / "one-site"
    output.mkdir()
    if solution:
        (output / "solution.json").write_text(json.dumps(solution))
        (output / "model.pb").write_bytes(source)
    comparison = dict(
        word=args.word,
        status=solver.status_name(status),
        cycles=solver.objective_value if solution else None,
        bound=solver.best_objective_bound,
        budget=args.budget,
        deterministic_time=solver.response_proto.deterministic_time,
    )
    (output / "comparison.json").write_text(json.dumps(comparison, indent=2) + "\n")
    print(json.dumps(comparison))


if __name__ == "__main__":
    main()
