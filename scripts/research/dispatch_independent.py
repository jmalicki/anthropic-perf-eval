"""Schedule and physically replay an independent finite-control coefficient classifier.

The input selector, x, case coefficients, addresses and scratch zero are live
at entry. Two private words may be overwritten by the original implementation;
all other memory must survive. The promoted program is derived by the shared
private-word pass. No benchmark-specific data enter this workload.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
from random import Random
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import ortools  # noqa: E402
from problem import DebugInfo, Machine  # noqa: E402
from upstream.problem import DebugInfo as FrozenDebugInfo  # noqa: E402
from upstream.problem import Machine as FrozenMachine  # noqa: E402

from scripts.research import dispatch_rungs as rung  # noqa: E402
from scripts.research.dispatch_promotion import access  # noqa: E402
from scripts.research.dispatch_replay import materialize  # noqa: E402
from scripts.research.dispatch_schedule import background_tasks, lookup_tasks, solve_case  # noqa: E402
from solver.control_dispatch.promotion import promote_private_words  # noqa: E402
from solver.control_dispatch.schedule import window_floor  # noqa: E402

BUDGET = 1.0
BASE, EXIT = 16, 80
PRIVATE = frozenset((1000, 1001))
COEFFICIENTS = (210, 211)
CASES = {"quiet": (0, 0, 0, 0), "alu_pressure": (58, 0, 0, 0)}


def fixture():
    constants = {0: 0, 10: 1000, 11: 1001, rung.ONE: 1}
    constants.update({20 + 2 * case: (case * 7 + 3) & 0xFFFFFFFF for case in range(64)})
    constants.update({21 + 2 * case: (case * 13 + 5) & 0xFFFFFFFF for case in range(64)})
    code = [{} for _ in range(EXIT + 4)]
    code[0] = {"flow": [("jump_indirect", 1)]}
    for case in range(64):
        code[BASE + case] = {
            "store": [("store", 10, 20 + 2 * case), ("store", 11, 21 + 2 * case)],
            "flow": [("jump", EXIT)],
        }
    stages = [[0], list(range(BASE, EXIT))]
    promoted = promote_private_words(
        code,
        stages,
        private=PRIVATE,
        bindings={1000: 210, 1001: 211},
        constants=constants,
        zero=0,
        scratch_access=access,
        capacities=rung.CAPS,
    )
    original = [{engine: list(slots) for engine, slots in bundle.items()} for bundle in code]
    original[EXIT + 1] = {"load": [("load", 210, 10), ("load", 211, 11)]}
    for implementation in (original, promoted):
        implementation[EXIT + 2] = {"alu": [("*", 212, 4, 210)]}
        implementation[EXIT + 3] = {"alu": [("+", 213, 212, 211)]}
    stages = stages + [[EXIT], [EXIT + 1], [EXIT + 2], [EXIT + 3]]
    tables = {0: list(range(BASE, EXIT))}
    return {
        name: rung.Program(name, body, {}, constants, stages, tables, workspace=PRIVATE)
        for name, body in (("original", original), ("promoted", promoted))
    }


def fingerprint(program):
    obj = {
        "code": program.code,
        "stages": program.stages,
        "constants": program.constants,
        "tables": program.tables,
        "private": sorted(program.workspace),
    }
    return sha256(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def checked_graph(program, background, calendar):
    """Independently check every physical RAW/WAR/WAW edge and issue assignment."""
    common_slots, family = calendar
    family = dict(family)
    arm_issues, arm_graph = lookup_tasks(program)
    common_issues, common_graph = background_tasks(background)
    slots = defaultdict(list)
    for tick, engine, slot in common_slots:
        slots[engine, tuple(slot)].append(tick)
    for values in slots.values():
        values.sort(reverse=True)

    def times(issues):
        out = []
        for issue in issues:
            if issue.family_pc is not None:
                out.append(family[issue.family_pc])
            else:
                key = issue.engine, issue.slot
                if not slots[key]:
                    raise ValueError("calendar is missing a source issue")
                out.append(slots[key].pop())
        return out

    common_ticks = times(common_issues)
    arm_ticks = times(arm_issues)
    if any(slots.values()):
        raise ValueError("calendar adds a non-source issue")
    for graph, ticks in ((common_graph, common_ticks), (arm_graph, arm_ticks)):
        if any(ticks[b] < ticks[a] + lag for a, b, lag in graph.edges):
            raise ValueError("calendar violates a source scratch or memory edge")
        if any(ticks[i] > latest for i, latest in graph.latest):
            raise ValueError("calendar places entry inside a case table")


def replay(program, background, calendar, finish):
    checked_graph(program, background, calendar)
    fixed, family = calendar
    physical = materialize(program, fixed, dict(family), finish)
    visits = 0
    for case in range(64):
        for seed in (0, 67):
            rng = Random(65537 * case + seed)
            memory = [rng.getrandbits(32) for _ in range(1024)]
            scratch = [rng.getrandbits(32) for _ in range(rung.SCRATCH)]
            for word, value in program.constants.items():
                scratch[word] = value
            scratch[1] = BASE + case
            x = scratch[4]
            expected = (x * program.constants[20 + 2 * case] + program.constants[21 + 2 * case]) & 0xFFFFFFFF
            for label in ("local", "frozen"):
                machine = (
                    Machine(memory, physical.code, DebugInfo({}), n_cores=1)
                    if label == "local"
                    else FrozenMachine(memory, physical.code, FrozenDebugInfo({}), n_cores=1)
                )
                machine.enable_pause = machine.enable_debug = False
                machine.cores[0].scratch[:] = scratch
                machine.run()
                actual = machine.cores[0].scratch
                if (
                    [actual[210], actual[211]] != [program.constants[20 + 2 * case], program.constants[21 + 2 * case]]
                    or actual[213] != expected
                    or machine.cycle != finish
                ):
                    raise ValueError("physical result or cycle mismatch")
                if any(machine.mem[i] != memory[i] for i in range(len(memory)) if i not in PRIVATE):
                    raise ValueError("physical frame changed")
                for i in range(rung.N_BG_ALU):
                    increments = background[0] // rung.N_BG_ALU + (i < background[0] % rung.N_BG_ALU)
                    word = rung.BG_ALU + i
                    if actual[word] != (scratch[word] + increments) & 0xFFFFFFFF:
                        raise ValueError("common ALU output changed")
                visits += 1
    return {"cases": 64, "seeds": [0, 67], "simulators": ["local", "frozen"], "executions": visits}


def solve():
    fixtures = fixture()
    runs = []
    for case, background in CASES.items():
        for name in ("original", "promoted", "open"):
            choices = fixtures if name == "open" else {name: fixtures[name]}
            result, schedule = solve_case(choices, background, budget=BUDGET, pricing=True)
            if schedule is None:
                runs.append({"case": case, "arm": name, "solver": result})
                continue
            fixed, family = schedule
            calendar = {"common": fixed, "family": sorted(family.items())}
            selected = fixtures[result["implementation"]]
            witness = replay(selected, background, (calendar["common"], calendar["family"]), result["cycles"])
            runs.append({"case": case, "arm": name, "solver": result, "calendar": calendar, "replay": witness})
    return {
        "ortools": ortools.__version__,
        "workers": 1,
        "seed": 0,
        "budget": BUDGET,
        "source_sha256": {name: fingerprint(p) for name, p in fixtures.items()},
        "runs": runs,
    }


def verify(report):
    """Recheck the archive's source, lower bounds, schedule and physical results."""
    fixtures = fixture()
    if (
        report.get("ortools") != ortools.__version__
        or (report.get("workers"), report.get("seed"), report.get("budget")) != (1, 0, BUDGET)
        or report.get("source_sha256") != {name: fingerprint(p) for name, p in fixtures.items()}
    ):
        raise ValueError("receipt does not match its sources or solver settings")
    expected = {(case, arm) for case in CASES for arm in ("original", "promoted", "open")}
    seen = set()
    for row in report["runs"]:
        key = row["case"], row["arm"]
        if key not in expected or key in seen:
            raise ValueError("unexpected or repeated receipt arm")
        seen.add(key)
        background = CASES[row["case"]]
        choices = fixtures if row["arm"] == "open" else {row["arm"]: fixtures[row["arm"]]}
        _, common = background_tasks(background)
        floors = {
            name: window_floor((lookup_tasks(program)[1], common), rung.CAPS) for name, program in choices.items()
        }
        result = row["solver"]
        if (
            result["status"] != "OPTIMAL"
            or result["implementation"] not in choices
            or result["window_bounds"] != floors
            or result["bound"] != min(floors.values())
            or result["cycles"] != min(floors.values())
        ):
            raise ValueError("unproved optimality or altered source floor")
        calendar = row["calendar"]
        witness = replay(
            fixtures[result["implementation"]], background, (calendar["common"], calendar["family"]), result["cycles"]
        )
        if witness != row["replay"]:
            raise ValueError("replay receipt changed")
    if seen != expected:
        raise ValueError("incomplete receipt")
    return {"runs": len(seen), "physical_executions": sum(r["replay"]["executions"] for r in report["runs"])}


def main():
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--out", type=Path)
    group.add_argument("--verify", type=Path)
    args = parser.parse_args()
    if args.verify:
        print(json.dumps(verify(json.loads(args.verify.read_text())), sort_keys=True))
    else:
        with args.out.open("x") as output:
            json.dump(solve(), output, indent=2, sort_keys=True)
            output.write("\n")


if __name__ == "__main__":
    main()
