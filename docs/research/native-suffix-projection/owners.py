"""Derive a lower bound on final-store activity in a native cutoff model."""

import argparse
from collections import Counter, defaultdict, deque
import hashlib
import json
from pathlib import Path
import subprocess
import sys

from ortools.sat import cp_model_pb2

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "native-proof-strength"))
from drain import PROBE_CAPACITY, PROBE_WEIGHTS, active_bounds, complement_rules, flow_issues
from endpoint import (
    CAPACITY,
    WEIGHT,
    WEIGHTED_CAPACITY,
    close_bounds,
    max_credit,
    objective_cap,
    read_model,
    require,
    resource_issues,
    tighten,
)


def paths(issues, stores, ordinary, guarded, begin, width):
    """Positive-lag paths, with an optional first arc guarded by the issue presence."""
    owners = defaultdict(dict)
    for store in stores:
        if store.deadline <= begin:
            continue
        distance = {store.start: 0}
        queue = deque(distance)
        while queue:
            target = queue.popleft()
            for source, lag in ordinary.get(target, ()):
                if lag >= 0:
                    d = min(width, distance[target] + lag)
                    if distance.get(source, -1) < d:
                        distance[source] = d
                        queue.append(source)
        conditional = {}
        for target, tail in distance.items():
            for lit, arcs in guarded.get(target, {}).items():
                for source, lag in arcs:
                    if lag >= 0:
                        key = (lit, source)
                        conditional[key] = max(conditional.get(key, -1), min(width, tail + lag))
        for issue in issues:
            delay = max(distance.get(issue.start, -1), conditional.get((issue.guard, issue.start), -1))
            if delay > 0:
                owners[issue.interval][store.start] = delay
    return owners


def exclude_global(proto, clock, begin, horizon, domain, ordinary, guarded, pairs, issues):
    assumed = domain.copy()
    assumed[clock] = max(assumed[clock], begin)
    closed = close_bounds(assumed, ordinary, pairs)
    n = len(proto.variables)
    conditional = defaultdict(dict)
    for t, arms in guarded.items():
        for guard, arcs in arms.items():
            conditional[guard][t] = max(closed[src] + lag for src, lag in arcs)
    buckets = defaultdict(Counter)
    for issue in issues:
        lo, hi = active_bounds(issue, closed, conditional, n)
        if lo <= hi < horizon and lo >= begin:
            _, res, _, guard = issue
            buckets[min(lo, horizon)][guard] += PROBE_WEIGHTS[res]
    charge = Counter()
    for t in range(horizon, begin - 1, -1):
        charge.update(buckets[t])
        literals = {i if i >= 0 else ~i for i in charge if i is not None}
        required = charge[None] + sum(min(charge[i], charge[~i]) for i in literals)
        capacity = (horizon - t) * PROBE_CAPACITY
        if required > capacity:
            return dict(
                variable=proto.variables[clock].name,
                assumed_release=begin,
                interval=[t, horizon],
                required=required,
                capacity=capacity,
            )
    raise ValueError(f"unable to exclude {proto.variables[clock].name} at or after {begin}")


