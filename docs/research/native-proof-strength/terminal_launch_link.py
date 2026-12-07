"""Expose a verified weighted arithmetic endpoint implication to the full native model."""

import argparse
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
import json
from math import isfinite
from pathlib import Path

from ortools.sat.python import cp_model

from composite_decision import digest, verified_candidates
from endpoint import read_model, require
from joint_flow import hint_values, replay
from middle_vacancies import audit
from optimizer import MAX, MIN, linear, new_var, store_event
from scripts.research.cpsat_proto_ops import to_solver_model
from scripts.research.solver_budget import budget_stop
from startup_compare import unique_variable
from terminal_ancestry_cut import equality_flag

HERE = Path(__file__).resolve().parent
K5 = HERE.parent / "native-k5-startup"


def load_audit(raw):
    spec = spec_from_file_location("native_load_clock_audit", K5 / "load_clock_audit.py")
    require(spec is not None and spec.loader is not None, "missing load clock checker")
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    proof = module.clock_audit(raw)
    archived = json.loads((K5 / "load-clocks.json").read_text())
    require(json.loads(json.dumps(proof)) == archived, "load clock proof differs")
    return proof


def build(raw):
    report, goal, stores, charged = audit(raw)
    proof = load_audit(raw)
    certain = [r for r in report["cases"] if r["weighted_vacancies_upper"] == 3]
    require(
        [(r["charged"], r["penultimate_stores"], r["final_stores"]) for r in certain]
        == [(r["k"], r["stores_880"], r["stores_881"]) for r in proof["tight_terminal_cases"]],
        "terminal cases differ from launch proof",
    )
    source, _, model = verified_candidates(raw, json.loads((HERE / "composite-rows.json").read_text()))
    original_hint = hint_values(source)
    require(original_hint[goal] == 883 and not replay(source, original_hint)["violations"], "invalid source hint")
    hint = dict(enumerate(hint_values(model)))
    short = equality_flag(model, "terminal_launch_h882", [(goal, 1)], 882, hint)
    terms = []
    for tick, weight in ((880, 1), (881, 3)):
        terms.extend((store_event(model, hint, clock, tick), weight) for clock in stores[tick])
    require(set(charged.values()) == {8} and all(i >= 0 for i in charged), "unexpected optional charges")
    terms.extend((i, -1) for i in sorted(charged))
    linear(model, "terminal_launch_staircase", terms, 3, MAX, short)
    tight = equality_flag(model, "terminal_launch_tight_store_credit", terms, 3, dict(enumerate(hint_values(model))))
    indices = {}
    for group, limits in (
        ("required_load_dates", lambda date: (date, date)),
        ("required_vector_dates", lambda date: (date, date)),
        ("additional_clock_upper_bounds", lambda date: (MIN, date)),
        ("postponed_clock_lower_bounds", lambda date: (date, MAX)),
    ):
        for name, date in proof[group].items():
            indices[name] = (unique_variable(model, name), *limits(date))
    candidate = type(model)()
    candidate.CopyFrom(model)
    for name, (index, lower, upper) in indices.items():
        linear(candidate, f"terminal_launch_{name}", [(index, 1)], lower, upper, short)
        candidate.constraints[-1].enforcement_literal.append(tight)
    require(
        candidate.variables == model.variables
        and candidate.objective == model.objective
        and candidate.solution_hint == model.solution_hint
        and list(candidate.constraints[: len(model.constraints)]) == list(model.constraints),
        "launch link changed the comparator",
    )
    require(
        all(not replay(p, hint_values(p))["violations"] for p in (model, candidate)),
        "full original hint does not extend",
    )
    return model, candidate, short, tight, indices


def run(model, budget, short, tight, indices, query):
    if query != "unrestricted":
        model.ClearField("objective")
        model.ClearField("solution_hint")
        linear(model, "test_h882", [(short, 1)], 1, 1)
        if query != "root-free":
            linear(model, "test_tight_store_credit", [(tight, 1)], 1, 1)
        if query == "escape":
            clock = indices["c24"][0]
            linear(model, "test_c24_escape", [(clock, 1)], 2, MAX)
    solver = cp_model.CpSolver()
    p = solver.parameters
    p.num_workers = 1
    p.random_seed = 0
    p.linearization_level = 2
    p.max_deterministic_time = budget
    p.max_time_in_seconds = 180
    if query.startswith("root"):
        p.stop_after_root_propagation = True
        p.keep_all_feasible_solutions_in_presolve = True
        p.fill_tightened_domains_in_response = True
    events = []
    solver.best_bound_callback = events.append
    status = solver.status_name(solver.solve(to_solver_model(model)))
    r = solver.response_proto
    require(status != "MODEL_INVALID", r.solution_info)
    if r.solution:
        require(not replay(model, list(r.solution))["violations"], "solver assignment violates a model row")
    return {
        "model_sha256": digest(model),
        "status": status,
        "stop": budget_stop(status, r.deterministic_time, budget, r.wall_time, 180),
        "budget": budget,
        "consumed": r.deterministic_time,
        "incumbent": r.objective_value if r.solution and query == "unrestricted" else None,
        "best_bound": events[-1] if events else None,
        "branches": r.num_branches,
        "conflicts": r.num_conflicts,
        "root_clock_domains": {n: list(r.tightened_variables[i].domain) for n, (i, _, _) in indices.items()}
        if len(r.tightened_variables) == len(model.variables)
        else None,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--budget", type=float, default=2)
    parser.add_argument("--query", choices=("root", "root-free", "escape", "unrestricted"), action="append")
    parser.add_argument("--check", action="store_true", help="verify certificates and the complete source hint")
    args = parser.parse_args()
    require(isfinite(args.budget) and args.budget > 0, "expected finite positive budget")
    raw = read_model(HERE / "native-control.pb.gz")
    baseline, candidate, short, tight, indices = build(raw)
    proof = {
        "source_sha256": sha256(raw).hexdigest(),
        "baseline_sha256": digest(baseline),
        "candidate_sha256": digest(candidate),
        "original_hint_replayed": True,
        "linked_clocks": sorted(indices),
        "additional_rows": len(candidate.constraints) - len(baseline.constraints),
    }
    print(json.dumps(proof), flush=True)
    if args.check:
        return
    for query in args.query or ["root", "unrestricted"]:
        for label, template in (("composite_and_terminal_staircase", baseline), ("plus_launch_link", candidate)):
            model = type(template)()
            model.CopyFrom(template)
            result = run(model, args.budget, short, tight, indices, query)
            print(json.dumps({"arm": label, "query": query, **result}), flush=True)


if __name__ == "__main__":
    main()
