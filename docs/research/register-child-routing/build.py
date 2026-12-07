"""Compare packed XOR, assembled inputs and directly selected R6 register lanes."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import sys

from generate_ssa_kernel import save_kernel_to_json
from kernel_build_args import build_kernel_with_args
from scripts.memory_contract_report import report
from solver.count_bounds.replay import simulate_samples
from solver.emission_plan import expand_plan
from verification.kernel_dataflow import check, format_report


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "r5-rank-carry"))
from measure import options_for


def build(plan, arm, prefix, out, sites):
    options = options_for(plan, arm)
    # A zero prefix keeps every child in canonical select-then-XOR form.
    options["pack_xor_prefix"] = list(options["pack_xor_prefix"])
    options["pack_xor_prefix"][6] = prefix
    options["transform"] = [*options["transform"], "route-lanes-scratch-one"]
    options["route_lane_sites"] = list(sites)
    out.mkdir(parents=True, exist_ok=True)
    ssa, kernel = out / "ssa.json", out / "kernel.json"
    tape, stats = build_kernel_with_args(
        emission_plan=expand_plan(plan, 16, 32, 10),
        output_json=str(ssa),
        use_git_sha=False,
        **options,
    )
    save_kernel_to_json(tape, kernel, 10, 256, 16, 123, memory_contract="graded")
    code = json.loads(kernel.read_bytes())
    data = json.loads(ssa.read_bytes())
    proof = check(code, data)
    if not proof.ok:
        raise ValueError(format_report(proof))
    frame = report(kernel, layouts="all")
    if not frame["ok"]:
        raise ValueError(frame["violations"])
    issued = Counter()
    for bundle in tape:
        issued.update({engine: len(ops) for engine, ops in bundle.items()})
    result = dict(
        cycles=len(tape),
        issued=issued,
        arithmetic=issued["alu"] + 8 * issued["valu"],
        peak=stats["peak_live"],
        catalog=stats["route_lane_candidates"],
        applied=stats["route_lane_selected_sources"],
        samples=simulate_samples(code, seeds=(123, 9241))["samples"],
        ssa_sha256=sha256(ssa.read_bytes()).hexdigest(),
        tape_sha256=sha256(json.dumps(tape, separators=(",", ":"), sort_keys=True).encode()).hexdigest(),
    )
    (out / "receipt.json").write_text(json.dumps(result, indent=2) + "\n")
    return result


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("output", type=Path)
    p.add_argument("arm", choices=("original", "a-carry"))
    p.add_argument("count", type=int)
    p.add_argument(
        "--bank-other-children",
        action="store_true",
        help="Route the remaining unbanked group results through the existing R6 STORE bank",
    )
    args = p.parse_args()
    plan = json.loads(Path("docs/studies/stage1-graded-888-plan.json").read_bytes())
    groups = plan["groups"]
    banks = {g for r, g in plan["build_options"]["packet_child_shared_bank_sites"] if r == 6}
    if args.count < 1 or args.count > groups - len(banks):
        p.error("count must fit the unbanked child cohort")
    if args.bank_other_children:
        available = sorted(set(range(groups)) - banks)
        banks.update(available[: -args.count])
        plan["build_options"]["packet_child_shared_bank_sites"] = [(6, g) for g in sorted(banks)]
    prefix = 0 if args.count == groups - len(banks) else groups - args.count
    expected = set(range(prefix, groups)) - banks
    if len(expected) != args.count:
        p.error("this prefix would also replace one of the source bank groups")
    original = build(plan, args.arm, prefix, args.output / "assembled", [])
    chosen = [i for i, (_, r, g) in enumerate(original["catalog"]) if r == 6 and g in expected]
    if {original["catalog"][i][2] for i in chosen} != expected or len(chosen) != len(expected):
        raise ValueError(f"unexpected child selection candidates: {original['catalog']}")
    direct = build(plan, args.arm, prefix, args.output / "direct", chosen)
    if direct["catalog"] != original["catalog"] or {tuple(x) for x in direct["applied"]} != {
        tuple(original["catalog"][i]) for i in chosen
    }:
        raise ValueError("discovery changed before the selected SSA implementation was applied")
