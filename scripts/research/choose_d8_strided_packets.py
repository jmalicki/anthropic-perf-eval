"""Price D7–D8 four-pointer packet readouts, then compile a Stage 1 cover."""

import argparse
from collections import Counter
from dataclasses import asdict
import json
from pathlib import Path
import subprocess

from generate_ssa_kernel import save_kernel_to_json
from kernel_build_args import build_kernel_with_args
from scripts.research.tree_packet_lease import carry_witness, geometry_witness, options, records
from scripts.study_bank_pointer import simulator_check
from solver.count_bounds.record_layouts import choose, unplaced_schedule
from solver.count_bounds.strided_packets import materialize, project
from verification.kernel_dataflow import check


def compile_cover(out, label, build, recipe, picks):
    schedule_path = out / f"{label}.ssa.json"
    tape, stats = build_kernel_with_args(
        output_json=str(schedule_path), use_git_sha=False, verbose=False,
        **(build | {"packet_records": recipe, "packet_strided_selects": picks}),
    )
    graph = json.loads(schedule_path.read_text())
    kernel_path = out / f"{label}.kernel.json"
    save_kernel_to_json(tape, str(kernel_path), 10, 256, 16, 123)
    kernel = json.loads(kernel_path.read_text())
    counts = Counter(op["engine"] for op in graph["ops"])
    streams = Counter(op["region"]["group"] for op in graph["ssa_ops"]
                      if op["opcode"] == "demanded_packet_select")
    if streams != Counter({group: 2 for _, group, _ in picks}):
        raise ValueError("the selected cover and emitted packet streams differ")
    proof = check(kernel, graph)
    strict = subprocess.run(["sh", "scripts/check_upstream.sh", "--strict", "--kernel", str(kernel_path)],
                            capture_output=True, text=True, check=False)
    (out / f"{label}.strict.log").write_text(strict.stdout + strict.stderr)
    return {
        "selected_groups": sorted(streams), "cycles": simulator_check(tape)["cycles"],
        "peak_scratch": stats["peak_live"], "slots": dict(counts),
        "pooled_arithmetic": counts["alu"] + 8 * counts["valu"],
        "carry_groups": carry_witness(graph), "geometry": geometry_witness(recipe),
        "dataflow": proof.ok, "dataflow_findings": [f.message for f in proof.findings[:4]],
        "strict": strict.returncode == 0,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--optimized", action="store_true")
    parser.add_argument("--groups", nargs="+", type=int, default=[0],
                        help="Group sites offered to Stage 1 (default: group 0)")
    parser.add_argument("--all", action="store_true", help="Offer all 32 group sites")
    parser.add_argument("--groups-in-flight", type=int, default=32)
    parser.add_argument("--stagger", type=int, help="Override the native wavefront stagger for all covers")
    parser.add_argument("--compile-cover", action="store_true",
                        help="Compile the lowest-work returned Stage 1 cover")
    args = parser.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)

    groups = list(range(32)) if args.all else args.groups
    picks = [[8, group, 2] for group in groups]
    build = options(args.optimized) | {
        "greedy_groups_in_flight": args.groups_in_flight,
        "deep_pointer_mode": "window-flow",
        "deep_pointer_prefix": [32 if round_num == 9 else 0 for round_num in range(16)],
        "packet_address_reuse_prefix": [32 if round_num == 9 else 0 for round_num in range(16)],
    }
    if args.stagger is not None:
        build["greedy_stagger_cycles"] = args.stagger
    physical = dict(four_pointers=True, tree_first=True)
    original = records(40, 1040, **physical)
    forward = records(40, 1040, **physical, forward_d7=True)
    keep = unplaced_schedule(build, forward, out / "forward.unplaced.json")
    offer = unplaced_schedule(build | {"packet_strided_selects": picks},
                              forward, out / "offer.unplaced.json")
    problem, recipes = project(keep, offer, child_round=8)
    stage1 = choose(problem)
    report = {
        "stage1": stage1, "background": asdict(problem.background),
        "providers": {p.id: asdict(p.work) for p in problem.providers},
        "builds": {},
    }
    report_path = out / "summary.json"
    cases = [("incumbent", original, []), ("forward", forward, []), ("offered", forward, picks)]
    if args.compile_cover and stage1["covers"]:
        by_id = {p.id: p for p in problem.providers}
        chosen = min(stage1["covers"], key=lambda cover: sum(
            by_id[name].work.resources()[0] for name in cover))
        selected = materialize(problem, recipes, chosen)["packet_strided_selects"]
        if {tuple(pick) for pick in selected} not in (set(), {tuple(pick) for pick in picks}):
            cases.append(("stage1", forward, selected))
        report["stage1_selected_groups"] = sorted(group for _, group, _ in selected)

    for label, recipe, selected in cases:
        try:
            report["builds"][label] = compile_cover(out, label, build, recipe, selected)
        except (RuntimeError, ValueError) as exc:
            report["builds"][label] = {"refused": str(exc)}
        report_path.write_text(json.dumps(report, indent=2) + "\n")
        print(label, report["builds"][label].get("cycles", report["builds"][label].get("refused")), flush=True)


if __name__ == "__main__":
    main()
