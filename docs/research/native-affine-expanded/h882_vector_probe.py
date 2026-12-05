"""Matched H882 probes on the source with and without the certified vector row."""

from argparse import ArgumentParser
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from cpsat_lab._model import load_model
from endpoint import objective_cap, read_model, require
from expanded_floor import verify_with_exactly_one
from fixed_implementation_retiming import implementation
from prefix import task_list
from h882_vector_service import HERE, SOURCE, TARGET, vector_count
from h882_open_drain import checked_receipt, PRICING_SHA
from optimizer import MAX, linear, new_var
from scripts.research.cpsat_schedule_crossover import hint_values


def at_floor(raw):
    source = cp_model_pb2.CpModelProto.FromString(raw)
    goal = source.objective.vars[0]
    linear(source, "expanded_weighted_core_floor_882", [(goal, 1)], TARGET, MAX)
    floor_digest = sha256(source.SerializeToString(deterministic=True)).hexdigest()
    require(floor_digest == "2534e5916335e398bb9a5c4cd462ba976095d0d0e6fe132d2787b21d453b85d8", "wrong floor row")
    return source


def add_form(source, form, *, limit_shifts):
    offset, coeffs = vector_count(source)
    priced = set(checked_receipt((HERE / "combined-proof.json").read_bytes(), PRICING_SHA)["all_guard_indices"])
    shift = [i for i, value in coeffs.items() if value == -1]
    require(len(shift) == 3816 and len(priced) == 447, "mode set differs")
    new = [row.exactly_one.literals[1] for row in source.constraints if row.HasField("exactly_one")]
    require(set(new) <= priced and len(new) == 124, "incorrect new select-group coverage")
    shift_terms = [(i, 1) for i in shift]
    if form == "named_count":
        total = new_var(source, "total_scalarized_vectors", 0, len(shift))
        linear(source, "define_scalarized_count", [*shift_terms, (total, -1)], 0, 0)
        shift_terms = [(total, 1)]
    if limit_shifts:
        linear(source, "probe_up_to_two_more_shifts", shift_terms, 0, 906)
        linear(source, "probe_use_any_new_fma", [(i, 1) for i in new], 1, len(new))
    if form == "vector":
        linear(source, "h882_all_mode_vector_capacity", list(coeffs.items()), -(1 << 63), 5272 - offset)
    elif form in ("substituted", "named_count"):
        setup = {i for i, c in coeffs.items() if c == 1 and i not in priced}
        require(
            {source.variables[i].name for i in setup} == {"alt_present_2166", "alt_present_2172", "alt_present_12028"},
            "setup count differs",
        )
        common = next(i for i in setup if source.variables[i].name == "alt_present_12028")
        require(offset == 6175 and set(coeffs) == set(shift) | priced | setup, "vector decomposition changed")
        require(all(coeffs[i] == 1 for i in priced | setup), "non-unit priced vector")
        # At this horizon both old setup vectors are compulsory by h882_open_drain.
        linear(
            source, "h882_scalarized_demand", [*shift_terms, *((i, -1) for i in sorted(priced)), (common, -1)], 905, MAX
        )
    else:
        require(form == "source", "unknown form")


def distance_query(raw, form):
    source = at_floor(raw)
    goal = source.objective.vars[0]
    modes, _ = implementation(source, task_list(source), goal)
    hint = hint_values(source)
    require(len(modes) == 4432 and hint[goal] == 883, "unexpected incumbent modes")
    row = source.constraints.add(name="h882_change_any_physical_mode").bool_or
    row.literals.extend(~i if hint[i] else i for i in sorted(modes))
    add_form(source, form, limit_shifts=False)
    if form == "named_count":
        offset = sum(hint[i] for i, c in vector_count(source)[1].items() if c == -1)
        source.solution_hint.vars.append(len(source.variables) - 1)
        source.solution_hint.values.append(offset)
    objective_cap(source, TARGET)
    source.ClearField("objective")
    distance = source.objective
    distance.scaling_factor = 1
    distance.offset = sum(hint[i] for i in modes)
    distance.vars.extend(sorted(modes))
    distance.coeffs.extend(1 - 2 * hint[i] for i in sorted(modes))
    return source


def decision(raw, form):
    source = at_floor(raw)
    source.ClearField("solution_hint")
    objective_cap(source, TARGET)
    source.ClearField("objective")
    add_form(source, form, limit_shifts=True)
    return source


def solve(proto, limit, distance=False):
    solver = cp_model.CpSolver()
    p = solver.parameters
    p.num_workers = 1
    p.random_seed = 0
    if distance:
        p.absolute_gap_limit = p.relative_gap_limit = 0
        p.mip_compute_true_objective_bound = True
        p.stop_after_first_solution = True
    else:
        p.linearization_level = 2
    p.max_deterministic_time = limit
    status = solver.solve(load_model(proto))
    require(status != cp_model.MODEL_INVALID, solver.response_proto.solution_info)
    r = solver.response_proto
    return dict(
        query_sha256=sha256(proto.SerializeToString(deterministic=True)).hexdigest(),
        deterministic_budget=limit,
        status=solver.status_name(status),
        consumed=r.deterministic_time,
        branches=r.num_branches,
        conflicts=r.num_conflicts,
        lp_iterations=r.num_lp_iterations,
    ), list(r.solution)


def main():
    ap = ArgumentParser(description=__doc__)
    ap.add_argument(
        "--distance-search",
        action="store_true",
        help="release the probe assumptions and prefer the incumbent instruction encoding",
    )
    ap.add_argument("--budget", type=float)
    ap.add_argument(
        "--forms",
        nargs="+",
        choices=("source", "vector", "substituted", "named_count"),
    )
    ap.add_argument("--witness-dir", type=Path, help="save any returned assignments in a fresh directory")
    args = ap.parse_args()
    budget = args.budget if args.budget is not None else (8 if args.distance_search else 2)
    require(isfinite(budget) and budget > 0, "expected positive finite deterministic budget")
    if args.witness_dir:
        args.witness_dir.mkdir()
    forms = args.forms or (
        ("source", "vector") if args.distance_search else ("source", "vector", "substituted", "named_count")
    )
    raw = read_model(HERE / "model.pb.gz")
    require(sha256(raw).hexdigest() == SOURCE, "wrong input")
    for form in forms:
        probe = distance_query(raw, form) if args.distance_search else decision(raw, form)
        record, values = solve(probe, budget, args.distance_search)
        if values:
            original = cp_model_pb2.CpModelProto.FromString(raw)
            source_values = values[: len(original.variables)]
            verify_with_exactly_one(original, source_values)
            record["makespan"] = source_values[original.objective.vars[0]]
            payload = json.dumps(source_values).encode()
            record["assignment_sha256"] = sha256(payload).hexdigest()
            if args.witness_dir:
                (args.witness_dir / f"{form}.assignment.json").write_bytes(payload)
        print(json.dumps(dict(form=form, **record)), flush=True)


if __name__ == "__main__":
    main()
