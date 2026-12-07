"""Price optional FMA-to-select rewrites at an incumbent's issue dates."""

import argparse
from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path
import sys

from cpsat_lab._model import load_model
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

STUDIES = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(STUDIES / "boolean-digit-choice"), str(STUDIES / "native-proof-strength")]
from joint_flow import replay
from place import ENCODING, ISSUE, PORTS


def flow_changes(proto, before, after):
    """Count original and replacement issues by their source interval identity."""
    (flow,) = [r for r in proto.constraints if r.name == "cumul_flow"]
    shifts, added, removed = [], [], []
    for i in flow.cumulative.intervals:
        issue = proto.constraints[i]
        (clock,) = issue.interval.start.vars

        def active(solution):
            return all(solution[max(g, ~g)] == int(g >= 0) for g in issue.enforcement_literal)

        old, new = active(before), active(after)
        if old and new:
            shifts.append(after[clock] - before[clock])
        elif new:
            added.append(after[clock])
        elif old:
            removed.append(before[clock])
    return dict(
        retained=len(shifts),
        retimed=sum(x != 0 for x in shifts),
        moved_over_one=sum(abs(x) > 1 for x in shifts),
        earliest_delta=min(shifts, default=0),
        latest_delta=max(shifts, default=0),
        added_ticks=sorted(added),
        removed_ticks=sorted(removed),
    )


