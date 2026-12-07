"""Export or replay the independent stock kernel, in a process separate from Python OR-Tools."""

import argparse
import os
from pathlib import Path

from generate_ssa_kernel import save_kernel_to_json
from kernel_build_args import build_kernel_with_args
from solver.count_bounds.replay import replay


def main(mode, directory, assignment_dir):
    directory.mkdir()
    model = directory / "model.pb"
    options = dict(
        forest_height=4,
        batch_size=16,
        rounds=3,
        execution_contract="graded",
        values_only=True,
        use_greedy=False,
        enable_valu_shift=False,
        enable_eliminate_vbroadcast=False,
        const_choice="load",
        select_choice="vselect",
        emit_pauses=False,
        force_zero_gap=True,
        cpsat_makespan_rows="none",
        cpsat_greedy_alap_slack="none",
        cpsat_symmetry_rows="none",
        cpsat_objective="makespan",
        cpsat_workers=1,
        cpsat_random_seed=0,
        cpsat_deterministic_time=2,
        cpsat_time_limit=90,
    )
    if mode == "export":
        os.environ.update(CPSAT_EXPORT_ONLY="1", CPSAT_EXPORT_MODEL=str(model))
        try:
            build_kernel_with_args(**options)
        except (RuntimeError, ValueError) as exc:
            if "export-only: model written" not in str(exc):
                raise
        else:
            raise ValueError("unexpected solve during export")
    else:
        os.environ["CPSAT_REPLAY_DIR"] = str(assignment_dir.resolve())
        schedule, kernel = directory / "schedule.json", directory / "kernel.json"
        instructions, _ = build_kernel_with_args(**options, output_json=str(schedule), verbose=True)
        save_kernel_to_json(instructions, str(kernel), 4, 16, 3, 123, values_only=True)
        print(replay(kernel, schedule))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["export", "replay"])
    parser.add_argument("directory", type=Path)
    parser.add_argument("--assignment-dir", type=Path)
    args = parser.parse_args()
    if args.mode == "replay" and args.assignment_dir is None:
        parser.error("replay requires --assignment-dir containing model.pb and solution.json")
    main(args.mode, args.directory.resolve(), args.assignment_dir)
