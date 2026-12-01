"""Build child-first packets or refine individual matched groups into verified half-selects."""

import argparse
from collections import Counter
import json
from pathlib import Path

from solver.count_bounds.child_arm_layouts import discover
from solver.count_bounds.packet_half_select import (
    Calendar,
    Unresolved,
    materialize,
    offer_half_select,
    schedule_parents,
)


def build_control(out):
    from scripts.research.check_packet_child_arms import build
    from scripts.verify_address_execution_contracts import PLAN
    from solver.emission_plan import expand_plan

    plan = json.loads(PLAN.read_text())
    options = plan["build_options"] | {"execution_contract": "graded", "packet_layout": "child-first"}
    graph, measured = build(out, "child-first", options, expand_plan(plan, 16, 32, 10))
    return {
        "control": measured,
        "fields_by_round": dict(Counter(str((site.round, site.fields)) for site in discover(graph))),
    }


def refine(out, kernel, schedule, schedule_readout=False):
    source = json.loads(kernel.read_text())
    graph = json.loads(schedule.read_text())
    cal = Calendar(graph, source["instrs"])
    reports, witnesses = [], {}
    sites = discover(graph)
    menu, native, half, rejected = offer_half_select(cal, sites)
    by_site = {(r.site.round, r.site.group): r for r in half.values()}
    for site in sites:
        row = {"round": site.round, "group": site.group}
        try:
            key = site.round, site.group
            if key in rejected:
                raise Unresolved(rejected[key])
            r = by_site[key]
            times = schedule_parents(cal, r, allow_insert=True)
            readout = None
            if schedule_readout:
                from solver.count_bounds.packet_readout import readout_calendar

                readout = readout_calendar(cal, r, times)
                row["readout_extra_bundles"] = len({t for t in readout.values() if t % 4})
            candidate = materialize(cal, r, times, readout)
            parent_bundles = len({t for t in times if t % 2})
            row.update(
                status="PROVED",
                parent_bundles=parent_bundles,
                cycles=sum(any(engine != "debug" for engine in b) for b in candidate),
                provider=r.provider().id,
            )
            # Retain the first witness for each distinct proven parent-bundle cost.
            if parent_bundles not in witnesses:
                path = out / f"half-parent-{parent_bundles}.kernel.json"
                path.write_text(json.dumps(source | {"instrs": candidate}))
                witnesses[parent_bundles] = {"path": path.name, "group": site.group, "round": site.round}
        except Unresolved as exc:
            row.update(status="UNKNOWN", obligation=str(exc))
        reports.append(row)
    return {
        "baseline_groups": len(menu.baseline),
        "native_recipes": len(native),
        "half_providers": len(half),
        "groups": reports,
        "witnesses": witnesses,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)
    build = sub.add_parser("build")
    build.add_argument("out", type=Path)
    solve = sub.add_parser("refine")
    solve.add_argument("kernel", type=Path)
    solve.add_argument("ssa", type=Path)
    solve.add_argument("out", type=Path)
    solve.add_argument("--schedule-readout", action="store_true")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    report = (
        build_control(args.out)
        if args.mode == "build"
        else refine(args.out, args.kernel, args.ssa, args.schedule_readout)
    )
    (args.out / f"{args.mode}.json").write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
