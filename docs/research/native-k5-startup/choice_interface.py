"""Eliminate the detached late selector component of a native K5 prefix."""

from collections import Counter
from itertools import product
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "native-proof-strength"))

from ortools.sat import cp_model_pb2
from cpsat_lab._model import load_model, snapshot
from endpoint import require


def row_indices(row):
    if row.HasField("linear"):
        terms = row.linear.vars
    elif row.HasField("bool_or"):
        terms = (max(x, ~x) for x in row.bool_or.literals)
    else:
        raise ValueError("expected a linear row or a clause in the Boolean prefix")
    return set(terms) | {max(x, ~x) for x in row.enforcement_literal}


def support(component, boundary, hidden):
    """Classify every boundary assignment on the extracted Boolean rows."""
    import z3

    indices = sorted(hidden | set(boundary))
    bits = {i: z3.Bool(f"x{i}") for i in indices}

    def literal(i):
        return bits[i] if i >= 0 else z3.Not(bits[~i])

    clauses = []
    for row in component:
        if row.HasField("bool_or"):
            body = z3.Or([literal(i) for i in row.bool_or.literals])
        else:
            expr = row.linear
            require(len(expr.domain) == 2, "expected a contiguous selector row")
            terms = [
                (bits[v] if c > 0 else z3.Not(bits[v]), abs(c))
                for v, c in zip(expr.vars, expr.coeffs, strict=True)
                if c
            ]
            offset = sum(c for c in expr.coeffs if c < 0)
            maximum = sum(weight for _, weight in terms)
            lo, hi = (x - offset for x in expr.domain)
            if lo == hi:
                body = z3.PbEq(terms, lo)
            else:
                sides = []
                if lo > 0:
                    sides.append(z3.PbGe(terms, lo))
                if hi < maximum:
                    sides.append(z3.PbLe(terms, hi))
                body = z3.And(sides)
        clauses.append(z3.Implies(z3.And([literal(i) for i in row.enforcement_literal]), body))
    extensions = {}
    for mask in product((0, 1), repeat=len(boundary)):
        # Simplify equalities separately under each assignment before SAT search.
        solver = z3.Then("simplify", "propagate-values", "solve-eqs", "pb2bv", "sat").solver()
        solver.add(*clauses, *(bits[i] == bool(v) for i, v in zip(boundary, mask, strict=True)))
        status = solver.check()
        require(status in (z3.sat, z3.unsat), f"unresolved selector interface {mask}")
        if status == z3.sat:
            solution = solver.model()
            extensions[mask] = tuple(
                int(z3.is_true(solution.eval(bits[i], model_completion=True))) for i in sorted(hidden)
            )
            values = dict(zip(sorted(hidden), extensions[mask], strict=True))
            values.update(zip(boundary, mask, strict=True))

            def selected(lit):
                return values[lit] if lit >= 0 else 1 - values[~lit]

            for row in component:
                if not all(selected(lit) for lit in row.enforcement_literal):
                    continue
                if row.HasField("bool_or"):
                    valid = any(selected(lit) for lit in row.bool_or.literals)
                else:
                    expr = row.linear
                    total = sum(c * values[v] for v, c in zip(expr.vars, expr.coeffs, strict=True))
                    valid = expr.domain[0] <= total <= expr.domain[-1]
                require(valid, "Z3 extension failed integer replay of a removed row")
    return extensions


def compress(model, source, symbols):
    proto = cp_model_pb2.CpModelProto.FromString(snapshot(model))
    require(
        {field.name for field, _ in proto.ListFields()} <= {"name", "variables", "constraints"},
        "compress the original unhinted feasibility projection",
    )
    projected = {source.variables[i].name: variable.index for i, variable in symbols["guards"].items()}
    boundary = tuple(projected[f"cse_sub_active_{i}"] for i in range(3))
    hidden = {
        v
        for name, v in projected.items()
        if name.startswith(("select_choice_", "select_fma_extra_", "cse_sub_active_"))
    } - set(boundary)
    require(
        len(hidden) == 576 and hidden == set(range(min(hidden), len(proto.variables))),
        "expected 576 late selector variables in a contiguous suffix",
    )
    require(
        all(list(proto.variables[i].domain) == [0, 1] for i in hidden | set(boundary)), "expected Boolean component"
    )
    retained, component = [], []
    for row in proto.constraints:
        indices = row_indices(row)
        if indices & hidden:
            require(indices <= hidden | set(boundary), "late selectors interact with another prefix coordinate")
            component.append(row)
        else:
            retained.append(row)
    extensions = support(component, boundary, hidden)
    require(set(extensions) == {m for m in product((0, 1), repeat=3) if 1 <= sum(m) <= 2}, "unexpected interface")
    candidate = cp_model_pb2.CpModelProto()
    candidate.CopyFrom(proto)
    del candidate.variables[min(hidden) :]
    del candidate.constraints[:]
    candidate.constraints.extend(retained)
    row = candidate.constraints.add(name="early_active_producers_at_K5").linear
    row.vars.extend(boundary)
    row.coeffs.extend([1] * 3)
    row.domain.extend([1, 2])
    return (
        load_model(candidate),
        boundary,
        extensions,
        {
            "original_variables": len(proto.variables),
            "original_rows": len(proto.constraints),
            "hidden_variables": len(hidden),
            "component_rows": len(component),
            "boundary_indices": list(boundary),
            "rows_by_type": dict(Counter(row.WhichOneof("constraint") for row in component)),
            "masks": ["".join(map(str, m)) for m in sorted(extensions)],
        },
    )


