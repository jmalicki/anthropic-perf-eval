"""Export or lower the complete native assignments for the banked packet study."""

import argparse
import inspect
import json
import os
from pathlib import Path

from kernel_build_args import args_to_build_kwargs
from scheduler_rs import build_tick_tock_kernel_ssa
from solver.emission_plan import expand_plan


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("arm", choices=("baseline", "terminal"))
    parser.add_argument("mode", choices=("model", "fixed-tape", "replay"))
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(exist_ok=True)
    plan = json.loads(Path("docs/studies/stage1-graded-888-plan.json").read_bytes())
    shape = plan["forest_height"], 8 * plan["groups"], plan["rounds"]
    height, batch, rounds = shape
    groups = tuple(range(plan["groups"] - 4, plan["groups"])) if args.arm == "terminal" else ()
    opts = plan["build_options"] | dict(
        forest_height=height,
        batch_size=batch,
        rounds=rounds,
        address_forms={f"r3.g{i}": form for i, form in enumerate(plan["incumbent"]["address_encoding"])},
        packet_strided_selects=[
            site
            for site in plan["build_options"]["packet_strided_selects"]
            if site[0] != rounds - 1 or site[1] not in groups
        ],
    )
    if args.mode != "fixed-tape":
        opts.update(
            use_greedy=False,
            cpsat_workers=1,
            cpsat_deterministic_time=2,
            cpsat_random_seed=0,
            cpsat_objective="makespan",
            cpsat_makespan_rows="floor",
            cpsat_compact_precedence=False,
            cpsat_greedy_alap_slack="none",
            cpsat_greedy_bounds="policy-only",
            force_zero_gap=True,
        )
    schedule = None if args.mode == "model" else str(output / "ssa.json")
    kwargs = args_to_build_kwargs(
        emission_plan=expand_plan(plan, rounds, plan["groups"], height),
        output_json=schedule,
        use_git_sha=False,
        **opts,
    )
    supported = inspect.signature(build_tick_tock_kernel_ssa).parameters
    unsupported = {key for key, value in kwargs.items() if key not in supported and value not in (None, False, [], {})}
    if unsupported:
        raise ValueError(f"unsupported native options: {sorted(unsupported)}")

    if args.mode == "model":
        model = output / "model.pb"
        if model.exists():
            raise FileExistsError(model)
        os.environ["CPSAT_EXPORT_MODEL"] = str(model)
        os.environ["CPSAT_EXPORT_ONLY"] = "1"
    elif args.mode == "replay":
        os.environ["CPSAT_REPLAY_DIR"] = str(output)
    try:
        tape, stats = build_tick_tock_kernel_ssa(
            **({key: value for key, value in kwargs.items() if key in supported} | {"verbose": True}),
            _shallow_scratch_groups=groups,
            _shallow_scratch_fma_leaves=12 if groups else 0,
        )
    except RuntimeError as error:
        if args.mode == "model" and "CP-SAT export-only: model written without solving" in str(error):
            return
        raise
    if args.mode == "model":
        raise ValueError("native compiler did not stop after exporting the model")
    from generate_ssa_kernel import save_kernel_to_json

    save_kernel_to_json(tape, output / "kernel.json", *shape, 123, memory_contract="graded")
    (output / "stats.json").write_text(json.dumps(stats, indent=2, sort_keys=True, default=str) + "\n")


if __name__ == "__main__":
    main()
