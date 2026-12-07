"""Matched whole-program native mux comparison, with shallow routing held on."""

import argparse
from collections import Counter
from hashlib import sha256
import json
import os
from pathlib import Path

from generate_ssa_kernel import save_kernel_to_json
from kernel_build_args import build_kernel_with_args
from solver.count_bounds.replay import replay
from solver.emission_plan import expand_plan


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("directory", type=Path)
    cli.add_argument("mux", choices=("original", "fma", "delta"))
    args = cli.parse_args()
    directory = args.directory
    directory.mkdir(parents=True, exist_ok=True)
    plan = json.loads(Path("docs/studies/stage1-graded-888-plan.json").read_bytes())
    height, groups, rounds = (plan[k] for k in ("forest_height", "groups", "rounds"))
    batch = groups * 8
    options = plan["build_options"]
    options.update(
        forest_height=height,
        batch_size=batch,
        rounds=rounds,
        address_forms={f"r3.g{i}": form for i, form in enumerate(plan["incumbent"]["address_encoding"])},
        use_greedy=False,
        cpsat_workers=1,
        cpsat_random_seed=0,
        cpsat_deterministic_time=2.0,
        force_zero_gap=True,
        cpsat_objective="makespan",
        cpsat_makespan_rows="floor",
        cpsat_compact_precedence=False,
        cpsat_greedy_alap_slack="none",
        cpsat_greedy_bounds="policy-only",
    )
    if args.mux != "original":
        options["transform"].append(f"parallel-mux-{args.mux}")
    selected = options["packet_strided_selects"]
    existing = {(r, g) for r, g, _ in selected}
    selected.extend((r, g, 2) for r in (4, 15) for g in range(groups) if (r, g) not in existing)
    os.environ.setdefault("SCHEDULER_EXPORT_ON_ERROR_PATH", str(directory / "unplaced.json"))
    ssa = directory / "ssa.json"
    kernel = directory / "kernel.json"
    tape, stats = build_kernel_with_args(
        emission_plan=expand_plan(plan, rounds, groups, height), output_json=str(ssa), use_git_sha=False, **options
    )
    save_kernel_to_json(tape, kernel, height, batch, rounds, 123, memory_contract="graded")
    counts = Counter()
    for bundle in tape:
        counts.update({engine: len(slots) for engine, slots in bundle.items()})
    result = {
        "arm": args.mux,
        "stats": {
            k: v
            for k, v in stats.items()
            if k in ("cycles", "transform_sites") or k.startswith("cpsat_") and k != "cpsat_wall_secs"
        },
        "engine_issues": counts,
        "arithmetic_lanes": counts["alu"] + 8 * counts["valu"],
        "peak_live_words": json.loads(ssa.read_bytes())["peak_live_words"],
        "kernel_sha256": sha256(kernel.read_bytes()).hexdigest(),
        "ssa_sha256": sha256(ssa.read_bytes()).hexdigest(),
        "replay": replay(kernel, ssa),
    }
    (directory / "receipt.json").write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    main()
