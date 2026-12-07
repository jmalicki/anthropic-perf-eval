"""Certify the full native 883-cycle donor family with invariant issue clocks."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from math import prod
from pathlib import Path

from ortools.sat import cp_model_pb2

from endpoint import boolean_index, read_model, require
from joint_flow import active, expression, hint_values, in_domain, replay
from prefix import CAPACITY, task_list
from startup_compare import unique_variable

HERE = Path(__file__).parent
SOURCE_SHA = "2ba06456f1b1cc7217983e36f183c998bd617aa3e7bc210967681ce3330603a7"
DONOR_SHA = "176c2acc802369222a73c66c611b72a63f19e958bee7281c74bb723811093e47"
MAXIMAL_SHA = "aad33c6efd935bc14e7e72ee84939117555c974f828b9c3792690ab0befa1679"


def eligible_groups(model, values):
    by_guard = defaultdict(list)
    usage = Counter()
    for engine, clock, guard in task_list(model):
        if guard is not None:
            boolean_index(model, guard)
            by_guard[guard].append((engine, clock))
        if guard is None or active([guard], values):
            usage[engine, values[clock]] += 1

    groups, rejected = defaultdict(list), Counter()
    for bit, var in enumerate(model.variables):
        if not var.name.startswith("shift_") or list(var.domain) != [0, 1] or values[bit] != 0:
            continue
        vector, lanes = by_guard[~bit], by_guard[bit]
        require(
            len(vector) == 1
            and vector[0][0] == "cumul_valu"
            and len(lanes) == 8
            and all(engine == "cumul_alu" for engine, _ in lanes),
            f"unexpected source arms for {var.name}",
        )
        operation = int(var.name.removeprefix("shift_"))
        ((_, vector_clock),) = vector
        lane_clocks = sorted(clock for _, clock in lanes)
        require(
            model.variables[vector_clock].name == f"c{operation}"
            and {model.variables[i].name for i in lane_clocks} == {f"alu_c{operation}_{lane}" for lane in range(8)},
            "shift guard does not own its source clocks",
        )
        tick = values[vector_clock]
        if any(values[i] != tick for i in lane_clocks):
            rejected["lane_dates_differ"] += 1
            continue
        if usage["cumul_alu", tick] + len(lanes) > CAPACITY["cumul_alu"]:
            rejected["insufficient_scalar_slots"] += 1
            continue
        groups[tick].append(
            {"operation": operation, "shift_index": bit, "valu_clock": vector_clock, "alu_clocks": lane_clocks}
        )
    return dict(sorted(groups.items())), dict(rejected), usage


class Family:
    """Independent groups with one shift or no shift per issue tick."""

    def __init__(self, incumbent, total, groups):
        self.incumbent = incumbent
        self.total = total
        self.states = {tick: (None, *(choice["shift_index"] for choice in choices)) for tick, choices in groups.items()}
        self.by_bit = {bit: tick for tick, states in self.states.items() for bit in states if bit is not None}
        self.changed = self.by_bit.keys() | {total}

    def restrictions(self, literals):
        """Return just those group domains narrowed by all supplied literals."""
        restricted = {}
        for literal in literals:
            index = max(literal, ~literal)
            require(index != self.total, "aggregate count used as a literal")
            if index in self.by_bit:
                tick = self.by_bit[index]
                present = restricted.get(tick, self.states[tick])
                choices = tuple(bit for bit in present if (bit == index) == (literal >= 0))
                if not choices:
                    return None
                restricted[tick] = choices
            elif self.incumbent[index] != int(literal >= 0):
                return None
        return restricted

    def linear_values(self, row, restricted):
        terms = Counter()
        for var, coefficient in zip(row.vars, row.coeffs, strict=True):
            terms[var] += coefficient
        values = {sum(self.incumbent[var] * coefficient for var, coefficient in terms.items())}
        for tick, choices in self.states.items():
            increments = {
                terms[self.total] + terms[bit] if bit is not None else 0 for bit in restricted.get(tick, choices)
            }
            values = {prior + increment for prior in values for increment in increments}
        return values

    def fixed_expression(self, expr):
        require(not self.changed.intersection(expr.vars), "variable expression needs a separate family proof")
        return expression(expr, self.incumbent)

    def assignment(self, selected):
        require(set(selected) <= self.by_bit.keys(), "unknown selected shift")
        require(len({self.by_bit[bit] for bit in selected}) == len(selected), "two choices share a clock")
        values = self.incumbent.copy()
        for bit in selected:
            values[bit] = 1
        values[self.total] += len(selected)
        return values


def check_resource(model, row, family):
    if row.HasField("cumulative"):
        cumulative = row.cumulative
        capacity = family.fixed_expression(cumulative.capacity)
        items = zip(cumulative.intervals, map(family.fixed_expression, cumulative.demands), strict=True)
    else:
        capacity = 1
        items = ((index, 1) for index in row.no_overlap.intervals)
    require(not row.enforcement_literal, "unexpected conditional resource")
    common = Counter()
    events = {(tick, state): Counter() for tick, states in family.states.items() for state in states}
    changed_intervals = 0
    for index, demand in items:
        interval = model.constraints[index]
        restricted = family.restrictions(interval.enforcement_literal)
        if restricted is None:
            continue
        require(interval.HasField("interval") and demand >= 0, "unsupported resource interval")
        begin, end = (family.fixed_expression(term) for term in (interval.interval.start, interval.interval.end))
        if not restricted:
            common[begin] += demand
            common[end] -= demand
        else:
            require(len(restricted) == 1, "resource effect depends on more than one tick group")
            changed_intervals += 1
            ((tick, choices),) = restricted.items()
            for choice in choices:
                events[tick, choice][begin] += demand
                events[tick, choice][end] -= demand
    boundaries = set(common).union(*(deltas.keys() for deltas in events.values()))
    base = peak = 0
    loads = Counter()
    for date in sorted(boundaries):
        base += common[date]
        for key, deltas in events.items():
            loads[key] += deltas[date]
        maximum = base + sum(max(loads[tick, choice] for choice in states) for tick, states in family.states.items())
        require(maximum <= capacity, f"{row.name} overloads at {date}")
        peak = max(peak, maximum)
    return {"capacity": capacity, "family_peak": peak, "affected_intervals": changed_intervals}


def check_family(model, family):
    """Prove every affected source row for all group choices; check every resource envelope."""
    require(
        not model.HasField("floating_point_objective") and not family.changed.intersection(model.objective.vars),
        "objective depends on a changed variable",
    )
    for bit in family.by_bit:
        require(all(in_domain(value, model.variables[bit].domain) for value in (0, 1)), "non-Boolean shift")
    require(
        all(
            in_domain(family.incumbent[family.total] + count, model.variables[family.total].domain)
            for count in range(len(family.states) + 1)
        ),
        "shift-count domain rejects a family member",
    )
    for literal in model.assumptions:
        require(family.restrictions([~literal]) is None, "family violates source assumptions")

    checked = Counter()
    affected_linear = Counter()
    resources = {}
    for row in model.constraints:
        kind = row.WhichOneof("constraint")
        if kind in ("cumulative", "no_overlap"):
            resources[row.name] = check_resource(model, row, family)
            continue
        guard = row.enforcement_literal
        changed_guard = any(max(lit, ~lit) in family.changed for lit in guard)
        if kind == "linear":
            if not changed_guard and not family.changed.intersection(row.linear.vars):
                continue
            restricted = family.restrictions(guard)
            if restricted is not None:
                values = family.linear_values(row.linear, restricted)
                require(all(in_domain(value, row.linear.domain) for value in values), f"family violates {row.name}")
                affected_linear[row.name.split("_")[0]] += 1
        elif kind == "interval":
            interval = row.interval
            if not changed_guard and not any(
                family.changed.intersection(e.vars) for e in (interval.start, interval.size, interval.end)
            ):
                continue
            if family.restrictions(guard) is not None:
                begin, size, end = map(family.fixed_expression, (interval.start, interval.size, interval.end))
                require(size >= 0 and begin + size == end, "family violates interval identity")
        elif kind in ("bool_or", "bool_and"):
            literals = list(getattr(row, kind).literals)
            if not changed_guard and not any(max(lit, ~lit) in family.changed for lit in literals):
                continue
            falsifying = [[~lit for lit in literals]] if kind == "bool_or" else [[~lit] for lit in literals]
            require(
                all(family.restrictions([*guard, *bad]) is None for bad in falsifying), "family violates Boolean row"
            )
        elif kind == "lin_max":
            maximum = row.lin_max
            require(
                not changed_guard
                and not any(family.changed.intersection(e.vars) for e in (maximum.target, *maximum.exprs)),
                "family affects a max expression",
            )
            continue
        else:
            raise ValueError(f"unsupported source row {kind}")
        checked[kind] += 1
    return dict(checked), dict(sorted(affected_linear.items())), resources


def assignment_bytes(values):
    return json.dumps(values, separators=(",", ":")).encode()


def study(raw, donor):
    require(sha256(raw).hexdigest() == SOURCE_SHA and sha256(donor).hexdigest() == DONOR_SHA, "input digest changed")
    model = cp_model_pb2.CpModelProto.FromString(raw)
    original = hint_values(model)
    goal = unique_variable(model, "makespan")
    total = unique_variable(model, "total_shifted_ops")
    require(original[goal] == 883 and original[total] == 904, "unexpected incumbent")
    require(not replay(model, original)["violations"], "original donor failed source replay")
    groups, rejected, usage = eligible_groups(model, original)
    family = Family(original, total, groups)
    affected, linear, resources = check_family(model, family)
    choices = [len(states) - 1 for states in family.states.values()]
    counts = [1]
    for multiplicity in choices:
        counts = [a + multiplicity * b for a, b in zip([*counts, 0], [0, *counts], strict=True)]
    require(
        sum(counts) == prod(count + 1 for count in choices) and counts[-1] == prod(choices), "family count mismatch"
    )

    (donor_bit,) = [i for i in family.by_bit if model.variables[i].name == "shift_878"]
    require(assignment_bytes(family.assignment([donor_bit])) == donor, "S905 donor differs from archived control")
    require(not replay(model, json.loads(donor))["violations"], "S905 donor failed full source replay")
    maximal = family.assignment([states[1] for states in family.states.values()])
    payload = assignment_bytes(maximal)
    require(sha256(payload).hexdigest() == MAXIMAL_SHA, "S912 maximal representative changed")
    require(not replay(model, maximal)["violations"], "S912 donor failed full source replay")
    return {
        "source_sha256": SOURCE_SHA,
        "makespan": original[goal],
        "original_shift_count": original[total],
        "unselected_shifts": len(family.by_bit) + sum(rejected.values()),
        "rejected_unselected_shifts": rejected,
        "opportunity_groups": [
            {"tick": tick, "original_alu_issues": usage["cumul_alu", tick], "choices": options}
            for tick, options in groups.items()
        ],
        "family_size": sum(counts),
        "maximal_members": counts[-1],
        "schedule_counts_by_shift_total": dict(
            zip(range(original[total], original[total] + len(counts)), counts, strict=True)
        ),
        "touched_source_rows_checked": affected,
        "active_linear_rows_by_source_prefix": linear,
        "resource_envelopes": resources,
        "verified_s905_assignment_sha256": DONOR_SHA,
        "verified_s912_assignment_sha256": MAXIMAL_SHA,
    }, payload


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=HERE / "native-control.pb.gz")
    parser.add_argument("--donor", type=Path, default=HERE / "../native-middle-shifts/donor-905.json.gz")
    parser.add_argument("--export-s912", type=Path, help="write the fully replayed 883-cycle assignment")
    args = parser.parse_args()
    receipt, strongest = study(read_model(args.source), read_model(args.donor))
    print(json.dumps(receipt, indent=2))
    if args.export_s912:
        with args.export_s912.open("xb") as out:
            out.write(strongest)


if __name__ == "__main__":
    main()