def derive(raw, horizon, width):
    require(4 <= width <= horizon - 3, "need nonoverlapping windows")
    proto = cp_model_pb2.CpModelProto.FromString(raw)
    objective_cap(proto, horizon)
    _, _, domain, ordinary, guarded, arms = tighten(proto)
    issues = resource_issues(proto, domain, arms)
    stores = [i for i in issues if i.resource == "cumul_store"]
    require(
        len(set(i.start for i in stores)) == len(stores)
        and all(i.guard is None and 0 <= i.release <= i.deadline < horizon for i in stores),
        "need mandatory distinct stores in horizon",
    )
    arithmetic = [i for i in issues if i.resource in WEIGHT]
    charge = Counter()
    for i in arithmetic:
        if i.guard is not None:
            charge[i.guard] += WEIGHT[i.resource]
    balanced = {lit for lit in charge if lit >= 0 and charge[lit] > 0 and charge[lit] == charge[~lit]}
    core = [i for i in arithmetic if i.guard is None or (i.guard if i.guard >= 0 else ~i.guard) in balanced]
    required = sum(WEIGHT[i.resource] for i in core if i.guard is None or i.guard >= 0)
    require(all(0 <= i.release <= i.deadline < horizon for i in core), "need bounded core issues")
    begin = horizon - width
    eligible = [i for i in core if i.deadline >= begin]
    owners = paths(eligible, stores, ordinary, guarded, begin, width)
    unowned = {i.start for i in eligible if not owners[i.interval]}
    probe = [(i.interval, i.resource, i.start, i.guard) for i in arithmetic] + flow_issues(proto)
    require(len({row[0] for row in probe}) == len(probe), "expected distinct charged intervals")
    pairs = complement_rules(guarded)
    exclusions = [
        exclude_global(proto, c, begin, horizon, domain, ordinary, guarded, pairs, probe) for c in sorted(unowned)
    ]
    remaining = [i for i in eligible if i.start not in unowned]
    require(all(len(owners[i.interval]) == 1 for i in remaining), "need unique proved owner per charged issue")
    by_start = {i.start: i for i in stores}
    credits = {}
    for tick in range(begin + 1, horizon):
        rows = defaultdict(Counter)
        for i in remaining:
            ((owner, lag),) = owners[i.interval].items()
            s = by_start[owner]
            if s.release <= tick <= s.deadline and max(i.release, begin) <= tick - lag:
                rows[owner][i.guard] += WEIGHT[i.resource]
        credits[tick] = {o: max_credit(row, balanced) for o, row in rows.items()}
    prefix = subprocess.run(
        [
            sys.executable,
            str(Path(__file__).resolve().parents[1] / "native-proof-strength/prefix.py"),
            "-",
            "--horizon",
            str(horizon),
            "--width",
            "3",
            "--deterministic-time",
            "3",
        ],
        input=raw,
        stdout=subprocess.PIPE,
        check=True,
    )
    head = json.loads(prefix.stdout.splitlines()[-1])
    require(
        head["source_sha256"] == hashlib.sha256(raw).hexdigest() and head["width"] == 3 and head["status"] == "OPTIMAL",
        "launch certificate mismatch",
    )
    needed = required - head["upper"] - (horizon - width - 3) * WEIGHTED_CAPACITY
    upper_without_final = sum(
        sum(sorted(values.values(), reverse=True)[: CAPACITY["cumul_store"]])
        for t, values in credits.items()
        if t < horizon - 1
    )
    final_owners = sorted(credits[horizon - 1])
    report = dict(
        source_sha256=head["source_sha256"],
        horizon=horizon,
        width=width,
        compulsory=required,
        eligible=len(eligible),
        owned=len(remaining),
        exclusions=exclusions,
        head_upper=head["upper"],
        minimum_drain_work=needed,
        owner_credit_histograms={t: dict(Counter(by_owner.values())) for t, by_owner in credits.items()},
        upper_if_no_final_owner=upper_without_final,
        final_owner_clocks=[proto.variables[i].name for i in final_owners],
    )
    return report, proto, credits


def add_final_store_cut(proto, report, owners):
    require(report["minimum_drain_work"] > report["upper_if_no_final_owner"], "no positive cut")
    last = report["horizon"] - 1
    literals = []
    for owner in owners:
        literal = len(proto.variables)
        proto.variables.add(name=f"suffix_final_{owner}").domain.extend([0, 1])
        for guard, bounds in [(literal, [last, last]), (~literal, [-(1 << 63), last - 1])]:
            row = proto.constraints.add()
            row.enforcement_literal.append(guard)
            row.linear.vars.append(owner)
            row.linear.coeffs.append(1)
            row.linear.domain.extend(bounds)
        literals.append(literal)
    proto.constraints.add(name="mandatory_final_store_owner").bool_or.literals.extend(literals)


def add_credit_cut(proto, credits, minimum):
    """Reify the exact store tick before applying the verified per-owner credits."""
    from math import gcd

    terms = []
    divisor = 0
    for tick, row in sorted(credits.items()):
        for owner, credit in sorted(row.items()):
            if credit <= 0:
                continue
            literal = len(proto.variables)
            proto.variables.add(name=f"suffix_store_{tick}_{owner}").domain.extend([0, 1])
            for guard, domain in ((literal, [tick, tick]), (~literal, [-(1 << 63), tick - 1, tick + 1, (1 << 63) - 1])):
                channel = proto.constraints.add()
                channel.enforcement_literal.append(guard)
                channel.linear.vars.append(owner)
                channel.linear.coeffs.append(1)
                channel.linear.domain.extend(domain)
            terms.append((literal, credit))
            divisor = gcd(divisor, credit)
    require(divisor > 0, "expected nonzero store credits")
    row = proto.constraints.add(name="minimum_suffix_store_credit").linear
    row.vars.extend(lit for lit, _ in terms)
    row.coeffs.extend(credit // divisor for _, credit in terms)
    row.domain.extend([-(-minimum // divisor), (1 << 63) - 1])


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("--horizon", type=int, default=882)
    p.add_argument("--width", type=int, default=4)
    p.add_argument("--write-model", type=Path)
    p.add_argument("--credit-row", action="store_true", help="emit the full conditional credit inequality")
    opt = p.parse_args()
    report, proto, credits = derive(read_model(opt.source), opt.horizon, opt.width)
    if opt.write_model:
        if opt.credit_row:
            add_credit_cut(proto, credits, report["minimum_drain_work"])
        else:
            add_final_store_cut(proto, report, sorted(credits[opt.horizon - 1]))
        data = proto.SerializeToString(deterministic=True)
        with opt.write_model.open("xb") as stream:
            stream.write(data)
        report["cut_model_sha256"] = hashlib.sha256(data).hexdigest()
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
