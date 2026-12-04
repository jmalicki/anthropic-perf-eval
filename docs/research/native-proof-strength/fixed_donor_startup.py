"""Check saturated startup projections on the fixed S905/K0 donor."""

import argparse
from collections import Counter, defaultdict
import gzip
from hashlib import sha256
import json
import math
from pathlib import Path

from google.protobuf import text_format
import ortools
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from choice_lags import add_choice_lags
from drain import store_paths
from endpoint import Issue, WEIGHT, close_bounds, objective_cap, read_model, require, tighten
from prefix import CAPACITY, project, task_list
from scripts.research.cpsat_schedule_crossover import hint_values, verify_assignment

DONOR = {12117: 1, 71128: 905}
SOURCE = "2ba06456f1b1cc7217983e36f183c998bd617aa3e7bc210967681ce3330603a7"
HORIZON = 882


def setup(source, horizon=HORIZON, overrides=None):
    raw = source if isinstance(source, bytes) else read_model(source)
    require(sha256(raw).hexdigest() == SOURCE, "unexpected native source")
    p = cp_model_pb2.CpModelProto.FromString(raw)
    true_hint = hint_values(p)
    for key, value in (overrides or {}).items():
        true_hint[key] = value
    verify_assignment(p, true_hint)
    goal = objective_cap(p, horizon)
    p.variables[goal].domain[:] = [horizon, horizon]
    n = len(p.variables)
    hint = dict(zip(p.solution_hint.vars, p.solution_hint.values, strict=True))
    if overrides is not None:
        hint.update(overrides)
    booleans = {i for i, v in enumerate(p.variables) if list(v.domain) == [0, 1]}
    projections = add_choice_lags(p, booleans)
    for i in booleans:
        p.variables[i].domain[:] = [hint[i], hint[i]]
    _, _, hull, ordinary, guarded, _ = tighten(p)
    fixed = defaultdict(set, {i: set(rows) for i, rows in ordinary.items()})
    for i, arms in guarded.items():
        for literal, rows in arms.items():
            if hint[max(literal, ~literal)] == int(literal >= 0):
                fixed[i].update(rows)
    require(all((i < n) == (j < n) for i, rows in fixed.items() for j, _ in rows), "mixed signed edge")
    hull = close_bounds(hull, fixed, {})
    tasks = [
        (engine, clock) for engine, clock, lit in task_list(p) if lit is None or hint[max(lit, ~lit)] == int(lit >= 0)
    ]
    active = {clock: engine for engine, clock in tasks}
    require(len(active) == len(tasks), "active issue clocks are not distinct")
    require(all(0 <= hull[i] <= -hull[n + i] < horizon for i in active), "invalid active windows")
    return p, hint, hull, fixed, active, projections


def check(model, values):
    require(len(values) == len(model.proto.variables), "incomplete projection assignment")

    def lit(i):
        return values[max(i, ~i)] == int(i >= 0)

    def in_domain(value, flat):
        d = list(flat)
        return any(lo <= value <= hi for lo, hi in zip(d[::2], d[1::2], strict=True))

    for i, variable in enumerate(model.proto.variables):
        require(
            type(values[i]) is int and values[i] in (0, 1) and in_domain(values[i], variable.domain),
            "non-Boolean or domain violation",
        )
    for row in model.proto.constraints:
        if not all(lit(i) for i in row.enforcement_literal):
            continue
        if row.has_bool_or():
            require(any(lit(i) for i in row.bool_or.literals), "violated projected clause")
        elif row.has_linear():
            expression = row.linear
            lhs = sum(k * values[i] for i, k in zip(expression.vars, expression.coeffs, strict=True))
            require(in_domain(lhs, expression.domain), "violated projected linear row")
        else:
            raise ValueError("unexpected projected row")


