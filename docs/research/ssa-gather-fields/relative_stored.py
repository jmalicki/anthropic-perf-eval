"""Compile and replay a signed parent cursor, a stored successor, and its outgoing carry."""

import argparse
from collections import Counter
from hashlib import sha256
import json
import os
import sys
from pathlib import Path

from native_anchor_study import options
from solver.count_bounds.record_region import place_relative_records


def layout(plan, arm):
    opts = options(plan, "half" if arm == "half" else "single")
    parent, middle, last = opts["packet_records"]
    if arm == "four":
        middle["anchor"]["per_descendant"] = True
        parent["lease_values"] = middle["lease_values"] = True
    capacity = opts["batch_size"] * (1 + parent.get("lease_values", False))
    width = len(middle["fields"]) + {"four": 4, "half": 2}.get(arm, 1)
    region = place_relative_records(1 << parent["depth"], len(parent["fields"]), width, capacity)
    if region is None:
        raise ValueError("relative layout exceeds its memory lease")
    parent.update(stride=region.stride, offset=region.origin)
    middle.update(
        offset=0, bilinear=dict(source_offset=region.origin, source_stride=region.stride, strides=list(region.steps))
    )
    if arm == "bank":
        middle["anchor_bank_count"] = 1
    if arm == "single-select":
        last["digit_flow"] = True
    opts["packet_address_reuse_prefix"][middle["depth"]] = 0
    opts["packet_address_full_bias_sites"] = [
        x for x in opts["packet_address_full_bias_sites"] if x[0] != middle["depth"]
    ]
    if arm.startswith("pitch-four"):
        last.update(stride=4, tree_resident=0)
    if arm.endswith("half-bias") or arm.endswith("full-bias"):
        cohorts = opts["batch_size"] // 8
        groups = cohorts // 2 if arm.endswith("half-bias") else cohorts
        opts["packet_address_full_bias_sites"] += [[9, i] for i in range(groups)]
    return opts


def check_addresses(arm, tape, ssa):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "region-aware-packet-carry"))
    from carry_trace import replay_addresses

    width = {"half": 5, "four": 7}.get(arm, 4)
    pitch = 4 if arm.startswith("pitch-four") else 3
    offset = 0 if pitch == 4 else 119

    # A child band holds all eight parent ordinals. Heap order LL/LR/RL/RR
    # maps to band 1/0/3/4 around the parent band at 2.
    def expected(entry, r, node):
        if r == 5:
            parent, suffix = divmod(node - 31, 4)
            return entry[5] + width * (8 * (1, 0, 3, 4)[suffix] + parent)
        if r == 7:
            return entry[4] + offset + pitch * (node - 127)
        return entry[4] + node - 7

    return replay_addresses(tape, ssa, expected, bank_reload_round=5 if arm == "bank" else None)


def run(arm, stage, out, digit_choice=False):
    from generate_ssa_kernel import save_kernel_to_json
    from kernel_build_args import build_kernel_with_args
    from scripts.memory_contract_report import report
    from solver.emission_plan import expand_plan
    from solver.memory_contract import MemoryContract
    from verification.kernel_dataflow import check

    plan = json.loads(Path("docs/studies/stage1-graded-883-plan.json").read_bytes())
    opts = layout(plan, arm)
    rows = expand_plan(plan, 16, 32, 10)
    if stage != "greedy":
        opts.update(
            use_greedy=False,
            enable_eliminate_vbroadcast=False,
            cpsat_split_shift_hint=True,
            cpsat_greedy_bounds="policy-only",
            cpsat_greedy_alap_slack="none",
            cpsat_symmetry_rows="none",
            cpsat_makespan_rows="none",
            cpsat_objective="makespan",
            cpsat_deterministic_time=2,
            cpsat_workers=1,
            cpsat_interleave=True,
            cpsat_random_seed=0,
            force_zero_gap=True,
            cpsat_supplied_affine_select=digit_choice,
        )
    os.chdir(out)
    model = out / "model.pb"
    if stage == "export":
        os.environ.update(CPSAT_EXPORT_ONLY="1", CPSAT_EXPORT_MODEL=str(model))
    elif stage == "replay":
        comparison = out / "comparison.json"
        if comparison.is_file():
            comp = json.loads(comparison.read_bytes())
            expected_cycles = comp["cycles"]
        else:
            comp = json.loads((out / "projection.json").read_bytes())
            expected_cycles = comp["objective"]
        if comp["model_sha256"] != sha256(model.read_bytes()).hexdigest() or expected_cycles is None:
            raise ValueError("solver receipt differs from native model")
        os.environ["CPSAT_REPLAY_DIR"] = str(out)
    ssa = out / "ssa.json"
    try:
        tape, stats = build_kernel_with_args(emission_plan=rows, output_json=str(ssa), verbose=False, **opts)
    except (ValueError, RuntimeError) as exc:
        if stage == "export" and "export-only: model written" in str(exc) and model.is_file():
            return
        raise
    if stage == "export":
        raise ValueError("expected early return with source model")
    kernel = out / "kernel.json"
    contract = MemoryContract.parse(opts["memory_contract"])
    save_kernel_to_json(tape, str(kernel), 10, 256, 16, 123, values_only=True, memory_contract=contract)
    record = json.loads(kernel.read_bytes())
    if MemoryContract.from_record(record) != contract:
        raise ValueError("kernel declares a different memory contract")
    schedule = json.loads(ssa.read_bytes())
    checked = check(record, schedule)
    physical = report(kernel, layouts="all")
    if not checked.ok or not physical["ok"]:
        raise ValueError((checked.findings[:3], physical["violations"]))
    counts = Counter(e for bundle in tape for e, slots in bundle.items() for _ in slots)
    result = dict(
        arm=arm,
        digit_choice=digit_choice,
        cycles=len(tape),
        issued=counts,
        arithmetic=counts["alu"] + 8 * counts["valu"],
        ordered_tape=sha256(json.dumps(tape, separators=(",", ":")).encode()).hexdigest(),
        peak=stats["peak_live"],
        graded=physical["summary"],
        address_checks=check_addresses(arm, tape, schedule),
    )
    if stage == "replay":
        if expected_cycles != len(tape):
            raise ValueError("lowered tape differs from solver receipt")
    (out / "physical.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result))


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "arm",
        choices=(
            "single",
            "half",
            "four",
            "bank",
            "single-select",
            "pitch-three-half-bias",
            "pitch-three-full-bias",
            "pitch-four",
            "pitch-four-half-bias",
            "pitch-four-full-bias",
        ),
    )
    ap.add_argument("stage", choices=("greedy", "export", "replay"))
    ap.add_argument("out", type=Path)
    ap.add_argument("--digit-choice", action="store_true")
    args = ap.parse_args()
    out = args.out.resolve()
    if args.stage != "replay":
        out.mkdir(parents=True)
    run(args.arm, args.stage, out, args.digit_choice)
