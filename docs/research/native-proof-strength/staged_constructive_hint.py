"""Test fixed-implementation preparation followed by open optional-window search."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

import ortools
from ortools.sat import cp_model_pb2

from endpoint import require
from fixed_implementation_retiming import fixed_formulation, implementation
from mandatory_issue_window import certify
from optional_pair_reduced_calibration import make_candidate
from prefix import task_list
from scripts.research.cpsat_schedule_crossover import hint_values, verify_assignment
from staged_compiler_proof import bounded, model_hash, optimize
from threshold_objective import makespan_index

HERE = Path(__file__).resolve().parent
BASELINE = HERE / "staged-compiler-proof.json"
BASELINE_SHA = "a9a59ef6029d106292790009fdaf8e2235ca9e6219b44175f35c0a5bfb3f2893"
TOTAL, PREPARE = 8.0, 2.0


def with_hint(proto, values):
    hinted = cp_model_pb2.CpModelProto()
    hinted.CopyFrom(proto)
    hinted.ClearField("solution_hint")
    hinted.solution_hint.vars.extend(range(len(values)))
    hinted.solution_hint.values.extend(values)
    verify_assignment(hinted, values)
    check = cp_model_pb2.CpModelProto()
    check.CopyFrom(hinted)
    check.solution_hint.CopyFrom(proto.solution_hint)
    require(check == proto, "receiving model changed beyond its complete hint")
    return hinted


def trial(control):
    case, seed = control["case"], control["seed"]
    raw, search, audit = make_candidate(case)
    digest = sha256(raw).hexdigest()
    require(
        digest == control["source_sha256"] and model_hash(search) == control["search_model_sha256"],
        "source or open formulation differs from the matched control",
    )
    source = cp_model_pb2.CpModelProto.FromString(raw)
    goal = makespan_index(source)
    hint = hint_values(source)
    verify_assignment(source, hint)
    require(hint[goal] == control["original_hint"], "ordinary hint differs from the matched control")
    tasks = task_list(source)
    engines = sorted({engine for engine, _, guard in tasks if guard is None})
    floor = max(certify(source, engine)[1]["floor"] for engine in engines)
    require(floor == control["certificate"]["floor"], "recomputed floor differs from the matched control")

    modes, aliases = implementation(source, tasks, goal)
    fixed = fixed_formulation(source, modes, hint)
    prepared, retimed = optimize(fixed, PREPARE, seed, target=floor)
    if retimed:
        verify_assignment(fixed, retimed)
    use_retimed = bool(retimed and retimed[goal] < hint[goal])
    handoff = retimed if use_retimed else hint
    received = with_hint(search, handoff) if use_retimed else search
    remaining = TOTAL - prepared["consumed"]
    require(remaining > 0, "preparation exhausted the full matched budget")
    opened, answer = optimize(received, remaining, seed, target=floor)
    for values in (handoff, answer):
        if values:
            verify_assignment(source, values)
            require(values[goal] >= floor, "source assignment violates the independently certified floor")
    best = min((values for values in (handoff, answer) if values), key=lambda values: values[goal])

    proof = None
    consumed = prepared["consumed"] + opened["consumed"]
    if opened["status"] != "OPTIMAL" and best[goal] == floor and consumed < TOTAL:
        proof_model = with_hint(bounded(source, goal, floor), best)
        proof, verified = optimize(proof_model, TOTAL - consumed, seed)
        if verified:
            verify_assignment(source, verified)
            require(verified[goal] == floor, "verification solve changed optimum")
        consumed += proof["consumed"]
    lower = max(floor, opened["bound"] if opened["bound"] is not None else floor)
    require(lower <= best[goal], "lower bound exceeds a checked source assignment")
    return {
        "case": case,
        "seed": seed,
        "source_sha256": digest,
        "unhinted_search_identity": audit["candidate_sha256"],
        "source_hint": hint[goal],
        "mode_pins_in_preparation": len(modes),
        "untouched_boolean_copies": len(aliases),
        "source_floor": floor,
        "matched_control": control["staged"],
        "prepare": prepared,
        "handoff_hint": handoff[goal],
        "retimed_hint_used": use_retimed,
        "open_search": opened,
        "proof": proof,
        "total_consumed": consumed,
        "replayed_incumbent": best[goal],
        "replayed_incumbent_changed_modes": sum(best[i] != hint[i] for i in modes),
        "best_certified_bound": lower,
        "proved_optimum": best[goal] == lower,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    baseline = BASELINE.read_bytes()
    require(sha256(baseline).hexdigest() == BASELINE_SHA, "matched baseline receipt differs")
    controls = json.loads(baseline)
    require(
        controls["ortools"] == ortools.__version__
        and controls["per_arm_budget"] == TOTAL
        and controls["workers"] == 1
        and controls["absolute_and_relative_gap_limits"] == 0
        and controls["mip_compute_true_objective_bound"] is True,
        "solver or control parameters differ",
    )
    require(not args.output.exists(), "output path already exists")
    runs = []
    for control in controls["runs"]:
        result = trial(control)
        runs.append(result)
        print(
            result["case"],
            result["seed"],
            result["handoff_hint"],
            result["replayed_incumbent"],
            result["total_consumed"],
            flush=True,
        )
    with args.output.open("x") as f:
        json.dump(
            {"baseline_sha256": BASELINE_SHA, "prepare_budget": PREPARE, "total_budget": TOTAL, "runs": runs},
            f,
            indent=2,
        )
        f.write("\n")


if __name__ == "__main__":
    main()
