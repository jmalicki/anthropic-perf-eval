"""Compare native original and forwarded compiler arms with matched solver budgets."""

import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path

from generate_ssa_kernel import save_kernel_to_json
from kernel_build_args import build_kernel_with_args
from solver.count_bounds.replay import simulate_samples
from solver.emission_plan import expand_plan
from verification.kernel_dataflow import check


def settings(profile):
    if profile == "reduced":
        return (2, 8, 2), {
            "transform": ["header-read"],
            "execution_contract": "graded",
            "values_only": True,
            "enable_valu_shift": False,
            "cpsat_makespan_rows": "floor",
        }
    plan = json.loads(Path("docs/studies/stage1-graded-883-plan.json").read_text())
    return (10, 256, 16), plan["build_options"] | {
        "emission_plan": expand_plan(plan, 16, 32, 10),
        "address_forms": {f"r3.g{group}": form for group, form in enumerate(plan["incumbent"]["address_encoding"])},
        "enable_eliminate_vbroadcast": False,
        "cpsat_split_shift_hint": True,
        "cpsat_greedy_bounds": "policy-only",
        "cpsat_greedy_alap_slack": "none",
        "cpsat_symmetry_rows": "none",
        "cpsat_makespan_rows": "none",
        "cpsat_interleave": True,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--profile", choices=("reduced", "full"), default="reduced")
    parser.add_argument("--export-models", action="store_true")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    reduced = args.profile == "reduced"
    (height, batch, rounds), base = settings(args.profile)
    for forward in (False, True):
        name = "forced" if forward else "original"
        options = base.copy()
        if forward:
            transforms = options["transform"] = list(base["transform"])
            transforms.insert(transforms.index("header-read") + 1, "header-load-forward")
        if args.export_models:
            os.environ["CPSAT_EXPORT_MODEL"] = str((args.output / f"{name}.pb").resolve())
        schedule_path = args.output / f"{name}.ssa.json"
        tape_path = args.output / f"{name}.kernel.json"
        instrs, stats = build_kernel_with_args(
            **(options | dict(forest_height=height, batch_size=batch, rounds=rounds, use_greedy=False)),
            cpsat_workers=1,
            cpsat_random_seed=0,
            cpsat_deterministic_time=1 if reduced else 2,
            cpsat_time_limit=120 if reduced else 480,
            cpsat_objective="makespan",
            output_json=str(schedule_path),
            verbose=True,
        )
        save_kernel_to_json(instrs, str(tape_path), height, batch, rounds, 123, values_only=True)
        tape = json.loads(tape_path.read_text())
        schedule = json.loads(schedule_path.read_text())
        assert check(tape, schedule).ok
        replay = simulate_samples(tape, index_store_words=None if reduced else batch)
        if reduced:
            assert stats["cpsat_status"].lower() == "optimal"
        assert dict(stats.get("transform_sites") or {}).get("header-load-forward", 0) == int(forward)
        slots = Counter()
        for bundle in instrs:
            for engine, instructions in bundle.items():
                slots[engine] += len(instructions)
        print(
            json.dumps(
                {
                    "arm": name,
                    "cycles": stats["cycles"],
                    "status": stats["cpsat_status"],
                    "deterministic_time": stats["cpsat_deterministic_time"],
                    "digest": hashlib.sha256(json.dumps(instrs, separators=(",", ":")).encode()).hexdigest(),
                    "peak_scratch": stats["peak_live"],
                    "slots": slots,
                    "samples": replay["samples"],
                }
            ),
            flush=True,
        )


if __name__ == "__main__":
    main()
