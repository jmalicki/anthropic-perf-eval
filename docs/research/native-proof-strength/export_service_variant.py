"""Export or replay the native reserve plan with the first round-three address site changed."""

import argparse
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from kernel_build_args import build_kernel_with_args
from solver.emission_plan import expand_plan


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("output", type=Path, nargs="?", help="write the original native model")
    action.add_argument("--replay-dir", type=Path, help="read model.pb and solution.json and lower the schedule")
    args = parser.parse_args()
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
    options["emission_plan"] = expand_plan(plan, 16, 32, 10)
    if args.replay_dir:
        replay(args.replay_dir, options)
        return

    if args.output.exists():
        raise FileExistsError(args.output)
    os.environ.pop("CPSAT_REPLAY_DIR", None)
    os.environ["CPSAT_EXPORT_MODEL"] = str(args.output)
    os.environ["SCHEDULER_EXPORT_ON_ERROR_PATH"] = str(args.output.with_suffix(".error.json"))
    try:
        build_kernel_with_args(verbose=True, **options)
    except RuntimeError as error:
        if not args.output.is_file() or "Unknown, deterministic budget" not in str(error):
            raise
        print(error)


def replay(directory, options):
    outputs = ("schedule.json", "kernel.json")
    for name in outputs:
        path = directory / name
        if os.path.lexists(path):
            raise FileExistsError(path)
    with TemporaryDirectory(prefix=".replay-", dir=directory) as staging:
        staging = Path(staging)
        build_replay(directory, staging, options)
        for name in outputs:
            # Install complete artifacts atomically and refuse existing paths, including symlinks.
            os.link(staging / name, directory / name)


def build_replay(directory, staging, options):
    from generate_ssa_kernel import run_validate_only, save_kernel_to_json
    from verification.kernel_dataflow import check, format_report

    schedule = staging / "schedule.json"
    kernel = staging / "kernel.json"
    # Native export runs before replay validation. Keep the source model read-only here.
    os.environ.pop("CPSAT_EXPORT_MODEL", None)
    os.environ.pop("CPSAT_EXPORT_MODEL_DIR", None)
    os.environ["CPSAT_REPLAY_DIR"] = str(directory)
    os.environ["SCHEDULER_EXPORT_ON_ERROR_PATH"] = str(staging / "schedule.error.json")
    instrs, _ = build_kernel_with_args(verbose=True, output_json=str(schedule), **options)
    data = json.loads(schedule.read_text())
    report = check(json.loads(json.dumps(instrs)), data)
    print(format_report(report))
    if not report.ok:
        raise ValueError("replayed kernel failed exact dataflow validation")
    height, batch, rounds = (options[key] for key in ("forest_height", "batch_size", "rounds"))
    seed = 123
    save_kernel_to_json(
        instrs,
        kernel,
        height,
        batch,
        rounds,
        seed,
        options["values_only"],
        memory_contract=data["run_options"].get("memory_contract"),
    )
    if run_validate_only(kernel, height, batch, rounds, seed):
        raise ValueError("replayed kernel failed validation")


if __name__ == "__main__":
    main()
