"""Discover paid Boolean-select arithmetic and its startup placement from a physical calendar."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
import json
from pathlib import Path

from ortools.sat.python import cp_model

from problem import SCRATCH_SIZE, VLEN
from scripts.kernel_lift import CAP, NON_SHIFTABLE, simulator_cycles
from scripts.research.affine_select_repack import (
    affine_add,
    affine_terms,
    arithmetic_options,
    issue,
    layouts,
    phased_slots,
    read_json,
    repack,
)
from scripts.research.constant_issue_repair import instruction_digest
from scripts.research.constant_issue_search import find_flow_calendar
from scripts.research.constant_splat_calendar import scalar_op
from scripts.research.core_guided_retiming import lift_tape
from verification.kernel_dataflow import _WrittenMemory
from verification.memory_alias import AliasTerms


@dataclass
class Facts:
    existing: dict
    deltas: dict
    constants: dict
    select_count: int


def census(tape, ops, times, usage):
    existing, deltas, constants = {}, {}, {}
    count = 0
    bundles = dict(phased_slots(ops, times))
    for version, layout in enumerate(layouts(tape, require_complete=True)):
        terms = AliasTerms()
        form = affine_terms(terms)
        memory = _WrittenMemory(terms, layout.header())
        scratch = [terms.const(0)] * SCRATCH_SIZE
        for tick in range(max(times) + 1):
            row = bundles.get(tick, ())
            used = usage[tick]
            if used["alu"] + VLEN * max(0, used["valu"] - CAP["valu"]) + VLEN <= CAP["alu"]:
                words = [terms.const_value(v) for v in scratch]
                if version:
                    words = [a if a == b else None for a, b in zip(constants[tick], words, strict=True)]
                constants[tick] = words
            for op in row:
                if op.engine != "flow" or op.slot[0] != "vselect":
                    continue
                if not version:
                    count += 1
                opts = arithmetic_options(terms, form, scratch, op.slot)
                if version:
                    existing[op.index] &= opts
                else:
                    existing[op.index] = opts
                _, _, predicate, yes, no = op.slot
                delta = None
                if all(terms.is_bool(v) for v in scratch[predicate : predicate + VLEN]):
                    diff = [affine_add(form(scratch[yes + i]), form(scratch[no + i]), -1) for i in range(VLEN)]
                    if all(not atoms for _, atoms in diff):
                        delta = tuple(value for value, _ in diff)
                if not version:
                    if delta is not None:
                        deltas[op.index] = delta
                elif delta != deltas.get(op.index):
                    deltas.pop(op.index, None)
            issue(terms, memory, scratch, row)
    return Facts(existing, deltas, constants, count)


def free_vector_until(ops, times, tick, horizon):
    """Last legal read cycle after writing a new word vector in the selected bundle."""
    # A source read in the setup bundle observes the old word. A later first read,
    # including in the next writer's bundle, requires the old version to survive.
    first_read, first_write = [horizon + 1] * SCRATCH_SIZE, [horizon + 1] * SCRATCH_SIZE
    for op, t in zip(ops, times, strict=True):
        if t < tick:
            continue
        if t > tick:
            for w in op.reads:
                first_read[w] = min(first_read[w], t)
        for w in op.writes:
            first_write[w] = min(first_write[w], t)
    last = [
        w if w > tick and (r > w or r == w == horizon + 1) else -1 for r, w in zip(first_read, first_write, strict=True)
    ]
    return [min(last[b : b + VLEN]) for b in range(SCRATCH_SIZE - VLEN + 1)]


def build_model(ops, times, edges, facts, usage, *, prefer_slack=False):
    horizon = max(times) + 1
    model = cp_model.CpModel()
    setup = {}
    selections = defaultdict(list)
    lane_work = defaultdict(list)
    mandatory = defaultdict(list)
    scalars = defaultdict(list)
    free = {}
    margins = []
    setup_costs = []
    # A setup can supply several conversion sites. Only one setup at a given tick
    # can fit because this grammar writes eight scalar lanes in one bundle.
    for index, delta in facts.deltas.items():
        tick = times[index]
        used = usage[tick]
        if (
            used["alu"] + VLEN * (used["valu"] + 1) > CAP["alu"] + VLEN * CAP["valu"]
            or used["mandatory"] >= CAP["valu"]
        ):
            continue
        for t, values in facts.constants.items():
            if t >= tick:
                continue
            key = (t, delta)
            if key not in setup:
                words = {}
                for addr, val in enumerate(values):
                    if val is not None:
                        words.setdefault(val, addr)
                recipes = [scalar_op(v, words) for v in delta]
                if any(r is None for r in recipes):
                    setup[key] = None
                    continue
                if t not in free:
                    free[t] = free_vector_until(ops, times, t, horizon)
                if max(free[t]) < tick:
                    # A later use cannot fit here, but an earlier use still might.
                    if max(free[t]) <= t:
                        setup[key] = None
                    continue
                active = model.new_bool_var(f"setup_{t}_{delta}")
                base = model.new_int_var(0, SCRATCH_SIZE - VLEN, "bank")
                end = model.new_int_var(t + 1, horizon, "end")
                size = model.new_int_var(1, horizon - t, "duration")
                model.add(size == end - t)
                t_interval = model.new_optional_interval_var(t, size, end, active, "bank_ticks")
                w_interval = model.new_optional_fixed_size_interval_var(base, VLEN, active, "bank_words")
                setup[key] = (active, base, recipes, [], t_interval, w_interval, end)
                scalars[t].append(VLEN * active)
                if prefer_slack:
                    expiry = model.new_int_var(-1, horizon + 1, "next_write")
                    # Many scratch addresses have the same next-writer tick.
                    # Project the footprint onto distinct expiry classes. Each
                    # class keeps the complete set of legal physical bases.
                    classes = defaultdict(list)
                    for address, until in enumerate(free[t]):
                        if until > t:
                            classes[until].append(address)
                    choose_class = []
                    for until, addresses in sorted(classes.items(), reverse=True):
                        choose = model.new_bool_var(f"expiry_{t}_{until}")
                        model.add_linear_expression_in_domain(
                            base, cp_model.Domain.from_values(addresses)
                        ).only_enforce_if(choose)
                        choose_class.append((until, choose))
                    model.add(sum(choose for _, choose in choose_class) == active)
                    model.add(expiry == sum(until * choose for until, choose in choose_class))
                    model.add_decision_strategy(
                        [choose for _, choose in choose_class], cp_model.CHOOSE_FIRST, cp_model.SELECT_MAX_VALUE
                    )
                    margin = model.new_int_var(0, horizon + 1, "forward_slack")
                    model.add(margin == expiry - end + 1).only_enforce_if(active)
                    model.add(margin == 0).only_enforce_if(active.Not())
                    margins.append(margin)
                    setup_costs.append((t, active))
            group = setup.get(key)
            if group is None:
                continue
            active, base, recipes, uses, _, _, end = group
            domain = [b for b, high in enumerate(free[t]) if high >= tick]
            if not domain:
                continue
            pick = model.new_bool_var(f"paid_{index}_{t}")
            model.add_implication(pick, active)
            model.add(end >= tick + 1).only_enforce_if(pick)
            model.add_linear_expression_in_domain(base, cp_model.Domain.from_values(domain)).only_enforce_if(pick)
            uses.append(pick)
            selections[index].append((pick, ("paid", key)))
            lane_work[tick].append(VLEN * pick)
            mandatory[tick].append(pick)
    active_groups = [g for g in setup.values() if g is not None]
    for active, _, _, uses, *_ in active_groups:
        model.add(active <= sum(uses))
    if active_groups:
        model.add_no_overlap_2d([g[4] for g in active_groups], [g[5] for g in active_groups])
    for index, options in facts.existing.items():
        tick = times[index]
        used = usage[tick]
        for recipe in sorted(options):
            mand = recipe[0] in NON_SHIFTABLE
            if (
                used["alu"] + VLEN * (used["valu"] + 1) > CAP["alu"] + VLEN * CAP["valu"]
                or used["mandatory"] + mand > CAP["valu"]
            ):
                continue
            pick = model.new_bool_var(f"existing_{index}_{recipe}")
            selections[index].append((pick, ("existing", recipe)))
            lane_work[tick].append(VLEN * pick)
            if mand:
                mandatory[tick].append(pick)
    for t, used in usage.items():
        model.add(used["alu"] + sum(scalars[t]) <= CAP["alu"])
        model.add(used["mandatory"] + sum(mandatory[t]) <= CAP["valu"])
        model.add(
            used["alu"] + VLEN * used["valu"] + sum(scalars[t]) + sum(lane_work[t]) <= CAP["alu"] + VLEN * CAP["valu"]
        )
    # Every original FLOW operation may keep its encoding and move within the
    # original lifted precedences. Converted operations retain their non-FLOW tick.
    clocks = list(times)
    intervals = []
    for op in ops:
        if op.engine != "flow":
            continue
        i = op.index
        start = model.new_int_var(0, horizon - 1, f"flow_clock_{i}")
        clocks[i] = start
        if selections[i]:
            keep = model.new_bool_var(f"keep_{i}")
            model.add(keep + sum(p for p, _ in selections[i]) == 1)
            model.add(start == times[i]).only_enforce_if(keep.Not())
            intervals.append(model.new_optional_fixed_size_interval_var(start, 1, keep, f"flow_{i}"))
        else:
            intervals.append(model.new_fixed_size_interval_var(start, 1, f"flow_{i}"))
    for (a, b), lag in edges.items():
        if ops[a].engine == "flow" or ops[b].engine == "flow":
            model.add(clocks[a] + lag <= clocks[b])
        elif times[a] + lag > times[b]:
            raise ValueError("invalid seed non-FLOW precedence")
    model.add_no_overlap(intervals)
    packages = sum(g[0] for g in active_groups) + sum(p for ss in selections.values() for p, _ in ss)
    if prefer_slack and margins:
        # One package outweighs the entire possible margin change; one tick of
        # margin outweighs every possible change of startup issue time.
        potential_ticks = {t for t, _ in setup_costs}
        tick_weight = 1 + sum(potential_ticks)
        package_weight = (1 + len(potential_ticks) * (horizon + 1)) * tick_weight
        model.minimize(
            packages * package_weight - sum(margins) * tick_weight + sum(t * active for t, active in setup_costs)
        )
    else:
        model.minimize(packages)
    return model, setup, selections


def discover(tape, graph, times, budget, *, prefer_slack=False):
    if len(times) != len(graph.ops) or not times or min(times) < 0:
        raise ValueError("invalid seed length or clock")
    usage = defaultdict(Counter)
    for op, t in zip(graph.ops, times, strict=True):
        usage[t][op.engine] += 1
        usage[t]["mandatory"] += op.engine == "valu" and op.slot[0] in NON_SHIFTABLE
    facts = census(tape, graph.ops, times, usage)
    model, setup, selections = build_model(graph.ops, times, graph.edges, facts, usage, prefer_slack=prefer_slack)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_deterministic_time = budget
    status = solver.solve(model)
    report = {
        "status": solver.status_name(status),
        "dtime": solver.response_proto.deterministic_time,
        "vselects": facts.select_count,
        "constant_sites": len(facts.deltas),
        "distinct_deltas": len(set(facts.deltas.values())),
        "eligible_sites": sum(bool(v) for v in selections.values()),
        "setup_ticks": sorted(facts.constants),
    }
    if status not in (cp_model.FEASIBLE, cp_model.OPTIMAL):
        return None, report
    plan = {"startup": [], "alternatives": []}
    last_use = {}
    for key, g in setup.items():
        if g is None or not solver.value(g[0]):
            continue
        t, delta = key
        base = solver.value(g[1])
        for lane, (op, a, b) in enumerate(g[2]):
            plan["startup"].append([t, "alu", [op, base + lane, a, b]])
    for i, ss in selections.items():
        for p, (kind, recipe) in ss:
            if not solver.value(p):
                continue
            original = graph.ops[i].slot
            if kind == "paid":
                _, dest, pred, _, no = original
                last_use[recipe] = max(times[i], last_use.get(recipe, -1))
                recipe = ("multiply_add", dest, pred, solver.value(setup[recipe][1]), no)
            plan["alternatives"].append(dict(operation=i, original=original, slot=list(recipe)))
    if prefer_slack:
        banks = []
        horizon = max(times) + 1
        for key, final_read in sorted(last_use.items()):
            tick, _ = key
            base = solver.value(setup[key][1])
            expires = free_vector_until(graph.ops, times, tick, horizon)[base]
            banks.append(
                {"base": base, "setup": tick, "last_use": final_read, "expiry": expires, "slack": expires - final_read}
            )
        report["banks"] = banks
    return plan, report


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("parent", type=Path)
    ap.add_argument("seed", type=Path, nargs="?", help="use saved clocks instead of discovering a FLOW calendar")
    ap.add_argument("--output", type=Path, required=True)
    ap.add_argument("--deterministic-time", type=float, default=5.0, help="affine startup selection budget")
    ap.add_argument(
        "--calendar-deterministic-time", type=float, default=12.0, help="budget for the preceding calendar search"
    )
    ap.add_argument(
        "--prefer-forward-slack",
        action="store_true",
        help="prefer banks whose next forced overwrite is latest after the last use",
    )
    args = ap.parse_args()
    if args.output.exists():
        ap.error(f"output already exists: {args.output}")
    tape = read_json(args.parent)
    graph = lift_tape(tape["instrs"], list(layouts(tape, require_complete=True)))
    if args.seed:
        seed = read_json(args.seed)
        if "source_sha256" in seed and seed["source_sha256"] != instruction_digest(tape["instrs"]):
            ap.error("calendar digest differs from source")
        times = seed["times"]
    else:
        times, calendar_report = find_flow_calendar(graph, args.calendar_deterministic_time)
        print(json.dumps({"calendar_search": calendar_report}), flush=True)
        if times is None:
            raise SystemExit("No precedence-valid calendar within the allowed FLOW overflow was found")
    plan, report = discover(tape, graph, times, args.deterministic_time, prefer_slack=args.prefer_forward_slack)
    print(json.dumps(report), flush=True)
    if plan is None:
        raise SystemExit("No feasible assignment found")
    print(json.dumps(plan), flush=True)
    result = repack(tape, graph, times, plan)
    if result is None:
        raise SystemExit("Assignment cannot be emitted with added physical dependencies")
    with args.output.open("x") as f:
        json.dump(result[0], f, separators=(",", ":"))
        f.write("\n")
    print("cycles", simulator_cycles(result[0]["instrs"]), "FLOW moves", result[1], "vector shifts", len(result[2]))


if __name__ == "__main__":
    main()
