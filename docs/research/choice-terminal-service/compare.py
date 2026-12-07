"""Compare all three terminal-service models and replay their primal witness."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import random
import re
import subprocess

from ortools.sat import cp_model_pb2 as pb

from prove import recover, require, strengthened_proto
from scripts.research.cpsat_schedule_crossover import verify_assignment


PARAMETERS = (
    "num_workers:1 random_seed:0 interleave_search:true linearization_level:2 "
    "cp_model_probing_level:2 randomize_search:true max_deterministic_time:12 "
    "cp_model_presolve:true log_search_progress:true absolute_gap_limit:0"
)
SOURCE_SHA = "198d792b2c659cd0c5f8b885ea572676959ee242dbae3b04ddca561e28301161"
TAPE_SHA = "5c09684d7d2f5b400a3518946e75f515368226a09d1243e9d156dff4b0d49b02"


def compact(value):
    return json.dumps(value, separators=(",", ":")).encode()


def matched_models(source, proof):
    return {
        "baseline": source,
        "floor": strengthened_proto(source, proof, floor_only=True),
        "conditioned": strengthened_proto(source, proof),
    }


def solver_run(model, directory, runner):
    directory.mkdir()
    model_path = directory / "model.pb"
    response_path = directory / "response.pb"
    model_path.write_bytes(model.SerializeToString())
    with (directory / "run.log").open("w") as log:
        result = subprocess.run(
            [
                runner,
                f"--input={model_path}",
                f"--output={response_path}",
                f"--params={PARAMETERS}",
                "--force_interleave_search=true",
            ],
            stdout=log,
            stderr=subprocess.STDOUT,
            check=False,
        )
    if result.returncode not in (0, 10, 20):
        result.check_returncode()
    return result.returncode


def source_assignment(model, values):
    """Check an assignment against the source model's native constraint dialect."""
    check = pb.CpModelProto()
    check.CopyFrom(model)
    for row in check.constraints:
        if row.HasField("exactly_one"):
            # The checker below handles equivalent linear equalities.
            literals = list(row.exactly_one.literals)
            require(
                len(literals) == len(set(literals))
                and all(i >= 0 and list(check.variables[i].domain) == [0, 1] for i in literals),
                "unsupported native exactly-one row",
            )
            row.ClearField("exactly_one")
            row.linear.vars.extend(literals)
            row.linear.coeffs.extend([1] * len(literals))
            row.linear.domain.extend([1, 1])
    verify_assignment(check, values)


def response_receipt(model, directory, runner_exit=None):
    raw = (directory / "response.pb").read_bytes()
    response = pb.CpSolverResponse.FromString(raw)
    status = response.status
    feasible = status in (pb.FEASIBLE, pb.OPTIMAL)
    require(status in (pb.FEASIBLE, pb.OPTIMAL, pb.INFEASIBLE, pb.UNKNOWN), "native solver returned an invalid model")
    if runner_exit in (10, 20):
        require(
            feasible if runner_exit == 10 else status == pb.INFEASIBLE,
            "sat_runner exit code disagrees with the response",
        )
    (end,) = model.objective.vars
    values = list(response.solution)
    if feasible:
        require(len(values) == len(model.variables), "feasible response is missing source coordinates")
        require(response.objective_value == values[end], "reported objective differs from the makespan clock")
        source_assignment(model, values)

    else:
        require(not values, "solver returned an assignment without a feasible status")
    log = (directory / "run.log").read_text()
    version = re.search(r"Starting CP-SAT solver v([^\s]+)", log)
    require(version is not None, "missing solver version in native log")
    if status in (pb.OPTIMAL, pb.INFEASIBLE):
        stop = "terminal_status"
    else:
        stop = "deterministic_budget" if response.deterministic_time >= 12 else "incomplete"
    return {
        "ortools": version[1],
        "status": pb.CpSolverStatus.Name(status),
        "stop": stop,
        "incumbent": values[end] if feasible else None,
        "bound": response.best_objective_bound,
        "branches": response.num_branches,
        "deterministic_time": response.deterministic_time,
        "model_sha256": sha256(model.SerializeToString()).hexdigest(),
        "response_sha256": sha256(raw).hexdigest(),
        "assignment_sha256": sha256(compact(values)).hexdigest() if feasible else None,
        "matches_native_hint": feasible
        and all(
            values[index] == hint
            for index, hint in zip(model.solution_hint.vars, model.solution_hint.values, strict=True)
        ),
    }


def physical_replay(path):
    import problem
    from upstream.tests import frozen_problem

    tape = json.loads(path.read_bytes())
    require(sha256(compact(tape)).hexdigest() == TAPE_SHA, "unexpected physical incumbent")
    checks = []
    for abi in (problem, frozen_problem):
        for seed in (123, 9241):
            random.seed(seed)
            tree = abi.Tree.generate(10)
            inputs = abi.Input.generate(tree, 256, 16)
            memory = abi.build_mem_image(tree, inputs)
            reference = list(abi.reference_kernel2(memory.copy(), {}))[-1]
            machine = abi.Machine(memory.copy(), tape, abi.DebugInfo({}), n_cores=abi.N_CORES)
            machine.enable_pause = machine.enable_debug = False
            machine.run()
            values = memory[6]
            require(
                machine.cycle == 883
                and machine.mem[values : values + 256] == reference[values : values + 256]
                and machine.mem[: memory[5]] == memory[: memory[5]]
                and machine.mem[values + 256 :] == memory[values + 256 :],
                f"physical replay failed on {abi.__name__} seed {seed}",
            )
            checks.append({"abi": abi.__name__, "seed": seed, "cycles": machine.cycle})
    return {"tape_sha256": TAPE_SHA, "checks": checks}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--tape", type=Path, required=True, help="physically lowered native incumbent")
    parser.add_argument("--sat-runner", default="sat_runner")
    args = parser.parse_args()
    raw = args.source.read_bytes()
    require(sha256(raw).hexdigest() == SOURCE_SHA, "unexpected full native export")
    source = pb.CpModelProto.FromString(raw)
    proof = recover(source)
    physical = physical_replay(args.tape)
    args.out.mkdir()
    arms = {}
    for name, model in matched_models(source, proof).items():
        directory = args.out / name
        runner_exit = solver_run(model, directory, args.sat_runner)
        arms[name] = response_receipt(model, directory, runner_exit)
    costs = set(proof["choice_costs"].values())
    require(costs == {8}, "unexpected implementation prices in the pinned export")
    limits = {h: (proof["capacity"] * h - proof["rhs"]) // 8 for h in (881, 882, 883)}
    receipt = {
        "parameters": PARAMETERS,
        "physical": physical,
        "arms": arms,
        "limits_with_terminal_cap": limits,
        "proof": proof,
    }
    (args.out / "receipt.json").write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n")
    print(json.dumps(receipt, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
