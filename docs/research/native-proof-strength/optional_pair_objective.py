"""Compare factored optional ALU windows on the original native objective."""

import argparse
from collections import Counter
import gzip
from hashlib import sha256
import json
import math
from pathlib import Path

import ortools
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from cpsat_lab.optional_lags import find_optional_windows
from cpsat_lab.window_screen import screen_optional_windows
from endpoint import WEIGHTED_CAPACITY, read_model, require
from global_service import geometry
from joint_flow import hint_values, replay
from optimizer import MAX, MIN, linear
from scripts.research.cpsat_proto_ops import to_solver_model

HERE = Path(__file__).resolve().parent
SOURCE = "2ba06456f1b1cc7217983e36f183c998bd617aa3e7bc210967681ce3330603a7"
BASELINE = "402f122fb34bb4265325059e72d8b5540af86cd4affa47e6def7d10c14e858d6"
ROW_KEYS = "a6ebea02cc47dab5c49fd20446796e3c11556addc14cf506f14ad674d28f20a5"
SCREENED_ROW_KEYS = "4f5ecaeb0de89fb54b61036336f1599832e9461042ea015a607e4cd9a637e516"


def digest(model):
    return sha256(model.SerializeToString(deterministic=True)).hexdigest()


def two_row_baseline(source, raw, certificate):
    require(certificate["source_sha256"] == SOURCE, "global service certificate names a different source")
    makespan, shifts, optional, _, _ = geometry(raw)
    original = cp_model_pb2.CpModelProto()
    original.CopyFrom(source)
    ordered = sorted(optional)
    linear(
        original,
        "relative_global_arithmetic_service",
        [(makespan, WEIGHTED_CAPACITY), *((g, -8) for g in ordered)],
        certificate["arithmetic_rhs"],
        MAX,
    )
    linear(
        original,
        "relative_global_vector_service",
        [(makespan, 6), (shifts, 1), *((g, -1) for g in ordered)],
        certificate["vector_rhs"],
        MAX,
    )
    require(digest(original) == certificate["candidate_sha256"] == BASELINE, "global service baseline differs")
    require(
        list(source.objective.vars) == [makespan] and list(source.objective.coeffs) == [1],
        "unexpected native objective",
    )
    return original, makespan


def paths_lag(source, rows, start, end, guard):
    """Independently chain the cited linear rows in their original orientation."""
    require(bool(rows), "empty difference path")
    clock, total = start, 0
    for i in rows:
        constraint = source.constraints[i]
        row = constraint.linear
        require(
            constraint.HasField("linear")
            and list(constraint.enforcement_literal) in ([], [guard])
            and len(row.vars) == 2
            and set(row.coeffs) == {-1, 1},
            "invalid source difference row",
        )
        plus, minus = row.vars if row.coeffs[0] == 1 else row.vars[::-1]
        if clock == minus:
            clock, lag = plus, row.domain[0]
        else:
            require(clock == plus, "disconnected source difference path")
            clock, lag = minus, -row.domain[-1]
        require(lag >= 0, "unexpected negative edge in scanner proof")
        total += lag
    require(clock == end and total >= 1, "source path does not prove its endpoint lag")


def nonredundant_windows(raw, windows, donor):
    selected = screen_optional_windows(raw, windows=windows, potential=donor, minimum_lag=3).survives
    doubled_lag = screen_optional_windows(raw, windows=selected, potential=donor, minimum_lag=2)
    require(
        not doubled_lag.survives and len(doubled_lag.path_only) == len(selected),
        "an affine window lacks the expected unconditional two-tick lag",
    )
    return selected


