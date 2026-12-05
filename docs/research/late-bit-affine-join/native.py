"""Export the ordinary compiler model or lower a complete assignment from the model."""

import argparse
import json
import os
from pathlib import Path

from generate_ssa_kernel import save_kernel_to_json
from kernel_build_args import build_kernel_with_args
from solver.count_bounds.replay import replay

HERE = Path(__file__).resolve().parent


def run(mode, directory, offer, shifting):
    options = json.loads((HERE / "options.json").read_text())
    options.update(
        use_greedy=False,
        enable_valu_shift=shifting,
        enable_eliminate_vbroadcast=False,
        const_choice="load",
        select_choice="vselect",
        cpsat_makespan_rows="none",
        cpsat_greedy_alap_slack="none",
        cpsat_objective="makespan",
        cpsat_symmetry_rows="none",
        cpsat_workers=1,
        cpsat_random_seed=0,
        cpsat_deterministic_time=3,
        cpsat_time_limit=90,
        force_zero_gap=True,
        emit_pauses=False,
        cpsat_affine_bit_join=offer,
    )
    if mode == "export":
        directory.mkdir()
        os.environ.update(
            CPSAT_EXPORT_MODEL=str(directory / "model.pb"), CPSAT_EXPORT_ONLY="1"
        )
        try:
            build_kernel_with_args(
                **options, verbose=True, output_json=str(directory / "partial.json")
            )
        except (ValueError, RuntimeError) as exc:
            if "export-only: model written" not in str(exc):
                raise
        else:
            raise ValueError("export unexpectedly ran a solve")
    else:
        schedule = directory / "schedule.json"
        kernel = directory / "kernel.json"
        os.environ["CPSAT_REPLAY_DIR"] = str(directory)
        instructions, stats = build_kernel_with_args(
            **options, verbose=True, output_json=str(schedule)
        )
        save_kernel_to_json(
            instructions,
            str(kernel),
            options["forest_height"],
            options["batch_size"],
            options["rounds"],
            123,
            values_only=True,
        )
        checked = replay(kernel, schedule)
        print("transform sites", stats.get("transform_sites"))
        print(json.dumps(checked))
        (directory / "machine.json").write_text(json.dumps(checked))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("export", "lower"))
    parser.add_argument("directory", type=Path)
    parser.add_argument("--offer", action="store_true")
    parser.add_argument("--shifting", action="store_true")
    args = parser.parse_args()
    run(args.mode, args.directory.resolve(), args.offer, args.shifting)
