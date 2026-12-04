"""Bound the arithmetic work in the last ticks of a native CP-SAT export."""

import argparse
from collections import Counter, defaultdict, deque
from hashlib import sha256
import json
from pathlib import Path
import sys

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "native-proof-strength"))
from endpoint import WEIGHT, objective_cap, read_model, require, tighten
from prefix import CAPACITY, task_list


def projection(proto, horizon, width, domain, ordinary, guarded, arms, tasks, translated=None, *, artifacts=None):
    begin = horizon - width
    n = len(proto.variables)
    model = cp_model.CpModel()
    thresholds, decisions = {}, {}
    candidate, issue_symbols = {}, {}
    bins, work = defaultdict(list), defaultdict(list)
    charge = Counter()
    for resource, _, lit in tasks:
        if lit is not None:
            charge[lit] += WEIGHT.get(resource, 0)
    balanced = {lit for lit in charge if lit >= 0 and charge[lit] == charge[~lit] and charge[lit] > 0}

    def ge(clock, tick):
        if tick <= domain[clock]:
            return True
        if tick > -domain[n + clock]:
            return False
        key = (clock, tick)
        if key not in thresholds:
            thresholds[key] = model.new_bool_var("")
            if translated is not None:
                prior, shift = translated
                candidate[thresholds[key].index] = int(prior[clock] - shift >= tick)
        return thresholds[key]

    def neg(t):
        return not t if isinstance(t, bool) else ~t

    def presence(lit):
        if lit is None:
            return True
        i = lit if lit >= 0 else ~lit
        if i not in decisions:
            decisions[i] = model.new_bool_var("")
            if translated is not None:
                candidate[decisions[i].index] = translated[0][i]
        return decisions[i] if lit >= 0 else ~decisions[i]

    def clause(*terms):
        if not any(t is True for t in terms):
            model.add_bool_or(t for t in terms if t is not False)

    for task, (resource, clock, lit) in enumerate(tasks):
        active = arms.get(lit, {})
        lo = max(begin, domain[clock], active.get(clock, domain[clock]))
        hi = min(horizon - 1, -domain[n + clock], -active.get(clock + n, domain[clock + n]))
        if lo > hi:
            continue
        guard = presence(lit)
        for tick in range(lo, hi + 1):
            terms = [ge(clock, tick), neg(ge(clock, tick + 1)), guard]
            issue = model.new_bool_var("")
            if artifacts is not None:
                issue_symbols[task, tick] = issue
            if translated is not None:
                prior, shift = translated
                active_now = lit is None or (prior[lit] if lit >= 0 else 1 - prior[~lit])
                candidate[issue.index] = int(active_now and prior[clock] - shift == tick)
            clause(issue, *(neg(t) for t in terms))
            for term in terms:
                clause(~issue, term)
            bins[resource, tick].append(issue)
            if resource in WEIGHT and (lit is None or (lit if lit >= 0 else ~lit) in balanced):
                work[tick].append(WEIGHT[resource] * issue)

    seen = set(thresholds)
    queue = deque(seen)
    while queue:
        clock, tick = queue.popleft()
        for lit, terms in [(None, ordinary.get(n + clock, ())), *guarded.get(n + clock, {}).items()]:
            for other, lag in terms:
                if not n <= other < 2 * n:
                    continue
                dst = other - n
                dest_tick = tick + lag
                if dest_tick < begin or dest_tick > horizon:
                    if dest_tick <= -domain[n + dst]:
                        continue
                consequence = ge(dst, dest_tick)
                clause(neg(ge(clock, tick)), neg(presence(lit)), consequence)
                if (dst, dest_tick) in thresholds and (dst, dest_tick) not in seen:
                    seen.add((dst, dest_tick))
                    queue.append((dst, dest_tick))
    by_clock = defaultdict(list)
    for (i, tick), term in thresholds.items():
        by_clock[i].append((tick, term))
    for rows in by_clock.values():
        rows.sort(key=lambda a: a[0])
        for (_, earlier), (_, later) in zip(rows, rows[1:]):
            clause(~later, earlier)
    for (resource, _), issues in bins.items():
        model.add(sum(issues) <= CAPACITY[resource])
    model.maximize(sum(term for terms in work.values() for term in terms))
    if artifacts is not None:
        artifacts.update(issues=issue_symbols, guards=decisions, thresholds=thresholds, bins=bins, work=work)
    return model, candidate


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--width", type=int, required=True)
    parser.add_argument("--horizon", type=int, default=882)
    parser.add_argument("--budget", type=float, default=2)
    opt = parser.parse_args()
    require(1 <= opt.width <= opt.horizon and opt.budget > 0, "invalid window or deterministic budget")
    raw = read_model(opt.source)
    proto = cp_model_pb2.CpModelProto.FromString(raw)
    objective_cap(proto, opt.horizon)
    _, _, domain, ordinary, guarded, arms = tighten(proto)
    tasks = task_list(proto)
    model, _ = projection(proto, opt.horizon, opt.width, domain, ordinary, guarded, arms, tasks)
    print(
        f"projected {len(model.proto.variables)} variables, {len(model.proto.constraints)} rows",
        file=sys.stderr,
        flush=True,
    )
    solver = cp_model.CpSolver()
    params = solver.parameters
    params.num_workers = 1
    params.random_seed = 0
    params.max_deterministic_time = opt.budget
    params.linearization_level = 2
    bounds = []
    solver.best_bound_callback = bounds.append
    status = solver.solve(model)
    print(
        json.dumps(
            dict(
                source_sha256=sha256(raw).hexdigest(),
                horizon=opt.horizon,
                width=opt.width,
                variables=len(model.proto.variables),
                constraints=len(model.proto.constraints),
                status=solver.status_name(status),
                witness=solver.objective_value if status in (cp_model.FEASIBLE, cp_model.OPTIMAL) else None,
                upper=bounds[-1] if bounds else None,
                deterministic_time=solver.response_proto.deterministic_time,
                deterministic_budget=opt.budget,
            )
        )
    )


if __name__ == "__main__":
    main()
