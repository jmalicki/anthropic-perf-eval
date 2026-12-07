"""Factor consumer precedence rows guarded by a complete implementation choice."""

from collections import defaultdict
from dataclasses import dataclass

from ortools.sat import cp_model_pb2

from ._model import load_model, snapshot

MAX = (1 << 63) - 1
MIN = -(1 << 63)


@dataclass(frozen=True)
class ReadinessGroup:
    guards: tuple[int, ...]
    producers: tuple[tuple[int, int], ...]
    readers: tuple[int, ...]
    rows: tuple[int, ...]

    @property
    def saving(self):
        return len(self.rows) - len(self.producers) - len(self.readers)


def _directed(row):
    if len(row.enforcement_literal) != 1 or not row.HasField("linear"):
        return None
    expr = row.linear
    if len(expr.vars) != 2 or len(expr.domain) != 2:
        return None
    first, second = expr.vars
    if min(first, second) < 0 or first == second:
        return None
    if tuple(expr.coeffs) == (1, -1):
        target, source = first, second
    elif tuple(expr.coeffs) == (-1, 1):
        target, source = second, first
    else:
        return None
    lo, hi = expr.domain
    if lo != MIN and hi == MAX:
        return target, source, lo
    if lo == MIN and hi not in (MIN, MAX):
        return source, target, -hi
    return None


def _discover(proto):
    # Index by guard first. A source model may have many unrelated clocks and
    # disjunctions; only the readers of each selected guard need inspection.
    by_guard = defaultdict(lambda: defaultdict(list))
    choices = []
    for idx, row in enumerate(proto.constraints):
        directed = _directed(row)
        if directed is not None:
            target, source, lag = directed
            by_guard[row.enforcement_literal[0]][target].append((source, lag, idx))
        if row.HasField("exactly_one") and not row.enforcement_literal:
            guards = tuple(row.exactly_one.literals)
            if len(guards) >= 2 and len(set(guards)) == len(guards):
                choices.append(guards)
    used = set()
    groups = []
    for guards in choices:
        covered = set(by_guard[guards[0]])
        for g in guards[1:]:
            covered.intersection_update(by_guard[g])
        classes = defaultdict(list)
        for target in sorted(covered):
            sides = [by_guard[g][target] for g in guards]
            if any(len(side) != 1 for side in sides):
                continue
            producers = tuple((s[0], s[1]) for (s,) in sides)
            indices = tuple(s[2] for (s,) in sides)
            if used.isdisjoint(indices):
                classes[producers].append((target, indices))
        for producers, members in classes.items():
            rows = tuple(index for _, indices in members for index in indices)
            group = ReadinessGroup(guards, producers, tuple(target for target, _ in members), rows)
            if group.saving > 0:
                groups.append(group)
                used.update(rows)
    return groups


def _row(name, lhs, rhs, lower, upper, guard=None):
    row = cp_model_pb2.ConstraintProto(name=name)
    row.linear.vars.extend((lhs, rhs))
    row.linear.coeffs.extend((1, -1))
    row.linear.domain.extend((lower, upper))
    if guard is not None:
        row.enforcement_literal.append(guard)
    return row


def factor_choice_readiness(source, *, equality=True):
    """Return a private proto and matched groups. All existing variable/interval indices survive.

    For the chosen guard k, the new time is its producer clock plus its lag.
    With equality=False an auxiliary can also be later if all readers allow it.
    Both variants have exactly the same feasible projection onto original variables.
    """
    proto = cp_model_pb2.CpModelProto.FromString(snapshot(source))
    groups = _discover(proto)
    if not groups:
        return proto, ()
    # Precomputed permutations of the source variables need not act on the
    # auxiliary variables. CP-SAT can recompute symmetry on the new proto.
    proto.ClearField("symmetry")
    hints = dict(zip(proto.solution_hint.vars, proto.solution_hint.values, strict=True))
    for group in groups:
        bounds = [
            (proto.variables[p].domain[0] + lag, proto.variables[p].domain[-1] + lag) for p, lag in group.producers
        ]
        lower, upper = min(a for a, _ in bounds), max(b for _, b in bounds)
        if lower <= MIN or upper >= MAX:
            raise ValueError("ready-time domain exceeds finite int64 bounds")
        ready = len(proto.variables)
        proto.variables.add(name=f"choice_readiness_{ready}", domain=(lower, upper))
        replacements = []
        active_hints = []
        for guard, (producer, lag) in zip(group.guards, group.producers, strict=True):
            replacements.append(_row("choice_producer", ready, producer, lag, lag if equality else MAX, guard))
            var = guard if guard >= 0 else -guard - 1
            value = hints.get(var)
            if value == int(guard >= 0) and producer in hints:
                active_hints.append(hints[producer] + lag)
        if len(active_hints) == 1 and lower <= active_hints[0] <= upper:
            proto.solution_hint.vars.append(ready)
            proto.solution_hint.values.append(active_hints[0])
        replacements.extend(_row("choice_reader", reader, ready, 0, MAX) for reader in group.readers)
        # Empty ConstraintProto is a no-op. Reuse only slots formerly holding
        # linear rows. This preserves interval references and user-side row IDs.
        for pos, idx in enumerate(group.rows):
            row = proto.constraints[idx]
            row.Clear()
            if pos < len(replacements):
                row.CopyFrom(replacements[pos])
    error = load_model(proto).validate()
    if error:
        raise ValueError(f"invalid factored model: {error}")
    return proto, tuple(groups)