def load_study():
    import importlib.util

    spec = importlib.util.spec_from_file_location("native_k5_startup", Path(__file__).with_name("study.py"))
    study = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(study)
    return study


def replay_prior():
    """Drop and independently reconstruct the detached choices of the archived W6 witness."""
    import json
    from hashlib import sha256

    from prefix_idle import check_assignment

    study = load_study()
    source_model, source, symbols, *_ = study.build(6, True, True)
    compact, boundary, extensions, report = compress(source_model, source[0], symbols)
    _, values = study.read_hint(Path(__file__).with_name("w6-witness.json.gz"), 6)
    check_assignment(source_model, values)
    retained = values[: len(compact.proto.variables)]
    check_assignment(compact, retained)
    mask = tuple(retained[i] for i in boundary)
    lifted = retained + bytes(extensions[mask])
    check_assignment(source_model, lifted)
    print(json.dumps({"width": 6, **report, "replayed_mask": list(mask), "lifted_sha256": sha256(lifted).hexdigest()}))


def compare(budget, archive):
    import gzip
    import json
    from hashlib import sha256

    from ortools.sat.python import cp_model
    from cpsat_lab._model import validate_budget
    from prefix_idle import check_assignment

    validate_budget(budget)
    here = Path(__file__).resolve().parent
    study = load_study()
    original, source, symbols, work, *_ = study.build(7, True, True)
    compact, boundary, extensions, report = compress(original, source[0], symbols)
    old, prior = study.read_hint(here / "w6-witness.json.gz", 7)
    shared = len(compact.proto.variables)
    hints = {}
    required = []
    for family in ("thresholds", "guards", "issues"):
        for key, var in old[family].items():
            current = symbols[family].get(key)
            if current is None or current.index >= shared:
                continue
            hints[current.index] = prior[var.index]
            if family == "issues" and key[1] <= 3 and prior[var.index]:
                required.append(current.index)
    print(
        json.dumps(
            {
                "source_sha256": study.SHA,
                "w6_sha256": sha256((here / "w6-witness.json.gz").read_bytes()).hexdigest(),
                **report,
                "shared_hint_values": len(hints),
                "prior_first_four_positive_issues": len(required),
            }
        ),
        flush=True,
    )
    witnesses = {}
    for label, template in (("original", original), ("interface", compact)):
        for restricted in (False, True):
            model = template.clone()
            for i, val in sorted(hints.items()):
                model.add_hint(model.get_int_var_from_proto_index(i), val)
            if restricted:
                for i in required:
                    model.add(model.get_int_var_from_proto_index(i) == 1)
            solver = cp_model.CpSolver()
            p = solver.parameters
            p.num_workers = 1
            p.random_seed = 0
            p.linearization_level = 2
            p.max_deterministic_time = budget
            status = solver.solve(model)
            response = solver.response_proto
            require(status != cp_model.MODEL_INVALID, response.solution_info)
            result = {
                "arm": label,
                "prior_first_four_fixed": restricted,
                "model_sha256": sha256(snapshot(model)).hexdigest(),
                "status": solver.status_name(status),
                "budget": budget,
                "deterministic_time": response.deterministic_time,
                "branches": response.num_branches,
                "conflicts": response.num_conflicts,
                "lp_iterations": response.num_lp_iterations,
            }
            if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
                values = list(response.solution)
                check_assignment(model, values)
                if label == "interface":
                    values.extend(extensions[tuple(values[v] for v in boundary)])
                check_assignment(original, values)
                result["counted_lanes"] = [sum(solver.value(x) for x in work[t]) for t in range(7)]
                key = f"{label}_{int(restricted)}"
                witnesses[key] = bytes(values).hex()
                result["lifted_assignment_sha256"] = sha256(bytes(values)).hexdigest()
            print(json.dumps(result), flush=True)
    if archive is not None and witnesses:
        with archive.open("xb") as output:
            output.write(gzip.compress(json.dumps(witnesses, sort_keys=True).encode(), mtime=0))


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--budget", type=float, default=12)
    ap.add_argument("--witnesses", type=Path)
    ap.add_argument("--check-w6-lift", action="store_true")
    args = ap.parse_args()
    if args.check_w6_lift:
        replay_prior()
    else:
        compare(args.budget, args.witnesses)
