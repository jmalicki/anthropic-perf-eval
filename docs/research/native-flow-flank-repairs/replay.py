"""Verify or rerun the two native 882-cycle frame repair experiments."""

import argparse
from collections import Counter
import gzip
from hashlib import sha256
import json
from pathlib import Path
import sys

import ortools
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

HERE = Path(__file__).resolve().parent
RESEARCH = HERE.parent
sys.path[:0] = [str(RESEARCH / "native-proof-strength"), str(RESEARCH / "native-terminal-resource-fans")]

from constant_arm import build_constant
from endpoint import read_model, require
from fma_arm import build_fma
from prefix import task_list
from prefix_idle import check_assignment
from scripts.research.cpsat_proto_ops import to_solver_model
from scripts.research.cpsat_schedule_crossover import enabled, makespan_objective, verify_assignment

SOURCE = "2ba06456f1b1cc7217983e36f183c998bd617aa3e7bc210967681ce3330603a7"
DONOR = "176c2acc802369222a73c66c611b72a63f19e958bee7281c74bb723811093e47"
RECEIPT = "5ab7741b376abaa8c5e68e8554f22b0cadae5909511d23ca4e15bd45cba853b4"
QUERY = {
    "constant": "19c7371485bcc900a1a4798039dc512128a8260deab6f00a2f158805b76aafb3",
    "fma": "dfc32586f0a8e97aa7880781be412378683d7bd75fef71019e8eb90c2757ced6",
}


def inputs():
    receipt_bytes = (HERE / "receipts.json").read_bytes()
    require(sha256(receipt_bytes).hexdigest() == RECEIPT, "historical receipts differ")
    receipt = json.loads(receipt_bytes)
    raw = read_model(RESEARCH / "native-proof-strength/native-control.pb.gz")
    donor_raw = gzip.decompress((RESEARCH / "native-middle-shifts/donor-905.json.gz").read_bytes())
    require(sha256(raw).hexdigest() == SOURCE == receipt["source_sha256"], "native source differs")
    require(sha256(donor_raw).hexdigest() == DONOR == receipt["donor905_sha256"], "S905 donor differs")
    donor = json.loads(donor_raw)
    source = cp_model_pb2.CpModelProto.FromString(raw)
    verify_assignment(source, donor)
    goal = makespan_objective(source)
    shifts = next(i for i, var in enumerate(source.variables) if var.name == "total_shifted_ops")
    require(donor[goal] == 883 and donor[shifts] == 905 and ortools.__version__ == receipt["ortools"], "wrong control")
    active = [
        (engine, clock, guard) for engine, clock, guard in task_list(source) if guard is None or enabled([guard], donor)
    ]
    service = Counter((engine, donor[clock]) for engine, clock, _ in active)
    require(
        all(service["cumul_alu", t] == 12 and service["cumul_valu", t] == 6 for t in range(151, 879)),
        "donor arithmetic block differs",
    )
    require(sum(service["cumul_valu", t] for t in range(880, 883)) == 8, "donor drain differs")
    constants = [
        guard
        for engine, _, guard in active
        if engine == "cumul_flow"
        and guard is not None
        and source.variables[max(guard, ~guard)].name.startswith("const_choice_")
    ]
    require(len(constants) == 12, "donor constant FLOW population differs")
    return raw, donor, receipt


def solver(budget):
    engine = cp_model.CpSolver()
    engine.parameters.num_workers = 1
    engine.parameters.random_seed = 0
    engine.parameters.linearization_level = 2
    engine.parameters.max_deterministic_time = budget
    return engine


def prefix_screen(flip, width, model):
    engine = solver(1)
    result = engine.solve(model)
    require(result in (cp_model.OPTIMAL, cp_model.FEASIBLE), "recorded feasible prefix failed to reproduce")
    check_assignment(model, list(engine.response_proto.solution))
    print(json.dumps({"flip": flip, "width": width, "status": engine.status_name(result)}), flush=True)


def rebuild(arm, raw, donor, receipt, rerun):
    if arm == "constant":
        model, census = build_constant(raw, donor, prefix_screen if rerun else None)
        recorded = receipt["constant"]
        require(census["flip_indices"] == recorded["flips"], "different constant alternatives")
        require(census["singleton_domains"] == recorded["candidate_fixed"], "different fixed-variable census")
        recorded_screens = {
            str(i): {w: row["model"] for w, row in by_width.items()} for i, by_width in receipt["prefix_screens"]
        }
        require(census["prefix_model_sha256"] == recorded_screens, "different prefix screening queries")
        expected_query = recorded["candidate"]
    else:
        model, census = build_fma(raw, donor)
        recorded = receipt["fma"]
        for key in ("frozen_arithmetic", "earlier_arithmetic"):
            require(census[key] == recorded[key], f"different {key} population")
        expected_query = recorded["query_sha256"]
    digest = sha256(model.SerializeToString(deterministic=True)).hexdigest()
    require(digest == QUERY[arm] == expected_query, "different full native query")
    return model


def solve_query(arm, model, raw, output):
    engine = solver(12)
    if arm == "constant":
        engine.parameters.hint_conflict_limit = 10
    status = engine.solve(to_solver_model(model))
    response = engine.response_proto
    require(status != cp_model.MODEL_INVALID, response.solution_info)
    result = {
        "arm": arm,
        "query_sha256": QUERY[arm],
        "deterministic_budget": 12,
        "deterministic_time": response.deterministic_time,
        "status": engine.status_name(status),
        "branches": response.num_branches,
        "conflicts": response.num_conflicts,
        "lp_iterations": response.num_lp_iterations,
    }
    if status in (cp_model.FEASIBLE, cp_model.OPTIMAL):
        values = list(response.solution)
        native = cp_model_pb2.CpModelProto.FromString(raw)
        verify_assignment(native, values)
        # The verifier reads the objective to identify the makespan coordinate.
        # The feasibility query cleared it after imposing the deadline.
        model.objective.CopyFrom(native.objective)
        verify_assignment(model, values)
        require(values[makespan_objective(native)] == 882, "unexpected makespan")
        with (output / "native-882.json.gz").open("xb") as handle:
            handle.write(gzip.compress(json.dumps(values).encode(), mtime=0))
        result["verified_makespan"] = 882
    with (output / "run.json").open("x") as handle:
        json.dump(result, handle, indent=2)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--run", choices=QUERY, help="run the original deterministic experiment")
    group.add_argument("--fma-screen", action="store_true", help="replay the static FMA window screening")
    parser.add_argument("--output", type=Path, help="fresh directory for a new solver run")
    args = parser.parse_args()
    if bool(args.run) != bool(args.output):
        parser.error("--run and --output must be used together")
    if args.output:
        args.output.mkdir(exist_ok=False)
    raw, donor, receipt = inputs()
    if args.fma_screen:
        from fma_screen import screen_fmas

        result = screen_fmas(raw, donor)
        require(
            result["surviving_pairs_sha256"] == "9ef80f50494bfeaaa5277e9140b10f3a20b20674e53710399e306d3db5a6c56b",
            "different surviving FMA/producer pairs",
        )
        require(
            result["nonempty_individual_support"] == result["hall_survivors"] == 74, "different FMA screening results"
        )
        print(json.dumps(result))
        return
    for arm in [args.run] if args.run else QUERY:
        model = rebuild(arm, raw, donor, receipt, bool(args.run))
        if args.run:
            print(json.dumps(solve_query(arm, model, raw, args.output)))
        else:
            print(json.dumps({"arm": arm, "verified_query": QUERY[arm]}), flush=True)


if __name__ == "__main__":
    main()
