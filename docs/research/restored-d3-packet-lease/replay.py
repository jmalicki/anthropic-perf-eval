"""Replay the cold reserve control and the restored D3 packet layouts."""

import argparse
from collections import Counter
from copy import deepcopy
import json
from pathlib import Path

from kernel_build_args import build_kernel_with_args
from scripts.address_forms_producer import match_sites, materialise
from scripts.reduced_ladder import tape_sha
from scripts.research.graded_root_prefixes import check_frame
from solver.emission_plan import expand_plan
from verification.kernel_dataflow import check, format_report

ROOT = Path(__file__).resolve().parents[3]
EXPECTED_CYCLES = {
    "control": 883,
    "relocate": 884,
    "reorder": 884,
    "anchor-mirror": 887,
    "anchor-16": 888,
    "anchor": 889,
    "anchor-chain": 888,
}


def build_options(plan, variant):
    chain = variant == "anchor-chain"
    if chain:
        variant = "anchor"
    options = deepcopy(plan["build_options"])
    if variant != "control":
        shallow, deep, distal = options["packet_records"]
        shallow.update(tree_resident=7, tree_resident_restore=True)
        if variant != "relocate":
            deep.update(offset=384, lease_values=True)
            distal.update(offset=0)
        if variant in {"anchor-mirror", "anchor-16", "anchor"}:
            deep.update(lookbehind=True, fields=[0, 2, 3], anchor={"field": 1, "target_depth": 7})
        if variant == "anchor-16":
            distal.update(lookup="anchor", anchor_users=list(range(16, 32)))
            options["packet_address_reuse_prefix"][7] = 16
        if variant == "anchor":
            distal.update(lookup="anchor")
            options["packet_address_reuse_prefix"][7] = 0
    if chain:
        options["packet_records"][1]["anchor"]["chain_setup_offsets"] = True
    return options


def replay(out, plan, variant, expected_cycles):
    options = build_options(plan, variant)
    options.update(forest_height=10, batch_size=256, emission_plan=expand_plan(plan, 16, 32, 10), verbose=False)
    out.mkdir()
    base = out / "base.json"
    build_kernel_with_args(output_json=str(base), **options)
    source = json.loads(base.read_bytes())
    encoding = plan["incumbent"]["address_encoding"]
    forms = {
        str(site["address"]): encoding[site["region"]["group"]]
        for site in match_sites(source)
        if site["region"]["round"] == 3
    }
    if len(forms) != 32:
        raise ValueError(f"{variant}: expected 32 matched R3 address forms, got {len(forms)}")
    options.update(materialise(forms, source))
    path = out / "physical.json"
    code, stats = build_kernel_with_args(output_json=str(path), **options)
    if stats.get("budget_exceeded") or stats.get("relaxed_scratch"):
        raise ValueError(f"{variant}: scratch budget exceeded")
    if stats["cycles"] != expected_cycles:
        raise ValueError(f"{variant}: expected {expected_cycles} cycles, got {stats['cycles']}")
    tape = dict(instrs=code, values_only=True, forest_height=10, batch_size=256, rounds=16)
    (out / "kernel.json").write_text(json.dumps(tape, separators=(",", ":")))
    issues = Counter(engine for bundle in code for engine, slots in bundle.items() for _ in slots)
    ssa = json.loads(path.read_bytes())
    report = check(tape, ssa)
    if not report.ok:
        raise ValueError(format_report(report))
    frames = check_frame(code, 16)
    if len(frames) != 8:
        raise ValueError(f"{variant}: expected eight protected frame replays")
    arithmetic = issues["alu"] + 8 * issues["valu"]
    return {
        "variant": variant,
        "cycles": stats["cycles"],
        "instructions_sha256": tape_sha(tape),
        "issues": dict(issues),
        "arithmetic_lanes": arithmetic,
        "arithmetic_floor": (arithmetic + 59) // 60,
        "peak_live_words": ssa["peak_live_words"],
        "scratch_words_used": ssa["scratch_words_used"],
        "strict_dataflow": report.ok,
        "frames": frames,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--variant", choices=EXPECTED_CYCLES)
    args = parser.parse_args()
    args.out.mkdir()
    plan = json.loads((ROOT / "docs/studies/stage1-graded-883-plan.json").read_bytes())
    results = []
    variants = [args.variant] if args.variant else EXPECTED_CYCLES
    for variant in variants:
        cycles = EXPECTED_CYCLES[variant]
        row = replay(args.out / variant, plan, variant, cycles)
        print(json.dumps(row), flush=True)
        results.append(row)
    (args.out / "receipt.json").write_text(json.dumps(results, indent=2) + "\n")


if __name__ == "__main__":
    main()
