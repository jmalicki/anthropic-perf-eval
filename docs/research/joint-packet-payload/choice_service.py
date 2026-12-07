"""Derive source service bounds by a complete partition of a native choice."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

from ortools.sat import cp_model_pb2

from floor import derive
from service import CAPACITY, read_model


def false(lit, known):
    return ~lit in known


def boolean_facts(source, selected, group):
    """Propagate valid Boolean units, using hulls for pure linear rows."""
    boolean = {i for i, v in enumerate(source.variables) if v.domain[0] in (0, 1) and v.domain[-1] in (0, 1)}
    known = {
        i if source.variables[i].domain[0] else ~i
        for i in boolean
        if source.variables[i].domain[0] == source.variables[i].domain[-1]
    }
    known.update(selected if lit == selected else ~lit for lit in group)

    clauses = []
    linear = []
    for r in source.constraints:
        guards = frozenset(r.enforcement_literal)
        if r.HasField("bool_and"):
            clauses.extend((guards, (i,)) for i in r.bool_and.literals)
        elif r.HasField("bool_or"):
            clauses.append((guards, tuple(r.bool_or.literals)))
        elif r.HasField("exactly_one") or r.HasField("at_most_one"):
            is_exact = r.HasField("exactly_one")
            lits = tuple(r.exactly_one.literals if is_exact else r.at_most_one.literals)
            if is_exact:
                clauses.append((guards, lits))
            if len(lits) <= 8:
                clauses.extend((guards, (~a, ~b)) for j, a in enumerate(lits) for b in lits[j + 1 :])
        elif (
            r.HasField("linear")
            and 1 <= len(r.linear.vars) <= 8
            and set(r.linear.vars) <= boolean
            and len(set(r.linear.vars)) == len(r.linear.vars)
            and all(r.linear.coeffs)
        ):
            lo, hi = r.linear.domain[0], r.linear.domain[-1]
            linear.append((guards, tuple(zip(r.linear.vars, r.linear.coeffs, strict=True)), lo, hi))

    while True:
        added = set()
        for guards, lits in clauses:
            if guards <= known:
                live = [g for g in lits if not false(g, known)]
                if not live:
                    raise ValueError("contradictory choice case")
                if len(live) == 1:
                    added.add(live[0])
        for guards, terms, low, high in linear:
            if not guards <= known:
                continue
            pending = [(i, w) for i, w in terms if i not in known and ~i not in known]
            paid = sum(w for i, w in terms if i in known)
            minimum = paid + sum(min(0, w) for _, w in pending)
            maximum = paid + sum(max(0, w) for _, w in pending)
            if minimum > high or maximum < low:
                raise ValueError("contradictory Boolean cost")
            for i, w in pending:
                others_min = minimum - min(0, w)
                others_max = maximum - max(0, w)
                if others_min > high or others_max < low:
                    added.add(i)
                elif others_min + w > high or others_max + w < low:
                    added.add(~i)
        if any(~i in known or ~i in added for i in added):
            raise ValueError("contradictory choice facts")
        if added <= known:
            return known
        known.update(added)


def choice_literals(source):
    (row,) = (c for c in source.constraints if c.name.startswith("alt_one_"))
    if row.enforcement_literal or not row.HasField("exactly_one"):
        raise ValueError("expected an unconditional implementation partition")
    group = tuple(row.exactly_one.literals)
    variables = {max(g, ~g) for g in group}
    if len(group) < 2 or len(group) != len(variables):
        raise ValueError("expected distinct arm variables")
    if any(i >= len(source.variables) or list(source.variables[i].domain) != [0, 1] for i in variables):
        raise ValueError("expected Boolean arm variables")
    return group


def specialize(raw, arm):
    """Keep every native row and add clock consequences for one existing arm."""
    source = cp_model_pb2.CpModelProto.FromString(raw)
    group = choice_literals(source)
    selected = group[arm]
    facts = boolean_facts(source, selected, group)
    derived = 0
    # Appending unconditional equivalents is sufficient for the clock
    # bound extractor. Every antecedent follows from the selected case.
    initial = tuple(source.constraints)
    for row in initial:
        if (
            row.enforcement_literal
            and set(row.enforcement_literal) <= facts
            and row.HasField("linear")
            and len(row.linear.vars) == 2
            and set(row.linear.coeffs) == {-1, 1}
        ):
            copy = source.constraints.add()
            copy.linear.CopyFrom(row.linear)
            derived += 1
    removed = 0
    for row in initial:
        if row.name not in CAPACITY:
            continue
        resource = row.cumulative
        kept = []
        for idx, demand in zip(resource.intervals, resource.demands, strict=True):
            task = source.constraints[idx]
            guards = set(task.enforcement_literal)
            if any(false(g, facts) for g in guards):
                removed += 1
                continue
            if guards <= facts:
                task.ClearField("enforcement_literal")
            kept.append((idx, demand.SerializeToString()))
        resource.ClearField("intervals")
        resource.ClearField("demands")
        for idx, raw_demand in kept:
            resource.intervals.append(idx)
            resource.demands.add().ParseFromString(raw_demand)
    for fact in sorted(facts, key=lambda bit: max(bit, ~bit)):
        constraint = source.constraints.add(name="case_presence_fact").linear
        constraint.vars.append(max(fact, ~fact))
        constraint.coeffs.append(1)
        constraint.domain.extend([int(fact >= 0)] * 2)
    return source.SerializeToString(), {
        "original_arm_literal": selected,
        "fixed_presence_facts": len(facts),
        "derived_clock_rows": derived,
        "inactive_resource_members": removed,
    }


def case_floors(raw, target, budget, *, width=3, drain=3):
    source = cp_model_pb2.CpModelProto.FromString(raw)
    group = choice_literals(source)
    cases = []
    for arm in range(len(group)):
        updated, proof = specialize(raw, arm)
        cases.append(proof | derive(updated, target, budget, width=width, drain=drain))
    return {
        "source_sha256": sha256(raw).hexdigest(),
        "horizon": target,
        "cases": cases,
        "excludes_horizon": all(a["excludes_horizon"] for a in cases),
    }


if __name__ == "__main__":
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("source", type=Path)
    args.add_argument("--target", type=int, required=True)
    args.add_argument("--budget", type=float, default=2)
    args.add_argument("--width", type=int, default=3)
    args.add_argument("--drain", type=int, default=3)
    p = args.parse_args()
    result = case_floors(read_model(p.source), p.target, p.budget, width=p.width, drain=p.drain)
    print(json.dumps(result, indent=2))
