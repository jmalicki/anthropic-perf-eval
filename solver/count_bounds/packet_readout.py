"""Schedule two packet selects and eight scalar readouts against a fixed surrounding tape."""

from collections import defaultdict

from ortools.sat.python import cp_model

from .packet_half_select import Unresolved


def readout_calendar(cal, r, parent_ticks):
    """Three ordered insertion points before each incumbent bundle cover the fallback.

    Tick 4*t is bundle t. The three preceding ticks may be charged as extra
    bundles. Parent-only bundles are accounted separately by the materializer.
    """
    cut = r.selector[0]
    first = max(k[0] for k in r.gathers) + 1
    cond, out = cal.slots[r.selector][2], cal.slots[r.selector][1]
    removed = set(r.arms) | {r.selector} | {k for _, k, _ in r.parent}
    users = [cal.uses[r.selector, i] for i in range(8)]
    if any(not u for u in users):
        raise Unresolved("missing final child reader")
    last = min(k[0] for u in users for k, _, _ in u)
    model = cp_model.CpModel()
    ports = defaultdict(list)
    inserted = {}
    chosen = {}

    def place(name, engine, times):
        variables = {t: model.NewBoolVar(f"{name}@{t}") for t in times}
        model.AddExactlyOne(variables.values())
        chosen[name] = variables
        for tick, x in variables.items():
            ports[tick, engine].append(x)
            if tick % 4:
                if tick not in inserted:
                    inserted[tick] = model.NewBoolVar(f"bundle@{tick}")
                model.Add(x <= inserted[tick])
        return sum(t * x for t, x in variables.items())

    all_ticks = range(4 * first - 3, 4 * last)
    selects = []
    for parity in (0, 1):
        # Dead select lanes can read other predicates. All observed lanes must match.
        times = [
            q
            for q in all_ticks
            if all(cal.old[(q + 3) // 4][cond + i] == cal.old[cut][cond + i] for i in range(parity, 8, 2))
        ]
        selects.append(place(f"s{parity}", "flow", times))
    for i, src in enumerate(r.incoming):
        dest = out + i
        times = []
        for q in all_ticks:
            t = (q + 3) // 4
            if cal.old[t][src] != cal.old[cut + 1][src]:
                continue
            changed = False
            for u in range(min(cut, t), max(cut, t) + 1):
                for e, ops in cal.tape[u].items():
                    for j in range(len(ops)):
                        k = u, e, j
                        if k in removed:
                            continue
                        # Original writes at end of cut, new writes at end of q.
                        left, right = sorted((4 * cut, q))
                        if left <= 4 * u <= right and dest in cal.writes[k]:
                            changed = True
                        if left < 4 * u <= right and dest in cal.reads[k]:
                            changed = True
            if not changed:
                times.append(q)
        x = place(f"x{i}", "alu", times)
        model.Add(selects[i % 2] < x)
    for (q, e), vs in ports.items():
        capacity = 12 if e == "alu" else 1
        if q % 4 == 0:
            t = q // 4
            capacity -= sum((t, e, j) not in removed for j in range(len(cal.tape[t].get(e, ()))))
            if e == "alu":
                capacity -= parent_ticks.count(2 * t)
        model.Add(sum(vs) <= capacity)
    model.Minimize(sum(inserted.values()))
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1
    status = solver.Solve(model)
    if status != cp_model.OPTIMAL:
        raise Unresolved(f"readout calendar {solver.StatusName(status)}")
    return {name: next(t for t, x in vs.items() if solver.Value(x)) for name, vs in chosen.items()}
