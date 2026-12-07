"""Compare the original, eager, and open native affine joins on a reduced plan."""

import argparse
from collections import Counter
import json
from pathlib import Path

from generate_ssa_kernel import save_kernel_to_json
from kernel_build_args import build_kernel_with_args
from solver.count_bounds.replay import replay

HERE = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("original", "forced", "open"))
    parser.add_argument("out", type=Path)
    parser.add_argument("--deterministic-budget", type=float, default=3.0)
    args = parser.parse_args()
    options = json.loads((HERE / "late-bit-affine-join" / "options.json").read_text())
    options.update(
        use_greedy=False,
        enable_valu_shift=False,
        enable_eliminate_vbroadcast=False,
        const_choice="load",
        select_choice="vselect",
        cpsat_makespan_rows="none",
        cpsat_greedy_alap_slack="none",
        cpsat_objective="makespan",
        cpsat_symmetry_rows="none",
        cpsat_workers=1,
        cpsat_random_seed=0,
        cpsat_deterministic_time=args.deterministic_budget,
        cpsat_time_limit=300,
        force_zero_gap=True,
        emit_pauses=False,
        cpsat_affine_bit_join=args.mode == "open",
    )
    if args.mode == "forced":
        options["transform"].append("affine-bit-join")
    args.out.mkdir()
    schedule, kernel = args.out / "schedule.json", args.out / "kernel.json"
    instructions, stats = build_kernel_with_args(**options, output_json=str(schedule))
    save_kernel_to_json(
        instructions,
        str(kernel),
        options["forest_height"],
        options["batch_size"],
        options["rounds"],
        123,
        values_only=True,
    )
    issues = Counter()
    for bundle in instructions:
        for engine, slots in bundle.items():
            issues[engine] += len(slots)
    checked = replay(kernel, schedule)
    result = {
        "mode": args.mode,
        "issues": dict(issues),
        "stats": {
            field: stats[field]
            for field in ("cycles", "lb_cycles", "cpsat_status", "cpsat_deterministic_time", "transform_sites")
        },
        "replay": checked,
    }
    (args.out / "receipt.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