def compact_windows(source, baseline, raw, donor, screened, affine_only):
    (resource_id,) = (i for i, c in enumerate(source.constraints) if c.name == "cumul_alu")
    c = source.constraints[resource_id]
    resource = c.cumulative
    require(
        c.HasField("cumulative") and not c.enforcement_literal and not resource.capacity.vars, "unexpected ALU resource"
    )
    capacity = resource.capacity.offset
    demand = dict(zip(resource.intervals, resource.demands, strict=True))
    windows = find_optional_windows(raw, cumulative=resource_id)
    require(len(windows) == 1570, "scanner window census changed")
    if screened:
        windows = nonredundant_windows(raw, windows, donor)
    model = None
    if not affine_only:
        model = cp_model_pb2.CpModelProto()
        model.CopyFrom(baseline)
    affine = None
    if screened:
        affine = cp_model_pb2.CpModelProto()
        affine.CopyFrom(baseline)
    pair_keys = sha256()
    pair_keys.update(b"[")
    pairs = lanes = groups = 0
    max_groups = 0
    previous = (-1, -1)
    for window in windows:
        before, after = window.before, window.after
        require(
            previous < (before, after) and before != after and window.capacity == capacity, "invalid scanner window"
        )
        previous = (before, after)
        coefficients = Counter()
        constant = 0
        seen = set()
        guards = [g for g, _ in window.groups]
        require(guards == sorted(set(guards)), "unexpected duplicate group guard")
        for guard, paths in window.groups:
            variable = max(guard, ~guard)
            require(list(source.variables[variable].domain) == [0, 1], "window literal is not an original Boolean")
            for lane in paths:
                require(lane.interval not in seen and lane.interval in demand, "invalid or duplicated resource lane")
                seen.add(lane.interval)
                row = source.constraints[lane.interval]
                interval = row.interval
                d = demand[lane.interval]
                require(
                    row.HasField("interval")
                    and list(row.enforcement_literal) == [guard]
                    and not d.vars
                    and d.offset == 1
                    and not interval.size.vars
                    and interval.size.offset == 1
                    and len(interval.start.vars) == 1
                    and list(interval.start.coeffs) == [1]
                    and interval.start.offset == 0
                    and interval.end.vars == interval.start.vars
                    and list(interval.end.coeffs) == [1]
                    and interval.end.offset == 1,
                    "scanner lane is not an exact guarded unit issue",
                )
                issue = interval.start.vars[0]
                paths_lag(source, lane.release_rows, before, issue, guard)
                paths_lag(source, lane.deadline_rows, issue, after, guard)
            width = len(paths)
            require(0 < width <= capacity, "invalid lane count")
            if guard >= 0:
                coefficients[variable] += width
            else:
                coefficients[variable] -= width
                constant += width
            groups += 1
            lanes += width
        max_groups = max(max_groups, len(guards))
        for pair in window.pairs():
            if pairs:
                pair_keys.update(b",")
            pair_keys.update(json.dumps([before, after, *pair.literals], separators=(",", ":")).encode())
            pairs += 1
        name = f"optional_alu_window_{before}_{after}"
        span = [(after, 1), (before, -1)]
        if affine is not None:
            require(len(guards) == 2 and len(seen) > capacity, "affine window requires two conflicting bundles")
            mode_terms = [(max(guard, ~guard), -1 if guard >= 0 else 1) for guard in guards]
            linear(affine, f"{name}_affine", span + mode_terms, 1 + sum(guard < 0 for guard in guards), MAX)
        if model is None:
            continue
        short = len(model.variables)
        model.variables.add(name=name, domain=[0, 1])
        model.solution_hint.vars.append(short)
        model.solution_hint.values.append(int(donor[after] - donor[before] <= 2))
        linear(model, f"{name}_short", span, MIN, 2, short)
        linear(model, f"{name}_long", span, 3, MAX, ~short)
        linear(
            model,
            f"{name}_capacity",
            sorted((i, k) for i, k in coefficients.items() if k),
            MIN,
            capacity - constant,
            short,
        )
    pair_keys.update(b"]")
    expected = (SCREENED_ROW_KEYS, 544, 544) if screened else (ROW_KEYS, 1570, 132880)
    require(
        (pair_keys.hexdigest(), len(windows), pairs) == expected, "scanner result changed from the finalized census"
    )
    require(not replay(baseline, donor)["violations"], "baseline replay rejected the shared starting incumbent")
    if model is not None:
        original_count = len(baseline.variables)
        hint_count = len(baseline.solution_hint.vars)
        require(
            model.objective == baseline.objective
            and model.variables[:original_count] == list(baseline.variables)
            and model.constraints[: len(baseline.constraints)] == list(baseline.constraints)
            and model.solution_hint.vars[:hint_count] == list(baseline.solution_hint.vars)
            and model.solution_hint.values[:hint_count] == list(baseline.solution_hint.values)
            and not replay(model, hint_values(model))["violations"],
            "benchmark changed original constraints or rejected the shared starting incumbent",
        )
    if affine is not None:
        require(
            len(affine.constraints) == len(baseline.constraints) + len(windows)
            and affine.variables == baseline.variables
            and affine.objective == baseline.objective
            and affine.solution_hint == baseline.solution_hint
            and not replay(affine, donor)["violations"],
            "affine assembly changed original coordinates or rejected the incumbent",
        )
    return (
        model,
        affine,
        {
            "alu_row_index": resource_id,
            "pair_lags": pairs,
            "ordered_row_keys_sha256": pair_keys.hexdigest(),
            "windows": len(windows),
            "group_certificates": groups,
            "lane_uses_verified": lanes,
            "max_groups_per_window": max_groups,
            "added_booleans": 0 if affine_only else len(windows),
            "added_constraints": len(windows) if affine_only else 3 * len(windows),
        },
    )


