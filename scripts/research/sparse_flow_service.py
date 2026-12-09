"""Screen native FLOW alternatives and prove complete partitions with sparse graph updates."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict, deque
from dataclasses import dataclass
from hashlib import sha256
import heapq
import json
from pathlib import Path


MIN, MAX = -(1 << 63), (1 << 63) - 1


class Exhausted(Exception):
    pass


@dataclass
class Work:
    limit: int
    counts: dict
    total: int = 0

    def charge(self, kind, amount):
        if self.total + amount > self.limit:
            raise Exhausted
        self.total += amount
        self.counts[kind] = self.counts.get(kind, 0) + amount


def var(literal):
    return literal if literal >= 0 else ~literal


def truth(literal, fixed):
    value = fixed.get(var(literal))
    return None if value is None else value == int(literal >= 0)


def active(guards, fixed):
    return all(truth(g, fixed) is True for g in guards)


def inferred(clause, fixed, work):
    guards, positive, literals = clause
    work.charge("clauses", 1 + len(guards) + len(literals))
    if not active(guards, fixed):
        return ()
    if not positive:
        return literals
    remaining = tuple(lit for lit in literals if truth(lit, fixed) is not False)
    if not remaining:
        raise ValueError("the arm has contradictory presence clauses")
    return remaining if len(remaining) == 1 else ()


def assume(fixed, literals):
    for literal in literals:
        j, value = var(literal), int(literal >= 0)
        before = fixed.get(j)
        if before is None:
            fixed[j] = value
            yield j
        elif before != value:
            raise ValueError("the arm has contradictory Boolean facts")


def closure(seed, fixed, clauses, clause_index, work):
    todo = deque(seed)
    while todo:
        j = todo.popleft()
        for i in clause_index.get(j, ()):
            todo.extend(assume(fixed, inferred(clauses[i], fixed, work)))


def affine(parts, fixed):
    terms = defaultdict(int)
    offset = 0
    for expr, sign in parts:
        offset += getattr(expr, "offset", 0) * sign
        for v, coeff in zip(expr.vars, expr.coeffs, strict=True):
            if v in fixed:
                offset += coeff * fixed[v] * sign
            else:
                terms[v] += coeff * sign
    return tuple((v, c) for v, c in terms.items() if c), offset


def difference(rule, facts, zero):
    guards, terms, bias, lo, hi = rule
    if not active(guards, facts):
        return ()
    before = after = zero
    for v, coeff in terms:
        if v in facts:
            bias += coeff * facts[v]
        elif coeff == 1 and after == zero:
            after = v
        elif coeff == -1 and before == zero:
            before = v
        else:
            return ()
    if before == after:
        return ()
    result = []
    if lo != MIN:
        result.append((before, after, lo - bias))
    if hi != MAX:
        result.append((after, before, bias - hi))
    return result


def cumulative(model, row, work):
    c = row.cumulative
    if row.enforcement_literal or c.capacity.vars or c.capacity.offset != 1:
        raise ValueError("expected unconditional unit-capacity FLOW")
    work.charge("intervals", len(c.intervals))
    if any(d.vars or d.offset < 0 for d in c.demands):
        raise ValueError("FLOW demand must be nonnegative and fixed")
    jobs = {}
    for i, demand in zip(c.intervals, c.demands, strict=True):
        if demand.offset != 1:
            continue
        row = model.constraints[i]
        job = row.interval
        if (
            len(job.start.vars) == 1
            and list(job.start.coeffs) == [1]
            and job.start.offset == 0
            and not job.size.vars
            and job.size.offset == 1
            and job.end.vars == job.start.vars
            and list(job.end.coeffs) == [1]
            and job.end.offset == 1
        ):
            jobs[i] = (job.start.vars[0], tuple(row.enforcement_literal))
    return tuple(jobs.values())


@dataclass
class Inputs:
    fixed: dict
    n: int
    end: int
    clauses: list
    watches: dict
    rules: list
    rule_index: dict
    jobs: tuple
    job_index: dict
    graph: list
    reverse: list
    lower: list
    upper: list
    groups: list


def prepare(model, work):
    n = len(model.variables)
    work.charge("domains", n)
    lower = [v.domain[0] for v in model.variables]
    upper = [v.domain[-1] for v in model.variables]
    fixed = {i: lo for i, (lo, hi) in enumerate(zip(lower, upper, strict=True)) if lo == hi}
    boolean = {i for i, (lo, hi) in enumerate(zip(lower, upper, strict=True)) if (lo, hi) == (0, 1)}
    end = next(i for i, v in enumerate(model.variables) if v.name == "makespan")
    clauses, rules, groups, jobs = [], [], [], ()
    for row in model.constraints:
        work.charge("source_rows", 1)
        guards = tuple(row.enforcement_literal)
        if row.HasField("bool_or") or row.HasField("bool_and"):
            positive = row.HasField("bool_or")
            clauses.append((guards, positive, tuple((row.bool_or if positive else row.bool_and).literals)))
        elif row.HasField("exactly_one") and row.name.startswith("alt_one_") and not guards:
            group = tuple(row.exactly_one.literals)
            if len({var(k) for k in group}) != len(group) or any(
                not 0 <= var(k) < n or lower[var(k)] < 0 or upper[var(k)] > 1 for k in group
            ):
                raise ValueError("alternative partition does not have distinct Boolean selectors")
            groups.append(group)
        elif row.HasField("cumulative") and row.name == "cumul_flow":
            if jobs:
                raise ValueError("more than one FLOW resource")
            jobs = cumulative(model, row, work)
        elif row.HasField("linear") or row.HasField("lin_max"):
            if row.HasField("linear"):
                row_parts = [(((row.linear, 1),), row.linear.domain[0], row.linear.domain[-1])]
            else:
                row_parts = [(((row.lin_max.target, 1), (arm, -1)), 0, MAX) for arm in row.lin_max.exprs]
            for parts, lo, hi in row_parts:
                work.charge("terms", sum(1 + len(expr.vars) for expr, _ in parts))
                terms, bias = affine(parts, fixed)
                immutable = [coeff for v, coeff in terms if v not in boolean]
                if sorted(immutable) in ([], [-1], [1], [-1, 1]):
                    rules.append((guards, terms, bias, lo, hi))
    watches = defaultdict(list)
    for i, (guards, _, literals) in enumerate(clauses):
        for j in {var(g) for g in (*guards, *literals)}:
            watches[j].append(i)
    for clause in clauses:
        closure(assume(fixed, inferred(clause, fixed, work)), fixed, clauses, watches, work)
    graph, reverse = ([[] for _ in range(n + 1)] for _ in range(2))

    def add(u, v, lag):
        graph[u].append((v, lag))
        reverse[v].append((u, lag))

    for i, (lo, hi) in enumerate(zip(lower, upper, strict=True)):
        add(n, i, fixed.get(i, lo))
        add(i, n, -fixed.get(i, hi))
    rule_index = defaultdict(list)
    for i, rule in enumerate(rules):
        guards, terms, *_ = rule
        dynamic = {var(g) for g in guards if var(g) not in fixed} | {v for v, _ in terms if v in boolean}
        for j in dynamic:
            rule_index[j].append(i)
        work.charge("normalized_rows", 1 + len(guards) + len(terms))
        for edge in difference(rule, fixed, n):
            add(*edge)
    job_index = defaultdict(list)
    for i, (_, guards) in enumerate(jobs):
        for j in {var(k) for k in guards if var(k) not in fixed}:
            job_index[j].append(i)
    return Inputs(
        fixed, n, end, clauses, watches, rules, rule_index, jobs, job_index, graph, reverse, lower, upper, groups
    )


def potentials(model, p, work):
    hints = dict(zip(model.solution_hint.vars, model.solution_hint.values, strict=True))
    potential = [hints.get(i, p.fixed.get(i, lo)) for i, lo in enumerate(p.lower)] + [0]
    # The hint only supplies a potential. Validate every edge independently;
    # a missing or infeasible hint supplies no bound and emits no certificate.
    for u, edges in enumerate(p.graph):
        work.charge("graph", 1 + len(edges))
        if any(potential[u] + lag > potential[v] for v, lag in edges):
            raise ValueError("source hints do not certify an unconditional reweighting potential")
    return potential


def baseline(graph, origin, potential, sign, work):
    best = {origin: 0}
    queue = [(0, origin)]
    while queue:
        distance, u = heapq.heappop(queue)
        work.charge("graph", 1)
        if best[u] != distance:
            continue
        edges = graph[u]
        work.charge("graph", len(edges))
        for v, lag in edges:
            d = distance + sign * (potential[v] - potential[u]) - lag
            if v not in best or d < best[v]:
                best[v] = d
                heapq.heappush(queue, (d, v))
    return {v: sign * (potential[v] - potential[origin]) - d for v, d in best.items()}


@dataclass
class Case:
    chosen: int
    edges: tuple
    jobs: tuple
    flow_presence: bool
    clock_candidates: bool


def screen(p, group, selected, work):
    facts = p.fixed.copy()
    literal_guard = tuple(k if k == selected else ~k for k in group)
    changed = list(assume(facts, literal_guard))
    closure(changed, facts, p.clauses, p.watches, work)
    touched = tuple(v for v in facts if v not in p.fixed)
    rules = {i for v in touched for i in p.rule_index.get(v, ())}
    edges = [(p.n, j, facts[j]) for j in touched] + [(j, p.n, -facts[j]) for j in touched]
    for i in sorted(rules):
        rule = p.rules[i]
        work.charge("case_rows", 1 + len(rule[0]) + len(rule[1]))
        edges.extend(difference(rule, facts, p.n))
    jobs = []
    guards_affected = {i for j in touched for i in p.job_index.get(j, ())}
    for i in sorted(guards_affected):
        clock, guards = p.jobs[i]
        work.charge("intervals", 1 + len(guards))
        if active(guards, facts):
            jobs.append(clock)
    return Case(selected, tuple(edges), tuple(jobs), bool(jobs), bool(rules))


def update(graph, base, edges, work):
    changed = {}
    extra = defaultdict(list)
    for u, v, lag in edges:
        extra[u].append((v, lag))
    pending = deque()
    queued = set()
    depth = {}

    def relax(u, v, lag):
        existing = changed.get(u, base.get(u))
        if existing is None:
            return
        value = existing + lag
        old = changed.get(v, base.get(v))
        if old is not None and old >= value:
            return
        depth[v] = depth.get(u, 0) + 1
        if depth[v] >= len(graph):
            raise ValueError("positive cycle in guarded clock differences")
        changed[v] = value
        if v not in queued:
            queued.add(v)
            pending.append(v)

    work.charge("delta", len(edges))
    for u, v, lag in edges:
        relax(u, v, lag)
    while pending:
        u = pending.popleft()
        queued.remove(u)
        work.charge("delta", 1 + len(graph[u]) + len(extra[u]))
        for v, lag in graph[u]:
            relax(u, v, lag)
        for v, lag in extra[u]:
            relax(u, v, lag)
    return changed


def service(windows, work):
    if not windows:
        return None
    windows.sort(reverse=True)
    tails = sorted({tail for _, tail in windows}, reverse=True)
    positions = {value: i for i, value in enumerate(tails)}
    size = 1 << (len(tails) - 1).bit_length()
    total = [0] * (2 * size)
    best = [None] * (2 * size)
    strongest = None
    # For unit capacity, the best threshold in the right subtree counts
    # every active job in its left sibling as well.
    for i, (release, tail) in enumerate(windows):
        j = size + positions[tail]
        total[j] += 1
        best[j] = tail + total[j] - 1
        work.charge("windows", 1 + size.bit_length())
        while j > 1:
            j //= 2
            a, b = 2 * j, 2 * j + 1
            total[j] = total[a] + total[b]
            choices = [best[a], None if best[b] is None else best[b] + total[a]]
            best[j] = max(v for v in choices if v is not None) if total[j] else None
        if i + 1 == len(windows) or windows[i + 1][0] != release:
            strongest = max(strongest if strongest is not None else MIN, release + best[1])
    return strongest


def analyze(model, work):
    p = prepare(model, work)
    cases = [[screen(p, g, k, work) for k in g] for g in p.groups]
    census = {
        "groups_screened": len(cases),
        "presence_groups": sum(any(c.flow_presence for c in group) for group in cases),
        "clock_candidate_groups": sum(any(c.clock_candidates for c in group) for group in cases),
    }
    potential = potentials(model, p, work)
    heads = baseline(p.graph, p.n, potential, 1, work)
    tails = baseline(p.reverse, p.end, potential, -1, work)
    always = Counter(clock for clock, guards in p.jobs if active(guards, p.fixed))
    common_jobs = sum(always.values())
    clock_set = {clock for clock, _ in p.jobs}
    common = [(heads[v], tails[v]) for v in always.elements() if v in heads and v in tails]
    common_service = service(common, work)
    path_floor = heads[p.end]
    bounds = []
    exhausted = False
    for group in cases:
        arm_results = []
        try:
            for case in group:
                dhead = update(p.graph, heads, case.edges, work)
                dtail = update(p.reverse, tails, [(v, u, lag) for u, v, lag in case.edges], work)
                changed = dhead.keys() | dtail.keys()
                clock_changes = sum(v in clock_set for v in changed)
                delta_clocks = Counter(case.jobs)
                delta_clocks.update({v: always[v] for v in changed if v in always})
                work.charge("intervals", sum(delta_clocks.values()))
                delta_windows = [
                    (dhead.get(v, heads.get(v)), dtail.get(v, tails.get(v))) for v in delta_clocks.elements()
                ]
                delta_windows = [(rel, tail) for rel, tail in delta_windows if rel is not None and tail is not None]
                delta_service = service(delta_windows, work)
                # If a candidate window keeps at least one old interval, its
                # old contribution cannot beat the common best window. Adding
                # or tightening k intervals raises a unit resource floor by
                # at most k. A window with only changed intervals is bounded
                # by their exact service calculation instead.
                upper = max(
                    (common_service + len(delta_windows)) if common_service is not None else MIN,
                    delta_service if delta_service is not None else MIN,
                )
                floor = None
                if upper > path_floor:
                    active_clocks = (*always.elements(), *case.jobs)
                    work.charge("intervals", len(active_clocks))
                    windows = [(dhead.get(v, heads.get(v)), dtail.get(v, tails.get(v))) for v in active_clocks]
                    floor = service([(r, t) for r, t in windows if r is not None and t is not None], work)
                arm_results.append(
                    {
                        "guard": case.chosen,
                        "path_floor": dhead.get(p.end, path_floor),
                        "floor": floor,
                        "window_upper": upper,
                        "clock_changes": clock_changes,
                        "present_clock_changes": sum(v in always or v in case.jobs for v in changed),
                        "flow_intervals": common_jobs + len(case.jobs),
                    }
                )
        except Exhausted:
            exhausted = True
            break
        bounds.append(arm_results)
    return {
        **census,
        "unconditional_path_floor": path_floor,
        "compulsory_baseline_service": common_service,
        "potential_flow_intervals": len(p.jobs),
        "always_present_flow_intervals": common_jobs,
        "complete": bounds,
        "exhausted": exhausted,
        "work": work.counts | {"total": work.total},
        "makespan": p.end,
    }


def append_bounds(model, report):
    if not report["complete"]:
        return 0
    base, end = report["unconditional_path_floor"], report["makespan"]
    inserted = 0
    for group in report["complete"]:
        for arm in group:
            if arm["floor"] is None or arm["floor"] <= base:
                continue
            row = model.constraints.add()
            row.name = "sparse_guarded_flow"
            row.enforcement_literal.append(arm["guard"])
            row.linear.vars.append(end)
            row.linear.coeffs.append(1)
            row.linear.domain.extend([arm["floor"], MAX])
            inserted += 1
        lower = min(arm["floor"] if arm["floor"] is not None else base for arm in group)
        if lower > base:
            row = model.constraints.add()
            row.name = "sparse_guarded_flow_floor"
            row.linear.vars.append(end)
            row.linear.coeffs.append(1)
            row.linear.domain.extend([lower, MAX])
            inserted += 1
    return inserted


def main():
    from ortools.sat import cp_model_pb2

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", type=Path)
    parser.add_argument("--work", type=int, default=4_000_000)
    parser.add_argument("--output-model", type=Path)
    args = parser.parse_args()
    if args.work <= 0:
        parser.error("--work must be positive")
    data = args.model.read_bytes()
    model = cp_model_pb2.CpModelProto.FromString(data)
    work = Work(args.work, {})
    try:
        report = analyze(model, work)
    except Exhausted:
        report = {"complete": [], "exhausted": True, "work": work.counts | {"total": work.total}}
    report["source_sha256"] = sha256(data).hexdigest()
    report["added_rows"] = append_bounds(model, report)
    if args.output_model:
        with args.output_model.open("xb") as stream:
            stream.write(model.SerializeToString() if report["added_rows"] else data)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
