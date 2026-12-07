"""Ablate equivalent capacity rows, choice bounds, and a static CP-SAT selector hint."""

import argparse
import json
from pathlib import Path

import ortools

from scripts.research import dispatch_choice_study as study
from scripts.research import dispatch_consumer as consumer
from scripts.research import dispatch_replay as replay
from scripts.research.dispatch_schedule import solve_case

CASES = {
    "mixed": study.Case(4, (192, 96, 32, 16)),
    "load": study.Case(4, (0, 0, 80, 0)),
    "flow": study.Case(4, (0, 0, 0, 40)),
}


def measure(case_name, layout):
    case = CASES[case_name]
    fixtures = study.programs(case, layout, "arm-setup-paid")
    rows = []
    for prices, split, hint in (
        (False, False, False),
        (True, False, False),
        (True, True, False),
        (True, False, True),
        (True, True, True),
    ):
        result, calendar = solve_case(
            fixtures,
            case.background,
            budget=study.BUDGET,
            pricing=prices,
            resource_groups=split,
            prefer_floor=hint,
            trace=True,
        )
        witness = None
        if calendar is not None:
            source = fixtures[result["implementation"]]
            tape = replay.materialize(source, *calendar, result["cycles"])
            replayed = consumer.replay(
                tape,
                case.groups,
                layout=layout,
                background=case.background,
                expected_cycles=result["cycles"],
                source_program=source,
                seeds=study.SEEDS,
            )
            witness = {
                "sha256": study.fingerprint(tape),
                "machines": sorted({row["machine"] for row in replayed["replays"]}),
                "seeds": study.SEEDS,
                "cycles": replayed["cycles"],
            }
        rows.append(
            {
                "prices": prices,
                "separate_capacity_rows": split,
                "static_selector_hint": hint,
                "solve": result,
                "physical_witness": witness,
            }
        )
    return {
        "case": case_name,
        "groups": case.groups,
        "background": case.background,
        "layout": layout,
        "source_sha256": {name: study.fingerprint(program) for name, program in fixtures.items()},
        "arms": rows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--layout", choices=study.LAYOUTS, default="frozen7")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("choose a new output path")
    result = {
        "ortools": ortools.__version__,
        "workers": 1,
        "seed": 0,
        "deterministic_budget_per_solve": study.BUDGET,
        "entry_conditions": "arm-setup-paid",
        "runs": [measure(case, args.layout) for case in CASES],
    }
    study.output(args.output, result)


if __name__ == "__main__":
    main()