class IncumbentTrace(cp_model.CpSolverSolutionCallback):
    def __init__(self, events):
        super().__init__()
        self.events = events

    def on_solution_callback(self):
        self.events.append(
            {
                "event": "incumbent",
                "value": self.objective_value,
                "bound_at_incumbent": self.best_objective_bound,
                "deterministic_time": self.deterministic_time,
            }
        )


def solve(name, model, source, makespan, budget, witness_dir, trace=False):
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = budget
    observed_bound = None
    events = []

    def record_bound(bound):
        nonlocal observed_bound
        if math.isfinite(bound):
            observed_bound = bound
            if trace:
                events.append({"event": "bound", "value": bound})

    solver.best_bound_callback = record_bound
    callback = IncumbentTrace(events) if trace else None
    status = solver.status_name(solver.solve(to_solver_model(model), callback))
    response = solver.response_proto
    require(status != "MODEL_INVALID", response.solution_info)
    incumbent = None
    best_bound = observed_bound
    original_replay = False
    if status in ("OPTIMAL", "FEASIBLE"):
        values = list(response.solution)
        original = values[: len(source.variables)]
        incumbent = original[makespan]
        best_bound = response.best_objective_bound
        require(
            incumbent == response.objective_value
            and not replay(source, original)["violations"]
            and not replay(model, values)["violations"],
            "solver assignment failed exact source replay",
        )
        original_replay = True
        if incumbent < hint_values(source)[makespan]:
            with gzip.open(witness_dir / f"{name}-improving-witness.json.gz", "xt") as output:
                json.dump(original, output)
    print(
        json.dumps(
            {
                "arm": name,
                "sha256": digest(model),
                "status": status,
                "incumbent": incumbent,
                "original_replay": original_replay,
                "best_objective_bound": best_bound,
                "deterministic_time": response.deterministic_time,
                "branches": response.num_branches,
                "conflicts": response.num_conflicts,
                "restarts": response.num_restarts,
                "integer_propagations": response.num_integer_propagations,
                "binary_propagations": response.num_binary_propagations,
                "lp_iterations": response.num_lp_iterations,
                **({"callback_events": events} if trace else {}),
            }
        ),
        flush=True,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("certificate", type=Path)
    parser.add_argument("--verify-only", action="store_true")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--screened-only", action="store_true", help="solve both screened window representations")
    modes.add_argument(
        "--baseline-affine", action="store_true", help="compare the baseline with the screened affine rows"
    )
    parser.add_argument("--budget", type=float, default=4)
    parser.add_argument("--witness-dir", type=Path, default=HERE)
    args = parser.parse_args()
    require(math.isfinite(args.budget) and args.budget > 0, "expected positive deterministic budget")
    raw = read_model(args.source)
    require(sha256(raw).hexdigest() == SOURCE, "unexpected original native source")
    source = cp_model_pb2.CpModelProto.FromString(raw)
    baseline, makespan = two_row_baseline(source, raw, json.loads(args.certificate.read_bytes()))
    compact, affine, statistics = compact_windows(
        source, baseline, raw, hint_values(source), args.screened_only or args.baseline_affine, args.baseline_affine
    )
    candidate = affine if args.baseline_affine else compact
    print(
        json.dumps(
            {
                "source_sha256": SOURCE,
                "baseline_sha256": BASELINE,
                "candidate_sha256": digest(candidate),
                "baseline_bytes": baseline.ByteSize(),
                "candidate_bytes": candidate.ByteSize(),
                "original_hint_coordinates": len(source.solution_hint.vars),
                "ortools_version": ortools.__version__,
                "num_workers": 1,
                "random_seed": 0,
                "deterministic_budget_per_arm": args.budget,
                **statistics,
            }
        ),
        flush=True,
    )
    if affine is not None:
        print(
            json.dumps(
                {
                    "affine_sha256": digest(affine),
                    "affine_bytes": affine.ByteSize(),
                    "windows": statistics["windows"],
                    "added_constraints": statistics["windows"],
                    "added_booleans": 0,
                    "source_plain_lag": 2,
                }
            ),
            flush=True,
        )
    if args.verify_only:
        return
    if args.baseline_affine:
        solve("global_service", baseline, source, makespan, args.budget, args.witness_dir, trace=True)
        solve(
            "global_service_plus_screened_affine", affine, source, makespan, args.budget, args.witness_dir, trace=True
        )
    elif args.screened_only:
        solve("global_service_plus_screened_windows", candidate, source, makespan, args.budget, args.witness_dir)
        solve("global_service_plus_screened_affine", affine, source, makespan, args.budget, args.witness_dir)
    else:
        solve("global_service", baseline, source, makespan, args.budget, args.witness_dir)
        solve("global_service_plus_compact_windows", candidate, source, makespan, args.budget, args.witness_dir)


if __name__ == "__main__":
    main()
