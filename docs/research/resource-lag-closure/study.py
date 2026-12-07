"""Replay the resource inequalities against all native choices and test them in CP-SAT."""

import argparse
from collections import Counter
import gzip
from hashlib import sha256
import json
from pathlib import Path

import ortools
from ortools.sat import cp_model_pb2 as pb
from ortools.sat.python import cp_model

from cpsat_lab import ResourceLagStep, replay_resource_lags
from cpsat_lab._model import load_model, validate_budget

from native_input import HERE, SOURCE, assumptions, choices

MAX = (1 << 63) - 1


def add_side(model, terms, lower):
    row = model.constraints.add(name="checked_resource_lag").linear
    for v, c in terms:
        if v != -1:
            row.vars.append(v)
            row.coeffs.append(c)
    row.domain.extend((lower, MAX))


def compress(rows, raw):
    pairs = choices(pb.CpModelProto.FromString(raw))
    if [r["mask"] for r in rows] != list(range(1 << len(pairs))):
        raise ValueError("expected one discovery record per complete choice")
    inner = sorted({tuple(s) for r in rows for s in r["steps"][:-1]})
    finals = sorted({tuple(r["steps"][-1]) for r in rows})
    return {
        "source_sha256": sha256(raw).hexdigest(),
        "intermediate_steps": inner,
        "final_steps": finals,
        "cases": [
            {"mask": r["mask"], "final": finals.index(tuple(r["steps"][-1])), "rounds": r["rounds"]} for r in rows
        ],
    }


def price_bounds(bounds):
    # Every returned row is tested on every case before it can enter the model.
    max_k = (len(bounds) - 1).bit_count()
    candidates = []
    for slope in range(max(bounds) - min(bounds) + 1):
        intercept = min(b - slope * m.bit_count() for m, b in enumerate(bounds))
        covered = {m for m, b in enumerate(bounds) if intercept + slope * m.bit_count() == b}
        candidates.append((intercept, slope, covered))
    remaining = set(range(len(bounds)))
    rows = []
    while remaining:
        intercept, slope, covered = max(candidates, key=lambda x: len(x[2] & remaining))
        if not remaining.intersection(covered):
            raise ValueError("the discovered case floors have no exact integer count envelope")
        rows.append((intercept, slope))
        remaining -= covered
    if any(max(a + b * m.bit_count() for a, b in rows) != v for m, v in enumerate(bounds)) or max_k == 0:
        raise ValueError("invalid count envelope")
    return rows


def verify(raw, certificate):
    model = pb.CpModelProto.FromString(raw)
    if sha256(raw).hexdigest() != certificate["source_sha256"]:
        raise ValueError("wrong source")
    pairs = choices(model)
    (end,) = model.objective.vars
    if any(len(p) != 2 or min(p) < 0 for p in pairs) or len({g for p in pairs for g in p}) != 2 * len(pairs):
        raise ValueError("expected independent binary exactly-one groups")
    inner = [ResourceLagStep(*row) for row in certificate["intermediate_steps"]]
    replay_resource_lags(raw, steps=inner)
    for s in inner:
        add_side(model, [(s.target, 1), (s.source, -1)], s.minimum_lag)
    augmented = model.SerializeToString(deterministic=True)
    if [r["mask"] for r in certificate["cases"]] != list(range(1 << len(pairs))):
        raise ValueError("case split is incomplete")
    bounds = []
    for case in certificate["cases"]:
        s = ResourceLagStep(*certificate["final_steps"][case["final"]])
        if (s.source, s.target) != (-1, end):
            raise ValueError("final step must bound the actual makespan")
        replay_resource_lags(augmented, guards=assumptions(pairs, case["mask"]), steps=(s,))
        bounds.append(s.minimum_lag)
    return augmented, price_bounds(bounds), Counter(bounds)


def verified_hint(raw):
    directory = HERE.parent / "native-load-order-repair"
    assignment = json.loads(gzip.decompress((directory / "assignments.json.gz").read_bytes()))["positive_work"]
    receipt = (directory / "physical.json").read_bytes()
    if sha256(receipt).hexdigest() != "4e9ea54ad044239bd8af6214fa38eba32ac1842d4b4a5f1c4d46a060b5c3e45e":
        raise ValueError("unexpected physical replay receipt")
    physical = json.loads(receipt)
    digest = sha256(json.dumps(assignment, separators=(",", ":")).encode()).hexdigest()
    m = pb.CpModelProto.FromString(raw)
    (end,) = m.objective.vars
    if (
        physical["model_sha256"] != sha256(raw).hexdigest()
        or digest != physical["assignment_sha256"]
        or len(assignment) != len(m.variables)
        or assignment[end] != physical["replay"]["cycles"]
    ):
        raise ValueError("unexpected native donor")
    return tuple(assignment)


def search(raw, suffix, prices, mode, budget, root, assignment):
    m = pb.CpModelProto.FromString(suffix if "lags" in mode else raw)
    (end,) = m.objective.vars
    if "price" in mode:
        for a, b in prices:
            add_side(m, [(end, 1)] + [(p[1], -b) for p in choices(m) if b], a)
    m.ClearField("solution_hint")
    m.solution_hint.vars.extend(range(len(assignment)))
    m.solution_hint.values.extend(assignment)
    model = load_model(m)
    if error := model.validate():
        raise ValueError(error)
    solver = cp_model.CpSolver()
    par = solver.parameters
    par.num_workers = 1
    par.random_seed = 0
    par.linearization_level = 2
    par.max_deterministic_time = budget
    par.stop_after_root_propagation = root
    status = solver.solve(model)
    if status in (cp_model.MODEL_INVALID, cp_model.INFEASIBLE):
        raise ValueError("the checked donor was excluded")
    has = status in (cp_model.OPTIMAL, cp_model.FEASIBLE)
    return {
        "formulation": mode,
        "root_only": root,
        "status": solver.status_name(status),
        "bound": solver.best_objective_bound,
        "incumbent": solver.objective_value if has else None,
        "deterministic": solver.response_proto.deterministic_time,
        "branches": solver.num_branches,
        "conflicts": solver.num_conflicts,
        "model_sha256": sha256(m.SerializeToString(deterministic=True)).hexdigest(),
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--compress", type=Path, help="compress the complete JSON-lines discovery output")
    p.add_argument("--solve", action="store_true")
    p.add_argument("--budget", type=float, default=3)
    args = p.parse_args()
    validate_budget(args.budget)
    raw = gzip.decompress(SOURCE.read_bytes())
    if args.compress is not None:
        result = compress([json.loads(x) for x in args.compress.read_text().splitlines()], raw)
    else:
        proof = json.loads((HERE / "proof.json").read_bytes())
        augmented, prices, hist = verify(raw, proof)
        result = {
            "source_sha256": proof["source_sha256"],
            "unconditional_inner_lags": len(proof["intermediate_steps"]),
            "case_floors": dict(hist),
            "prices": prices,
            "ortools": ortools.__version__,
        }
        if args.solve:
            assignment = verified_hint(raw)
            result.update(
                workers=1,
                seed=0,
                linearization_level=2,
                deterministic_budget=args.budget,
                results=[
                    search(raw, augmented, prices, m, args.budget, root, assignment)
                    for root in (True, False)
                    for m in ("source", "lags", "price", "lags+price")
                ],
            )
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
