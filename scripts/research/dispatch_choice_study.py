"""Reproduce matched R14/R15 dispatch choices and replay their physical calendars."""

import argparse
from dataclasses import dataclass
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
import sys
from typing import Any

import ortools

from scripts.research import dispatch_consumer as consumer
from scripts.research import dispatch_replay as replay
from scripts.research.dispatch_schedule import solve_case

ARMS = ("native-gather", "native-chain", "native-chain-promoted", "open")
LAYOUTS = ("frozen7", "local8")
SEEDS = (0, 67)
BUDGET = 2.0


@dataclass(frozen=True)
class Case:
    groups: int
    background: tuple[int, int, int, int]


CASES = {
    "g1-quiet": Case(1, (0, 0, 0, 0)),
    "g1-flow16": Case(1, (0, 0, 0, 16)),
    "g1-flow20": Case(1, (0, 0, 0, 20)),
    "g4-load": Case(4, (0, 0, 80, 0)),
    "g4-flow": Case(4, (0, 0, 0, 40)),
    "g4-895mix": Case(4, (480, 240, 80, 40)),
}
DEFAULT_CASES = ("g1-quiet", "g1-flow20", "g4-load")
ENTRY = ("common-resident", "arm-setup-paid")


def digest(value):
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    return sha256(encoded).hexdigest()


def fingerprint(program):
    return digest(
        {
            "name": program.name,
            "code": program.code,
            "ports": program.ports,
            "constants": program.constants,
            "stages": program.stages,
            "tables": program.tables,
            "workspace": sorted(program.workspace),
        }
    )


def programs(case, layout, entry):
    fixtures = {}
    for name in ARMS[:-1]:
        origin = None if name == "native-gather" else 128 + sum(case.background)
        built = replay.fixture(name, case.groups, layout=layout, case_origin=origin)
        built = consumer.extend(built, case.groups, layout)
        if entry == "arm-setup-paid":
            from scripts.research.dispatch_setup import charge_setup

            built = charge_setup(built)
        fixtures[name] = built
    return fixtures


def solve(cases, layouts, entries):
    reports = []
    for entry in entries:
        for case_name in cases:
            case = CASES[case_name]
            for layout in layouts:
                fixtures = programs(case, layout, entry)
                arms: list[dict[str, Any]] = []
                for arm in ARMS:
                    choices = fixtures if arm == "open" else {arm: fixtures[arm]}
                    report, schedule = solve_case(choices, case.background, budget=BUDGET, pricing=True)
                    calendar = None
                    if schedule is not None:
                        common, family_ticks = schedule
                        calendar = {"common": common, "family_ticks": sorted(family_ticks.items())}
                    arms.append(
                        {
                            "arm": arm,
                            "solver": report,
                            "calendar": calendar,
                        }
                    )
                print(
                    entry,
                    case_name,
                    layout,
                    [
                        (
                            a["arm"],
                            a["solver"]["status"],
                            a["solver"]["cycles"],
                            a["solver"]["bound"],
                            a["solver"]["implementation"],
                        )
                        for a in arms
                    ],
                    file=sys.stderr,
                    flush=True,
                )
                reports.append(
                    {
                        "case": case_name,
                        "layout": layout,
                        "entry_conditions": entry,
                        "groups": case.groups,
                        "background": case.background,
                        "source_sha256": {name: fingerprint(program) for name, program in fixtures.items()},
                        "arms": arms,
                    }
                )
    return {
        "ortools": ortools.__version__,
        "deterministic_budget_per_arm": BUDGET,
        "workers": 1,
        "seed": 0,
        "window_prices": True,
        "runs": reports,
    }


def _selected_fixture(row, fixtures):
    arm, result = row["arm"], row["solver"]
    selected = result["implementation"]
    if selected not in fixtures or (arm != "open" and selected != arm):
        raise ValueError("solver selected a different implementation from the measured arm")
    if (
        result["status"] not in ("FEASIBLE", "OPTIMAL")
        or type(result["cycles"]) is not int
        or result["cycles"] < 1
        or not isfinite(result["bound"])
        or result["bound"] < 0
        or result["bound"] > result["cycles"]
        or (result["status"] == "OPTIMAL" and result["bound"] != result["cycles"])
    ):
        raise ValueError("expected a valid native scheduling incumbent and solver status")
    return fixtures[selected]


def summarize_union(arms):
    """Keep the best verified feasible arm distinct from the open solver return."""
    open_arm = arms[-1]["solver"]
    choices = open_arm["window_bounds"]
    fixed_lower = []
    for item in arms[:-1]:
        label, result = item["arm"], item["solver"]
        if result["window_bounds"] != {label: choices[label]}:
            raise ValueError("fixed and open arms use different source window bounds")
        values = (choices[label], result["bound"])
        fixed_lower.append(max(v for v in values if v is not None))
    lower = max(v for v in (open_arm["bound"], min(fixed_lower)) if v is not None)
    witnessed = [item for item in arms if "witness" in item]
    if not witnessed:
        return {"bound": lower, "best_verified_cycles": None, "optimal": False}
    best = min(item["solver"]["cycles"] for item in witnessed)
    if lower > best:
        raise ValueError("solver lower bound excludes a verified selectable implementation")
    return {
        "bound": lower,
        "best_verified_cycles": best,
        "witness_arms": [item["arm"] for item in witnessed if item["solver"]["cycles"] == best],
        "optimal": lower == best,
    }


