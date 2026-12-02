"""Rebuild and compare per-group native child-arm choices on the archived 895 plan."""

import argparse
from collections import Counter
import json
import multiprocessing
import os
from pathlib import Path
import subprocess
import sys

from generate_ssa_kernel import save_kernel_to_json
from kernel_build_args import build_kernel_with_args
from scripts.address_forms_producer import match_sites, materialise
from scripts.study_bank_pointer import simulator_check
from scripts.verify_address_execution_contracts import PLAN, ROOT
from solver.count_bounds.child_arm_layouts import discover, materialize, project
from solver.count_bounds.providers import solve
from solver.emission_plan import expand_plan


def measurement_report(instructions, peak, schedule):
    measured = simulator_check(instructions)
    counts = dict(Counter(op["engine"] for op in schedule["ops"]))
    return measured | {"peak": peak, "slots": counts}


def build(out, stem, options, emission):
    first = out / "pre-address.ssa.json"
    build_kernel_with_args(emission_plan=emission, output_json=str(first), verbose=False, **options)
    graph = json.loads(first.read_text())
    # Rebind the archived witness's per-group address choices to this actual graph.
    sites = sorted(match_sites(graph), key=lambda site: site["region"]["group"])
    forms = {str(site["address"]): f for site, f in zip(sites, "aa" + "b" * 30, strict=True)}
    options = options | materialise(forms, graph)
    ssa, kernel = out / f"{stem}.ssa.json", out / f"{stem}.kernel.json"
    instructions, stats = build_kernel_with_args(emission_plan=emission, output_json=str(ssa), verbose=False, **options)
    save_kernel_to_json(instructions, str(kernel), 10, 256, 16, 0)
    schedule = json.loads(ssa.read_text())
    return schedule, measurement_report(instructions, stats["peak_live"], schedule)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--site", type=int, nargs=2, metavar=("ROUND", "GROUP"))
    parser.add_argument("--strict", action="store_true")
    parser.add_argument("--prove", action="store_true")
    args = parser.parse_args()
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=True)
    plan = json.loads(PLAN.read_text())
    options = plan["build_options"] | {"execution_contract": "graded"}
    emission = expand_plan(plan, 16, 32, 10)
    graph, baseline = build(out, "baseline", options, emission)
    sites = discover(graph)
    candidates = [site for site in sites if args.site is None or (site.round, site.group) == tuple(args.site)]
    if not candidates:
        raise ValueError("no matching child producer on the rebuilt graph")
    site = max(candidates, key=lambda s: s.output)
    model, recipes = project([site])
    # The native scheduler and the Python solver may load different OR-Tools
    # builds. The standard provider workflow isolates their shared libraries.
    with multiprocessing.get_context("spawn").Pool(1) as pool:
        selection = pool.apply(solve, (model,), {"tie_limit": len(model.providers)})
    results = {
        "matched_groups": len(sites),
        "site": [site.round, site.group],
        "baseline": baseline,
        "local_relaxation": selection,
    }
    for cover, (_, _, mask) in recipes.items():
        if not mask:
            continue
        patch = materialize(model, recipes, [cover])
        stem = f"arm-{mask}"
        try:
            _, measured = build(out, stem, options | patch, emission)
        except (RuntimeError, ValueError) as exc:
            results[stem] = {"unresolved": str(exc)}
            continue
        results[stem] = measured
        if args.strict:
            subprocess.run(
                ["sh", "scripts/check_upstream.sh", "--strict", "--kernel", str(out / f"{stem}.kernel.json")],
                cwd=ROOT,
                check=True,
                env=os.environ | {"PATH": str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"]},
            )
        if args.prove:
            subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "verification.ssa_equivalence",
                    str(out / "baseline.ssa.json"),
                    str(out / f"{stem}.ssa.json"),
                    "--temporal-memory",
                    "--values-only",
                ],
                cwd=ROOT,
                check=True,
            )
    result = json.dumps(results, indent=2) + "\n"
    (out / "summary.json").write_text(result)
    print(result)


if __name__ == "__main__":
    main()
