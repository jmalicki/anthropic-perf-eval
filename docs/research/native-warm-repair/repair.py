"""Repair the original native incumbent around a verified early-calendar projection."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict, deque
from hashlib import sha256
import json
from pathlib import Path
import sys

from ortools.sat import cp_model_pb2 as pb

NATIVE = Path(__file__).resolve().parent.parent / "native-proof-strength"
sys.path.insert(0, str(NATIVE))
from drain import complement_rules  # noqa: E402
from endpoint import close_bounds, read_model, signed_precedences  # noqa: E402
from optimizer import MAX, MIN, linear, new_var  # noqa: E402
from prefix import CAPACITY, task_list  # noqa: E402
from scripts.research.cpsat_incumbent_neighborhood import fold_calendar
from scripts.research.cpsat_proto_ops import solve  # noqa: E402
from scripts.research.cpsat_schedule_crossover import enabled, interval_data, verify_assignment  # noqa: E402

HORIZON = 883
SHIFT_TARGET = 905
MODE_PREFIXES = ("shift_", "const_choice_", "select_choice_", "cse_sub_active_", "select_fma_extra_")


def hint_values(model):
    hint = dict(zip(model.solution_hint.vars, model.solution_hint.values, strict=True))
    return [hint.get(i, v.domain[0] if v.domain[0] == v.domain[-1] else None) for i, v in enumerate(model.variables)]


def prefix_counts(model, values, width):
    mode = interval_data(model, values)
    counts = Counter()
    for row in model.constraints:
        if not row.HasField("cumulative") or row.name not in (
            "cumul_alu",
            "cumul_valu",
            "cumul_flow",
            "cumul_load",
            "cumul_store",
        ):
            continue
        counts[row.name] = sum(i in mode and mode[i][0] < width for i in row.cumulative.intervals)
    return dict(counts) | {"lanes": 8 * counts["cumul_valu"] + counts["cumul_alu"]}


def derive_bounds(source, fixed):
    count = len(source.variables)
    _, limits, ordinary, guarded = signed_precedences(source)
    for i, value in fixed.items():
        limits[i] = max(limits[i], value)
        limits[count + i] = max(limits[count + i], -value)
    for target, arms in guarded.items():
        for literal, terms in arms.items():
            if fixed.get(max(literal, ~literal)) == int(literal >= 0):
                ordinary[target].update(terms)
    return close_bounds(limits, ordinary, complement_rules(guarded)), ordinary


def limit_domain(domain, lower, upper):
    return [
        x
        for lo, hi in zip(domain[::2], domain[1::2], strict=True)
        if (left := max(lo, lower)) <= (right := min(hi, upper))
        for x in (left, right)
    ]


def repaired_clocks(hint, bounds, ordinary, actual_clocks):
    """Make primary clock hints compatible with the proved temporal envelope."""
    n = len(hint)
    times = [max(bounds[i], min(-bounds[n + i], t)) for i, t in enumerate(hint)]
    successors = defaultdict(list)
    for dst, terms in ordinary.items():
        if dst not in actual_clocks:
            continue
        for src, lag in terms:
            if src in actual_clocks:
                successors[src].append((dst, lag))
    pending = deque(sorted(actual_clocks))
    while pending:
        src = pending.popleft()
        for dst, lag in successors.get(src, ()):
            lower = times[src] + lag
            if lower > times[dst]:
                if lower > -bounds[n + dst]:
                    raise ValueError("closed clock domain does not support its predecessor")
                times[dst] = lower
                pending.append(dst)
    return times


def reserve_early_capacity(model, source, projected, values):
    """Remove dates where fixed active projection events fill the source engine."""
    pulses = Counter()
    tasks = [(e, c) for e, c, g in task_list(source) if g is None or enabled([g], values)]
    for engine, clock in tasks:
        if clock in projected and projected[clock] < 7:
            pulses[engine, projected[clock]] += 1
    forbidden = defaultdict(set)
    for engine, clock in tasks:
        if clock not in projected:
            for tick in range(7):
                if pulses[engine, tick] == CAPACITY[engine]:
                    forbidden[clock].add(tick)
    changed = 0
    for clock, excluded in forbidden.items():
        variable = model.variables[clock]
        domain = list(variable.domain)
        for tick in sorted(excluded):
            domain = limit_domain(domain, MIN, tick - 1) + limit_domain(domain, tick + 1, MAX)
        if not domain:
            raise ValueError(f"fixed projection saturates every date of {variable.name}")
        if domain != list(variable.domain):
            variable.domain[:] = domain
            changed += 1
    return changed


def build(raw, fixture, open_modes, suffix=None, soft=False, defer_scratch=False):
    if sha256(raw).hexdigest() != fixture["source_sha256"]:
        raise ValueError("source does not match the verified early projection")
    source = pb.CpModelProto.FromString(raw)
    hint = hint_values(source)
    verify_assignment(source, hint)
    goal = source.objective.vars[0]
    names = {v.name: i for i, v in enumerate(source.variables) if v.name}
    shift_count = names["total_shifted_ops"]
    fixed = {
        i: hint[i]
        for i, v in enumerate(source.variables)
        if v.name.startswith(MODE_PREFIXES)
        and list(v.domain) == [0, 1]
        and (not open_modes or not v.name.startswith("shift_"))
    }
    projected = {int(i): v for i, v in fixture["fixed_original"].items()}
    guide_prior = [projected.get(i, v) for i, v in enumerate(hint)]
    fixed.update((i, v) for i, v in projected.items() if not soft or list(source.variables[i].domain) == [0, 1])
    fixed[goal] = HORIZON
    fixed[shift_count] = SHIFT_TARGET
    if (
        not open_modes
        and sum(value for i, value in fixed.items() if source.variables[i].name.startswith("shift_")) != SHIFT_TARGET
    ):
        raise ValueError("fixed mix does not realize the requested shift count")
    bounds, ordinary = derive_bounds(source, fixed)
    model = pb.CpModelProto.FromString(raw)
    n = len(source.variables)
    values = {i: fixed.get(i, hint[i]) for i in range(n)}
    avoided_dates = 0
    temporal_source = source
    if defer_scratch and not soft and not open_modes:
        avoided_dates = reserve_early_capacity(model, source, projected, values)
        temporal_source = model
        bounds, ordinary = derive_bounds(model, fixed)
    clocks = {i for _, i, literal in task_list(source) if literal is None or enabled([literal], values)}
    times = repaired_clocks(guide_prior, bounds, ordinary, clocks)
    fixed_suffix = set()
    if suffix is not None:
        if open_modes:
            raise ValueError("suffix fixed-clock mode requires fixed issue presences")
        fixed_suffix = {i for i in clocks if i not in fixed and hint[i] >= suffix and times[i] == hint[i]}
        fixed.update((i, hint[i]) for i in fixed_suffix)
        bounds, ordinary = derive_bounds(temporal_source, fixed)
        times = repaired_clocks(guide_prior, bounds, ordinary, clocks)
    tightened = 0
    for i, var in enumerate(model.variables):
        domain = limit_domain(var.domain, bounds[i], -bounds[n + i])
        if not domain:
            raise ValueError(f"propagated domain empties {var.name}")
        if domain != list(var.domain):
            var.domain[:] = domain
            tightened += 1
    model.ClearField("solution_hint")
    preferred = clocks | fixed.keys()
    for i in sorted(preferred):
        if all(
            not a <= times[i] <= b
            for a, b in zip(model.variables[i].domain[::2], model.variables[i].domain[1::2], strict=True)
        ):
            continue
        model.solution_hint.vars.append(i)
        model.solution_hint.values.append(times[i])
    if soft:
        if open_modes:
            raise ValueError("explicit core counts require the locked noncore-free modes")
        by_engine = defaultdict(Counter)
        for engine, clock, literal in task_list(source):
            if engine in ("cumul_alu", "cumul_valu") and (literal is None or enabled([literal], values)):
                if model.variables[clock].domain[0] < 7:
                    by_engine[engine][clock] += 1
        for engine, target in (("cumul_alu", 16), ("cumul_valu", 32)):
            terms = []
            for clock, weight in sorted(by_engine[engine].items()):
                event = new_var(model, f"w7_{engine}_{clock}", 0, 1, times[clock] < 7)
                linear(model, "w7_early", [(clock, 1)], MIN, 6, event)
                linear(model, "w7_late", [(clock, 1)], 7, MAX, ~event)
                terms.append((event, weight))
            linear(model, "w7_count_floor_" + engine, terms, target, MAX)
    model.ClearField("objective")
    if defer_scratch:
        scratch = [c for c in model.constraints if c.name == "cumul_scratch"]
        if len(scratch) != 1 or not scratch[0].HasField("cumulative"):
            raise ValueError("expected one scratch cumulative")
        scratch[0].ClearField("cumulative")
        scratch[0].bool_and.SetInParent()
    folded = fold_calendar(model) if suffix is not None else {}

    return (
        source,
        model,
        {
            "source_sha256": sha256(raw).hexdigest(),
            "model_sha256": sha256(model.SerializeToString(deterministic=True)).hexdigest(),
            "target_makespan": HORIZON,
            "target_shifts": SHIFT_TARGET,
            "fixed_mode_mix": not open_modes,
            "fixed_variables": len(fixed),
            "projected_fixes": sum(i in fixed for i in projected),
            "soft_early_clock_guide": soft,
            "deferred_scratch_check": defer_scratch,
            "reserved_capacity_trimmed_clocks": avoided_dates,
            "suffix": suffix,
            "fixed_actual_suffix_clocks": len(fixed_suffix),
            "folded": folded,
            "narrowed_variable_domains": tightened,
            "guide_hint_variables": len(model.solution_hint.vars),
            "guide_hint_different_actual_clocks": sum(times[i] != hint[i] for i in clocks),
            "original_w7": prefix_counts(source, hint, 7),
        },
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--fixture", type=Path, default=NATIVE / "vector-startup-w7-alu16-early-fixture.json")
    parser.add_argument("--budget", type=float, default=12)
    parser.add_argument("--open-modes", action="store_true")
    parser.add_argument("--suffix", type=int)
    parser.add_argument("--soft", action="store_true")
    parser.add_argument("--no-repair-hint", action="store_true")
    parser.add_argument("--defer-scratch", action="store_true")
    args = parser.parse_args()
    raw = read_model(args.source)
    source, model, report = build(
        raw, json.loads(args.fixture.read_text()), args.open_modes, args.suffix, args.soft, args.defer_scratch
    )
    print(json.dumps({"construction": report}), flush=True)
    status, _, _, response, _ = solve(
        model,
        dtime=args.budget,
        wall=900,
        params={
            "random_seed": 0,
            "repair_hint": not args.no_repair_hint,
            "hint_conflict_limit": 1500 if not args.no_repair_hint else 0,
            "interleave_search": False,
            "linearization_level": 0 if args.defer_scratch else 2,
        },
        log=True,
    )
    result = {
        "status": status,
        "deterministic_budget": args.budget,
        "deterministic_time": response.deterministic_time,
        "branches": response.num_branches,
        "conflicts": response.num_conflicts,
    }
    if status in ("FEASIBLE", "OPTIMAL"):
        values = list(response.solution)[: len(source.variables)]
        try:
            verify_assignment(source, values)
        except ValueError as error:
            if not args.defer_scratch:
                raise
            result["verified_original"] = False
            result["source_violation"] = str(error)
            print(json.dumps({"result": result}), flush=True)
            return
        w7 = prefix_counts(source, values, 7)
        all_issues = prefix_counts(source, values, HORIZON)
        before_drain = prefix_counts(source, values, HORIZON - 3)
        result |= {
            "verified_original": True,
            "w7": w7,
            "w14": prefix_counts(source, values, 14),
            "all": all_issues,
            "before_drain": before_drain,
            "makespan": values[source.objective.vars[0]],
            "shifts": next(values[i] for i, var in enumerate(source.variables) if var.name == "total_shifted_ops"),
        }
        result["tail_valu"] = all_issues["cumul_valu"] - before_drain["cumul_valu"]
        result["tail_alu"] = all_issues["cumul_alu"] - before_drain["cumul_alu"]
        if w7["cumul_valu"] < 32 or w7["cumul_alu"] < 16:
            raise ValueError("original replay missed W7 load")
        with args.out.open("x") as stream:
            json.dump(values, stream, separators=(",", ":"))
    print(json.dumps({"result": result}), flush=True)


if __name__ == "__main__":
    main()
