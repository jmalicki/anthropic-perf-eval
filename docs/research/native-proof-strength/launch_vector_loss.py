"""Prove and expose the additive startup loss of three native scalarization choices."""

import argparse
import gzip
from hashlib import sha256
from itertools import product
import json
from pathlib import Path

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model
from cpsat_lab._model import snapshot
from endpoint import objective_cap, read_model, require
from global_service import geometry
from joint_flow import hint_values, replay
from optimizer import MAX, linear, new_var
from prefix_idle import check_assignment
from startup_compare import unique_variable
from startup_scalar_vector_price import startup_projection
from scripts.research.cpsat_proto_ops import to_solver_model

HERE = Path(__file__).parent
SHA = "2ba06456f1b1cc7217983e36f183c998bd617aa3e7bc210967681ce3330603a7"
TWO_ROWS = "402f122fb34bb4265325059e72d8b5540af86cd4affa47e6def7d10c14e858d6"


def digest(model):
    return sha256(model.SerializeToString(deterministic=True)).hexdigest()


def solver(budget):
    s = cp_model.CpSolver()
    p = s.parameters
    p.num_workers = 1
    p.random_seed = 0
    p.linearization_level = 2
    p.max_deterministic_time = budget
    return s


def launch(raw, bits):
    base, terms, high, _, symbols = startup_projection(raw)
    rows = []
    for mask in product((0, 1), repeat=3):
        model = base.clone()
        for index, value in zip(bits, mask, strict=True):
            model.add(symbols["guards"][index] == value)
        model.maximize(sum(terms["cumul_valu"]))
        s = solver(2)
        status = s.solve(model)
        require(status == cp_model.OPTIMAL, "incomplete four-tick maximum")
        values = list(s.response_proto.solution)
        check_assignment(model, values)
        vector = sum(values[v.index] for v in terms["cumul_valu"])
        require(vector == s.objective_value == s.best_objective_bound == 14 - sum(mask), "unexpected startup price")
        rows.append(
            dict(
                mask=mask,
                vectors=vector,
                status=s.status_name(status),
                budget=2,
                deterministic_time=s.response_proto.deterministic_time,
                model_sha256=sha256(snapshot(model)).hexdigest(),
                assignment_sha256=sha256(bytes(values)).hexdigest(),
            )
        )
    return high, rows


def companion_prices(raw, bits):
    base, terms, _, _, symbols = startup_projection(raw)
    a, v = (sum(terms[k]) for k in ("cumul_alu", "cumul_valu"))
    b0, b1, b2 = (symbols["guards"][i] for i in bits)
    objectives = (
        ("scalar", a - 8 * b0 - 8 * b1, 26),
        ("vector", v + b0 + b1 + b2, 14),
        ("mixed", a + 4 * v - 4 * b0 - 4 * b1 + 4 * b2, 82),
    )
    results = []
    for label, expr, maximum in objectives:
        model = base.clone()
        model.maximize(expr)
        s = solver(3)
        status = s.solve(model)
        require(
            status == cp_model.OPTIMAL and s.objective_value == s.best_objective_bound == maximum,
            "incomplete all-mode startup maximum",
        )
        values = list(s.response_proto.solution)
        check_assignment(model, values)
        av, vv = (sum(values[x.index] for x in terms[k]) for k in ("cumul_alu", "cumul_valu"))
        mask = [values[b.index] for b in (b0, b1, b2)]
        aa, bb, cc = mask
        score = {
            "scalar": av - 8 * aa - 8 * bb,
            "vector": vv + aa + bb + cc,
            "mixed": av + 4 * vv - 4 * aa - 4 * bb + 4 * cc,
        }[label]
        require(score == maximum, "startup witness failed priced objective")
        results.append(
            dict(
                price=label,
                maximum=maximum,
                mask=mask,
                alu=av,
                valu=vv,
                budget=3,
                deterministic_time=s.response_proto.deterministic_time,
                model_sha256=sha256(snapshot(model)).hexdigest(),
            )
        )
    return results


