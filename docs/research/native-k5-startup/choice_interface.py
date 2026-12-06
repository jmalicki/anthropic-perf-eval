"""Eliminate the detached late selector component of a native K5 prefix."""

from collections import Counter
from itertools import product
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "native-proof-strength"))

from ortools.sat import cp_model_pb2
from cpsat_lab import project_boolean_separator
from cpsat_lab._model import load_model, snapshot
from endpoint import require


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
    # Removing rows renumbers them. This projection uses no constraint-index references.
    require(
        all(row.WhichOneof("constraint") in {"linear", "bool_or"} for row in proto.constraints),
        "expected a linear row or a clause in the Boolean prefix",
    )
    projection = project_boolean_separator(proto, hidden=hidden, boundary=boundary)
    require(projection.complete, f"unresolved selector interface masks {projection.unresolved_masks}")
    component = projection.audit.rows
    removed = {row.index for row in component}
    retained = [row for index, row in enumerate(proto.constraints) if index not in removed]
    extensions = projection.extensions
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
            "rows_by_type": dict(Counter(row.kind for row in component)),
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
