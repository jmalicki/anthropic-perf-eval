"""Export the native reserve plan with the first round-three address site changed."""

import argparse
import json
import os
from pathlib import Path

from kernel_build_args import build_kernel_with_args
from solver.emission_plan import expand_plan


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError(args.output)

    plan = json.loads(Path("docs/studies/stage1-graded-883-plan.json").read_text())
    forms = {f"r3.g{i}": form for i, form in enumerate(plan["incumbent"]["address_encoding"])}
    if forms["r3.g0"] != "a":
        raise ValueError("expected round-three group zero to use address form a in the source plan")
    forms["r3.g0"] = "b"
    options = plan["build_options"] | dict(
        rounds=16,
        batch_size=256,
        forest_height=10,
        use_greedy=False,
        enable_eliminate_vbroadcast=False,
        cpsat_split_shift_hint=True,
        cpsat_greedy_bounds="policy-only",
        cpsat_greedy_alap_slack="none",
        cpsat_symmetry_rows="none",
        cpsat_makespan_rows="none",
        cpsat_objective="makespan",
        cpsat_deterministic_time=0.001,
        cpsat_time_limit=480,
        cpsat_workers=1,
        cpsat_interleave=True,
        cpsat_random_seed=0,
        address_forms=forms,
    )
    os.environ["CPSAT_EXPORT_MODEL"] = str(args.output)
    os.environ["SCHEDULER_EXPORT_ON_ERROR_PATH"] = str(args.output.with_suffix(".error.json"))
    try:
        build_kernel_with_args(emission_plan=expand_plan(plan, 16, 32, 10), verbose=True, **options)
    except RuntimeError as error:
        if not args.output.is_file() or "Unknown, deterministic budget" not in str(error):
            raise
        print(error)


if __name__ == "__main__":
    main()
