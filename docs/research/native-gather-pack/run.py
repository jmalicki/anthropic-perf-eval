"""Reproduce the native gather-packing study from a full project checkout."""

import argparse
from hashlib import sha256
import inspect
import json
import os
from pathlib import Path
import random
import subprocess


PLAN = Path("docs/studies/stage1-graded-883-plan.json")
SCHEDULE_STATS = (
    "cycles",
    "lb_cycles",
    "cpsat_status",
    "cpsat_stop",
    "cpsat_deterministic_time",
    "cpsat_variables",
    "cpsat_constraints",
    "peak_live",
    "max_addr",
    "budget_exceeded",
)


def compile_native(args):
    import scheduler_rs
    from kernel_build_args import args_to_build_kwargs
    from solver.emission_plan import expand_plan

    plan = json.loads(PLAN.read_bytes())
    options = plan["build_options"] | {
        "batch_size": 256,
        "forest_height": 10,
        "use_greedy": args.arm == "ssa",
        "enable_eliminate_vbroadcast": False,
        "cpsat_split_shift_hint": True,
        "cpsat_greedy_bounds": "policy-only",
        "cpsat_greedy_alap_slack": "none",
        "cpsat_symmetry_rows": "none",
        "cpsat_makespan_rows": "floor",
        "cpsat_objective": "makespan",
        "cpsat_deterministic_time": args.budget,
        "cpsat_time_limit": 480,
        "cpsat_workers": 1,
        "cpsat_interleave": True,
        "cpsat_random_seed": 0,
        "cpsat_boolean_select_fma": True,
        "cpsat_gather_pack_choice": args.arm == "open",
        "force_zero_gap": True,
        "address_forms": {f"r3.g{index}": form for index, form in enumerate(plan["incumbent"]["address_encoding"])},
    }
    kwargs = args_to_build_kwargs(
        output_json=None,
        use_git_sha=False,
        emission_plan=expand_plan(plan, 16, 32, 10),
        **options,
    )
    supported = inspect.signature(scheduler_rs.build_tick_tock_kernel_ssa).parameters
    unsupported = {
        key: value for key, value in kwargs.items() if key not in supported and value not in (None, False, [], {})
    }
    if unsupported:
        raise ValueError(f"Unsupported build options: {unsupported}")
    kwargs = {k: v for k, v in kwargs.items() if k in supported}
    args.out.mkdir()
    if args.arm == "ssa":
        kwargs.update(emit_only=True, output_json=str(args.out / "ssa.json"), verbose=False)
        scheduler_rs.build_tick_tock_kernel_ssa(**kwargs)
        return
    os.environ["CPSAT_EXPORT_MODEL"] = str(args.out / "model.pb")
    kwargs.update(verbose=True, origin_certificate_json=args.certificate.read_text())
    tape, stats = scheduler_rs.build_tick_tock_kernel_ssa(**kwargs)
    tape_bytes = json.dumps(tape, separators=(",", ":")).encode()
    (args.out / "tape.json").write_bytes(tape_bytes)
    receipt = {key: stats[key] for key in SCHEDULE_STATS}
    receipt["gap"] = receipt["cycles"] - receipt["lb_cycles"]
    receipt["tape_sha256"] = sha256(tape_bytes).hexdigest()
    receipt["replays"] = replay(tape, stats["cycles"])
    (args.out / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
    print(json.dumps(receipt), flush=True)


def replay(tape, cycles):
    import problem
    from upstream.tests import frozen_problem

    replays = []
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
            assert machine.mem[values : values + 256] == reference[values : values + 256]
            assert machine.mem[: memory[5]] == memory[: memory[5]]
            assert machine.mem[values + 256 :] == memory[values + 256 :]
            assert machine.cycle == cycles
            replays.append([abi.__name__, seed, machine.cycle])
    return replays


def gather_selectors(model, expected_gathers, expected_groups):
    reservations = {}
    for row in model.constraints:
        if (
            row.name.startswith("pool_group_size_")
            and len(row.enforcement_literal) == 1
            and row.HasField("linear")
            and list(row.linear.domain) == [0, 0]
        ):
            (literal,) = row.enforcement_literal
            reservations[literal] = reservations.get(literal, 0) + 1
    choices = [row for row in model.constraints if row.name.startswith("alt_one_")]
    selectors = []
    for row in choices:
        literals = tuple(row.exactly_one.literals)
        if not set(literals) & reservations.keys():
            continue
        assert len(literals) == 2 and all(reservations.get(lit) == 1 for lit in literals)
        selector_name = row.name.replace("alt_one_", "alt_")
        assert [model.variables[lit].name for lit in literals] == [
            f"{selector_name}_0",
            f"{selector_name}_1",
        ]
        selectors.append(literals)
    if len(selectors) != expected_gathers or len(choices) != expected_groups:
        raise ValueError(
            f"expected {expected_gathers}/{expected_groups} gather/all groups, found {len(selectors)}/{len(choices)}"
        )
    return selectors


def run_cold(args):
    from ortools.sat import cp_model_pb2

    source = args.source.read_bytes()
    model = cp_model_pb2.CpModelProto.FromString(source)
    selectors = gather_selectors(model, args.expected_gathers, args.expected_groups)
    model.ClearField("solution_hint")
    params = (
        "num_workers:1 random_seed:0 interleave_search:true linearization_level:2 "
        "cp_model_probing_level:2 randomize_search:true log_search_progress:true "
        f"absolute_gap_limit:0 max_deterministic_time:{args.budget}"
    )
    args.out.mkdir()
    for name in ("packed", "scalar", "open"):
        output = args.out / name
        output.mkdir()
        arm = cp_model_pb2.CpModelProto()
        arm.CopyFrom(model)
        if name != "open":
            for scalar, packed in selectors:
                arm.constraints.add().bool_or.literals.append(packed if name == "packed" else scalar)
        model_path = output / "model.pb"
        response_path = output / "response.pb"
        model_path.write_bytes(arm.SerializeToString())
        with (output / "run.log").open("w") as log:
            result = subprocess.run(
                [
                    args.sat_runner,
                    f"--input={model_path}",
                    f"--output={response_path}",
                    f"--params={params}",
                    "--force_interleave_search=true",
                ],
                check=False,
                stdout=log,
                stderr=subprocess.STDOUT,
            )
        # Standalone sat_runner uses SAT-competition exit codes for solved models.
        if result.returncode not in (0, 10, 20):
            result.check_returncode()
        response = cp_model_pb2.CpSolverResponse.FromString(response_path.read_bytes())
        if result.returncode == 10 and response.status not in (cp_model_pb2.FEASIBLE, cp_model_pb2.OPTIMAL):
            raise ValueError("sat_runner reported feasibility without a feasible response")
        if result.returncode == 20 and response.status != cp_model_pb2.INFEASIBLE:
            raise ValueError("sat_runner reported infeasibility without an infeasible response")
        incumbent = response.objective_value if response.solution else None
        bound = response.best_objective_bound
        receipt = {
            "arm": name,
            "source_model_sha256": sha256(source).hexdigest(),
            "fixed": len(selectors) if name != "open" else 0,
            "status": cp_model_pb2.CpSolverStatus.Name(response.status),
            "incumbent": incumbent,
            "bound": bound,
            "gap": incumbent - bound if incumbent is not None else None,
            "requested_dtime": args.budget,
            "consumed_dtime": response.deterministic_time,
            "branches": response.num_branches,
        }
        (output / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
        print(json.dumps(receipt), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    native = commands.add_parser("native")
    native.add_argument("arm", choices=("ssa", "scalar", "open"))
    native.add_argument("--certificate", type=Path)
    cold = commands.add_parser("cold")
    cold.add_argument("source", type=Path)
    cold.add_argument("--sat-runner", default="sat_runner")
    cold.add_argument("--expected-gathers", type=int, default=64)
    cold.add_argument("--expected-groups", type=int, default=188)
    for command in (native, cold):
        command.add_argument("out", type=Path, help="New output directory")
        command.add_argument("--budget", type=float, default=12.0)
    args = parser.parse_args()
    if args.command == "cold":
        run_cold(args)
    else:
        if args.arm != "ssa" and args.certificate is None:
            parser.error("native scalar and open require --certificate")
        compile_native(args)


if __name__ == "__main__":
    main()
