"""Compare cold and fully hinted joint lookup scheduling on the same three arms."""

import argparse
import json
from pathlib import Path

from scripts.research.dispatch_child_pairs import child_only, lookup_fields
from scripts.research import dispatch_consumer as consumer
from scripts.research import dispatch_replay as replay
from scripts.research import dispatch_rungs as rung
from scripts.research import dispatch_schedule as schedule
from scripts.research import dispatch_setup as setup
from solver.control_dispatch.schedule import window_floor


def run(groups, loads, budget, proof):
    background = (0, 0, loads, 0)
    for layout in rung.LAYOUT_HEADERS:
        opts = {"layout": layout, "record_fields": proof["record_fields"]}
        baseline = replay.fixture("native-gather", groups, **opts)
        chain = replay.fixture("native-chain", groups, case_origin=128 + loads, **opts)
        arms = {
            p.name: setup.charge_setup(consumer.extend(p, groups, layout))
            for p in (baseline, chain, child_only(chain, layout))
        }
        _, common = schedule.background_tasks(background)
        floors = {name: window_floor((schedule.lookup_tasks(arm)[1], common), rung.CAPS) for name, arm in arms.items()}
        preferred = min(floors, key=floors.__getitem__)

        # The forced donor is chosen using only the static bound, independent
        # of the incumbent or receive-side branch decisions.
        def measure(label, programs, limit, *, start_hint=None, export_hint=False, paid=0):
            report, clocks = schedule.solve_case(
                programs,
                background,
                budget=limit,
                pricing=True,
                resource_groups=True,
                prefer_floor=True,
                trace=True,
                start_hint=start_hint,
                export_hint=export_hint,
            )
            hint = report.pop("solution_hint", None)
            physical = {}
            if clocks is not None:
                program = arms[report["implementation"]]
                tape = replay.materialize(program, *clocks, report["cycles"])
                verify_opts = dict(
                    layout=layout, background=background, expected_cycles=report["cycles"], source_program=program
                )
                checked = consumer.verify_all_paths(tape, groups, **verify_opts)
                results = consumer.replay(tape, groups, **verify_opts)
                physical = {
                    "issues": checked.path_issues,
                    "replays": [{k: v for k, v in row.items() if k != "pcs"} for row in results["replays"]],
                }
            print(
                json.dumps(
                    {
                        "groups": groups,
                        "loads": loads,
                        "layout": layout,
                        "arm": label,
                        "requested_budget": limit,
                        "donor_used": paid,
                        "total_used": report["deterministic"] + paid,
                        "solver": report,
                        **physical,
                    }
                ),
                flush=True,
            )
            return report, hint

        measure("open-cold", arms, budget)
        report, hint = measure("forced-donor", {preferred: arms[preferred]}, budget / 4, export_hint=True)
        if hint is None:
            raise ValueError("no feasible neutral donor at the allocated deterministic budget")
        paid = report["deterministic"]
        measure("open-start", arms, budget - paid, start_hint=hint, paid=paid)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lookup-proof", type=Path, required=True)
    parser.add_argument("--budget", type=float, default=2.0)
    args = parser.parse_args()
    proof = lookup_fields(json.loads(args.lookup_proof.read_text()), 14)
    for groups, loads in ((4, 80), (1, 20)):
        run(groups, loads, args.budget, proof)


if __name__ == "__main__":
    main()
