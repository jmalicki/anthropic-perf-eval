"""Check a native CP-SAT endpoint capacity bound without solving the model."""

import argparse
from collections import Counter, defaultdict, deque
from dataclasses import dataclass
import gzip
import hashlib
import json
import sys
from pathlib import Path

from ortools.sat import cp_model_pb2

CAPACITY = {"cumul_alu": 12, "cumul_valu": 6, "cumul_store": 2}
WEIGHT = {"cumul_alu": 1, "cumul_valu": 8}
WEIGHTED_CAPACITY = sum(WEIGHT[name] * CAPACITY[name] for name in WEIGHT)


@dataclass(frozen=True)
class Issue:
    interval: int
    resource: str
    start: int
    guard: int | None
    release: int
    deadline: int


def require(condition, explanation):
    if not condition:
        raise ValueError(explanation)


def read_model(path):
    """Read the raw proto once. A dash accepts uncompressed bytes on stdin."""
    if path == Path("-"):
        return sys.stdin.buffer.read()
    raw = path.read_bytes()
    return gzip.decompress(raw) if path.suffix == ".gz" else raw


def objective_cap(model, horizon):
    obj = model.objective
    require(
        len(obj.vars) == 1 and list(obj.coeffs) == [1] and obj.scaling_factor == 1 and obj.offset == 0,
        "expected the unscaled positive makespan objective",
    )
    clock = obj.vars[0]
    require(
        0 <= clock < len(model.variables) and model.variables[clock].name == "makespan",
        "makespan objective does not name a valid clock",
    )
    cap = model.constraints.add()
    cap.name = f"endpoint_target_makespan_at_most_{horizon}"
    cap.linear.vars.append(clock)
    cap.linear.coeffs.append(1)
    cap.linear.domain.extend([-(1 << 63), horizon])
    return clock


def boolean_index(model, literal):
    index = literal if literal >= 0 else ~literal
    require(
        0 <= index < len(model.variables) and all(value in (0, 1) for value in model.variables[index].domain),
        f"presence or precedence literal {literal} does not refer to a Boolean",
    )
    return index


def signed_precedences(model):
    """Use only unconditional and one-literal difference implications."""
    n = len(model.variables)
    for variable in model.variables:
        domain = list(variable.domain)
        require(
            bool(domain) and len(domain) % 2 == 0 and all(a <= b for a, b in zip(domain, domain[1:])),
            "expected nonempty, ordered integer variable domains",
        )
    base = [v.domain[0] for v in model.variables] + [-v.domain[-1] for v in model.variables]
    direct = base.copy()
    ordinary = defaultdict(set)
    guarded = defaultdict(lambda: defaultdict(set))

    def difference(target, source, distance, literal):
        if not (0 <= target < n and 0 <= source < n):
            return
        for to, origin in ((target, source), (n + source, n + target)):
            if literal is None:
                ordinary[to].add((origin, distance))
            else:
                boolean_index(model, literal)
                guarded[to][literal].add((origin, distance))

    for constraint in model.constraints:
        guards = constraint.enforcement_literal
        if len(guards) > 1:
            continue
        literal = guards[0] if guards else None
        if constraint.HasField("linear"):
            row = constraint.linear
            terms = list(zip(row.vars, row.coeffs, strict=True))
            if not row.domain:
                continue
            low, high = row.domain[0], row.domain[-1]
            if literal is None and len(terms) == 1 and terms[0][1] == 1 and 0 <= terms[0][0] < n:
                x = terms[0][0]
                direct[x] = max(direct[x], low)
                direct[n + x] = max(direct[n + x], -high)
            if len(terms) == 2 and sorted(weight for _, weight in terms) == [-1, 1]:
                x = next(v for v, weight in terms if weight == 1)
                y = next(v for v, weight in terms if weight == -1)
                # Discard infinite and very weak sides. Using only the domain
                # hull for a sparse linear domain is also a relaxation.
                if low > -(1 << 50):
                    difference(x, y, low, literal)
                if high < (1 << 50):
                    difference(y, x, -high, literal)
        elif constraint.HasField("lin_max") and literal is None:
            row = constraint.lin_max
            target = row.target
            if len(target.vars) != 1 or list(target.coeffs) != [1]:
                continue
            for expr in row.exprs:
                if len(expr.vars) == 1 and list(expr.coeffs) == [1]:
                    difference(target.vars[0], expr.vars[0], expr.offset - target.offset, None)
    return base, direct, ordinary, guarded


