"""Check translated native incumbent values against every row of the suffix projection."""

import argparse
import hashlib
import json
from pathlib import Path

from study import cp_model_pb2, objective_cap, projection, read_model, require, task_list, tighten


def value(literal, assignment):
    return assignment[literal] if literal >= 0 else 1 - assignment[~literal]


def verify(model, assignment):
    p = model.proto
    require(len(assignment) == len(p.variables), "partial projection assignment")
    for i, v in enumerate(p.variables):
        require(list(v.domain) == [0, 1] and assignment[i] in (0, 1), "invalid projected Boolean")
    for i, c in enumerate(p.constraints):
        require(not c.enforcement_literal, "unexpected guarded projection row")
        if c.has_bool_or():
            require(any(value(l, assignment) for l in c.bool_or.literals), f"false projection clause {i}")
        else:
            require(c.has_linear(), "unsupported constraint")
            a = c.linear
            total = sum(assignment[j] * k for j, k in zip(a.vars, a.coeffs, strict=True))
            require(
                any(lo <= total <= hi for lo, hi in zip(list(a.domain)[::2], list(a.domain)[1::2], strict=True)),
                f"false projection linear row {i}",
            )
    obj = p.objective
    require(obj.scaling_factor == -1 and obj.offset == 0, "expected positive maximization objective")
    return -sum(assignment[j] * k for j, k in zip(obj.vars, obj.coeffs, strict=True))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--width", type=int, nargs="+", default=[4, 8, 16])
    parser.add_argument("--horizon", type=int, default=882)
    args = parser.parse_args()
    raw = read_model(args.source)
    p = cp_model_pb2.CpModelProto.FromString(raw)
    h = dict(zip(p.solution_hint.vars, p.solution_hint.values, strict=True))
    i = objective_cap(p, args.horizon)
    shift = h[i] - args.horizon
    _, _, domain, ordinary, guarded, arms = tighten(p)
    tasks = task_list(p)
    rows = []
    for w in args.width:
        require(1 <= w <= args.horizon, "invalid suffix width")
        model, assignment = projection(
            p, args.horizon, w, domain, ordinary, guarded, arms, tasks, translated=(h, shift)
        )
        lanes = verify(model, assignment)
        rows.append(
            dict(width=w, lanes=lanes, variables=len(model.proto.variables), checked_rows=len(model.proto.constraints))
        )
    print(
        json.dumps(
            dict(
                source_sha256=hashlib.sha256(raw).hexdigest(),
                source_hint_makespan=h[i],
                target_horizon=args.horizon,
                clock_translation=-shift,
                windows=rows,
            ),
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
