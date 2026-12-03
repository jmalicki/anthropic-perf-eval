"""Count retiming cutoffs that have identical resource columns and implication neighbors."""

from collections import defaultdict
from dataclasses import dataclass

from ortools.sat.python import cp_model

from scripts.research.retiming_calendar import BucketCalendar
from scripts.research.retiming_thresholds import Threshold


@dataclass
class CountedCutoffs:
    counts: list[cp_model.IntVar]
    members: list[list[Threshold]]

    def expand(self, observation):
        """Choose one assignment of named cutoffs for each class count."""
        return {
            key
            for count, members in zip(self.counts, self.members, strict=True)
            for key in members[: observation.value(count)]
        }


def encode_counts(model: cp_model.CpModel, calendar: BucketCalendar) -> CountedCutoffs:
    keys = calendar.thresholds
    index = {key: i for i, key in enumerate(keys)}
    incoming = [set() for _ in keys]
    outgoing = [set() for _ in keys]
    for a, b in calendar.implications():
        i, j = index[a], index[b]
        outgoing[i].add(j)
        incoming[j].add(i)
    columns = [[] for _ in keys]
    for row, cap in enumerate(calendar.capacities):
        for key, coeff in cap.terms:
            columns[index[key]].append((row, coeff))

    classes = defaultdict(list)
    for i in range(len(keys)):
        signature = (frozenset(incoming[i]), frozenset(outgoing[i]), tuple(columns[i]))
        classes[signature].append(i)
    members = list(classes.values())
    class_of = {i: g for g, group in enumerate(members) for i in group}
    counts = [model.new_bool_var("") if len(group) == 1 else model.new_int_var(0, len(group), "") for group in members]
    rows = [[] for _ in calendar.capacities]
    for g, group in enumerate(members):
        representative = group[0]
        for row, coefficient in columns[representative]:
            rows[row].append((counts[g], coefficient))
        successors = sorted({class_of[j] for j in outgoing[representative]})
        if not successors:
            continue
        # Every source member implies every target member. Selecting even one
        # source therefore requires the whole target class to be selected.
        any_selected = counts[g]
        if len(group) > 1:
            any_selected = model.new_bool_var("")
            model.add(counts[g] == 0).only_enforce_if(~any_selected)
            model.add(counts[g] >= 1).only_enforce_if(any_selected)
        for j in successors:
            if len(members[j]) == 1:
                model.add_implication(any_selected, counts[j])
            else:
                model.add(counts[j] == len(members[j])).only_enforce_if(any_selected)
    for cap, terms in zip(calendar.capacities, rows, strict=True):
        model.add(
            cp_model.LinearExpr.weighted_sum([v for v, _ in terms], [w for _, w in terms]) <= cap.available
        ).with_name(f"pool_{cap.bucket}_{cap.resource}")
    return CountedCutoffs(counts, [[keys[i] for i in group] for group in members])
