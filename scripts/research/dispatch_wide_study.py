"""Compare gather and two widths of promoted dispatch on matched R14/R15 cuts."""

import argparse
import json
import sys
from collections import Counter, defaultdict, deque
from math import isfinite
from pathlib import Path

import ortools

from scripts.research import dispatch_consumer as consumer
from scripts.research import dispatch_replay as replay
from scripts.research import dispatch_rungs as rung
from scripts.research import dispatch_schedule as schedule
from scripts.research.dispatch_choice_study import CASES, ENTRY, LAYOUTS, digest, output, summarize_union
from scripts.research.dispatch_setup import charge_setup
from scripts.research.wide_calendar_proof import verify_wide_calendar
from scripts.research.wide_finite_lookup import build_wide

WIDE = "native-wide-promoted"
ARMS = ("native-gather", "native-chain-promoted", WIDE, "open")
DEFAULT_CASES = ("g1-quiet", "g1-flow20", "g4-load")
SEEDS = (0, 67)


def fingerprint(program):
    # The case tables for a later family are the same immutable sequence.
    # Canonicalize reference identity and equal contents without expanding
    # their repeated occurrences in the serialized program hash.
    unique = {}
    by_identity = {}
    references = []
    for pc, targets in sorted(program.tables.items()):
        identity = id(targets)
        if identity not in by_identity:
            by_identity[identity] = unique.setdefault(tuple(targets), len(unique))
        references.append((pc, by_identity[identity]))
    return digest(
        {
            "name": program.name,
            "code": program.code,
            "ports": program.ports,
            "constants": program.constants,
            "stages": program.stages,
            "table_targets": list(unique),
            "table_references": references,
            "workspace": sorted(program.workspace),
        }
    )


def verify_calendar(program, background, common, family_ticks, finish):
    """Reconstruct the selected issue clocks and independently check all rows."""
    remaining = defaultdict(deque)
    for tick, engine, slot in sorted(common, key=lambda issue: issue[0]):
        remaining[engine, tuple(slot)].append(tick)
    occupancy = Counter()
    for issues, graph in (schedule.background_tasks(background), schedule.lookup_tasks(program)):
        times = []
        for issue in issues:
            # Equal concrete operations overwrite the same destination. Match
            # their issue clocks in source order to respect its version chain.
            if issue.family_pc is None:
                tick = remaining[issue.engine, issue.slot].popleft()
            else:
                tick = family_ticks[issue.family_pc]
            if type(tick) is not int or not 0 <= tick < finish:
                raise ValueError("issue falls outside the reported calendar")
            times.append(tick)
            for engine, demand in issue.demand:
                occupancy[tick, engine] += demand
        if any(times[b] < times[a] + latency for a, b, latency in graph.edges):
            raise ValueError("calendar violates a source dependency or case adjacency")
        if any(times[i] > latest for i, latest in graph.latest):
            raise ValueError("calendar violates the physical entry address bound")
    if any(remaining.values()):
        raise ValueError("calendar has an instruction missing from the source")
    if any(count > rung.CAPS[engine] for (_, engine), count in occupancy.items()):
        raise ValueError("calendar exceeds an issue capacity")
    if len({tick for tick, _ in occupancy}) != finish:
        raise ValueError("calendar contains an empty counted tick")
    return dict(
        status="checked",
        issue_counts={engine: sum(count for (_, e), count in occupancy.items() if e == engine) for engine in rung.CAPS},
        indirect_families=len(family_ticks),
    )


def fixtures(case, layout, entry, origin, wide):
    built = {
        "native-gather": replay.fixture("native-gather", case.groups, layout=layout),
        "native-chain-promoted": replay.fixture(
            "native-chain-promoted", case.groups, layout=layout, case_origin=origin
        ),
        WIDE: wide,
    }
    programs = {name: consumer.extend(program, case.groups, layout) for name, program in built.items()}
    if entry == "arm-setup-paid":
        programs = {name: charge_setup(program) for name, program in programs.items()}
    return programs