def construct(raw):
    require(sha256(raw).hexdigest() == SHA, "unexpected native export")
    original = cp_model_pb2.CpModelProto.FromString(raw)
    bits = [unique_variable(original, f"shift_{i}") for i in (10, 11, 12)]
    high, proofs = launch(raw, bits)
    m, s, optional, drain, vtotal = geometry(raw)
    (definition,) = [row for row in original.constraints if row.name == "total_shifted_ops_definition"]
    coefficients = dict(zip(definition.linear.vars, definition.linear.coeffs, strict=True))
    require(
        len(coefficients) == len(definition.linear.vars) == 3817
        and coefficients.pop(s) == -1
        and set(coefficients.values()) == {1}
        and set(bits) <= coefficients.keys()
        and all(list(original.variables[i].domain) == [0, 1] for i in coefficients),
        "expected native sum of 3,816 original shift Booleans including the three launch shifts",
    )
    require(
        list(original.variables[m].domain) == [878, high]
        and high == 12027
        and drain["interval"] == [high - 3, high]
        and drain["three_clock_arithmetic_upper"] == 64
        and vtotal == 6177
        and len(optional) == 323
        and all(r >= 4 and tail >= 4 for r, tail in optional.values()),
        "resource geometry changed",
    )
    terms = [(m, 6), (s, 1), *((i, -1) for i in sorted(optional))]
    base = cp_model_pb2.CpModelProto.FromString(raw)
    linear(base, "relative_global_arithmetic_service", [(m, 60), *((i, -8) for i in sorted(optional))], 52877, MAX)
    linear(base, "relative_global_vector_service", terms, 6197, MAX)
    require(digest(base) == TWO_ROWS, "expected the published two-row comparator")
    linear(base, "first_issue_vector_price", [*terms, (bits[0], -1)], 6197, MAX)
    lifted = cp_model_pb2.CpModelProto()
    lifted.CopyFrom(base)
    linear(lifted, "three_launch_vector_price", [*terms, *((i, -1) for i in bits)], 6197, MAX)
    values = hint_values(original)
    require(not replay(lifted, values)["violations"], "883 donor failed augmented source replay")
    return base, lifted, bits, s, sorted(optional), proofs


def coordinates(template, bits, shifts, opts, use_counts):
    q = cp_model_pb2.CpModelProto()
    q.CopyFrom(template)
    hint = hint_values(q)
    k = new_var(q, "measured_optional_jobs", 0, len(opts), sum(hint[i] for i in opts))
    linear(q, "measure_optional", [(k, 1), *((i, -1) for i in opts)], 0, 0)
    rest = new_var(q, "measured_other_shifts", 0, 3813, hint[shifts] - sum(hint[i] for i in bits))
    linear(q, "measure_other_shifts", [(rest, 1), (shifts, -1), *((i, 1) for i in bits)], 0, 0)
    if use_counts:
        linear(q, "priced_shift_counts", [(unique_variable(q, "makespan"), 6), (rest, 1), (k, -1)], 6197, MAX)
    return q, k, rest


def root(template, bits, shifts, opts, condition, use_counts=False):
    q, k, rest = coordinates(template, bits, shifts, opts, use_counts)
    objective_cap(q, 882)
    q.ClearField("objective")
    q.ClearField("solution_hint")
    if condition:
        linear(q, "K2", [(k, 1)], 2, 2)
        linear(q, "S907", [(shifts, 1)], 907, 907)
    s = solver(4)
    p = s.parameters
    p.keep_all_feasible_solutions_in_presolve = True
    p.fill_tightened_domains_in_response = True
    p.stop_after_root_propagation = True
    status = s.solve(to_solver_model(q))
    r = s.response_proto
    require(
        status != cp_model.MODEL_INVALID and len(r.tightened_variables) == len(q.variables),
        "missing original root domains",
    )
    return dict(
        query_sha256=digest(q),
        status=s.status_name(status),
        budget=4,
        deterministic_time=r.deterministic_time,
        branches=r.num_branches,
        domains={q.variables[i].name: list(r.tightened_variables[i].domain) for i in [*bits, k, rest, shifts]},
    )


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("output", type=Path, help="new directory for the source proof and six matched root measurements")
    ap.add_argument("--export", choices=("direct", "counts"), help="also save the uncapped optimization model")
    args = ap.parse_args()
    args.output.mkdir()
    base, lifted, bits, s, opts, proofs = construct(read_model(HERE / "native-control.pb.gz"))
    prices = companion_prices(read_model(HERE / "native-control.pb.gz"), bits)
    count_model, _, _ = coordinates(base, bits, s, opts, True)
    require(
        not replay(count_model, hint_values(count_model))["violations"], "883 donor failed count formulation replay"
    )
    if args.export:
        chosen = lifted if args.export == "direct" else count_model
        with (args.output / f"{args.export}.pb.gz").open("xb") as f:
            f.write(gzip.compress(chosen.SerializeToString(deterministic=True), mtime=0))
    (args.output / "launch.json").write_text(
        json.dumps(
            dict(
                source_sha256=SHA,
                base_sha256=digest(base),
                candidate_sha256=digest(lifted),
                count_model_sha256=digest(count_model),
                proofs=proofs,
                companion_prices=prices,
            ),
            indent=2,
        )
        + "\n"
    )
    for cond in (False, True):
        for label, arm in (("base", base), ("lifted", lifted), ("counts", base)):
            result = root(arm, bits, s, opts, cond, label == "counts")
            result.update(arm=label, fixed_k2_s907=cond)
            print(json.dumps(result), flush=True)
            (args.output / f"{label}-{int(cond)}.json").write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    main()
