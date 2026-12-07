"""Compare identical issued jobs with either source XOR dependency graph."""

from collections import Counter, defaultdict
from copy import deepcopy

from ortools.sat.python import cp_model
from problem import SLOT_LIMITS

from balance import rotate


def relationships(sites):
    records = {(t, e, i): rec for t, group in enumerate(sites) for (e, i), rec in group.items()}
    writers, readers = {}, defaultdict(set)
    reads = {}
    for key, record in records.items():
        start = 0 if key[1] == "store" else 1
        if start:
            writers.update((token, key) for token in record.operands[0][1])
        reads[key] = {token for _, tokens in record.operands[start:] for token in tokens}
        for token in reads[key]:
            readers[token].add(key)
    return records, writers, readers, reads


def reductions(code, sites, proposals):
    r, w, readers, old = relationships(sites)
    changed = deepcopy(sites)
    rotate(changed, proposals)
    _, _, _, new = relationships(changed)
    op = {key: code[key[0]][key[1]][key[2]][0] for key in r}
    outer = {p.outer for p in proposals}
    for end in sorted(op):
        if op[end] != "multiply_add" or len(r[end].operands[0][1]) != 8:
            continue
        parity = {w.get(token) for token in r[end].operands[3][1]}
        if any(op.get(q) != "&" for q in parity):
            continue
        restores = {w.get(token) for q in parity for token in r[q].operands[1][1]}
        if not restores <= outer:
            continue
        scope = restores | parity | {end}
        matched = [p for p in proposals if p.outer in restores]
        scope.update(term[:3] for p in matched for term in p.inner)
        scope.update(w[shift] for p in matched for shift in p.shifts)
        scope.update(w[token] for q in tuple(scope) if op[q] == ">>" for token in r[q].operands[1][1])
        terminal = {q for token in r[end].operands[0][1] for q in readers[token]}
        if len(terminal) != 8 or any(q[1] != "load" for q in terminal):
            raise ValueError("terminal FMA does not exclusively feed one load per lane")
        scope |= terminal
        mixes = {
            q
            for load in terminal
            for token in r[load].operands[0][1]
            for q in readers[token]
            if op[q] == "^" and any(w.get(x) in restores for x in old[q])
        }
        if len(mixes) != 8:
            raise ValueError("terminal source has unexpected mix packing")
        scope |= mixes

        def edges(version, selected):
            return {(w[t], q) for q in selected for t in version[q] if w.get(t) in selected}

        yield (
            scope,
            edges(old, scope),
            edges(new, scope),
            Counter((q[1], op[q]) for q in scope),
        )


def solve(scope, old, new, mode, budget):
    model = cp_model.CpModel()
    clocks = {q: model.new_int_var(0, len(scope), f"t{i}") for i, q in enumerate(sorted(scope))}
    move = model.new_bool_var("rotate")
    if mode != "open":
        model.add(move == (mode == "forced"))
    for u, v in sorted(old | new):
        c = model.add(clocks[v] >= clocks[u] + 1)
        if (u, v) not in old:
            c.only_enforce_if(move)
        if (u, v) not in new:
            c.only_enforce_if(~move)
    for e, cap in SLOT_LIMITS.items():
        ivs = [model.new_fixed_size_interval_var(t, 1, "") for q, t in clocks.items() if q[1] == e]
        if ivs:
            model.add_cumulative(ivs, [1] * len(ivs), cap)
    horizon = model.new_int_var(1, len(scope) + 1, "makespan")
    model.add_max_equality(horizon, [v + 1 for v in clocks.values()])
    model.minimize(horizon)
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = budget
    status = solver.solve(model)
    out = {
        "arm": mode,
        "status": solver.status_name(status),
        "bound": solver.best_objective_bound,
        "deterministic_time": solver.response_proto.deterministic_time,
        "budget": budget,
    }
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        values = {q: solver.value(t) for q, t in clocks.items()}
        chosen = bool(solver.value(move))
        if any(values[v] < values[u] + 1 for u, v in (new if chosen else old)):
            raise ValueError("invalid dependency timing")
        occupied = Counter((t, q[1]) for q, t in values.items())
        if any(count > SLOT_LIMITS[engine] for (_, engine), count in occupied.items()):
            raise ValueError("invalid unit engine timing")
        out |= {"objective": max(values.values()) + 1, "rotated": chosen}
    return out


def run(code, sites, proposals, budget=0.5):
    seen, rows = set(), []
    for scope, old, new, kinds in reductions(code, sites, proposals):
        key = tuple(sorted(kinds.items()))
        if key in seen:
            continue
        seen.add(key)
        rows.append(
            {
                "issue_mix": {f"{e}:{op}": n for (e, op), n in key},
                "slots": len(scope),
                "unrotated_only_edges": len(old - new),
                "rotated_only_edges": len(new - old),
                "arms": [solve(scope, old, new, mode, budget) for mode in ("original", "forced", "open")],
            }
        )
    if not rows:
        raise ValueError("no source-bound terminal group detected")
    return rows
