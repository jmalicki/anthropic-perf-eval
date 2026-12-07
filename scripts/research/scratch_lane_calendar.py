"""Compare original, forced, and open lane materializations on a fixed frame."""

from collections import Counter, defaultdict
from dataclasses import dataclass
import math

from scripts.research.scratch_lane_materialization import Alternative, CAPACITY


@dataclass(frozen=True)
class Calendar:
    status: str
    deterministic_time: float
    cycles: int | None = None
    forms: tuple = ()
    lane_savings: int = 0
    rejected: tuple = ()


def solve(plan, groups, mode, *, budget=0.1, recolor=False):
    """Minimize the issue span, then pooled arithmetic lanes.

    Select only among the listed definitions. All outside issues, and any
    explicitly selected neighboring moves, retain their declared clocks.
    Each solution reconstructs word SSA before returning a physical tape.
    """
    from ortools.sat.python import cp_model

    if mode not in {"original", "forced", "open"} or not math.isfinite(budget) or budget <= 0:
        raise ValueError("expected a choice mode and a positive finite deterministic budget")
    groups = tuple(groups)
    if recolor:
        forwarded = plan.forwardable(groups)
        alternatives = [
            (group.alternatives[0], Alternative("forward", (group.broadcast,), ()))
            if group.broadcast in forwarded
            else group.alternatives[:1]
            for group in groups
        ]
    else:
        alternatives = [group.alternatives for group in groups]

    model = cp_model.CpModel()
    rows = defaultdict(list)
    removals = defaultdict(list)
    limits = []
    flags = []
    savings = []
    end = model.new_int_var(0, len(plan.tape), "issue span")
    for i, group in enumerate(alternatives):
        selected = []
        for j, option in enumerate(group):
            flag = model.new_bool_var(f"choice {i}/{j}")
            selected.append(flag)
            if j == 0 and mode != "open":
                model.add(flag == (mode == "original"))
            for ref in option.removed:
                removals[ref].append(flag)
            for op in option.emitted:
                model.add(end >= op.tick + 1).only_enforce_if(flag)
            for pos, change in option.issue_delta.items():
                if change:
                    rows[pos].append(change * flag)
            savings.append(option.lane_savings * flag)
        limits.append(max(option.lane_savings for option in group))
        model.add_exactly_one(selected)
        flags.append(selected)

    fixed_end = 0
    for ref in plan.region.effects:
        if ref in removals:
            model.add_at_most_one(removals[ref])
            model.add(end >= ref[0] + 1).only_enforce_if([~flag for flag in removals[ref]])
        else:
            fixed_end = max(fixed_end, ref[0] + 1)
    model.add(end >= fixed_end)
    for (tick, engine), changes in rows.items():
        outside = len(plan.tape[tick].get(engine, ()))
        model.add(sum(changes) + outside <= CAPACITY[engine])

    model.minimize(end * (sum(limits) + 1) - sum(savings))
    consumed = 0.0
    rejected = []
    while consumed < budget:
        solver = cp_model.CpSolver()
        solver.parameters.num_workers = 1
        solver.parameters.max_deterministic_time = budget - consumed
        status = solver.solve(model)
        consumed += solver.response_proto.deterministic_time
        if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            return Calendar(solver.status_name(status), consumed, rejected=tuple(rejected)), None
        selected = [next(j for j, flag in enumerate(group) if solver.value(flag)) for group in flags]
        choices = [group[j] for group, j in zip(alternatives, selected, strict=True)]
        try:
            if all(choice.form == "original" for choice in choices):
                physical = plan.tape
            elif recolor:
                physical = plan.recolor_forwarded({ref: forwarded[ref] for choice in choices for ref in choice.removed})
            else:
                physical = plan.emit(choices)
        except ValueError as exc:
            rejected.append(str(exc))
            model.add_bool_or([~group[j] for group, j in zip(flags, selected, strict=True)])
            continue
        cycles = solver.value(end)
        return Calendar(
            solver.status_name(status),
            consumed,
            cycles,
            tuple(choice.form for choice in choices),
            sum(choice.lane_savings for choice in choices),
            tuple(rejected),
        ), physical[:cycles]
    return Calendar("UNKNOWN", consumed, rejected=tuple(rejected)), None


def issue_counts(code):
    issues = Counter()
    for bundle in code:
        issues.update({engine: len(slots) for engine, slots in bundle.items()})
    return dict(issues)