def close_bounds(bounds, ordinary, complements, *, max_updates=None):
    """Extend lower bounds on both x and -x, taking the weaker Boolean arm."""
    n = len(bounds) // 2
    successors = defaultdict(set)
    for target, terms in ordinary.items():
        for source, _ in terms:
            successors[source].add(target)
    for target, pairs in complements.items():
        for positive, negative in pairs:
            for source, _ in positive | negative:
                successors[source].add(target)
    queued = ordinary.keys() | complements.keys()
    pending = deque(queued)
    updates = 0
    while pending:
        target = pending.popleft()
        queued.remove(target)
        strongest = max(
            (bounds[source] + lag for source, lag in ordinary.get(target, ())),
            default=bounds[target],
        )
        for positive, negative in complements.get(target, ()):
            yes = max(bounds[source] + lag for source, lag in positive)
            no = max(bounds[source] + lag for source, lag in negative)
            strongest = max(strongest, min(yes, no))
        if strongest <= bounds[target]:
            continue
        opposite = target + n if target < n else target - n
        require(strongest <= -bounds[opposite], f"empty variable hull during closure at index {target % n}")
        updates += 1
        if max_updates is not None and updates > max_updates:
            raise ValueError("date propagation exceeded the update limit")
        bounds[target] = strongest
        for next_target in successors[target] - queued:
            pending.append(next_target)
            queued.add(next_target)
    return bounds


def tighten(model, *, max_updates=None):
    base, direct, ordinary, guarded = signed_precedences(model)
    n = len(model.variables)
    require(all(direct[i] <= -direct[n + i] for i in range(n)), "empty direct variable hull")
    ordinary_bounds = close_bounds(direct, ordinary, {}, max_updates=max_updates)
    pairs = {
        target: [(terms, arms[~lit]) for lit, terms in arms.items() if lit >= 0 and ~lit in arms]
        for target, arms in guarded.items()
    }
    pairs = {target: items for target, items in pairs.items() if items}
    bounds = close_bounds(ordinary_bounds.copy(), ordinary, pairs, max_updates=max_updates)
    conditional = defaultdict(dict)
    for target, arms in guarded.items():
        for lit, terms in arms.items():
            conditional[lit][target] = max(bounds[source] + lag for source, lag in terms)
    return base, ordinary_bounds, bounds, ordinary, guarded, conditional


def resource_issues(model, bounds, conditional):
    n = len(model.variables)
    present = set()
    intervals = set()
    issues = []
    for constraint in model.constraints:
        name = constraint.name
        if name not in CAPACITY:
            continue
        require(
            name not in present and constraint.HasField("cumulative") and not constraint.enforcement_literal,
            f"{name} is not a unique unconditional cumulative",
        )
        present.add(name)
        cumulative = constraint.cumulative
        cap = cumulative.capacity
        require(not cap.vars and not cap.coeffs and cap.offset == CAPACITY[name], f"incorrect {name} capacity")
        for index, demand in zip(cumulative.intervals, cumulative.demands, strict=True):
            require(0 <= index < len(model.constraints) and index not in intervals, "invalid or repeated interval")
            intervals.add(index)
            require(not demand.vars and not demand.coeffs and demand.offset == 1, "expected a unit demand")
            row = model.constraints[index]
            require(row.HasField("interval") and len(row.enforcement_literal) <= 1, "unsupported interval presence")
            guard = row.enforcement_literal[0] if row.enforcement_literal else None
            if guard is not None:
                boolean_index(model, guard)
            start, end, size = row.interval.start, row.interval.end, row.interval.size
            require(
                len(start.vars) == 1
                and list(start.coeffs) == [1]
                and start.offset == 0
                and list(end.vars) == list(start.vars)
                and list(end.coeffs) == [1]
                and end.offset == 1
                and not size.vars
                and not size.coeffs
                and size.offset == 1,
                "expected a unit interval with end equal to start plus one",
            )
            clock = start.vars[0]
            require(0 <= clock < n, "invalid interval clock reference")
            arm = conditional.get(guard, {})
            release = max(bounds[clock], arm.get(clock, bounds[clock]))
            deadline = -max(bounds[n + clock], arm.get(n + clock, bounds[n + clock]))
            issues.append(Issue(index, name, clock, guard, release, deadline))
    require(present == CAPACITY.keys(), "missing an arithmetic or store cumulative")
    return issues


def max_credit(credits, switches):
    return credits[None] + sum(max(credits[lit], credits[~lit]) for lit in switches)


def suffix_owners(late, stores, ordinary, guarded, horizon):
    """Find positive-lag paths to a mandatory store at the final clock."""
    owners = defaultdict(list)
    for store in stores:
        if store.deadline < horizon - 1:
            continue
        delay = {store.start: 0}
        queue = deque([store.start])
        while queue:
            target = queue.popleft()
            for source, lag in ordinary.get(target, ()):
                if not 0 <= lag <= 10:
                    continue
                lower = min(1, delay[target] + lag)
                if lower > delay.get(source, -1):
                    delay[source] = lower
                    queue.append(source)
        conditional_heads = {
            (guard, source)
            for target, distance in delay.items()
            for guard, terms in guarded.get(target, {}).items()
            for source, lag in terms
            if 0 <= lag <= 10 and distance + lag > 0
        }
        for issue in late:
            if delay.get(issue.start, -1) > 0 or (issue.guard, issue.start) in conditional_heads:
                owners[issue.interval].append(store.start)
    return owners


