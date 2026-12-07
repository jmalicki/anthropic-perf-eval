"""Independently check the Boolean launch relaxation with Z3 pseudo-Boolean constraints."""

from hashlib import sha256
import json

from ortools.sat import cp_model_pb2
import z3

from cpsat_lab._model import snapshot
from endpoint import read_model, require
from h882_vector_service import HERE, SOURCE, launch_model


def boolean_rows(proto):
    require(all(list(v.domain) == [0, 1] for v in proto.variables), "projection contains a non-Boolean")
    require(not proto.assumptions, "unexpected source assumptions")
    variables = [z3.Bool(f"v{i}") for i in range(len(proto.variables))]

    def literal(i):
        return variables[i] if i >= 0 else z3.Not(variables[~i])

    def domain(linear):
        # x * (-c) = (not x) * c - c for a Boolean x and positive c.
        terms = [(literal(i if c >= 0 else ~i), abs(c)) for i, c in zip(linear.vars, linear.coeffs, strict=True) if c]
        offset = sum(min(0, c) for c in linear.coeffs)
        total = sum(c for _, c in terms)
        intervals = []
        for lo, hi in zip(linear.domain[::2], linear.domain[1::2], strict=True):
            lo, hi = lo - offset, hi - offset
            if hi < 0 or total < lo:
                continue
            comparisons = []
            if lo > 0:
                comparisons.append(z3.PbGe(terms, lo))
            if hi < total:
                comparisons.append(z3.PbLe(terms, hi))
            intervals.append(z3.And(comparisons))
        return z3.Or(intervals)

    solver = z3.SolverFor("QF_FD")
    for row in proto.constraints:
        kind = row.WhichOneof("constraint")
        if kind == "linear":
            formula = domain(row.linear)
        elif kind == "bool_or":
            formula = z3.Or([literal(i) for i in row.bool_or.literals])
        elif kind == "exactly_one":
            formula = z3.PbEq([(literal(i), 1) for i in row.exactly_one.literals], 1)
        else:
            raise ValueError(f"unhandled projected row {kind}")
        solver.add(z3.Implies(z3.And([literal(i) for i in row.enforcement_literal]), formula))
    return solver, variables


def main():
    raw = read_model(HERE / "model.pb.gz")
    require(sha256(raw).hexdigest() == SOURCE, "wrong source")
    model, events, _, _ = launch_model(raw, True)
    data = snapshot(model)
    expected = json.loads((HERE / "h882-open-launch.json").read_bytes())["strengthened_launch"]
    require(sha256(data).hexdigest() == expected["model_sha256"], "wrong projection")
    proto = cp_model_pb2.CpModelProto.FromString(data)
    solver, variables = boolean_rows(proto)
    indices = [index for _, _, index in events]
    # The independent query must bound exactly the same objective as CP-SAT.
    obj = proto.objective
    require(
        obj.scaling_factor == -1
        and obj.offset == 0
        and not obj.domain
        and len(set(indices)) == len(indices) == len(obj.vars)
        and dict(zip(obj.vars, obj.coeffs, strict=True)) == dict.fromkeys(indices, -1),
        "unexpected maximization objective",
    )
    terms = [(variables[i], 1) for i in indices]
    for floor, result in ((14, z3.sat), (15, z3.unsat)):
        solver.push()
        solver.add(z3.PbGe(terms, floor))
        actual = solver.check()
        require(actual == result, f"expected {result} at {floor}; got {actual}")
        print(f"{floor} or more launch vector issues: {actual}", flush=True)
        solver.pop()


if __name__ == "__main__":
    main()
