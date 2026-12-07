"""Rebuild and check banked packet-cursor controls with the native compiler."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from generate_ssa_kernel import save_kernel_to_json
from kernel_build_args import build_kernel_with_args
from scripts.memory_contract_report import report
from solver.count_bounds.replay import simulate_samples
from solver.emission_plan import expand_plan
from verification.kernel_dataflow import check, format_report

ARMS = ("original", "rank-original", "rank-direct", "a-original", "a-carry", "mixed-carry")


def options_for(plan, arm):
    forms = {f"r3.g{group}": form for group, form in enumerate(plan["incumbent"]["address_encoding"])}
    options = plan["build_options"] | dict(forest_height=10, batch_size=256, rounds=16, address_forms=forms)
    options["transform"] = [*options["transform"], "parallel-mux-fma"]
    selected = options["packet_strided_selects"].copy()
    existing = {(round_number, group) for round_number, group, _ in selected}
    selected.extend(
        (round_number, group, 2)
        for round_number in (4, 15)
        for group in range(32)
        if (round_number, group) not in existing
    )
    options["packet_strided_selects"] = selected
    if arm.startswith("a-"):
        options["address_forms"] = dict.fromkeys(forms, "e" if arm == "a-carry" else "a")
    if arm == "mixed-carry":
        options["address_forms"] = {key: "e" if form == "a" else form for key, form in forms.items()}
    if arm.startswith("rank-"):
        options.pop("address_forms")
    if arm == "rank-direct":
        prefix = options["packet_address_reuse_prefix"].copy()
        prefix[5] = 0
        options["packet_address_reuse_prefix"] = prefix
    return options


def measure(plan, arm, output):
    directory = output / arm
    directory.mkdir(parents=True, exist_ok=True)
    schedule = directory / "ssa.json"
    kernel = directory / "kernel.json"
    tape, stats = build_kernel_with_args(
        emission_plan=expand_plan(plan, 16, 32, 10),
        output_json=str(schedule),
        use_git_sha=False,
        verbose=True,
        **options_for(plan, arm),
    )
    save_kernel_to_json(tape, kernel, 10, 256, 16, 123, memory_contract="graded")
    schedule_raw = schedule.read_bytes()
    kernel_data = json.loads(kernel.read_bytes())
    physical = check(kernel_data, json.loads(schedule_raw))
    assert physical.ok, format_report(physical)
    frame = report(kernel, layouts="all")
    assert frame["ok"], frame["violations"]
    sampled = simulate_samples(kernel_data, seeds=(123, 9241))
    counts = Counter(engine for bundle in tape for engine, ops in bundle.items() for _ in ops)
    return {
        "cycles": len(tape),
        "weighted_arithmetic": counts["alu"] + 8 * counts["valu"],
        "engines": counts,
        "peak_scratch": stats["peak_live"],
        "ssa_sha256": sha256(schedule_raw).hexdigest(),
        "tape_sha256": sha256(json.dumps(tape, separators=(",", ":"), sort_keys=True).encode()).hexdigest(),
        "samples": sampled["samples"],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("arms", nargs="+", choices=ARMS)
    args = parser.parse_args()
    plan = json.loads(Path("docs/studies/stage1-graded-888-plan.json").read_bytes())
    for arm in args.arms:
        print(arm, json.dumps(measure(plan, arm, args.output), sort_keys=True), flush=True)


if __name__ == "__main__":
    main()