def terminal_bound(p, bounds, fixed, active):
    n = len(p.variables)
    stores = [
        Issue(i, engine, i, None, bounds[i], -bounds[n + i]) for i, engine in active.items() if engine == "cumul_store"
    ]
    terminal = [
        Issue(i, engine, i, None, bounds[i], -bounds[n + i])
        for i, engine in active.items()
        if engine in WEIGHT and -bounds[n + i] >= 879
    ]
    paths = store_paths(terminal, stores, fixed, {}, 882)
    credits = Counter()
    by_owner = {i.start: i for i in stores}
    for issue in terminal:
        require(len(paths[issue.interval]) == 1, "terminal active issue lacks unique owner")
        ((owner, lag),) = paths[issue.interval].items()
        owner_issue = by_owner[owner]
        for tick in range(max(owner_issue.release, max(issue.release, 879) + lag), owner_issue.deadline + 1):
            credits[owner, tick] += WEIGHT[issue.resource]
    per_tick = [max((v for (owner, t), v in credits.items() if t == tick), default=0) for tick in (879, 880, 881)]
    upper = CAPACITY["cumul_store"] * sum(per_tick)
    require(upper == 64, "unexpected terminal weighted bound")
    return {
        "terminal_active_arithmetic_candidates": dict(Counter(issue.resource for issue in terminal)),
        "terminal_weighted_work_upper": upper,
        "per_owner_weighted_credit": dict(zip(("879", "880", "881"), per_tick, strict=True)),
        "terminal_alu_upper_when_valu_is_eight": upper - WEIGHT["cumul_valu"] * 8,
    }


def build(width, source):
    p, h, bounds, fixed, active, _ = setup(source, overrides=DONOR)
    original_tasks = sorted(active.items())
    raw_guard = {clock: lit for _, clock, lit in task_list(p) if lit is None or h[max(lit, ~lit)] == int(lit >= 0)}
    charges = Counter()
    for engine, _, lit in task_list(p):
        if lit is not None:
            charges[lit] += WEIGHT.get(engine, 0)
    tasks = [(engine, clock, None) for clock, engine in original_tasks]
    symbols = {}
    model = project(p, bounds, fixed, {}, tasks, width, {}, artifacts=symbols)
    model.clear_objective()
    by_tick = [[] for _ in range(width)]
    core_alu = []
    for (i, tick), symbol in symbols["issues"].items():
        engine, clock, _ = tasks[i]
        literal = raw_guard[clock]
        core = literal is None or charges[literal] == charges[~literal]
        if engine == "cumul_valu":
            require(core, "active donor VALU was optional")
            by_tick[tick].append(symbol)
        elif engine == "cumul_alu" and core:
            core_alu.append(symbol)
    extra = {}
    target = 14 if width == 4 else 32
    model.add(sum(symbol for row in by_tick for symbol in row) >= target)
    if width == 7:
        model.add(sum(symbol for row in by_tick[:4] for symbol in row) == 14)
        for row in by_tick[4:]:
            model.add(sum(row) == 6)
        terminal = terminal_bound(p, bounds, fixed, active)
        core_total = sum(
            engine == "cumul_alu"
            and (raw_guard[clock] is None or charges[raw_guard[clock]] == charges[~raw_guard[clock]])
            for engine, clock, _ in tasks
        )
        alu_slots = (882 - 7 - 3) * CAPACITY["cumul_alu"]
        floor = core_total - alu_slots - terminal["terminal_alu_upper_when_valu_is_eight"]
        require(floor == 15, "unexpected W7 scalar lower bound")
        model.add(sum(core_alu) >= floor)
        extra = terminal | {
            "core_alu_after_w7_slots": alu_slots,
            "minimum_w7_core_alu": floor,
            "first_four_valu": 14,
            "valu_each_tick_4_to_6": 6,
        }
    wire = text_format.Parse(str(model.proto), cp_model_pb2.CpModelProto())
    report = {
        "source_sha256": SOURCE,
        "horizon": 882,
        "width": width,
        "target_valu": target,
        "fixed_original_mode_delta": {str(i): value for i, value in DONOR.items()},
        "fixed_mode_hint_sha256": sha256(
            json.dumps(
                sorted(
                    (i, h[i]) for i, var in enumerate(p.variables) if list(var.domain) in ([0, 0], [1, 1]) and i in h
                )
            ).encode()
        ).hexdigest(),
        "variables": len(model.proto.variables),
        "constraints": len(model.proto.constraints),
        "model_sha256": sha256(wire.SerializeToString(deterministic=True)).hexdigest(),
        "scope": "Necessary fixed-mode projection of all five unit-issue engines and strengthened signed precedence",
        **extra,
    }
    return model, p, tasks, raw_guard, charges, symbols, report