def fixed_calendar(root, budget, flow_slack, warm=False, mode_first=False):
    if flow_slack < 0:
        raise ValueError("FLOW slack must be nonnegative")
    data = (root / "model.pb").read_bytes()
    donor = root / "original"
    if data != (donor / "model.pb").read_bytes():
        raise ValueError("different source model for original assignment")
    proto = cp_model_pb2.CpModelProto.FromString(data)
    values = json.loads((donor / "solution.json").read_bytes())
    digest = sha256(data).hexdigest()
    receipt = json.loads((donor / "comparison.json").read_bytes())
    (goal,) = proto.objective.vars
    if (
        receipt["arm"] != "original"
        or digest != receipt["model_sha256"]
        or values[goal] != receipt["cycles"]
        or replay(proto, values)["violations"]
    ):
        raise ValueError("invalid original incumbent")
    groups = {}
    counts = defaultdict(list)
    for row in proto.constraints:
        if row.name.startswith("alt_one_"):
            n = len(groups)
            pair = tuple(row.exactly_one.literals)
            if (
                row.enforcement_literal
                or row.name != f"alt_one_{n}"
                or len(pair) != 2
                or [proto.variables[j].name for j in pair] != [f"alt_{n}_0", f"alt_{n}_1"]
                or [values[j] for j in pair] != [1, 0]
            ):
                raise ValueError("unexpected source implementation selector")
            groups[n] = pair
    guards = {g for pair in groups.values() for g in pair}
    pins = {}
    flow_dates = {}
    for row in proto.constraints:
        if row.name not in PORTS:
            continue
        for i in row.cumulative.intervals:
            iv = proto.constraints[i]
            a = iv.interval.start
            if list(a.coeffs) != [1] or len(a.vars) != 1 or a.offset:
                raise ValueError("expected unshifted issue clock")
            guard = tuple(iv.enforcement_literal)
            v = a.vars[0]
            if len(guard) == 1 and guard[0] in guards:
                counts[guard[0]].append(row.name)
            elif all(values[max(g, ~g)] == int(g >= 0) for g in guard):
                if not ISSUE.fullmatch(proto.variables[v].name):
                    raise ValueError("unknown active native issue clock")
                if row.name == "cumul_flow" and flow_slack:
                    flow_dates[v] = values[v]
                else:
                    pins[v] = values[v]
    selected = []
    for a, b in groups.values():
        if counts[a] == ["cumul_valu"] and counts[b] == ["cumul_flow", "cumul_flow"]:
            selected.append(b)
        else:
            pins[a] = 1
    if not selected:
        raise ValueError("no FMA-to-select pairs")
    for i, var in enumerate(proto.variables):
        if ENCODING.fullmatch(var.name):
            pins[i] = values[i]

    def restrict(v, lo, hi):
        r = proto.constraints.add().linear
        r.vars.append(v)
        r.coeffs.append(1)
        r.domain.extend([lo, hi])

    for v, value in pins.items():
        restrict(v, value, value)
    for v, date in flow_dates.items():
        if v not in pins:
            restrict(v, max(0, date - flow_slack), min(values[goal] - 1, date + flow_slack))
    restrict(goal, 0, values[goal])
    proto.ClearField("objective")
    proto.ClearField("solution_hint")
    arm = f"calendar-flow-{flow_slack}" if flow_slack else "calendar"
    hint = values
    if warm:
        prior = root / arm
        if (prior / "model.pb").read_bytes() != data:
            raise ValueError("warm hint belongs to a different native model")
        hint = json.loads((prior / "solution.json").read_bytes())
        if replay(proto, hint)["violations"]:
            raise ValueError("warm hint violates calendar restrictions")
        arm += "-warm"
    if mode_first:
        arm += "-mode-first"
    proto.solution_hint.vars.extend(range(len(hint)))
    proto.solution_hint.values.extend(hint)
    m = load_model(proto)
    choices = [m.get_bool_var_from_proto_index(v) for v in selected]
    m.maximize(sum(choices))
    if mode_first:
        m.add_decision_strategy(choices, cp_model.CHOOSE_FIRST, cp_model.SELECT_MAX_VALUE)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    if mode_first:
        solver.parameters.search_branching = cp_model.FIXED_SEARCH
    solver.parameters.max_deterministic_time = budget
    status = solver.solve(m)
    if status not in (cp_model.FEASIBLE, cp_model.OPTIMAL):
        raise ValueError(solver.status_name(status))
    sol = list(solver.response_proto.solution)
    if replay(cp_model_pb2.CpModelProto.FromString(data), sol)["violations"] or any(
        sol[v] != x for v, x in pins.items()
    ):
        raise ValueError("calendar solution violates source")
    out = root / arm
    out.mkdir()
    (out / "model.pb").write_bytes(data)
    (out / "solution.json").write_text(json.dumps(sol))
    result = dict(
        arm=arm,
        flow_slack=flow_slack,
        mode_first=mode_first,
        mobile_flow=len(flow_dates.keys() - pins.keys()),
        model_sha256=digest,
        cycles=sol[goal],
        cap=values[goal],
        pins=len(pins),
        candidates=len(selected),
        selected=[i for i, (a, b) in groups.items() if sol[b]],
        flow_changes=flow_changes(proto, values, sol),
        upper_bound=solver.best_objective_bound,
        status=solver.status_name(status),
        budget=budget,
        deterministic_time=solver.response_proto.deterministic_time,
    )
    (out / "comparison.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result), flush=True)


def unrestricted(root, budget, mixed, mode_first):
    """Restore every native issue clock and minimize the original makespan."""
    raw = (root / "model.pb").read_bytes()
    proto = cp_model_pb2.CpModelProto.FromString(raw)
    choice_rows = [r for r in proto.constraints if r.name.startswith("alt_one_")]
    if mixed:
        horizon = int(json.loads((root / "original" / "comparison.json").read_bytes())["cycles"])
        donor = root / f"calendar-flow-{horizon}-mode-first"
        if (donor / "model.pb").read_bytes() != raw:
            raise ValueError("mixed solution belongs to a different native export")
        hint = json.loads((donor / "solution.json").read_bytes())
        if replay(proto, hint)["violations"]:
            raise ValueError("mixed solution violates original model")
        proto.ClearField("solution_hint")
        proto.solution_hint.vars.extend(range(len(hint)))
        proto.solution_hint.values.extend(hint)
    model = load_model(proto)
    solver = cp_model.CpSolver()
    if mode_first:
        # An implementation selector precedes issue clocks in this strategy.
        # Keep every selector free, including the reverse-spelling alternatives.
        choices = [model.get_bool_var_from_proto_index(r.exactly_one.literals[1]) for r in choice_rows]
        model.add_decision_strategy(choices, cp_model.CHOOSE_FIRST, cp_model.SELECT_MAX_VALUE)
        solver.parameters.search_branching = cp_model.FIXED_SEARCH
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.interleave_search = True
    solver.parameters.linearization_level = 2
    solver.parameters.max_deterministic_time = budget
    st = solver.solve(model)
    feasible = st in (cp_model.OPTIMAL, cp_model.FEASIBLE)
    if st == cp_model.MODEL_INVALID:
        raise ValueError(solver.response_proto.solution_info)
    arm = "full-" + ("mixed" if mixed else "original") + ("-mode-first" if mode_first else "-automatic")
    out = root / arm
    out.mkdir()
    (out / "model.pb").write_bytes(raw)
    selected = []
    if feasible:
        sol = list(solver.response_proto.solution)
        if replay(proto, sol)["violations"]:
            raise ValueError("invalid unrestricted solution")
        selected = [i for i, r in enumerate(choice_rows) if sol[r.exactly_one.literals[1]]]
        (out / "solution.json").write_text(json.dumps(sol))
    result = dict(
        arm=arm,
        model_sha256=sha256(raw).hexdigest(),
        budget=budget,
        cycles=solver.objective_value if feasible else None,
        bound=solver.best_objective_bound,
        status=solver.status_name(st),
        selected=selected,
        branches=solver.num_branches,
        deterministic_time=solver.response_proto.deterministic_time,
    )
    (out / "comparison.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result), flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path)
    p.add_argument("--budget", type=float, default=2.0)
    p.add_argument("--flow-slack", type=int, default=0)
    p.add_argument("--warm", action="store_true", help="reuse the previous solution at the same FLOW slack")
    p.add_argument("--mode-first", action="store_true", help="branch on the replacement choices before scheduling")
    p.add_argument("--release-clocks", action="store_true", help="restore unrestricted native makespan search")
    p.add_argument(
        "--mixed-hint", action="store_true", help="use the completed mode-first calendar in unrestricted search"
    )
    args = p.parse_args()
    if args.release_clocks:
        if args.warm or args.flow_slack:
            p.error("the unrestricted search has no clock pins")
        unrestricted(args.root, args.budget, args.mixed_hint, args.mode_first)
    else:
        if args.mixed_hint:
            p.error("--mixed-hint requires --release-clocks")
        fixed_calendar(args.root, args.budget, args.flow_slack, args.warm, args.mode_first)
