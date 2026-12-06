"""Schedule original and certified-origin programs with the ordinary native entry point."""

import argparse
import inspect
import json
import random
from collections import Counter
from hashlib import sha256
from pathlib import Path

import scheduler_rs
from kernel_build_args import args_to_build_kwargs
from scripts.origin_choice import choose
from solver.emission_plan import expand_plan


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--options", type=Path, required=True)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--certificate", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    options_raw, plan_raw, cert_raw = (
        p.read_bytes() for p in (args.options, args.plan, args.certificate)
    )
    options = json.loads(options_raw)["options"]
    plan = json.loads(plan_raw)
    options["use_greedy"] = True
    kwargs = args_to_build_kwargs(
        output_json=None,
        use_git_sha=False,
        emission_plan=expand_plan(
            plan,
            options["rounds"],
            options["batch_size"] // 8,
            options["forest_height"],
        ),
        **options,
    )
    kwargs.update(output_json=None, verbose=False)
    supported = inspect.signature(scheduler_rs.build_tick_tock_kernel_ssa).parameters
    unsupported = {
        name: value for name, value in kwargs.items() if name not in supported
    }
    if any(value not in (None, False, [], {}) for value in unsupported.values()):
        raise ValueError(
            f"native compiler does not support requested options: {unsupported}"
        )
    kwargs = {name: value for name, value in kwargs.items() if name in supported}
    built = []

    def build(**args):
        tape, stats = scheduler_rs.build_tick_tock_kernel_ssa(**args)
        built.append((tape, stats))
        return tape, stats

    _, _, selection = choose(build, kwargs, cert_raw.decode("utf-8"))
    if len(built) != 2:
        raise ValueError(f"narrowed build failed: {selection}")
    import problem
    from upstream.tests import frozen_problem

    records = []
    for name, (tape, stats) in zip(("original", "narrowed"), built, strict=True):
        slots = Counter(
            engine
            for bundle in tape
            for engine, instructions in bundle.items()
            for _ in instructions
        )
        records.append(
            {
                "arm": name,
                "cycles": stats["cycles"],
                "peak_live": stats["peak_live"],
                "slots": dict(slots),
                "tape_sha256": sha256(
                    json.dumps(tape, separators=(",", ":")).encode()
                ).hexdigest(),
                "replays": [],
            }
        )
    for simulator in (problem, frozen_problem):
        for seed in (123, 9241):
            random.seed(seed)
            tree = simulator.Tree.generate(options["forest_height"])
            case = simulator.Input.generate(
                tree, options["batch_size"], options["rounds"]
            )
            initial = simulator.build_mem_image(tree, case)
            reference = list(simulator.reference_kernel2(initial.copy(), {}))[-1]
            results = []
            for (tape, _), record in zip(built, records, strict=True):
                machine = simulator.Machine(
                    initial.copy(),
                    tape,
                    simulator.DebugInfo(scratch_map={}),
                    n_cores=simulator.N_CORES,
                )
                machine.enable_pause = machine.enable_debug = False
                machine.run()
                values = initial[6]
                if (
                    machine.mem[values : values + options["batch_size"]]
                    != reference[values : values + options["batch_size"]]
                ):
                    raise ValueError("reference value mismatch")
                if (
                    machine.mem[: initial[5]] != initial[: initial[5]]
                    or machine.mem[values + options["batch_size"] :]
                    != initial[values + options["batch_size"] :]
                ):
                    raise ValueError("protected frame changed")
                results.append(machine.mem)
                record["replays"].append(
                    {"abi": simulator.__name__, "seed": seed, "cycles": machine.cycle}
                )
            if results[0] != results[1]:
                raise ValueError("whole memory differs between native schedules")
    report = {
        "input_sha256": {
            "source": sha256(args.source.read_bytes()).hexdigest(),
            "options": sha256(options_raw).hexdigest(),
            "plan": sha256(plan_raw).hexdigest(),
            "certificate": sha256(cert_raw).hexdigest(),
        },
        "selection": selection,
        "arms": records,
    }
    with args.out.open("x") as out:
        json.dump(report, out, sort_keys=True, indent=2)
        out.write("\n")


if __name__ == "__main__":
    main()