def replay(model, p, tasks, raw_guard, charges, symbols, values, width=4):
    check(model, values)
    actual = []
    resource = [dict.fromkeys(CAPACITY, 0) for _ in range(width)]
    core_alu = 0
    for (i, tick), issue in symbols["issues"].items():
        if values[issue.index]:
            engine, clock, _ = tasks[i]
            lit = raw_guard[clock]
            core = lit is None or charges[lit] == charges[~lit]
            actual.append(
                {
                    "source_clock": clock,
                    "name": p.variables[clock].name,
                    "tick": tick,
                    "engine": engine,
                    "mode_literal": lit,
                    "core": core,
                }
            )
            resource[tick][engine] += 1
            core_alu += engine == "cumul_alu" and core
    alu = sum(row["cumul_alu"] for row in resource)
    valu = sum(row["cumul_valu"] for row in resource)
    target = 14 if width == 4 else 32
    require(valu == target, "expected saturated vector maximum")
    if width == 7:
        require(
            sum(row["cumul_valu"] for row in resource[:4]) == 14
            and all(row["cumul_valu"] == 6 for row in resource[4:])
            and core_alu >= 15,
            "W7 witness does not meet simultaneous saturation",
        )
        return {
            "calendar": sorted(actual, key=lambda row: (row["tick"], row["engine"], row["source_clock"])),
            "issue_counts_by_tick": resource,
            "W7_VALU": valu,
            "W7_ALU": alu,
            "W7_core_ALU": core_alu,
            "W4_core_ALU": sum(row["engine"] == "cumul_alu" and row["core"] and row["tick"] < 4 for row in actual),
            "post_W7_middle_ALU_slots": 872 * 12,
            "checked_every_projection_row": True,
            "extended_to_full_horizon": False,
        }

    core_total = sum(
        engine == "cumul_alu" and (raw_guard[clock] is None or charges[raw_guard[clock]] == charges[~raw_guard[clock]])
        for engine, clock, _ in tasks
    )
    require(core_total == 10479, "unexpected S905 core ALU workload")
    middle_slots = (882 - 4 - 3) * CAPACITY["cumul_alu"]
    return {
        "calendar": sorted(actual, key=lambda row: (row["tick"], row["engine"], row["source_clock"])),
        "issue_counts_by_tick": resource,
        "W4_VALU": valu,
        "W4_ALU": alu,
        "W4_core_ALU": core_alu,
        "core_ALU_after_W4": core_total - core_alu,
        "post_W4_middle_ALU_slots": middle_slots,
        "core_ALU_needed_in_next_three_ticks_for_W7_floor": max(0, 15 - core_alu),
        "checked_every_projection_row": True,
        "extended_to_full_horizon": False,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", type=Path, default=Path(__file__).with_name("native-control.pb.gz"))
    ap.add_argument("--budget", type=float, default=2)
    ap.add_argument("--width", type=int, choices=(4, 7), default=4)
    ap.add_argument("--replay", type=Path)
    args = ap.parse_args()
    if not math.isfinite(args.budget) or args.budget <= 0:
        ap.error("expected a positive finite deterministic budget")
    model, p, tasks, raw_guard, charges, symbols, report = build(args.width, args.source)
    print(json.dumps({"construction": report}), flush=True)
    if args.replay:
        saved = json.loads(gzip.decompress(args.replay.read_bytes()))
        require(saved["construction"] == report, "replay source or model differs")
        checked = replay(model, p, tasks, raw_guard, charges, symbols, saved["assignment"], args.width)
        require(checked == saved["witness"], "saved W4 counts differ")
        print(json.dumps({"replayed": checked}), flush=True)
        return
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = args.budget
    solver.parameters.max_time_in_seconds = 60
    solver.parameters.linearization_level = 2
    status = solver.solve(model)
    response = solver.response_proto
    require(status != cp_model.MODEL_INVALID, response.solution_info)
    decision = {
        "status": solver.status_name(status),
        "deterministic_time": response.deterministic_time,
        "deterministic_budget": args.budget,
        "ortools": ortools.__version__,
        "num_workers": 1,
        "random_seed": 0,
        "branches": response.num_branches,
        "conflicts": response.num_conflicts,
    }
    if status == cp_model.UNKNOWN and response.wall_time >= 60:
        decision["status"] = "INCOMPLETE_WALL_BACKSTOP"
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        values = list(response.solution)
        proof = replay(model, p, tasks, raw_guard, charges, symbols, values, args.width)
        payload = {"construction": report, "assignment": values, "witness": proof}
        packed = gzip.compress(json.dumps(payload, separators=(",", ":")).encode(), mtime=0)
        with Path(f"donor-w{args.width}-witness.json.gz").open("xb") as output:
            output.write(packed)
        decision.update(witness=proof, witness_sha256=sha256(packed).hexdigest())
    print(json.dumps({"decision": decision}), flush=True)


if __name__ == "__main__":
    main()