def verify_result(case, layout, fixture, result, clocks, cache):
    common, family_ticks = clocks
    cycles = result["cycles"]
    calendar = verify_calendar(fixture, case.background, common, family_ticks, cycles)
    executed = replay.materialize(fixture, common, family_ticks, cycles)
    code_hash = fingerprint(executed)
    if code_hash not in cache:
        kwargs = {
            "layout": layout,
            "background": case.background,
            "expected_cycles": cycles,
            "source_program": fixture,
        }
        physical = consumer.replay(executed, case.groups, seeds=SEEDS, **kwargs)
        witness = dict(
            sha256=code_hash,
            static_bundles=len(executed.code),
            calendar=calendar,
            physical_replays=[{k: v for k, v in row.items() if k != "pcs"} for row in physical["replays"]],
        )
        if fixture.name == WIDE:
            witness["symbolic"] = verify_wide_calendar(
                executed,
                case.groups,
                layout=layout,
                background=case.background,
                expected_cycles=cycles,
                expected_issues=calendar["issue_counts"],
            )
        else:
            cfg = consumer.verify_all_paths(executed, case.groups, **kwargs)
            witness["cfg"] = dict(status=cfg.status, cycles=cfg.cycle_values, path_issues=cfg.path_issues)
        cache[code_hash] = witness
    return cache[code_hash]


def measure(case_names, layouts, entries, budget):
    from scripts.research.wide_finite_lookup import verify_wide

    runs = []
    for case_name in case_names:
        case = CASES[case_name]
        origin = 128 + sum(case.background)
        for layout in layouts:
            proof = verify_wide(case.groups, layout=layout, case_origin=origin)
            wide = build_wide(case.groups, layout=layout, case_origin=origin)
            for entry in entries:
                programs = fixtures(case, layout, entry, origin, wide)
                arms = []
                cache = {}
                for arm in ARMS:
                    choices = programs if arm == "open" else {arm: programs[arm]}
                    result, clocks = schedule.solve_case(choices, case.background, budget=budget, pricing=True)
                    row = {"arm": arm, "solver": result}
                    chosen = result["implementation"]
                    if clocks is not None:
                        if chosen not in choices or result["status"] not in ("OPTIMAL", "FEASIBLE"):
                            raise ValueError("inconsistent solver result")
                        if not 0 <= result["bound"] <= result["cycles"]:
                            raise ValueError("solver lower bound excludes its incumbent")
                        if result["status"] == "OPTIMAL" and result["bound"] != result["cycles"]:
                            raise ValueError("solver optimum is uncertified")
                        row["witness"] = verify_result(case, layout, choices[chosen], result, clocks, cache)
                    elif chosen is not None or result["status"] in ("OPTIMAL", "FEASIBLE"):
                        raise ValueError("the solver incumbent has no calendar")
                    arms.append(row)
                    print(
                        case_name,
                        layout,
                        entry,
                        arm,
                        chosen,
                        result["status"],
                        result["cycles"],
                        result["bound"],
                        result["deterministic"],
                        file=sys.stderr,
                        flush=True,
                    )
                runs.append(
                    dict(
                        case=case_name,
                        layout=layout,
                        entry_conditions=entry,
                        groups=case.groups,
                        background=case.background,
                        wide_source_proof=proof,
                        source_sha256={name: fingerprint(p) for name, p in programs.items()},
                        arms=arms,
                        union=summarize_union(arms),
                    )
                )
    return dict(
        ortools=ortools.__version__,
        workers=1,
        seed=0,
        budget=budget,
        window_prices=True,
        physical_seeds=SEEDS,
        runs=runs,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", nargs="+", choices=tuple(CASES), default=DEFAULT_CASES)
    parser.add_argument("--layouts", nargs="+", choices=LAYOUTS, default=LAYOUTS)
    parser.add_argument("--entries", nargs="+", choices=ENTRY, default=ENTRY)
    parser.add_argument("--budget", type=float, default=2.0)
    parser.add_argument("--out", type=Path, required=True, help="fresh path for the verified JSON receipt")
    args = parser.parse_args()
    if any(len(set(items)) != len(items) for items in (args.cases, args.layouts, args.entries)):
        parser.error("select distinct cases, layouts, and entry conditions")
    if not isfinite(args.budget) or args.budget <= 0:
        parser.error("--budget must be positive and finite")
    if args.out.exists() or args.out.is_symlink():
        parser.error("--out requires a fresh path")
    output(args.out, measure(args.cases, args.layouts, args.entries, args.budget))


if __name__ == "__main__":
    main()
