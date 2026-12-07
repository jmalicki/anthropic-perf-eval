"""Export the matched full 883 models from the pinned native splat compiler."""

import argparse
from hashlib import sha256
import inspect
import json
import os
from pathlib import Path

import scheduler_rs

from kernel_build_args import args_to_build_kwargs
from solver.emission_plan import expand_plan


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("arm", choices=("ordinary", "open"))
    parser.add_argument("output", type=Path)
    opts = parser.parse_args()
    if opts.output.exists():
        raise FileExistsError(opts.output)
    plan = json.loads(Path("docs/studies/stage1-graded-883-plan.json").read_text())
    options = plan["build_options"] | dict(
        forest_height=10,
        batch_size=256,
        use_greedy=False,
        enable_eliminate_vbroadcast=False,
        cpsat_split_shift_hint=True,
        cpsat_greedy_bounds="policy-only",
        cpsat_greedy_alap_slack="none",
        cpsat_symmetry_rows="none",
        cpsat_makespan_rows="floor",
        cpsat_objective="makespan",
        cpsat_deterministic_time=4,
        cpsat_time_limit=120,
        cpsat_workers=1,
        cpsat_interleave=True,
        cpsat_random_seed=0,
        cpsat_boolean_select_fma=True,
        address_forms={f"r3.g{i}": form for i, form in enumerate(plan["incumbent"]["address_encoding"])},
        cpsat_alternating_splat=opts.arm == "open",
        force_zero_gap=True,
    )
    args = args_to_build_kwargs(
        output_json=None, use_git_sha=False, emission_plan=expand_plan(plan, 16, 32, 10), **options
    )
    supported = inspect.signature(scheduler_rs.build_tick_tock_kernel_ssa).parameters
    unsupported = {k for k, v in args.items() if k not in supported and v not in (None, False, [], {})}
    if unsupported:
        raise ValueError(f"unsupported native options: {sorted(unsupported)}")
    os.environ["CPSAT_EXPORT_ONLY"] = "1"
    os.environ["CPSAT_EXPORT_MODEL"] = str(opts.output)
    try:
        scheduler_rs.build_tick_tock_kernel_ssa(
            **({k: v for k, v in args.items() if k in supported} | {"verbose": True})
        )
    except RuntimeError as error:
        if "CP-SAT export-only: model written without solving" not in str(error):
            raise
    print(sha256(opts.output.read_bytes()).hexdigest())


if __name__ == "__main__":
    main()
