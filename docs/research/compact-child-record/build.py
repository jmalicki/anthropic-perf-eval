"""Rebuild compact three-field packets using the ordinary native compiler."""

import argparse
from collections import Counter
import json
from pathlib import Path
import sys

from generate_ssa_kernel import save_kernel_to_json
from kernel_build_args import build_kernel_with_args
from scripts.memory_contract_report import report
from solver.count_bounds.replay import replay
from solver.emission_plan import expand_plan

from hashlib import sha256

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "r5-rank-carry"))
from measure import options_for


def compact_inputs(direct, r9_full_bias=0, preserve_bias_selects=False):
    plans = Path("docs/studies")
    plan = json.loads((plans / "stage1-graded-888-plan.json").read_bytes())
    compact = json.loads((plans / "stage1-graded-883-plan.json").read_bytes())["build_options"]
    options = options_for(plan, "original")
    for name in (
        "packet_groups",
        "packet_levels",
        "shallow_packet_groups",
        "packet_third_level_groups",
        "packet_grandchild_bank_limit",
        "packet_grandchild_shared_sink",
        "packet_child_shared_bank_sites",
        "packet_child_dedicated_bank",
    ):
        options.pop(name, None)
    for key in ("packet_records", "packet_address_reuse_prefix", "deep_pointer_prefix"):
        options[key] = compact[key]
    options["packet_address_flow_bias"] = False
    options["transform"] = [kind for kind in options["transform"] if kind != "packet-grandchild-bank"]
    options["pack_xor_prefix"] = list(options["pack_xor_prefix"])
    options["pack_xor_prefix"][6] = 0 if direct else 31
    if direct:
        options["packet_address_full_bias_sites"] = compact["packet_address_full_bias_sites"]
        options["packet_strided_selects"] = list(options["packet_strided_selects"]) + [
            (visit, group, 2) for visit in (6, 8) for group in range(32) if (visit, group) != (6, 31)
        ]
        options["transform"].append("route-lanes-scratch-one")
        options["route_lane_sites"] = [0]
    if preserve_bias_selects:
        options["transform"].remove("parallel-mux-fma")
    if r9_full_bias:
        if not direct or not 0 < r9_full_bias <= 32:
            raise ValueError("R9 full bias requires direct mode and a group count from 1 to 32")
        options["packet_address_full_bias_sites"] = [
            *options["packet_address_full_bias_sites"],
            *((9, group) for group in range(r9_full_bias)),
        ]
    return plan, options


def emit(out, plan, options, direct):
    out = out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    ssa, kernel = out / "ssa.json", out / "kernel.json"
    tape, stats = build_kernel_with_args(
        emission_plan=expand_plan(plan, 16, 32, 10),
        output_json=str(ssa),
        use_git_sha=False,
        **options,
    )
    save_kernel_to_json(tape, kernel, 10, 256, 16, 123, memory_contract="graded")
    schedule = json.loads(ssa.read_bytes())
    selected = stats.get("route_lane_selected_sources", [])
    if direct and [tuple(site[1:]) for site in selected] != [(6, 31)]:
        raise ValueError(f"expected one R6 group 31 implementation, found {selected}")
    counts = Counter(engine for bundle in tape for engine, slots in bundle.items() for _ in slots)
    visits = Counter((op.get("region") or {}).get("round") for op in schedule["ssa_ops"] if op["opcode"] == "vload")
    if [visits[i] for i in (7, 8, 9)] != [256, 0, 256]:
        raise ValueError(f"unexpected visit loads {visits}")
    if not report(kernel, layouts="all")["ok"]:
        raise ValueError("memory frame failed")
    result = {
        "cycles": len(tape),
        "issued": counts,
        "arithmetic_lanes": counts["alu"] + 8 * counts["valu"],
        "peak_live": stats["peak_live"],
        "selected": selected,
        "frame": True,
        "replay": replay(kernel, ssa),
        "visit_vloads": {i: visits[i] for i in (3, 5, 6, 7, 8, 9, 10)},
        "ssa_sha256": sha256(ssa.read_bytes()).hexdigest(),
        "kernel_sha256": sha256(kernel.read_bytes()).hexdigest(),
    }
    (out / "receipt.json").write_text(json.dumps(result, indent=2) + "\n")


def build(out, direct, r9_full_bias=0, preserve_bias_selects=False, *, post_transform=(), verbose=False):
    plan, options = compact_inputs(direct, r9_full_bias, preserve_bias_selects)
    options["transform"].extend(post_transform)
    if verbose:
        options["verbose"] = True
    emit(out, plan, options, direct)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--direct", action="store_true")
    parser.add_argument("--r9-full-bias", type=int, default=0)
    parser.add_argument("--preserve-bias-selects", action="store_true")
    parser.add_argument("--post-transform", action="append", default=[])
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()
    build(
        args.output,
        args.direct,
        args.r9_full_bias,
        args.preserve_bias_selects,
        post_transform=args.post_transform,
        verbose=args.verbose,
    )