def capacity_bound(model, horizon, bounds, ordinary, guarded, conditional):
    issues = resource_issues(model, bounds, conditional)
    stores = [issue for issue in issues if issue.resource == "cumul_store"]
    require(
        bool(stores)
        and len({issue.start for issue in stores}) == len(stores)
        and all(issue.guard is None and 0 <= issue.release <= issue.deadline < horizon for issue in stores),
        "store clocks must be mandatory, distinct, and directly bounded within the horizon",
    )
    arithmetic = [issue for issue in issues if issue.resource in WEIGHT]
    charge = Counter()
    for issue in arithmetic:
        if issue.guard is not None:
            charge[issue.guard] += WEIGHT[issue.resource]
    switches = {lit for lit in charge if lit >= 0 and charge[lit] > 0 and charge[lit] == charge[~lit]}
    core = [issue for issue in arithmetic if issue.guard is None or boolean_index(model, issue.guard) in switches]
    require(
        bool(core) and all(0 <= issue.release <= issue.deadline <= horizon - 2 for issue in core),
        "the endpoint argument needs every core issue directly bounded in [0, horizon-2]",
    )
    required = sum(WEIGHT[issue.resource] for issue in core if issue.guard is None or issue.guard >= 0)
    first = Counter()
    for issue in core:
        if issue.release == 0:
            first[issue.guard] += WEIGHT[issue.resource]
    first_upper = min(WEIGHTED_CAPACITY, max_credit(first, switches))

    late = [issue for issue in core if issue.deadline == horizon - 2]
    owners = suffix_owners(late, stores, ordinary, guarded, horizon)
    require(
        all(len(owners[issue.interval]) == 1 for issue in late),
        "each eligible penultimate issue needs exactly one proved mandatory store owner",
    )
    by_store = defaultdict(Counter)
    for issue in late:
        (source,) = owners[issue.interval]
        by_store[source][issue.guard] += WEIGHT[issue.resource]
    store_credits = sorted((max_credit(credits, switches) for credits in by_store.values()), reverse=True)
    penultimate = min(WEIGHTED_CAPACITY, sum(store_credits[: CAPACITY["cumul_store"]]))
    usable = first_upper + WEIGHTED_CAPACITY * (horizon - 3) + penultimate
    return {
        "potential_core_intervals": len(core),
        "balanced_boolean_switches": len(switches),
        "required_arithmetic_lanes": required,
        "weighted_lanes_per_tick": WEIGHTED_CAPACITY,
        "tick_zero_upper": first_upper,
        "penultimate_candidate_intervals": len(late),
        "mandatory_store_intervals": len(stores),
        "distinct_proved_store_owners": len(by_store),
        "store_credit_histogram": dict(sorted(Counter(store_credits).items())),
        "penultimate_tick_upper": penultimate,
        "final_tick_upper": 0,
        "arithmetic_capacity_upper": usable,
        "deficit": required - usable,
        "infeasibility_proved": required > usable,
    }


def change_summary(before, after):
    def summarize(old, new):
        increases = [b - a for a, b in zip(old, new, strict=True) if b > a]
        return dict(
            changed=len(increases), total_tightening=sum(increases), largest_tightening=max(increases, default=0)
        )

    n = len(before) // 2
    return {
        "lower": summarize(before[:n], after[:n]),
        "upper": summarize(before[n:], after[n:]),
    }


def write_domain_model(path, model, bounds):
    n = len(model.variables)
    for i, variable in enumerate(model.variables):
        original = list(variable.domain)
        narrowed = []
        for start, end in zip(original[::2], original[1::2], strict=True):
            lo, hi = max(start, bounds[i]), min(end, -bounds[n + i])
            if lo <= hi:
                narrowed.extend([lo, hi])
        require(bool(narrowed), f"empty domain after clipping variable {i}")
        del variable.domain[:]
        variable.domain.extend(narrowed)
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "xb") as output:
        output.write(model.SerializeToString())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", type=Path, help="raw or gzip-compressed CpModelProto")
    parser.add_argument("--horizon", type=int, required=True, help="inclusive makespan cap")
    parser.add_argument("--write-domains", type=Path, help="write the capped, domain-strengthened model to a new path")
    args = parser.parse_args()
    require(args.horizon >= 3, "horizon must be at least three clocks")
    require(args.write_domains is None or not args.write_domains.exists(), "domain output path already exists")
    raw = read_model(args.model)
    digest = hashlib.sha256(raw).hexdigest()
    model = cp_model_pb2.CpModelProto.FromString(raw)
    clock = objective_cap(model, args.horizon)
    base, ordinary_bounds, bounds, ordinary, guarded, conditional = tighten(model)
    n = len(model.variables)
    require(-bounds[n + clock] <= args.horizon, "makespan cap was not enforced")
    report = {
        "source_sha256": digest,
        "horizon": args.horizon,
        "variables": n,
        "input_constraints": len(model.constraints) - 1,
        "makespan_hull": [bounds[clock], -bounds[n + clock]],
        "bounds": {
            "ordinary_vs_source": change_summary(base, ordinary_bounds),
            "complementary_vs_ordinary": change_summary(ordinary_bounds, bounds),
            "closed_vs_source": change_summary(base, bounds),
        },
        **capacity_bound(model, args.horizon, bounds, ordinary, guarded, conditional),
    }
    if args.write_domains is not None:
        write_domain_model(args.write_domains, model, bounds)
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
