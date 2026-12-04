import gzip, json
from fractions import Fraction
from pathlib import Path
import z3
from ortools.linear_solver import pywraplp
from static_lp import build, build_boolean_lp, check_boolean_lp_point


def configure_solver(solver, parameters):
    if not solver.SetSolverSpecificParametersAsString(parameters):
        raise ValueError("GLOP rejected deterministic limits")


def verify_witness(lp, point):
    score = check_boolean_lp_point(lp, point)
    if score < 311:
        raise ValueError("point is below the required 311-lane threshold")
    return score


def main():
    model, *_ = build(7)
    lp = build_boolean_lp(model)
    s = pywraplp.Solver.CreateSolver("GLOP")
    if s is None:
        raise RuntimeError("GLOP is unavailable")
    params = "max_number_of_iterations: 40000\nmax_deterministic_time: 8\nrandom_seed: 0\nnum_omp_threads: 1\n"
    configure_solver(s, params)
    v = [s.NumVar(lo, hi, "") for lo, hi in lp.bounds]
    for row in lp.rows:
        c = s.RowConstraint(-s.infinity(), row.upper, "")
        for i, a in row.coefficients:
            c.SetCoefficient(v[i], a)
    o = s.Objective()
    for i, a in lp.objective:
        o.SetCoefficient(v[i], a)
    o.SetMaximization()
    status = s.Solve()
    print("glop", status, s.iterations(), o.Value(), flush=True)
    if status != pywraplp.Solver.OPTIMAL:
        raise SystemExit("GLOP did not establish numeric optimum")
    vals = [v.solution_value() for v in v]
    anchors = {i: (0 if x < 0.5 else 1) for i, x in enumerate(vals) if min(abs(x), abs(1 - x)) <= 1e-8}
    snapshot = {
        "lp_sha256": lp.source_sha256,
        "glop_status": status,
        "glop_iterations": s.iterations(),
        "glop_parameters": params,
        "numeric_values_hex": [x.hex() for x in vals],
        "anchors": sorted(anchors.items()),
        "anchor_tolerance": "1e-8",
    }
    with Path("k5-lp-w7-numeric.json.gz").open("xb") as f:
        f.write(gzip.compress(json.dumps(snapshot, sort_keys=True).encode(), mtime=0))
    free = {i: z3.Real(f"x{i}") for i in range(len(vals)) if i not in anchors}
    solver = z3.SolverFor("QF_LRA")
    solver.set(rlimit=4000000, random_seed=0)
    for i, x in free.items():
        lo, hi = lp.bounds[i]
        solver.add(x >= lo, x <= hi)
    for row in lp.rows:
        constant = sum(a * anchors[i] for i, a in row.coefficients if i in anchors)
        terms = [a * free[i] for i, a in row.coefficients if i in free]
        solver.add(z3.Sum(terms) <= row.upper - constant)
    constant = lp.offset + sum(a * anchors[i] for i, a in lp.objective if i in anchors)
    solver.add(z3.Sum([a * free[i] for i, a in lp.objective if i in free]) >= 311 - constant)
    print("anchors", len(anchors), "free", len(free), "rlimit", 4000000, flush=True)
    res = solver.check()
    print("z3", res, "reason", solver.reason_unknown() if res == z3.unknown else "", flush=True)
    out = {
        "lp_sha256": lp.source_sha256,
        "glop_status": status,
        "glop_iterations": s.iterations(),
        "glop_parameters": params,
        "numeric_values_hex": [x.hex() for x in vals],
        "anchors": sorted(anchors.items()),
        "anchor_tolerance": "1e-8",
        "z3_rlimit": 4000000,
        "z3_status": str(res),
        "z3_reason": solver.reason_unknown() if res == z3.unknown else None,
    }
    if res == z3.sat:
        z = solver.model()
        point = [
            Fraction(anchors[i]) if i in anchors else Fraction(z.eval(free[i], model_completion=True).as_fraction())
            for i in range(len(vals))
        ]
        score = verify_witness(lp, point)
        out.update(
            point=[str(x) for x in point],
            objective=str(score),
            fractional_variables=sum(x.denominator > 1 for x in point),
        )
        print("VERIFIED", score, "fractional", out["fractional_variables"], flush=True)
    path = Path("k5-lp-w7-z3.json.gz")
    with path.open("xb") as f:
        f.write(gzip.compress(json.dumps(out, sort_keys=True).encode(), mtime=0))


if __name__ == "__main__":
    main()