def verify_schedules(measured, *, optimal_only):
    if (
        measured["ortools"] != ortools.__version__
        or measured["deterministic_budget_per_arm"] != BUDGET
        or measured["workers"] != 1
        or measured["seed"] != 0
        or measured["window_prices"] is not True
    ):
        raise ValueError("unexpected solver settings on the measured receipt")
    checked = []
    seen = set()
    cache = {}
    for run in measured["runs"]:
        key = run["entry_conditions"], run["case"], run["layout"]
        entry, case_name, layout = key
        if key in seen or entry not in ENTRY or layout not in LAYOUTS or case_name not in CASES:
            raise ValueError("unexpected or repeated study case")
        seen.add(key)
        case = CASES[case_name]
        fixtures = programs(case, layout, entry)
        if (
            tuple(a["arm"] for a in run["arms"]) != ARMS
            or run["groups"] != case.groups
            or tuple(run["background"]) != case.background
            or run["source_sha256"] != {name: fingerprint(p) for name, p in fixtures.items()}
        ):
            raise ValueError("study receipt does not match the original fixtures")
        arms: list[dict[str, Any]] = []
        for row in run["arms"]:
            result = row["solver"]
            base = {"arm": row["arm"], "solver": result}
            if result["status"] != "OPTIMAL" and optimal_only:
                raise ValueError(f"unproved optimality in {key}, {row['arm']}")
            if row["calendar"] is None:
                if result["status"] in ("FEASIBLE", "OPTIMAL"):
                    raise ValueError("missing calendar for a solver incumbent")
                arms.append(base)
                continue
            fixture = _selected_fixture(row, fixtures)
            calendar = row["calendar"]
            families = dict(calendar["family_ticks"])
            if len(families) != len(calendar["family_ticks"]):
                raise ValueError("calendar repeats a source family")
            tape = replay.materialize(fixture, calendar["common"], families, result["cycles"])
            tape_hash = fingerprint(tape)
            witness_key = key, result["implementation"], tape_hash
            if witness_key not in cache:
                kwargs = dict(
                    layout=layout,
                    background=case.background,
                    expected_cycles=result["cycles"],
                    source_program=fixture,
                )
                physical = consumer.replay(tape, case.groups, seeds=SEEDS, **kwargs)
                cfg = consumer.verify_all_paths(tape, case.groups, **kwargs)
                cache[witness_key] = {
                    "sha256": tape_hash,
                    "static_bundles": len(tape.code),
                    "cfg": {
                        "status": cfg.status,
                        "cycles": cfg.cycle_values,
                        "indirect_sites": len(cfg.forks),
                        "issues": cfg.path_issues,
                        "assumed_distinct_addresses": cfg.assumed_distinct,
                    },
                    "physical_replays": [
                        {k: v for k, v in record.items() if k != "pcs"} for record in physical["replays"]
                    ],
                }
            arms.append(base | {"witness": cache[witness_key]})
            print("verified", *key, row["arm"], result["cycles"], file=sys.stderr, flush=True)
        if all(a["solver"]["status"] == "OPTIMAL" for a in arms):
            if arms[-1]["solver"]["cycles"] != min(a["solver"]["cycles"] for a in arms[:-1]):
                raise ValueError("open optimum disagrees with the minimum fixed optimum")
        checked.append({**run, "arms": arms, "union": summarize_union(arms)})
    return {**measured, "runs": checked}


def output(path, result):
    data = json.dumps(result, indent=2, sort_keys=True) + "\n"
    if path is None:
        sys.stdout.write(data)
    else:
        with path.open("x") as f:
            f.write(data)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    run = modes.add_parser("solve", help="write scheduling receipts and intermediate physical clocks")
    run.add_argument("--cases", choices=tuple(CASES), nargs="+", default=DEFAULT_CASES)
    run.add_argument("--layouts", choices=LAYOUTS, nargs="+", default=LAYOUTS)
    run.add_argument("--charge-setup", action="store_true", help="also charge each arm's original resident setup")
    run.add_argument("--setup-only", action="store_true", help="run only the setup-paid entry condition")
    run.add_argument("--output", type=Path)
    check = modes.add_parser("verify", help="lower intermediate clocks and verify physical outputs and exact CFG paths")
    check.add_argument("measurements", type=Path)
    check.add_argument("--allow-unproved", action="store_true", help="retain and clearly label any nonoptimal arms")
    check.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.output is not None and (args.output.exists() or args.output.is_symlink()):
        parser.error("--output requires a fresh path")
    if args.mode == "solve":
        entries = (ENTRY[1],) if args.setup_only else ENTRY if args.charge_setup else (ENTRY[0],)
        if len(set(args.cases)) != len(args.cases) or len(set(args.layouts)) != len(args.layouts):
            parser.error("select distinct cases and layouts")
        output(args.output, solve(args.cases, args.layouts, entries))
    else:
        output(
            args.output,
            verify_schedules(json.loads(args.measurements.read_bytes()), optimal_only=not args.allow_unproved),
        )


if __name__ == "__main__":
    main()
