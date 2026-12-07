"""Price optional issue intervals in the interior under any proved activating arm."""

from collections import defaultdict
from functools import lru_cache
from cpsat_lab.choice_windows import _arcs
from cpsat_lab.weighted_work import _row_implications


def opportunities(model, absolute, relative, end, tasks, width, drain):
    facts = defaultdict(set)
    for row in model.constraints:
        for u, v in _row_implications(row):
            facts[u].add(v)
        if row.HasField("bool_or") and len(row.enforcement_literal) == 1 and len(row.bool_or.literals) == 1:
            (u,) = row.enforcement_literal
            (v,) = row.bool_or.literals
            facts[u].add(v)
            facts[~v].add(~u)
        if (
            not row.enforcement_literal
            and row.HasField("linear")
            and len(row.linear.vars) == 2
            and sorted(row.linear.coeffs) == [-1, 1]
        ):
            a, b = row.linear.vars
            if all(list(model.variables[v].domain) == [0, 1] for v in (a, b)):
                if row.linear.coeffs[0] != 1:
                    a, b = b, a
                if row.linear.domain[-1] <= 0:
                    facts[a].add(b)
                    facts[~b].add(~a)
                if row.linear.domain[0] >= 0:
                    facts[b].add(a)
                    facts[~a].add(~b)
    incoming = defaultdict(list)
    outgoing = defaultdict(list)
    for guards, edges in _arcs(model).items():
        for u, v, d in edges:
            if d < 0:
                continue
            incoming[v].append((guards, u, d))
            outgoing[u].append((guards, v, d))
    high = model.variables[end].domain[-1]
    n = len(model.variables)
    arm_literals = {
        g
        for row in model.constraints
        if row.HasField("exactly_one") and not row.enforcement_literal
        for g in row.exactly_one.literals
    }
    charges = defaultdict(list)
    for guard in sorted(arm_literals):
        todo = [guard]
        known = {guard}
        while todo:
            for fact in facts.get(todo.pop(), ()):
                if fact not in known:
                    known.add(fact)
                    todo.append(fact)

        @lru_cache(None)
        def date(node, depth, forward):
            graph = outgoing if forward else incoming
            threshold = drain + 1 if forward else width
            base = (high + relative[n + node]) if forward else absolute[node]
            if depth and base < threshold:
                for required, other, d in graph.get(node, ()):
                    if required <= known:
                        base = max(base, d + date(other, depth - 1, forward))
                        if base >= threshold:
                            break
            return base

        for i, (cost, c, l) in enumerate(tasks):
            if l in known and date(c, 7, False) >= width and date(c, 7, True) > drain:
                charges[i].append(guard)
        date.cache_clear()
    return [(tasks[i][0], guards) for i, guards in charges.items()]
