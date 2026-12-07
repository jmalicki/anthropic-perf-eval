"""Run matched native deterministic schedules for a compact split signed provider."""

import argparse
from collections import Counter
from hashlib import sha256
import json
import math
from pathlib import Path

from kernel_build_args import args_to_build_kwargs
from scheduler_rs import build_tick_tock_kernel_ssa
from verification.kernel_dataflow import check

from split_control import OVERWRITE, options, replay

SHAPE = {"height": 6, "batch": 88, "rounds": 7}


def records(split):
    parent = {"depth": 3, "offset": 0, "fields": [0, 1, 2]}
    child = {"depth": 5, "offset": 24, "fields": [0, 1, 2]}
    if not split:
        return [parent | {"lease_values": True}, child | {"lease_values": True}]
    signed = {"pitch": 88, "strides": [9, 6], "tree_offset": 8}
    return [
        parent | {"offset": 51, "signed_product": signed},
        child
        | {
            "offset": 0,
            "bilinear": {
                "source_offset": 51,
                "source_stride": 3,
                "source_signed_product": signed,
                "strides": [16, -15],
            },
        },
    ]


def run(arm, budget, out, tight_horizon=False, engine_rows=False):
    protected = arm == "protected" or arm == "protected-refusal"
    split = arm in ("forced", "protected-refusal")
    contract = "frame-preserving" if protected else OVERWRITE
    recipe = records(split)
    opts = options(recipe, contract, SHAPE["rounds"]) | {
        "forest_height": SHAPE["height"],
        "batch_size": SHAPE["batch"],
        "greedy_groups_in_flight": 8,
    }
    if budget:
        opts.update(
            use_greedy=False,
            cpsat_workers=1,
            cpsat_interleave=False,
            cpsat_random_seed=0,
            cpsat_objective="makespan",
            cpsat_deterministic_time=budget,
            cpsat_time_limit=300,
            cpsat_greedy_alap_slack="none",
            cpsat_greedy_bounds="policy-only",
            force_zero_gap=True,
        )
    if budget and tight_horizon:
        opts.update(cpsat_horizon_num_ops=False, cpsat_horizon_max_latency=False)
    if budget and engine_rows:
        opts.update(cpsat_makespan_rows="engine_load", cpsat_probing_level=0)
    out.mkdir(parents=True, exist_ok=True)
    schedule = out / "ssa.json"
    kwargs = args_to_build_kwargs(**opts, output_json=str(schedule))
    try:
        tape, stats = build_tick_tock_kernel_ssa(**(kwargs | {"verbose": False}))
    except (ValueError, RuntimeError) as error:
        if arm == "protected-refusal" and "disposable Tree and Indices" not in str(error):
            raise
        return {"error": str(error), "budget": budget, "contract": contract}
    assert arm != "protected-refusal"
    assert not stats["budget_exceeded"]
    program = json.loads(schedule.read_bytes())
    checked = check(tape, program)
    assert checked.ok, checked.findings[:3]
    samples = replay(tape, recipe, program, **SHAPE)
    (out / "kernel.json").write_text(json.dumps(tape, separators=(",", ":")))
    return {
        "shape": SHAPE,
        "budget": budget,
        "tight_horizon": tight_horizon,
        "engine_rows": engine_rows,
        "contract": contract,
        "solver": {
            k: stats[k]
            for k in (
                "cpsat_status",
                "cpsat_stop",
                "cpsat_deterministic_time",
                "lb_scope",
                "lb_cycles",
                "cpsat_variables",
                "cpsat_constraints",
            )
            if k in stats
        },
        "cycles": max(row["cycles"] for row in samples),
        "peak_scratch": stats["peak_live"],
        "issues": Counter(engine for bundle in tape for engine, slots in bundle.items() for _ in slots),
        "digest": sha256(json.dumps(tape, separators=(",", ":")).encode()).hexdigest(),
        "samples": samples,
    }


def compare(directory):
    names = ("original", "forced", "protected", "protected-refusal")
    arms = {name: json.loads((directory / name / "receipt.json").read_bytes()) for name in names}
    original, forced, protected = (arms[name] for name in names[:3])
    for key in ("shape", "budget", "tight_horizon", "engine_rows"):
        assert original[key] == forced[key] == protected[key]
    assert original["contract"] == forced["contract"] == OVERWRITE
    assert protected["contract"] == "frame-preserving"
    assert "disposable Tree and Indices" in arms["protected-refusal"]["error"]
    assert all(arm["solver"]["lb_scope"] == "emission" for arm in (original, forced, protected))
    winner = min(("original", "forced"), key=lambda name: (arms[name]["cycles"], name != "original"))
    lower = min(arm["solver"]["lb_cycles"] for arm in (original, forced))
    return {
        "arms": arms,
        "open_tree_may_overwrite": {"chosen_arm": winner, "lower_cycles": lower, "cycles": arms[winner]["cycles"]},
        "open_frame_preserving": {
            "chosen_arm": "protected",
            "lower_cycles": protected["solver"]["lb_cycles"],
            "cycles": protected["cycles"],
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("arm", choices=("original", "forced", "protected", "protected-refusal", "compare"))
    parser.add_argument("out", type=Path)
    parser.add_argument("--budget", type=float)
    parser.add_argument("--tight-horizon", action="store_true", help="keep the native greedy-derived horizon")
    parser.add_argument("--engine-rows", action="store_true", help="add engine-load makespan rows and skip probing")
    args = parser.parse_args()
    if args.budget is not None and (not math.isfinite(args.budget) or args.budget <= 0):
        parser.error("--budget must be positive and finite")
    if args.arm == "compare":
        print(json.dumps(compare(args.out), indent=2))
        return
    result = run(args.arm, args.budget, args.out, args.tight_horizon, args.engine_rows)
    (args.out / "receipt.json").write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    main()
